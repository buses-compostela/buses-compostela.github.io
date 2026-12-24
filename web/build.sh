#!/bin/sh
# Builds site/parada: "Autobús Santiago" by palmentropyc (MIT), reading our trip updates (parada.patch). Needs Node 24.
set -e
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
git clone -q https://github.com/palmentropyc/buses-santiago "$tmp"
cd "$tmp"
git checkout -q 81a6093           # raise after reading the upstream changes
rm -r src/app/api alexa src/lib/alexa.ts src/lib/stela.ts test/alexa.test.mts
git apply "$here/parada.patch"
npm ci --silent
npm run --silent red              # current lines and stops from bus.stela.gal
cp src/data/red.json LICENSE public/ && mv public/LICENSE public/LICENSE.txt
npm test --silent
NEXT_TELEMETRY_DISABLED=1 npm run --silent build
rm -rf "$here/../site/parada"
cp -r out "$here/../site/parada"
python3 "$here/../src/parada_times.py" "$here/../site/gtfs.zip"
