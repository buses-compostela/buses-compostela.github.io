#!/usr/bin/env python3
"""Offline test of rt_live.py's restart: a server stopped for 5 minutes and restored must hold the same buses and trips as one that
ran on, and so must one that takes over a state built aside by `rt_live.py --warm`. Usage: STELA_HOME=home restart_test.py DAY PREVIOUS_DAY [HH:MM], with home/out/gtfs.zip and home/rec/ (not modified)."""
import json, os, shutil, sys, tempfile, time
from datetime import datetime, timedelta
SRC, DATA = os.path.dirname(os.path.abspath(__file__)), os.environ['STELA_HOME']
day, prev = sys.argv[1], sys.argv[2]
end = datetime.fromisoformat(f'{day}T{sys.argv[3] if len(sys.argv) > 3 else "10:05"}:00')
stop = end - timedelta(minutes=5)
H = tempfile.mkdtemp(); os.makedirs(f'{H}/rec'); os.makedirs(f'{H}/out')
shutil.copy(f'{DATA}/out/gtfs.zip', f'{H}/out/'); shutil.copy(f'{DATA}/rec/vehicles-{prev}.jsonl', f'{H}/rec/')
os.environ['STELA_HOME'] = H
sys.path.insert(0, SRC)
import forecast as F, rt_live as L, gtfs as R, tracker as T

class Clock(datetime):      # load_model() takes the days before today: make "today" the tested day
    @classmethod
    def now(cls, tz=None): return end.replace(tzinfo=tz)
L.datetime = Clock
now, earlier = end.replace(tzinfo=R.TZ), stop.replace(tzinfo=R.TZ)
full = open(f'{DATA}/rec/vehicles-{day}.jsonl').readlines()
def write(until): open(f'{H}/rec/vehicles-{day}.jsonl', 'w').writelines(l for l in full if json.loads(l)['poll'][:19] < until.isoformat())
def fresh(): L.TK, L.MODEL, L.SEEN = T.Tracker(), None, {}; L.ASG[0] = {}; L.STATE.pop('last_fix_poll', None); T.Track._n = 0
def view(): return {(b.line, *b.fix[:2]): b.trip for b in F.buses(L.TK, L.ASG[0]) if now.timestamp() - b.fix[0] <= F.STALE}
def compare(ref):
    v = view()
    return f'{sum(k in v and v[k] == t for k, t in ref.items())}/{len(ref)} buses with the same trip, {len(v)} in the other'

fresh(); write(end); L.MODEL = L.load_model(); L.preload(since=day, now=now)      # ran through, assigned after every poll
ref, obs = view(), sum(map(len, L.MODEL.obs.values()))
print(f'ran through: {len(ref)} buses, {sum(t is not None for t in ref.values())} with a trip')
fresh(); write(stop); L.MODEL = L.load_model(); L.preload(now=earlier); L.save_state()
size = os.path.getsize(L.state_file()); write(end)
fresh(); t = time.time(); since = L.restore_state(now); n = L.preload(since, now)
print(f'restored: state {size / 1e6:.1f} MB, {n} fixes replayed in {time.time() - t:.2f} s; model observations {sum(map(len, L.MODEL.obs.values()))} vs {obs}')
print('  against running through:', compare(ref))
fresh(); os.remove(L.state_file()); t = time.time(); L.MODEL = L.load_model(); L.preload(now=now)
print(f'cold start: {time.time() - t:.1f} s; against running through:', compare(ref))
fresh(); write(stop); L.warm(); write(end)          # a deploy with a new state version: the state is built
fresh(); t = time.time(); since = L.restore_state(now); n = L.preload(since, now)      # aside, and the next start takes it over
print(f'state built aside (--warm): taken over with {n} fixes replayed in {time.time() - t:.2f} s; against running through:', compare(ref),
      '' if since and not os.path.exists(L.next_file()) else 'NOT TAKEN OVER')
shutil.rmtree(H)
