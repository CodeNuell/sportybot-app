"""Config loading and rule checks. Pure functions, stdlib only, no network."""
import json, os, re
from datetime import datetime, timezone
from math import ceil, floor, isfinite, prod

AUTO_DEFAULT = {"idle_no_stake_min": 15, "idle_after_stake_min": 30, "window_on": False, "window_from": "12:00", "window_to": "23:00",
                "max_open_pct": 50, "risk_limits": True}  # max_open_pct: most of the pool (in %) that all open slips together may have staked.
# risk_limits False = the slip-count limits are lifted (open-money cap, exposure, daily staking, max_slips_per_day): the pool is the only limit
RULE_KEYS = {"odds", "min_lead", "min_minute", "max_minute", "min_period", "max_remaining", "max_trailing_score", "min_game_lead", "live"}
MIN_STAKE = 10  # SportyBet minimum stake
UNEXPLAINED = "money was withdrawn or staked outside the bot"  # the end of balance_guard's "the balance fell for no known reason" text


PROFILE = "profile"  # the browser's login folder: git ignores it, so everything personal lives in it
SETTINGS = os.path.join(PROFILE, "config.json")  # your settings; config.default.json (in git) holds the shipped defaults
DEFAULTS = "config.default.json"
LEGACY = ("config.json", "config.json.bak", "money.json")  # where older versions kept personal files: next to the code


def migrate():
    """Move personal files an older version left next to the code into profile/ (once). Never overwrites a file already there."""
    for name in LEGACY:
        if os.path.exists(name):
            os.makedirs(PROFILE, exist_ok=True)
            dest = os.path.join(PROFILE, name)
            if os.path.exists(dest):
                print(f"note: {name} was left next to the code but {dest} already exists, which is the one used: delete {name} when you have checked")
            else:
                os.replace(name, dest)
                print(f"moved {name} to {dest}: your settings are private now (profile/ is not pushed to git)")


def settings_path():
    """Your settings file, or the shipped defaults until the first save creates it."""
    migrate()
    return SETTINGS if os.path.exists(SETTINGS) else DEFAULTS


def crits(block):
    """A sport's `rules` / `safe` block as a list of criteria sets. In config.json it is one set (an object) or several (a list):
    a match is picked when it passes ANY ONE of them."""
    return [] if block is None else list(block) if isinstance(block, list) else [block]


def normalize(cfg):
    """Drop settings that say the same thing twice, so older config files still load:
    - `min_period` repeats the `live` period list ("set 3" already means set 3 onward): folded into `live`;
    - `max_exposure` was only a second copy of the daily check and never limited a running bot."""
    cfg["slip"].pop("max_exposure", None)
    for sp in cfg["sports"].values():
        for r in crits(sp.get("rules")) + crits(sp.get("safe")):
            n, lv = (r or {}).get("min_period"), (r or {}).get("live")
            nums = [re.search(r"\d+", x) for x in lv or []]
            if n is None or not lv or not all(nums):
                continue  # live has no period numbers to fold into (or no live list): keep min_period
            r["live"] = [x for x, m in zip(lv, nums) if int(m[0]) >= n] or lv
            del r["min_period"]
    return cfg


def load(path=None):
    cfg = normalize(json.load(open(path or settings_path())))
    s = cfg["slip"]
    cfg["auto"] = {**AUTO_DEFAULT, **cfg.get("auto", {})}  # a config.json from before Automated mode still loads
    check_auto(cfg["auto"])
    assert s["cap_low"] <= s["cap_high"], "cap_low must be <= cap_high"
    assert s["min_total_odds"] >= 1.0 and s["max_rebets"] >= 0
    assert s["stake"] >= 10, "SportyBet minimum stake is 10"
    assert s["max_rebets"] == 0 or s["stake"] != 100 or s.get("stake_confirmed"), \
        "stake is the SportyBet rebet default (100): set \"stake_confirmed\": true if you really want it"
    for n, sp in cfg["sports"].items():
        for key in ("rules", "safe"):
            if key in sp:
                cs = crits(sp[key])
                assert cs and all(isinstance(r, dict) for r in cs), f"{n} {key}: must be one set of rules or a non-empty list of them"
                for i, r in enumerate(cs):
                    check(r, f"{n} {key}" + (f" criteria {i + 1}" if len(cs) > 1 else ""), sp)
    worst = s["stake"] * (1 + s["max_rebets"]) * s["max_slips_per_day"]
    assert worst <= s["daily_loss_limit"], f"worst case per day ({worst}) exceeds daily_loss_limit"
    return cfg


