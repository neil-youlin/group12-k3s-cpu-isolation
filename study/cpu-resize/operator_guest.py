"""Operator-side process in the disposable guest. Kubernetes writes only through pods/resize."""
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from guest_meter import read_uid

clock=time.monotonic_ns
ns,uid,cid=sys.argv[1:]
assert re.fullmatch(r"g12-cpubg-[a-f0-9]{10}",ns) and re.fullmatch(r"[a-f0-9-]{36}",uid) and re.fullmatch(r"[a-f0-9]{64}",cid)
cli=["sudo","-n","/usr/local/bin/k3s","kubectl","-n",ns]
pod=Path(read_uid(uid)["path"]);leaf=pod/("cri-containerd-"+cid+".scope")
chain=[p for p in (leaf,*leaf.parents) if str(p).startswith("/sys/fs/cgroup") and (p/"cpu.max").is_file()]
assert pod in chain and leaf in chain
def quota():
    vals=[(p/"cpu.max").read_text().strip() for p in chain]
    bounds=[int(q.split()[0])/int(q.split()[1]) for q in vals if q.split()[0]!="max"]
    return dict(guest_ns=clock(),quotas=vals,effective_cores=min(bounds,default=None))
def compact(obj):
    con=obj["spec"]["containers"][0];stat=obj["status"]["containerStatuses"][0]
    return {"uid":obj["metadata"]["uid"],"rv":obj["metadata"]["resourceVersion"],"generation":obj["metadata"].get("generation"),
            "desired":con["resources"],"status_resources":stat.get("resources"),"container_id":stat["containerID"].split("://")[-1],
            "restarts":stat["restartCount"],"started_at":stat["state"]["running"]["startedAt"],"qos":obj["status"]["qosClass"],
            "resize_conditions":[c for c in obj["status"].get("conditions",[]) if "Resize" in c["type"]]}
def identity():
    o=compact(json.loads(subprocess.check_output([*cli,"get","pod","background","-o","json"])))
    assert o["uid"]==uid and o["container_id"]==cid and o["restarts"]==0 and o["qos"]=="Burstable"
    pids=(leaf/"cgroup.procs").read_text().split();workers=[]
    for pid in pids:
        proc=Path("/proc")/pid
        try:
            argv=proc.joinpath("cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            if argv[-1:]==[b"/ops/background.py"]:
                start_tick=int(proc.joinpath("stat").read_text().rsplit(")",1)[1].split()[19])
                workers.append({"pid":int(pid),"start_tick":start_tick})
        except FileNotFoundError:
            continue
    assert len(workers)==1
    return dict(pod=o,cgroup=read_uid(uid),pids=pids,worker=workers[0],sample=quota())
def change(target):
    assert target in ("500m","3")
    cpu=.5 if target=="500m" else 3
    obj={"metadata":{"uid":uid},"spec":{"containers":[{"name":"tools","resources":{"limits":{"cpu":target}}}]}}
    event=dict(target=target,before=quota(),patch=obj);ack={};event["start_ns"]=clock()
    def send():
        p=subprocess.run([*cli,"patch","pod","background","--subresource=resize","--type=strategic","-p",json.dumps(obj),"-o","json"],
                         capture_output=True,text=True,timeout=6)
        ack.update(ack_ns=clock(),code=p.returncode)
        if p.returncode:ack["error"]=p.stderr.strip()
        else:ack["response"]=compact(json.loads(p.stdout))
    t=threading.Thread(target=send);t.start()
    previous=event["before"];changes=[];first=None
    while clock()<event["start_ns"]+4_000_000_000:
        now=quota()
        if now["quotas"]!=previous["quotas"]:changes.append([previous,now])
        if first is None and now["effective_cores"]==cpu and now["quotas"][0].split()[0]==str(int(cpu*100_000)):
            first=now;event["preceding_sample_ns"]=previous["guest_ns"]
        previous=now
        if not t.is_alive() and (first or ack.get("code",0)):break
        time.sleep(.008)
    t.join(timeout=7)
    event.update(**ack,first_effective=first,last_sample=previous,change_brackets=changes,end_ns=clock())
    return event

print(json.dumps({"ready":True,"chain":[str(p) for p in chain],"identity":identity()}),flush=True)
for line in sys.stdin:
    cmd=line.strip()
    if cmd=="done":break
    if cmd=="identity":result=identity()
    elif cmd=="quota":result=quota()
    elif cmd in ("500m","3"):result=change(cmd)
    else:raise ValueError("unknown operator command")
    print(json.dumps(result,separators=(",",":")),flush=True)
