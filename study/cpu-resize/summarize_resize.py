"""Rebuild the resize comparison from traces, raw operator timings, kernel readbacks and original truth."""
import argparse
import csv
from pathlib import Path
from statistics import median
import sys

HERE=Path(__file__).resolve().parent;BASE=HERE.parent
sys.path.insert(0,str(BASE/"cpu-isolation"))
from analyse import bg_rate,read,save,table
from verify import check
NS=10**9
def sec(lo,hi):return (hi-lo)/NS
def med(rows,key):
    values=[r[key] for r in rows if r[key] is not None]
    return median(values) if values else None
def identity(d):
    o=d["pod"]
    assert o["qos"]=="Burstable" and o["restarts"]==0 and o["desired"]["requests"]=={"cpu":"250m","memory":"64Mi"}
    assert o["desired"]["limits"]["memory"]=="256Mi"
    return (o["uid"],o["container_id"],o["started_at"],d["worker"]["pid"],d["worker"]["start_tick"])
def effective(sample):
    caps=[int(q.split()[0])/int(q.split()[1]) for q in sample["quotas"] if q.split()[0]!="max"]
    assert min(caps)==sample["effective_cores"]
    return min(caps)
def step(s):
    e=s["data"];target=.5 if s["command"]=="500m" else 3
    assert e["code"]==0 and e["target"]==s["command"] and e["first_effective"] and effective(e["first_effective"])==target
    assert e["patch"]=={"metadata":{"uid":e["response"]["uid"]},"spec":{"containers":[{"name":"tools","resources":{"limits":{"cpu":s["command"]}}}]}}
    assert e["first_effective"]["quotas"][0]==f"{int(target*100000)} 100000" and effective(e["before"])!=target
    assert e["response"]["restarts"]==0 and e["response"]["desired"]["limits"]["cpu"]==s["command"]
    return dict(target=s["command"],guest_submit_ns=e["start_ns"],guest_effective_ns=e["first_effective"]["guest_ns"],
                prior_sample_ns=e["preceding_sample_ns"],effective_s=sec(e["start_ns"],e["first_effective"]["guest_ns"]),
                bracket_ms=(e["first_effective"]["guest_ns"]-e["preceding_sample_ns"])/1e6,
                kubectl_ack_s=sec(e["start_ns"],e["ack_ns"]),host_wait_s=sec(s["host_send_ns"],s["host_done_ns"]),
                pod_quota_at_effective=e["first_effective"]["quotas"][1],container_quota_at_effective=e["first_effective"]["quotas"][0])
def median_map(rows,keys):
    return {k:med(rows,k) for k in keys}

