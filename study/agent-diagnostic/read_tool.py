"""Fixed operators installed read-only in the synthetic reconciliation pod."""
import csv
import json
from pathlib import Path
import sys
import time

ROOT = Path("/records")
RECEIPTS = {"west": "west.json", "east": "east.json", "north": "north.json"}

def main(operation):
    start = time.monotonic_ns()
    if operation == "dispatch":
        with (ROOT / "dispatch.csv").open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        for row in rows:
            row["expected_units"] = int(row["expected_units"])
    else:
        receipts = json.loads((ROOT / RECEIPTS[operation]).read_text())
        totals = {}
        for receipt in receipts:
            ref = receipt["receipt_ref"]
            totals[ref] = totals.get(ref, 0) + receipt["units"]
        rows = [{"receipt_ref": ref, "received_units": units} for ref, units in totals.items()]
    print(json.dumps({"rows": rows, "read_parse_ns": time.monotonic_ns() - start}))

if __name__ == "__main__":
    main(sys.argv[1])
