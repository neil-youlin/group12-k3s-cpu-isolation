"""Six matched cases; same initial 500m, same real model and fixed tools, two operator behaviors."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import json
import threading
import uuid
from unittest.mock import patch

from resize import (BASE,FIXED,NS,Control,GuestClock,ResizeCluster,Window,agent,clock,save,stage,until)
from lab import FG_ARGV,StudyWatch
from run_study import identity,warm
from verify import action

CASES=[("a","PO-104","FD"),("b","PO-208","DF"),("a","PO-315","DF"),
       ("b","PO-104","FD"),("a","PO-208","FD"),("b","PO-315","DF")]
WINDOW=18
def utc():return datetime.now(timezone.utc).isoformat()

class TrialCluster(ResizeCluster):
    def create_bg(self,arm):
        result=super().create_bg(arm)
        self.control=Control(self,result)
        self.initial_state=self.control.op("identity")
        got=self.initial_state["data"]["sample"]
        assert got["effective_cores"]==.5 and got["quotas"][:2]==["50000 100000"]*2
        return result
    def k(self,*args,obj=None):
        if getattr(self,"policy",None) and args[:1]==("exec",) and args[-4:-1]==("python","-B","/ops/foreground.py"):
            q=self.control.op("quota");self.policy["guards"].append(q)
            if q["data"]["effective_cores"]!=.5:raise ValueError("tool would start without the protected effective quota")
        return super().k(*args,obj=obj)

class PhaseControl:
    def __init__(self,control,dynamic):
        self.control=control;self.dynamic=dynamic;self.current="500m";self.pending=None
        self.executor=ThreadPoolExecutor(max_workers=1)
        self.raw={"switches":[],"phases":[],"guards":[],"restore":[]}
    def send(self,target):
        trans=self.control.op(target);self.raw["switches"].append(trans)
        if trans["data"].get("code")!=0 or not trans["data"]["first_effective"]:
            raise RuntimeError(f"effective {target} not confirmed")
        return trans
    def relax(self):
        if self.dynamic and self.current!="3":
            self.pending=self.executor.submit(self.send,"3");self.current="3"
    def protect(self):
        if self.dynamic and self.current!="500m":
            if self.pending:self.pending.result();self.pending=None
            self.send("500m");self.current="500m"
    def chat(self,original,sock,kind,prompt,row):
        phase={"kind":kind,"begin_ns":clock()};self.raw["phases"].append(phase)
        self.relax();content=original(sock,kind,prompt,row)
        phase["model_return_ns"]=clock()
        if kind=="decision":
            choice=action(content);phase["choice"]=choice
            if choice in FG_ARGV:
                phase["protect_begin_ns"]=clock();self.protect();phase["protected_ns"]=clock()
        phase["end_ns"]=clock()
        return content
    def restore(self):
        stamp=clock()
        try:self.protect()
        finally:
            self.executor.shutdown(wait=True)
            self.raw["restore"]=[stamp,clock()]

def trial(out,cl,gc,sock,case,index,arm):
    variant,order,_=case
    d=out/f"pair-{index:02}-{arm}";d.mkdir()
    w=StudyWatch(cl,d/"events.json","ledger","D");win=Window(cl,gc,"D",WINDOW)
    meta={"arm":arm,"case":case,"pair":index,"before":cl.empty(),"deadline_s":30}
    name="rz-"+uuid.uuid4().hex[:12];controller=None;cl.control=None
    try:
        w.start();win.start();meta["bg_initial"]=cl.initial_state
        controller=PhaseControl(cl.control,arm=="D");cl.policy=controller.raw
        gate=threading.Event();gate.set();until(win.gate)
        original=agent.chat
        with patch.object(agent,"chat",lambda *args:controller.chat(original,*args)):
            r=agent.execute(sock,cl,w,variant,order,name,gate)
        r["target_ns"]=win.gate;r["deadline_missed"]=r["end_ns"]>win.gate+30*NS
        save(d/"request.json",r)
        try:controller.restore()
        finally:cl.policy=None
        if r["allocation"].get("pod_uid"):
            r["admitted"]=identity(cl,r["allocation"]["pod_uid"],r["allocation"]["pod"])
            save(d/"request.json",r)
        meta["bg_final"]=cl.control.op("identity")
        cl.release(name);meta["window"]=win.finish()
        meta["after"]=cl.empty()
        if w.failures:raise RuntimeError(str(w.failures))
        print(d.name,variant,order,"correct",r["verifier"]["pass_all"],"end_s",round((r["end_ns"]-win.gate)/NS,3),flush=True)
    finally:
        cl.policy=None
        if controller:
            controller.executor.shutdown(wait=True);save(d/"control.json",controller.raw)
        if cl.control:cl.control.close()
        win.close();w.close();save(d/"trial.json",meta)

def main(out,pre):
    result=json.loads((pre/"result.json").read_text());assert result["profile"]=="native" and result["proceed"]
    out=out.resolve();out.mkdir(parents=True,exist_ok=False)
    save(out/"plan.json",{"cases":CASES,"F":"fixed 500m","D":"same 500m at arrival, relax at model calls, confirm 500m before tools",
         "window_s":WINDOW,"lead_s":1,"deadline_s":30,"preflight":result,"model_replay":False})
    cl=TrialCluster();gc=None;info={"start_utc":utc(),"api_calls":0}
    try:
        stage();save(out/"sandbox.json",cl.setup());gc=GuestClock()
        with agent.model(out,info) as sock,patch.dict(agent.ARGV,FG_ARGV):
            warm(sock,cl,out)
            for i,case in enumerate(CASES,1):
                for arm in case[2]:trial(out,cl,gc,sock,case,i,arm)
        info["run_complete"]=True
    finally:
        if gc:gc.close()
        cl.close();info.update(end_utc=utc(),namespace_removed=cl.created,background_namespace_removed=cl.bg_created)
        save(out/"environment.json",info)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("out",type=Path);p.add_argument("pre",type=Path)
    args=p.parse_args();main(args.out,args.pre)
