#!/usr/bin/env python3
"""A listed bus without a route variant, or an entry that cannot be read, must not cost the other buses their positions (2026-12-29: it
did, for 20 to 30% of them). And a state built aside (--warm) must take over the trips that ran and the lines that have stopped.
Usage: STELA_HOME=home poll_test.py"""
import os, shutil, tempfile
from datetime import datetime
HOME = os.environ['STELA_HOME']; H = tempfile.mkdtemp(); os.makedirs(f'{H}/rec'); os.makedirs(f'{H}/out'); shutil.copy(f'{HOME}/out/gtfs.zip', f'{H}/out/')
for d in ('data', 'gtfs_parts'):
    if os.path.exists(f'{HOME}/{d}'): os.symlink(os.path.abspath(f'{HOME}/{d}'), f'{H}/{d}')
os.environ['STELA_HOME'] = H
import forecast as F, predict as P, rt_live as L
bus = lambda n, **x: {'codigoEmpresa': '0001', 'codigoLinea': '000001', 'codigoTrayecto': '010001', 'latitud': 42.8 + n / 1000, 'longitud': -8.5,
                      'rumbo': 10, 'velocidad': 20, 'fechaPosicion': '2026-12-29T09:00:00', **x}
bare = bus(2); del bare['codigoTrayecto']; broken = bus(3); del broken['fechaPosicion']
vs = [bus(1), bare, broken, None, bus(4, latitud=None, fechaPosicion='?'), bus(5)]
now = datetime(2026, 12, 29, 9, 0, 5, tzinfo=L.R.TZ)
obs, rec, no_tray, keys = L.read(vs, now)
assert [round(o['lat'], 3) for o in obs] == [42.801, 42.805] and len(rec) == 2 and len(no_tray) == 1 and len(keys) == 3, (obs, no_tray, keys)
assert L.read(vs, now)[:3] == ([], [], [])       # nothing is new the second time

trip = next(iter(L.R.ST)); L.STATE['last_fix_poll'] = datetime.now(L.R.TZ).isoformat(timespec='seconds')
def model(): return P.Model(L.route_stops())
L.MODEL = model(); L.MODEL.quiet = F.Quiet(); L.MODEL.quiet.clock = 1234.0; L.MODEL.began = {trip: [3]}; L.MODEL.ran = {trip: [1], 'a trip of the zip before': [2]}; L.save_state()
L.MODEL = model(); L.save_state(L.next_file())
assert L.restore_state(datetime.now(L.R.TZ)) and L.MODEL.quiet.clock == 1234.0 and L.MODEL.began and L.MODEL.ran == {trip: [1]}, L.MODEL.__dict__.get('ran')
shutil.rmtree(H)
print('passed')