def hm(t):
    """'12:30' -> minutes after midnight. Anything else is rejected."""
    assert isinstance(t, str) and re.fullmatch(r"\d\d:\d\d", t) and int(t[:2]) < 24 and int(t[3:]) < 60, f"{t!r} is not a time like 12:30"
    return int(t[:2]) * 60 + int(t[3:])


def check_auto(a):
    """Reject malformed Automated mode settings (config.json and the Setup page's per-run copy)."""
    assert set(a) <= set(AUTO_DEFAULT), f"auto: unknown setting {sorted(set(a) - set(AUTO_DEFAULT))}"
    for k in ("idle_no_stake_min", "idle_after_stake_min"):
        assert isinstance(a[k], (int, float)) and not isinstance(a[k], bool) and a[k] >= 5, f"{k}: at least 5 minutes"
    assert isinstance(a["window_on"], bool), "window_on must be true or false"
    assert isinstance(a["risk_limits"], bool), "risk_limits must be true or false"
    assert _num(a["max_open_pct"]) and 0 < a["max_open_pct"] <= 100, "max_open_pct: more than 0 and at most 100"
    assert hm(a["window_from"]) != hm(a["window_to"]) or not a["window_on"], "active hours: start and end must differ"


def in_window(a, now_min):
    """True if Automated mode may start a run at `now_min` (minutes after local midnight). A window may cross midnight."""
    if not a["window_on"]:
        return True
    f, t = hm(a["window_from"]), hm(a["window_to"])
    return f <= now_min < t if f < t else now_min >= f or now_min < t


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and isfinite(v)


def start_pool(balance, pool, target):
    """Check the pool and daily profit target the user typed against the real balance. Returns the reserve: the part
    of the balance Automated mode must never touch (balance - pool)."""
    assert _num(balance) and _num(pool) and _num(target), "balance, pool and target must be numbers"
    assert pool >= MIN_STAKE, f"pool: at least {MIN_STAKE}"
    assert pool <= balance, f"pool ({pool}) is more than the balance ({balance})"
    assert target > 0, "profit target must be more than 0"
    return balance - pool


def plan(balance, reserve, open_slips, start, target, pct, odds=None, min_odds=1.0, limit=float("inf"), risk=True):
    """The money decision for Automated mode. Pool = free money above the reserve + stakes still in open slips, so
    wins make it grow. profit = pool now - pool at the day's start (open slips count at cost, never as wins).
    need = target - profit - what the open slips would still win. All open slips together may have at most `pct` %
    of the pool staked, and never more than the free money or `limit` (the caller's own cap on the next stake). With risk=False open slips never block a
    stake: each stake is at most `pct` % of the free money (and `limit`), so more slips can follow while others are open; the stake sizing and the target stops are unchanged.
    open_slips = [(stake, odds), ...] not settled yet.
    Returns {"action", "why", "stake", "cap", "profit", "room"}:
      "stake": a slip may be placed. cap = the highest slip odds worth building (one win at the biggest allowed stake
               already reaches the target; never below min_odds). stake is set only when `odds` is given.
      "wait":  nothing to stake right now, open slips may settle or free up room: look again later.
      "done":  stop for the day (target reached, pool spent, or balance under the reserve)."""
    assert 0 < pct <= 100 and (odds is None or odds > 1), "pct must be in (0, 100] and odds above 1"
    staked, free = sum(s for s, _ in open_slips), balance - reserve
    profit = free + staked - start
    room = max(0, min(free, (free + staked) * pct / 100 - staked if risk else free * pct / 100, limit))
    out = {"stake": None, "cap": None, "profit": round(profit, 2), "room": floor(room)}
    if free < -0.01:  # a cent of tolerance: balance - reserve is 0 minus float dust when the whole pool is staked
        return {**out, "action": "done", "why": "balance is under the reserve"}
    if profit >= target:
        return {**out, "action": "done", "why": "day target reached"}
    need = target - profit - sum(s * (o - 1) for s, o in open_slips)
    if need <= 0:
        return {**out, "action": "wait", "why": "open slips already cover the target"}
    if room < MIN_STAKE:
        return {**out, "action": "wait", "why": "all the allowed risk is in open slips" if risk else "the whole pool is in open slips"} if open_slips else \
               {**out, "action": "done", "why": "pool spent: the risk cap leaves less than the minimum stake" if risk else "pool spent: less than the minimum stake is left"}
    out.update(action="stake", why="", cap=max(min_odds, 1 + need / out["room"]))
    if odds:
        out["stake"] = min(out["room"], max(MIN_STAKE, ceil(need / (odds - 1))))
    return out


