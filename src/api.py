"""Client for the Timebus API behind the STELA Bus app: guest token only, public read endpoints only, one request at a time
with SPACING seconds between requests, a descriptive User-Agent, and 60 s of waiting after HTTP 429."""
import hashlib, json, time, urllib.error, urllib.parse, urllib.request

API = 'https://webapi005.timebus.es/api'
UA = 'gtfs-test-builder/0.1 (non-commercial test)'
EMPRESA = '0001'
SPACING = 0.55
_tok, _last, COUNT = None, 0.0, 0

def _req(path, body=None, params=None, auth=True):
    global _last, COUNT
    url = f'{API}/{path}' + ('?' + urllib.parse.urlencode(params) if params else '')
    h = {'User-Agent': UA, 'Content-Type': 'application/json'}
    if auth: h['Authorization'] = 'Bearer ' + token()
    for attempt in range(5):
        time.sleep(max(0.0, _last + SPACING - time.time()))
        _last = time.time(); COUNT += 1
        try:
            req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, h, method='POST' if body is not None else 'GET')
            with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404) or attempt == 4: raise
            time.sleep(60 if e.code == 429 else 5 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == 4: raise
            time.sleep(5 * (attempt + 1))

def token():
    global _tok
    if _tok is None or _tok[1] < time.time() + 600:   # guest tokens last about 24 h
        _tok = (_req('v3/ventas/auth/invitado', {'codigoEmpresa': EMPRESA, 'codigoTerminal': '0223'}, auth=False)['data']['token'], time.time() + 6 * 3600)
    return _tok[0]

def lines(): return _req('v3/ventas/lineas/activas')['data']['lineas']
def stops(): return _req('v3/ventas/paradas/empresa')['data']['paradas']
def trayectos(line): return _req('Buskbus/TrayectosLinea', params={'codigoEmpresa': EMPRESA, 'codigoLinea': line})['data']
def timetable(line, date): return _req('v3/ventas/horarios/linea', {'CodigoLinea': line, 'Fecha': date})['data']
def itinerary(service, date):
    """Road polyline of one service; the points at stops carry codigoParada and horaPaso (HH:MM)."""
    return _req('Buskbus/ItinerarioServicioDetalle', params={'codigoEmpresa': EMPRESA, 'IdModeloServicioDetalle': service, 'fecha': date})['data']

def n_services(tt): return sum(len(t['modelosServicioDetalle']) for t in (tt or {}).get('trayectos', []))

def signature(tt):
    """md5 prefix of a timetable response without its date, or 'none' when the line has no services that day."""
    if not n_services(tt): return 'none'
    x = dict(tt); x.pop('fecha', None)
    return hashlib.md5(json.dumps(x, sort_keys=True).encode()).hexdigest()[:8]

def etas(stops):
    """Minutes to the next bus of each line at up to 50 stops (what the app shows): codigoParada, codigoLinea, minutos, fechaTiempos."""
    return _req('v3/ventas/tiempo-real/paradas', {'codigosParada': stops, 'tipoLinea': 'U'})['data']['tiempos']
