"""Numbers about your bets, for the Stats tab. Read-only: bets.csv (what the bot placed) joined with results.csv (what My Bets settled).
Profit exists only for settled slips (Sync results, or Automated mode's money plan reads it): a pending slip counts in the odds
numbers but not in profit; an "unknown" one (My Bets could not find it) is in neither. A slip belongs to the day it was placed. Rows logged before sports were recorded have no sport. Stdlib only."""
import csv, os, statistics
from datetime import datetime
from math import prod

LOG, RESULTS = "bets.csv", "results.csv"
BANDS = [(1.0, 1.05), (1.05, 1.10), (1.10, 1.20), (1.20, 1.50), (1.50, 1e9)]
WEEK = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _rows(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        return list(csv.reader(f))[1:]  # by position: a file with a half-upgraded header still reads


def load():
    """Every slip in bets.csv with its result (if settled) and profit = payout - stake."""
    done = {r[0]: (r[1], _num(r[3])) for r in _rows(RESULTS) if len(r) >= 4}
    out = []
    for r in _rows(LOG):
        try:
            ts, total, stake = datetime.fromisoformat(r[0]), float(r[3]), float(r[4])
        except (IndexError, ValueError):
            continue  # a half-written line is skipped
        legs = [x.strip() for x in r[2].split(";")] if r[2] else []
        sports = [x for x in r[5].split(";")] if len(r) > 5 and r[5] else []
        odds = [_num(x) for x in r[6].split(";")] if len(r) > 6 and r[6] else []
        sports, odds = (sports if len(sports) == len(legs) else []), (odds if len(odds) == len(legs) else [])
        res, pay = done.get(r[0], (None, None))
        unknown = res == "unknown"  # My Bets could not find it (too old for Bet History): no result, but not pending either
        if res not in ("won", "lost") or pay is None:
            res, pay = None, None
        out.append({"ts": r[0], "day": r[0][:10], "hour": ts.hour, "weekday": ts.weekday(), "kind": r[1], "legs": legs, "sports": sports, "leg_odds": odds,
                    "total": total, "stake": stake, "result": res, "unknown": unknown, "profit": round(pay - stake, 2) if res else None})
    return sorted(out, key=lambda s: s["ts"])


def agg(slips):
    """Counts, money and odds for any group of slips."""
    st = [s for s in slips if s["result"]]
    won = sum(1 for s in st if s["result"] == "won")
    staked, sstaked = sum(s["stake"] for s in slips), sum(s["stake"] for s in st)
    profit = round(sum(s["profit"] for s in st), 2)
    odds, unknown = [s["total"] for s in slips], sum(1 for s in slips if s["unknown"])
    return {"slips": len(slips), "staked": round(staked, 2), "settled": len(st), "won": won, "lost": len(st) - won, "pending": len(slips) - len(st) - unknown, "unknown": unknown,
            "win_rate": round(100 * won / len(st), 1) if st else None, "profit": profit, "roi": round(100 * profit / sstaked, 1) if sstaked else None,
            "best_odds": max(odds) if odds else None, "avg_odds": round(sum(odds) / len(odds), 3) if odds else None,
            "combined": round(prod(odds), 3) if odds else None}


def brief(s):
    """One slip, small, for the lists."""
    return {k: s[k] for k in ("ts", "kind", "legs", "sports", "leg_odds", "total", "stake", "result", "profit")}


def streaks(slips):
    best_w = best_l = run = 0
    last = None
    for s in (x for x in slips if x["result"]):
        run = run + 1 if s["result"] == last else 1
        last = s["result"]
        if last == "won":
            best_w = max(best_w, run)
        else:
            best_l = max(best_l, run)
    return {"best_win": best_w, "best_loss": best_l, "now": run if last else 0, "now_is": last}


def report():
    slips = load()
    if not slips:
        return {"has_data": False}
    first = [s for s in slips if s["kind"] == "first"]
    settled = [s for s in slips if s["result"]]
    odds = [s["total"] for s in slips]
    day_names = sorted({s["day"] for s in slips})
    days = []
    for d in day_names:
        g = [s for s in slips if s["day"] == d]
        sp = {}
        for s in g:
            for k in filter(None, s["sports"]):
                sp[k] = sp.get(k, 0) + 1
        days.append({"day": d, "weekday": WEEK[datetime.fromisoformat(d).weekday()], "legs": sum(len(s["legs"]) for s in g), "first": sum(1 for s in g if s["kind"] == "first"),
                     "sports": sp, **agg(g), "best_slip": brief(max(g, key=lambda s: s["total"]))})
    legs = []  # every leg whose sport and price are known
    for s in slips:
        for i, k in enumerate(s["sports"]):
            if k and s["leg_odds"] and s["leg_odds"][i] is not None:
                legs.append({"sport": k, "match": s["legs"][i], "odds": s["leg_odds"][i], "ts": s["ts"], "slip": s})
    sports = []
    for k in sorted({l["sport"] for l in legs}):
        mine = [l for l in legs if l["sport"] == k]
        in_slips = {id(l["slip"]): l["slip"] for l in mine}.values()
        pure = [s for s in in_slips if set(s["sports"]) == {k}]  # every leg known and all of this sport
        top = max(mine, key=lambda l: l["odds"])
        a, p = agg(list(in_slips)), agg(pure)
        sports.append({"sport": k, "legs": len(mine), "share": round(100 * len(mine) / len(legs), 1), "avg_odds": round(sum(l["odds"] for l in mine) / len(mine), 3),
                       "max_odds": top["odds"], "max_match": top["match"], "max_ts": top["ts"], "min_odds": min(l["odds"] for l in mine), "slips": a["slips"],
                       "won": a["won"], "lost": a["lost"], "pending": a["pending"], "win_rate": a["win_rate"],
                       "pure": {"slips": p["slips"], "won": p["won"], "lost": p["lost"], "profit": p["profit"]}})
    sports.sort(key=lambda x: -x["legs"])
    mixed = agg([s for s in slips if len(set(filter(None, s["sports"]))) > 1])
    bands = [{"label": f"{lo:.2f}–{hi:.2f}" if hi < 1e9 else f"{lo:.2f}+", **agg([s for s in slips if lo <= s["total"] < hi])} for lo, hi in BANDS]
    lbands = [{"label": f"{lo:.2f}–{hi:.2f}" if hi < 1e9 else f"{lo:.2f}+", "legs": sum(1 for l in legs if lo <= l["odds"] < hi)} for lo, hi in BANDS]
    hours = [sum(1 for s in slips if s["hour"] == h) for h in range(24)]
    week = [{"name": WEEK[i], **{k: v for k, v in agg([s for s in slips if s["weekday"] == i]).items() if k in ("slips", "staked", "won", "lost", "profit", "best_odds")}} for i in range(7)]
    with_profit = [d for d in days if d["settled"]]
    wins = [s for s in settled if s["result"] == "won"]
    losses = [s for s in settled if s["result"] == "lost"]
    return {
        "has_data": True,
        "overall": {**agg(slips), "first": len(first), "rebets": len(slips) - len(first), "days": len(days), "avg_stake": round(sum(s["stake"] for s in slips) / len(slips), 2),
                    "max_stake": max(s["stake"] for s in slips), "median_odds": round(statistics.median(odds), 3), "lowest_odds": min(odds),
                    "total_legs": sum(len(s["legs"]) for s in slips), "avg_legs": round(sum(len(s["legs"]) for s in slips) / len(slips), 2),
                    "most_legs": max(len(s["legs"]) for s in slips), "first_ts": slips[0]["ts"], "last_ts": slips[-1]["ts"],
                    "returned": round(sum(s["stake"] + s["profit"] for s in settled), 2)},
        "legs": {"known": len(legs), "unknown": sum(len(s["legs"]) for s in slips) - len(legs),
                 "avg_odds": round(sum(l["odds"] for l in legs) / len(legs), 3) if legs else None,
                 "highest": max(({k: l[k] for k in ("sport", "match", "odds", "ts")} for l in legs), key=lambda l: l["odds"]) if legs else None},
        "days": days,
        "highlights": {
            "best_day": max(with_profit, key=lambda d: d["profit"]) if with_profit else None,
            "worst_day": min(with_profit, key=lambda d: d["profit"]) if with_profit else None,
            "busiest_day": max(days, key=lambda d: d["slips"]),
            "highest_odds_day": max(days, key=lambda d: d["best_odds"]),
            "highest_combined_day": max(days, key=lambda d: d["combined"]),
            "highest_slip": brief(max(slips, key=lambda s: s["total"])),
            "lowest_slip": brief(min(slips, key=lambda s: s["total"])),
            "biggest_win": brief(max(wins, key=lambda s: s["profit"])) if wins else None,
            "biggest_loss": brief(min(losses, key=lambda s: s["profit"])) if losses else None,
            "highest_won": brief(max(wins, key=lambda s: s["total"])) if wins else None,
            "most_legs": brief(max(slips, key=lambda s: len(s["legs"]))),
            "streaks": streaks(slips)},
        "sports": sports, "mixed": mixed, "bands": bands, "leg_bands": lbands, "hours": hours, "week": week,
        "kinds": [{"kind": k, **agg([s for s in slips if s["kind"] == k])} for k in ("first", "rebet") if any(s["kind"] == k for s in slips)],
        "top": [brief(s) for s in sorted(slips, key=lambda s: -s["total"])[:5]]}
