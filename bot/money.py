"""Money state for Automated mode (profile/money.json), shared by bot.py (BOT_MONEY=1) and, later, the dashboard.
  py money.py start POOL TARGET [--exposure N] [--daily N]   new session: reads the balance, sets the limits (edit them here, before it runs)
  py money.py start POOL --odds X [...]                      same, but the goal is odds: 1.25 = the pool grows by a quarter a day,
                                                             and each new day's profit target is recomputed from that day's starting pool
  py money.py start ... --clamp                              recovery: a pool bigger than the money on SportyBet is cut to that money
  py money.py refresh                                        reads My Bets: settles slips, runs the balance guard, rolls the day over
  py money.py                                                shows the state and what the bot would do now
start and refresh open the phone-site browser on the shared "profile" folder: close the bot's browser first.
Limits are fixed at start (the bot never edits them): exposure = most the open slips may have staked together, daily = most that
may be staked in one day in total (defaults: see recommended() below).
Anything unclear halts the session with a reason; a halt stays until `start` is run again."""
import json, os, sys, time
from datetime import date
from math import floor
import mybets, rules, stats

FILE = os.path.join(rules.PROFILE, "money.json")  # your balance and open slips: private, so inside profile/ (not pushed to git)
MAX_AGE = 600  # seconds: bot.py refuses to start a run when the balance was read longer ago than this
UNSURE = "Not sure a bet was placed: "  # a halt that starts with this is one Automated mode recovers from (see dashboard.recover)


def load():
    rules.migrate()
    return json.load(open(FILE)) if os.path.exists(FILE) else None


def save(s):
    os.makedirs(rules.PROFILE, exist_ok=True)
    json.dump(s, open(FILE + ".tmp", "w"), indent=1)
    os.replace(FILE + ".tmp", FILE)  # never a half-written file


def recommended(pool, target, pct):
    """The default (exposure, daily) limits: open slips may reach the open-risk cap of the pool after one day's target; a day's total
    staking is twice the pool. The dashboard's preview uses the same numbers."""
    return floor((pool + target) * pct / 100), 2 * pool


def snapshot():
    """Read SportyBet once: settle what can be settled (results.csv), and list what is still open. Returns (balance, open, outside):
    open = the bot's own unsettled slips as money.json keeps them, outside = open bets no logged slip explains."""
    slips = mybets.log_rows()
    states, bal, outside = mybets.with_page(lambda page: mybets.reconcile(page, slips))
    mybets.save(slips, states, bal)
    mine = [{"key": x["key"], "legs": x["legs"], "odds": x["odds"], "stake": x["stake"]} for x in slips if states[x["key"]]["state"] == "open"]
    return bal, mine, outside


def outside_entry(o):
    """An open bet the bot did not place (or lost track of): counted at its cost only, so it never counts as a win."""
    return {"key": "ext:" + o["id"], "ext": True, "legs": [], "odds": 1.0, "stake": o["stake"]}


def start(pool, target, exposure=None, daily=None, odds=None, clamp=False):
    """New session from what SportyBet shows now. clamp (recovery): a pool bigger than the money there is becomes all of that money."""
    if odds:
        assert odds > 1, "goal odds must be above 1 (1.25 = the pool grows by a quarter a day)"
    pct = rules.load()["auto"]["max_open_pct"]
    bal, mine, outside = snapshot()  # the balance and every bet still open on SportyBet, read exactly as refresh reads them
    open_ = mine + [outside_entry(o) for o in outside]
    if clamp:
        pool = min(pool, floor(bal))  # the pool comes from the cash available now, never from money tied up in open bets
    if odds:
        target = round(pool * (odds - 1), 2)
    tied = sum(o["stake"] for o in open_)  # bets already open when the session starts: tracked, but not part of the pool
    reserve = rules.start_pool(bal, pool, target)  # the pool is taken from the cash available now; the rest of the cash is the reserve
    rec = recommended(pool, target, pct)
    exposure, daily = exposure or rec[0], daily or rec[1]
    assert exposure >= rules.MIN_STAKE and daily >= rules.MIN_STAKE, f"exposure and daily must each be at least {rules.MIN_STAKE}"
    today = date.today().isoformat()
    save({"pool": pool, "reserve": reserve, "day": today, "start": pool + tied, "target": target, "target_odds": odds, "pct": pct, "exposure": exposure,
          "daily": daily, "staked_today": sum(x["stake"] for x in stats.load() if x["day"] == today), "last_balance": bal, "placed": 0,
          "read_at": time.time(), "open": open_, "halt": None})


def halt(reason, s=None):
    """Stop the session for good (until `start`). Returns the saved state."""
    s = s or load()
    if s:
        s["halt"] = s["halt"] or reason
        save(s)
    return s


