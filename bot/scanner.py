"""Log-only SportyBet live scanner with result tracking. Places no bets. Stdlib only.

Flags live football matches where the leader is up MIN_LEAD+ goals, picks the leading team
to win, and logs the leader's 1X2 odds and isActive flag to signals.csv.
When a flagged match leaves the live list, its last seen score is logged to results.csv
with won=1/0 for each signal. Pending (unfinished) matches are kept in memory only.
"""
import csv, gzip, http.client, json, os, threading, time, urllib.parse, urllib.request

# The site's own smaller feed (configurableLiveOrPrematchEvents, ~16 KB) was tested and returned NO 1X2 odds,
# so the bot stays on this larger feed until we find where the small one keeps the odds.
URL = "https://www.sportybet.com/api/ng/factsCenter/liveOrPrematchEvents?sportId=sr%3Asport%3A1&_t={}"
# The bot polls the site's small feed instead: ~16 KB, same matches and scores, but no odds (it reads the price
# from the page when it clicks). scanner.py itself keeps logging from the big feed because it needs the odds.
FAST_URL = ("https://www.sportybet.com/api/ng/factsCenter/configurableLiveOrPrematchEvents"
            "?sportId=sr%3Asport%3A1&withTwoUpMarket=true&withOneUpMarket=true&_t={}")
HEADERS = {"clientid": "web", "operid": "2", "platform": "web", "accept": "*/*", "accept-language": "en",
           "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                         "Chrome/158.0.0.0 Safari/537.36",
           "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Google Chrome";v="158"',
           "sec-ch-ua-mobile": "?0", "sec-ch-ua-platform": '"Windows"',
           "sec-fetch-dest": "empty", "sec-fetch-mode": "same-origin", "sec-fetch-site": "same-origin",
           "referer": "https://www.sportybet.com/ng/sport/football/live_list/"}
MIN_LEAD = 2
POLL_SECONDS = 3       # scanner.py logger (big feed)
FAST_POLL_SECONDS = 1  # bot (small feed, ~20 KB). Watch for 403 errors if you go lower.
REQUEST_TIMEOUT = 5  # seconds before a stuck request is abandoned
MISS_LIMIT = 10      # consecutive polls an event may be absent before it counts as finished
OUT, RESULTS = "signals.csv", "results.csv"
FIELDS = ["ts", "event", "match", "minute", "score", "lead", "leader", "odds", "is_active", "market_status"]
RFIELDS = ["event", "match", "signal_ts", "minute", "score", "lead", "leader", "odds", "is_active",
           "final_score", "last_minute", "won"]


_local = threading.local()  # one kept-alive connection per host PER THREAD (the bot fetches several sports in parallel)


def fetch(url=None):
    """GET the live list (gzip, one reused connection per host). Returns (data, bytes downloaded)."""
    u = urllib.parse.urlsplit((url or URL).format(int(time.time() * 1000)))
    _conns = _local.__dict__.setdefault("conns", {})
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    for attempt in (1, 2):  # a dropped idle connection is replaced once, silently
        try:
            c = _conns.get(u.netloc) or _conns.setdefault(u.netloc, cls(u.netloc, timeout=REQUEST_TIMEOUT))
            c.request("GET", u.path + "?" + u.query, headers={**HEADERS, "accept-encoding": "gzip"})
            r = c.getresponse()
            raw = r.read()
            break
        except Exception:
            _conns.pop(u.netloc, None)
            if attempt == 2:
                raise
    if r.status != 200:
        raise RuntimeError(f"HTTP {r.status}")
    n = len(raw)
    if r.getheader("content-encoding") == "gzip":
        raw = gzip.decompress(raw)
    return json.loads(raw), n


def signals(data):
    """Return (live_match_count, [signal dicts], {event: (score, minute or None)} for every listed match)."""
    live, out, seen = 0, [], {}
    for t in data.get("data", []):
        for e in t.get("events", []):
            if ":" not in e.get("setScore", ""):
                continue
            is_live = e.get("matchStatus") in ("H1", "H2", "HT")  # HT = half time, still bettable
            minute = int((e.get("playedSeconds") or "45:00").split(":")[0]) if is_live else None
            seen[e["eventId"]] = (e["setScore"], minute)
            if not is_live:
                continue
            live += 1
            h, a = map(int, e["setScore"].split(":"))
            lead = abs(h - a)
            if lead < MIN_LEAD:
                continue
            outcome_id = "1" if h > a else "3"
            m = next((m for m in e.get("markets", []) if m["id"] == "1"), None)
            o = next((o for o in m["outcomes"] if o["id"] == outcome_id), None) if m else None
            out.append({"event": e["eventId"], "match": f'{e["homeTeamName"]} v {e["awayTeamName"]}',
                   "home": e["homeTeamName"], "away": e["awayTeamName"],
                   "minute": minute, "score": e["setScore"], "lead": lead,
                   "leader": "home" if h > a else "away", "odds": o and o["odds"],
                   "is_active": o and o["isActive"], "market_status": m and m["status"]})
    return live, out, seen


def settle(p, w):
    """Write one results row per signal of a finished match."""
    h, a = map(int, p["score"].split(":"))
    for r in p["rows"]:
        margin = h - a if r["leader"] == "home" else a - h
        w.writerow({"event": r["event"], "match": r["match"], "signal_ts": r["ts"], "minute": r["minute"],
                    "score": r["score"], "lead": r["lead"], "leader": r["leader"], "odds": r["odds"],
                    "is_active": r["is_active"], "final_score": p["score"], "last_minute": p["minute"],
                    "won": int(margin > 0)})


def main():
    seen_keys, pending = set(), {}
    fresh, rfresh = not os.path.exists(OUT), not os.path.exists(RESULTS)
    with open(OUT, "a", newline="") as f, open(RESULTS, "a", newline="") as rf:
        w, rw = csv.DictWriter(f, FIELDS, extrasaction="ignore"), csv.DictWriter(rf, RFIELDS, extrasaction="ignore")
        if fresh:
            w.writeheader()
        if rfresh:
            rw.writeheader()
        while True:
            try:
                data, _ = fetch()
                live, sigs, seen = signals(data)
                new = 0
                for s in sigs:
                    key = (s["event"], s["score"])
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    new += 1
                    row = {"ts": time.strftime("%H:%M:%S"), **s}
                    w.writerow(row)
                    f.flush()
                    p = pending.setdefault(s["event"], {"rows": [], "miss": 0, "score": s["score"], "minute": s["minute"]})
                    p["rows"].append(row)
                    print("  NEW", s)
                done = 0
                for eid, p in list(pending.items()):
                    if eid in seen:
                        p["miss"] = 0
                        p["score"] = seen[eid][0]
                        p["minute"] = seen[eid][1] or p["minute"]
                    else:
                        p["miss"] += 1
                        if p["miss"] >= MISS_LIMIT:
                            settle(pending.pop(eid), rw)
                            rf.flush()
                            done += 1
                print(f"[{time.strftime('%H:%M:%S')}] live={live} lead>={MIN_LEAD}={len(sigs)} new={new} "
                      f"logged={len(seen_keys)} pending={len(pending)} settled_now={done}")
            except Exception as ex:
                print(f"[{time.strftime('%H:%M:%S')}] error: {ex}")
            time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