def balance_guard(balance, last, placed, reserve, tol=0.01):
    """Why Automated mode must stop, or None. `last` = the balance the bot saw last, `placed` = stakes it placed since.
    Wins only raise the balance and a loss was already paid at placement, so a fall that `placed` does not explain is
    a withdrawal or a bet made outside the bot."""
    if not _num(balance):
        return "the balance could not be read"
    if balance < reserve - tol:
        return f"balance ({balance:.2f}) is under the reserve ({reserve:.2f})"
    if balance < last - placed - tol:
        return f"balance fell to {balance:.2f}, expected at least {last - placed:.2f}: {UNEXPLAINED}"
    return None


def money(s):
    """'NGN 1,060.34' -> 1060.34. '--', '' or anything without a number -> None."""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", s or "")
    return float(m[0].replace(",", "")) if m else None


def id_time(bet_id):
    """Placement time (UTC) inside a SportyBet bet or order id: '261208125928bet03508980' -> 2026-12-08 12:59:28. Else None."""
    m = re.fullmatch(r"(\d{12})(?:bet|ord)\d+", bet_id or "")
    try:
        return datetime.strptime(m[1], "%y%m%d%H%M%S").replace(tzinfo=timezone.utc) if m else None
    except ValueError:
        return None


def log_time(ts):
    """A bets.csv `ts` (this PC's local time, no zone written) -> UTC."""
    return datetime.fromisoformat(ts).astimezone(timezone.utc)


def pair(logs, tickets, lo=-5, hi=30):
    """Match the bot's own bets to tickets: logs and tickets are [(key, utc time, stake)]. A bet is logged a few seconds after
    SportyBet accepted it, so a ticket fits a log row when the stake is equal and the log is `lo`..`hi` seconds after the
    ticket. Closest in time first, each ticket used once. Returns {log key: ticket key}."""
    c = sorted((abs((l[1] - t[1]).total_seconds() - 2), l[0], t[0]) for l in logs for t in tickets
               if abs(l[2] - t[2]) < 0.01 and lo <= (l[1] - t[1]).total_seconds() <= hi)
    out, used = {}, set()
    for _, lk, tk in c:
        if lk not in out and tk not in used:
            out[lk] = tk
            used.add(tk)
    return out


def row_fits(teams, legs):
    """Can a Bet History row (team lines, the last one maybe '...(and 5 other matches)') be the slip with these leg titles?"""
    n, more, listed = lambda t: " ".join(t.split()), 0, []
    for t in teams:
        m = re.search(r"\(and (\d+) other", t)
        if m:
            more += int(m[1])
        else:
            listed.append(n(t))
    return len(listed) + more == len(legs) and set(listed) <= {n(t) for t in legs}


def outcome(status):
    """Bet History status text -> 'won' or 'lost'. Anything else (void, cashed out, ...) -> None: the caller must stop, not guess."""
    return {"won": "won", "lost": "lost"}.get((status or "").strip().lower())


def check(r, who, sport=None):
    """Reject a rule set that is malformed (used for config.json and for edits made in the dashboard)."""
    assert set(r) <= RULE_KEYS, f"{who}: unknown rule {sorted(set(r) - RULE_KEYS)}"
    o = r.get("odds")
    assert isinstance(o, (list, tuple)) and len(o) == 2 and all(isinstance(x, (int, float)) for x in o), f"{who}: odds must be two numbers"
    assert 1.0 <= o[0] <= o[1], f"{who}: odds must be 1.00 or more, and the low end must not exceed the high end"
    for k in RULE_KEYS - {"odds", "live"}:
        assert k not in r or (isinstance(r[k], (int, float)) and r[k] >= 0), f"{who}: {k} must be a number, 0 or more"
    if "live" in r:
        lv, have = r["live"], (sport or {}).get("periods") or []
        assert isinstance(lv, list) and lv and all(isinstance(x, str) and x.strip() for x in lv), f"{who}: live must be a list of match statuses"
        for x in lv if have else []:
            assert x.strip().lower() in have, f'{who}: "{x}" is not a period this sport has. Pick from: {", ".join(have)}.'


