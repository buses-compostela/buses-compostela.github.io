#!/usr/bin/env python3
"""The progress chart of the bench page: every version of the method on the same questions, scored against today's truth, and the
experiments that were not kept.

  progress.py rows SRC DAY OUT.pkl [--ask ROWS.pkl] HISTORY_DAY...
      What the code in SRC (the src/ of any commit, `git archive COMMIT src | tar -x -C DIR`) predicts for every question of DAY,
      also where its own truth has no answer: prepares the day with that version's bench.py, runs it, and saves
      [(time, stop, line, new_feed, current_feed, app, timetable)]. --ask: ask the questions of these rows (the first bench asked
      only where the log had an answer). STELA_HOME: a home whose zip has the day.
  progress.py score DIR DAY
      Scores DIR/<version>-rows-DAY.pkl of every version in VERSIONS against the truth of this code on the questions with a known
      answer that every version was asked, and writes DIR/score-DAY.json. STELA_HOME as above.
  progress.py page DIR OUT.json [--check DAY] DAY...
      Joins the days (mean of the days' capped means) with TRIED and writes the chart's data. --check: a day that was not used to
      design the versions from CHECK_SINCE on, given apart.

The capped mean is the one of bench.py: absolute error, at most 600 s, 600 s without an answer."""
import json, os, pickle, sys

# (id, when it went live, label in the chart, label in the table, source of its predictions). The first feed is the constant delay
# of the first bench.
VERSIONS = [
    ('first', '2026-12-21', 'First feed: constant delay', 'First feed: each bus keeps the delay it has', ('51a5873', 'current_feed')),
    ('51a5873', '2026-12-22', 'Learned times between stops', 'Times between stops learned from past runs', None),
    ('57b208b', '2026-12-22', 'Matching by reported route, trips without a bus', 'Buses matched to trips by the route they report, and trips predicted before their bus starts', None),
    ('34b9cd8', '2026-12-22', 'No finished trips', 'A bus never takes a trip it has finished', None),
    ('89c222f', '2026-12-23', 'Time of day', 'Time of day in travel times', None),
    ('e1b1340', '2026-12-24', 'Late departures kept 20 min', 'Late departures kept for 20 minutes', None),
    ('f1faf79', '2026-12-25', 'Holidays, absent bus', 'Holiday timetables, and a late start when no bus is at the first stop', None),
    ('a715797', '2026-12-27', 'Parked buses', 'No trips for parked buses', None),
    ('51457ba', '2026-12-27', 'Buses followed along the route', 'Each bus followed along its route', None),
    ('1385a9a', '2026-12-27', 'Departures wait for a bus', 'Departures wait for a bus to arrive', None),
    ('39ffae1', '2026-12-27', 'Standing bus waits for its timetable', 'A standing bus waits for its timetable', None),
    ('c48a523', '2026-12-27', 'Bus past its first stop has not left', 'A bus waiting past its first stop has not left (it changes first stops, which these cases hardly have)', None),
    ('5b09d4b', '2026-12-27', 'A trip that ran is over', 'A trip that ran is over', None),
    ('427e729', '2026-12-27', 'Wrong route label', 'A bus with the wrong route label takes the trip it drives', None),
    ('fb60020', '2026-12-27', 'Shapes without skipped loops', 'Route shapes without loops that buses skip', None),
    ('ecc42f2', '2026-12-27', 'Bus at its terminal has not left', 'A bus near its first stop before the departure is at the start of its trip', None),
    ('cb9044f', '2026-12-28', 'Trip that does not fit stays away', 'A trip that does not fit a bus no longer comes back to it', None),
    ('5d9d06d', '2026-12-28', 'Recent buses count less far ahead', 'What slowed the last buses counts less for stops reached much later', None),
    ('55d1cbb', '2026-12-28', 'Canceled trips when a line stops', 'Trips of a line that has stopped running are canceled (it changes nothing here: these cases need a bus that came)', None),
    ('822ae6e', '2026-12-30', 'Late lines today, own pace', 'Trips not started leave as late as the line does today, and each bus keeps part of its own pace', None),
    ('05ae56e', '2026-12-30', 'Shapes on the road buses drive', '21 more route shapes on the road buses drive', None),
    ('ccee5b9', '2026-12-30', 'Overdue trips keep their prediction', 'A trip long overdue without a bus keeps its prediction', None),
]

CHECK_SINCE = '2026-12-27'      # the versions from this date on were designed on the days before the --check day and checked on it

