"""One shared SportyBet login for the bot, mybets.py, placer.py and login.py.
Chromium forgets a cookie that has no expiry date when it closes, so a login made in one run was gone in the next.
login.py saves SportyBet's cookies (with an expiry) in profile/cookies.json; every launch of the "profile" browser loads them."""
import json, os, re, time
import rules, scanner
from playwright.sync_api import Error as PWError

FILE = os.path.join(rules.PROFILE, "cookies.json")


def net_ok():
    """A quick, cheap check that the connection to SportyBet is healthy right now - nothing to do with being logged
    in. Reuses the same feed request the bot already polls, so a bad result means the feed itself is unreachable."""
    try:
        scanner.fetch(scanner.FAST_URL)
        return True
    except Exception:
        return False


def save(ctx):
    keep = [c for c in ctx.cookies() if "sportybet" in c["domain"]]
    for c in keep:
        if c["expires"] == -1:
            c["expires"] = time.time() + 30 * 86400
    if keep:
        os.makedirs(rules.PROFILE, exist_ok=True)
        with open(FILE, "w") as f:
            json.dump(keep, f)


def load(ctx):
    if os.path.exists(FILE):
        ctx.add_cookies(json.load(open(FILE)))


CREDS = os.path.join(rules.PROFILE, "login.json")  # phone and password typed in Run > Account: private, inside profile/, never pushed to git


def save_creds(phone, password):
    phone = re.sub(r"\D", "", str(phone))
    phone = re.sub(r"^(234|0)", "", phone)  # the form already shows +234
    assert len(phone) >= 9 and password, "enter your SportyBet mobile number (without +234) and your password"
    os.makedirs(rules.PROFILE, exist_ok=True)
    with open(CREDS, "w") as f:
        json.dump({"phone": phone, "password": str(password)}, f)


def has_creds():
    return os.path.exists(CREDS)


LOG, BUSY = os.path.join(rules.PROFILE, "signin.log"), os.path.join(rules.PROFILE, "signing.now")  # the Sign-in tab's story; present while a try runs
_last = [""]


def note(text, once=False):
    """One line of the sign-in story (dashboard > Sign-in tab). once=True skips a line identical to the previous one from this process."""
    if once and text == _last[0]:
        return
    _last[0] = text
    os.makedirs(rules.PROFILE, exist_ok=True)
    if os.path.exists(LOG) and os.path.getsize(LOG) > 200_000:  # keep it small: the newest 500 lines
        keep = story(500)[::-1]
        open(LOG, "w", encoding="utf-8").write("\n".join(keep) + "\n")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%d %b %H:%M:%S  ") + text + "\n")


def story(n=80):
    """The newest n lines of the story, newest first."""
    return open(LOG, encoding="utf-8", errors="replace").read().splitlines()[-n:][::-1] if os.path.exists(LOG) else []


def signing():
    """True while a sign-in try is running (a marker older than 5 minutes is a try that crashed)."""
    return os.path.exists(BUSY) and time.time() - os.path.getmtime(BUSY) < 300


WHY = ""  # why the last relogin failed, in plain words (login.py --check prints it, the Account tab shows it)


def _closed(page):
    return page.evaluate("() => !document.querySelector('[data-op=\"login-btn\"]')")


def relogin(page):
    """_relogin, marked as running so the dashboard can show "signing in" (and from which tab) while it works."""
    os.makedirs(rules.PROFILE, exist_ok=True)
    open(BUSY, "w").close()
    try:
        return _relogin(page)
    finally:
        if os.path.exists(BUSY):
            os.remove(BUSY)


def _relogin(page):
    """The page shows "Please Log In": log in with the saved phone and password and keep the login (see save). True if SportyBet let us in.
    Types the details key by key (the form only enables its Login button after real key presses), waits for the button, and tries up to
    3 times with a page reload in between, because the form is sometimes slow. A rejected password is never retried (no lock-outs)."""
    global WHY
    WHY = ""
    if not has_creds():
        WHY = "no phone and password saved (Run > Account > Auto re-login)"
        note("Cannot sign in: " + WHY)
        return False
    note("Signing in with your saved phone and password")
    c = json.load(open(CREDS))
    phone, pswd = page.locator('[data-op="login-phone"] input'), page.locator('[data-op="login-pswd"] input')
    btn = page.locator('[data-op="login-btn"]:not(.is-disabled)')
    for attempt in range(3):
        note(f"Try {attempt + 1} of 3: typing the details")
        try:
            for _ in range(3):  # the form's elements can sit hidden in the page: open it with the page's own Login prompt unless it is already showing
                if phone.is_visible():
                    break
                for opener in (page.get_by_text("Please Log In", exact=False).first, page.locator('[data-op="open-bets-login"]').first, page.get_by_text("Login", exact=True).first):
                    try:
                        opener.click(timeout=4000)
                        phone.wait_for(state="visible", timeout=6000)
                        break
                    except PWError:
                        continue
            for box, value in ((phone, c["phone"]), (pswd, c["password"])):
                box.click(timeout=10000)
                box.fill("")
                box.press_sequentially(value, delay=40)
            wait = 30000
            try:
                btn.wait_for(state="visible", timeout=8000)
                btn.click(timeout=10000)
            except PWError:
                pswd.press("Enter")  # the Login button never enabled: submit the form the way a keyboard does
                wait = 6000
            # the form closes when it works; SportyBet shows an error message when it refuses
            page.wait_for_function("() => !document.querySelector('[data-op=\"login-btn\"]') || [...document.querySelectorAll('.error-message')].some(e => e.innerText.trim())", timeout=wait)
            err = " ".join(page.locator(".error-message").all_inner_texts()).strip()
            if err:
                WHY = err
                note(f"SportyBet refused: {err} (not retried, so the account is not locked)")
                return False
            page.wait_for_timeout(1500)
            save(page.context)
            note("Signed in")
            return True
        except PWError as e:
            try:
                err = " ".join(page.locator(".error-message").all_inner_texts()).strip()
                page.screenshot(path="relogin_debug.png")
                lens = f"phone {len(phone.input_value())} digits, password {len(pswd.input_value())} characters entered"
            except PWError:
                err, lens = "", ""
            WHY = err or f"SportyBet did not accept the login or the form changed: {str(e).splitlines()[0]}{' (' + lens + ')' if lens else ''} (see relogin_debug.png)"
            note(f"Try {attempt + 1} failed: " + (err or ("SportyBet was slow or the connection timed out" if "Timeout" in str(e) else WHY)))
            if err or attempt == 2:  # SportyBet said why (wrong password...): do not try again
                note("Gave up for now; the dashboard tries again later")
                return False
            try:
                note("Reloading the page, then trying again")
                page.wait_for_timeout(2000)
                page.reload(wait_until="domcontentloaded", timeout=30000)
            except PWError:
                return False
    return False
