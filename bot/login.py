"""Log in to SportyBet once, for the bot, mybets.py and Automated mode (they share the "profile" folder and profile/cookies.json).
  py login.py          opens the phone site in the bot's browser (watch it in the dashboard: Run > Account), waits until you are logged in
  py login.py --check  prints STATE in / out / unknown: does the saved login still work?
  py login.py --balance  prints BALANCE {json}: the balance and open bets (state "out" if logged out), or ERROR text
Close the bot first. Exit code 0 = logged in."""
import json, os, sys
from playwright.sync_api import sync_playwright, Error as PWError
import bot, mybets, session

CANCEL = "LOGIN_CANCEL"  # the dashboard's Cancel button creates this file

if "--logout" in sys.argv:  # to test the auto re-login: forget the SportyBet login, then press Check login
    if os.path.exists(session.FILE):
        os.remove(session.FILE)
    mybets.with_page(lambda page: page.context.clear_cookies())
    print("STATE out")
    sys.exit()
if "--check" in sys.argv:
    state = mybets.with_page(mybets.login_state)
    print("STATE", state)
    if state != "in" and session.WHY:
        print("WHY", session.WHY)
    sys.exit()
if "--balance" in sys.argv:
    try:
        print("BALANCE", json.dumps(mybets.with_page(mybets.account)))
    except mybets.MyBetsError as e:
        print("ERROR", e)
        sys.exit(1)
    sys.exit()
if os.path.exists(CANCEL):
    os.remove(CANCEL)
with sync_playwright() as p:
    phone = {**p.devices["Pixel 5"], "device_scale_factor": 2}
    phone.pop("default_browser_type", None)
    ctx = p.chromium.launch_persistent_context("profile", headless=False, args=[f"--remote-debugging-port={bot.CDP_PORT}", "--headless=new"], **phone)
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        mybets.go(page, mybets.BASE)
        for _ in range(300):  # 10 minutes
            page.wait_for_timeout(2000)
            if os.path.exists(CANCEL):
                os.remove(CANCEL)
                sys.exit(2)
            try:
                if "Please Log In" not in page.inner_text("body") and mybets.balance(page) is not None:
                    session.save(ctx)
                    print("STATE in")
                    sys.exit(0)
            except PWError:
                pass  # the page is changing after the log-in
        sys.exit(1)
    finally:
        ctx.close()
