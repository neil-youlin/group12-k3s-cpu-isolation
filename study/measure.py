"""Measure one harmless tool trace on upstream Agent Sandbox; targeted namespace only."""
from pathlib import Path
import argparse, hashlib, json, os, subprocess, time, uuid

def run(*args, obj=None, timeout=35):
    a=["sudo","/usr/local/bin/k3s","kubectl","-n","g12-agent-bench",*args]
    proc = subprocess.run(a,input=json.dumps(obj) if obj is not None else None,
                          text=True,capture_output=True,timeout=timeout)
    if proc.returncode: raise subprocess.CalledProcessError(proc.returncode,a,proc.stdout,proc.stderr)
    return proc.stdout.strip()

def get(kind,name=None):
    return json.loads(run("get",kind,*([name] if name else []),"-o","json"))

def eventually(fn, timeout=28):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        try:
            value=fn()
            if value:return value
        except subprocess.CalledProcessError:
            pass
        time.sleep(.065)
    raise TimeoutError("Kubernetes condition not met")

def measure(arm):
    ns="g12-agent-bench"
    ext="extensions.agents.x-k8s.io/v1beta1"
    unique=uuid.uuid4().hex[:10]
    name=f"{arm}-{unique}"
    replicas=int(arm=="warm")
    run("apply","-f","-",obj={"apiVersion":ext,"kind":"SandboxWarmPool","metadata":{"name":"pool"},
            "spec":{"replicas":replicas,"sandboxTemplateRef":{"name":"replay"}}})
    if replicas:
        eventually(lambda: get("sandboxwarmpool","pool").get("status",{}).get("readyReplicas")==1)
    before={i["metadata"]["uid"]:i["metadata"]["name"] for i in get("pods")["items"]
            if i.get("status",{}).get("containerStatuses") and all(c["ready"] for c in i["status"]["containerStatuses"]) and not i["metadata"].get("deletionTimestamp")}
    if arm=="cold" and before: raise RuntimeError(f"Cold path contaminated: {before}")
    if arm=="warm" and len(before)!=1: raise RuntimeError(f"Warm path needs exactly one prior ready pod: {before}")
    t0=time.monotonic()
    run("create","-f","-",obj={"apiVersion":ext,"kind":"SandboxClaim","metadata":{"name":name},"spec":{"warmPoolRef":{"name":"pool"}}})
    t_created=time.monotonic()
    def bound():
        s=get("sandboxclaim",name).get("status",{})
        if any(i["type"]=="Ready" and i["status"]=="True" for i in s.get("conditions",[])):
            return s.get("sandbox",{}).get("name")
    box=eventually(bound)
    t_ready=time.monotonic()
    pod=get("pod",box)
    uid=pod["metadata"]["uid"]
    hit=uid in before
    if hit != (arm=="warm"): raise RuntimeError(f"Expected {arm}, observed warm hit={hit}")
    out=run("exec",box,"-c","tools","--","python","-c","from hashlib import sha256; from pathlib import Path; print(sha256(Path('/work/input').read_bytes()).hexdigest())")
    t_tool=time.monotonic()
    assert out==hashlib.sha256(b"group12-synthetic-input\n").hexdigest()
    tool2=run("exec",box,"-c","tools","--","python","-c","from pathlib import Path; print(len(Path('/work/input').read_bytes()))")
    assert tool2==str(len(b"group12-synthetic-input\n"))
    return {"arm":arm,"claim":name,"sandbox":box,"uid":uid,"pod_created_utc":pod["metadata"]["creationTimestamp"],
            "ready_pods_before":before,"used_preexisting_pod":hit,"create_ms":round(1000*(t_created-t0),1),
            "ready_ms":round(1000*(t_ready-t0),1),"first_tool_ms":round(1000*(t_tool-t0),1),
            "first_tool_digest":out,"second_tool_bytes":int(tool2)}
p=argparse.ArgumentParser()
p.add_argument("arm",choices=["cold","warm"])
print(json.dumps(measure(p.parse_args().arm)),flush=True)
