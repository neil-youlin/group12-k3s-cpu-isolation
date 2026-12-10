"""Original single-window threshold as sensitivity; no state-readback gate."""
import bisect,json,statistics as S,sys
from collections import defaultdict
from pathlib import Path
src=Path(sys.argv[1]);out=Path(sys.argv[2]);g=defaultdict(list)
for p in src.glob('actuation-*.json'):
 d=json.loads(p.read_text()); t=d['t0_ns']; end=d['measure_stop_ns']; xs=d['samples']; ts=[x[0] for x in xs]
 l=0.05 if d['arm']=='L4' else 0.55
 def find(a,b,col):
  for i in range(bisect.bisect_left(ts,a),bisect.bisect_right(ts,b-50_000_000)):
   j=bisect.bisect_left(ts,ts[i]+50_000_000)
   if j<len(ts) and ts[j]<=b and (xs[j][col]-xs[i][col])/(ts[j]-ts[i])<=l:return (ts[i]-t)/1e6
 before=find(t-1_200_000_000,t,1); after=find(t,end,1); scope=find(t,end,2 if d['arm']=='L3' else 1)
 side=d.get('side_effects_after')
 novel=None
 if side:
  novel=sorted(set(side['kernel_warning_tail'].splitlines())-set(d['side_effects_before']['kernel_warning_tail'].splitlines()))
 g[d['arm']].append(dict(block=d['trial'],pre_vcpu_cross_ms=before,post_vcpu_cross_ms=after,post_scope_cross_ms=scope,clock_delta_ms=d.get('guest_monotonic_vs_host_midpoint_ns',0)/1e6 if side else None,new_warning_lines=len(novel) if novel is not None else None))
ss={}
for a,rs in g.items():
 def med(k):
  vals=[x[k] for x in rs if x[k] is not None]
  return S.median(vals) if vals else None
 ss[a]=dict(n=len(rs),pre_count=sum(x['pre_vcpu_cross_ms'] is not None for x in rs),post_count=sum(x['post_vcpu_cross_ms'] is not None for x in rs),post_vcpu_first50_median_ms=med('post_vcpu_cross_ms'),post_scope_first50_median_ms=med('post_scope_cross_ms'),clock_delta_median_ms=med('clock_delta_ms'),new_warning_lines_total=sum(x['new_warning_lines'] or 0 for x in rs))
out.write_text(json.dumps(dict(summary=ss,rows=g),indent=2)+'\n')
print(json.dumps(ss))
