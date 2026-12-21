"""The data/ folder: a compact mirror of the API responses the build needs, kept in git so every rebuild starts from the last state.

data/lines.json            active lines (code, panel code, name, colors)
data/stops.json            all stops (code, name, lat, lon)
data/trayectos.json        route variants: code -> line, description
data/sigs.json             "line|date" -> timetable signature (api.signature), "none" when the line has no service that day
data/timetables/<line>/<sig>.json   the timetable response without its date
data/passtimes/<line>.json service id -> [[stop code, HH:MM], ...] (pass times do not depend on the date)
data/shapes/<trayecto>.json         road polyline [[lat, lon], ...]
"""
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from home import HOME
D = f'{HOME}/data'

def _p(*a): return os.path.join(D, *a)
def read(*a, default=None):
    p = _p(*a)
    return json.load(open(p, encoding='utf-8')) if os.path.exists(p) else default
def _dump(o): return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
def write(obj, *a, rows=False):
    """Write JSON; with rows=True a dict is written one key per line (readable git diffs). Returns True when the file changed."""
    p = _p(*a); os.makedirs(os.path.dirname(p), exist_ok=True)
    s = '{\n' + ',\n'.join(f'{_dump(k)}:{_dump(obj[k])}' for k in sorted(obj)) + '\n}' if rows else _dump(obj)
    if os.path.exists(p) and open(p, encoding='utf-8').read() == s + '\n': return False
    open(p, 'w', encoding='utf-8').write(s + '\n'); return True

def sigs():
    """line -> {date: sig} (stored flat as "line|date": sig, one per line)."""
    out = {}
    for k, v in read('sigs.json', default={}).items():
        line, d = k.split('|'); out.setdefault(line, {})[d] = v
    return out
def write_sigs(s): return write({f'{l}|{d}': v for l, m in s.items() for d, v in m.items()}, 'sigs.json', rows=True)
def timetable(line, sig): return read('timetables', line, f'{sig}.json')
def has_timetable(line, sig): return os.path.exists(_p('timetables', line, f'{sig}.json'))
def passtimes(line): return read('passtimes', f'{line}.json', default={})
def shape(tray): return read('shapes', f'{tray}.json')
def shape_codes(): return sorted(f[:-5] for f in os.listdir(_p('shapes'))) if os.path.isdir(_p('shapes')) else []

def services_of(tt):
    """(service id as str, trayecto code, start HH:MM) for every service of a timetable."""
    return [(str(s['idModeloServicioDetalle']), t['codigoTrayecto'], s['horaInicio']) for t in (tt or {}).get('trayectos', []) for s in t['modelosServicioDetalle']]
