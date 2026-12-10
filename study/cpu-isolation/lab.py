"""Test-only Kubernetes resources and operator measurements for a single disposable guest."""
from copy import deepcopy
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import threading
import time

HERE=Path(__file__).resolve().parent
BASE=HERE.parent
sys.path.insert(0,str(BASE/"agent-diagnostic"))
import run as agent
from cluster import Cluster,Watch,EXT,save,kube,resource,CHECK
from sandbox import call

NS=1_000_000_000
GUEST_DATA="/home/bench/g12-iso"
FG_ARGV={k:("python","-B","/ops/foreground.py",v[-1]) for k,v in agent.ARGV.items()}
SETTINGS={
    "A":{"fg":"250m","bg":False,"limit":None},
    "B":{"fg":"250m","bg":True,"limit":None},
    "C":{"fg":"1000m","bg":True,"limit":None},
    "D":{"fg":"1000m","bg":True,"limit":"500m"}}
clock=time.monotonic_ns

def res(cpu,limit=None):
    result={"requests":{"cpu":cpu,"memory":"64Mi"},"limits":{"memory":"256Mi"}}
    if limit: result["limits"]["cpu"]=limit
    return result

def until(t):
    left=(t-clock())/NS
    if left>0: time.sleep(left)

def guest_meter(*args):
    assert all(re.fullmatch(r"[A-Za-z0-9-]+",str(a)) for a in args)
    cmd="python3 -B "+GUEST_DATA+"/guest_meter.py "+" ".join(map(str,args))
    return json.loads(call([str(BASE/"guest"),cmd]))

