"""Power off only the owned disposable guest, then verify host and baseline state."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from cluster import BASE, HERE, kube, save
from run_demo import gpu_snapshot

def utc():
    return datetime.now(timezone.utc).isoformat()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("formal",type=Path)
    ap.add_argument("output",type=Path)
    args=ap.parse_args()
    if args.output.exists():
        raise FileExistsError(args.output)
    run=Path((BASE/"active-run").read_text().strip())
    if run.parent!=Path("/tmp") or not re.fullmatch(r"g12agents\.[A-Za-z0-9]+",run.name):
        raise ValueError("unexpected guest path")
    pid=int((run/"guest.pid").read_text())
    cmd=(Path("/proc")/str(pid)/"cmdline").read_bytes().split(b"\0")
    args_list=[x.decode() for x in cmd if x]
    if ("g12-agent-sandbox" not in args_list or
        f"file={run}/guest.qcow2,if=virtio,format=qcow2" not in args_list or
        "user,id=management,restrict=on,hostfwd=tcp:127.0.0.1:39273-:22" not in args_list):
        raise ValueError("guest identity mismatch")
    env=json.loads((args.formal/"environment.json").read_text())
    ns=json.loads((args.formal/"sandbox.json").read_text())["namespace"]
    namespaces=json.loads(kube("get","ns","-o","json"))["items"]
    active=[x["metadata"]["name"] for x in namespaces if x["metadata"]["name"].startswith("g12-llm-")]
    claims=json.loads(kube("get","sandboxclaims","-A","-o","json"))["items"]
    boxes=json.loads(kube("get","sandboxes","-A","-o","json"))["items"]
    evidence={"shutdown_requested_utc":utc(),"guest_run":str(run),"qemu_pid":pid,
              "qemu_args":args_list,"namespace":ns,"test_namespaces_remaining":active,
              "claims_remaining":len(claims),"sandboxes_remaining":len(boxes),
              "model_launcher_pid":env.get("launcher_pid"),"launcher_returncode":env.get("launcher_returncode"),
              "gpu_before_guest_shutdown":gpu_snapshot()}
    save(args.output,evidence)
    if active or claims or boxes or not env.get("namespace_removed"):
        raise RuntimeError("guest still has diagnostic resources")
    power=subprocess.run([str(BASE/"guest"),"sudo shutdown -h now"],capture_output=True,text=True,stdin=subprocess.DEVNULL)
    evidence.update(shutdown_ssh_code=power.returncode,shutdown_stderr=power.stderr.strip())
    def active_qemu():
        path=Path("/proc")/str(pid)/"cmdline"
        return path.exists() and b"qemu-system" in path.read_bytes()
    deadline=time.monotonic()+55
    while time.monotonic()<deadline and (active_qemu() or (run/"guest.qmp").exists()):
        time.sleep(.25)
    with socket.socket() as sock:
        sock.settimeout(1)
        listening=sock.connect_ex(("127.0.0.1",39273))==0
    gpu=gpu_snapshot()
    evidence.update(verified_utc=utc(),qemu_alive=active_qemu(),qmp_exists=(run/"guest.qmp").exists(),
                    loopback_guest_ssh_listening=listening,gpu_after=gpu,
                    model_launcher_alive=Path(f"/proc/{env['launcher_pid']}/cmdline").exists() if env.get("launcher_pid") else None)
    previous=HERE/"prior-artifacts.sha256"
    if previous.exists():
        verified=[]
        for line in previous.read_text().splitlines():
            expected,p=line.split("  ",1)
            with (BASE/p).open("rb") as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=expected:
                    raise ValueError(f"baseline changed: {p}")
            verified.append(p)
        evidence["previous_hashes_verified"]=len(verified)
    save(args.output,evidence)
    assert not any((evidence["qemu_alive"],evidence["qmp_exists"],listening,evidence["model_launcher_alive"],
                    gpu["llama_server_process_memory"]))
    print(json.dumps({k:evidence[k] for k in ("qemu_alive","qmp_exists","loopback_guest_ssh_listening",
                     "model_launcher_alive","gpu_after")},indent=2))
if __name__=="__main__":
    main()