def active(sport, safe=False, edits=None):
    """The rule set in force. Safe mode uses the sport's `safe` block (or this run's edited copy of it) as a
    standalone set; a sport with no safe block keeps its normal rules."""
    return crits((edits or sport.get("safe") or sport["rules"]) if safe else sport["rules"])[0]


def active_all(sport, safe=False, edits=None):
    """Every rule set in force, as a list: a match is picked when ANY ONE of them qualifies. This run's edits may be one set
    or a list of them (the + button on the Run page); without edits it is the single set `active` gives."""
    if safe and isinstance(edits, list) and edits:
        return list(edits)
    return crits((None if isinstance(edits, list) else edits) or (sport.get("safe") or sport["rules"] if safe else sport["rules"]))


def with_live(sport, r):
    """The sport with the live statuses of rule set `r` (or of a list of sets: all their statuses together; a safe block may
    widen or narrow them), else its own."""
    live = [p for x in (r if isinstance(r, list) else [r]) for p in (x.get("live") or sport["live"])]
    return {**sport, "live": list(dict.fromkeys(live))}


def qualifies(leg, rules):
    """leg: {odds, is_active, minute?, lead?, period?, remaining?, trailing?}. A rule applies only if its key is in
    `rules`, so odds-only sports just omit min_lead / min_minute / max_minute / min_period / max_remaining /
    max_trailing_score. A time rule whose value the feed did not give (None) fails: unknown is not safe."""
    if not leg.get("is_active") or leg.get("odds") is None:
        return False
    lo, hi = rules["odds"]
    if not lo <= float(leg["odds"]) <= hi:
        return False
    if "min_lead" in rules and leg.get("lead", 0) < rules["min_lead"]:
        return False
    if "min_minute" in rules and leg.get("minute", 0) < rules["min_minute"]:
        return False
    if "max_minute" in rules and leg.get("minute", 0) > rules["max_minute"]:
        return False
    if "min_period" in rules and (leg.get("period") or 0) < rules["min_period"]:
        return False  # quarter / set number
    if "max_remaining" in rules and (leg.get("remaining") is None or leg["remaining"] > rules["max_remaining"]):
        return False  # seconds left in the current period
    if "max_trailing_score" in rules and leg.get("trailing", 0) > rules["max_trailing_score"]:
        return False  # the losing side's own score (goals / points / sets)
    if "min_game_lead" in rules and (leg.get("game_lead") or 0) < rules["min_game_lead"]:
        return False  # not leading the set/game being played right now by enough (tennis, table tennis, volleyball)
    return True


def in_live(sig, r):
    """Is the match's status one of rule set r's own live statuses? A set with no `live` list accepts any (the sport's list already filtered)."""
    return not r.get("live") or sig.get("status", "").startswith(tuple(p.lower() for p in r["live"]))


def total_odds(legs):
    return prod(float(l["odds"]) for l in legs)


def secs(t):
    """'2:44' -> 164, anything else -> None."""
    try:
        m, s = (t or "").split(":")
        return int(m) * 60 + int(s)
    except ValueError:
        return None


def leads(data, sport):
    """Live matches that have a leader, from a live-list response. Pure, no network.
    sport["live"] = lowercase matchStatus prefixes that count as bettable live play (e.g. ["set"] for tennis).
    Returns [{event, home, away, match, leader, lead, minute, period, remaining, trailing, game_lead?}]; period =
    the number in matchStatus (Q4 -> 4, set 2 -> 2), status = matchStatus in lowercase, remaining = seconds left in it, trailing = the losing side's
    score; lead = difference in the feed's setScore (goals, points or sets, depending on the sport); game_lead =
    the leader's lead in games within the set being played right now (tennis / table tennis / volleyball only -
    other sports have no gameScore in the feed, so the key is simply absent)."""
    live, out = tuple(p.lower() for p in sport["live"]), []
    for t in data.get("data", []):
        for e in t.get("events", []):
            score = e.get("setScore") or ""
            if not (e.get("matchStatus") or "").lower().startswith(live) or ":" not in score:
                continue
            h, a = map(int, score.split(":"))
            if h == a:
                continue
            leg = {"event": e["eventId"], "home": e["homeTeamName"], "away": e["awayTeamName"],
                   "match": f'{e["homeTeamName"]} v {e["awayTeamName"]}',
                   "leader": "home" if h > a else "away", "lead": abs(h - a),
                   "minute": int((e.get("playedSeconds") or "0").split(":")[0]),
                   "status": (e.get("matchStatus") or "").lower(), "period": int(m[0]) if (m := re.search(r"\d+", e["matchStatus"])) else None,
                   "remaining": secs(e.get("remainingTimeInPeriod")), "trailing": min(h, a)}
            games = ((e.get("gameScore") or [None])[-1]) or ""
            if ":" in games:
                gh, ga = map(int, games.split(":"))
                leg["game_lead"] = gh - ga if h > a else ga - gh  # positive = the match leader is also ahead in this set
            out.append(leg)
    return out


