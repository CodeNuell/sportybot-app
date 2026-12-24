"""Local dashboard for bot.py: a small web page plus JSON API on 127.0.0.1. Stdlib only.
Run: py dashboard.py   then open http://127.0.0.1:8765
- Start launches bot.py as its own process, answers its three startup prompts and follows its output (bot.log).
- State comes from config.json, bets.csv and what the bot prints. The Scanner tab polls the same feeds the bot uses.
- The Slip builder tab shows the bot's Chromium in a phone frame (attached over bot.CDP_PORT) and forwards scrolls, taps and keys.
- STOP creates the STOP file; "Close bot window" presses Enter at the bot's final prompt.
- Automated mode: a 1-second scheduler thread (auto_tick) starts runs through the same launch() as Start, waits the idle
  time after each, and stops for good on any halt or error. It is always off when the dashboard starts.
  With a "money" block (pool, target, optional exposure and daily) it also runs money.py: `start` when turned on, then `refresh`
  (its own process and browser on the My Bets phone site) before and after every run, and the bot gets BOT_MONEY=1.
Safe mode (stricter rules from each sport's "safe" block, editable before the run) is passed to the bot per run.
It never edits config.json, so dry_run stays exactly as set there. bot.py behaves differently only when BOT_AUTO=1."""
import csv, json, os, queue, re, shutil, socket, subprocess, sys, threading, time
from datetime import datetime, timedelta
from math import prod
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright
import bot, errors, money, rules, session, staked, stats

PORT = 8765
HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"} | {h.strip() for h in os.environ.get("DASH_HOSTS", "").split(",") if h.strip()}  # any other Host header (DNS rebinding) is refused; DASH_HOSTS = your Tailscale name (tailscale serve), for the phone
os.chdir(Path(__file__).resolve().parent)  # bot.py, config.json, bets.csv and STOP all live next to this file
LOCK, SCAN_LOCK, POOL = threading.Lock(), threading.Lock(), ThreadPoolExecutor(8)
CTL = threading.RLock()  # one lock around start, stop, save_config and the scheduler's decisions: no overlapping runs, no lost STOP
AUTO = {"state": "off", "next_at": 0, "total": 0, "lastlog": "", "reason": None, "hist": [], "body": None, "opts": None, "dry": True,
        "money": False, "job": None, "why": None, "margs": None, "recovered": False, "closing": 0, "noskip": False, "fin_at": 0, "login": False, "lfails": 0}
# money: this session uses money.py; job: the money.py refresh in progress; why: plain cause of a halt; margs: the money plan typed when it was turned on
# (recovery rebuilds the session from it); login: idle because it is signing back in to SportyBet (never a halt); lfails: failed sign-in tries in a row; recovered: a recovery happened and no run has finished normally since; closing: when the halted bot was asked to close
AUTO_ON = ("running", "idle", "window", "cap", "settling")  # off and halted are the two states in which no loop is running
OUT, RUN, FEEDS, SCAN = deque(maxlen=300), {"proc": None, "args": None}, {}, {"t": 0, "data": {}}
ACC = {"proc": None, "state": "unknown", "read": None, "why": "", "trying": False, "tried": 0, "fails": 0}  # the SportyBet log-in window (login.py) and what we last learned: in / out / unknown


def fresh():
    return {"legs": [], "dropped": [], "total": None, "timer": None, "cycles": 0, "rebets": 0, "placed": 0,
            "phase": "idle", "halt": None, "done": False, "nogames": False}


ST = fresh()  # what the dashboard knows about the current run, rebuilt from the bot's own output lines


def parse(line):
    """Update ST from one line of bot output. Called with LOCK held."""
    if m := re.search(r"selected \[(\w+)\] (.+) \((home|away)\) at ([\d.]+)", line):
        ST["legs"].append({"sport": m[1], "match": m[2], "side": m[3], "odds": float(m[4])})
    elif m := re.search(r"legs=(\d+) total=([\d.]+) (?:timer (\d+)/(\d+)s|\(need)", line):
        del ST["legs"][:max(0, len(ST["legs"]) - int(m[1]))]  # the bot's own leg count wins over my list
        ST.update(total=float(m[2]), timer=[int(m[3]), int(m[4])] if m[3] else None,
                  phase="accumulating" if m[3] else "building")
    elif m := re.search(r"dropped: (.+) (\S+)$", line):
        ST["legs"] = [l for l in ST["legs"] if l["match"] != m[1]]
        ST["dropped"].append({"match": m[1], "reason": "Unavailable" if m[2] == "Unavailable" else f"odds {m[2]} out of range"})
    elif line.startswith("PLACED:"):
        ST.update(phase="placed", rebets=0, placed=ST["placed"] + 1, timer=None)
    elif m := re.search(r"rebet (\d+)/\d+ placed", line):
        ST["rebets"] = int(m[1])
    elif m := re.search(r"cycle (\d+)/(\d+) done", line):
        ST["cycles"] = int(m[1])
        if m[1] == m[2]:  # last cycle of this slip: the bot goes looking for new legs
            ST.update(legs=[], dropped=[], total=None)
    elif line.startswith("NO GAMES:"):
        ST.update(nogames=True, legs=[], dropped=[], total=None, timer=None, phase="building")
    elif re.search(r"build deadline hit|slip not placed|cached slip is no longer valid", line):
        ST.update(legs=[], dropped=[], total=None, timer=None, phase="building")
    elif line.startswith("HALTED:"):
        ST.update(phase="halted", halt=line[7:].strip())
    elif line.startswith("READY:"):
        ST["phase"] = "ready"
    elif line.startswith("PHONE VIEW"):
        ST["phase"] = "view"
    elif "max_slips_per_day reached" in line:
        ST["phase"] = "stopped"


def pump(p):
    """Follow bot.log while the bot runs. The bot writes to a file, not a pipe, so closing the dashboard
    can never make its prints fail in the middle of a bet."""
    with open("bot.log", encoding="utf-8", errors="replace") as f:
        while True:
            done = p.poll() is not None
            if line := f.readline():
                with LOCK:
                    OUT.append(line.rstrip())
                    parse(line.strip())
                errors.scan(line.strip(), "bot")
            elif done:
                break
            else:
                time.sleep(0.3)
    if p.returncode:  # a crash: the last log lines hold the Python error
        with LOCK:
            tail = " | ".join(list(OUT)[-3:])
        errors.record(f"the bot exited with code {p.returncode}: {tail}", "bot")
    with LOCK:
        if RUN["proc"] is p:  # a newer run owns ST by now
            ST["done"] = True  # the whole log has been read: the scheduler may classify the run
            if ST["phase"] not in ("halted", "ready", "stopped"):
                ST["phase"] = "finished"


def num(v, floor):
    """Same rule as bot.ask(): blank = no limit, otherwise a number above `floor`."""
    if v in (None, ""):
        return None
    x = float(v)
    if x <= floor:
        raise ValueError(f"Enter a number above {floor}, or leave it blank.")
    return x


def prepare(body):
    """Validate a run's choices (the same ones the Start button sends) against the current config.json."""
    cfg = rules.load()
    enabled = [n for n, s in cfg["sports"].items() if s.get("enabled")]
    sports = body.get("sports") or enabled
    if not all(n in enabled for n in sports):
        raise ValueError("unknown or disabled sport")
    safe, edits = bool(body.get("safe")), {}  # criteria come only from Settings (profile/config.json): a page can no longer send its own
    R = {n: rules.active_all(cfg["sports"][n], safe, edits.get(n)) for n in sports}
    for n in sports:
        for r in R[n]:
            rules.check(r, n, cfg["sports"][n])  # edits typed in the page are checked here, before anything starts
    mt = num(body.get("max_total"), cfg["slip"]["min_total_odds"])
    mg = num(body.get("max_game"), min(r["odds"][0] for rs in R.values() for r in rs))
    return sports, mt, mg, safe, {n: edits[n] for n in sports if n in edits}


