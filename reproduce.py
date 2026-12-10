"""Replay Group 12's saved measurements. Requires Python 3.11 or later."""
from pathlib import Path
import csv
import json
import subprocess
import sys
from tempfile import TemporaryDirectory


ROOT = Path(__file__).resolve().parent
FIXED = ROOT / "study/cpu-isolation"
RESIZE = ROOT / "study/cpu-resize"
FOLLOWUP = ROOT / "followup"
RAW = FOLLOWUP / "raw"
VERIFIER = ROOT / "study/agent-diagnostic"


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def comparable(path):
    if path.suffix == ".csv":
        return read_csv(path)
    data = read_json(path)
    if path.name == "exp2-actuator-first-50ms.json":
        for rows in data["rows"].values():
            rows.sort(key=lambda row: row["block"])
    return data


def replay(label, script, args, destination, expected, filenames):
    subprocess.run(
        [sys.executable, "-X", "utf8", "-B", str(script), *map(str, args)],
        cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True
    )
    actual = {path.name for path in destination.iterdir()}
    if actual != set(filenames):
        raise ValueError(f"{label} produced {sorted(actual)}. Expected {sorted(filenames)}.")
    for name in filenames:
        if comparable(destination / name) != comparable(expected / name):
            raise ValueError(f"{label} differs from the saved {name}")
    print(f"{label}: {len(filenames)} saved tables matched")


def check_followup_trials():
    sys.path.insert(0, str(VERIFIER))
    from verify import check, truth

    for study, pattern, expected_count in [
        ("exp1-normal-model", "*/PO-*.json", 48),
        ("two-vm-dynamic-72-fixture-repair", "q-*/request.json", 72),
    ]:
        files = sorted((RAW / study).glob(pattern))
        if len(files) != expected_count:
            raise ValueError(f"{study}: expected {expected_count} requests")
        for path in files:
            trace = read_json(path)
            if check(trace) != trace["verifier"]:
                raise ValueError(f"Answer or tool trace differs in {path.name}")
        print(f"{study}: {len(files)} model verdicts matched")

    table = read_csv(FOLLOWUP / "tables/exp2-dual-vm-ab-formal.csv")
    keys = {(int(row["pair"]), row["arm"]) for row in table}
    if len(table) != 24 or keys != {(pair, arm) for pair in range(1, 13) for arm in "AB"}:
        raise ValueError("Incomplete dual-VM A/B pairs")
    for row in table:
        path = RAW / "two-vm-ab-formal" / f"pair-{int(row['pair']):02}-{row['arm']}.json"
        trial = read_json(path)
        tool = trial["tool"]
        background = trial.get("bg", {})
        overlap = trial.get("overlap", {})
        gold = truth(trial["variant"])[1][f"read_{trial['desk']}_receipts"]
        measured = {
            "pair": str(trial["pair"]), "arm": trial["arm"], "variant": trial["variant"],
            "desk": trial["desk"], "sql_ms": str(tool["read_parse_ns"] / 1e6),
            "answer_ok": str(trial["verified"] and tool["rows"] == gold),
            "fully_inside": str(overlap.get("foreground_fully_inside", "")),
            "clock_guard_ms": str(overlap.get("combined_clock_guard_ns", 0) / 1e6),
            "bg_total": str(sum(background.get("bins", []))),
            "bg_wrong": str(background.get("wrong", "")),
        }
        if measured != row:
            raise ValueError(f"Dual-VM observation differs in {path.name}")
    print("Dual-VM A/B: 24 fixed queries matched")


def main():
    with TemporaryDirectory(prefix="group12-replay-") as temp:
        out = Path(temp)
        main_files = ["paired-trials.csv", "paired.csv", "requests.csv", "summary.json", "trials.csv", "verification.json"]
        replay("Single-VM A-D", FIXED / "analyse.py", [FIXED / "formal-20261202", out / "fixed"],
               out / "fixed", FIXED / "derived", main_files)
        resize_files = ["paired.csv", "requests.csv", "summary.json", "switches.csv", "verification.json"]
        replay("Single-VM resize", RESIZE / "summarize_resize.py",
               [RESIZE / "native-02", RESIZE / "matched-01", out / "resize"],
               out / "resize", RESIZE / "derived", resize_files)

        tasks = [
            ("vm-no-model", "exp1-no-model-12pairs", ["b-c-no-model.csv", "b-c-no-model-summary.json"]),
            ("model-bc", "exp1-normal-model", ["exp1-normal-bc.csv", "exp1-normal-bc-summary.json"]),
            ("pinned-topologies", "", ["exp1-exp3-pinned-query-rows.csv", "exp1-exp3-pinned-summary.json"]),
            ("actuation", "two-vm-actuator-combined", ["exp2-actuator-rows.csv", "exp2-actuator-summary.json"]),
            ("first-50ms", "two-vm-actuator-combined", ["exp2-actuator-first-50ms.json"]),
            ("dynamic", "two-vm-dynamic-72-fixture-repair", ["exp2-dynamic-rows.csv", "exp2-dynamic-summary.json"]),
        ]
        for label, source, filenames in tasks:
            target = out / label
            target.mkdir()
            args = [RAW / source, target]
            if label == "model-bc":
                args.append(VERIFIER)
            if label == "first-50ms":
                args[1] = target / filenames[0]
            replay(label, FOLLOWUP / "analysis" / f"analyse-{label}.py",
                   args, target, FOLLOWUP / "tables", filenames)
    check_followup_trials()


if __name__ == "__main__":
    main()
