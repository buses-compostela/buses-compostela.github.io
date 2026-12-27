#!/usr/bin/env python3
"""A second score for the feed, from a source the truth never uses: every question of a day, also those the truth leaves out because
a bus may have passed unseen, against the next arrival the operator's app counts in (truth_check.app_arrivals). It sees what
bench.py cannot: the places where the truth loses a bus (a change of the reported trayecto, a gap in the reports). It is no
replacement: the app counts in buses that were not there, and only at the 50 logged stops. First stops are left out (the app counts
arrivals there, riders want departures), and so are questions asked within 30 s after an arrival and in the last hour.
Prints the capped mean error of the feed and of the timetable for all questions, for those the truth keeps, and for those it leaves
out. With the name of a part of the method (bench.OPTIONS), also the paired change from the feed without that part to the full feed
(negative: the part helps; interval from a bootstrap over half hours).
Usage: STELA_HOME=home app_score.py DAY [OPTION]"""
import bisect, collections, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench as B
from truth_check import app_arrivals
FAR = 10 ** 7

def rows(day, **options):
    """{(time, stop, line): row of bench.run} for every question. Where the truth has no answer, `actual` is None."""
    real = day.truth.next
    day.truth.next = lambda k, t: (lambda a: t + FAR if a is None else a)(real(k, t))
    try: S = B.run(day, rides=False, **options)[0]
    finally: del day.truth.next
    for r in S:
        if r['actual'] > FAR / 2: r['actual'] = None
    return {(r['now'], r['stop'], r['line']): r for r in S}

def score(day, full, part=None):
    ev = app_arrivals(day.day); end = max(k[0] for k in full)
    def answer(k):
        v = ev.get(k[1:]); i = bisect.bisect_left(v, k[0] + 30) if v else 0
        return v[i] - k[0] if v and i < len(v) and v[i] - k[0] <= 3600 and not (i and v[i - 1] > k[0] - 30) else None
    e = lambda x, a: 600 if x is None else min(600, abs(x - a))
    for name, keep in (('all questions', lambda r: True), ('kept by the truth', lambda r: r['actual'] is not None), ('left out by it', lambda r: r['actual'] is None)):
        g = collections.defaultdict(list); n = feed = tt = 0
        for k, r in full.items():
            a = None if r['first'] or k[0] > end - 3600 or not keep(r) or part is not None and k not in part else answer(k)
            if a is None: continue
            n += 1; feed += e(r['new_feed'], a); tt += e(r['timetable'], a)
            if part is not None: g[int(k[0] // 1800)].append(e(r['new_feed'], a) - e(part[k]['new_feed'], a))
        if not n: continue
        out = f'  {name:18s} {n:6d}: feed {feed / n:5.1f} s, timetable {tt / n:5.1f} s'
        if part is not None:
            v = [(sum(x), len(x)) for x in g.values()]; rnd = random.Random(0); d = [x for w in g.values() for x in w]
            boot = sorted((lambda s: sum(x for x, _ in s) / sum(c for _, c in s))(rnd.choices(v, k=len(v))) for _ in range(2000))
            out += f'; with the part {sum(d) / n:+.2f} s (95% {boot[50]:+.2f} to {boot[1949]:+.2f}), better {sum(x < 0 for x in d)}, worse {sum(x > 0 for x in d)}'
        print(out)

if __name__ == '__main__':
    day = B.Day(sys.argv[1]); opt = sys.argv[2] if len(sys.argv) > 2 else None
    print(sys.argv[1], f'(without "{opt}" -> full method)' if opt else '')
    score(day, rows(day), rows(day, **B.OPTIONS[opt]) if opt else None)
