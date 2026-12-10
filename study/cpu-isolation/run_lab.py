"""Lab entry point: use the pinned offline baseline and stop the same owned guest after a run."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
PY = [sys.executable, "-Bu"]


def run(argv, **options):
    return subprocess.run(argv, cwd=BASE, check=True, **options)


def identity():
    pointer = BASE / "active-run"
    if not pointer.exists():
        return None
    area = Path(pointer.read_text().strip())
    if area.parent != Path("/tmp") or not re.fullmatch(r"g12agents\.[A-Za-z0-9]+", area.name):
        raise ValueError("unexpected guest run path")
    if not (area / "guest.qmp").is_socket():
        return None
    pid = int((area / "guest.pid").read_text())
    argv = (Path("/proc") / str(pid) / "cmdline").read_bytes().decode().split("\0")
    expected = {"g12-agent-sandbox", f"file={area}/guest.qcow2,if=virtio,format=qcow2",
                "user,id=management,restrict=on,hostfwd=tcp:127.0.0.1:39273-:22"}
    if not expected.issubset(argv):
        raise ValueError("guest process identity differs from the disposable baseline")
    return {"area": str(area), "qemu_pid": pid}


def test_namespaces():
    result = run([BASE/"k","get","ns","-o","json"], capture_output=True, text=True)
    return sorted(n["metadata"]["name"] for n in json.loads(result.stdout)["items"]
                  if n["metadata"]["name"].startswith(("g12-llm-", "g12-cpubg-")))


def verify_staged():
    files = [HERE/"metrics.py", HERE/"guest_meter.py", *sorted((HERE/"data").glob("*"))]
    manifest = "".join(hashlib.sha256(p.read_bytes()).hexdigest()+"  "+str(p.relative_to(HERE))+"\n" for p in files)
    run([BASE/"guest", "cd /home/bench/g12-iso && sha256sum --quiet --check -"],
        input=manifest, text=True)


def poweroff(owned, output):
    if identity() != owned:
        raise RuntimeError("guest identity changed before shutdown")
    if (output/"environment.json").is_file() and (output/"sandbox.json").is_file():
        remaining = test_namespaces()
        (output/"pre-poweroff.json").write_text(json.dumps({**owned,"remaining_cpu_namespaces":remaining},indent=2)+"\n")
        if remaining:
            raise RuntimeError(f"outstanding experiment namespaces {remaining}")
        run([*PY, BASE/"agent-diagnostic/shutdown.py", output, output/"cleanup.json"])
        return
    # A bootstrap or probe failure can occur before the study writes an environment.
    subprocess.run([BASE/"guest","sudo shutdown -h now"],cwd=BASE,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    deadline = time.monotonic()+55
    while identity() and time.monotonic()<deadline:
        time.sleep(.25)
    with socket.socket() as sock:
        if identity() or sock.connect_ex(("127.0.0.1",39273))==0:
            raise RuntimeError("guest shutdown not confirmed")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["prepare","full","demo"])
    p.add_argument("output", type=Path, nargs="?", help="fresh results directory, required for full/demo")
    p.add_argument("--prepared", action="store_true", help="use this study's already staged, idle disposable guest")
    a = p.parse_args()
    if a.mode=="prepare" and (a.output or a.prepared):
        p.error("prepare takes no other argument")
    if a.mode!="prepare" and not a.output:
        p.error("supply a fresh output directory")
    out = a.output.resolve() if a.output else HERE
    if a.output and (out.exists() or (out.parent/(out.name+"-probe")).exists()):
        raise FileExistsError(out)
    os.environ.pop("OPENAI_API_KEY",None)
    previous = identity()
    if a.prepared:
        if not previous:
            raise RuntimeError("no prepared guest; run without --prepared for a fresh start")
        active = test_namespaces()
        if active:
            raise RuntimeError(f"guest already in use: {active}")
    elif previous:
        raise RuntimeError("disposable guest already active; --prepared reuses this experiment's idle guest")
    if not a.prepared:
        for f in ("controller-oci.tar","index.upstream.json","upstream.yaml"):
            if not (BASE/f).is_file():
                raise FileNotFoundError(f"existing offline cache required: {f}")
        run([BASE/"vm-start.sh"])
    owned = identity()
    if owned is None:
        raise RuntimeError("disposable guest did not start")
    leave_prepared = False
    try:
        if not a.prepared:
            run([BASE/"install-controller.sh"])
            run(["bash",HERE/"prepare.sh"])
        verify_staged()
        if a.mode=="prepare":
            leave_prepared=True
            print("Dedicated guest staged. Use demo or full with --prepared on this machine.")
            return
        if a.mode=="full":
            probe = out.parent/(out.name+"-probe")
            run([*PY,HERE/"probe.py",probe])
            if not json.loads((probe/"summary.json").read_text())["competition"]:
                print("Probe did not show the planned contention effect; all conditions will still be reported.",flush=True)
        argv = [*PY,HERE/"run_study.py",out]
        if a.mode=="demo":
            argv.append("--demo")
        run(argv)
    finally:
        if not leave_prepared:
            poweroff(owned,out)
    run([*PY,HERE/"analyse.py",out,out/"derived"])
    if a.mode=="demo":
        run([*PY,HERE/"inspect_demo.py",out])

if __name__=="__main__":
    main()
