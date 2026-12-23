"""Read-only SportyBet reader for Automated mode: the balance, the open bets and the result of settled ones. It never places,
edits or cashes out anything. Run it on its own to test it:  py mybets.py [--headless]
First time, or whenever it says the page did not load (logged out): py mybets.py --login  (log in by hand in the window, press Enter)
(close the bot's browser first: both use the same "profile" folder). It matches every bets.csv row that has no result yet to My Bets
by the placement time inside each bet id, appends the settled ones to results.csv and prints the balance. An old row that is
nowhere to be found is written as "unknown" (never guessed as won or lost) so it is not searched for again."""
import csv, os, re, sys
from datetime import datetime, timezone
from playwright.sync_api import sync_playwright, Error as PWError
import rules, session, staked

BASE = "https://www.sportybet.com/ng/m/my_accounts/open_bets"  # the phone site: every selector here comes from it
LOG, RESULTS = "bets.csv", "results.csv"
BALANCE = ('[data-op="account-login"] .avatar-box .currency + span', ".m-openbet-header .balance > span:last-child")
ITEM, ROW, STATUS = 'li[data-op^="openbet-item-wrapper-"]', '[data-op="history-row"]', '[data-op="history-status"]'
JS_OPEN = """els => els.map(e => ({id: e.dataset.op.replace('openbet-item-wrapper-', ''),
    stake: (e.querySelector('[data-op="simple-list-item-stake"]') || {}).innerText || ''}))"""
JS_ROWS = """els => els.map(e => { const t = s => ((e.querySelector(s) || {}).innerText || '').trim();
    return {status: t('[data-op="history-status"]'), stake: t('[data-op="history-stake-amount"]'), ret: t('[data-op="history-return-amount"]'),
            teams: Array.from(e.querySelectorAll('ul.teams li')).map(li => li.innerText.trim())}})"""


# "login": the logged-out page. "": still loading (the text says "Loading...") or nothing recognisable yet. "ready": a counter, a bet or "No bets".
JS_SETTLED = """() => { const q = s => document.querySelector(s), t = document.body.innerText;
    if (t.includes('Please Log In')) return 'login';
    if (t.includes('Loading')) return '';
    return q('[data-op="openbet-header-list-count"]') || q('li[data-op^="openbet-item-wrapper-"]') || t.includes('No bets') ? 'ready' : '' }"""


class MyBetsError(Exception):
    """Something on the page was not as expected: Automated mode must stop and show this text."""


class SlipUnclear(MyBetsError):
    """A slip the bot placed cannot be found, or its result cannot be read: the bot is not sure whether it was staked."""


class LoggedOut(MyBetsError):
    """SportyBet shows its "Please Log In" page."""


def go(page, url):
    """Open a My Bets page. The site can be slow: allow 60 s, as the bot does for its own pages."""
    for attempt in range(4):  # a slow connection: try again before giving up
        try:
            return page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except PWError as e:
            if attempt == 3:
                raise MyBetsError(f"could not open {url}: {str(e).splitlines()[0]}")
            session.note(f"SportyBet page slow or unreachable ({str(e).splitlines()[0][:90]}): waiting 5 s, then try {attempt + 2} of 4")
            page.wait_for_timeout(5000)


def seen(page):
    """What the browser shows right now, for a halt message: address, visible text, and a screenshot (mybets_debug.png)."""
    try:
        page.screenshot(path="mybets_debug.png")
        text = " ".join(page.inner_text("body").split())[:200]
    except PWError:
        text = "(page not readable)"
    return f"address {page.url}, page text {text!r}, screenshot mybets_debug.png"


def balance(page):
    """The balance shown on the current page (main header or Open Bets header), or None."""
    for sel in BALANCE:
        if page.locator(sel).count():
            v = rules.money(page.locator(sel).first.inner_text())
            if v is not None:
                return v
    m = re.search(r"NGN\s*([\d,]+(?:\.\d+)?)", " ".join(page.inner_text("body").split())[:120])  # Open Bets page: its text starts "How to Cashout? NGN 60.64"
    return rules.money(m[1]) if m else None