class GuestClock:
    def __init__(self):
        self.proc=subprocess.Popen([str(BASE/"guest"),"exec python3 -Bu "+GUEST_DATA+"/guest_meter.py clock"],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,bufsize=1)
        if self.proc.stdout.readline().strip()!="ready": raise RuntimeError("guest clock handshake failed")
    def sync(self):
        probes=[]
        for _ in range(9):
            a=clock()
            self.proc.stdin.write("t\n");self.proc.stdin.flush()
            g=int(self.proc.stdout.readline())
            b=clock()
            probes.append({"host_send":a,"guest":g,"host_receive":b,"rtt_ns":b-a,"offset_ns":g-(a+b)//2})
        return min(probes,key=lambda x:x["rtt_ns"])
    def close(self):
        self.proc.stdin.close()
        self.proc.wait(timeout=5)

class StudyCluster(Cluster):
    def __init__(self):
        super().__init__()
        self.bg_ns=self.ns.replace("g12-llm-","g12-cpubg-")
        self.bg_created=False
    def setup(self):
        evidence=super().setup()
        self.empty()
        kube("create","-f","-",obj=resource("Namespace",self.bg_ns))
        self.bg_created=True
        kube("create","-f","-",ns=self.bg_ns,obj=resource("NetworkPolicy","no-network",
             {"podSelector":{},"policyTypes":["Ingress","Egress"]},"networking.k8s.io/v1"))
        ops=resource("ConfigMap","ops")
        ops.update(immutable=True,data={n:(HERE/n).read_text() for n in ("metrics.py","foreground.py","background.py")})
        for ns in (self.ns,self.bg_ns):
            kube("create","-f","-",ns=ns,obj=ops)
        evidence["cpu_templates"]={}
        for v in ("a","b"):
            base=evidence["templates"][v]["spec"]
            for workload in ("light","ledger"):
                for weight,cpu in (("low","250m"),("high","1000m")):
                    spec=deepcopy(base);pod=spec["podTemplate"]["spec"];container=pod["containers"][0]
                    container["resources"]=res(cpu)
                    container["env"]=[{"name":"G12_EDITION","value":v},{"name":"G12_DATA_MODE","value":workload}]
                    pod["volumes"].append({"name":"ops","configMap":{"name":"ops","defaultMode":292}})
                    container["volumeMounts"].append({"name":"ops","mountPath":"/ops","readOnly":True})
                    if workload=="ledger":
                        pod["volumes"].append({"name":"ledger","hostPath":{"path":GUEST_DATA+"/data","type":"Directory"}})
                        container["volumeMounts"].append({"name":"ledger","mountPath":"/ledger","readOnly":True})
                    tag=f"{v}-{workload}-{weight}"
                    t=resource("SandboxTemplate","cpu-"+tag,spec,EXT)
                    self.k("create","-f","-",obj=t)
                    self.k("create","-f","-",obj=resource("SandboxWarmPool","empty-"+tag,
                                     {"replicas":0,"sandboxTemplateRef":{"name":"cpu-"+tag}},EXT))
                    evidence["cpu_templates"][tag]=t
        self.background_spec=deepcopy(json.loads(self.k("get","sandboxtemplate","replay","-o","json"))["spec"]["podTemplate"]["spec"])
        self.background_spec["volumes"].append({"name":"ops","configMap":{"name":"ops","defaultMode":292}})
        con=self.background_spec["containers"][0]
        con["volumeMounts"].append({"name":"ops","mountPath":"/ops","readOnly":True})
        con.update(command=["python","-Bu","/ops/background.py"],args=[])
        self.background_spec.update(restartPolicy="Never",activeDeadlineSeconds=155)
        evidence.update(bg_namespace=self.bg_ns,bg_template=self.background_spec,conditions=SETTINGS)
        evidence["node_capacity"]=json.loads(kube("get","node","sandbox-k3s","-o","json"))["status"]["allocatable"]
        evidence["guest"]=call([str(BASE/"guest"),"uname -sr; nproc; stat -f -c %T /sys/fs/cgroup; cat /sys/fs/cgroup/cgroup.controllers"])
        evidence["qemu_args"]=(Path("/proc")/str(int((Path((BASE/"active-run").read_text().strip())/"guest.pid").read_text()))/"cmdline").read_bytes().decode().split("\0")[:-1]
        return evidence
    def bg(self,*args,obj=None):
        return kube(*args,ns=self.bg_ns,obj=obj)
    def create_bg(self,arm):
        spec=deepcopy(self.background_spec)
        spec["containers"][0]["resources"]=res("250m",SETTINGS[arm]["limit"])
        self.bg("create","-f","-",obj=resource("Pod","background",spec))
        self.bg("wait","--for=condition=Ready","pod/background","--timeout=45s")
        obj=json.loads(self.bg("get","pod","background","-o","json"))
        return {"uid":obj["metadata"]["uid"],"resources":obj["spec"]["containers"][0]["resources"],
                "image_id":obj["status"]["containerStatuses"][0]["imageID"],
                "container_id":obj["status"]["containerStatuses"][0]["containerID"].split("://")[-1],
                "qos":obj["status"]["qosClass"]}
    def close(self):
        if self.bg_created:
            kube("delete","namespace",self.bg_ns,"--timeout=50s")
        super().close()

class StudyWatch(Watch):
    def __init__(self,cluster,out,workload,arm):
        super().__init__(cluster,out)
        self.suffix="-"+workload+("-low" if SETTINGS[arm]["fg"]=="250m" else "-high")
    def acquire(self,claim,variant,trace):
        super().acquire(claim,variant+self.suffix,trace)

class Window:
    def __init__(self,cluster,guestclock,arm,seconds):
        self.cluster=cluster;self.arm=arm;self.seconds=seconds;self.gclock=guestclock
        self.bg=None;self.meter=None
    def start(self):
        if SETTINGS[self.arm]["bg"]:
            self.bg=self.cluster.create_bg(self.arm)
        self.sync=self.gclock.sync()
        offset=self.sync["offset_ns"]
        start=clock()+2_300_000_000
        self.gate=start+NS
        gstart=start+offset
        ggate=self.gate+offset
        gend=ggate+int(self.seconds*NS)
        uid=self.bg["uid"] if self.bg else "none"
        self.meter=subprocess.Popen([str(BASE/"guest"),f"exec python3 -B {GUEST_DATA}/guest_meter.py window {uid} {ggate} {gend}"],
                     stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        if self.bg:
            code="import os,sys;from pathlib import Path;p=Path('/work/start.tmp');p.write_text(sys.argv[1]);os.replace(p,'/work/arm.json')"
            self.cluster.bg("exec","background","--","python","-c",code,json.dumps([gstart,gend]))
            if clock()>=start: raise RuntimeError("background was armed too late")
        self.spec={"planned_host_gate":self.gate,"guest_bg_start":gstart,"guest_gate":ggate,"guest_end":gend,
                   "clock_before":self.sync,"bg_spec":self.bg,"seconds":self.seconds}
    def finish(self):
        data,err=self.meter.communicate(timeout=self.seconds+15)
        if self.meter.returncode: raise RuntimeError("guest meter: "+err)
        out={**self.spec,"meter":json.loads(data),"clock_after":self.gclock.sync(),"background":None}
        if self.bg:
            for _ in range(18):
                txt=self.cluster.bg("logs","background")
                if txt.strip(): break
                time.sleep(.15)
            out["background"]=json.loads(txt)
            assert out["background"]["wrong"]==0
        return out
    def close(self):
        if self.meter and self.meter.poll() is None:
            self.meter.terminate();self.meter.wait(timeout=5)
        if SETTINGS[self.arm]["bg"]:
            self.cluster.bg("delete","pod","background","--ignore-not-found","--timeout=45s")
