"""Compare actual win rate against the win rate the odds imply. Reads results.csv. Stdlib only."""
import csv

MIN_END_MINUTE = 85  # ignore matches last seen before this (abandoned or feed dropped them early)
BUCKETS = [(1.0, 1.05), (1.05, 1.10), (1.10, 1.20), (1.20, 99)]

rows = [r for r in csv.DictReader(open("results.csv")) if r["is_active"] == "1" and r["odds"]
        and int(r["last_minute"] or 0) >= MIN_END_MINUTE]
print(f"{len(rows)} bettable settled signals ({len({r['event'] for r in rows})} matches)\n")
print(f"{'odds':<11}{'n':>5}{'wins':>6}{'win%':>8}{'needed%':>9}{'flat ROI':>10}")
for lo, hi in BUCKETS + [(0, 99)]:
    g = [r for r in rows if lo <= float(r["odds"]) < hi]
    if not g:
        continue
    wins = sum(int(r["won"]) for r in g)
    need = 100 * sum(1 / float(r["odds"]) for r in g) / len(g)
    roi = 100 * sum((float(r["odds"]) - 1) if r["won"] == "1" else -1 for r in g) / len(g)
    label = "ALL" if (lo, hi) == (0, 99) else f"{lo:.2f}-{hi:.2f}"
    print(f"{label:<11}{len(g):>5}{wins:>6}{100 * wins / len(g):>7.1f}%{need:>8.1f}%{roi:>9.1f}%")
