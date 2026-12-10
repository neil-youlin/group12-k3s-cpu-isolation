"""Small fixed-vs-cold burst using upstream CRDs; per-tool output checked."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
import argparse, hashlib, json, subprocess, time, uuid

NS="g12-agent-bench"
X="extensions.agents.x-k8s.io/v1beta1"
DIGEST=hashlib.sha256(b"group12-synthetic-input\n").hexdigest()
def k(*args,obj=None):
    p=subprocess.run(["sudo","/usr/local/bin/k3s","kubectl","-n",NS,*args],
                     input=json.dumps(obj) if obj is not None else None, capture_output=True,text=True,timeout=27)
    if p.returncode:raise RuntimeError(p.stderr)
    return p.stdout.strip()
def get(kind,name=None):
    return json.loads(k("get",kind,*([name] if name else []),"-o","json"))
def until(fn):
    t=time.monotonic()+32
    while time.monotonic()<t:
        v=fn()
        if v:return v
        time.sleep(.08)
    raise RuntimeError("timed out")
def main(size,capacity):
    assert 1<=size<=8 and 0<=capacity<=size
    k("apply","-f","-",obj={"apiVersion":X,"kind":"SandboxWarmPool","metadata":{"name":"pool"},
      "spec":{"replicas":capacity,"sandboxTemplateRef":{"name":"replay"}}})
    if capacity:until(lambda:get("sandboxwarmpool","pool").get("status",{}).get("readyReplicas")==capacity)
    ahead={p["metadata"]["uid"] for p in get("pod")["items"] if not p["metadata"].get("deletionTimestamp") and p.get("status",{}).get("containerStatuses") and all(c["ready"] for c in p["status"]["containerStatuses"])}
    assert len(ahead)==capacity
    start=Barrier(size)
    wave=uuid.uuid4().hex[:8]
    def trial(i):
        name=f"burst-{wave}-{i}"
        start.wait(timeout=6)
        t0=time.monotonic()
        k("create","-f","-",obj={"apiVersion":X,"kind":"SandboxClaim","metadata":{"name":name},"spec":{"warmPoolRef":{"name":"pool"}}})
        def box_name():
            s=get("sandboxclaim",name).get("status",{})
            if any(x["type"]=="Ready" and x["status"]=="True" for x in s.get("conditions",[])): return s.get("sandbox",{}).get("name")
        box=until(box_name)
        tr=time.monotonic()
        uid=get("pod",box)["metadata"]["uid"]
        out=k("exec",box,"-c","tools","--","python","-c","from pathlib import Path; from hashlib import sha256; print(sha256(Path('/work/input').read_bytes()).hexdigest())")
        t1=time.monotonic()
        assert out==DIGEST
        return {"ready_ms":round((tr-t0)*1000,1),"tool_ms":round((t1-t0)*1000,1),"prewarmed_at_wave_start":uid in ahead,"uid":uid,"pod":box,"claim":name}
    with ThreadPoolExecutor(max_workers=size) as pool: rows=list(pool.map(trial,range(size)))
    assert len({r["uid"] for r in rows})==size
    print(json.dumps({"capacity":capacity,"size":size,"starting_pod_uids":sorted(ahead),"results":rows}),flush=True)
p=argparse.ArgumentParser()
p.add_argument("--size",type=int,default=6)
p.add_argument("--capacity",type=int,required=True)
a=p.parse_args()
main(a.size,a.capacity)