def launch(sel, auto=False, money=False):
    """Start bot.py and answer its three prompts. Called with CTL held, by Start and by the scheduler alone."""
    sports, mt, mg, safe, edits = sel
    if RUN["proc"] and RUN["proc"].poll() is None:
        raise ValueError("the bot is already running")
    if AUTO["job"] and AUTO["job"]["p"].poll() is None:
        raise ValueError("My Bets is being read (same browser profile): try again in a moment")
    if ACC["proc"] and ACC["proc"].poll() is None:
        raise ValueError("the SportyBet log-in window is open (Run > Account): finish or cancel it first")
    if ACC["trying"]:
        raise ValueError("checking the SportyBet login (same browser profile): try again in a moment")
    try:
        socket.create_connection(("127.0.0.1", bot.CDP_PORT), timeout=0.5).close()
    except OSError:
        pass
    else:
        raise ValueError(f"a bot browser is still open on port {bot.CDP_PORT} (from an earlier session?): close it first")
    if os.path.exists("STOP"):
        os.remove("STOP")  # a leftover STOP file would end the new run immediately
    with LOCK:
        OUT.clear()
        ST.clear()
        ST.update(fresh())
    with open("bot.log", "w") as log:
        p = subprocess.Popen([sys.executable, "bot.py"], stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                             text=True, env={**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8",
                                  "BOT_AUTO": "1" if auto else "0", "BOT_MONEY": "1" if money else "0", "SAFE_RUN": json.dumps({"safe": safe, "rules": edits})})
    p.stdin.write(f"{','.join(sports)}\n{mt or ''}\n{mg or ''}\n")  # the answers to bot.py's three input() prompts
    p.stdin.flush()
    RUN.update(proc=p, args={"sports": sports, "max_total": mt, "max_game": mg, "safe": safe})
    threading.Thread(target=pump, args=(p,), daemon=True).start()


def start(body):
    with CTL:
        if AUTO["state"] in AUTO_ON:
            raise ValueError("Automated mode is on: turn it off (or press STOP) before starting by hand")
        launch(prepare(body))
    return {"ok": True}


def stop(_):
    with CTL:
        if AUTO["state"] in AUTO_ON:  # first: the scheduler must not start another run after this
            AUTO.update(state="off", reason=None, next_at=0)
            alog("stopped by you")
        if RUN["proc"] and RUN["proc"].poll() is None:
            open("STOP", "w").close()
    return {"ok": True}


