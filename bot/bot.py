"""Scan live matches, auto-select qualifying legs into the betslip until the total reaches min_total_odds,
keep adding for accumulate_seconds, drop legs that fell out of range, then run CYCLES: place the slip, rebet
it max_rebets times, cancel the slip, then re-select the same games from the cache and repeat, up to
max_appearances cycles. Then it searches for new legs.

config.json -> slip.dry_run is TRUE by default: the bot builds the slip, sets the stake and stops. It never
clicks Place Bet. Set "dry_run": false only after you have watched dry runs build correct slips.

Safe mode: each sport's "safe" block in config.json replaces its normal rules (later in the game, bigger lead, lower
odds). The dashboard passes the choice, with any edits made before the run, in the SAFE_RUN environment variable;
run from a terminal, the bot asks instead.

Remembered games: every run, by hand or automated, skips matches it staked on in the last 24 h (staked.py, kept across restarts).

Automated mode: the dashboard sets BOT_AUTO=1. The run then builds one slip (with its cycles) or ends with "NO GAMES:",
halts if a slip is not placed, and closes itself instead of waiting for Enter
(except after a halt). Without BOT_AUTO nothing changes.

Money mode: BOT_MONEY=1 (set by hand for now, by the dashboard in Phase 4). The stake of every slip then comes from money.py's plan
(pool, daily target, odds), the plan's odds cap limits the slip's total odds, rebets are off, and the run ends with "MONEY WAIT:" /
"MONEY DONE:" when there is nothing to stake. It needs a recent `py money.py refresh`. In a dry run it only fills the plan's stake.

Run: py bot.py        Stop any time: Ctrl+C, or create a file named STOP next to this script.
"""
import csv, json, os, re, time, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from playwright.sync_api import sync_playwright, Error as PWError, TimeoutError as PWTimeout
import money, placer, rules, scanner, session, staked

RETRY_AFTER = 30  # seconds before retrying a leg that could not be selected
SCALE = int(os.environ.get("BOT_SCALE", 2))  # 1 on a slow phone: 2x means four times the drawing work
LOAD_MS = int(os.environ.get("BOT_LOAD_MS", 60000))  # how long to wait for the match list to show
ACTION_MS = int(os.environ.get("BOT_ACTION_MS", 5000))  # per click/read once the page is up
SLOW = float(os.environ.get("BOT_SLOW", 1))  # 6 on a slow phone: stretches the short waits
T = lambda ms: int(ms * SLOW)
CDP_PORT = 9222  # local debug port on this Chromium: dashboard.py attaches here to mirror the page
HEADLESS = True  # no Chromium window: watch the bot in the dashboard's phone panel. False = show the real window too
MOBILE = None  # desktop page. "Pixel 5" makes the site see that phone (size, touch, user agent), but the bot can't drive the phone site yet
LOG = "bets.csv"
AUTO = os.environ.get("BOT_AUTO") == "1"  # set only by the dashboard's Automated mode: nobody is at the keyboard
MONEY = os.environ.get("BOT_MONEY") == "1"  # stake and odds cap from money.py (see the docstring)
PLACE = '[data-op="desktop-betslip-place-bet-button"]'
ACCEPT = 'button:has([data-cms-key="accept_changes"])'
CONFIRM = '[data-op="desktop-betslip-confirm-button"]'
REBET, DONE = "button.rebet", 'button[data-action="close"]'
SUCCESS = REBET + ', :text("Submission Successful")'  # success dialog counts even if the Rebet markup changes
BUSY = "already being processed"
last_placed = 0.0  # time of the last accepted bet, to show how long after it the busy popup appears


class Halt(Exception):
    """A bet may have been sent but not confirmed. Stop everything so the user can look."""


class UnsureHalt(Halt):
    """A bet may or may not have been placed. Automated money mode recovers from this (money.json rebuilt from SportyBet) instead of staying stopped."""


class SoftHalt(Halt):
    """Stops the run but no bet is at risk, so money.json is left alone (nothing to clear by hand)."""


