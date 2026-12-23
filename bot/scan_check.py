"""Why does the bot see so few games? For each enabled sport it polls the live feed a few times and shows how many
matches survive each rule. Places nothing. Run next to bot.py:  py scan_check.py"""
import time, urllib.parse
import rules, scanner

POLLS = 3
ORDER = ["min_lead", "min_minute", "max_minute", "min_period", "max_remaining", "max_trailing_score"]


def feed_url(base, sport_id):
    return base.replace("sportId=sr%3Asport%3A1", "sportId=" + urllib.parse.quote(sport_id, safe=""))


for name, sp in rules.load()["sports"].items():
    if not sp.get("enabled"):
        continue
    r = rules.crits(sp["rules"])
    sport = rules.with_live(sp, r)
    print(f"\n=== {name}  live={sport['live']}  rules={r}")
    for label, base in (("small feed", scanner.FAST_URL), ("big feed", scanner.URL)):
        seen = []
        for i in range(POLLS):
            try:
                data, kb = scanner.fetch(feed_url(base, sp["sport_id"]))
            except Exception as ex:
                seen.append(f"error({ex})")
                continue
            events = [e for t in data.get("data", []) for e in t.get("events", [])]
            seen.append(f"{len(events)} events/{kb / 1024:.0f}KB")
            if i < POLLS - 1:
                time.sleep(1)
        print(f"  {label}: events per poll: {', '.join(seen)}")
        if "error" in seen[-1]:
            continue
        statuses = {}
        for e in events:
            statuses[e.get("matchStatus")] = statuses.get(e.get("matchStatus"), 0) + 1
        live = [e for e in events if (e.get("matchStatus") or "").lower().startswith(tuple(p.lower() for p in sport["live"]))]
        led = rules.leads(data, sport)
        print(f"    statuses: {statuses}")
        print(f"    in a counted live period: {len(live)} | with a leader: {len(led)} | "
              f"clock given (remainingTimeInPeriod): {sum(1 for e in live if e.get('remainingTimeInPeriod'))}/{len(live)}")
        stage = {"odds": r["odds"]}
        for key in (k for k in ORDER if k in r):
            stage[key] = r[key]
            n = sum(rules.qualifies({**s, "odds": r["odds"][0], "is_active": 1}, stage) for s in led)
            print(f"    after {key} {r[key]}: {n}")
