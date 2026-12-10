"""Read measured paths; do not turn state readback into an effective-rate observation."""
from pathlib import Path
from collections import defaultdict
import bisect,csv,json,statistics,sys
p=Path(sys.argv[1]); out=Path(sys.argv[2]);out.mkdir(exist_ok=True)
rows=[]
def quantile(xs,q):
 xs=sorted(xs);return xs[round((len(xs)-1)*q)] if xs else None
for f in sorted(p.glob('actuation-*.json')):
 j=json.loads(f.read_text())
 xs=j['samples'];times=[a[0] for a in xs]
 cut=j['measure_stop_ns'];t0=j['t0_ns'];read=j['readback_ns']
 if not xs or any(b<=a for a,b in zip(times,times[1:])):raise ValueError(f)
 def rate(a,b,col=1):
  i=bisect.bisect_left(times,a);k=bisect.bisect_left(times,b)
  if k>=len(times) or k<=i: return None
  return (xs[k][col]-xs[i][col])/(times[k]-times[i])
 prev=rate(t0-1_100_000_000,t0-100_000_000)
 column=2 if j['arm']=='L3' else 1
 threshold=.05 if j['arm']=='L4' else .55
 period=100_000_000
 # Verification spans THREE consecutive full-length periods. Period length known,
 # phase alignment is not, so report as full-length blocks, not exact cgroup cycles.
 first=None;after=None
 for start in range(read,cut-3*period,10_000_000):
  v=[rate(start+i*period,start+(i+1)*period,column) for i in range(3)]
  if None not in v and max(v)<=threshold and prev is not None and prev>1:
   first=(start-t0)/1e6;after=(start+3*period-t0)/1e6;break
 stable_vcpu=rate(cut-400_000_000,cut-100_000_000);stable_scope=rate(cut-400_000_000,cut-100_000_000,2)
 rows.append(dict(arm=j['arm'],trial=j['trial'],ack_ms=(j['ack_ns']-t0)/1e6,state_readback_ms=(read-t0)/1e6,
  pre_vcpu_cores=prev,stable_vcpu_cores=stable_vcpu,stable_host_scope_cores=stable_scope,
  threshold_measurement='whole_qemu_cgroup' if column==2 else 'sum_guest_vcpu_runtime',
  threshold_cores=threshold,verified_period_blocks=3,first_confirmed_sustained_start_ms=first,
  confirmation_available_ms=after,unconfirmed=first is None))
if not rows:raise SystemExit('No scored observations')
with (out/'exp2-actuator-rows.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
fields=['ack_ms','state_readback_ms','pre_vcpu_cores','stable_vcpu_cores','stable_host_scope_cores','first_confirmed_sustained_start_ms','confirmation_available_ms']
group=defaultdict(list)
for x in rows:group[x['arm']].append(x)
summary={'warning':'L1/L2 guest-container targets and L3 whole-QEMU scope are not interchangeable. L4 pauses (zero service). Three 100 ms wall blocks, not aligned CFS epochs. Treat unconfirmed as censored.','by_arm':{}}
for arm,rr in sorted(group.items()):
 summary['by_arm'][arm]={'n':len(rr),'censored':sum(x['unconfirmed'] for x in rr)}
 for key in fields:
  v=[x[key] for x in rr if x[key] is not None]
  if v:summary['by_arm'][arm][key]={'n':len(v),'median':statistics.median(v),'min':min(v),'max':max(v)}
(out/'exp2-actuator-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
print(json.dumps(summary,indent=2))
