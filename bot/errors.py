"""Plain-language errors for the dashboard. Stdlib only.
CATALOG turns a raw error line into "what happened / what to do"; record() keeps the log in profile/errors.jsonl
(private: profile/ is git-ignored). Only dashboard.py writes it, so one lock is enough.
Add a new kind of error by adding one CATALOG row: first match wins, UNKNOWN catches the rest."""
import json, os, re, threading, time

FILE = os.path.join("profile", "errors.jsonl")
KEEP, MERGE_S = 300, 600  # records kept; the same kind of error within 10 minutes is counted (x5), not listed again
LOCK, ITEMS = threading.Lock(), None
NET = r"timed out|timeout|handshake|connection\s*(?:was\s*)?(?:reset|aborted|refused|error)|max retries|getaddrinfo|name or service|temporary failure|disconnected|\bssl\b|urlopen error|net::err|winerror 100(?:48|53|54|60|61)"

# (id, pattern, handled by the bot itself, title, what happened, what to do)
CATALOG = [
    ("settings_not_saved", r"^settings not saved", False, "Settings were not saved",
     "The Save button on the Settings page did not change anything: your previous settings are still the ones in use. The technical details say which setting was refused or why the file could not be written.",
     "Open Settings, fix the setting named in the technical details (or stop the bot / turn Automated mode off if that is the reason), then Save again. If the file could not be written, check the disk space and that profile/ is not read-only."),
    ("crash", r"exited with code \d+", False, "The bot stopped unexpectedly",
     "The bot program ended with an error before its run was finished. The technical details say why; it is often a slow connection or SportyBet changing a page.",
     "Open the Bets tab to see whether a slip was placed, then run again. In Automated mode, if nothing was staked, it tries again by itself after a minute. If it keeps happening, copy the technical details."),
    ("unclear_end", r"ended without a clear result", False, "The run ended in a way the bot did not recognise",
     "The bot finished, but its last message was not a normal ending, so Automated mode stopped to be safe.",
     "Check the Bets tab and SportyBet's bet history to see whether a slip was placed, then turn Automated mode on again."),
    ("dry_run_off", r"dry_run was switched off", False, "Live betting was switched on while Automated mode was running",
     "Automated mode was started as a dry run, then the setting was changed to real bets. It stopped so real money is never staked by surprise.",
     "Turn Automated mode off and on again to confirm that you want live betting."),
    ("tab_slow", r"tab click failed", True, "A sports tab was slow to open",
     "The page did not respond to the bot's click in time, so the bot reloaded the page.",
     "Nothing to do: the bot carries on by itself. Frequent repeats mean the internet or SportyBet is slow."),
    ("busy_popup", r"popup kept appearing|after a busy popup", False, "SportyBet may or may not have accepted your last bet",
     "SportyBet kept saying a bet was already being processed, so the bot cannot tell whether it went through. It stopped on purpose.",
     "Open SportyBet's bet history and check before running again. Do not run the bot until you know."),
    ("not_confirmed", r"no confirmation, but the slip is gone", False, "The bot is not sure a bet went through",
     "SportyBet never showed a confirmation, but the slip disappeared. The bot counted it as placed.",
     "Check SportyBet's bet history. In money mode, the next My Bets read checks it for you."),
    ("not_confirmed_ok", r"no confirmation and the slip is untouched", True, "SportyBet did not confirm the bet",
     "No confirmation appeared and the slip was still there, untouched, so nothing was sent.",
     "Nothing to do: the bot treats it as not placed and looks for matches again."),
    ("not_placed", r"could not place", True, "A bet could not be placed this time",
     "The Place Bet button did not respond in time. Nothing was sent.",
     "Nothing to do: the bot looks for matches again. If it repeats, the internet or SportyBet is slow."),
    ("no_rows", r"no match rows", False, "A sports page showed no matches",
     "The bot opened the page but no matches appeared in 15 seconds. The page may be empty, still loading, or laid out differently. No bet was at risk.",
     "Look at the phone view on the Run tab. Run again later, or untick that sport."),
    ("lost_legs", r"betslip lost its legs", False, "Mixing sports on one slip did not work",
     "Moving to another sport emptied the betslip, so the bot stopped. No bet was at risk.",
     "Run one sport at a time: pick a single sport on the Run tab."),
    ("logged_out", r"not logged in|logged out|--login", False, "You are logged out of SportyBet",
     "The bot opened SportyBet but it asked for a login.",
     "Open Run > Account in the dashboard and log in, then try again."),
    ("browser", r"user data directory|ProcessSingleton|Failed to launch|browser has been closed|still open on port", False, "The bot's browser could not start",
     "Another bot or My Bets browser window is probably still open and is holding the saved login.",
     "Close any leftover bot or SportyBet browser windows, wait a few seconds, then run again."),
    ("mybets_check", r"in neither Open Bets nor Bet History|check it by hand|cannot read open bet|Open Bets says", False, "A slip's result could not be confirmed",
     "The bot could not match one of its slips with what SportyBet shows, so the money plan stopped.",
     "Open SportyBet > My Bets, check that slip by hand, then start the money plan again."),
    ("mybets_read", r"My Bets could not be read|My Bets read failed|Open Bets page|Bet History|could not open https?://", True, "SportyBet's My Bets page could not be read",
     "The page did not load or was not readable, usually because the internet is slow or you are logged out. The bot retries by itself.",
     "Nothing to do if it was brief. If it keeps happening, check your internet and that you are logged in (py mybets.py --login)."),
    ("money_plan", r"balance not read in the last|no money session|money\.py", False, "The money plan needs your attention",
     "The money plan stopped because it cannot trust its numbers (the balance is old, or there is no session).",
     "Open the Automated tab, read the reason shown there, then start the money plan again."),
    ("config", r"config\.json|JSONDecodeError", False, "The settings file is missing or damaged",
     "Your settings file (profile/config.json) could not be read.",
     "Open profile/config.json and fix it, or delete it to start again from the defaults (config.default.json), then reload this page."),
    ("net_slow", r"feed (?:error|check failed).*(?:" + NET + ")", True, "Your connection is slow right now",
     "SportyBet did not answer in time, usually because the internet is slow or unstable. The bot missed that moment's matches.",
     "Nothing to do if it was brief: the bot tries again by itself on the next check. If it keeps happening, close downloads and streaming, move closer to the router, or turn off any VPN."),
    ("feed_bad", r"feed (?:error|check failed)", True, "A live score feed gave a bad answer",
     "SportyBet's feed returned something the bot could not read, so it skipped that check.",
     "Nothing to do: the bot tries again by itself on the next check. If it keeps happening, SportyBet may have changed its feed."),
    ("net_down", NET, False, "Your internet is slow or dropping",
     "A request to SportyBet timed out or the connection was cut.",
     "Check your connection or VPN, then run again."),
]
UNKNOWN = ("unknown", "", False, "Something unexpected went wrong",
           "The bot hit a problem that has no plain explanation yet.",
           "Check the Bets tab before running again, and copy the technical details if it keeps happening.")