def open_slips(page, retry=True):
    """The open bets: [{"id", "time" (UTC), "stake"}]. Waits until the list shows as many as the tab's counter says."""
    go(page, BASE + "?from=nav_bar")
    try:
        page.wait_for_selector('[data-op="open-bets-login"], .m-openbet-header, [data-cms-key="open_bets"]', timeout=30000)  # also the empty page
    except PWError:
        raise MyBetsError(f"the Open Bets page did not load (logged out?): {seen(page)}")
    try:  # the header shows first, the list says "Loading..." for a while: read nothing until it has settled
        if page.wait_for_function(JS_SETTLED, timeout=40000).json_value() == "login":
            if retry and session.relogin(page):  # the saved phone and password (Run > Account)
                return open_slips(page, retry=False)
            raise LoggedOut(f"not logged in to SportyBet: log in again in Run > Account ({seen(page)})")
    except PWError:
        raise MyBetsError(f"the Open Bets page was still loading, or not readable, after 40 s: {seen(page)}")
    page.wait_for_timeout(1500)  # the counter and the list fill in a moment after the page
    c = page.locator('[data-op="openbet-header-list-count"]')
    n = int(rules.money(c.first.inner_text()) or 0) if c.count() else 0
    if not c.count() and not page.locator(ITEM).count() and "No bets" not in page.inner_text("body"):  # an empty page says "No bets? No problem!"
        raise MyBetsError(f"cannot tell whether there are open bets: {seen(page)}")
    try:
        page.wait_for_function("([s, n]) => document.querySelectorAll(s).length === n", arg=[ITEM, n], timeout=10000)
    except PWError:
        raise MyBetsError(f"Open Bets says {n} but the list shows {page.locator(ITEM).count()}")
    out = []
    for r in page.eval_on_selector_all(ITEM, JS_OPEN):
        t, s = rules.id_time(r["id"]), rules.money(r["stake"])
        if t is None or s is None:
            raise MyBetsError(f"cannot read open bet {r['id']!r} (stake {r['stake']!r})")
        out.append({"id": r["id"], "time": t, "stake": s})
    return out


def history_rows(page):
    """The Bet History rows, newest first: [{"status", "stake", "ret", "teams"}]."""
    go(page, BASE + "/bet_history")
    try:
        page.wait_for_selector(ROW, timeout=20000)
    except PWError:
        raise MyBetsError(f"Bet History shows no bets (or did not load): {seen(page)}")
    page.wait_for_timeout(1000)
    return page.eval_on_selector_all(ROW, JS_ROWS)


def row_id(page, i):
    """Open history row i, read the order id from the ticket's address, go back to the list."""
    page.locator(ROW).nth(i).locator(STATUS).click()
    try:
        page.wait_for_url(re.compile(r"/bet_history/detail/\d{12}ord\d+"), timeout=10000)
    except PWError:
        raise MyBetsError("could not open a Bet History ticket")
    oid = re.search(r"/detail/(\d{12}ord\d+)", page.url)[1]
    page.go_back(wait_until="domcontentloaded", timeout=60000)
    page.wait_for_selector(ROW, timeout=20000)
    page.wait_for_timeout(1000)
    return oid


def reconcile(page, slips):
    """slips: [{"key", "time" (UTC), "stake", "legs"}] the bot placed and has no result for yet. A slip with "strict": False (an
    old log row, not one just placed) that cannot be found or read becomes "unknown" once it is over an hour old, instead of an error.
    Returns ({key: {"state": "open"} | {"state": "won" | "lost", "payout"} | {"state": "unknown"}}, balance, outside), where
    outside = the open bets on SportyBet that none of `slips` explains (placed by hand, or by a session that lost track).
    Raises MyBetsError when anything about a strict slip is unclear."""
    opened = open_slips(page)
    bal = balance(page)
    if bal is None:
        raise MyBetsError("the balance could not be read")
    pairs = rules.pair([(s["key"], s["time"], s["stake"]) for s in slips], [(o["id"], o["time"], o["stake"]) for o in opened])
    out = {s["key"]: {"state": "open"} for s in slips}  # a fresh slip not listed yet stays open (was: missing key -> KeyError)
    todo = [s for s in slips if s["key"] not in pairs]
    if todo:
        rows = history_rows(page)
        fits = [i for i, r in enumerate(rows) if any(abs((rules.money(r["stake"]) or -1) - s["stake"]) < 0.01
                                                   and rules.row_fits(r["teams"], s["legs"]) for s in todo)]
        tickets = [(i, rules.id_time(row_id(page, i)), rules.money(rows[i]["stake"])) for i in fits]
        got = rules.pair([(s["key"], s["time"], s["stake"]) for s in todo], tickets)
        for s in todo:
            lenient = s.get("strict") is False
            if s["key"] not in got:
                if not lenient:  # just placed, yet nowhere on SportyBet: treat as NOT placed, free its games and money, and carry on (no halt)
                    staked.forget(s["legs"])
                    out[s["key"]] = {"state": "unknown"}
                    continue
                if (datetime.now(timezone.utc) - s["time"]).total_seconds() > 3600:  # a fresh one may just not be listed yet
                    out[s["key"]] = {"state": "unknown"}
                continue
            r = rows[got[s["key"]]]
            res, pay = rules.outcome(r["status"]), rules.money(r["ret"])
            if res is None or pay is None:
                if not lenient:
                    raise SlipUnclear(f"the slip logged at {s['key']} has status {r['status']!r} and return {r['ret']!r}: check it by hand")
                out[s["key"]] = {"state": "unknown"}
                continue
            out[s["key"]] = {"state": res, "payout": pay}
    used = set(pairs.values())
    return out, bal, [o for o in opened if o["id"] not in used]


