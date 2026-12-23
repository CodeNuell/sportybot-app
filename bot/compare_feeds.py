"""Compare SportyBet's live-list endpoints: download size, time, and whether our parser can read each one."""
import time
import scanner

BASE = "https://www.sportybet.com/api/ng/factsCenter/"
URLS = {
    "old (liveOrPrematchEvents)": BASE + "liveOrPrematchEvents?sportId=sr%3Asport%3A1&_t={}",
    "site's own (configurableLive...)": BASE + "configurableLiveOrPrematchEvents?sportId=sr%3Asport%3A1"
                                               "&withTwoUpMarket=true&withOneUpMarket=true&_t={}",
}

for rnd in (1, 2):
    print(f"--- round {rnd}")
    for name, url in URLS.items():
        scanner.URL = url
        t = time.time()
        try:
            data, n = scanner.fetch()
            dt = time.time() - t
            live, sigs, seen = scanner.signals(data)
            print(f"{name}: {n / 1024:.0f} KB downloaded, {dt:.1f}s, matches with a score={len(seen)}, "
                  f"live={live}, lead>={scanner.MIN_LEAD}: {len(sigs)}, "
                  f"with open 1X2 odds: {sum(1 for s in sigs if s['odds'] and s['is_active'])}")
        except Exception as ex:
            print(f"{name}: failed - {type(ex).__name__}: {ex}")
