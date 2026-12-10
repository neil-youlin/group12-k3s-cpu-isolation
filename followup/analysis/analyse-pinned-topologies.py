import argparse,bisect,csv,json,statistics
from collections import defaultdict
from pathlib import Path
ap=argparse.ArgumentParser();ap.add_argument('root',type=Path);ap.add_argument('out',type=Path);a=ap.parse_args()
rows=[]
def readset(p):
 for f in sorted(p.glob('*/probe.json')):
  r=json.loads(f.read_text());t=r.get('tool')
  meta={'cell':p.name,'block':r['block'],'arm':r['arm'],'variant':r['variant'],'desk':r['desk'],'exact':r['verified'] if 'verified' in r else False,'force_covered':r.get('forced_alive_at_exec_start') and r.get('forced_alive_at_exec_end') if 'forced' in p.name else None}
  if t and meta['exact']:
   g0,g1=t['guest_start_ns'],t['guest_end_ns'];v=r['vm_trace'];q=v['guest_steal_ticks'];tt=[v[0] for v in q];i=bisect.bisect_right(tt,g0)-1;j=bisect.bisect_left(tt,g1)
   meta.update(sql_ms=t['read_parse_ns']/1e6,fg_cpu_ms=t['process_cpu_ns']/1e6,slowest_shard_cpu_ms=max(t['shard_metrics'],key=lambda z:z['wall_ns'])['thread_cpu_ns']/1e6,guest_ticks=sum(q[j][1][k]-q[i][1][k] for k in q[i][1]) if 0<=i<j<len(q) else None)
  yield meta
for nm in ('exp1-pinned-reference','exp1-pinned-forced'):
 p=a.root/nm
 if p.is_dir():rows+=readset(p)
for p in sorted(a.root.glob('exp3-cell-*-boot-*')):
 if p.is_dir():rows+=readset(p)
if not rows:raise SystemExit('No pinned results yet')
a.out.mkdir(exist_ok=True)
with (a.out/'exp1-exp3-pinned-query-rows.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in rows for k in r)));w.writeheader();w.writerows(rows)
groups=defaultdict(dict)
for r in rows:groups[r['cell']].setdefault((r['block'],r['variant'],r['desk']),{})[r['arm']]=r
def med(x):return statistics.median(x) if x else None
score={}
for cell,buckets in groups.items():
 if cell.startswith('exp3'):
  p=a.root/cell
  assert (p/'pin-start.json').exists() and (p/'pin-end.json').exists(),cell
  start=json.loads((p/'pin-start.json').read_text());end=json.loads((p/'pin-end.json').read_text());assert start==end
  core_count=len({v['host_core_id'] for v in start['vcpus'].values()})
  assert core_count==(3 if cell.split('-')[2].endswith('p') else 2)
 actual_A_B=[(p['A'],p['B']) for p in buckets.values() if 'A' in p and 'B' in p and p['A']['exact'] and p['B']['exact']]
 actual_B_C=[(p['B'],p['C']) for p in buckets.values() if 'B' in p and 'C' in p and p['B']['exact'] and p['C']['exact']]
 score[cell]={'A_B_pairs':len(actual_A_B),'B_C_pairs':len(actual_B_C),'B_minus_A_ms_med':med([b['sql_ms']-a['sql_ms'] for a,b in actual_A_B]),'C_minus_B_ms_med':med([c['sql_ms']-b['sql_ms'] for b,c in actual_B_C]),'C_faster_pairs':sum(c['sql_ms']<b['sql_ms'] for b,c in actual_B_C),'slowest_shard_C_minus_B_cpu_ms':med([c['slowest_shard_cpu_ms']-b['slowest_shard_cpu_ms'] for b,c in actual_B_C]),'guest_steal_C_minus_B_ticks':med([c['guest_ticks']-b['guest_ticks'] for b,c in actual_B_C if c['guest_ticks'] is not None and b['guest_ticks'] is not None]),'pinned_forced_pair_coverage':sum(b['force_covered'] and c['force_covered'] for b,c in actual_B_C) if 'forced' in cell else None}
(a.out/'exp1-exp3-pinned-summary.json').write_text(json.dumps(score,indent=2)+'\n')
print(json.dumps(score,indent=2))
