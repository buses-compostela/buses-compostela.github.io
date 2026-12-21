#!/usr/bin/env python3
"""Fetch timetables for all lines for a date range and compare days. Usage: fetch_week.py START END"""
import json, sys, time, hashlib
from datetime import date, timedelta
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import importlib.util
B = "https://webapi005.timebus.es/api"
import urllib.request
from home import HOME
OUT = Path(HOME) / "cache"

def post(path, body, token=None):
    req = urllib.request.Request(f"{B}/{path}", data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    if token: req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)

token = post("v3/ventas/auth/invitado", {"codigoEmpresa": "0001", "codigoTerminal": "0223"})["data"]["token"]
lines = [l["codigo"] for l in json.load(open(OUT / "lineas_activas.json"))["data"]["lineas"]]
d0, d1 = date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2])
days = [d0 + timedelta(n) for n in range((d1 - d0).days + 1)]

def norm(o):
    if isinstance(o, dict): return {k: norm(v) for k, v in o.items() if k.lower() != "fecha"}
    if isinstance(o, list): return [norm(x) for x in o]
    return o

sig = {}
for d in days:
    for c in lines:
        p = OUT / "horarios" / d.isoformat() / f"{c}.json"
        if p.exists():
            r = json.load(open(p))
        else:
            r = post("v3/ventas/horarios/linea", {"CodigoLinea": c, "Fecha": d.isoformat()}, token)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(r, ensure_ascii=False, indent=1))
            time.sleep(0.25)
        sig[(d, c)] = hashlib.md5(json.dumps(norm(r.get("data")), sort_keys=True).encode()).hexdigest()[:8]
    print("fetched", d, d.strftime("%a"), flush=True)

print("\nline   " + " ".join(d.strftime("%a%d") for d in days))
for c in lines:
    print(c, " ".join(sig[(d, c)] for d in days))