# Experiments that were not kept: (version they were tried on, label, change of the capped mean in s on each day tried, as measured
# then against that version; negative is better). Kept needs a gain on every day tried and on a day not used to design the change.
TRIED = [
    ('34b9cd8', 'Start delay of the last hour for trips without a bus', [1.6, -0.2]),
    ('34b9cd8', 'Usual start delay of departures already late', [2.5, 1.4]),
    # the next three were recorded as a range in percent over two periods (-0.4 to +1.3, -0.6 to +0.7, -0.5 to +2.2% of 124 s)
    ('89c222f', 'Next trip of a bus from links between trips', [-0.5, 1.6]),
    ('89c222f', 'Only buses whose trip is certain are followed', [-0.7, 0.9]),
    ('89c222f', 'Small trees on the pace of a bus and the gap to the bus ahead', [-0.6, 2.7]),
    ('e1b1340', 'Usual lateness of each trip', [0.0, -1.0]),
    ('a715797', 'Longer history of each stretch', [0.1, -0.1]),
    ('51457ba', 'Trip reserved for the bus seen leaving on it', [0.5, 1.4, 0.0, -1.7, -0.1]),
    ('51457ba', 'Any arriving bus for any departure, usual pace', [1.0, -1.7, -1.2, -2.9, 0.5]),
    ('51457ba', 'Bus of the trip before by its label, fast pace', [0.1, 0.4, -0.1, -0.5, -3.2]),
    ('51457ba', 'Buses in order of arrival, whether or not the trip before has a bus', [-0.5, -1.7, -0.9, -0.8, -2.8]),
    ('1385a9a', 'Overdue trip kept while a bus is on its way', [0.0, 0.0, 0.0, -1.2, 0.0]),
    ('1385a9a', 'The same for 40 minutes', [-0.4, -0.3, 0.4, -1.0, 0.0]),
    ('1385a9a', 'Departure not before any bus of the line can be there', [-0.3, 0.0, 0.1, 0.0, 0.1]),
    ('1385a9a', 'Late start after 5 minutes without a bus near the first stop', [0.0, -0.1, 0.1, 0.1, 0.8]),
    ('1385a9a', 'No trip for a bus far from the start of its route', [6.2, 4.6, 7.3, 2.7, 3.4]),
    ('1385a9a', 'Vehicle identity from the second of each report', [1.9, 3.4, 1.3, 1.5, 2.0]),
    ('1385a9a', 'The same, strictest version', [0.0, 0.9, 1.0, 0.0, -0.1]),
    ('1385a9a', 'Next trip of a bus from the order of the timetable', [0.2, 0.5, 0.4, 0.0, 0.0]),
    ('1385a9a', 'Standing bus: the rest of the stretch capped by distance', [-3.2, -3.2, -4.3, -5.0, -4.4]),
    ('1385a9a', 'Standing bus: departure counted 150 m past the stop', [-3.1, -3.7, -4.9, -10.2, -6.3]),
    ('c48a523', 'Waiting bus also in the travel-time model', [0.2, 0.1, 0.2, 0.0, -0.1]),
    ('5b09d4b', 'Pairs of trips by service number', [0.1, 0.0, 0.1, 0.0, 0.0]),
    ('5b09d4b', 'A trip is over only near its last stop', [0.3, 0.2, 0.4, 0.1, 0.0]),
    ('5b09d4b', 'No update for a trip left on the way', [0.4, 0.7, 0.3, 0.0, 0.0]),
    ('fb60020', 'Rule for early buses that wait at a stop on the way', [0.2, 0.2, -0.2, -0.1, 0.0]),
    ('fb60020', 'No trip for a bus that would start it over 20 minutes late', [4.6, 2.5, 1.2, 0.4, 1.6]),
    ('ecc42f2', 'Bus of each trip as the operator app links it', [-1.4, -0.1, -0.6, -1.7, -1.2]),
    ('ecc42f2', 'Departure waits for the bus the operator app links to it', [-0.1, 0.1, 0.1, 1.1, 0.0]),
    ('ecc42f2', 'Trip held on its bus unless another fits clearly better', [0.6, 0.4, 0.3, 0.4, 0.2]),
    ('ecc42f2', 'Repeated positions of the source dropped', [-0.3, -0.15, -0.05, 0.22, 1.23]),
    ('ecc42f2', 'Traffic nearby in place of the whole city', [0.5, 0.1, 0.5, 2.2, 1.5]),
    ('ecc42f2', 'Recent buses weighted by how recent they are', [0.1, -1.4, 0.2, -1.3, -0.8]),
    ('ecc42f2', 'Usual lateness of each route at its first stop', [-0.23, -1.13, -2.02, -0.97, -0.52]),
    ('ecc42f2', 'Departure moved by the lateness of the bus expected to make it', [0.94, -1.03, -1.21, -1.68, -0.56]),
    ('ecc42f2', 'Small trees for departure times', [1.2, -1.0, -2.4, -1.7, -1.1]),
    ('55d1cbb', 'No trip for a bus that drives away from its route', [-0.1, 0.0, 0.0, 0.3, -0.2]),
]

