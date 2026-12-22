#!/usr/bin/env python3
"""Score the tracker on a recording, replayed as the live server runs it (assignment after every poll).
Accuracy: about once a minute after 25 min of warm-up, buses that tracker A (anchors on) holds as anchored and more than 1.5 km into the
trip are the ground truth, and tracker B (anchors off) is scored on them. Stability: for each track of B, the trip published after each
poll while the track is live: changes, flip-backs (A, B, A within 15 min), and delay steps over 600 s on the same published trip.
Usage: STELA_HOME=home eval_tracker.py REC.jsonl[.gz] [CODE_DIR]
home holds out/gtfs.zip (default: the repository). CODE_DIR (default: this folder) holds the tracker to score, so two variants can be
compared on one recording."""
import sys, os, json, gzip, collections
sys.path.insert(0, sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(os.path.abspath(__file__)))
import tracker as T, rt_server as R
from datetime import datetime

path = sys.argv[1]
rows = [json.loads(l) for l in (gzip.open(path, 'rt') if path.endswith('.gz') else open(path))]
rows.sort(key=lambda r: (r['poll'], r['pos_time']))
polls = collections.OrderedDict()
for r in rows: polls.setdefault(r['poll'], []).append(r)
A, B = T.Tracker(anchor=True), T.Tracker(anchor=False)
right = total = 0; t0 = None; last = 0
pub = collections.defaultdict(list)     # B track id -> [(t, trip or None, delay)]
for poll, rs in polls.items():
    tp = datetime.fromisoformat(poll).timestamp()
    obs = [dict(line=r['line'], tray=r['tray'], lat=r['lat'], lon=r['lon'], spd=r['spd'] or 0, hdg=r.get('hdg'),
                t=datetime.fromisoformat(r['pos_time']).replace(tzinfo=R.TZ).timestamp()) for r in rs]
    A.associate(obs, tp); B.associate(obs, tp)
    asgB = B.assignment('full')
    for tr in B.tracks:
        if tp - tr.last[0] <= 90:
            e = asgB.get(tr.id); pub[tr.id].append((tp, e[0] if e else None, e[1] if e else None))
    t0 = t0 or tp
    if tp - t0 < 1500 or tp - last < 55: continue
    last = tp; asgA = A.assignment('hungarian'); byB = {(t.line, t.pts[0][0]): t for t in B.tracks}
    for ta in A.tracks:
        e = asgA.get(ta.id); k = (ta.line, ta.pts[0][0])
        if e and e[2] and tp - ta.last[0] <= 90 and ta.hyp[e[0]].prog > 1500 and k in byB:
            total += 1; eb = asgB.get(byB[k].id); right += bool(eb) and eb[0] == e[0]
changes = flipbacks = steps = matched = live = 0
for seq in pub.values():
    live += len(seq); matched += sum(1 for x in seq if x[1])
    trips = [x for x in seq if x[1]]
    for a, b in zip(trips, trips[1:]):
        if a[1] != b[1]: changes += 1
        elif abs(b[2] - a[2]) > 600: steps += 1
    hist = []   # trip runs; a flip-back is X, then Y, then X again within 15 min
    for t, trip, _ in trips:
        if not hist or hist[-1][1] != trip: hist.append((t, trip))
    flipbacks += sum(1 for a, b, c in zip(hist, hist[1:], hist[2:]) if a[1] == c[1] and c[0] - a[0] <= 900)
print(f"right trip {right}/{total} = {100 * right / max(1, total):.1f}% | live track-polls matched {100 * matched / max(1, live):.1f}% | "
      f"published trip changes {changes}, flip-backs {flipbacks}, delay steps >600 s {steps} | tracks {len(pub)}")
