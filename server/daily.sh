#!/usr/bin/env bash
# סל זול - the daily work on the Israeli server: collect, export, build the site. Runs as the user salzol-work,
# which has no key to GitHub: publishing is done afterwards by publish.py, as another user.
# Usage: daily.sh collect   download today's files from the chains, then build
#        daily.sh test      only build again from the prices already in the database (reaches no chain)
# Result: $W/build/out (the site), $W/build/realbuild/order.json, $W/report (for the server-state branch)
set -euo pipefail
MODE=${1:?collect or test}
H=${SALZOL_HOME:-/srv/salzol}; W=$H/work; SRC=$H/site/src; CODE=$W/collect
export SALZOL_DATA=$W/data SALZOL_IN_ISRAEL=1 TZ=Asia/Jerusalem PYTHONUNBUFFERED=1
# SQLite and Python put large temporary files here, on the disk (/tmp may be in memory)
export TMPDIR=$W/tmp SQLITE_TMPDIR=$W/tmp
mkdir -p "$SALZOL_DATA" "$TMPDIR" "$W/changes" "$W/report"
PY=${SALZOL_PY:-$H/venv/bin/python}
step() { echo; echo "[$(date +%H:%M:%S)] $*"; }
[ -s "$SALZOL_DATA/salzol.db" ] || { echo "no price database in $SALZOL_DATA: run install.sh again"; exit 1; }

if [ "$MODE" = collect ]; then
  step "collect from the chains"
  rm -rf "$SALZOL_DATA/dumps"
  # one failing chain does not fail collect.py; when all of it fails, the date check in publish.py keeps the site as it is
  timeout "${SALZOL_COLLECT_MINUTES:-240}m" "$PY" "$CODE/collect.py" 2>&1 | tee "$W/report/collect.log" || echo "! collect.py stopped early"
  rm -rf "$SALZOL_DATA/dumps"
  step "stores that published nothing today keep their last prices"
  "$PY" "$CODE/carry_forward.py"
fi

step "export"
rm -rf "$SALZOL_DATA/site_data"   # city files are numbered: a leftover from yesterday would be read as another city
"$PY" "$CODE/export.py"

if [ "$MODE" = collect ]; then
  step "trim the database"
  "$PY" "$CODE/prune.py" --out "$W/changes" --no-vacuum || echo "! prune.py failed: the database was not trimmed"
  "$PY" "$CODE/server/history.py" save "$W/report/history" || echo "! history backup not written"
  # the daily archive of changed prices: the newest 30 stay on the server
  find "$W/changes" -name 'changes-*.db.gz' | sort | head -n -30 | xargs -r rm -f
fi

step "build the site"
B=$W/build; SD=$SALZOL_DATA/site_data
rm -rf "$B"; mkdir -p "$B"; cp -R "$SRC/realbuild" "$SRC/site" "$B/"; cd "$B"
cp "$H/site/order.json" realbuild/order.json   # keeps saved baskets and shared links on the same products
mv site out; cp -R "$SRC/site" site            # build_api.mjs reads ../site/functions
"$PY" realbuild/build.py "$SD" out/real.js
"$PY" realbuild/stamp_assets.py out
node realbuild/build_api.mjs out
"$PY" realbuild/build_pages.py out
node -e 'const z=require("zlib"),fs=require("fs");const b=fs.readFileSync("out/real.js");const c=z.brotliCompressSync(b,{params:{[z.constants.BROTLI_PARAM_QUALITY]:11,[z.constants.BROTLI_PARAM_LGWIN]:24,[z.constants.BROTLI_PARAM_SIZE_HINT]:b.length}});if(!z.brotliDecompressSync(c).equals(b))process.exit(1);fs.writeFileSync("out/real.js.br",c)'

step "build again from its own product order (must give the same site)"
cp realbuild/order.json order2.json
ORDER=$B/order2.json "$PY" realbuild/build.py "$SD" "$B/real2.js" > /dev/null
cmp out/real.js real2.js
cmp realbuild/order.json order2.json
step "build finished"
