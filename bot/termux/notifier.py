#!/usr/bin/env python3
"""Watches the Redline dashboard and sends Android notifications through Termux:API.
Run it in Termux (not inside Debian). Stdlib only."""
import json, os, subprocess, time, urllib.request

URL = "http://127.0.0.1:8765/api/state"
EVERY = int(os.environ.get("EVERY", 10))   # seconds between checks
DEAD_AFTER = 120                           # seconds without an answer before "not responding"


def notify(title, text, nid, loud=True, ongoing=False):
    cmd = ["termux-notification", "--id", str(nid), "--title", title, "--content", text]
    if ongoing:
        cmd += ["--ongoing", "--alert-once", "--priority", "low"]
    elif loud:
        cmd += ["--priority", "high", "--sound", "--vibrate", "300,200,300"]
    try:
        subprocess.run(cmd, timeout=20)
    except Exception as ex:
        print("notify failed:", ex, flush=True)


def get():
    with urllib.request.urlopen(URL, timeout=8) as r:
        return json.load(r)


def main():
    seen, prev, status, dead = None, {}, None, False
    last_ok, nid = time.time(), 100
    notify("SportyBot notifier started", "Watching the dashboard.", 7, loud=False)
    while True:
        try:
            s = get()
        except Exception:
            if not dead and time.time() - last_ok > DEAD_AFTER:
                dead = True
                notify("Dashboard not responding", "Open Termux and run sporty-start.sh", 4)
            time.sleep(EVERY)
            continue
        last_ok = time.time()
        if dead:
            dead = False
            notify("Dashboard is back", "Responding again.", 4, loud=False)

        dry = (s.get("cfg", {}).get("slip") or {}).get("dry_run")
        bets = s.get("bets") or []
        stamps = {b.get("ts") for b in bets}
        if seen is None:
            seen = stamps                       # first look: remember what exists, notify only about new ones
        else:
            for b in bets:
                if b.get("ts") not in seen:
                    nid += 1
                    what = "Dry-run slip" if dry else "Bet placed"
                    notify(f"{what} @ {b.get('total_odds')}", f"Stake {b.get('stake')} · {(b.get('legs') or '').replace(';', ', ')}", nid)
            seen |= stamps

        running, code = bool(s.get("running")), s.get("exit")
        if prev.get("running") and not running:
            if code not in (0, None):
                notify("Bot crashed", f"Exit code {code}. Check the dashboard.", 2)
            else:
                notify("Bot run finished", "The run ended normally.", 2, loud=False)

        st = s.get("st") or {}
        halt = st.get("halt") if st.get("phase") == "halted" else None
        if halt and halt != prev.get("halt"):
            notify("Bot halted", str(halt)[:200], 3)

        a = s.get("auto") or {}
        if a.get("state") == "halted" and prev.get("auto") != "halted":
            notify("Automated mode stopped", str(a.get("reason") or "See the dashboard.")[:200], 6)

        fails = (s.get("signin") or {}).get("fails") or 0
        if fails >= 3 and prev.get("fails", 0) < 3:
            notify("SportyBet sign-in keeps failing", f"{fails} tries in a row. Check the Sign-in tab.", 5)

        line = f"{'DRY RUN · ' if dry else ''}{'bot running' if running else 'bot idle'} · auto {a.get('state') or 'off'} · slips today {s.get('slips_today')}"
        if line != status:
            status = line
            notify("SportyBot", line, 1, ongoing=True)

        prev = {"running": running, "halt": halt, "auto": a.get("state"), "fails": fails}
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
