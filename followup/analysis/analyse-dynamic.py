"""Summarize completed warm-Pod dynamic comparisons with matched correct latencies."""
from pathlib import Path
import csv,json,re,statistics as s, sys
from collections import defaultdict
src=Path(sys.argv[1]);out=Path(sys.argv[2]);out.mkdir(exist_ok=True)
plan=json.loads((src/'dynamic-plan.json').read_text())
rows=[]
for d in sorted(src.glob('q-*-*-*')):
 m=re.fullmatch(r'q-(\d+)-(\d+)-(F|L1|L2|L3)',d.name)
 if not m or not all((d/f).is_file() for f in ('request.json','background.json','control.json')):continue
 rep,case,arm=m.groups()
 r,b,c=[json.loads((d/f).read_text()) for f in ('request.json','background.json','control.json')]
 assert r['id']==d.name and r['end_ns']>=r['start_ns'] and b['wrong']==0
 wall=(r['end_ns']-r['start_ns'])/1e9
 bg=sum(b['bins'])/((b['stop_ns']-b['start_ns'])/1e9)
 rows.append(dict(rep=int(rep),case=int(case),arm=arm,fixture=r['variant'],order=r['order'],correct=r['verifier']['pass_all'],fixed_tool_data=r['verifier']['fixed_tool_data'],wall_s=wall,bg_verified_chunks_per_second=bg,control_steps=len(c)))
def med(xs):return s.median(xs) if xs else None
if not rows:raise SystemExit('no complete rows')
by=defaultdict(dict)
for r in rows:
 m=by[(r['rep'],r['case'])]
 assert r['arm'] not in m
 m[r['arm']]=r
summ=dict(n=len(rows),plan=plan,arms={},paired={},warnings=['Warm foreground Pod; cold allocation latency is excluded','Background rate over actual logged ~19s verified bins, which can extend beyond answer; comparisons use same window','L3 caps whole QEMU, F/L1 target guest container','Accuracy evaluated on every attempt; pair time among jointly correct only'])
for a in plan['arms']:
 rr=[r for r in rows if r['arm']==a]
 summ['arms'][a]=dict(n=len(rr),correct=sum(r['correct'] for r in rr),fixed_tool_data=sum(r['fixed_tool_data'] for r in rr),correct_median_s=med([r['wall_s'] for r in rr if r['correct']]),bg_median_chunks_s=med([r['bg_verified_chunks_per_second'] for r in rr]))
for i,a in enumerate(plan['arms']):
 for ref in plan['arms'][:i]:
  pairs=[(m[ref],m[a]) for m in by.values() if ref in m and a in m]
  times=[v['wall_s']-u['wall_s'] for u,v in pairs if u['correct'] and v['correct']]
  bgr=[v['bg_verified_chunks_per_second']/u['bg_verified_chunks_per_second'] for u,v in pairs if u['bg_verified_chunks_per_second']>0]
  summ['paired'][a+'-'+ref]=dict(matched_n=len(pairs),joint_correct=len(times),case_count=len({(u['rep'],u['case']) for u,v in pairs}),median_latency_delta_s=med(times),faster=sum(x<0 for x in times),median_throughput_ratio=med(bgr))
if (src/'dynamic-complete.json').is_file():
 assert len(rows)==72 and len(by)==24 and all(len(m)==3 for m in by.values())
 summ['complete']=True
else:summ['complete']=False
(out/'exp2-dynamic-summary.json').write_text(json.dumps(summ,ensure_ascii=False,indent=2)+'\n')
with (out/'exp2-dynamic-rows.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
print(json.dumps(summ,ensure_ascii=False,indent=2))
