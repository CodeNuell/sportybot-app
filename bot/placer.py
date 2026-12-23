"""Page helpers (select a leg, read the betslip) plus a dry-run CLI that never confirms a bet.
Usage: py placer.py [sport] "FC Pohang Steelers|Shanghai Port FC|home" "Vissel Kobe|Newcastle United Jets|home"
(sport is a key from config.json, e.g. tennis; default football)
First run: log in by hand in the window that opens; the profile folder keeps you logged in afterwards.
"""
import os, re, sys
from playwright.sync_api import sync_playwright, Error as PWError
import rules, session

SLOW = float(os.environ.get("BOT_SLOW", 1))  # see bot.py
T = lambda ms: int(ms * SLOW)

LIVE_LIST = "https://www.sportybet.com/ng/sport/football/live_list/"
OUTCOME = {"home": 0, "away": 2}  # position inside the first .m-market (1X2): 0=home, 1=draw, 2=away
CURRENT = "football"  # the sport page the helpers currently point at (set by use_sport)
SLIP_JS = """() => [...document.querySelectorAll('.m-item-team')].map(t => {
  const p = t.parentElement, q = s => p.querySelector(s);
  return {match: t.getAttribute('title'), pick: q('.m-item-play span')?.textContent || '',
          odds: q('.m-item-odds')?.innerText || ''};
})"""


def use_sport(sport):
    """Point the helpers at one sport: its live-list page and which button is home/away (2-way vs 3-way market)."""
    global LIVE_LIST, OUTCOME, CURRENT
    LIVE_LIST = f"https://www.sportybet.com/ng/sport/{sport['page']}/live_list/"
    OUTCOME, CURRENT = sport["outcomes"], sport["page"]


def select_leg(page, home, away, side, odds_range=None):
    """Click the 1X2 win button for one match. Returns its odds text, or None if locked/empty/out of range/not found."""
    title = f"{home} vs {away}".replace('"', '\\"')
    row = page.locator("div.match-row").filter(has=page.locator(f'.teams[title="{title}"]')).first
    if not row.count():
        return None
    outcome = row.locator(".m-market").first.locator(".m-outcome").nth(OUTCOME[side])
    odds = outcome.locator(".m-outcome-odds")
    if not odds.count():  # locked market shows a padlock instead of odds
        return None
    price = odds.inner_text().strip()
    if not re.fullmatch(r"\d+\.\d+", price):  # empty/loading price: clicking would toggle nothing useful
        return None
    if odds_range and not odds_range[0] <= float(price) <= odds_range[1]:
        return None  # price on the page is outside the per-leg range: do not click
    try:
        outcome.evaluate("el => el.scrollIntoView({block: 'center'})")  # keep it clear of the sticky header
        outcome.click(timeout=T(2000))
    except PWError:
        try:
            outcome.dispatch_event("click")  # list was moving or something covered it: click without the mouse
        except PWError:
            return None
    return price


def slip_legs(page):
    """Read every betslip leg in ONE browser round trip: [{idx, match, pick, odds (float|None), is_active}]."""
    legs = []
    for i, d in enumerate(page.evaluate(SLIP_JS)):
        m = re.search(r"\d+\.\d+", d["odds"])
        legs.append({"idx": i, "match": d["match"], "pick": d["pick"].strip(),
                     "odds": float(m.group()) if m else None, "is_active": int(bool(m))})
    return legs


if __name__ == "__main__":
    cfg = rules.load()
    args = sys.argv[1:]
    name = args.pop(0) if args and "|" not in args[0] else "football"  # optional first argument: sport name
    use_sport(cfg["sports"][name])
    rs = rules.crits(cfg["sports"][name]["rules"])
    slip, leg_rules = cfg["slip"], {"odds": [min(r["odds"][0] for r in rs), max(r["odds"][1] for r in rs)]}
    picks = [a.split("|") for a in args]
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context("profile", headless=False)
        session.load(ctx)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(LIVE_LIST, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_selector("div.match-row", timeout=60000)
        for home, away, side in picks:
            print(f"{home} v {away} ({side}):", select_leg(page, home, away, side) or "NOT SELECTED (locked/not found)")
        page.get_by_role("textbox", name="min.").fill(str(slip["stake"]))
        page.wait_for_timeout(1000)
        legs = slip_legs(page)
        for l in legs:
            print("  slip:", l, "OK" if rules.qualifies(l, leg_rules) else "OUT OF RANGE")
        good = [l for l in legs if rules.qualifies(l, leg_rules)]
        total = rules.total_odds(good) if good else 0
        verdict = "WOULD PLACE" if good and len(good) == len(legs) and total >= slip["min_total_odds"] else "WOULD CANCEL"
        print(f"total odds {total:.2f} (need {slip['min_total_odds']}) -> {verdict}. Nothing was confirmed.")
        input("Check the betslip, then press Enter to close... ")
        ctx.close()
