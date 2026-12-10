"""Display a verified trace from each arm of a saved live run. Performs no inference."""
import argparse
import json
from pathlib import Path
from analyse import read, request_row, trial_row

def show(root):
    work="ledger"
    print("讀回已保存的模型回應、Pod 事件和 cgroup 計數，重新驗證。")
    for arm in "ABCD":
        d=root/f"{work}-01-{arm}"
        meta=read(d/"trial.json")
        trace=read(d/"events.json")
        records=[read(d/(order+".json")) for order in meta["entry"]["orders"]]
        rows=[request_row(r,meta,i,trace["events"]) for i,r in enumerate(records)]
        trial=trial_row(meta,rows,records)
        r=next(x for x in records if x["order"]=="PO-104")
        row=next(x for x in rows if x["order"]=="PO-104")
        if arm=="A":
            print("版次",r["variant"],r["order"],"模型依序選擇"," → ".join(r["verifier"]["decisions"]))
            print("模型回覆",json.dumps(r["verifier"]["returned"],ensure_ascii=False))
            print("獨立答案",json.dumps(r["verifier"]["expected"],ensure_ascii=False))
        duration=f'{row["e2e_correct_s"]:.2f} s' if row["correct"] else "未通過"
        bg=(f'{trial["bg_chunks_per_s"]:.1f} 個 4 MiB 區塊/s，'
            f'配額 {trial["bg_pod_quota"]}，節流 {trial["bg_pod_throttles"]} 次') if arm!="A" else "無背景工作"
        print(f'{arm}  前景權重 Pod/容器 {row["fg_pod_weight"]}/{row["fg_weight"]}  '
              f'收貨 SQL {row["receipt_s"]:.3f} s  驗證完成 {duration}  {bg}')

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("root",type=Path)
    show(p.parse_args().root)
