"""Observe a scoped disposable namespace through the existing authenticated loopback guest CLI."""
import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE/"llm-demo"))
from sandbox import Sandbox, EXT, CHECK, kube, resource
sys.path.insert(0, str(BASE/"two-wave"))
from observer import compact, paths

now = time.monotonic_ns
ARGV = {"read_dispatch": ("python","-B","/records/read_tool.py","dispatch"),
        "read_west_receipts": ("python","-B","/records/read_tool.py","west"),
        "read_east_receipts": ("python","-B","/records/read_tool.py","east"),
        "read_north_receipts": ("python","-B","/records/read_tool.py","north")}

def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2)+"\n")

class Cluster(Sandbox):
    def setup(self):
        evidence = self.prepare()
        evidence["namespace"] = self.ns
        evidence["templates"] = {}
        evidence["pools"] = {}
        for v in ("a","b"):
            files = {p.name:p.read_text() for p in (HERE/"fixtures"/v).iterdir() if p.is_file()}
            cm = resource("ConfigMap","records-"+v)
            cm.update(immutable=True,data={**files,"read_tool.py": (HERE/"read_tool.py").read_text()})
            self.k("create","-f","-",obj=cm)
            template = json.loads(self.k("get","sandboxtemplate","replay","-o","json"))["spec"]
            pod = template["podTemplate"]["spec"]
            pod.setdefault("volumes",[]).append({"name":"records","configMap":{"name":"records-"+v,"defaultMode":292}})
            pod["containers"][0].setdefault("volumeMounts",[]).append(
                {"name":"records","mountPath":"/records","readOnly":True})
            t = resource("SandboxTemplate","reconcile-"+v,template,EXT)
            self.k("create","-f","-",obj=t)
            pool = resource("SandboxWarmPool","empty-"+v,{"replicas":0,"sandboxTemplateRef":{"name":"reconcile-"+v}},EXT)
            self.k("create","-f","-",obj=pool)
            evidence["templates"][v] = t
            evidence["pools"][v] = json.loads(self.k("get","sandboxwarmpool","empty-"+v,"-o","json"))["spec"]
        evidence["policy"] = json.loads(self.k("get","netpol","-o","json"))["items"][0]["spec"]
        evidence["node"] = json.loads(kube("get","node","sandbox-k3s","-o","json"))["status"]["nodeInfo"]
        evidence["controller"] = json.loads(kube("get","deploy","agent-sandbox-controller","-n","agent-sandbox-system",
                                                "-o","json"))["spec"]["template"]["spec"]["containers"][0]
        return evidence

    def empty(self):
        deadline = time.monotonic()+45
        while True:
            obj = json.loads(self.k("get","pods,sandboxes,sandboxclaims","-o","json"))
            if not obj["items"]:
                return {"at_ns":now(),"pods":0,"sandboxes":0,"claims":0}
            if time.monotonic()>=deadline:
                raise TimeoutError("namespace did not drain")
            time.sleep(.12)

class Watch:
    def __init__(self, cluster, output):
        self.cluster = cluster
        self.output = output
        self.events = []
        self.failures = []
        self.cv = threading.Condition()
        self.procs = []
        self.threads = []
        self.initial = {}
        self.stopping = False

    def start(self):
        for kind,path in paths(self.cluster.ns).items():
            initial = json.loads(kube("get","--raw",path))
            if initial["items"]:
                raise ValueError("watch baseline must be empty")
            rv = initial["metadata"]["resourceVersion"]
            self.initial[kind] = rv
            url = path+"?"+urlencode({"watch":"true","resourceVersion":rv,"timeoutSeconds":600,
                                      "allowWatchBookmarks":"true"})
            p = subprocess.Popen([str(BASE/"k"),"get","--raw",url],stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            self.procs.append(p)
            t = threading.Thread(target=self.read,args=(p,kind),daemon=True)
            t.start()
            self.threads.append(t)

    def read(self,p,kind):
        try:
            for line in p.stdout:
                e = json.loads(line)
                if e["type"]=="BOOKMARK":
                    continue
                if e["type"] not in ("ADDED","MODIFIED","DELETED"):
                    raise RuntimeError(str(e))
                obj = e["object"]
                conditions = obj.get("status",{}).get("conditions",[])
                event = {**compact(obj),"ns":now(),"kind":kind,"event":e["type"],
                         "conditions":[{k:c[k] for k in ("type","status","lastTransitionTime","reason") if k in c}
                                       for c in conditions]}
                with self.cv:
                    self.events.append(event)
                    self.cv.notify_all()
            if not self.stopping:
                raise RuntimeError(f"watch {kind} ended: "+p.stderr.read())
        except Exception as exc:
            with self.cv:
                if not self.stopping:
                    self.failures.append(str(exc))
                self.cv.notify_all()

    def ready(self, claim_uid):
        due = time.monotonic()+45
        with self.cv:
            while True:
                if self.failures:
                    raise RuntimeError(str(self.failures))
                claims = [e for e in self.events if e["uid"]==claim_uid and e["ready"] and e["bound"]]
                if claims:
                    boxes = [e for e in self.events if e["kind"]=="sandboxes" and e["name"]==claims[0]["bound"]
                             and e["owner_uid"]==claim_uid and e["owner_kind"]=="SandboxClaim"]
                    if boxes:
                        pods = [e for e in self.events if e["kind"]=="pods" and e["owner_uid"]==boxes[0]["uid"]
                                and e["owner_kind"]=="Sandbox"]
                        ready = next((p for p in pods if p["ready"]),None)
                        scheduled = next((p for p in pods if p["node"]),None)
                        if ready and scheduled:
                            return dict(box=boxes[0]["name"],box_uid=boxes[0]["uid"],pod=ready["name"],pod_uid=ready["uid"],
                                        node=ready["node"],sandbox_seen_ns=boxes[0]["ns"],pod_seen_ns=pods[0]["ns"],
                                        bound_seen_ns=scheduled["ns"],bound_at_first=bool(pods[0]["node"]),
                                        pod_ready_seen_ns=ready["ns"],claim_ready_seen_ns=claims[0]["ns"])
                left = due-time.monotonic()
                if left<=0:
                    raise TimeoutError("did not observe ready claim, owner sandbox and ready pod")
                self.cv.wait(left)

    def acquire(self, claim, variant, trace):
        obj = resource("SandboxClaim",claim,{"warmPoolRef":{"name":"empty-"+variant}},EXT)
        trace["submit_ns"] = now()
        reply = json.loads(self.cluster.k("create","-f","-","-o","json",obj=obj))
        trace.update(ack_ns=now(),claim_uid=reply["metadata"]["uid"])
        trace.update(self.ready(trace["claim_uid"]))
        trace["acquired_ns"] = now()

    def close(self):
        self.stopping = True
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=4)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for t in self.threads:
            t.join(timeout=3)
        save(self.output,{"initial_rv":self.initial,"errors":self.failures,
                          "events":sorted(self.events,key=lambda e:e["ns"])})
