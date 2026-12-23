"""Remembered games (profile/staked.json): matches the bot has staked on, so no run or restart bets the same game again.
Each entry forgets itself HOURS after it was staked; clear() forgets all at once (the dashboard's Clear button). It is separate from
bets.csv on purpose: clearing it never touches your stats. The first time the file does not exist it is filled from the last 24 h of
bets.csv, so nothing already staked is forgotten. Stdlib only."""
import csv, json, os, time
from datetime import datetime

HOURS = 24
FILE = os.path.join("profile", "staked.json")  # private, like your settings: profile/ is not pushed to git
LOG = "bets.csv"


def _save(d):
    os.makedirs("profile", exist_ok=True)
    json.dump(d, open(FILE + ".tmp", "w"), indent=1)
    os.replace(FILE + ".tmp", FILE)  # never a half-written file


def _seed():
    """{title: {"ts", "event"}} from the first-bet rows of the last HOURS in bets.csv (they carry no event id)."""
    if not os.path.exists(LOG):
        return {}
    d = {}
    with open(LOG, newline="") as f:
        for r in csv.DictReader(f):
            ts = datetime.fromisoformat(r["ts"]).timestamp()
            if r["kind"] == "first" and ts >= time.time() - HOURS * 3600:
                d.update({t: {"ts": ts, "event": None} for t in r["legs"].split(";")})
    return d


def load():
    """The remembered games {title "Home v Away": {"ts", "event"}}, expired ones dropped."""
    try:
        d = json.load(open(FILE))
    except FileNotFoundError:
        d = _seed()
        _save(d)
    except (OSError, ValueError):  # unreadable: start clean rather than stop a run
        d = {}
    cut = time.time() - HOURS * 3600
    live = {t: e for t, e in d.items() if e["ts"] >= cut}
    if len(live) != len(d):
        _save(live)
    return live


def add(games):
    """Remember games just staked: [(title, event id)]."""
    d, now = load(), time.time()
    d.update({t: {"ts": now, "event": ev} for t, ev in games})
    _save(d)


def forget(titles):
    """Un-remember games whose slip turned out not to be placed, so the next scan may pick them again."""
    d = load()
    _save({t: e for t, e in d.items() if t not in titles})


def clear():
    _save({})  # an empty file, not a missing one: a missing file would be filled from bets.csv again


def summary():
    """For the dashboard: how many games are remembered, and when the next one is forgotten (seconds from now)."""
    d = load()
    return {"n": len(d), "next": round(min(e["ts"] for e in d.values()) + HOURS * 3600 - time.time()) if d else None}


if __name__ == "__main__":
    import shutil, tempfile
    old, here = os.getcwd(), tempfile.mkdtemp()
    os.chdir(here)
    FILE = os.path.join("profile", "staked.json")
    assert load() == {}                                             # no bets.csv, no file: empty
    add([("A v B", "sr:match:1"), ("C v D", "sr:match:2")])
    assert set(load()) == {"A v B", "C v D"} and summary()["n"] == 2
    d = json.load(open(FILE))
    d["A v B"]["ts"] -= HOURS * 3600 + 1                            # one entry older than 24 h
    json.dump(d, open(FILE, "w"))
    assert set(load()) == {"C v D"} and set(json.load(open(FILE))) == {"C v D"}   # forgotten, and gone from the file
    clear()
    assert load() == {} and os.path.exists(FILE)
    os.remove(FILE)
    now = datetime.now().isoformat(timespec="seconds")
    open(LOG, "w").write(f"ts,kind,legs,total_odds,stake,sports,leg_odds\n{now},first,X v Y;Z v W,1.1,10,,\n{now},rebet,R v S,1.1,10,,\n"
                         "2020-01-01T00:00:00,first,Old v Game,1.1,10,,\n")
    assert set(load()) == {"X v Y", "Z v W"}                        # first bets of the last 24 h only
    clear()
    assert load() == {}                                             # cleared stays cleared (not seeded again)
    os.chdir(old)
    shutil.rmtree(here)
    print("all checks passed")
