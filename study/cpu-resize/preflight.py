"""Measure both directions on a working Pod. No model, cgroup writes or feature-gate changes."""
import argparse
import json
from pathlib import Path
from statistics import median
import time
from resize import BASE,FIXED,NS,Control,GuestClock,ResizeCluster,Window,bg_rate,clock,save,stage,until

def limits_from_fixed():
    ds=[json.loads(p.read_text()) for p in (FIXED/"formal-20261202").glob("ledger-*-D/PO-*.json")]
    receipts=[r["tools"][1]["value"]["read_parse_ns"]/NS for r in ds]
    windows=[(r["calls"][3]["end_ns"]-r["calls"][2]["start_ns"])/NS for r in ds]
    return {"max_typical_tighten_s":median(receipts),"max_typical_relax_s":median(windows),
            "basis":"Tighten must fit a normal protected SQL call. Relax must fit the contiguous finish decision plus answer model interval."}

def main(out,profile):
    out=out.resolve();out.mkdir(parents=True,exist_ok=False)
    plan={"profile":profile,"sequence":["3","500m"]*3,"criterion":limits_from_fixed(),"worker":"same 3 verified 4-MiB hash workers",
          "mechanism":"same UID, container, PID, no restart; confirmed effective ancestor minimum and verified progress in both states"}
    save(out/"plan.json",plan);stage()
    cl=ResizeCluster(initial="3" if profile=="wide-start" else "500m",envelope=profile=="wide-pod")
    gc=win=ctl=None
    raw={"steps":[],"plateaus":[]};info={"launcher_pid":None,"external_api_calls":0}
    try:
        save(out/"sandbox.json",cl.setup());gc=GuestClock();win=Window(cl,gc,"D",36);win.start()
        ctl=Control(cl,win.bg);raw["hello"]=ctl.hello
        until(win.gate+.1*NS)
        if profile=="wide-start":
            raw["initial_tighten"]=ctl.op("500m")
            assert raw["initial_tighten"]["data"]["first_effective"]
        assert ctl.op("quota")["data"]["effective_cores"]==.5
        time.sleep(1.4);old="500m"
        for target in plan["sequence"]:
            step=ctl.op(target);raw["steps"].append(step);save(out/"observations.json",raw)
            e=step["data"]
            if e.get("code")!=0 or not e["first_effective"]:
                raw["blocked_identity"]=ctl.op("identity")
                break
            begin=ctl.op("identity");time.sleep(1.5);end=ctl.op("identity")
            raw["plateaus"].append({"target":target,"begin":begin,"end":end})
            old=target
        raw["final_identity"]=ctl.op("identity")
        raw["window"]=win.finish()
        verified=raw["window"]["background"]
        w=raw["window"];gate,stop=w["guest_gate"],w["guest_end"]
        identities=[ctl.hello["identity"],raw["final_identity"]["data"]]
        for plateau in raw["plateaus"]:
            lo=plateau["begin"]["data"];hi=plateau["end"]["data"];identities.extend([lo,hi])
            a,b=lo["sample"]["guest_ns"],hi["sample"]["guest_ns"]
            rate,seconds=bg_rate(verified,gate,stop,[(a,b)])
            ca,cb=lo["cgroup"]["pod"],hi["cgroup"]["pod"]
            cores=(cb["stat"]["usage_usec"]-ca["stat"]["usage_usec"])*1000/(cb["guest_ns"]-ca["guest_ns"])
            plateau.update(verified_chunks_s=rate,whole_bin_seconds=seconds,observed_cores=cores)
        def unique(fn):return len({str(fn(q)) for q in identities})==1
        same=all(unique(fn) for fn in (lambda q:q["pod"]["uid"],lambda q:q["pod"]["container_id"],
                                      lambda q:q["pod"]["started_at"],lambda q:q["worker"]))
        complete=len(raw["plateaus"])==len(plan["sequence"])
        lat={target:[(s["data"]["first_effective"]["guest_ns"]-s["data"]["start_ns"])/NS for s in raw["steps"]
                     if s["command"]==target and s["data"]["first_effective"]] for target in ("3","500m")}
        rates={target:[q["verified_chunks_s"] for q in raw["plateaus"] if q["target"]==target] for target in lat}
        status_ok=all(q["end"]["data"]["pod"]["status_resources"]["limits"]["cpu"]==q["target"] for q in raw["plateaus"])
        fast=complete and median(lat["3"])<plan["criterion"]["max_typical_relax_s"] and median(lat["500m"])<plan["criterion"]["max_typical_tighten_s"]
        continuous=same and verified["wrong"]==0 and min(sum(verified["bins"][i:i+10]) for i in range(20,len(verified["bins"])-9,10))>0
        result={"profile":profile,"complete":complete,"identities_unchanged":same,"continuous_hash_work":continuous,
                "reported_status_matches":status_ok,"effective_latency_s":lat,"rates_chunks_s":rates,"fast_enough":fast,
                "proceed":bool(fast and continuous and status_ok and median(rates["3"])>median(rates["500m"]))}
        save(out/"observations.json",raw);save(out/"result.json",result);print(json.dumps(result,indent=2))
    finally:
        if ctl:ctl.close()
        if win:win.close()
        if gc:gc.close()
        cl.close();info.update(namespace_removed=cl.created,background_namespace_removed=cl.bg_created)
        save(out/"environment.json",info)

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("out",type=Path);p.add_argument("--profile",choices=["native","wide-start","wide-pod"],default="native")
    a=p.parse_args();main(a.out,a.profile)
