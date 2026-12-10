import bisect,csv,json,sys
from pathlib import Path
from statistics import median
base=Path(sys.argv[1]);out=Path(sys.argv[2])
files=sorted(base.glob('*/probe.json')); assert len(files)==24
rows=[]
def pick(samples, lo, hi):
 times=[s[0] for s in samples]; i=bisect.bisect_right(times,lo)-1;j=bisect.bisect_left(times,hi)
 if i<0 or j==len(samples) or not i<j:return None
 return samples[i],samples[j]
for p in files:
 j=json.loads(p.read_text());assert j.get('verified');t=j['tool'];v=j['vm_trace'];assert not v['trace_errors']
 g0,g1=t['guest_start_ns'],t['guest_end_ns']
 offsets=[j[k]['offset_ns'] for k in ('clock_sync','clock_sync_after')]
 half=max(j[k]['rtt_ns']/2 for k in ('clock_sync','clock_sync_after'))
 hlo,hhi=g0-max(offsets)-half,g1-min(offsets)+half
 hp=pick(v['host_schedstat'],hlo,hhi); gp=pick(v['guest_steal_ticks'],g0,g1)
 w=j['window']['background'];assert int(w['wrong'])==0
 a={'block':j['block'],'arm':j['arm'],'rank':j['rank'],'variant':j['variant'],'desk':j['desk'],'sql_ms':t['read_parse_ns']/1e6,'fg_cpu_ms':t['process_cpu_ns']/1e6,'ssh_exec_ms':j['exec_s']*1000,'host_load_1m':float(j['host_loadavg'].split()[0]),'all_vcpus_unpinned':all(x=='0-15' for x in v['start_allowed_cpu_lists'].values()),'steal_valid':gp is not None,'host_valid':hp is not None,'clock_bound_ms':(max(offsets)-min(offsets)+2*half)/1e6}
 if hp:
  l,h=hp
  a.update(host_vcpu_cpu_ms=sum(h[1][k][0]-l[1][k][0] for k in l[1])/1e6,host_vcpu_wait_ms=sum(h[1][k][1]-l[1][k][1] for k in l[1])/1e6,host_extra_ms=((hlo-l[0])+(h[0]-hhi))/1e6)
 if gp:
  l,h=gp
  a.update(guest_steal_ticks=sum(h[1][k]-l[1][k] for k in l[1]),guest_extra_ms=((g0-l[0])+(h[0]-g1))/1e6)
 rows.append(a)
fields=list(dict.fromkeys(k for row in rows for k in row)); pairs=[{r['arm']:r for r in rows if r['block']==n} for n in range(1,13)]
assert all(set(q)=={'B','C'} and (q['B']['variant'],q['B']['desk'])==(q['C']['variant'],q['C']['desk']) for q in pairs)
keys=('sql_ms','fg_cpu_ms','guest_steal_ticks','host_vcpu_cpu_ms','host_vcpu_wait_ms')
result={}
for k in keys:
 sc=[(q['B'][k],q['C'][k]) for q in pairs if k in q['B'] and k in q['C']]
 dif=[c-b for b,c in sc]
 result[k]={'n':len(sc),'B_median':median(b for b,c in sc) if sc else None,'C_median':median(c for b,c in sc) if sc else None,'paired_C_minus_B_median':median(dif) if dif else None,'C_higher':sum(v>0 for v in dif),'C_lower':sum(v<0 for v in dif)}
out.mkdir(exist_ok=True)
with (out/'b-c-no-model.csv').open('w') as f:
 w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
bnd={k:max(r[k] for r in rows if k in r) for k in ('clock_bound_ms','host_extra_ms','guest_extra_ms')}
o={'results':result,'upper_observed_bracket_expansion_ms':bnd,'all_unpinned':all(r['all_vcpus_unpinned'] for r in rows),'host_loadavg_1m_min_max':[min(r['host_load_1m'] for r in rows),max(r['host_load_1m'] for r in rows)],'all_exact_correct':True,'n_rows':len(rows)}
(out/'b-c-no-model-summary.json').write_text(json.dumps(o,indent=2)+'\n');print(json.dumps(o,indent=2))
