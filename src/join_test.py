#!/usr/bin/env python3
"""Does arrivals.join() put the right pieces together? Hides a stretch of a quarter of the runs of a day, joins, and counts.
Usage: STELA_HOME=home join_test.py DAY ..."""
import os, random, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import arrivals as A, bench as B

name = lambda p: (p[0], p[3], p[4])
for day in sys.argv[1:]:
    runs, rnd = A.chains(B.rows('vehicles', day), B.SHAPES), random.Random(1)
    for hidden in (120, 300, 480):
        right = wrong = apart = 0
        for _ in range(5):
            for (line, tray), cs in runs.items():
                length, pieces, cuts = B.SHAPES[tray][-1][2], [], []
                for c in cs:
                    if rnd.random() < .25 and c[-1][0] - c[0][0] > hidden + 300:
                        s = rnd.uniform(c[0][0] + 100, c[-1][0] - hidden - 100)
                        a, b = [p for p in c if p[0] <= s], [p for p in c if p[0] >= s + hidden]
                        if len(a) > 3 and len(b) > 3 and a[-1][1] < length - A.BACK and b[0][1] > a[-1][1] + 50:
                            pieces += [a, b]; cuts.append((name(a[-1]), name(b[0]))); continue
                    pieces.append(c)
                after = {name(p): name(q) for r in A.join(pieces, length) for p, q in zip(r, r[1:])}
                for a, b in cuts:
                    right += after.get(a) == b; apart += a not in after; wrong += a in after and after[a] != b
        print(f'{day} hidden {hidden} s: to its own run {right}, to another bus {wrong}, left apart {apart}')