def log_rows():
    """Every bets.csv row with no line in results.csv yet (no age limit), as the slips reconcile() takes (lenient: see there).
    "odds" is the slip's total odds, for a caller that adopts a still-open one."""
    if not os.path.exists(LOG):
        return []
    done = {r["log_ts"] for r in csv.DictReader(open(RESULTS, newline=""))} if os.path.exists(RESULTS) else set()
    with open(LOG, newline="") as f:
        return [{"key": r["ts"], "time": rules.log_time(r["ts"]), "stake": float(r["stake"]), "odds": float(r["total_odds"]), "strict": False,
                 "legs": [" ".join(t.split()) for t in r["legs"].split(";")]}
                for r in csv.DictReader(f) if r["ts"] not in done]


def save(slips, states, bal):
    """Append the settled slips (and the ones that could not be found: outcome "unknown", so they are not searched again) to
    results.csv. balance_after = the balance when it was read, after settlement."""
    fresh = not os.path.exists(RESULTS)
    with open(RESULTS, "a", newline="") as f:
        w = csv.writer(f)
        if fresh:
            w.writerow(["log_ts", "outcome", "stake", "payout", "balance_after", "settled_at"])
        for s in slips:
            r = states[s["key"]]
            if r["state"] != "open":
                w.writerow([s["key"], r["state"], s["stake"], r.get("payout", ""), bal, datetime.now().isoformat(timespec="seconds")])


def with_page(fn, headless=True):
    """Open the phone site on the shared "profile" folder, return fn(page), close the browser (money.py uses this too)."""
    with sync_playwright() as p:
        phone = {**p.devices["Pixel 5"], "device_scale_factor": 2}  # the site's phone layout
        phone.pop("default_browser_type", None)
        ctx = p.chromium.launch_persistent_context("profile", headless=False, args=["--headless=new"] if headless else [], **phone)
        try:
            session.load(ctx)  # the shared SportyBet login (login.py)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.set_default_timeout(10000)
            return fn(page)
        finally:
            ctx.close()


def login_state(page):
    """"in", "out" (the page asks to log in) or "unknown" (it did not settle)."""
    go(page, BASE)
    try:
        if page.wait_for_function(JS_SETTLED, timeout=40000).json_value() != "login":
            return "in"
        return "in" if session.relogin(page) else "out"  # logged out: try the saved phone and password first
    except PWError:
        return "unknown"


def account(page):
    """What the dashboard's Read my balance button shows: {"state": "out"} or {"state": "in", "balance", "stakes"}."""
    try:
        slips = open_slips(page)
    except LoggedOut:
        return {"state": "out"}
    return {"state": "in", "balance": balance(page), "stakes": [s["stake"] for s in slips]}


def login(page):
    go(page, "https://www.sportybet.com/ng/m/")
    input("Log in to SportyBet in this window, then press Enter here... ")
    session.save(page.context)


def main():
    slips = log_rows()
    try:
        if "--login" in sys.argv:  # the profile folder keeps the login for the next runs
            return with_page(login, headless=False)
        states, bal, outside = with_page(lambda page: reconcile(page, slips), "--headless" in sys.argv)
    except MyBetsError as e:
        sys.exit(f"HALT: {e}")
    save(slips, states, bal)
    print(f"Balance: NGN {bal:.2f}. The bot's slips with no result yet: {len(slips)}. Open bets not from the bot's log: {len(outside)}")
    for s in slips:
        r = states[s["key"]]
        print(f"  {s['key']}  stake {s['stake']:g}  {len(s['legs'])} legs  -> {r['state']}" + (f", return {r['payout']:.2f}" if "payout" in r else ""))


if __name__ == "__main__":
    main()
