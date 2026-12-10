"""Matched CPU-isolation study using the real RTX 2060 model at every scored step."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid
from unittest.mock import patch

from lab import (BASE,CHECK,FG_ARGV,HERE,NS,SETTINGS,GuestClock,StudyCluster,StudyWatch,Window,
                 agent,call,clock,guest_meter,save,until)

GAPS=14
GUARD=15
DEADLINE=30
SEQUENCES=("ABDC","BCAD","CDBA","DACB")

def plan(demo):
    if demo:
        return [{"block":1,"workload":"ledger","variant":"a","orders":["PO-104"],"arms":"ABCD"}]
    rows=[]
    for i,(variant,_) in enumerate(agent.PLAN):
        k=i%3
        rows.append({"block":i+1,"workload":"ledger","variant":variant,
                     "orders":agent.ORDERS[k:]+agent.ORDERS[:k],"arms":SEQUENCES[i%4]})
    for i,v in enumerate("ab"):
        rows.append({"block":i+1,"workload":"light","variant":v,"orders":agent.ORDERS,
                     "arms":("ACDB","BDCA")[i]})
    return rows

def identity(cluster,uid,pod):
    obj=json.loads(cluster.k("get","pod",pod,"-o","json"))
    assert uid==obj["metadata"]["uid"]
    status=obj["status"]["containerStatuses"][0]
    return {"pod_uid":uid,"container_id":status["containerID"].split("://")[-1],"restarts":status["restartCount"],
            "image_id":status["imageID"],"qos":obj["status"]["qosClass"],
            "resources":obj["spec"]["containers"][0]["resources"],"tree":guest_meter("uid",uid)}

def warm(sock,cluster,out):
    directory=out/"warmup";directory.mkdir()
    for v in ("a","b"):
        w=StudyWatch(cluster,directory/(v+"-watch.json"),"ledger","A")
        name="warm-"+uuid.uuid4().hex[:12]
        gate=threading.Event();gate.set()
        try:
            cluster.empty();w.start()
            r=agent.execute(sock,cluster,w,v,"PO-104",name,gate)
            save(directory/(v+".json"),r)
            assert r["verifier"]["pass_all"],"warm-up verification failed"
            checked=json.loads(cluster.k("exec",r["allocation"]["pod"],"--","python","-c",CHECK))
            save(directory/(v+"-security.json"),checked)
        finally:
            cluster.release(name);cluster.empty();w.close()

def trial(sock,cl,gc,out,entry,arm,demo=False):
    label=f"{entry['workload']}-{entry['block']:02}-{arm}"
    d=out/label;d.mkdir()
    orders=entry["orders"]
    watch=StudyWatch(cl,d/"events.json",entry["workload"],arm)
    window=Window(cl,gc,arm,(len(orders)-1)*GAPS+GUARD)
    meta={"label":label,"arm":arm,"slots_s":[GAPS*i for i in range(len(orders))],"entry":entry,
          "before":cl.empty(),"gates":[],"deadline_s":DEADLINE}
    def job(oid,name,gate,index):
        r=agent.execute(sock,cl,watch,entry["variant"],oid,name,gate)
        r["target_ns"]=window.gate+index*GAPS*NS
        r["deadline_missed"]=r["end_ns"]>r["target_ns"]+DEADLINE*NS
        save(d/(oid+".json"),r)
        try:
            alloc=r["allocation"]
            if alloc.get("pod_uid"):
                r["admitted"]=identity(cl,alloc["pod_uid"],alloc["pod"])
                save(d/(oid+".json"),r)
        finally:
            cl.release(name)
        print(label,oid,"OK" if r["verifier"]["pass_all"] else "WRONG",
              "end",round((r["end_ns"]-r["start_ns"])/NS,3),"s; inside",
              round(sum(t.get("value",{}).get("read_parse_ns",0) for t in r["tools"])/NS,3),"s",flush=True)
        return r
    try:
        watch.start();window.start()
        signals=[threading.Event() for _ in orders]
        with ThreadPoolExecutor(max_workers=len(orders)) as ex:
            jobs=[ex.submit(job,oid,"cpu-"+uuid.uuid4().hex[:12],signals[i],i) for i,oid in enumerate(orders)]
            for i,gate in enumerate(signals):
                target=window.gate+i*GAPS*NS
                until(target)
                meta["gates"].append(clock());gate.set()
            result=[f.result() for f in jobs]
        meta["window"]=window.finish()
        meta["after"]=cl.empty()
        if watch.failures: raise RuntimeError(str(watch.failures))
        if arm!="A" and demo:
            rate=sum(meta["window"]["background"]["bins"][20:])/meta["window"]["seconds"]
            print("  background verified 4-MiB chunks/s:",round(rate,1),flush=True)
    finally:
        window.close();watch.close();save(d/"trial.json",meta)

def main(out,demo):
    out=out.resolve();out.mkdir(parents=True,exist_ok=False)
    entries=plan(demo)
    config={"mode":"local_model_live","demo":demo,"entries":entries,"conditions":SETTINGS,
            "arrival_gap_s":GAPS,"last_observation_s":GUARD,"deadline_s":DEADLINE,"bg_lead_s":1,
            "code_sha256":{p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                           for p in sorted(HERE.glob("*.py")) if p.name in ("run_study.py","lab.py","guest_meter.py",
                             "foreground.py","background.py","metrics.py","dataset.py")},"db":json.loads((HERE/"data/dataset.json").read_text())}
    save(out/"plan.json",config)
    info={"start_utc":datetime.now(timezone.utc).isoformat(),"live":True,"api_calls":0}
    cl=StudyCluster();gc=None
    try:
        save(out/"sandbox.json",cl.setup())
        gc=GuestClock()
        with agent.model(out,info) as sock,patch.dict(agent.ARGV,FG_ARGV):
            warm(sock,cl,out)
            for entry in entries:
                for arm in entry["arms"]:
                    trial(sock,cl,gc,out,entry,arm,demo)
        info["run_complete"]=True
    finally:
        if gc: gc.close()
        cl.close()
        info.update(namespace_removed=cl.created,background_namespace_removed=cl.bg_created,end_utc=datetime.now(timezone.utc).isoformat())
        save(out/"environment.json",info)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("out",type=Path);p.add_argument("--demo",action="store_true")
    args=p.parse_args(); main(args.out,args.demo)
