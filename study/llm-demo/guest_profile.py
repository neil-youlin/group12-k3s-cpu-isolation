"""Derive a file-only seccomp profile inside the disposable guest."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

cid, namespace = sys.argv[1:]
if not re.fullmatch(r"[0-9a-f]{64}", cid) or not re.fullmatch(r"g12-llm-[0-9a-f]{10}", namespace):
    raise ValueError("unexpected container ID or namespace")
data = json.loads(subprocess.check_output(["/usr/local/bin/k3s", "crictl", "inspect", cid]))
spec = data["info"]["runtimeSpec"]["linux"]["seccomp"]
if spec["defaultAction"] != "SCMP_ACT_ERRNO":
    raise RuntimeError("expected RuntimeDefault to be a syscall allowlist")
blocked = {"socket", "socketcall", "socketpair", "io_uring_setup", "io_uring_register", "io_uring_enter"}
rules = []
removed = set()
for rule in spec["syscalls"]:
    if rule["action"] == "SCMP_ACT_ALLOW":
        removed.update(blocked.intersection(rule["names"]))
        rule["names"] = [name for name in rule["names"] if name not in blocked]
    if rule["names"]:
        rules.append(rule)
if "socket" not in removed:
    raise RuntimeError("could not identify the baseline socket allowance")
spec["syscalls"] = rules
profile = Path("/var/lib/kubelet/seccomp") / (namespace + ".json")
profile.parent.mkdir(parents=True, exist_ok=True)
payload = json.dumps(spec, sort_keys=True).encode()
with profile.open("xb") as f:
    f.write(payload)
print(json.dumps({"file": profile.name, "sha256": hashlib.sha256(payload).hexdigest(),
                  "removed_from_allowlist": sorted(removed), "default": spec["defaultAction"]}))
