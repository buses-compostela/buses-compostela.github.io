#!/usr/bin/env python3
"""A listed bus without a route variant, or an entry that cannot be read, must not cost the other buses their positions (2026-12-29: it
did, for 20 to 30% of them). Usage: STELA_HOME=home poll_test.py"""
from datetime import datetime
import rt_live as L
bus = lambda n, **x: {'codigoEmpresa': '0001', 'codigoLinea': '000001', 'codigoTrayecto': '010001', 'latitud': 42.8 + n / 1000, 'longitud': -8.5,
                      'rumbo': 10, 'velocidad': 20, 'fechaPosicion': '2026-12-29T09:00:00', **x}
bare = bus(2); del bare['codigoTrayecto']; broken = bus(3); del broken['fechaPosicion']
vs = [bus(1), bare, broken, None, bus(4, latitud=None, fechaPosicion='?'), bus(5)]
now = datetime(2026, 12, 29, 9, 0, 5, tzinfo=L.R.TZ)
obs, rec, no_tray, keys = L.read(vs, now)
assert [round(o['lat'], 3) for o in obs] == [42.801, 42.805] and len(rec) == 2 and len(no_tray) == 1 and len(keys) == 3, (obs, no_tray, keys)
assert L.read(vs, now)[:3] == ([], [], [])       # nothing is new the second time
print('passed')