class MoneyStop(Exception):
    """Money mode has nothing (more) to stake: end the run cleanly. Not an error."""


def big_feed(sport):
    """This sport's version of scanner.py's own (odds-carrying) feed URL."""
    return scanner.URL.replace("sportId=sr%3Asport%3A1", "sportId=" + urllib.parse.quote(sport["sport_id"], safe=""))


def pick_feed(sport):
    """The small feed if it lists matches for this sport, else the big one. Checked once, at startup."""
    fast = scanner.FAST_URL.replace("sportId=sr%3Asport%3A1", "sportId=" + urllib.parse.quote(sport["sport_id"], safe=""))
    for url in (fast, big_feed(sport)):
        try:
            data, _ = scanner.fetch(url)
        except Exception as ex:
            print(f"  feed check failed for {sport['page']}: {ex}")
            continue
        if any(t.get("events") for t in data.get("data", [])):
            return url
    return fast


def poll_all(pool, feeds, S):
    """Fetch every sport's feed in parallel. One failing feed doesn't stop the others.
    Returns ({sport: leaders}, total KB downloaded)."""
    futs = {n: pool.submit(scanner.fetch, feeds[n]) for n in feeds}
    sigs, kb = {}, 0
    for n, f in futs.items():
        try:
            data, size = f.result()
            sigs[n], kb = rules.leads(data, S[n]), kb + size / 1024
        except Exception as ex:
            print(f"[{time.strftime('%H:%M:%S')}] {n} feed error: {ex}")
            sigs[n] = []
    return sigs, kb


def ask_sports(cfg):
    """Which sports share the slip this run. Enter = every enabled sport."""
    enabled = [n for n, s in cfg["sports"].items() if s.get("enabled")]
    while True:
        raw = input(f"Sports for this slip ({', '.join(enabled)}) [Enter = all]: ").replace(" ", "").lower()
        if not raw:
            return enabled
        picked = [next((n for n in enabled if n.lower() == w), None) for w in raw.split(",")]
        if all(picked):
            return list(dict.fromkeys(picked))
        print("  Use names from the list, separated by commas.")


def goto_sport(page, sport):
    """Show another sport's live list WITHOUT losing the betslip: click the site's own tab link (no reload),
    else load the page. Halts if the betslip loses legs, because then a mixed slip can't work on this site."""
    if placer.CURRENT == sport["page"]:
        return
    before = len(placer.slip_legs(page))
    label = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sport["page"]).title()  # tableTennis -> Table Tennis
    try:  # main tabs are .sport-name-item divs; the rest sit in the "More Sports" list as .select-item divs
        tab = page.locator(".sport-name-item, .select-item").filter(has_text=re.compile(f"^{re.escape(label)}$"))
        if not tab.count():
            page.locator(".select-title").first.click(timeout=T(1500))  # open "More Sports"
        tab.first.click(timeout=T(1500))
        page.wait_for_url(f"**/sport/{sport['page']}/live_list**", timeout=T(3000))
    except (PWError, PWTimeout) as ex:  # tab missing, not clickable, or the URL never changed: reload instead
        print(f"  {sport['page']}: tab click failed ({str(ex).splitlines()[0]}), reloading the page")
        page.goto(f"https://www.sportybet.com/ng/sport/{sport['page']}/live_list/", wait_until="domcontentloaded", timeout=60000)
    try:
        page.wait_for_selector("div.match-row", timeout=T(15000))
    except PWTimeout:  # halting (not crashing) keeps the browser open so the dashboard still shows what the page looks like
        raise SoftHalt(f"no match rows on the {sport['page']} page after 15 s (address {page.url}): "
                   "the page may be empty, still loading, or use different markup for this sport")
    placer.use_sport(sport)
    for _ in range(10):  # the slip can take a moment to appear after a reload
        if len(placer.slip_legs(page)) >= before:
            return
        page.wait_for_timeout(300)
    raise SoftHalt(f"the betslip lost its legs when moving to {sport['page']}: mixed slips don't work here, run one sport at a time")


