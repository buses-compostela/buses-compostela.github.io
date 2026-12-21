#!/usr/bin/env python3
"""Cache static STELA Bus data (lines, stops, timetables) from the Timebus API using a guest token."""
import json, sys, time, urllib.request, urllib.parse
from datetime import date
from pathlib import Path

B = "https://webapi005.timebus.es/api"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from home import HOME
OUT = Path(HOME) / "cache"
EMPRESA = "0001"

def call(path, token=None, body=None, params=None):
    url = f"{B}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if body is not None else "GET")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def save(rel, obj):
    p = OUT / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=1))

token = call("v3/ventas/auth/invitado", body={"codigoEmpresa": EMPRESA, "codigoTerminal": "0223"})["data"]["token"]
today = date.today().isoformat()

save("configuracion.json", call("v3/ventas/configuracion", token))
lineas = call("v3/ventas/lineas/activas", token, params={"fecha": today})
save("lineas_activas.json", lineas)
save("paradas_empresa.json", call("v3/ventas/paradas/empresa", token))

for ln in lineas["data"]["lineas"]:
    code = ln["codigo"]
    save(f"linea/{code}.json", call("Buskbus/Linea", token, params={"codigoEmpresa": EMPRESA, "codigoLinea": code}))
    save(f"paradas_linea/{code}.json", call("Buskbus/ParadasLinea", token, params={"codigoEmpresa": EMPRESA, "codigoLinea": code}))
    save(f"horarios/{today}/{code}.json", call("v3/ventas/horarios/linea", token, body={"CodigoLinea": code, "Fecha": today}))
    print("ok", code, ln["codigoPanel"], ln["nombre"], flush=True)
    time.sleep(0.3)
print("lines:", len(lineas["data"]["lineas"]), "-> ", OUT)
