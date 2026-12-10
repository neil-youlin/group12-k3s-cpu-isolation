"""Offline reconstruction from real model responses, cgroup snapshots, counters and API watches."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from statistics import median
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"agent-diagnostic"))
from verify import check,truth
NS=10**9

def read(p):
    return json.loads(p.read_text())
def save(p,x):
    p.write_text(json.dumps(x,ensure_ascii=False,indent=2)+"\n")
def table(path,rows):
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
def med(rows,key):
    x=[r[key] for r in rows if r[key] is not None]
    return median(x) if x else None
def dt(a,b):
    return (b-a)/NS
def diff(before,after,key):
    return after["stat"][key]-before["stat"][key]
def bg_rate(bg,gate,end,intervals):
    if not bg: return None,0
    # Retain only whole 50 ms completion bins inside the chosen phase(s); no interpolation.
    base=bg["start_ns"];width=bg["bin_ns"]
    bins=set()
    for a,b in intervals:
        a=max(a,gate);b=min(b,end)
        if b>a:
            bins.update(range((a-base+width-1)//width,(b-base)//width))
    if not bins:return None,0
    return sum(bg["bins"][k] for k in bins)/(len(bins)*width/NS),len(bins)*width/NS
def brief_cg(x):
    return (x["weight"],x["max"])

def request_row(r,meta,idx,watch):
    arm,work,block,v=meta["arm"],meta["entry"]["workload"],meta["entry"]["block"],meta["entry"]["variant"]
    verdict=check(r)
    assert verdict==r["verifier"] and bool(r["correct_ns"])==verdict["pass_all"]
    assert r["order"]==meta["entry"]["orders"][idx] and r["variant"]==v
    gate=meta["window"]["planned_host_gate"];target=gate+meta["slots_s"][idx]*NS
    assert target==r["target_ns"] and target<=meta["gates"][idx]<=r["start_ns"]
    assert (r["end_ns"]>target+meta["deadline_s"]*NS)==r["deadline_missed"]
    for c in r["calls"]:
        assert c["payload"]["model"]=="group12" and c["payload"]["cache_prompt"] is False and c["payload"]["seed"]==12
        assert c["start_ns"]<c["end_ns"]
    a=r["allocation"]
    if a.get("pod_uid"):
        ad=r["admitted"]
        assert ad["qos"]=="Burstable" and ad["resources"]["limits"]=={"memory":"256Mi"} and not ad["restarts"]
        assert ad["resources"]["requests"]=={"cpu":"250m" if arm in "AB" else "1","memory":"64Mi"}
        pod=[e for e in watch if e["uid"]==a["pod_uid"]];box=[e for e in watch if e["uid"]==a["box_uid"]]
        claim=[e for e in watch if e["uid"]==a["claim_uid"]]
        assert claim[0]["event"]==box[0]["event"]==pod[0]["event"]=="ADDED"
        assert pod[0]["owner_uid"]==box[0]["uid"] and box[0]["owner_uid"]==claim[0]["uid"]
        assert next(e["ns"] for e in pod if e["node"])==a["bound_seen_ns"]
        assert next(e["ns"] for e in pod if e["ready"])==a["pod_ready_seen_ns"]
        assert next(e["ns"] for e in claim if e["ready"] and e["bound"])==a["claim_ready_seen_ns"]
        container=ad["tree"]["children"]["cri-containerd-"+ad["container_id"]+".scope"]
        assert all(t["pod_uid"]==a["pod_uid"] for t in r["tools"])
        assert container["cpus_effective"]==ad["tree"]["pod"]["cpus_effective"]=="0-2"
        assert container["max"]==ad["tree"]["pod"]["max"]=="max 100000"
    else:
        ad=container=None
    deleted=next((event["ns"] for event in watch if event["event"]=="DELETED" and event["uid"]==a.get("pod_uid")),None)
    tools=[t for t in r["tools"] if "value" in t]
    desk=[t for t in tools if t["name"]!="read_dispatch"]
    txns=sum(t["value"]["transactions"] or 0 for t in tools)
    gold=truth(v)[1]
    for t in tools:
        value=t["value"]
        assert value["rows"]==gold[t["name"]] and value["read_parse_ns"]==value["guest_end_ns"]-value["guest_start_ns"]
        assert brief_cg(value["before"])==brief_cg(value["after"])==brief_cg(container)
        assert value["before"]["memory_max"]==str(256*2**20)
        if work=="ledger" and t in desk: assert value["transactions"]==1_500_003
        else: assert value["transactions"] is None
    def stage(k,l):
        return dt(a[k],a[l]) if k in a and l in a else None
    error=r.get("error","")
    return dict(workload=work,block=block,arm=arm,variant=v,order=r["order"],uid=a.get("pod_uid"),
                correct=verdict["pass_all"] and not r["deadline_missed"],seven_fields=verdict["answer_exact"],
                route_ok=verdict["dependent_sequence"] and verdict["model_execution_match"],
                deadline_missed=r["deadline_missed"],transport_timeout="timeout" in error.lower() or "timed out" in error.lower(),
                task_error=bool(error),error=error,action_sequence="|".join(verdict["decisions"]),
                target_ns=target,start_ns=r["start_ns"],end_ns=r["end_ns"],dispatch_skew_ms=(r["start_ns"]-target)/1e6,
                e2e_correct_s=dt(target,r["correct_ns"]) if r["correct_ns"] and not r["deadline_missed"] else None,
                terminal_s=dt(target,r["end_ns"]),model_http_s=sum(dt(c["start_ns"],c["end_ns"]) for c in r["calls"]),
                model_calls=len(r["calls"]),claim_acquire_s=stage("submit_ns","acquired_ns"),
                pod_deleted_seen_ns=deleted,
                submit_to_pod_ready_s=stage("submit_ns","pod_ready_seen_ns"),
                bound_on_first_observation=a.get("bound_at_first"),node=a.get("node"),
                pod_seen_to_node_s=stage("pod_seen_ns","bound_seen_ns") if not a.get("bound_at_first") else None,
                node_to_ready_s=stage("bound_seen_ns","pod_ready_seen_ns"),tools=len(tools),
                exec_roundtrip_s=sum(dt(t["start_ns"],t["end_ns"]) for t in r["tools"]),
                inside_tools_s=sum(t["value"]["read_parse_ns"] for t in tools)/NS,
                receipt_s=sum(t["value"]["read_parse_ns"] for t in desk)/NS,
                receipt_process_cpu_s=sum(t["value"]["process_cpu_ns"] for t in desk)/NS,
                receipt_mean_cores=(sum(t["value"]["process_cpu_ns"] for t in desk)/sum(t["value"]["read_parse_ns"] for t in desk)) if desk else None,
                ledger_transactions=txns,fg_weight=None if not container else container["weight"],
                fg_quota=None if not container else container["max"],fg_pod_weight=None if not ad else ad["tree"]["pod"]["weight"],
                fg_pod_quota=None if not ad else ad["tree"]["pod"]["max"],
                foreground_oom_kills=None if not ad else ad["tree"]["pod"]["memory_events"]["oom_kill"],
                fg_throttle_events=sum(diff(t["value"]["before"],t["value"]["after"],"nr_throttled") for t in tools),
                actual_end_within_window=r["end_ns"]<=gate+meta["window"]["seconds"]*NS)

def trial_row(meta,rows,raws):
    w=meta["window"];bg=w["background"];arm=meta["arm"]
    gate=w["guest_gate"];end=w["guest_end"];seconds=w["seconds"]
    start=w["meter"]["start"];stop=w["meter"]["end"];elapsed=dt(start["guest_ns"],stop["guest_ns"])
    assert abs(elapsed-seconds)<.2
    assert all(meta["before"][k]==meta["after"][k]==0 for k in ("pods","sandboxes","claims"))
    assert len(meta["gates"])==len(rows)
    ticks=[b-a for a,b in zip(start["guest_cpu_ticks"],stop["guest_cpu_ticks"])]
    diffclock=(w["clock_after"]["offset_ns"]-w["clock_before"]["offset_ns"])/1e6
    offset=w["clock_before"]["offset_ns"]
    kernel_windows=[(t["value"]["guest_start_ns"],t["value"]["guest_end_ns"]) for r in raws for t in r["tools"]
            if "value" in t and t["name"]!="read_dispatch"]
    model_windows=[(c["start_ns"]+offset,c["end_ns"]+offset) for r in raws for c in r["calls"]]
    model_rate,model_span=bg_rate(bg,gate,end,model_windows)
    kernel_rate,kernel_span=bg_rate(bg,gate,end,kernel_windows)
    fixed_rate,_=bg_rate(bg,gate,end,[(gate,end)])
    if bg:
        assert bg["start_ns"]==gate-NS and bg["stop_ns"]==end and bg["bin_ns"]==50_000_000
        assert bg["workers"]==3 and bg["wrong"]==0 and bg["chunk_bytes"]==4*2**20
        assert bg["sha256"]=="2b07811057df887086f06a67edc6ebf911de8b6741156e7a2eb1416a4b8b1b2e"
        assert abs(fixed_rate*seconds-sum(bg["bins"][20:]))<.00001
        a,b=start["cgroup"]["pod"],stop["cgroup"]["pod"]
        cid="cri-containerd-"+w["bg_spec"]["container_id"]+".scope"
        ca,cb=start["cgroup"]["children"][cid],stop["cgroup"]["children"][cid]
        assert brief_cg(a)==brief_cg(b) and brief_cg(ca)==brief_cg(cb)==brief_cg(bg["before"])==brief_cg(bg["after"])
        quota="50000 100000" if arm=="D" else "max 100000"
        assert a["max"]==ca["max"]==quota and ca["memory_max"]==str(256*2**20)
        spec=w["bg_spec"]
        limits={"memory":"256Mi",**({"cpu":"500m"} if arm=="D" else {})}
        assert spec["qos"]=="Burstable" and spec["resources"]=={"requests":{"cpu":"250m","memory":"64Mi"},"limits":limits}
        assert a["cpus_effective"]==ca["cpus_effective"]=="0-2"
    else:
        assert arm=="A" and not w["bg_spec"]
        a=b=ca=cb=None
    deletion_gaps=[dt(r["pod_deleted_seen_ns"],nxt["target_ns"]) for r,nxt in zip(rows,rows[1:]) if r["pod_deleted_seen_ns"] is not None]
    for index,row in enumerate(rows):
        prior=rows[:index]
        row["previous_pods_not_observed_deleted"]=sum(r["pod_deleted_seen_ns"] is None or r["pod_deleted_seen_ns"]>row["target_ns"] for r in prior)
        row["prior_foreground_tasks_unfinished"]=sum(r["end_ns"]>row["target_ns"] for r in prior)
    return dict(workload=meta["entry"]["workload"],block=meta["entry"]["block"],arm=arm,variant=meta["entry"]["variant"],
                n=len(rows),correct=sum(r["correct"] for r in rows),window_s=seconds,guest_meter_window_s=elapsed,
                prior_pod_deletions_seen=len(deletion_gaps),min_deleted_to_next_arrival_s=min(deletion_gaps,default=None),
                arrivals_with_prior_pod=sum(r["previous_pods_not_observed_deleted"]>0 for r in rows),
                arrivals_with_previous_task_running=sum(r["prior_foreground_tasks_unfinished"]>0 for r in rows),
                guest_idle_pct=100*ticks[3]/sum(ticks),guest_iowait_pct=100*ticks[4]/sum(ticks),
                clock_drift_ms=diffclock,max_clock_rtt_ms=max(w["clock_after"]["rtt_ns"],w["clock_before"]["rtt_ns"])/1e6,
                max_dispatch_skew_ms=max(r["dispatch_skew_ms"] for r in rows),all_end_within_window=all(r["actual_end_within_window"] for r in rows),
                bg_verified_chunks=sum(bg["bins"][20:]) if bg else 0,bg_wrong_chunks=bg["wrong"] if bg else None,
                bg_chunks_per_s=fixed_rate,bg_chunks_per_s_during_model=model_rate,model_whole_bin_s=model_span,
                bg_chunks_per_s_during_receipt=kernel_rate,receipt_whole_bin_s=kernel_span,
                bg_pod_weight=a["weight"] if a else None,bg_container_weight=ca["weight"] if ca else None,
                bg_pod_quota=a["max"] if a else None,bg_container_quota=ca["max"] if ca else None,
                bg_pod_cpu_cores=diff(a,b,"usage_usec")/(elapsed*1e6) if a else None,
                bg_pod_throttles=diff(a,b,"nr_throttled") if a else None,bg_pod_periods=diff(a,b,"nr_periods") if a else None,
                bg_pod_throttled_us=diff(a,b,"throttled_usec") if a else None,
                bg_container_throttles=diff(ca,cb,"nr_throttled") if ca else None,
                bg_container_throttled_us=diff(ca,cb,"throttled_usec") if ca else None,
                bg_memory_oom_kills=(b["memory_events"]["oom_kill"]-a["memory_events"]["oom_kill"]) if a else None)

def main(root,out):
    out.mkdir(parents=True,exist_ok=True)
    plan=read(root/"plan.json");env=read(root/"environment.json")
    assert env["run_complete"] and env["namespace_removed"] and env["background_namespace_removed"] and env["api_calls"]==0
    assert env["gpu_ready"]["card"]=="NVIDIA GeForce RTX 2060" and env["model_props"]["total_slots"]==1
    assert all(hashlib.sha256((HERE/f).read_bytes()).hexdigest()==h for f,h in plan["code_sha256"].items())
    sandbox=read(root/"sandbox.json")
    assert sandbox["node"]["kubeletVersion"]=="v1.35.0+k3s1" and sandbox["pool_replicas"]==0
    assert sandbox["controller"]["image"].endswith("agent-sandbox-controller:v1.0.3")
    for v in ("a","b"):
        assert read(root/"warmup"/(v+"-security.json"))=={"AF_INET":"EPERM","AF_INET6":"EPERM","AF_UNIX":"EPERM","uid":1000,"serviceaccount_token":False}
        assert check(read(root/"warmup"/(v+".json")))["pass_all"]
    requests=[];trials=[];checks=[];pairs=[];trial_pairs=[]
    for entry in plan["entries"]:
        for arm in entry["arms"]:
            path=root/f"{entry['workload']}-{entry['block']:02}-{arm}"
            meta=read(path/"trial.json");assert meta["entry"]==entry and meta["arm"]==arm
            w=read(path/"events.json");assert not w["errors"]
            raw=[read(path/(o+".json")) for o in entry["orders"]]
            rows=[request_row(r,meta,i,w["events"]) for i,r in enumerate(raw)]
            requests.extend(rows);trials.append(trial_row(meta,rows,raw))
            checks.extend({"workload":entry["workload"],"block":entry["block"],"arm":arm,"variant":r["variant"],"order":r["order"],**r["verifier"]} for r in raw)
        for left,right in ("AB","BC","CD"):
            block_rows=[t for t in trials if t["workload"]==entry["workload"] and t["block"]==entry["block"]]
            t0,t1=[next(t for t in block_rows if t["arm"]==arm) for arm in (left,right)]
            trial_pairs.append({"workload":entry["workload"],"block":entry["block"],"delta":right+"-"+left,
                          **{k:t1[k]-t0[k] if t0[k] is not None and t1[k] is not None else None for k in (
                              "guest_idle_pct","bg_chunks_per_s","bg_chunks_per_s_during_model","bg_chunks_per_s_during_receipt","bg_pod_throttles")}})
            for oid in entry["orders"]:
                matches=[r for r in requests if r["workload"]==entry["workload"] and r["block"]==entry["block"] and r["order"]==oid]
                a,b=[next(r for r in matches if r["arm"]==m) for m in (left,right)]
                pairs.append({"workload":entry["workload"],"block":entry["block"],"order":oid,"delta":right+"-"+left,
                              **{k:b[k]-a[k] if a[k] is not None and b[k] is not None else None for k in (
                                 "receipt_s","e2e_correct_s","terminal_s","model_http_s","submit_to_pod_ready_s","exec_roundtrip_s")}})
    ids=[r["uid"] for r in requests if r["uid"]];assert len(set(ids))==len(ids)
    table(out/"requests.csv",requests);table(out/"trials.csv",trials);table(out/"paired.csv",pairs)
    table(out/"paired-trials.csv",trial_pairs)
    save(out/"verification.json",checks)
    summary={}
    for work in sorted({r["workload"] for r in requests}):
        summary[work]={}
        for arm in "ABCD":
            rr=[r for r in requests if r["workload"]==work and r["arm"]==arm]
            tt=[r for r in trials if r["workload"]==work and r["arm"]==arm]
            summary[work][arm]={"n":len(rr),"correct":sum(r["correct"] for r in rr),"route_ok":sum(r["route_ok"] for r in rr),
               "late":sum(r["deadline_missed"] for r in rr),"transport_timeout":sum(r["transport_timeout"] for r in rr),
               "task_errors":sum(r["task_error"] for r in rr),"all_within_bg_window":all(t["all_end_within_window"] for t in tt),
               "first_seen_already_bound":sum(r["bound_on_first_observation"] is True for r in rr),
               "model_calls":sum(r["model_calls"] for r in rr),"tool_calls":sum(r["tools"] for r in rr),
               "foreground_oom":sum(r["foreground_oom_kills"] or 0 for r in rr),
               "median":{k:med(rr,k) for k in ("e2e_correct_s","terminal_s","model_http_s","submit_to_pod_ready_s",
                      "claim_acquire_s","pod_seen_to_node_s","node_to_ready_s","inside_tools_s","exec_roundtrip_s","receipt_s","receipt_mean_cores","receipt_process_cpu_s")},
               "trial_median":{k:med(tt,k) for k in ("guest_idle_pct","bg_chunks_per_s","bg_chunks_per_s_during_model",
                      "bg_chunks_per_s_during_receipt","bg_pod_cpu_cores","bg_pod_throttles","bg_pod_periods",
                      "bg_pod_throttled_us","bg_container_throttles")},
               "foreground_weight_quota":sorted({(r["fg_pod_weight"],r["fg_weight"],r["fg_quota"]) for r in rr if r["uid"]}),
               "background_weight_quota":sorted({(t["bg_pod_weight"],t["bg_container_weight"],t["bg_pod_quota"]) for t in tt if t["bg_pod_weight"]}),
               "bg_correct_chunks":sum(t["bg_verified_chunks"] for t in tt),"bg_wrong_chunks":sum(t["bg_wrong_chunks"] or 0 for t in tt),
               "background_oom":sum(t["bg_memory_oom_kills"] or 0 for t in tt),"foreground_throttles_during_tools":sum(r["fg_throttle_events"] for r in rr)}
    save(out/"summary.json",summary)
    print(json.dumps({w:{a:(v["correct"],v["n"],round(v["median"]["receipt_s"],4),v["trial_median"]["bg_chunks_per_s"])
             for a,v in s.items()} for w,s in summary.items()},indent=2))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("root",type=Path);p.add_argument("out",type=Path)
    args=p.parse_args();main(args.root,args.out)