def candidates(sigs, leg_rules, chosen, failed, now, room, spent=()):
    """Qualifying signals not on the slip or already bet on, safest first (biggest lead, latest minute).
    leg_rules is one rule set or a list of them: a signal passes when any one set takes it, and comes back with
    "band" = the odds range of the first set that did (that is the price range to click it in)."""
    on_slip = set(chosen.values())
    ok = []
    for s in sigs:
        if s["event"] in on_slip or s["event"] in spent or now - failed.get(s["event"], 0) <= RETRY_AFTER:
            continue
        # the fast feed carries no odds: lead and minute are checked here, the price is checked on the page at click time
        r = next((r for r in (leg_rules if isinstance(leg_rules, list) else [leg_rules])
                  if rules.in_live(s, r) and rules.qualifies({**s, "odds": r["odds"][0], "is_active": 1}, r)), None)
        if r:
            ok.append({**s, "band": r["odds"]})
    return sorted(ok, key=lambda s: (-s["lead"], -s["minute"]))[:max(room, 0)]


def first_ok(legs, leg_rules, slip):
    """Every leg in range and the slip total between min_total_odds and the optional max_total_odds."""
    if not legs or not all(rules.qualifies(l, leg_rules) for l in legs):
        return False
    return slip["min_total_odds"] <= rules.total_odds(legs) <= (slip.get("max_total_odds") or float("inf"))


def ask(prompt, floor):
    """Ask for a number above `floor`. Enter = skip (None)."""
    while True:
        s = input(prompt).strip()
        if not s:
            return None
        try:
            if float(s) > floor:
                return float(s)
        except ValueError:
            pass
        print(f"  Enter a number above {floor}, or press Enter to skip.")


def rebet_check(legs, n, done, slip):
    """Same number of legs, every leg priced, rebet count under the max, total inside [cap_low, cap_high]."""
    return len(legs) == n and all(l["odds"] is not None for l in legs) and rules.rebet_ok(legs, done, slip)


def clear_slip(page):
    for _ in range(50):
        d = page.locator(".m-item-play .m-icon-delete")
        if not d.count():
            return
        try:
            d.first.click(timeout=T(2000))
        except PWError:
            return
        page.wait_for_timeout(150)


RELOGIN_COOLDOWN = 30  # a login problem should never stop the bot: this just throttles retries so a real rejection isn't hammered
_last_relogin_try = 0


def ensure_logged_in(page):
    """If SportyBet logged us out, log back in with the saved phone and password and keep going. Checked every
    loop tick (cheap: no navigation, just reads what's already on the page); a real retry - network check, then
    login - happens at most once every RELOGIN_COOLDOWN seconds, so a bad connection or a rejected login is never
    hammered."""
    global _last_relogin_try
    if page.get_by_text("Please Log In", exact=False).count() == 0:
        return True
    if time.time() - _last_relogin_try < RELOGIN_COOLDOWN:
        return False
    _last_relogin_try = time.time()
    if not session.net_ok():
        print("AUTO-LOGIN: network looks bad right now - will check again shortly")
        return False
    print("AUTO-LOGIN: logging back in")
    if session.relogin(page):
        print("AUTO-LOGIN: logged back in - continuing")
        return True
    print(f"LOGGED OUT: could not log back in ({session.WHY or 'see relogin_debug.png'}) - will try again in {RELOGIN_COOLDOWN}s")
    return False


def drop_bad(page, legs, leg_rules):
    """Remove legs whose odds left the range or went Unavailable. Reverse order so indexes don't shift."""
    for l in reversed(legs):
        if not rules.qualifies(l, leg_rules):
            try:
                page.locator(".m-item-team").nth(l["idx"]).locator("xpath=..").locator(".m-icon-delete").click(timeout=T(2000))
            except PWError:
                continue
            print("  dropped:", l["match"], l["odds"] or "Unavailable")


def wait_for(page, target, timeout=T(10000)):
    """Wait for the `target` selector or SportyBet's busy popup. Returns 'ok' or 'busy'."""
    busy = page.get_by_text(BUSY)
    page.locator(target).or_(busy).first.wait_for(timeout=timeout)
    return "busy" if busy.count() else "ok"


