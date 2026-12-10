"""Plot raw block-level results and pooled request medians; run after analyse.py."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median
import tempfile

import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager
from matplotlib import pyplot as plt
from matplotlib.ticker import MaxNLocator
from fontTools.ttLib import TTFont

ARMS="ABCD"
COLORS=["#526a80","#a64b2a","#37747a","#343e83"]

def load_csv(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))

def use_font(tmp):
    base=Path("/usr/share/fonts/opentype/noto")
    for style in ("Regular","Bold"):
        source=base/f"NotoSansCJK-{style}.ttc"
        if source.exists():
            # Noto's TTC contains JP, KR, SC, TC and HK. Select the Traditional Chinese face.
            f=TTFont(source,fontNumber=3)
            dest=Path(tmp)/f"tc-{style}.otf"
            f.save(dest);f.close();font_manager.fontManager.addfont(str(dest))
    plt.rcParams.update({"font.family":["Noto Sans CJK TC","sans-serif"],"axes.unicode_minus":False,
                         "font.size":11,"axes.spines.top":False,"axes.spines.right":False})

def main(derived,out):
    req=[r for r in load_csv(derived/"requests.csv") if r["workload"]=="ledger"]
    trials=[r for r in load_csv(derived/"trials.csv") if r["workload"]=="ledger"]
    source=json.loads((derived/"summary.json").read_text())["ledger"]
    block_count=len({r["block"] for r in trials})
    trial_size=int(trials[0]["n"])
    seconds=int(trials[0]["window_s"])
    fig,axes=plt.subplots(1,3,figsize=(13,6.8),dpi=160)
    fig.subplots_adjust(left=.066,right=.983,top=.73,bottom=.25,wspace=.28)
    fig.text(.066,.91,"同一批採購單，四種 CPU 資源設定",size=24,weight="bold",color="#142634")
    fig.text(.066,.846,f"單節點 K3s · 3 vCPU · 本機 Qwen2.5-3B · 每組 {block_count} 個配對區塊，每區塊 {trial_size} 題",size=13,color="#334b57")
    panels=[("receipt_s","收貨工具執行","秒",False),("e2e_correct_s","抵達到正確答案","秒",False),
            ("bg_chunks_per_s","背景核對吞吐量","4 MiB 區塊／秒",True)]
    for ax,(k,title,unit,is_bg) in zip(axes,panels):
        allvals=[]
        series=[]
        ax.set_title(title,loc="left",weight="bold",fontsize=15,pad=10,color="#142634")
        for idx,a in enumerate(ARMS):
            arm_rows=[r for r in (trials if is_bg else req) if r["arm"]==a and r[k]!=""]
            if not arm_rows:
                series.append((idx,None,[]));continue
            blocks=sorted({int(r["block"]) for r in arm_rows})
            points=[median(float(r[k]) for r in arm_rows if int(r["block"])==b) for b in blocks]
            center=median(float(r[k]) for r in arm_rows)
            assert abs(center-source[a]["trial_median" if is_bg else "median"][k])<1e-6
            allvals.extend(points+[center]);series.append((idx,center,points))
        top=max(allvals)*1.19
        for idx,center,points in series:
            if center is None:
                ax.text(idx,top*.09,"無背景",ha="center",fontsize=10,color="#637581")
                continue
            n=len(points)
            for j,y in enumerate(points):
                delta=.36*((j+.5)/n-.5)
                ax.plot(idx+delta,y,marker="o",ms=5,mfc="white",mec=COLORS[idx],alpha=.75,ls="none")
            ax.plot([idx-.23,idx+.23],[center,center],color=COLORS[idx],lw=3.4,solid_capstyle="round")
            label=f"{center:,.0f}" if is_bg else f"{center:.2f}"
            ax.text(idx,max(points+[center])+top*.026,label,ha="center",va="bottom",size=12,color=COLORS[idx],weight="bold")
        ax.set(xlim=(-.5,3.5),ylim=(0,top),ylabel=unit,xticks=range(4),xticklabels=list(ARMS))
        ax.yaxis.set_major_locator(MaxNLocator(nbins=5,min_n_ticks=3))
        ax.grid(axis="y",color="#dce3e7",lw=.8);ax.set_axisbelow(True)
        for s in ("left","bottom"):ax.spines[s].set_color("#a5b2ba")
        ax.tick_params(length=0,pad=6,labelcolor="#334b57")
    fig.text(.066,.148,"A  前景獨跑         B  加入背景         C  提高前景 request 至 1 核         D  沿用 C，背景 limit 設為 0.5 核",size=12,color="#172d3a")
    counts="、".join(f'{a} {source[a]["correct"]}/{source[a]["n"]}' for a in ARMS)
    fig.text(.066,.09,"空心點為各區塊中位數，粗線為全組中位數。正確答案欄只計通過七欄與工具驗證的題目。",size=10,color="#4d646e")
    fig.text(.066,.048,"各組通過數為 "+counts+f"。背景計固定 {seconds} 秒內驗證通過的完整區塊。",size=10,color="#4d646e")
    fig.savefig(out,facecolor="white")
    plt.close(fig)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("derived",type=Path);p.add_argument("out",type=Path)
    args=p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        use_font(tmp);main(args.derived,args.out)
