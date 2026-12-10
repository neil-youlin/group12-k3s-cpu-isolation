import bisect,csv,json,statistics,sys
from pathlib import Path
base,out=map(Path,sys.argv[1:3]);out.mkdir(exist_ok=True)
verify_src=Path(sys.argv[3]);sys.path.insert(0,str(verify_src));from verify import truth
def bracket(xs,start,stop):
 times=[s[0] for s in xs]; i=bisect.bisect_right(times,start)-1;j=bisect.bisect_left(times,stop)
 if i<0 or j==len(xs) or i>=j:return None
 return xs[i],xs[j]
def med(x):return statistics.median(x) if x else None
def extracts(t,m):
 v=m['vm_trace']; b=m['clock_sync']; a=m['clock_sync_after'];g0,g1=t['guest_start_ns'],t['guest_end_ns']
 margin=max(b['rtt_ns'],a['rtt_ns'])/2
 h0=g0-max(b['offset_ns'],a['offset_ns'])-margin;h1=g1-min(b['offset_ns'],a['offset_ns'])+margin
 hp=bracket(v['host_schedstat'],h0,h1);gp=bracket(v['guest_steal_ticks'],g0,g1)
 x={'trace_error':'; '.join(v['trace_errors']),'query_wall_ms':(g1-g0)/1e6,'foreground_process_cpu_ms':t['process_cpu_ns']/1e6,'clock_guard_ms':(abs(b['offset_ns']-a['offset_ns'])+2*margin)/1e6}
 if hp:
  a,b=hp;x['host_extra_bracket_ms']=((h0-a[0])+(b[0]-h1))/1e6
  x['host_vcpu_wait_ms']=sum(b[1][k][1]-a[1][k][1] for k in a[1])/1e6
  x['host_vcpu_cpu_ms']=sum(b[1][k][0]-a[1][k][0] for k in a[1])/1e6
 if gp:
  a,b=gp;x['guest_extra_bracket_ms']=((g0-a[0])+(b[0]-g1))/1e6
  x['guest_full_vm_steal_ticks']=sum(b[1][k]-a[1][k] for k in a[1])
 return x
rows=[]
for folder in sorted(base.glob('ledger-*')):
 if not folder.is_dir() or not (folder/'vm-trace.json').exists():continue
 _,block,arm=folder.name.split('-'); trace=json.loads((folder/'vm-trace.json').read_text())
 for f in sorted(folder.glob('PO-*.json')):
  j=json.loads(f.read_text()); o={'block':int(block),'arm':arm,'variant':j['variant'],'order':j['order'],'model_correct':j['verifier']['pass_all'],'ready_model_total_ms':(j['end_ns']-j['start_ns'])/1e6}
  g=truth(j['variant'])
  desired='read_'+g[0][j['order']]['desk']+'_receipts'
  ts=[t for t in j['tools'] if t['name']==desired and t.get('value',{}).get('rows')==g[1][desired]]
  o['expected_sql_exact']=len(ts)==1
  if len(ts)==1:o.update(extracts(ts[0]['value'],trace))
  rows.append(o)
if not rows:raise SystemExit('No verified trial directories')
fields=list(dict.fromkeys(k for row in rows for k in row))
with (out/'exp1-normal-bc.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
pairs={}
for r in rows:pairs.setdefault((r['block'],r['variant'],r['order']),{})[r['arm']]=r
def paired(k, require_correct=False):
 ds=[]
 for p in pairs.values():
  if set(p)!={'B','C'} or any(k not in r or (require_correct and not r['model_correct']) for r in p.values()):continue
  ds.append(p['C'][k]-p['B'][k])
 return dict(n=len(ds),median_C_minus_B=med(ds),C_higher=sum(z>0 for z in ds),C_lower=sum(z<0 for z in ds))
columns=('query_wall_ms','foreground_process_cpu_ms','guest_full_vm_steal_ticks','host_vcpu_cpu_ms','host_vcpu_wait_ms')
summary={'model':{arm:{'scored':sum(r['arm']==arm for r in rows),'correct':sum(r['arm']==arm and r['model_correct'] for r in rows),'exact_expected_sql':sum(r['arm']==arm and r['expected_sql_exact'] for r in rows)} for arm in ('B','C')},
 'paired_sql_metrics_only_same_exact_tool':{k:paired(k) for k in columns},
 'paired_end_to_end_only_jointly_correct':paired('ready_model_total_ms',True),
 'max_bound_ms':{k:max((r[k] for r in rows if k in r),default=None) for k in ('clock_guard_ms','host_extra_bracket_ms','guest_extra_bracket_ms')}}
(out/'exp1-normal-bc-summary.json').write_text(json.dumps(summary,indent=2)+'\n');print(json.dumps(summary,indent=2))