def place(page, slip, ok):
    """Set stake -> Place Bet (accepting odds changes only while ok(legs) holds) -> Confirm.
    On the 'already being processed' popup: click OK, wait, and try again up to busy_retries times.
    True = placed. False = aborted with nothing sent. Raises Halt if the outcome is unclear."""
    global last_placed
    stake, busy_seen, sent = slip["stake"], False, False

    def abort(msg):
        if busy_seen:  # an earlier attempt may still have gone through: do not carry on blindly
            raise UnsureHalt(msg + " (after a busy popup: check your bet history)")
        print("  " + msg)
        return False

    try:
        box = page.get_by_role("textbox", name="min.")
        box.fill(str(stake))
        if float(box.input_value().replace(",", "") or 0) != stake:
            return abort("stake field does not show the configured stake - not placing")
        for attempt in range(1 + slip.get("busy_retries", 2)):
            for _ in range(3):
                page.locator(f"{PLACE}, {ACCEPT}").first.wait_for(timeout=T(5000))
                if not page.locator(ACCEPT).count():
                    break
                if not ok(placer.slip_legs(page)):
                    return abort("odds moved out of range - not accepting the change")
                page.locator(ACCEPT).click()
                page.wait_for_timeout(300)
            else:
                return abort("odds kept changing - not placing")
            sent = True
            page.locator(PLACE).click()
            r, where = wait_for(page, CONFIRM), "after Place Bet"
            if r == "ok":
                page.locator(CONFIRM).click()
                r, where = wait_for(page, SUCCESS), "after Confirm"
            if r == "ok":
                last_placed = time.time()
                return True
            busy_seen = True
            since = f", {time.time() - last_placed:.0f}s after the last accepted bet" if last_placed else ""
            print(f"  'already being processed' popup {where} (attempt {attempt + 1}{since}): clicking OK and waiting")
            page.get_by_role("button", name="OK", exact=True).last.click()
            try:  # the bet usually goes through after the popup: return the moment the Rebet panel shows
                page.locator(SUCCESS).first.wait_for(timeout=int(1000 * slip.get("busy_wait_seconds", 5)))
                last_placed = time.time()
                return True
            except PWTimeout:
                pass
        raise UnsureHalt("'already being processed' popup kept appearing - check your bet history before restarting")
    except PWTimeout as ex:
        if not sent:
            print("  could not place:", str(ex).splitlines()[0])
            return False
        # Slow or unfamiliar confirmation: look again for up to 30 s instead of halting.
        try:
            page.locator(SUCCESS).first.wait_for(timeout=30000)
        except PWTimeout:
            if page.locator(PLACE).count() and page.locator(".m-item-team").count():  # slip untouched, Place Bet still there: nothing was sent
                print("  no confirmation and the slip is untouched: treating as not placed")
                return False
            print("  no confirmation, but the slip is gone: treating as placed (money.py refresh will check My Bets)")
        last_placed = time.time()
        return True


LOG_HEAD = ["ts", "kind", "legs", "total_odds", "stake", "sports", "leg_odds"]
SPORT_OF = {}  # "Home v Away" -> sport key, filled by cycle() so log_bet can record where each leg came from (the Stats tab reads it)


def upgrade_log():
    """A bets.csv from before sports and leg odds were logged gets the two new columns (old rows stay blank there)."""
    try:
        with open(LOG, newline="") as f:
            rows = list(csv.reader(f))
        if rows and rows[0] == LOG_HEAD[:5]:
            with open(LOG + ".tmp", "w", newline="") as f:
                csv.writer(f).writerows([LOG_HEAD] + [r + ["", ""] for r in rows[1:]])
            os.replace(LOG + ".tmp", LOG)
    except OSError:
        pass  # in use right now: the Stats tab reads columns by position, so a short header does no harm


