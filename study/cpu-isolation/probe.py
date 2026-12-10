"""Mechanism probe: real fixed tools on ready SandboxClaims, no model or simulated work."""
import argparse
import json
import statistics
import time
import uuid
from pathlib import Path
from lab import CHECK,FG_ARGV,GuestClock,StudyCluster,StudyWatch,Window,clock,guest_meter,save,until
from verify import truth

def main(out):
    out.mkdir(parents=True,exist_ok=False)
    cl=StudyCluster();gc=None
    rows=[]
    try:
        save(out/"sandbox.json",cl.setup())
        gc=GuestClock()
        for i,arm in enumerate("ABB AAB".replace(" ","")):
            d=out/f"trial-{i+1}-{arm}";d.mkdir()
            cl.empty()
            watch=StudyWatch(cl,d/"events.json","ledger",arm)
            window=Window(cl,gc,arm,10)
            name="probe-"+uuid.uuid4().hex[:10]
            item={"trial":i+1,"arm":arm,"name":name,"allocation":{}}
            try:
                watch.start();watch.acquire(name,"a",item["allocation"])
                pod=item["allocation"]["pod"]
                if i==0: item["security_probe"]=json.loads(cl.k("exec",pod,"--","python","-c",CHECK))
                window.start()
                until(window.gate);item["arrival_ns"]=clock()
                for k,cmd in (("original",("python","-B","/records/read_tool.py","west")),
                              ("ledger",FG_ARGV["read_west_receipts"])):
                    start=clock()
                    val=json.loads(cl.k("exec",pod,"-c","tools","--",*cmd))
                    item[k]={"start_ns":start,"end_ns":clock(),"value":val}
                    assert val["rows"]==truth("a")[1]["read_west_receipts"]
                item["pod_tree"]=guest_meter("uid",item["allocation"]["pod_uid"])
                item["window"]=window.finish()
                print(i+1,arm,"inside original/ledger s",round(item["original"]["value"]["read_parse_ns"]/1e9,6),
                      round(item["ledger"]["value"]["read_parse_ns"]/1e9,3),flush=True)
                rows.append(item)
            finally:
                window.close();cl.release(name);cl.empty();watch.close();save(d/"probe.json",item)
        by={a:statistics.median(x["ledger"]["value"]["read_parse_ns"]/1e9 for x in rows if x["arm"]==a) for a in "AB"}
        light={a:statistics.median(x["original"]["value"]["read_parse_ns"]/1e6 for x in rows if x["arm"]==a) for a in "AB"}
        pairs=[next(r["ledger"]["value"]["read_parse_ns"] for r in rows[j:j+2] if r["arm"]=="B")/
               next(r["ledger"]["value"]["read_parse_ns"] for r in rows[j:j+2] if r["arm"]=="A") for j in (0,2,4)]
        summary={"mode":"direct_fixed_tools_no_model","pairs":pairs,"ledger_median_s":by,"original_median_ms":light,
                 "criterion":"median B/A >= 1.15, at least 2/3 B slower, all exact answers",
                 "competition":statistics.median(pairs)>=1.15 and sum(x>1 for x in pairs)>=2,
                 "correct_tool_results":len(rows)*2}
        save(out/"summary.json",summary);print(json.dumps(summary),flush=True)
    finally:
        if gc: gc.close()
        cl.close()

if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("out",type=Path);main(p.parse_args().out)
