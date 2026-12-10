"""Guest-side clock and cgroup measurements; reads only counters in the disposable VM."""
import json
from pathlib import Path
import re
import sys
import time
from metrics import cgroup

def read_uid(uid):
    assert re.fullmatch(r"[0-9a-f-]{36}",uid)
    root=Path("/sys/fs/cgroup/kubepods.slice")
    pod=next(p for p in root.glob("*/*") if "pod"+uid.replace("-","_")+".slice" in p.name)
    containers=[p for p in pod.iterdir() if p.is_dir() and p.name.startswith("cri-containerd-") and (p/"cpu.weight").exists()]
    return {"path":str(pod),"pod":cgroup(pod),"children":{p.name:cgroup(p) for p in containers}}

def sample(uid):
    stat=list(map(int,Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return {"guest_ns":time.monotonic_ns(),"guest_cpu_ticks":stat,"cgroup":read_uid(uid) if uid!="none" else None}
def at(t):
    left=(t-time.monotonic_ns())/1e9
    if left>0: time.sleep(left)

if __name__=="__main__":
    mode=sys.argv[1]
    if mode=="clock":
        print("ready",flush=True)
        for _ in sys.stdin: print(time.monotonic_ns(),flush=True)
    elif mode=="uid":
        print(json.dumps(read_uid(sys.argv[2])))
    elif mode=="window":
        uid,start,stop=sys.argv[2:]
        at(int(start));a=sample(uid);at(int(stop));b=sample(uid)
        print(json.dumps({"start":a,"end":b}))
