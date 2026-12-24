#!/usr/bin/env python3
"""Turns the dashboard's state into a few plain notifications. The SportyBot app reads them from ~/notify.tsv.
Run it in Termux (not inside Debian). Stdlib only."""
import json, os, time, urllib.request

URL = "http://127.0.0.1:8765/api/state"
OUT = os.path.expanduser("~/notify.tsv")
EVERY = int(os.environ.get("EVERY", 10))   # seconds between checks
DEAD_AFTER = 120                           # seconds without an answer before "not responding"


def send(kind, title, text=""):
    line = "\t".join(" ".join(str(x).split())[:200] for x in (kind, title, text))
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def get():
    with urllib.request.urlopen(URL, timeout=8) as r:
        return json.load(r)


def status_line(s):
    a = s.get("auto") or {}
    st = s.get("st") or {}
    if s.get("running"):
        if st.get("legs") and st.get("total"):
            text = f"Building a slip · {st['total']} odds so far"
        elif st.get("nogames"):
            text = "No slip yet · still searching"
        else:
            text = "Bot is running · looking for games"
    elif a.get("state") == "cap":
        text = "Daily limit reached · resumes tomorrow"
    elif a.get("state") in ("running", "idle", "window"):
        text = "Waiting for the next check"
    else:
        text = "Ready"
    dry = (s.get("cfg", {}).get("slip") or {}).get("dry_run")
    return ("Dry run · " if dry else "") + text


def alerts(s, prev):
    """(title, text) for everything that newly happened since the last look."""
    out = []
    a, st = s.get("auto") or {}, s.get("st") or {}
    dry = (s.get("cfg", {}).get("slip") or {}).get("dry_run")
    for b in s.get("bets") or []:
        if b.get("ts") not in prev["stamps"]:
            amount = f"₦{b.get('stake')} at {b.get('total_odds')} odds"
            out.append(("🧪 Dry run", "Would stake " + amount) if dry else ("✅ Bet placed", amount))

    halt = st.get("halt") if st.get("phase") == "halted" else None
    stopped = a.get("state") == "halted" and prev["auto"] != "halted"
    crashed = prev["running"] and not s.get("running") and s.get("exit") not in (0, None) and a.get("state") == "off"
    if stopped:
        why = a.get("why") or {}
        reason = why.get("title") if why.get("id") not in (None, "unknown") else a.get("reason")
        out.append(("🛑 Bot stopped", reason or halt or "See the dashboard"))
    elif halt and halt != prev["halt"]:
        out.append(("🛑 Bot stopped", halt))
    elif crashed:
        out.append(("🛑 Bot stopped", "It closed unexpectedly. See the dashboard"))

    if a.get("state") == "cap" and prev["auto"] != "cap":
        out.append(("🎯 Daily limit reached", "No more slips today"))

    # "MONEY WAIT:" / "MONEY DONE:" lines say why nothing can be staked (pool, daily or open-bet limits)
    money = next((l for l in reversed(s.get("log") or []) if str(l).startswith(("MONEY WAIT", "MONEY DONE"))), None)
    if money and money != prev["money"] and not s.get("running"):
        out.append(("⏸️ Nothing to stake", money.split(":", 1)[-1].strip()))

    fails = (s.get("signin") or {}).get("fails") or 0
    if fails >= 3 and prev["fails"] < 3:
        out.append(("🔑 Sign-in needed", "SportyBet sign-in keeps failing"))

    now = {"stamps": prev["stamps"] | {b.get("ts") for b in s.get("bets") or []}, "running": bool(s.get("running")),
           "halt": halt, "auto": a.get("state"), "fails": fails, "money": money or prev["money"]}
    return out, now


def first_look(s):
    """Remember what already happened, so only new things alert."""
    blank = {"stamps": set(), "running": False, "halt": None, "auto": None, "fails": 0, "money": None}
    return alerts(s, blank)[1]


def main():
    prev, shown, dead, last_ok = None, None, False, time.time()
    while True:
        try:
            s = get()
        except Exception:
            if not dead and time.time() - last_ok > DEAD_AFTER:
                dead, shown = True, None
                send("alert", "⚠️ Bot not responding", "Open SportyBot and tap Start")
            time.sleep(EVERY)
            continue
        last_ok, dead = time.time(), False
        if prev is None:
            prev = first_look(s)
        else:
            new, prev = alerts(s, prev)
            for title, text in new:
                send("alert", title, text)
        line = status_line(s)
        if line != shown:
            shown = line
            send("status", line)
        time.sleep(EVERY)


if __name__ == "__main__":
    main()