def clock(s):
    s = int(max(0, s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60:02d}:{s % 60:02d}"


def alog(msg):
    """Say what Automated mode is doing: on this terminal and in the page's Bot terminal. A repeat of the last message is skipped."""
    if msg.startswith("WAITING") and msg == AUTO["lastlog"]:  # the window state is re-evaluated every second
        return
    AUTO["lastlog"] = msg
    line = f"[{time.strftime('%H:%M:%S')}] AUTO: {msg}"
    print("\r" + line.ljust(90))
    with LOCK:
        OUT.append(f"AUTO: {msg}")


def auto_wait(body):
    """Speed up the idle wait: take `minutes` off the countdown (0 = run now). The active hours, the daily cap and the
    dry_run guard are still checked before the run starts."""
    with CTL:
        if AUTO["state"] != "idle":
            raise ValueError("Automated mode is not waiting between runs")
        m = float(body.get("minutes") or 0)
        if m < 0:
            raise ValueError("minutes must be 0 or more")
        left = 0 if m == 0 else max(0, AUTO["next_at"] - time.time() - m * 60)
        AUTO["next_at"] = time.time() + left
        alog("run now requested" if left == 0 else f"wait shortened by {m:g} min: next run in {clock(left)}")
    return {"ok": True}


def auto(body):
    """Turn Automated mode on, or (re)send its choices while it is on. The page sends the Start body plus an "auto" block
    (idle minutes, active hours) whenever a Setup choice changes, so every run uses the latest valid selection."""
    with CTL:
        if not body.get("on"):  # off: cancels the loop only; a run in progress finishes (STOP ends it)
            if AUTO["state"] in AUTO_ON:
                AUTO.update(state="off", reason=None, next_at=0)
                alog("turned off" + (" (the run in progress finishes by itself)" if RUN["proc"] and RUN["proc"].poll() is None else ""))
            return {"ok": True}
        cfg = rules.load()
        opts = {**cfg["auto"], **(body.get("auto") or {})}
        rules.check_auto(opts)
        if not body.get("sports"):
            raise ValueError("Select at least one sport.")
        prepare(body)
        if AUTO["state"] not in AUTO_ON:
            if RUN["proc"] and RUN["proc"].poll() is None:
                raise ValueError("the bot is running: stop it before turning Automated mode on")
            if AUTO["job"] and AUTO["job"]["p"].poll() is None:
                raise ValueError("My Bets is still being read: try again in a moment")
            m = body.get("money")  # only read when turning on: pool and limits are fixed for the session
            if m:
                money_start(m)
            AUTO.update(state="idle", next_at=0, total=0, reason=None, dry=cfg["slip"]["dry_run"], money=bool(m), margs=m, recovered=False, closing=0, login=False, lfails=0)  # first run starts at once (if hours and cap allow)
            alog(f"turned on ({'DRY RUN' if cfg['slip']['dry_run'] else 'LIVE: real bets'}{', money plan' if m else ''}): first run starts now")
        AUTO.update(body=body, opts=opts)
    return {"ok": True}


def money_args(m):
    """The `money.py start` arguments for the money plan typed in the page."""
    pool, target, odds, exposure, daily = (num(m.get(k), 0) for k in ("pool", "target", "target_odds", "exposure", "daily"))
    if not (pool and (target or odds)):
        raise ValueError("money mode needs a pool and a daily goal (a profit amount or goal odds)")
    return ["start", str(pool)] + (["--odds", str(odds)] if odds else [str(target)]) + [a for k, v in (("--exposure", exposure), ("--daily", daily)) if v for a in (k, str(v))]


def money_start(m):
    """New money session: `money.py start` reads the balance in its own process. Raises with its reason if it refuses.
    Holds CTL for the 10-30 s it takes; nothing is running then."""
    args = money_args(m)
    r = subprocess.run([sys.executable, "money.py", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if r.returncode:
        raise ValueError(((r.stderr or r.stdout).strip().splitlines() or ["money.py start failed"])[-1])


def money_preview(b):
    """What the plan would do for one slip at b["odds"] with this pool and target (no balance needed): the stake, the odds cap and
    the recommended limits, from the same functions the bot uses."""
    pool, target, goal, odds, exposure, daily = (num(b.get(k), f) for k, f in (("pool", 0), ("target", 0), ("goal_odds", 0), ("odds", 1), ("exposure", 0), ("daily", 0)))
    if goal:  # a goal in odds: the profit is that share of the pool
        if goal <= 1:
            raise ValueError("Goal odds must be above 1 (for example 1.25)")
        target = round((pool or 0) * (goal - 1), 2)
    if not (pool and target):
        raise ValueError("Enter the money to work with and a daily goal")
    cfg = rules.load()
    pct = cfg["auto"]["max_open_pct"]
    rec = money.recommended(pool, target, pct)
    risk = cfg["auto"]["risk_limits"]
    p = rules.plan(pool, 0, [], pool, target, pct, odds, cfg["slip"]["min_total_odds"], min(exposure or rec[0], daily or rec[1]) if risk else float("inf"), risk)
    return {**p, "exposure": rec[0], "daily": rec[1], "pct": pct, "target": target, "risk": risk}


def job(then, *cmd):
    """`money.py refresh` (or cmd, e.g. `login.py --check`) in its own process (it opens its own browser: never while the bot's is open).
    auto_tick picks up the result. then = "launch" (a run follows if the plan allows) or the auto_note() arguments to apply after a run."""
    cmd = cmd or ("money.py", "refresh")
    with open("money.log", "w") as log:
        p = subprocess.Popen([sys.executable, *cmd], stdout=log, stderr=subprocess.STDOUT,
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    AUTO["job"] = {"p": p, "then": then, "t": time.time(), "check": cmd[0] == "login.py"}
    auto_note("settling")


def settle(state, reason=None, hist=None, wait=0):
    """auto_note(), but after a refresh of My Bets (money mode): the refresh runs first, then the note is applied."""
    job((state, reason, hist, wait))


def unsure(reason):
    """A halt because the bot cannot tell whether a bet was placed, in a money session (the only kind that can be rebuilt)."""
    return bool(AUTO["money"] and AUTO["margs"] and (reason or "").startswith(money.UNSURE))


RELOGIN_RETRY = 30  # seconds before the first new sign-in try; doubles after each failure up to 5 minutes (a wrong password must not be hammered)
LOGIN_TROUBLE = r"not logged in|logged out|log in again|please log in|My Bets could not be read|did not load|still loading"  # a logout or a bad connection: wait and retry, never halt


def login_trouble(text):
    return bool(re.search(LOGIN_TROUBLE, text or "", re.I))


def relogin_wait(why):
    """Automated mode never halts because SportyBet logged you out or the connection is bad: it goes idle ("signing back in"), tries the
    saved phone and password again and again (waiting longer after each failure), and carries on by itself the moment it is logged in."""
    AUTO["lfails"] += 1
    wait = min(RELOGIN_RETRY * 2 ** (AUTO["lfails"] - 1), 300)
    session.note(f"Automated mode: {why}{' (' + ACC['why'] + ')' if ACC['why'] else ''}. Next try in {clock(wait)}")
    auto_note("idle", ACC["why"] or None, "signing back in: " + why, wait)


def recover(reason):
    """Instead of stopping on an unclear bet: close the halted bot, delete money.json, and rebuild the session from what SportyBet shows
    now (balance, open bets, today's staking from bets.csv), with the pool and goal typed when Automated mode was turned on. The next
    run stakes whether or not the unclear bet went through. If an unclear bet comes back before any run has finished normally, it stops."""
    if AUTO["recovered"]:
        return auto_note("halted", f"{reason} (it already recovered once and this came back before a run finished: stopping)", "error: unclear bet again")
    p = RUN["proc"]
    if p and p.poll() is None:  # the halted bot waits at its prompt, and its browser holds the profile money.py needs
        if not AUTO["closing"]:
            AUTO["closing"] = time.time()
            alog("UNCLEAR BET: closing the bot, then rebuilding the money session from SportyBet")
            try:
                p.stdin.write("\n")
                p.stdin.flush()
            except OSError:
                pass
        elif time.time() - AUTO["closing"] > 60:
            p.kill()
        return
    AUTO["closing"] = 0
    if os.path.exists(money.FILE):
        os.remove(money.FILE)
    job("recovered", "money.py", *money_args(AUTO["margs"]), "--clamp")


def settled(j):
    """The refresh has ended: halt, wait for tomorrow, or go on as `then` says. Anything unclear halts."""
    if j["then"] == "recovered":  # money.py start has rebuilt the session (or said why not)
        if j["p"].returncode:
            last = open("money.log", encoding="utf-8", errors="replace").read().strip().splitlines()
            return auto_note("halted", f"could not rebuild the money session after an unclear bet: {last[-1] if last else 'money.py start failed'}", "error: recovery failed")
        AUTO["recovered"] = True
        return auto_note("idle", hist="unclear bet: money session rebuilt from SportyBet", wait=0)
    if j["p"].returncode:
        last = open("money.log", encoding="utf-8", errors="replace").read().strip().splitlines()
        errors.record(last[-1] if last else "My Bets read failed", "automated")
        return auto_note("idle", hist="My Bets read failed, retrying", wait=120)
    if j["check"]:  # the log-in check before a run: a login problem never halts Automated mode, it just waits and tries again
        m = re.search(r"STATE (in|out|unknown)", open("money.log", encoding="utf-8", errors="replace").read())
        ACC["state"] = m[1] if m else "unknown"
        if ACC["state"] == "out":
            ACC["why"] = (re.search(r"^WHY (.+)$", open("money.log", encoding="utf-8", errors="replace").read(), re.M) or [0, ""])[1]
            return relogin_wait("logged out of SportyBet")
        if ACC["state"] != "in":
            return relogin_wait("could not reach SportyBet")
        if AUTO["lfails"]:
            session.note("Logged in: Automated mode carries on")
        AUTO["lfails"], ACC["why"] = 0, ""
        if AUTO["money"]:
            return job("launch")  # read My Bets next: settles slips, runs the balance guard, then settled() decides
        launch(prepare(AUTO["body"]), auto=True)
        return auto_note("running")
    d, o = money.decide(None, rules.load()["slip"]["min_total_odds"], money.MAX_AGE), AUTO["opts"]
    if d["action"] == "halt" and login_trouble(d["why"]) and not d["why"].startswith(money.UNSURE):
        return relogin_wait("logged out or no connection while reading My Bets")  # the next try logs in first, then reads My Bets again
    if d["action"] == "halt":
        return recover(d["why"]) if unsure(d["why"]) else auto_note("halted", d["why"], "error: " + d["why"])
    if d["action"] == "done":
        return auto_note("cap", d["why"], "done: " + d["why"], midnight())
    if j["then"] != "launch":
        return auto_note(*j["then"])
    if d["action"] == "wait":
        return auto_note("idle", hist="waiting: " + d["why"], wait=o["idle_no_stake_min"] * 60)
    launch(prepare(AUTO["body"]), auto=True, money=True)
    auto_note("running")


def auto_note(state, reason=None, hist=None, wait=0, log=True):
    """log=False for halts that pump() has already logged from the bot's own output."""
    AUTO.update(state=state, reason=reason, next_at=time.time() + wait, total=wait, why=errors.explain(reason) if state == "halted" else None,
                fin_at=time.time(), login=bool(hist) and hist.startswith(("signing back in", "waiting for the connection")),
                noskip=bool(hist) and hist.startswith(("waiting", "bot crashed", "could not", "My Bets read", "unclear", "signing back in")))  # these waits are not about the odds: watch_ready leaves them alone
    if state == "halted" and log:
        errors.record(reason, "automated")
    if hist and not (AUTO["hist"] and AUTO["hist"][-1][1] == hist):  # the same retry message again and again is shown once
        AUTO["hist"] = (AUTO["hist"] + [[time.strftime("%H:%M"), hist]])[-5:]
    alog({"idle": f"SIGNING BACK IN ({hist.split(': ', 1)[-1]}{', ' + reason if reason else ''}): next try in {clock(wait)}" if AUTO["login"] else f"IDLE after {hist}: no browser open, next run in {clock(wait)}", "cap": f"DAILY CAP REACHED: {reason}, back in {clock(wait)}",
          "window": f"WAITING FOR WINDOW ({reason})", "settling": "SETTLING: reading My Bets and the balance", "running": "RUNNING: run started", "halted": f"HALTED, Automated mode stopped: {reason}"}[state])


def auto_finish(code):
    """Classify a finished run from the bot's exit code and what pump() read from its log. Anything unclear is an error."""
    with LOCK:
        ph, placed, none, last = ST["phase"], ST["placed"], ST["nogames"], (OUT[-1] if OUT else "")
    o, dry = AUTO["opts"], rules.load()["slip"]["dry_run"]
    fin = settle if AUTO["money"] else auto_note
    if code == 0:
        AUTO["recovered"] = False  # a run finished normally: a recovery is allowed again
    if code != 0 and login_trouble(last) and "Not sure a bet was placed" not in last:
        return relogin_wait("logged out during a run")
    if code != 0 and not placed and ph != "halted":  # crashed before staking anything (slow network, page load): try again soon
        return auto_note("idle", hist=f"bot crashed (code {code}), retrying", wait=60)
    if code != 0:
        return auto_note("halted", f"the bot exited with code {code}: {last}", f"error: exit code {code}", log=False)
    if placed or ph == "ready":
        return fin("idle", hist="staked (dry run)" if dry else "staked", wait=o["idle_after_stake_min"] * 60)
    if none:
        return fin("idle", hist="no games", wait=o["idle_no_stake_min"] * 60)
    if last.startswith("MONEY "):  # the plan had nothing to stake (MONEY WAIT / MONEY DONE): not an error
        return fin("idle", hist="nothing to stake", wait=o["idle_no_stake_min"] * 60)
    if ph == "stopped":  # "max_slips_per_day reached" with nothing placed
        return fin("cap", "max_slips_per_day reached: waiting for tomorrow", "daily cap", midnight())
    auto_note("halted", f"the run ended without a clear result: {last}", "error: unclear end")


def midnight():
    return (datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp() - time.time()


def auto_tick():
    with CTL:
        s, now = AUTO["state"], datetime.now()
        if s not in AUTO_ON:
            return
        p = RUN["proc"]
        if s == "settling":
            j = AUTO["job"]
            if j["p"].poll() is None:
                if time.time() - j["t"] > 420:
                    j["p"].kill()  # a hung read: the next second it ends with a non-zero code and halts
                return
            try:
                return settled(j)
            except Exception as ex:
                return auto_note("halted", f"could not go on after reading My Bets: {ex}", f"error: {ex}")
        if s == "running":
            with LOCK:
                ph, halt, done = ST["phase"], ST["halt"], ST["done"]
            if ph == "halted":  # a halted bot stays alive at its prompt: stop the loop now, leave its browser open
                if unsure(halt):  # ...except when it only does not know whether a bet went through: close it and rebuild
                    return recover(halt)
                if login_trouble(halt):  # logged out / no connection: close it, then sign back in and carry on (never a halt)
                    if p and p.poll() is None:
                        if not AUTO["closing"]:
                            AUTO["closing"] = time.time()
                            alog("LOGGED OUT: closing the bot, then signing back in")
                            try:
                                p.stdin.write("\n")
                                p.stdin.flush()
                            except OSError:
                                pass
                        elif time.time() - AUTO["closing"] > 60:
                            p.kill()
                        return
                    AUTO["closing"] = 0
                    return relogin_wait("logged out during a run")
                return auto_note("halted", f"the bot halted: {halt}", f"error: {halt}", log=False)
            if (p and p.poll() is None) or not done:
                return
            return auto_finish(p.returncode)
        if time.time() < AUTO["next_at"]:
            return
        try:
            cfg, o = rules.load(), AUTO["opts"]
            if cfg["auto"]["risk_limits"] and bot.slips_today() >= cfg["slip"]["max_slips_per_day"]:
                auto_note("cap", f"max_slips_per_day ({cfg['slip']['max_slips_per_day']}) reached: waiting for tomorrow", wait=midnight())
            elif not rules.in_window(o, now.hour * 60 + now.minute):
                auto_note("window", f"active hours {o['window_from']}-{o['window_to']}", wait=1)
            elif AUTO["dry"] and not cfg["slip"]["dry_run"]:
                raise ValueError("dry_run was switched off while Automated mode was on: turn it off and on again to confirm live betting")
            elif not session.net_ok():  # no connection: do not open a browser on it, look again in a few seconds
                session.note("Automated mode: no connection to SportyBet, looking again in 15 s", once=True)
                auto_note("idle", "SportyBet is not reachable", "waiting for the connection", wait=15)
            else:
                job("check", "login.py", "--check")  # settled() goes on from here
        except Exception as ex:
            auto_note("halted", f"could not start a run: {ex}", f"error: {ex}")


READY_EVERY, READY_GAP = 10, 60  # seconds: how often idle Automated mode re-reads the odds, and the least time between the end of a run and the next early start


def ready_now(body):
    """The Analytics tab's "can the bot bet right now?" for one run's choices: the best slip the bot could build from live matches
    it has not already staked on. (n legs, total odds); ready = at least one leg and total >= min_total_odds. Network: the big feeds."""
    cfg = rules.load()
    S, safe, edits = {n: x for n, x in cfg["sports"].items() if x.get("enabled")}, bool(body.get("safe")), {}
    feeds = dict(zip(S, POOL.map(lambda n: bot.scanner.fetch(bot.big_feed(S[n]))[0], S)))
    seen, legs = set(staked.load()), []
    for n in S:
        legs += [l for r in rules.active_all(S[n], safe, edits.get(n)) for l in avail_legs(feeds[n], n, S[n], r) if l["match"] not in seen]
    reach = slip_reach(list({l["match"]: l for l in legs[::-1]}.values())[::-1], cfg["slip"]["max_legs"])  # a match two sets both take counts once
    return reach["n"] > 0 and reach["t"] >= cfg["slip"]["min_total_odds"], reach


def watch_ready():
    """While Automated mode is idle (counting down between runs), re-read the odds every few seconds. The moment the bot could build
    a qualifying slip, the countdown is cut to zero: the idle timer is only for when nothing qualifies. After a run, the same check
    means a slip that is already available starts the next run at once (READY_GAP s after the last one, so a run that finds nothing
    is not repeated in a loop). The active hours, the daily cap and the dry_run guard are still checked by auto_tick."""
    while True:
        time.sleep(READY_EVERY)
        try:
            with CTL:
                body = AUTO["state"] == "idle" and not AUTO["noskip"] and AUTO["next_at"] - time.time() > 1 and AUTO["body"]
                gap = time.time() - AUTO["fin_at"] >= READY_GAP
            if not body or not gap:
                continue
            ok, reach = ready_now(body)  # network: outside the lock
            with CTL:
                if ok and AUTO["state"] == "idle" and not AUTO["noskip"] and AUTO["next_at"] - time.time() > 1:
                    AUTO["next_at"] = 0
                    alog(f"READY: {reach['n']} qualifying leg(s), total odds x{reach['t']:.2f}: idle timer skipped, running now")
        except Exception as ex:
            print(f"[{time.strftime('%H:%M:%S')}] readiness check error: {type(ex).__name__}: {ex}")


def scheduler():
    while True:
        try:
            auto_tick()
            maybe_auto_relogin()  # independent of Automated mode and of any tab being open: see LOGIN_CHECK_EVERY
        except Exception as ex:
            print(f"[{time.strftime('%H:%M:%S')}] scheduler error: {type(ex).__name__}: {ex}")
            errors.record(f"scheduler error: {type(ex).__name__}: {ex}", "app")
        s = AUTO["state"]
        if s in ("idle", "cap", "window"):  # a live status line on this terminal while nothing is running
            more = f" · next {'try' if AUTO['login'] else 'run'} in {clock(AUTO['next_at'] - time.time())}" if s != "window" else ""
            print("\r" + f"[AUTO] {'SIGNING BACK IN' if AUTO['login'] else s.upper()}{more}  (Ctrl+C quits the dashboard)".ljust(90), end="", flush=True)
        time.sleep(1)


def close(_):
    p = RUN["proc"]
    if not (p and p.poll() is None):
        raise ValueError("the bot is not running")
    p.stdin.write("\n")  # Enter at "Check the betslip, then press Enter to close..."
    p.stdin.flush()
    return {"ok": True}


def get_config():
    c = rules.normalize(json.load(open(rules.settings_path())))  # profile/config.json, or the shipped defaults until the first save
    c["auto"] = {**rules.AUTO_DEFAULT, **c.get("auto", {})}  # a config.json from before Automated mode gets the defaults
    return c


def get_defaults():
    c = rules.normalize(json.load(open("config.default.json")))
    c["auto"] = {**rules.AUTO_DEFAULT, **c.get("auto", {})}  # so "Restore defaults" also resets max_open_pct
    return c


LOGIN_CHECK_EVERY = 300  # how often the scheduler checks the SportyBet login by itself, with or without a tab open or the bot running (3-5 min: often enough to catch a logout quickly, rare enough not to hammer SportyBet)


def login_interval():
    """Seconds between background login checks: LOGIN_CHECK_EVERY while all is well, but after a failed sign-in the retry follows the
    same schedule as Automated mode (30, 60, 120, 240, then 300 s), so a logout is fixed within moments, not minutes."""
    return LOGIN_CHECK_EVERY if ACC["state"] == "in" or not ACC["fails"] else min(RELOGIN_RETRY * 2 ** (ACC["fails"] - 1), 300)


def login_check_due():
    """Nothing else is using the shared browser profile, there is a saved login to try, and it has been a while
    since the last attempt (success or failure): time to check (and if needed, log back in) again by itself."""
    bot_on = bool(RUN["proc"] and RUN["proc"].poll() is None)
    return (session.has_creds() and not (ACC["trying"] or ACC["proc"] or bot_on or AUTO["state"] in AUTO_ON)
            and time.time() - ACC["tried"] > login_interval())


def maybe_auto_relogin():
    """Called from the Account tab's own poll AND from the scheduler every second, so the check runs on a timer
    even with no tab open and no run happening. Skipped on a visibly bad connection: no point opening a browser
    on it, and it'll be checked again at the next tick."""
    if login_check_due():
        if session.net_ok():
            ACC.update(trying=True, tried=time.time(), why="")
            if ACC["state"] != "in":
                session.note(f"Sign-in try {ACC['fails'] + 1} started")
            threading.Thread(target=auto_relogin, daemon=True).start()
        else:  # no connection: do not open a browser on it, look again in 15 s
            session.note("No connection to SportyBet: not opening a browser, looking again in 15 s", once=True)
            ACC["tried"] = time.time() - login_interval() + 15


def next_try():
    """Seconds until the next background sign-in try, or None when none is waiting."""
    bot_on = bool(RUN["proc"] and RUN["proc"].poll() is None)
    if session.has_creds() and ACC["state"] != "in" and not ACC["trying"] and not bot_on and AUTO["state"] not in AUTO_ON:
        return max(0, round(ACC["tried"] + login_interval() - time.time()))


def signin_info():
    """For the page's title, tags and Sign-in tab: is a sign-in try running now, or is the next one waiting? (Automated mode's own wait
    counts too.) "wait" is seconds; "fails" the failed tries in a row; "why" the last reason."""
    wait = max(0, round(AUTO["next_at"] - time.time())) if AUTO["login"] and AUTO["state"] == "idle" else next_try() if ACC["fails"] else None
    trying = session.signing()
    return {"on": trying or wait is not None, "trying": trying, "wait": wait, "fails": max(ACC["fails"], AUTO["lfails"]), "why": ACC["why"], "creds": session.has_creds()}


def signin(_=None):
    return {"info": signin_info(), "story": session.story()}


def account():
    """The Run > Account tab: is the log-in window open, and the last known state of the SportyBet login."""
    p = ACC["proc"]
    if p and p.poll() is not None:  # the window closed: exit code 0 = logged in
        ACC.update(proc=None, state="in" if p.returncode == 0 else ACC["state"])
    maybe_auto_relogin()
    return {"state": ACC["state"], "why": ACC["why"], "trying": ACC["trying"], "read": ACC["read"], "creds": session.has_creds(),
            "next_in": next_try(), "logging": bool(ACC["proc"]), "bot": bool(RUN["proc"] and RUN["proc"].poll() is None)}


def account_creds(b):
    session.save_creds(b.get("phone", ""), b.get("password", ""))
    return {"ok": True}


def account_busy():
    a = account()
    if a["bot"]:
        raise ValueError("the bot is running: stop it first (it uses the same browser profile)")
    if AUTO["state"] in AUTO_ON or (AUTO["job"] and AUTO["job"]["p"].poll() is None):
        raise ValueError("Automated mode is on or reading My Bets: turn it off first")
    return a


def account_login(_):
    with CTL:
        if account_busy()["logging"]:
            return {"ok": True}
        try:
            socket.create_connection(("127.0.0.1", bot.CDP_PORT), timeout=0.5).close()
        except OSError:
            pass
        else:
            raise ValueError(f"a browser is still open on port {bot.CDP_PORT}: close it first")
        ACC["proc"] = subprocess.Popen([sys.executable, "login.py"], stdout=open("login.log", "w"), stderr=subprocess.STDOUT,
                                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return {"ok": True}


def login_py(flag):
    """Run `login.py <flag>` (it opens its own browser) and return what it printed."""
    if account_busy()["logging"]:
        raise ValueError("finish or cancel the log-in window first")
    return subprocess.run([sys.executable, "login.py", flag], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=150,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout


def account_check(how=None):
    """Check the login; logged out + saved phone and password = log back in (login.py --check does it)."""
    if ACC["trying"] and how != "auto":
        raise ValueError("logging back in already: wait a moment")
    was, out = ACC["state"], login_py("--check")
    m, w = re.search(r"STATE (in|out|unknown)", out), re.search(r"^WHY (.+)$", out, re.M)
    ACC.update(state=m[1] if m else "unknown", why=w[1] if w and (m and m[1] != "in") else "")
    ACC["fails"] = 0 if ACC["state"] == "in" else ACC["fails"] + 1
    if ACC["state"] != "in":
        session.note(f"Not logged in ({ACC['why'] or ACC['state']}). Next try in {clock(login_interval())}")
    elif was != "in":
        session.note("Logged in: back to normal")
    return account()


def auto_relogin():
    try:
        account_check("auto")
    except Exception as ex:
        ACC["why"] = str(ex)
        ACC["fails"] += 1
    finally:
        ACC["trying"] = False


def account_balance(_):
    """Read my balance: the balance and open bets, kept (with the time) until the next read."""
    out = login_py("--balance")
    m = re.search(r"^BALANCE (.+)$", out, re.M)
    if not m:
        raise ValueError((re.search(r"^ERROR (.+)$", out, re.M) or [0, "could not read SportyBet (see the Errors tab)"])[1])
    d = json.loads(m[1])
    ACC.update(state=d["state"], read={**d, "at": time.time()})
    return account()


def sync_results(_):
    """The Stats tab's Sync results button: `mybets.py` settles every logged slip that has no result yet (its own browser, so never
    while the bot, Automated mode or the log-in window has the profile)."""
    with CTL:
        if account_busy()["logging"]:
            raise ValueError("finish or cancel the log-in window first")
    r = subprocess.run([sys.executable, "mybets.py", "--headless"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    if r.returncode:
        raise ValueError(((r.stderr or r.stdout).strip().splitlines() or ["mybets.py failed"])[-1])
    return {"ok": True, "out": r.stdout.strip()}


def cache_clear(_):
    """The Run tab's Clear button: forget every remembered game (bets.csv and the stats are not touched)."""
    staked.clear()
    return {"ok": True}


def account_logout(_):
    if account_busy()["logging"]:
        raise ValueError("finish or cancel the log-in window first")
    subprocess.run([sys.executable, "login.py", "--logout"], capture_output=True, timeout=120, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    ACC.update(state="out", tried=0, why="")  # account() below then logs back in by itself if a phone and password are saved
    return account()


def account_cancel(_):
    if ACC["proc"] and ACC["proc"].poll() is None:
        open("LOGIN_CANCEL", "w").close()  # login.py sees it, closes its browser and exits
    return {"ok": True}


def save_config(body):
    """The settings page's Save: writes profile/config.json (same shape as the current file, validated by rules.load, previous
    file kept as config.json.bak), then reads it back to prove it is on disk. Refused while the bot runs or Automated mode is on.
    Every save and every refusal is logged (terminal, Bot terminal, and the Errors tab for failures)."""
    def failed(msg):  # logging must never hide the real reason (the disk may be the problem)
        print(f"[{time.strftime('%H:%M:%S')}] SETTINGS NOT SAVED: {msg}")
        with LOCK:
            OUT.append(f"SETTINGS NOT SAVED: {msg}")
        try:
            errors.record(f"settings not saved: {msg}", "settings")
        except Exception:
            pass
    try:
        with CTL:
            r = _save_config(body)
    except (ValueError, AssertionError) as ex:
        msg = str(ex) or type(ex).__name__
        failed(msg)
        raise ValueError(f"Nothing was saved. {msg}")
    except Exception as ex:  # disk full, no permission, ...
        msg = f"{type(ex).__name__}: {ex}"
        failed(msg)
        raise ValueError(f"Nothing was saved: the file could not be written ({msg}).")
    note = f"SETTINGS SAVED: {len(r['changes'])} change(s)" + (": " + "; ".join(r["changes"][:8]) + (" ..." if len(r["changes"]) > 8 else "") if r["changes"] else " (nothing differed)")
    print(f"[{time.strftime('%H:%M:%S')}] {note}")
    with LOCK:
        OUT.append(note)
    return r


def _flat(d, p=""):
    """{'slip': {'stake': 10}} -> {'slip.stake': 10}; a rules / safe block (one set or a list) -> 'sports.football.safe.1.min_lead'.
    Other lists are kept whole. For listing what a save changed."""
    out = {}
    for k, v in d.items():
        if k in ("rules", "safe") and p.startswith("sports."):
            for i, x in enumerate(rules.crits(v)):
                out.update(_flat(x, f"{p}{k}.{i + 1}."))
        elif isinstance(v, dict):
            out.update(_flat(v, f"{p}{k}."))
        else:
            out[f"{p}{k}"] = v
    return out


def _save_config(body):
    if RUN["proc"] and RUN["proc"].poll() is None:
        raise ValueError("The bot is running: stop it, then save.")
    if AUTO["state"] in AUTO_ON:
        raise ValueError("Automated mode is on: turn it off, then save (it reads these settings before every run).")
    old = get_config()

    def need(ok, msg):
        if not ok:
            raise ValueError(msg)
    need(isinstance(body, dict) and isinstance(body.get("slip"), dict) and isinstance(body.get("auto"), dict) and isinstance(body.get("sports"), dict), "The settings sent were incomplete: reload the page and try again.")
    need(set(body) == set(old), f"The settings have different sections than the file ({sorted(set(body) ^ set(old))}): reload the page.")
    need(set(body["sports"]) == set(old["sports"]), f"The sports list changed ({sorted(set(body['sports']) ^ set(old['sports']))}): reload the page.")
    for k, v in body["slip"].items():
        need(k in old["slip"] or k == "stake_confirmed", f"Unknown setting: slip.{k}")
        need(isinstance(v, bool) == isinstance(old["slip"].get(k, False), bool) and isinstance(v, (int, float)), f"{k}: wrong kind of value ({v!r}).")
    for n, sp in body["sports"].items():
        need(isinstance(sp, dict), f"{n}: not a valid sport block.")
        need(all(sp.get(k) == old["sports"][n].get(k) for k in ("sport_id", "page", "outcomes", "periods", "note")), f"{n}: fixed fields (sport id, page, outcomes, periods) cannot be changed here.")
        need(isinstance(sp.get("enabled"), bool), f"{n}: 'use this sport' is not on or off.")
        need(isinstance(sp.get("live"), list) and sp["live"] and all(isinstance(x, str) and x for x in sp["live"]), f"{n}: pick at least one live period.")
    os.makedirs(rules.PROFILE, exist_ok=True)
    tmp = rules.SETTINGS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(body, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    try:
        rules.load(tmp)
    except AssertionError as ex:  # rules.load states what is wrong; say which file it was
        os.remove(tmp)
        raise ValueError(f"A setting is not valid: {ex}") from None
    except BaseException:
        os.remove(tmp)
        raise
    if os.path.exists(rules.SETTINGS):  # the first save has nothing to back up: it starts from the defaults
        shutil.copyfile(rules.SETTINGS, rules.SETTINGS + ".bak")
    os.replace(tmp, rules.SETTINGS)
    back = json.load(open(rules.SETTINGS))  # prove it: what is on disk is what was sent, and it loads
    if back != json.loads(json.dumps(body)):
        raise OSError("the file on disk does not match what was sent after writing")
    rules.load()
    a, b = _flat(old), _flat(back)
    changes = [f"{k}: {a.get(k)} -> {b.get(k)}" for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
    return {"ok": True, "changes": changes, "saved_at": time.strftime("%H:%M:%S"), "file": rules.SETTINGS}


def read_bets():
    if not os.path.exists(bot.LOG):
        return []
    with open(bot.LOG, newline="") as f:
        return list(csv.DictReader(f))[-200:]


def money_state(cfg):
    """money.json plus what the plan says right now (None if there is no session). Read-only."""
    s = money.load()
    return s and {"on": AUTO["money"], "s": s, "now": money.decide(None, cfg["slip"]["min_total_odds"])}


def state():
    cfg, p = rules.load(), RUN["proc"]
    with LOCK:
        return json.dumps({
            "cfg": {"slip": cfg["slip"], "auto": cfg["auto"], "sports": {n: {"rules": s["rules"], "safe": s.get("safe"), "live": s["live"], "periods": s.get("periods", [])} for n, s in cfg["sports"].items() if s.get("enabled")}},
            "running": bool(p and p.poll() is None), "exit": p.poll() if p else None, "args": RUN["args"],
            "st": ST, "log": list(OUT)[-40:], "bets": read_bets(), "slips_today": bot.slips_today(),
            "stop": os.path.exists("STOP"),
            "cache": staked.summary(),
            "pnl": {k: v for k, v in stats.agg(stats.load()).items() if k in ("profit", "settled", "pending", "unknown")},
            "money": money_state(cfg), "signin": signin_info(),
            "auto": {"login": AUTO["login"] and AUTO["state"] == "idle", "state": "running" if AUTO["state"] == "settling" else AUTO["state"], "settling": AUTO["state"] == "settling", "reason": AUTO["reason"], "why": AUTO["why"] if AUTO["state"] == "halted" else None, "hist": AUTO["hist"], "opts": AUTO["opts"],
                     "left": max(0, round(AUTO["next_at"] - time.time())) if AUTO["state"] in ("idle", "cap") else None, "total": AUTO["total"],
                     "body": AUTO["body"] if AUTO["state"] in AUTO_ON else None}}).encode()


def scan(body):
    """Qualifying matches per sport, by the bot's own rules (normal or safe, as the page asks). One fetch round
    every 5 s, shared by every open tab; the rules are applied per request."""
    safe, edits = bool(body.get("safe")), {}  # criteria come only from Settings (profile/config.json): a page can no longer send its own
    S = {n: s for n, s in rules.load()["sports"].items() if s.get("enabled")}
    fresh = False
    with SCAN_LOCK:
        if time.time() - SCAN["t"] > 5:
            todo = [n for n in S if n not in FEEDS]
            FEEDS.update(zip(todo, POOL.map(bot.pick_feed, [S[n] for n in todo])))
            def get(n):
                try:
                    return bot.scanner.fetch(FEEDS[n])[0]
                except Exception as ex:
                    print(f"[{time.strftime('%H:%M:%S')}] {n} feed error: {ex}")
                    errors.record(f"{n} feed error: {ex}", "scanner")
                    return {"data": []}
            SCAN.update(t=time.time(), data=dict(zip(S, POOL.map(get, S))))  # raw feeds: the live periods differ per mode
            fresh = True
        raw = SCAN["data"]
    now, out, R = time.time(), {}, {}
    for n in S:
        R[n] = rules.active_all(S[n], safe, edits.get(n))
        for r in R[n]:
            rules.check(r, n, S[n])
        out[n] = bot.candidates(rules.leads(raw.get(n, {"data": []}), rules.with_live(S[n], R[n])), R[n], {}, {}, now, 99)
    if fresh:  # once per real fetch round, not per request: log for the Analytics tab (odds only when that tab asks: they need the big feeds)
        log_analytics(out, S, R, bool(body.get("odds")))
    return out


ANALYTICS = deque(maxlen=2880)  # last 4h of ticks (one every ~5s while the Scanner or Analytics tab is open)
ANALYTICS_CSV = "analytics.csv"
ANALYTICS_FIELDS = ["ts", "n", "odds_lo", "odds_hi", "odds_avg", "tot_normal", "tot_safe"]  # tot_*: total odds of the best slip the bot could build (only logged when the Analytics tab fetched odds)


def leader_odds(data, sport, r):
    """Odds of the leading side on this sport's live matches that lead by at least the rule's min_lead (odds-only sports: any lead).
    First market column, the same one the bot clicks (sport["outcomes"]). Pure, no network."""
    events = {e["eventId"]: e for t in data.get("data", []) for e in t.get("events", [])}
    odds = []
    for m in rules.leads(data, rules.with_live(sport, r)):
        if m["lead"] >= r.get("min_lead", 1):
            try:
                odds.append(float(events[m["event"]]["markets"][0]["outcomes"][sport["outcomes"][m["leader"]]]["odds"]))
            except (KeyError, IndexError, TypeError, ValueError):
                pass  # a match with no price yet is left out
    return odds


def avail_legs(data, name, sport, r):
    """Live leaders that pass the rule set r, with their real prices (big feed: the fast one has none). Pure, no network."""
    events = {e["eventId"]: e for t in data.get("data", []) for e in t.get("events", [])}
    legs = []
    for m in rules.leads(data, rules.with_live(sport, r)):
        try:
            o = events[m["event"]]["markets"][0]["outcomes"][sport["outcomes"][m["leader"]]]
            price = float(o["odds"])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if rules.qualifies({**m, "odds": price, "is_active": o.get("isActive", 1)}, r):
            legs.append({"sport": name, "match": m["match"], "odds": price, "lead": m["lead"], "minute": m["minute"]})
    return legs


def slip_reach(legs, max_legs):
    """What the bot could build from these legs: the best slip of at most max_legs (highest prices first) and its total odds (1.0 = nothing)."""
    best = sorted((l["odds"] for l in legs), reverse=True)[:max_legs]
    by = {}
    for l in legs:
        by[l["sport"]] = by.get(l["sport"], 0) + 1
    return {"n": len(legs), "t": round(prod(best), 3) if best else 1.0, "by": by}


AVAIL = {"normal": [], "safe": []}  # the matches passing each rule set at the last odds reading


def log_analytics(out, S, R, want_odds):
    """One row per real scan round: n = qualifying matches across all enabled sports; sp[sport] = its qualifying count (c) and, when
    the Analytics tab asked, the range of leader odds on its live matches (lo/hi/avg over k matches). Only the big feed has odds
    (the fast one the scan uses has none), so it is fetched per sport only then. A feed hiccup just skips that sport's odds."""
    def big(n):
        try:
            return bot.scanner.fetch(bot.big_feed(S[n]))[0]
        except Exception:
            return None
    data = dict(zip(S, POOL.map(big, S))) if want_odds else {}
    sp = {}
    for n in S:
        o = [x for r in R[n] for x in leader_odds(data[n], S[n], r)] if data.get(n) else []
        sp[n] = {"c": len(out[n]), "k": len(o), "lo": min(o) if o else None, "hi": max(o) if o else None, "avg": round(sum(o) / len(o), 3) if o else None}
    av = None
    if want_odds and all(data.get(n) for n in S):  # a sport whose feed failed would make "nothing to bet" look true: skip the round instead
        legs = {m: list({(n, l["match"]): l for n in S for r in rules.active_all(S[n], m == "safe") for l in avail_legs(data[n], n, S[n], r)}.values()) for m in ("normal", "safe")}  # a match passing two criteria counts once
        AVAIL.update(legs)
        av = {m: slip_reach(legs[m], rules.load()["slip"]["max_legs"]) for m in legs}
    row = {"ts": int(time.time()), "n": sum(v["c"] for v in sp.values()), "sp": sp, "av": av}
    ANALYTICS.append(row)
    f = sp.get("football") or {}  # analytics.csv keeps its football odds columns: older files and the hourly chart still read it
    if os.path.exists(ANALYTICS_CSV):  # a file from before the tot_* columns: rewrite it once with the new header
        with open(ANALYTICS_CSV, newline="") as fh:
            old = list(csv.DictReader(fh))
            hdr = fh.name and (old and list(old[0]) or ANALYTICS_FIELDS)
        if hdr != ANALYTICS_FIELDS:
            with open(ANALYTICS_CSV, "w", newline="") as fh:
                w = csv.DictWriter(fh, ANALYTICS_FIELDS, restval="")
                w.writeheader()
                w.writerows(old)
    fresh = not os.path.exists(ANALYTICS_CSV)
    with open(ANALYTICS_CSV, "a", newline="") as fh:
        w = csv.DictWriter(fh, ANALYTICS_FIELDS)
        if fresh:
            w.writeheader()
        w.writerow({"ts": row["ts"], "n": row["n"], "odds_lo": f.get("lo") or "", "odds_hi": f.get("hi") or "", "odds_avg": f.get("avg") or "",
                    "tot_normal": av["normal"]["t"] if av and av["normal"]["n"] else "", "tot_safe": av["safe"]["t"] if av and av["safe"]["n"] else ""})


def outlook(rows, band):
    """A straight line through the last 3 minutes of average leader odds, pushed 5 minutes ahead, read against your odds band.
    A hint, not a promise: a match joining or leaving the list moves the average too."""
    last = max((r["ts"] for r in rows), default=0)
    pts = [(r["ts"], r["avg"]) for r in rows if r.get("avg") is not None and r["ts"] >= last - 180]
    if len(pts) < 8 or pts[-1][0] - pts[0][0] < 60:
        return {"state": "wait", "urgent": False, "msg": "Collecting data: about a minute of scans is needed before a trend can be shown."}
    t, y = [(p[0] - pts[0][0]) / 60 for p in pts], [p[1] for p in pts]  # minutes, odds
    mt, my = sum(t) / len(t), sum(y) / len(y)
    slope = sum((a - mt) * (b - my) for a, b in zip(t, y)) / sum((a - mt) ** 2 for a in t)  # odds per minute
    now = my + slope * (t[-1] - mt)  # the line's value at the latest scan: steadier than the last raw point
    ss = sum((b - my) ** 2 for b in y)
    fit = 1 - sum((b - (my + slope * (a - mt))) ** 2 for a, b in zip(t, y)) / ss if ss else 1  # 1 = a clean line, 0 = noise
    in5, (lo, hi) = now + slope * 5, band
    out = {"slope": round(slope, 4), "now": round(now, 3), "in5": round(in5, 3), "urgent": False}
    if abs(in5 - now) < 0.015:
        return {**out, "state": "steady", "msg": f"Odds are steady around {now:.2f}. No rush."}
    if fit < 0.3:
        return {**out, "state": "unclear", "msg": f"Odds are moving, but too unevenly to call a direction (around {now:.2f})."}
    if slope > 0:
        if in5 > hi:
            mins = max(1, round((hi - now) / slope)) if now < hi else 1
            return {**out, "state": "rising", "urgent": True, "msg": f"Odds are climbing about {slope:+.3f} a minute and may pass your {hi:.2f} limit in about {mins} min, so matches are likely to leave your range. Stake soon."}
        return {**out, "state": "rising", "msg": f"Odds are climbing about {slope:+.3f} a minute (around {in5:.2f} in 5 min), still inside your range. More matches may qualify soon: be ready to stake."}
    if in5 < lo:
        mins = max(1, round((now - lo) / -slope)) if now > lo else 1
        return {**out, "state": "falling", "urgent": True, "msg": f"Odds are shrinking about {slope:+.3f} a minute and may fall under your {lo:.2f} minimum in about {mins} min. Stake soon if you want these matches."}
    return {**out, "state": "falling", "msg": f"Odds are shrinking about {slope:+.3f} a minute (around {in5:.2f} in 5 min). The payout on a slip is dropping: if you want today's prices, stake now."}


def analytics(body):
    """The Analytics tab for one sport (body: {"sport"}; an unknown or disabled one falls back to football, else the first enabled):
    the recent ticks, a trend outlook, plus each hour's average qualifying-match count over every day logged so far."""
    S = {n: s for n, s in rules.load()["sports"].items() if s.get("enabled")}
    sport = body.get("sport") if body.get("sport") in S else "football" if "football" in S else next(iter(S), None)
    buckets, qual = [[] for _ in range(24)], [[] for _ in range(24)]
    if os.path.exists(ANALYTICS_CSV):
        with open(ANALYTICS_CSV, newline="") as f:
            for row in csv.DictReader(f):
                try:
                    h = time.localtime(int(row["ts"])).tm_hour
                    qual[h].append(int(row["n"]))
                    if row.get("tot_" + ("safe" if body.get("safe") else "normal")):
                        buckets[h].append(float(row["tot_" + ("safe" if body.get("safe") else "normal")]))
                except (KeyError, ValueError):
                    pass
    # per hour: the total, average and peak of the accumulated (slip total) odds the bot could build, and the average qualifying matches.
    # "tot" (the sum of every reading logged in that hour) is what the bar's height shows: more and bigger opportunities make a taller bar,
    # not just a pricier one - an hour with one huge reading no longer out-ranks an hour that stayed busy all through.
    hourly = [{"tot": round(sum(b), 2) if b else None, "avg": round(sum(b) / len(b), 2) if b else None,
               "peak": round(max(b), 2) if b else None, "n": len(b),
               "q": round(sum(q) / len(q), 1) if q else None} for b, q in zip(buckets, qual)]
    live = [{"ts": r["ts"], "n": r["n"], **(r["sp"].get(sport) or {})} for r in ANALYTICS]  # n = all sports; c, k, lo, hi, avg = this sport
    r = rules.active(S[sport]) if sport else {}
    slip, mode = rules.load()["slip"], "safe" if body.get("safe") else "normal"
    last = next((x for x in reversed(ANALYTICS) if x.get("av")), None)
    reach = lambda m: last and {**last["av"][m], "ready": last["av"][m]["n"] > 0 and last["av"][m]["t"] >= slip["min_total_odds"]}
    avail = {"mode": mode, "target": slip["min_total_odds"], "max_legs": slip["max_legs"], "age": last and int(time.time() - last["ts"]),
             "modes": {m: reach(m) for m in ("normal", "safe")},
             "series": [{"ts": x["ts"], "n": x["av"][mode]["n"] if x.get("av") else None, "t": x["av"][mode]["t"] if x.get("av") else None} for x in list(ANALYTICS)[-720:]],  # the last hour
             "legs": [{**l, "in": i < slip["max_legs"]} for i, l in enumerate(sorted(AVAIL[mode], key=lambda l: -l["odds"])[:20])]}
    return {"avail": avail, "live": live, "hourly": hourly, "hour": time.localtime().tm_hour, "sports": list(S), "sport": sport,
            "min_lead": r.get("min_lead", 1), "band": r.get("odds"), "outlook": outlook(live, r["odds"]) if sport else None}


VIEW = {"jpg": None, "n": 0, "size": (1280, 720), "err": "Start the bot to see its browser.", "asked": 0.0}
COND = threading.Condition()  # wakes page requests the moment a new frame is ready
INPUT = queue.Queue(maxsize=50)


def apply(page, e):
    """Forward one click / scroll / key from the dashboard to the bot's page. Coordinates are 0..1 of the frame."""
    w, h = VIEW["size"]
    if e["type"] == "click":
        page.mouse.click(e["x"] * w, e["y"] * h)
    elif e["type"] == "wheel":
        page.mouse.move(e["x"] * w, e["y"] * h)
        page.mouse.wheel(0, e["dy"])
    elif len(e["key"]) == 1:
        page.keyboard.type(e["key"])
    else:
        page.keyboard.press(e["key"])


def publish(jpg, **kw):
    """Store a new frame (or an error) and wake every page waiting for it."""
    with COND:
        if jpg != VIEW["jpg"]:
            kw["n"] = VIEW["n"] + 1  # an identical picture keeps its number, so nothing is re-sent
        VIEW.update(jpg=jpg, **kw)
        COND.notify_all()


def drain(page):
    """Apply all queued input in order. Neighbouring scroll steps are merged into one, so a fast flick stays smooth."""
    ev = []
    while not INPUT.empty():
        e = INPUT.get_nowait()
        if e["type"] == "wheel" and ev and ev[-1]["type"] == "wheel":
            e = {**e, "dy": ev.pop()["dy"] + e["dy"]}
        ev.append(e)
    for e in ev:
        try:
            apply(page, e)
        except Exception:
            pass  # a bad key name or a page that moved on: skip it


def mirror():
    """The only thread that uses Playwright here. It attaches to the bot's Chromium over CDP, takes screenshots
    only while the phone panel is being watched, and applies queued input. The bot's own loop is not involved."""
    with sync_playwright() as p:
        page = None
        while True:
            try:
                if not any(q and q.poll() is None for q in (RUN["proc"], ACC["proc"])):  # the bot or the log-in window
                    page = None
                    publish(None, err="Start the bot to see its browser.")
                elif time.time() - VIEW["asked"] > 3:  # nobody is looking: leave the bot's browser alone
                    publish(None, err="Connecting…")
                else:
                    if page is None:
                        pages = [pg for c in p.chromium.connect_over_cdp(f"http://127.0.0.1:{bot.CDP_PORT}").contexts for pg in c.pages]
                        page = next((pg for pg in pages if "sportybet" in pg.url), pages[0])
                    drain(page)
                    publish(page.screenshot(type="jpeg", quality=int(os.environ.get("DASH_JPEG_Q", 90))),
                            size=tuple(page.evaluate("[innerWidth, innerHeight]")), err=None)
            except Exception as ex:
                page = None
                publish(None, err=f"Waiting for the bot's browser ({type(ex).__name__})")
            time.sleep(float(os.environ.get("DASH_FRAME_S", 0.12)) if VIEW["jpg"] else 0.5)  # about 8 frames a second at most


def send_input(e):
    t = e.get("type")
    if t not in ("click", "wheel", "key"):
        raise ValueError("bad input")
    if t == "key":
        e = {"type": t, "key": str(e.get("key", ""))[:20]}
    else:
        clamp = lambda v: min(1.0, max(0.0, float(v)))
        e = {"type": t, "x": clamp(e["x"]), "y": clamp(e["y"]), "dy": float(e.get("dy", 0))}
    try:
        INPUT.put_nowait(e)
    except queue.Full:
        pass
    return {"ok": True}


class H(BaseHTTPRequestHandler):
    def reply(self, code, body, ctype="application/json", extra=None):
        b = body if isinstance(body, bytes) else json.dumps(body).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(b)))
            for k, v in (extra or {}).items():
                self.send_header(k, str(v))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page was closed or reloaded before the answer arrived: not an error

    def run(self, fn):
        try:
            self.reply(200, fn())
        except (ValueError, AssertionError) as ex:
            self.reply(400, {"error": str(ex)})
        except Exception as ex:
            raw = f"{type(ex).__name__}: {ex}"
            errors.record(raw, "app")
            self.reply(500, {"error": raw, "plain": errors.explain(raw)})

    def do_GET(self):
        if self.headers.get("Host") not in HOSTS:
            return self.reply(403, {"error": "forbidden"})
        if self.path == "/":
            return self.reply(200, Path("index.html").read_bytes(), "text/html; charset=utf-8")
        if self.path.startswith("/api/frame"):
            VIEW["asked"] = time.time()
            after = int(parse_qs(urlsplit(self.path).query).get("after", ["-1"])[0])
            with COND:  # long-poll: wait up to 1 s for a newer frame instead of the page asking again and again
                COND.wait_for(lambda: VIEW["n"] > after or not VIEW["jpg"], timeout=1)
                jpg, n, (w, h) = VIEW["jpg"], VIEW["n"], VIEW["size"]
            return self.reply(200, jpg, "image/jpeg", {"X-Frame": n, "X-Size": f"{w}x{h}"}) if jpg else self.reply(503, {"error": VIEW["err"]})
        fn = {"/api/state": state, "/api/config": get_config, "/api/defaults": get_defaults, "/api/errors": errors.listing, "/api/stats": stats.report, "/api/account": account, "/api/signin": signin}.get(self.path)
        self.run(fn) if fn else self.reply(404, {"error": "not found"})

    def do_POST(self):
        host, origin = self.headers.get("Host"), self.headers.get("Origin")
        if host not in HOSTS or (origin and origin not in ("http://" + host, "https://" + host)) or self.headers.get("Content-Type") != "application/json":
            return self.reply(403, {"error": "forbidden"})  # other websites can't drive the bot through your browser
        fn = {"/api/start": start, "/api/stop": stop, "/api/auto": auto, "/api/auto_wait": auto_wait, "/api/close": close, "/api/analytics": analytics, "/api/account_login": account_login, "/api/account_creds": account_creds, "/api/account_check": account_check, "/api/account_balance": account_balance, "/api/account_cancel": account_cancel, "/api/account_logout": account_logout, "/api/sync": sync_results, "/api/cache_clear": cache_clear, "/api/input": send_input, "/api/scan": scan, "/api/money_preview": money_preview, "/api/config": save_config, "/api/errors/clear": lambda _: errors.clear()}.get(self.path)
        if not fn:
            return self.reply(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        self.run(lambda: fn(json.loads(self.rfile.read(n) or b"{}")))

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=mirror, daemon=True).start()
    threading.Thread(target=scheduler, daemon=True).start()
    threading.Thread(target=watch_ready, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(f"Dashboard: http://127.0.0.1:{PORT}  (Ctrl+C quits the dashboard only; a running bot keeps going until STOP)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