def rebet_ok(legs, done, slip):
    """True if the same slip may be placed again: count under max and live total inside the band."""
    return done < slip["max_rebets"] and slip["cap_low"] <= total_odds(legs) <= slip["cap_high"]


if __name__ == "__main__":
    cfg = load()
    r = {"odds": [1.01, 1.19], "min_lead": 2, "min_minute": 0}  # fixed values: tests must not depend on your config
    leg = lambda **k: {"odds": "1.10", "is_active": 1, "minute": 70, "lead": 2, **k}
    assert qualifies(leg(), r)
    assert not qualifies(leg(is_active=0), r)          # closed market
    assert not qualifies(leg(odds="1.25"), r)          # above leg cap
    assert not qualifies(leg(odds="1.00"), r)          # below floor
    assert not qualifies(leg(lead=1), r)               # lead too small
    assert not qualifies(leg(odds=None), r)            # no odds
    assert qualifies(leg(lead=0, minute=0), {"odds": [1.01, 1.19]})   # odds-only sport
    s = dict(cfg["slip"], cap_low=1.30, cap_high=2.50, max_rebets=3)
    four = [leg()] * 4                                  # 1.10^4 = 1.4641
    assert abs(total_odds(four) - 1.4641) < 1e-9
    assert rebet_ok(four, 0, s) and not rebet_ok(four, 3, s)          # max rebets
    assert not rebet_ok([leg(odds="1.05")] * 4, 0, s)                 # 1.2155 < cap_low
    assert not rebet_ok([leg(odds="1.19")] * 6, 0, s)                 # 2.84 > cap_high
    ev = lambda st, sc, **k: {"eventId": "sr:match:1", "homeTeamName": "A", "awayTeamName": "B",
                              "matchStatus": st, "setScore": sc, **k}
    feed = lambda *evs: {"data": [{"events": list(evs)}]}
    tennis, bball = {"live": ["set"]}, {"live": ["q4", "h2"]}
    assert leads(feed(ev("set 3", "2:0")), tennis)[0]["leader"] == "home"
    assert leads(feed(ev("set 3", "0:1")), tennis)[0]["leader"] == "away"
    assert not leads(feed(ev("Interrupted", "2:0"), ev("Not start", "0:0")), tennis)   # not live play
    assert not leads(feed(ev("set 2", "1:1")), tennis)                                  # tied: no leader
    assert leads(feed(ev("set 3", "1:0", gameScore=["6:4", "3:1"])), tennis)[0]["game_lead"] == 2     # home leads sets and this set
    assert leads(feed(ev("set 3", "0:1", gameScore=["4:6", "1:4"])), tennis)[0]["game_lead"] == 3     # away leads sets and this set
    assert leads(feed(ev("set 2", "1:0", gameScore=["6:4", "1:3"])), tennis)[0]["game_lead"] == -2    # leads sets, trailing this set
    assert "game_lead" not in leads(feed(ev("set 3", "1:0")), tennis)[0]                              # no gameScore: key absent
    assert not qualifies(leg(game_lead=1), {"odds": [1.01, 1.19], "min_game_lead": 2})                 # below the games-lead floor
    assert qualifies(leg(game_lead=2), {"odds": [1.01, 1.19], "min_game_lead": 2})
    assert not qualifies(leg(), {"odds": [1.01, 1.19], "min_game_lead": 1})                            # no gameScore in the feed: unknown is not safe
    check({"odds": [1.01, 1.19], "min_game_lead": 2}, "t")                                             # the key is a known rule
    assert not leads(feed(ev("Q3", "70:50"), ev("2nd break", "70:50")), bball)          # wrong period
    r = leads(feed(ev("Q4", "80:60", playedSeconds="44:10")), bball)[0]
    assert (r["lead"], r["minute"]) == (20, 44)
    assert leads(feed(ev("HT", "0:2", playedSeconds=None)), {"live": ["h1", "h2", "ht"]})[0]["minute"] == 0
    assert not leads(feed(ev("H1", None)), {"live": ["h1"]})                            # no score yet
    base = lambda **k: {"odds": "1.10", "is_active": 1, "lead": 16, **k}
    bk = {"odds": [1.01, 1.10], "min_lead": 15, "min_period": 4, "max_remaining": 300}   # safe basketball
    assert qualifies(base(period=4, remaining=200), bk)
    assert not qualifies(base(period=4, remaining=400), bk)       # too much time left
    assert not qualifies(base(period=3, remaining=200), bk)       # not Q4
    assert not qualifies(base(period=4, remaining=None), bk)      # clock unknown: not safe
    fb = {"odds": [1.01, 1.12], "min_lead": 2, "max_trailing_score": 1}                  # safe football
    assert qualifies(base(lead=2, trailing=1), fb)                # 3-1
    assert not qualifies(base(lead=2, trailing=2), fb)            # 4-2: loser has two goals
    assert qualifies(base(lead=3, trailing=0), fb)
    r = leads(feed(ev("Q4", "80:60", playedSeconds="44:10", remainingTimeInPeriod="1:50")), bball)[0]
    assert (r["period"], r["remaining"], r["trailing"]) == (4, 110, 60)
    r = leads(feed(ev("set 2", "1:0")), tennis)[0]
    assert (r["period"], r["remaining"], r["trailing"]) == (2, None, 0)
    sp = {"rules": {"odds": [1.01, 1.19]}, "safe": {"odds": [1.01, 1.12], "min_lead": 3}}
    assert active(sp) == sp["rules"] and active(sp, True) == sp["safe"]
    assert active(sp, True, {"odds": [1.02, 1.05]}) == {"odds": [1.02, 1.05]}               # this run's edits win
    assert active({"rules": sp["rules"]}, True) == sp["rules"]                              # no safe block: normal rules
    for bad in ({"odds": [1.2, 1.1]}, {"odds": [0.9, 1.1]}, {"odds": [1.01]}, {"odds": [1.01, 1.1], "min_lead": -1},
                {"odds": [1.01, 1.1], "min_lead": "2"}, {"odds": [1.01, 1.1], "bogus": 1}, {"min_lead": 2}):
        try:
            check(bad, "t")
        except AssertionError:
            continue
        raise SystemExit(f"check() accepted {bad}")
    assert active_all(sp) == [sp["rules"]] and active_all(sp, True) == [sp["safe"]]          # one set unless edits give a list
    two = [{"odds": [1.01, 1.1], "min_lead": 2, "min_minute": 80}, {"odds": [1.01, 1.12], "min_lead": 4, "min_minute": 60}]
    assert active_all(sp, True, two) == two and active_all(sp, True, two[0]) == [two[0]] and active_all(sp, False, two) == [sp["rules"]]
    multi = {"rules": [{"odds": [1.01, 1.19]}, {"odds": [1.01, 1.12], "min_lead": 4}], "safe": two}                  # a block may be a list in config
    assert active_all(multi) == multi["rules"] and active_all(multi, True) == two and active(multi) == multi["rules"][0]
    assert crits(None) == [] and crits({"odds": [1, 2]}) == [{"odds": [1, 2]}]
    assert with_live({"live": ["h1"]}, [{"live": ["h2"]}, {}])["live"] == ["h2", "h1"]      # the union of every set's statuses
    assert in_live({"status": "h2"}, {"live": ["H2"]}) and not in_live({"status": "h1"}, {"live": ["h2"]}) and in_live({"status": "h1"}, {})
    assert with_live({"live": ["h2"]}, {"odds": [1.01, 1.1]})["live"] == ["h2"]            # no live in rules: sport's own
    assert with_live({"live": ["q4", "h2"]}, {"live": ["q1", "q4"]})["live"] == ["q1", "q4"]
    for bad in ({"live": []}, {"live": "q4"}, {"live": [""]}, {"live": [4]}):
        try:
            check({"odds": [1.01, 1.1], **bad}, "t")
        except AssertionError:
            continue
        raise SystemExit(f"check() accepted {bad}")
    bb = {"periods": ["q1", "q4", "h2"]}
    check({"odds": [1.01, 1.1], "live": ["Q4", "h2"]}, "t", bb)                              # case does not matter
    try:
        check({"odds": [1.01, 1.1], "live": ["h3"]}, "basketball", bb)                        # a period basketball does not have
        raise SystemExit("check() accepted h3")
    except AssertionError as e:
        assert '"h3"' in str(e) and "q1, q4, h2" in str(e)
    a = dict(AUTO_DEFAULT, window_on=True)
    assert in_window(AUTO_DEFAULT, 3 * 60)                                                   # window off: always
    assert in_window(a, 12 * 60) and in_window(a, 22 * 60 + 59) and not in_window(a, 23 * 60) and not in_window(a, 11 * 60 + 59)
    n = dict(a, window_from="22:00", window_to="02:00")                                      # crosses midnight
    assert in_window(n, 23 * 60) and in_window(n, 60) and not in_window(n, 2 * 60) and not in_window(n, 12 * 60)
    check_auto(a)
    assert AUTO_DEFAULT["risk_limits"] is True and load()["auto"]["risk_limits"] in (True, False)
    try:
        check_auto({**AUTO_DEFAULT, "risk_limits": "off"})
        raise SystemExit("check_auto() accepted risk_limits 'off'")
    except AssertionError:
        pass
    for bad in ({"idle_no_stake_min": 4}, {"idle_after_stake_min": 0}, {"idle_no_stake_min": "15"}, {"idle_no_stake_min": True},
                {"window_on": "yes"}, {"window_on": True, "window_from": "9:00"}, {"window_on": True, "window_to": "24:00"},
                {"window_on": True, "window_from": "10:00", "window_to": "10:00"}, {"bogus": 1},
                {"max_open_pct": 0}, {"max_open_pct": 101}, {"max_open_pct": "50"}, {"max_open_pct": True}):
        try:
            check_auto({**AUTO_DEFAULT, **bad})
        except AssertionError:
            continue
        raise SystemExit(f"check_auto() accepted {bad}")
    check_auto({**AUTO_DEFAULT, "window_from": "10:00", "window_to": "10:00"})               # equal times are fine while the window is off
    assert load()["auto"]["idle_no_stake_min"] >= 5
    assert start_pool(10000, 5000, 1250) == 5000 and start_pool(5000, 5000, 1) == 0
    for bad in ((4000, 5000, 100), (10000, 5, 100), (10000, 5000, 0), (10000, 5000, -1), (float("nan"), 5000, 100),
                (10000, True, 100), ("10000", 5000, 100), (float("inf"), 5000, 100)):
        try:
            start_pool(*bad)
        except AssertionError:
            continue
        raise SystemExit(f"start_pool() accepted {bad}")
    P = lambda bal=10000, slips=(), tgt=1250, **k: plan(bal, 5000, list(slips), 5000, tgt, 50, **k)   # pool 5000, reserve 5000
    p = P(odds=2.5)                                                  # room = 50% of 5000; need 1250 / 1.5 = 833.3 -> 834
    assert (p["action"], p["stake"], p["room"], p["cap"], p["profit"]) == ("stake", 834, 2500, 1.5, 0)
    assert P(odds=1.07)["stake"] == 2500                             # low odds want a huge stake: the risk cap holds it
    p = P(odds=2.5, limit=1000)                                      # caller's cap 1000 < 2500: room 1000, cap 1 + 1250/1000
    assert (p["stake"], p["room"], p["cap"]) == (834, 1000, 2.25)
    assert P()["stake"] is None and P()["cap"] == 1.5                # before the slip is built: only the odds cap
    assert P(11240, odds=1.5)["stake"] == 20 and P(11240, min_odds=1.03)["cap"] == 1.03   # profit 1240, need 10; cap never below the slip minimum
    assert P(11249, odds=2.0)["stake"] == 10                         # profit 1249, need 1: still stakes the minimum
    assert P(7500, [(2500, 1.07)])["action"] == "wait"               # the risk cap is used up by the open slip
    assert P(9000, [(1000, 2.5)])["action"] == "wait"                # open slips already cover the target
    assert P(5005)["action"] == "done" and "spent" in P(5005)["why"]  # 5 free, cap leaves < 10
    p = P(7500, [(2500, 1.07)], odds=2.5, risk=False)                # risk off: room = 50% of the free money (2500) = 1250, open slips do not block
    assert (p["action"], p["room"], p["stake"]) == ("stake", 1250, 717)   # need 1075 / 1.5 = 717: sizing is unchanged
    assert P(9000, [(1000, 2.5)], risk=False)["action"] == "wait"    # the target stops still apply with risk off
    assert P(11250, risk=False)["action"] == "done" and "target" in P(11250, risk=False)["why"]
    assert P(5005, risk=False)["action"] == "done" and "spent" in P(5005, risk=False)["why"]
    assert "whole pool" in P(5005, [(2500, 1.07)], risk=False)["why"]
    assert P(10000, odds=2.5, risk=False)["room"] == 2500            # 50% of the free money, same as risk on with nothing open
    assert P(11250)["action"] == "done" and "target" in P(11250)["why"]
    assert P(4000)["action"] == "done" and "reserve" in P(4000)["why"]
    g = P(13750, tgt=10000, odds=2.0)                                # a win grew the pool: room grows with it
    assert (g["action"], g["room"], g["stake"], g["profit"]) == ("stake", 4375, 4375, 3750)
    for bad in ({"pct": 0}, {"pct": 101}, {"odds": 1.0}):
        try:
            plan(**{"balance": 10000, "reserve": 5000, "open_slips": [], "start": 5000, "target": 1250, "pct": 50, **bad})
        except AssertionError:
            continue
        raise SystemExit(f"plan() accepted {bad}")
    G = lambda bal, last, placed: balance_guard(bal, last, placed, 5000)                    # reserve 5000
    assert G(10000, 10000, 0) is None and G(7500, 10000, 2500) is None      # nothing changed / the bot's own stake
    assert G(13750, 7500, 0) is None and G(7499.995, 7500, 0) is None       # a win / rounding
    assert "withdrawn" in G(6000, 7500, 0) and "withdrawn" in G(7000, 7500, 0)
    assert "reserve" in G(4000, 4500, 0)
    assert "read" in G(None, 7500, 0) and "read" in G(float("nan"), 7500, 0)
    assert [money(x) for x in ("60.34", "NGN 50.34", "1,060.34", "NGN 8.20", "--", "", None)] == [60.34, 50.34, 1060.34, 8.2, None, None, None]
    utc = timezone.utc
    assert id_time("261208125928bet03508980") == datetime(2026, 12, 8, 12, 59, 28, tzinfo=utc)
    assert id_time("261203203817ord58526137") == datetime(2026, 12, 3, 20, 38, 17, tzinfo=utc)
    assert not any(id_time(x) for x in ("abc", "26120812592bet1", "261308125928bet1", "261208125928xyz1", None))
    assert log_time("2026-12-03T21:38:19+01:00") == datetime(2026, 12, 3, 20, 38, 19, tzinfo=utc)       # log 21:38:19 Lagos = id 20:38:17 UTC + 2 s
    u = lambda s: datetime(2026, 12, 5, 15, 35, s, tzinfo=utc)
    assert pair([("a", u(17), 10), ("b", u(25), 10)], [("T1", u(15), 10), ("T2", u(23), 10)]) == {"a": "T1", "b": "T2"}   # slip and rebet
    assert pair([("a", u(17), 10)], [("T", u(15), 20)]) == {}                    # other stake
    assert pair([("a", u(17), 10)], [("T", u(23), 10)]) == {}                    # ticket 6 s AFTER the log row: impossible
    assert pair([("a", u(40), 10)], [("T", u(10), 10)]) == {"a": "T"}            # 30 s before: still inside the window
    assert pair([("a", u(41), 10)], [("T", u(10), 10)]) == {}                    # 31 s: outside
    assert pair([("a", u(17), 10), ("b", u(17), 10)], [("T", u(15), 10)]) == {"a": "T"}   # a ticket is used once
    legs8 = ["Knockbreda FC v Portstewart FC", "Monza v Como 1907", "FK Spartak Subotica v FK Jedinstvo UB", "Wacker Innsbruck v FC Hertha Wels",
             "Alloa Athletic FC v Cove Rangers FC", "Tonbridge Angels v Dorking Wanderers", "FC Alverca v Sporting CP", "York City FC v Carlisle United"]
    lost = ["York City FC v Carlisle United", "Alloa Athletic FC v Cove Rangers FC", "Tonbridge Angels v Dorking Wanderers", "...(and 5 other matches)"]
    assert row_fits(lost, legs8) and not row_fits(lost, legs8[:7]) and not row_fits(lost, legs8[:7] + ["Other v Team"])
    assert row_fits(["Al-Raed Club v Al Bukiryah"], ["Al-Raed  Club v Al Bukiryah"]) and not row_fits(["A v B"], ["A v B", "C v D"])
    assert (outcome("Won"), outcome(" Lost "), outcome("Void"), outcome("Cashed Out"), outcome(None)) == ("won", "lost", None, None, None)
    print("all checks passed")