KEYS = ("id", "pattern", "handled", "title", "what", "todo")
BY_ID = {c[0]: dict(zip(KEYS, c)) for c in [*CATALOG, UNKNOWN]}


def _match(raw):
    return next((c for c in CATALOG if re.search(c[1], raw, re.I)), None)


def explain(raw):
    """{id, title, what, todo, handled} for a raw error text. Unknown errors still get an honest answer."""
    return _view((_match(str(raw)) or UNKNOWN)[0])


def _view(kind):
    c = BY_ID.get(kind, BY_ID["unknown"])
    return {k: c[k] for k in ("id", "title", "what", "todo", "handled")}


def _load():
    global ITEMS
    if ITEMS is None:
        ITEMS = []
        if os.path.exists(FILE):
            for line in open(FILE, encoding="utf-8", errors="replace"):
                try:
                    ITEMS.append(json.loads(line))
                except ValueError:
                    pass  # a half-written line is skipped
    return ITEMS


def _save():
    os.makedirs("profile", exist_ok=True)
    with open(FILE + ".tmp", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(i) + "\n" for i in ITEMS)
    os.replace(FILE + ".tmp", FILE)  # never a half-written file


def record(raw, source):
    """Log one error. source: bot | automated | scanner | app. A repeat of the same kind is merged into its record."""
    raw, now = str(raw).strip()[:2000], time.time()
    stamp, kind = time.strftime("%Y-%m-%d %H:%M:%S"), explain(raw)["id"]
    if kind == "logged_out":  # signing back in is automatic: the Sign-in tab tells that story, not the Errors tab
        return
    with LOCK:
        items = _load()
        old = next((i for i in reversed(items) if i["id"] == kind and now - i["t"] < MERGE_S), None)
        if old:
            old.update(raw=raw, last=stamp, t=now, n=old["n"] + 1)
        else:
            items.append({"id": kind, "source": source, "raw": raw, "first": stamp, "last": stamp, "t": now, "n": 1})
            del items[:-KEEP]
        _save()


def scan(line, source):
    """Log a raw log line only if it is a known kind of error (most log lines are not)."""
    if _match(line) or line.startswith("HALTED:"):  # a halt is always worth a line, even one with no catalog row
        record(line, source)


def listing():
    """What GET /api/errors returns: newest first, each record joined with its plain explanation."""
    with LOCK:
        items = sorted((i for i in _load() if i["id"] != "logged_out"), key=lambda i: -i["t"])  # also hides old ones
    out = [{**{k: i[k] for k in ("source", "raw", "first", "last", "n")}, **_view(i["id"])} for i in items]
    handled = sum(1 for i in out if i["handled"])
    return {"items": out, "total": len(out), "need": len(out) - handled, "handled": handled}


def clear():
    global ITEMS
    with LOCK:
        ITEMS = []
        if os.path.exists(FILE):
            os.remove(FILE)
    return {"ok": True}
