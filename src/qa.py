#!/usr/bin/env python3
"""Gates a feed must pass before it is published: check_calendar.py, the MobilityData validator with 0 errors, and Transitous's
gtfsclean with the options Transitous uses, dropping 0 trips. Usage: qa.py FEED.zip --validator JAR [--java JAVA] [--gtfsclean BIN]
Exit status 1 when a gate fails."""
import argparse, csv, io, json, os, subprocess, sys, tempfile, zipfile
here = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser(); ap.add_argument('feed'); ap.add_argument('--validator', required=True); ap.add_argument('--java', default='java'); ap.add_argument('--gtfsclean')
a = ap.parse_args()
ok = subprocess.run([sys.executable, f'{here}/check_calendar.py', a.feed]).returncode == 0
tmp = tempfile.mkdtemp()
def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: sys.exit(f'{cmd[0]} failed:\n{(r.stdout + r.stderr)[-3000:]}')
run([a.java, '-jar', a.validator, '-i', a.feed, '-o', f'{tmp}/v', '-c', 'ES'])
notices = json.load(open(f'{tmp}/v/report.json'))['notices']
errors = [(n['code'], n['totalNotices']) for n in notices if n['severity'] == 'ERROR']
print('validator:', ', '.join(f"{n['code']} {n['severity'].lower()} {n['totalNotices']}" for n in notices) or 'no notices')
ok &= not errors
if a.gtfsclean:
    trips = lambda p: sum(1 for _ in csv.DictReader(io.TextIOWrapper(zipfile.ZipFile(p).open('trips.txt'), encoding='utf-8')))
    run([a.gtfsclean, a.feed, '--fix-zip', '--check-null-coords', '--empty-agency-url-repl', 'https://transitous.org', '--drop-too-fast-trips',
         '--keep-additional-fields', '--output', f'{tmp}/clean.zip'])
    dropped = trips(a.feed) - trips(f'{tmp}/clean.zip'); print('gtfsclean: trips dropped', dropped); ok &= dropped == 0
print('QA', 'passed' if ok else 'FAILED'); sys.exit(0 if ok else 1)
