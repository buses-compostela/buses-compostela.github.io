#!/usr/bin/env python3
"""Checks the truth of bench.py (arrivals.py) against a source it never uses: the countdown of the operator's app, which knows its
buses. The app counts a bus in when its countdown is at 1 min or less and then jumps up by 3 min or more. Prints how many of those
arrivals have a pass in the truth, the same with the arrivals moved by 7 min (what chance gives), and how many scored cases have such
an arrival more than 4 min before the answer (a bus the truth may have missed; the app also counts in buses that were not there).
On 2026-12-22 to -24: 94 to 96% within 90 s, by chance 2 to 3%; about 1% of cases.
Usage: STELA_HOME=home truth_check.py DATE ..."""
import bisect, collections, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bench as B
from arrivals import ts

def app_arrivals(day):
    """{(stop, line): [time]}"""
    log, out = collections.defaultdict(list), collections.defaultdict(list)
    for p in B.rows('eta', day):
        if p['op_min'] is not None: log[(p['stop'], p['line'])].append((ts(p['t']), ts(p['t']) + 60 * p['op_min'], p['op_min']))
    for k, v in log.items():
        v.sort()
        for a, b in zip(v, v[1:]):
            if b[0] - a[0] <= 130 and a[2] <= 1 and b[1] - a[1] >= 180: out[k].append((a[1] + b[0]) / 2 if a[1] < b[0] else a[1])
    return out

def near(v, t, w):
    i = bisect.bisect_left(v, t - w)
    return i < len(v) and v[i] <= t + w

def main(days):
    for day in days:
        truth, ev = B.Truth(day), app_arrivals(day)
        hidden = lambda k, t: any(lo - 60 < t < hi + 60 for lo, hi in truth.unseen.get(k, []))
        print(day)
        for first in (False, True):
            for shift in (0, 420, -420):
                v = [(k, t + shift) for k, x in ev.items() if (k in truth.first) == first for t in x]
                seen = [(k, t) for k, t in v if not hidden(k, t)]
                if seen: print(f'  {"first stops" if first else "other stops"}, moved {shift:+4d} s: {len(v)} app arrivals, {100 - 100 * len(seen) / len(v):.0f}% where a bus may pass unseen; of the rest',
                               ', '.join(f'{100 * sum(near(truth.times.get(k, []), t, w) for k, t in seen) / len(seen):.0f}% have a pass within {w} s' for w in (90, 180)))
        n = missed = 0
        for now in sorted({ts(p['t']) for p in B.rows('eta', day)}):
            for k, v in ev.items():
                a = truth.next(k, now)
                if a is None: continue
                n += 1; i = bisect.bisect_right(v, now + 60); missed += i < len(v) and v[i] < a - 240
        print(f'  {n} cases with an answer, {100 * missed / n:.1f}% with an app arrival over 4 min before it')

if __name__ == '__main__': main(sys.argv[1:])
