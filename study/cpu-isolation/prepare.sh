#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -d data ]]; then python3 -B dataset.py data; fi
python3 -B - <<'PY'
import hashlib,json
from pathlib import Path
d=Path("data")
for name,item in json.loads((d/"dataset.json").read_text())["shards"].items():
    assert hashlib.sha256((d/name).read_bytes()).hexdigest()==item["sha256"]
PY
tar -cf - metrics.py guest_meter.py data | ../guest 'set -eu; d=/home/bench/g12-iso; test ! -e "$d"; mkdir -p "$d"; tar -xf - -C "$d"; chmod 755 "$d" "$d/data"; chmod 444 "$d/data/"*'
../guest 'cd /home/bench/g12-iso && python3 -B -c "import hashlib,json,pathlib; d=pathlib.Path(\"data\"); m=json.loads((d/\"dataset.json\").read_text()); assert all(hashlib.sha256((d/k).read_bytes()).hexdigest()==v[\"sha256\"] for k,v in m[\"shards\"].items()); print(m[\"total_rows\"])"'