def main(pre,study,out):
    out.mkdir(exist_ok=True,parents=True);raw=read(pre/"observations.json");p=read(pre/"result.json")
    base=identity(raw["hello"]["identity"])
    assert base==identity(raw["final_identity"]["data"]) and p["proceed"] and len(raw["steps"])==6
    ps=[step(s) for s in raw["steps"]];bg=raw["window"]["background"]
    assert all(identity(q[n]["data"])==base for q in raw["plateaus"] for n in ("begin","end"))
    assert bg["wrong"]==0 and all(sum(bg["bins"][i:i+10])>0 for i in range(20,len(bg["bins"])-9,10))
    plan=read(study/"plan.json");env=read(study/"environment.json")
    assert env["run_complete"] and env["namespace_removed"] and env["background_namespace_removed"] and env["api_calls"]==0
    assert env["gpu_ready"]["card"]=="NVIDIA GeForce RTX 2060"
    allrows=[];switches=[];checks=[];pairs=[];bg_ids=[];fg_ids=[]
    for idx,(variant,oid,sequence) in enumerate(plan["cases"],1):
        by={}
        for arm in sequence:
            path=study/f"pair-{idx:02}-{arm}"
            m=read(path/"trial.json");r=read(path/"request.json");ctl=read(path/"control.json")
            assert m["arm"]==arm and m["case"]==[variant,oid,sequence] and r["variant"]==variant and r["order"]==oid
            assert all(m["before"][k]==m["after"][k]==0 for k in ("claims","pods","sandboxes"))
            v=check(r);assert v==r["verifier"]
            checks.append(dict(pair=idx,arm=arm,variant=variant,order=oid,**v))
            w=m["window"];bg=w["background"];gate=w["guest_gate"];stop=w["guest_end"];offset=w["clock_before"]["offset_ns"]
            assert r["target_ns"]==w["planned_host_gate"] and w["seconds"]==18 and bg["start_ns"]==gate-NS and bg["stop_ns"]==stop
            assert bg["sha256"]=="2b07811057df887086f06a67edc6ebf911de8b6741156e7a2eb1416a4b8b1b2e" and bg["wrong"]==0
            a,b=m["bg_initial"]["data"],m["bg_final"]["data"]
            assert identity(a)==identity(b) and a["pod"]["uid"]==w["bg_spec"]["uid"]
            assert a["sample"]["quotas"][:2]==["50000 100000"]*2 and effective(a["sample"])==effective(b["sample"])==.5
            bg_ids.append(a["pod"]["uid"])
            alloc=r["allocation"];ad=r["admitted"];fg_ids.append(alloc["pod_uid"])
            assert ad["pod_uid"]==alloc["pod_uid"] and ad["resources"]=={"requests":{"cpu":"1","memory":"64Mi"},"limits":{"memory":"256Mi"}}
            watch=read(path/"events.json");assert not watch["errors"]
            ev=watch["events"]
            pod=next(e for e in ev if e["uid"]==alloc["pod_uid"]);box=next(e for e in ev if e["uid"]==alloc["box_uid"])
            assert pod["owner_uid"]==alloc["box_uid"] and box["owner_uid"]==alloc["claim_uid"]
            assert next(e["ns"] for e in ev if e["uid"]==alloc["pod_uid"] and e["ready"])==alloc["pod_ready_seen_ns"]
            assert len(ctl["guards"])==len(r["tools"])==2 and all(effective(g["data"])==.5 for g in ctl["guards"])
            assert all(g["host_done_ns"]<=t["end_ns"] and t["pod_uid"]==alloc["pod_uid"] for g,t in zip(ctl["guards"],r["tools"]))
            assert all(c["payload"]["cache_prompt"] is False and c["payload"]["seed"]==12 for c in r["calls"])
            assert len(ctl["switches"])==(6 if arm=="D" else 0)
            for j,s in enumerate(ctl["switches"]):
                assert s["data"]["response"]["uid"]==a["pod"]["uid"] and s["data"]["response"]["container_id"]==a["pod"]["container_id"]
                switches.append(dict(pair=idx,arm=arm,scope="after_verifier" if j==5 else "in_task",**step(s)))
            calls=[(c["start_ns"]+offset,c["end_ns"]+offset) for c in r["calls"]]
            answer=r["target_ns"]+offset,r["end_ns"]+offset
            kernel=r["tools"][1]["value"];assert kernel["transactions"]==1_500_003
            sql=[(kernel["guest_start_ns"],kernel["guest_end_ns"])]
            toggles=ctl["switches"]
            wide_intervals=[]
            for wide,low in zip(toggles[::2],toggles[1::2]):
                assert wide["command"]=="3" and low["command"]=="500m"
                wide_intervals.append((wide["data"]["first_effective"]["guest_ns"],low["data"]["first_effective"]["guest_ns"]))
            inside=[(t["value"]["guest_start_ns"],t["value"]["guest_end_ns"]) for t in r["tools"]]
            def overlap(intervals):
                return sum(max(0,min(b,y)-max(a,x))/NS for a,b in wide_intervals for x,y in intervals)
            wide_model=overlap(calls);assert (wide_model>0)==(arm=="D") and overlap(inside)==0
            rate=bg_rate(bg,gate,stop,[(gate,stop)])[0];assert abs(rate*18-sum(bg["bins"][20:]))<1e-6
            rate_req,req_bins=bg_rate(bg,gate,stop,[answer]);rate_model,mod_bins=bg_rate(bg,gate,stop,calls)
            rate_sql,sql_bins=bg_rate(bg,gate,stop,sql)
            waits=[sec(t["protect_begin_ns"],t["protected_ns"]) for t in ctl["phases"] if "protected_ns" in t]
            wait_windows=[(t["protect_begin_ns"]+offset,t["protected_ns"]+offset) for t in ctl["phases"] if "protected_ns" in t]
            wait_rate,wait_bins=bg_rate(bg,gate,stop,wait_windows)
            post_rate,post_bins=bg_rate(bg,gate,stop,[(answer[1],stop)])
            assert len(waits)==2 and (r["correct_ns"] is not None)==v["pass_all"]
            ontime=not r["deadline_missed"]
            row=dict(pair=idx,arm=arm,variant=variant,order=oid,fg_uid=alloc["pod_uid"],bg_uid=a["pod"]["uid"],
                     correct=v["pass_all"] and ontime,route_ok=v["dependent_sequence"] and v["model_execution_match"],
                     late=not ontime,error=bool(r.get("error")),bg_wrong=bg["wrong"],model_calls=len(r["calls"]),
                     e2e_correct_s=sec(r["target_ns"],r["correct_ns"]) if v["pass_all"] and ontime else None,
                     terminal_s=sec(r["target_ns"],r["end_ns"]),receipt_s=kernel["read_parse_ns"]/NS,
                     model_http_s=sum(sec(lo,hi) for lo,hi in calls),pod_ready_s=sec(alloc["submit_ns"],alloc["pod_ready_seen_ns"]),
                     exec_s=sum(sec(t["start_ns"],t["end_ns"]) for t in r["tools"]),protect_wait_s=sum(waits),
                     effective_wide_during_model_s=wide_model,effective_wide_inside_tool_s=overlap(inside),
                     last_wide_minus_verifier_s=sec(answer[1],wide_intervals[-1][0]) if wide_intervals else None,
                     bg_wait_chunks_s=wait_rate,bg_post_verifier_chunks_s=post_rate,wait_full_bin_s=wait_bins,post_full_bin_s=post_bins,
                     return_to_500_after_verifier_s=sec(*ctl["restore"]),bg_chunks=sum(bg["bins"][20:]),bg_chunks_s=rate,
                     bg_request_chunks_s=rate_req,bg_model_chunks_s=rate_model,bg_sql_chunks_s=rate_sql,
                     request_full_bin_s=req_bins,model_full_bin_s=mod_bins,sql_full_bin_s=sql_bins,
                     arrivals_skew_ms=(r["start_ns"]-r["target_ns"])/1e6,finish_in_window=answer[1]<stop)
            by[arm]=row;allrows.append(row)
        pairs.append(dict(pair=idx,variant=variant,order=oid,**{k:by["D"][k]-by["F"][k] if by["D"][k] is not None and by["F"][k] is not None else None for k in
                    ("e2e_correct_s","terminal_s","receipt_s","model_http_s","pod_ready_s","protect_wait_s","bg_chunks_s","bg_model_chunks_s","bg_sql_chunks_s")}))
    assert len(set(fg_ids))==len(set(bg_ids))==len(allrows)==12
    table(out/"requests.csv",allrows);table(out/"switches.csv",switches);table(out/"paired.csv",pairs);save(out/"verification.json",checks)
    fields=("e2e_correct_s","terminal_s","receipt_s","model_http_s","pod_ready_s","exec_s","protect_wait_s","bg_chunks_s",
            "bg_request_chunks_s","bg_model_chunks_s","bg_sql_chunks_s","return_to_500_after_verifier_s","effective_wide_during_model_s",
            "last_wide_minus_verifier_s","bg_wait_chunks_s","bg_post_verifier_chunks_s")
    summary={}
    for arm in "FD":
        rr=[r for r in allrows if r["arm"]==arm]
        summary[arm]=dict(median=median_map(rr,fields),requests=len(rr),correct=sum(r["correct"] for r in rr),route_ok=sum(r["route_ok"] for r in rr),
                          late=sum(r["late"] for r in rr),errors=sum(r["error"] for r in rr),chunks=sum(r["bg_chunks"] for r in rr),
                          bg_wrong=sum(r["bg_wrong"] for r in rr),all_finish_in_window=all(r["finish_in_window"] for r in rr))
    summary["paired_dynamic_minus_fixed"]=median_map(pairs,tuple(k for k in pairs[0] if k not in ("pair","variant","order")))
    summary["resize"]={}
    for goal in ("3","500m"):
        ss=[s for s in switches if s["target"]==goal]
        summary["resize"][goal]={"n":len(ss),"median":median_map(ss,("kubectl_ack_s","effective_s","host_wait_s","bracket_ms")),
                                 "max_effective_s":max(s["effective_s"] for s in ss),"preflight_median_effective_s":med([s for s in ps if s["target"]==goal],"effective_s")}
    save(out/"summary.json",summary);print(summary)
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("pre",type=Path);p.add_argument("study",type=Path);p.add_argument("out",type=Path)
    args=p.parse_args();main(args.pre,args.study,args.out)