def log_bet(kind, legs, total, stake):
    """Append a row to bets.csv and return its timestamp (money.py refers to the row by it)."""
    ts = datetime.now().isoformat(timespec="seconds")
    if os.path.exists(LOG):
        upgrade_log()
    fresh = not os.path.exists(LOG)
    with open(LOG, "a", newline="") as f:
        w = csv.writer(f)
        if fresh:
            w.writerow(LOG_HEAD)
        w.writerow([ts, kind, ";".join(l["match"] for l in legs), f"{total:.2f}", stake,
                    ";".join(SPORT_OF.get(l["match"], "") for l in legs), ";".join(f'{float(l["odds"]):.2f}' for l in legs)])
    return ts


def set_stake(slip, total):
    """Money mode: the stake for a slip with these total odds, from the plan as it stands now (an earlier slip of this run counts as open)."""
    if MONEY:
        d = money.decide(total, slip["min_total_odds"])
        if d["action"] != "stake":
            raise MoneyStop(f"MONEY {d['action'].upper()}: {d['why']}")
        slip["stake"] = d["stake"]
        print(f"MONEY: stake {d['stake']} on total odds {total:.2f} (room {d['room']}, profit today {d['profit']})")


def slips_today():
    if not os.path.exists(LOG):
        return 0
    today = datetime.now().date().isoformat()
    with open(LOG) as f:
        return sum(1 for r in csv.DictReader(f) if r["kind"] == "first" and r["ts"].startswith(today))


def rebet_loop(page, slip, legs0):
    """Rebet the same slip: click Rebet, re-read the legs, check the band, place at the configured stake."""
    n, done = len(legs0), 0
    while done < slip["max_rebets"] and not os.path.exists("STOP"):
        time.sleep(slip.get("bet_gap_seconds", 0))  # 0 = rebet as fast as the page allows
        try:
            page.locator(REBET).click()
            page.locator(".m-item-team").first.wait_for()
        except PWError:
            print("  Rebet button or slip not available - ending the cycle")
            return
        page.wait_for_timeout(300)
        legs = placer.slip_legs(page)
        if not rebet_check(legs, n, done, slip):
            tot = rules.total_odds(legs) if legs and all(l["odds"] for l in legs) else 0
            print(f"  rebet stopped: {len(legs)}/{n} legs, total {tot:.2f}, band {slip['cap_low']}-{slip['cap_high']}")
            clear_slip(page)
            return
        res = place(page, slip, lambda L: rebet_check(L, n, done, slip))
        if not res:
            clear_slip(page)
            return
        done += 1
        log_bet("rebet", legs, rules.total_odds(legs), slip["stake"])
        print(f"  rebet {done}/{slip['max_rebets']} placed at total {rules.total_odds(legs):.2f}")
    if page.locator(DONE).count():
        page.locator(DONE).first.click()


def replay(page, picks, leg_rules, slip, S, legr):
    """Re-select the cached slip's legs (same games, same picks), sport by sport. Returns the legs, or None if no longer valid."""
    for home, away, side, _, n in sorted(picks, key=lambda p: (S[p[4]]["page"] != placer.CURRENT, p[4])):
        goto_sport(page, S[n])
        if placer.select_leg(page, home, away, side, legr[n]) is None:
            clear_slip(page)
            return None
    page.wait_for_timeout(300)
    legs = placer.slip_legs(page)
    if len(legs) != len(picks) or not first_ok(legs, leg_rules, slip):
        clear_slip(page)
        return None
    return legs