def rows(src, day, out, history, ask=None):
    sys.path.insert(0, src)
    import bench as B
    B.prepare(day, history)
    D = B.Day(day); real = D.truth.next
    D.truth.next = lambda k, t: (lambda a: t + 10 ** 7 if a is None else a)(real(k, t))       # keep the questions without an answer
    if ask:
        want = {}
        for r in pickle.load(open(ask, 'rb')): want.setdefault(r[0], []).append(r[1:3])
        def full(e):
            have = {(q['stop'], q['line']) for q in e[3]}
            return (*e[:3], e[3] + [dict(stop=s, line=l, t=None, op_min=None, op_time=None, ours_s=None) for s, l in want.get(e[1], []) if (s, l) not in have])
        D.stream = [full(e) if e[0] == 'query' else e for e in D.stream]
    try: S = B.run(D, since=0, rides=False)[0]
    except TypeError: S = B.run(D)[0]
    pickle.dump([(r['now'], r['stop'], r['line'], r.get('new_feed'), r.get('current_feed'), r.get('app'), r.get('timetable')) for r in S], open(out, 'wb'))
    print(day, len(S), 'questions')

def stats(errors):
    e = sorted(errors); n = len(e)
    return dict(n=n, capped=round(sum(e) / n, 2), median=round(e[n // 2], 1), over300=round(100 * sum(x > 300 for x in e) / n, 2))

def score(d, day):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import bench as B
    truth = B.Truth(day); P = {}
    for v, _, _, _, src in VERSIONS:
        commit, col = src or (v, 'new_feed')
        P[v] = {r[:3]: r[3 if col == 'new_feed' else 4] for r in pickle.load(open(f'{d}/{commit}-rows-{day}.pkl', 'rb'))}
    last = {r[:3]: r for r in pickle.load(open(f'{d}/{VERSIONS[-1][0]}-rows-{day}.pkl', 'rb'))}
    keys = set.intersection(*(set(p) for p in P.values())); case = {}
    for k in keys:
        a = truth.next((k[1], k[2]), k[0])
        if a is not None: case[k] = a - k[0]
    err = lambda x, a: 600 if x is None else min(600, abs(x - a))
    out = dict(day=day, questions=len(last), asked_of_all=len(keys), cases=len(case),
               versions={v: stats([err(p[k], a) for k, a in case.items()]) for v, p in P.items()},
               app=stats([err(last[k][5], a) for k, a in case.items()]), timetable=stats([err(last[k][6], a) for k, a in case.items()]))
    json.dump(out, open(f'{d}/score-{day}.json', 'w'), indent=1)
    print(day, out['cases'], 'cases of', out['questions'], 'questions |', 'app', out['app']['capped'], 'timetable', out['timetable']['capped'], '|',
          ' '.join(f"{v} {s['capped']:.1f}" for v, s in out['versions'].items()))

def page(d, out, days, check=None):
    S = [json.load(open(f'{d}/score-{day}.json')) for day in days]
    mean = lambda f: round(sum(f(s) for s in S) / len(S), 1)
    level = {v[0]: mean(lambda s: s['versions'][v[0]]['capped']) for v in VERSIONS}
    steps = [dict(kind='app', short='STELA Bus app', label='STELA Bus app', value=mean(lambda s: s['app']['capped']), days=[s['app']['capped'] for s in S])]
    for v, when, short, label, _ in VERSIONS:
        steps.append(dict(kind='kept', short=short, label=label, when=when, value=level[v], days=[s['versions'][v]['capped'] for s in S],
                          median=mean(lambda s: s['versions'][v]['median']), over300=mean(lambda s: s['versions'][v]['over300'])))
        for on, what, deltas in TRIED:
            if on == v: steps.append(dict(kind='tried', label=what, when=when, change=round(sum(deltas) / len(deltas), 1), tried_on=len(deltas),
                                          value=round(level[v] + sum(deltas) / len(deltas), 1)))
    j = dict(days=days, cases=sum(s['cases'] for s in S), timetable=mean(lambda s: s['timetable']['capped']), steps=steps)
    if check:
        c = json.load(open(f'{d}/score-{check}.json'))
        first = next(v[0] for v in VERSIONS if v[1] >= CHECK_SINCE); before = VERSIONS[[v[0] for v in VERSIONS].index(first) - 1][0]
        j['check'] = dict(day=check, since=CHECK_SINCE, cases=c['cases'], app=c['app']['capped'], timetable=c['timetable']['capped'], before=before, last=VERSIONS[-1][0],
                          versions={v: s['capped'] for v, s in c['versions'].items()})
    json.dump(j, open(out, 'w'), ensure_ascii=False, separators=(',', ':'))
    print(out, len(steps), 'steps,', sum(s['kind'] == 'tried' for s in steps), 'not kept; from', steps[0]['value'], 'to', level[VERSIONS[-1][0]], 's')

if __name__ == '__main__':
    a = sys.argv[1:]
    if a[0] == 'rows':
        ask = a.pop(a.index('--ask') + 1) if '--ask' in a else None
        if ask: a.remove('--ask')
        rows(a[1], a[2], a[3], a[4:], ask)
    elif a[0] == 'score': score(a[1], a[2])
    elif a[0] == 'page':
        check = a.pop(a.index('--check') + 1) if '--check' in a else None
        if check: a.remove('--check')
        page(a[1], a[2], a[3:], check)