def refresh():
    s = load()
    assert s, "no money session: run  py money.py start POOL TARGET"
    if s["halt"] and s["halt"].startswith("My Bets could not be read"):  # a read failure is transient: try again instead of staying stuck
        s["halt"] = None
    if s["halt"]:
        return s
    mine = [{"key": o["key"], "time": rules.log_time(o["key"]), "stake": o["stake"], "legs": o["legs"]} for o in s["open"] if not o.get("ext")]
    have = {x["key"] for x in mine}
    older = [x for x in mybets.log_rows() if x["key"] not in have]  # logged slips with no result yet (an older session, a run without money mode)
    slips = mine + older
    for attempt in range(3):  # a slow or dropped connection should not halt anything: retry first
        try:
            states, bal, outside = mybets.with_page(lambda page: mybets.reconcile(page, slips))
            break
        except mybets.SlipUnclear as e:  # not a bad connection: the bot cannot tell whether a slip was staked
            return halt(UNSURE + str(e), s)
        except mybets.MyBetsError as e:
            if attempt == 2:
                return halt(f"My Bets could not be read: {e}", s)
            time.sleep(20)
    mybets.save(slips, states, bal)  # results.csv
    known = {o["key"] for o in s["open"]}
    s["open"] = [o for o in s["open"] if not o.get("ext") and states[o["key"]]["state"] == "open"] \
        + [{"key": x["key"], "legs": x["legs"], "odds": x["odds"], "stake": x["stake"]} for x in older if states[x["key"]]["state"] == "open"] \
        + [outside_entry(o) for o in outside]  # what SportyBet lists as open IS the open list
    seen = sum(o["stake"] for o in s["open"] if o["key"] not in known)  # newly found open bets: their stake explains a drop in the balance
    why = rules.balance_guard(bal, s["last_balance"], s["placed"] + seen, s["reserve"])
    if why:
        return halt((UNSURE if why.endswith(rules.UNEXPLAINED) else "") + why, s)
    if s["day"] != date.today().isoformat():  # a new day starts from yesterday's closing pool (open slips at cost)
        s.update(day=date.today().isoformat(), start=bal - s["reserve"] + sum(o["stake"] for o in s["open"]), staked_today=0)
        if s.get("target_odds"):  # an odds goal follows the pool: today's profit target comes from today's starting pool
            s["target"] = round(s["start"] * (s["target_odds"] - 1), 2)
    s.update(last_balance=bal, placed=0, read_at=time.time())
    save(s)
    return s


def placed(key, legs, odds, stake):
    """Record a bet the bot has just placed: key = its bets.csv `ts`, legs = the match titles."""
    s = load()
    s["open"].append({"key": key, "legs": legs, "odds": odds, "stake": stake})
    s["placed"] += stake
    s["staked_today"] += stake
    save(s)


def decide(odds=None, min_odds=1.0, max_age=None):
    """rules.plan on the saved state, with the exposure and daily limits applied. action is "stake", "wait", "done" or "halt".
    max_age: also halt if the balance was read longer ago than that many seconds (bot.py checks this once, at the start of a run)."""
    s, risk = load(), rules.load()["auto"]["risk_limits"]
    if not s:
        return {"action": "halt", "why": "no money session: run  py money.py start POOL TARGET"}
    if s["halt"]:
        return {"action": "halt", "why": s["halt"]}
    if max_age and time.time() - s["read_at"] > max_age:
        return {"action": "halt", "why": f"balance not read in the last {max_age // 60} min: run  py money.py refresh"}
    args = (s["last_balance"] - s["placed"], s["reserve"], [(o["stake"], o["odds"]) for o in s["open"]], s["start"], s["target"], s["pct"])
    p = rules.plan(*args, odds, min_odds, risk=risk)
    if p["action"] != "stake" or not risk:  # risk limits off: no exposure or daily cap, the free pool money is the only bound
        return p
    day_left, exp_left = s["daily"] - s["staked_today"], s["exposure"] - sum(o["stake"] for o in s["open"])
    if day_left < rules.MIN_STAKE:
        return {**p, "action": "done", "why": f"daily limit ({s['daily']:g}) reached"}
    if exp_left < rules.MIN_STAKE:
        return {**p, "action": "wait", "why": f"open slips are at the exposure limit ({s['exposure']:g})"}
    return rules.plan(*args, odds, min_odds, min(day_left, exp_left))


if __name__ == "__main__":
    a = sys.argv[1:]
    try:
        opt = lambda k: float(a[a.index(k) + 1]) if k in a else None
        if a[:1] == ["start"]:
            odds = opt("--odds")
            start(float(a[1]), None if odds else float(a[2]), opt("--exposure"), opt("--daily"), odds, "--clamp" in a)
        elif a == ["refresh"]:
            refresh()
        elif a:
            sys.exit(__doc__)
    except (ValueError, IndexError):
        sys.exit(__doc__)
    except (AssertionError, mybets.MyBetsError) as e:
        sys.exit(f"STOPPED: {e}")
    s = load() or sys.exit("no money session yet: py money.py start POOL TARGET")
    d = decide(None, 1.0)
    print(json.dumps(s, indent=1))
    print(f"Now: {d['action'].upper()} {d['why']}" + (f" | odds cap {d['cap']:.2f}, next stake at most {d['room']}, profit today {d['profit']}" if d["action"] == "stake" else ""))
