"""Watch compact resource transitions in one guest namespace, using local kubectl proxy."""
import http.client
import json
import threading
import time
from urllib.parse import urlencode

EXT = "extensions.agents.x-k8s.io/v1beta1"
CORE = "agents.x-k8s.io/v1beta1"
KINDS = ("pods", "sandboxes", "sandboxclaims")
ASSIGNED = "agents.x-k8s.io/sandbox-name"
clock = time.monotonic_ns


def paths(namespace):
    return {kind: ("/api/v1" if kind == "pods" else "/apis/"+(CORE if kind == "sandboxes" else EXT))
                  + f"/namespaces/{namespace}/{kind}" for kind in KINDS}


def compact(obj):
    m, status = obj["metadata"], obj.get("status", {})
    own = next((o for o in m.get("ownerReferences", []) if o.get("controller")), {})
    return {"name":m["name"], "uid":m["uid"], "rv":m["resourceVersion"], "created":m["creationTimestamp"],
            "deleting":bool(m.get("deletionTimestamp")), "owner_kind":own.get("kind"),
            "owner_name":own.get("name"), "owner_uid":own.get("uid"),
            "ready":any(c["type"]=="Ready" and c["status"]=="True" for c in status.get("conditions",[])),
            "node":obj.get("spec",{}).get("nodeName"), "phase":status.get("phase"),
            "assigned":m.get("annotations",{}).get(ASSIGNED), "bound":status.get("sandbox",{}).get("name")}


def inventory(state, pool_uid):
    reserved = {name for c in state["sandboxclaims"].values() for name in (c["assigned"],c["bound"]) if name}
    boxes = {b["uid"]:b for b in state["sandboxes"].values()
             if b["owner_kind"]=="SandboxWarmPool" and b["owner_uid"]==pool_uid
             and not b["deleting"] and b["name"] not in reserved}
    scheduled, ready = set(), set()
    for pod in state["pods"].values():
        box = boxes.get(pod["owner_uid"])
        if box and pod["owner_kind"]=="Sandbox" and pod["node"] and not pod["deleting"]:
            scheduled.add(pod["uid"])
            if box["ready"] and pod["ready"]:
                ready.add(pod["uid"])
    return {"scheduled_idle":sorted(scheduled), "ready_idle":sorted(ready)}


class Observer:
    def __init__(self, port, ns, pool_uid):
        self.port, self.urls, self.pool_uid = port, paths(ns), pool_uid
        self.cv = threading.Condition()
        self.state = {kind:{} for kind in KINDS}
        self.events, self.changes = [], []
        self.ready_at, self.ever_pool = {}, set()
        self.streaming, self.errors = set(), []
        self.stopping = False

    def api(self, path, obj=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
        try:
            data = None if obj is None else json.dumps(obj).encode()
            c.request("GET" if obj is None else "POST",path,data,{"Content-Type":"application/json"})
            r = c.getresponse()
            result = json.loads(r.read())
            if r.status not in (200,201):
                raise RuntimeError(f"API {r.status}: {result.get('message')}")
            return result
        finally:
            c.close()

    def update(self, kind, event, val):
        with self.cv:
            t = clock()
            if event == "DELETED":
                self.state[kind].pop(val["name"],None)
            else:
                self.state[kind][val["name"]] = val
                if kind=="sandboxes" and val["owner_uid"]==self.pool_uid:
                    self.ever_pool.add(val["uid"])
                if kind=="sandboxclaims" and val["ready"] and val["bound"]:
                    self.ready_at.setdefault(val["uid"],t)
            self.events.append({"ns":t,"kind":kind,"event":event,**val})
            idle = inventory(self.state,self.pool_uid)
            if not self.changes or self.changes[-1]["sets"]!=idle:
                self.changes.append({"ns":t,"sets":idle})
            self.cv.notify_all()

    def watch(self, kind, rv):
        c = http.client.HTTPConnection("127.0.0.1",self.port,timeout=100)
        try:
            query = urlencode({"watch":"true","resourceVersion":rv,"timeoutSeconds":90,"allowWatchBookmarks":"true"})
            c.request("GET",self.urls[kind]+"?"+query)
            r = c.getresponse()
            if r.status!=200:
                raise RuntimeError(f"watch {kind} HTTP {r.status}")
            with self.cv:
                self.streaming.add(kind)
                self.cv.notify_all()
            while not self.stopping:
                line = r.readline()
                if not line:
                    raise RuntimeError(f"watch {kind} ended early")
                e = json.loads(line)
                if e["type"]=="BOOKMARK":
                    continue
                if e["type"] not in ("ADDED","MODIFIED","DELETED"):
                    raise RuntimeError(f"watch {kind}: {e['object'].get('message')}")
                self.update(kind,e["type"],compact(e["object"]))
        except Exception as e:
            with self.cv:
                if not self.stopping:
                    self.errors.append(str(e))
                self.cv.notify_all()
        finally:
            c.close()

    def start(self):
        for kind in KINDS:
            initial = self.api(self.urls[kind])
            for obj in initial["items"]:
                self.update(kind,"LIST",compact(obj))
            threading.Thread(target=self.watch,args=(kind,initial["metadata"]["resourceVersion"]),daemon=True).start()
        self.wait(lambda: len(self.streaming)==3,timeout=10)

    def wait(self, fn, timeout=45):
        deadline = time.monotonic()+timeout
        with self.cv:
            while True:
                if self.errors:
                    raise RuntimeError("; ".join(self.errors))
                value = fn()
                if value:
                    return value
                left = deadline-time.monotonic()
                if left<=0:
                    raise TimeoutError("observer condition timeout")
                self.cv.wait(left)

    def independent_list(self):
        state, versions = {}, {}
        start = clock()
        for kind in KINDS:
            collection = self.api(self.urls[kind])
            versions[kind] = collection["metadata"]["resourceVersion"]
            state[kind] = {o["metadata"]["name"]:compact(o) for o in collection["items"]}
        return {"start_ns":start,"end_ns":clock(),"versions":versions,"sets":inventory(state,self.pool_uid),
                "counts":{k:len(v) for k,v in state.items()}}