def main():
    cfg = rules.load()
    slip = cfg["slip"]
    risk = cfg["auto"]["risk_limits"]  # False = no max_slips_per_day (and money.decide lifts its own caps)
    dry = slip.get("dry_run", True)
    names = ask_sports(cfg)  # these sports share ONE slip; each leg is picked on its own sport's page
    S = {n: cfg["sports"][n] for n in names}
    run = json.loads(os.environ["SAFE_RUN"]) if "SAFE_RUN" in os.environ else \
        {"safe": input("Safe mode, stricter rules from config 'safe' blocks? [y/N]: ").strip().lower() == "y"}
    safe = bool(run.get("safe"))
    R = {n: rules.active_all(S[n], safe, (run.get("rules") or {}).get(n)) for n in names}  # the rule sets in force this run (a match needs to pass one)
    for n in names:
        for r in R[n]:
            rules.check(r, n, S[n])
    U = {n: [min(r["odds"][0] for r in R[n]), max(r["odds"][1] for r in R[n])] for n in names}  # each sport's widest odds range over its sets
    SL = {n: rules.with_live(S[n], R[n]) for n in names}  # sports as polled: a safe block may change which periods count
    # Asked before every run. Per slip = cap on the slip's total odds; per game = cap on one leg's odds.
    max_total = ask(f"Max total odds per slip (min is {slip['min_total_odds']}; Enter = no limit): ", slip["min_total_odds"])
    cfg_max = ", ".join(f"{n} {U[n][1]}" for n in names)
    max_leg = ask(f"Max odds per game (config: {cfg_max}; Enter = use config): ", min(u[0] for u in U.values()))
    if MONEY:  # before any browser opens. The plan's cap is the real limit; a lower one typed above still applies
        d = money.decide(None, slip["min_total_odds"], money.MAX_AGE)
        if d["action"] != "stake":
            if d["action"] == "halt":
                raise SystemExit(f"MONEY HALT: {d['why']}")
            return print(f"MONEY {d['action'].upper()}: {d['why']}")
        max_total, slip["max_rebets"] = min(max_total or d["cap"], d["cap"]), 0
        print(f"MONEY: odds cap {d['cap']:.2f}, next stake at most {d['room']}, profit today {d['profit']}, rebets off")
    legr = {n: [U[n][0], max_leg or U[n][1]] for n in names}  # per-sport leg odds range (widest over its sets)
    cand_rules = {n: [{**r, "odds": [r["odds"][0], max_leg or r["odds"][1]], "live": r.get("live") or S[n]["live"]} for r in R[n]]
                  for n in names}  # candidates also need each set's lead/minute rules and own odds band
    leg_rules = {"odds": [min(r[0] for r in legr.values()), max(r[1] for r in legr.values())]}  # slip legs carry no sport: widest range
    feeds = {n: pick_feed(S[n]) for n in names}
    pool = ThreadPoolExecutor(len(names))
    placer.use_sport(S[names[0]])
    slip["max_total_odds"] = max_total
    if max_total:
        slip["cap_high"] = min(slip["cap_high"], max_total)  # rebets must stay under it too
    for n in names:
        print(f"  {n}: {'small' if 'configurable' in feeds[n] else 'BIG'} feed, rules {R[n]}")
    print("SAFE MODE: on" if safe else "Safe mode: off")
    print("Risk limits: on" if risk else "RISK LIMITS: OFF - no cap on open money, exposure, daily staking or slips per day; only the pool limits stakes")
    print(f"Limits this run: slip total <= {max_total or 'none'}, per game {leg_rules['odds'][0]}-{leg_rules['odds'][1]}")
    chosen, picks, failed = {}, {}, {}  # chosen: slip title "Home v Away" -> event; picks: title -> (home, away, side, event, sport)
    appearances, plan = {}, None  # appearances: event -> placed slips it was in; plan: the cached slip being cycled
    max_app, ttl = slip.get("max_appearances", 2), slip.get("cache_seconds", 30)
    reached, t0, total = None, time.time(), 0
    print(f"Remembered games: skipping {len(staked.load())} matches already staked on in the last {staked.HOURS} h")
    print("DRY RUN: nothing will be placed" if dry else "LIVE: bets WILL be placed")
    with sync_playwright() as p:
        args = [f"--remote-debugging-port={CDP_PORT}"] + (["--headless=new"] if HEADLESS else [])
        if os.environ.get("BOT_LIGHT"):  # slow phone: no pictures and no animation, the odds buttons need neither
            args.append("--blink-settings=imagesEnabled=false")
        phone = {**(p.devices[MOBILE] if MOBILE else {}), "device_scale_factor": SCALE}  # 2x = sharp dashboard picture
        phone.pop("default_browser_type", None)
        if os.environ.get("BOT_LIGHT"):
            phone["reduced_motion"] = "reduce"
        if not MOBILE and HEADLESS:
            phone["user_agent"] = scanner.HEADERS["user-agent"]  # headless would otherwise say "HeadlessChrome"
        ctx = p.chromium.launch_persistent_context("profile", headless=False, args=args, **phone)
        session.load(ctx)  # the shared SportyBet login (login.py)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        for attempt in range(4):  # slow connection: retry the first page load
            try:
                page.goto(placer.LIVE_LIST, wait_until="domcontentloaded", timeout=60000)
                break
            except PWError:
                if attempt == 3:
                    raise
        if MOBILE:  # every selector in placer.py and this file is the desktop site's, so on the phone site nothing could be selected
            print(f"PHONE VIEW ({MOBILE}): view only. The bot's buttons are mapped to the desktop site, so it will not select or place anything.")
            input("Press Enter to close... ")
            return ctx.close()
        page.wait_for_selector("div.match-row", timeout=LOAD_MS)
        page.set_default_timeout(ACTION_MS)  # short timeouts only after the page is up
        ensure_logged_in(page)  # logged out when it starts: log back in before anything else (never blocks the run)
        clear_slip(page)

        def cycle(legs, pk):
            """One cycle: place the slip, rebet it, cancel it. True if the first bet was placed."""
            total = rules.total_odds(legs)
            SPORT_OF.update({f"{k[0]} v {k[1]}": k[4] for k in pk})
            set_stake(slip, total)
            if not place(page, slip, lambda L: first_ok(L, leg_rules, slip)):
                print("slip not placed - clearing")
                clear_slip(page)
                return False
            ts = log_bet("first", legs, total, slip["stake"])
            if MONEY:
                money.placed(ts, [l["match"] for l in legs], total, slip["stake"])
            print(f"PLACED: {len(legs)} legs, total odds {total:.2f}, stake {slip['stake']}")
            staked.add([(f"{k[0]} v {k[1]}", k[3]) for k in pk])
            for k in pk:
                appearances[k[3]] = appearances.get(k[3], 0) + 1
            rebet_loop(page, slip, legs)
            clear_slip(page)  # cancel the whole slip: the cycle ends here
            return True

        halted = False
        try:
            while not os.path.exists("STOP"):
                now, c0 = time.time(), time.perf_counter()
                ensure_logged_in(page)  # logged out mid-run: log back in and carry straight on, same slip and cache
                if plan and (plan["cycles"] >= max_app or now - plan["t"] > ttl
                             or any(appearances.get(k[3], 0) >= max_app for k in plan["picks"])):
                    plan = None  # appearance limit reached or cache expired: look for new legs
                if AUTO and appearances and not plan:  # one slip (all its cycles) per run: the dashboard decides what happens next
                    print("DONE: the slip and its cycles are finished, ending the run")
                    break
                if plan:  # same slip again from the cache: no polling, no build, no accumulate timer
                    if risk and slips_today() >= slip["max_slips_per_day"]:
                        print("max_slips_per_day reached - stopping")
                        break
                    legs = replay(page, plan["picks"], leg_rules, slip, S, legr)
                    if legs is None:
                        print("cached slip is no longer valid - searching for new legs")
                        plan = None
                    elif cycle(legs, plan["picks"]):
                        plan["cycles"], plan["t"] = plan["cycles"] + 1, time.time()
                        print(f"cycle {plan['cycles']}/{max_app} done")
                    else:
                        plan = None
                    continue
                sigs, kb = poll_all(pool, feeds, SL)
                c1 = time.perf_counter()
                running = total or 1.0  # slip total so far; while building, stop adding once it reaches the minimum
                memory = staked.load()  # matches staked on before, by any run (also after a restart): never picked again
                spent = {e for e, c in appearances.items() if c >= max_app} | {m["event"] for m in memory.values() if m["event"]}
                # the sport whose page is open goes first, so the bot only changes page when it has to
                for n in sorted(names, key=lambda n: S[n]["page"] != placer.CURRENT):
                    for s in candidates([s for s in sigs.get(n, []) if s["match"] not in memory], cand_rules[n], chosen, failed, now, slip["max_legs"] - len(chosen), spent):
                        if os.path.exists("STOP") or len(chosen) >= slip["max_legs"] or (reached is None and running >= slip["min_total_odds"]):
                            break
                        goto_sport(page, S[n])
                        room_odds = (slip["max_total_odds"] or float("inf")) / running  # biggest price that keeps the slip under its cap
                        price = placer.select_leg(page, s["home"], s["away"], s["leader"],
                                                  (s["band"][0], min(s["band"][1], room_odds)))
                        if price is None:
                            failed[s["event"]] = now
                            continue
                        title = f'{s["home"]} v {s["away"]}'
                        chosen[title], picks[title] = s["event"], (s["home"], s["away"], s["leader"], s["event"], n)
                        running *= float(price)
                        print(f"  selected [{n}] {s['match']} ({s['leader']}) at {price}, lead {s['lead']} @ {s['minute']}'")
                c2 = time.perf_counter()
                legs = placer.slip_legs(page)
                drop_bad(page, legs, leg_rules)
                legs = [l for l in legs if rules.qualifies(l, leg_rules)]
                chosen = {t: e for t, e in chosen.items() if t in {l["match"] for l in legs}}
                total = rules.total_odds(legs) if legs else 0
                c3 = time.perf_counter()
                timing = f"leaders {sum(len(v) for v in sigs.values())} poll {1000 * (c1 - c0):.0f}ms/{kb:.0f}KB select {1000 * (c2 - c1):.0f}ms read {1000 * (c3 - c2):.0f}ms"
                if total >= slip["min_total_odds"]:
                    reached = reached or now
                    print(f"[{time.strftime('%H:%M:%S')}] legs={len(legs)} total={total:.2f} "
                          f"timer {now - reached:.0f}/{slip['accumulate_seconds']}s ({timing})")
                    if now - reached >= slip["accumulate_seconds"]:
                        if risk and slips_today() >= slip["max_slips_per_day"]:
                            print("max_slips_per_day reached - stopping")
                            break
                        if dry:
                            set_stake(slip, total)
                            page.get_by_role("textbox", name="min.").fill(str(slip["stake"]))
                            print(f"READY: {len(legs)} legs, total odds {total:.2f}, stake {slip['stake']}. Nothing was confirmed.")
                            break
                        pk = [picks[t] for t in chosen]
                        if cycle(legs, pk):
                            plan = {"picks": pk, "cycles": 1, "t": time.time()}  # cache this slip for the next cycle
                            print(f"cycle 1/{max_app} done")
                        chosen, reached, t0, total = {}, None, time.time(), 0
                        continue
                else:
                    if reached:  # fell back under the minimum: restart the build clock
                        reached, t0 = None, now
                    print(f"[{time.strftime('%H:%M:%S')}] legs={len(legs)} total={total:.2f} (need {slip['min_total_odds']}) ({timing})")
                    if now - t0 > slip["build_seconds"]:
                        print("NO GAMES: build deadline hit, ending the run" if AUTO else "build deadline hit: clearing slip and starting again")
                        clear_slip(page)
                        if AUTO:
                            break
                        chosen, t0 = {}, now
                time.sleep(scanner.FAST_POLL_SECONDS)
        except Halt as h:
            msg = (money.UNSURE if isinstance(h, UnsureHalt) else "") + str(h)
            print("HALTED:", msg)
            halted = True
            if MONEY and not isinstance(h, SoftHalt):  # a bet may be out there: money mode stops until `money.py start` runs again (the dashboard does that itself after an unsure one)
                money.halt(msg)
        except MoneyStop as m:
            print(m)
            clear_slip(page)
        if halted or (not AUTO and not os.path.exists("STOP")):  # STOP closes at once; after a halt the page stays open to be looked at
            input("Check the betslip, then press Enter to close... ")
        ctx.close()
        pool.shutdown(wait=False)


if __name__ == "__main__":
    main()
