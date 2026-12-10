"""Run live model tool selection and compare paired serial vs concurrency-three batches."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid

from cluster import ARGV, BASE, CHECK, HERE, Cluster, Watch, now, save
from verify import ACTIONS, action, check
from run_demo import MODELS, RUNTIME_SHA, checked_digest, gpu_snapshot, request, stop

ORDERS = ["PO-104","PO-208","PO-315"]
PLAN = [("a","SC"),("b","CS"),("b","SC"),("a","CS"),
        ("b","SC"),("a","CS"),("a","SC"),("b","CS")]
ROUTE = """You choose the next action to reconcile one purchase order. The caller gives a list of the actual completed tools under COMPLETED.
If COMPLETED is [], request read_dispatch.
If COMPLETED is ["read_dispatch"], match the requested order_id in that tool's rows. Request ONE tool based on the matched desk: west -> read_west_receipts, east -> read_east_receipts, north -> read_north_receipts.
If both read_dispatch and the requested desk tool are in COMPLETED, choose finish. Return JSON with your chosen action."""
FINAL = """Reconcile the requested purchase order using only the observed records. Copy order_id, desk, receipt_ref and expected_units from its manifest row. The desk tool reports already summed received_units for each receipt_ref. Find the ONE receipt_ref matching the manifest and copy its received_units. Compute variance_units as a signed integer: subtract expected_units from received_units. Examples: received 11 and expected 14 gives -3 and SHORT; received 18 and expected 14 gives 4 and OVER; received 14 and expected 14 gives 0 and MATCH. For the actual record, calculate using its two numbers. Return one JSON record."""
def schema(name,props):
    return {"type":"json_schema","json_schema":{"name":name,"strict":True,
            "schema":{"type":"object","properties":props,"required":list(props),"additionalProperties":False}}}
DECISION = schema("decision",{"action":{"type":"string","enum":list(ACTIONS)}})
ANSWER = schema("reconciliation",{"order_id":{"type":"string"},"desk":{"type":"string"},
                "receipt_ref":{"type":"string"},"expected_units":{"type":"integer"},"received_units":{"type":"integer"},
                "variance_units":{"type":"integer"},"status":{"type":"string","enum":["MATCH","SHORT","OVER"]}})

def chat(sock, kind, prompt, row):
    decision = kind=="decision"
    payload = {"model":"group12","temperature":0,"seed":12,"cache_prompt":False,"max_tokens":144,
               "messages":[{"role":"system","content":ROUTE if decision else FINAL},{"role":"user","content":prompt}],
               "response_format":DECISION if decision else ANSWER}
    call = {"kind":kind,"payload":payload,"start_ns":now()}
    row["calls"].append(call)
    try:
        raw = request(sock,"/v1/chat/completions",payload)
    finally:
        call["end_ns"] = now()
    call["response"] = raw
    choice = raw["choices"][0]
    if choice["finish_reason"]!="stop":
        raise ValueError("generation incomplete")
    return choice["message"]["content"]

def execute(sock, cluster, watcher, variant, order, name, start_gate):
    question = f"Reconcile purchase order {order}. Give the manifest identity, expected and received units, signed variance and status."
    row = {"id":name,"variant":variant,"order":order,"question":question,"calls":[],"tools":[],"allocation":{}}
    start_gate.wait()
    row["start_ns"] = now()
    history = question
    try:
        for decision_index in range(5):
            used = [t["name"] for t in row["tools"]]
            route_prompt = history+"\nCOMPLETED: "+json.dumps(used,separators=(",",":"))+"\nNext action?"
            choice = action(chat(sock,"decision",route_prompt,row))
            if choice=="finish":
                chat(sock,"answer",history,row)
                break
            if decision_index==4:
                raise ValueError("tool budget exhausted")
            if not row["allocation"]:
                row["allocation"]["claim"] = name
                watcher.acquire(name,variant,row["allocation"])
            tool = {"name":choice,"pod_uid":row["allocation"]["pod_uid"],"start_ns":now()}
            row["tools"].append(tool)
            try:
                returned = cluster.k("exec",row["allocation"]["pod"],"-c","tools","--",*ARGV[choice])
            finally:
                tool["end_ns"] = now()
            tool["value"] = json.loads(returned)
            history += "\nObserved "+choice+" = "+json.dumps(tool["value"]["rows"],separators=(",",":"))
    except Exception:
        row["error"] = traceback.format_exc()
    row["answer_received_ns"] = now()
    row["verifier"] = check(row)
    row["end_ns"] = now()
    row["correct_ns"] = row["end_ns"] if row["verifier"]["pass_all"] else None
    return row

def cleanup(cluster,rows):
    start = now()
    names = [row["allocation"]["claim"] for row in rows if row["allocation"].get("claim")]
    if names:
        cluster.k("delete","sandboxclaim",*names,"--ignore-not-found","--timeout=40s")
    empty = cluster.empty()
    return {"start_ns":start,"end_ns":now(),"empty":empty}

def batch(sock,cluster,output,label,variant,orders,mode,probe=False):
    directory = output/label
    directory.mkdir()
    batch_record = {"mode":mode,"variant":variant,"orders":orders,"preflight":cluster.empty(),"groups":[]}
    watcher = Watch(cluster,directory/"kube-events.json")
    try:
        watcher.start()
        groups = [orders] if mode=="C" else [[o] for o in orders]
        for index,group in enumerate(groups):
            initial = cluster.empty()
            gate = threading.Event()
            group_record = {"initial":initial}
            batch_record["groups"].append(group_record)
            with ThreadPoolExecutor(max_workers=len(group)) as workers:
                tasks = [workers.submit(execute,sock,cluster,watcher,variant,order,
                         "diag-"+uuid.uuid4().hex[:12],gate) for order in group]
                group_record["gate_ns"] = now()
                gate.set()
                rows = [task.result() for task in tasks]
            for r in rows:
                save(directory/(r["order"]+".json"),r)
                print(label,r["order"],r["verifier"]["decisions"],r["verifier"]["pass_all"],
                      round((r["end_ns"]-r["start_ns"])/1e9,2),flush=True)
            if probe and rows[0]["allocation"].get("pod"):
                group_record["operator_probe_after_score"] = json.loads(cluster.k("exec",rows[0]["allocation"]["pod"],
                       "-c","tools","--","python","-c",CHECK))
            group_record["cleanup"] = cleanup(cluster,rows)
            if watcher.failures:
                raise RuntimeError(str(watcher.failures))
    finally:
        watcher.close()
        save(directory/"batch.json",batch_record)

@contextmanager
def model(directory,info):
    assets = Path((BASE/"active-llm-run").read_text().strip())
    filename,sha = MODELS["3b"]
    weights = assets/filename
    info.update(weights_sha256=checked_digest(weights,sha),
                runtime_archive_sha256=checked_digest(assets/"llama-b12919-bin-ubuntu-vulkan-x64.tar.gz",RUNTIME_SHA),
                server_sha256=hashlib.file_digest((assets/"llama-b12919/llama-server").open("rb"),"sha256").hexdigest(),
                gpu_before=gpu_snapshot(),context=2048,parallel_slots=1,cpu_threads=4,temperature=0,seed=12,
                cache_prompt=False,max_tokens=144)
    with tempfile.TemporaryDirectory(prefix="g12-diag-") as ipc, (directory/"server.log").open("x") as log:
        sock = Path(ipc)/"model.sock"
        args = ["bash",str(BASE/"llm-demo/serve.sh"),str(assets/"llama-b12919"),str(weights),ipc]
        probe = subprocess.check_output([*args,"probe"],stderr=subprocess.STDOUT,text=True,stdin=subprocess.DEVNULL)
        (directory/"gpu-device.txt").write_text(probe)
        if "Vulkan0: NVIDIA GeForce RTX 2060" not in probe:
            raise ValueError("expected RTX 2060")
        proc = subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=log,stderr=log)
        try:
            due = time.monotonic()+90
            while time.monotonic()<due and proc.poll() is None:
                try:
                    if request(sock,"/health").get("status")=="ok":
                        break
                except (OSError,RuntimeError,http.client.HTTPException):
                    pass
                time.sleep(.15)
            else:
                raise RuntimeError("local model did not become ready")
            info.update(gpu_ready=gpu_snapshot(),model_props=request(sock,"/props"),launcher_pid=proc.pid)
            save(directory/"environment.json",info)
            yield sock
        finally:
            stop(proc)
            info.update(launcher_returncode=proc.returncode,gpu_after_stop=gpu_snapshot())

def main():
    p=argparse.ArgumentParser()
    p.add_argument("output",type=Path)
    p.add_argument("--validate-only",action="store_true")
    args=p.parse_args()
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=False)
    plan=[]
    for i,(v,modes) in enumerate(PLAN):
        offset=i%3
        plan.append(dict(block=i+1,variant=v,modes=modes,orders=ORDERS[offset:]+ORDERS[:offset]))
    save(out/"plan.json",{"validate_only":args.validate_only,"blocks":plan,"slot_count":1,"replicas":0,
         "source_hashes":{str(p.relative_to(HERE)):hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(HERE.glob("*.py")) if p.name in ("run.py","read_tool.py","cluster.py","verify.py") }})
    info={"utc":datetime.now(timezone.utc).isoformat(),"clock":"host CLOCK_MONOTONIC ns"}
    cluster=Cluster()
    try:
        save(out/"sandbox.json",cluster.setup())
        with model(out,info) as sock:
            warmups=[("a",ORDERS[:1])] if args.validate_only else [("a",ORDERS),("b",ORDERS)]
            validated = 0
            for v,orders in warmups:
                label="validation-"+v
                batch(sock,cluster,out,label,v,orders,"S",probe=True)
                for o in orders:
                    validated += json.loads((out/label/(o+".json")).read_text())["verifier"]["pass_all"]
            if not validated:
                raise ValueError("no verified multi-step run in single-task warm-up")
            if not args.validate_only:
                for block in plan:
                    for mode in block["modes"]:
                        label=f"block-{block['block']:02}-{mode}"
                        batch(sock,cluster,out,label,block["variant"],block["orders"],mode)
        info["run_complete"]=True
    finally:
        cluster.close()
        info["namespace_removed"]=cluster.created
        save(out/"environment.json",info)

if __name__=="__main__":
    main()
