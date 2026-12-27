"""Derived modelling targets. Raw energy measurements are never rewritten."""
from pathlib import Path
import json
from math import isfinite
from .archive import atomic_csv

SCOPE='house_ex_ev_v1'
FIELDS=['utc_hour','local_date','raw_house_kwh','ev_kwh','house_ex_ev_kwh','ashp_kwh','other_ex_ev_kwh','export_kwh','battery_discharge_kwh','activity','quality']

def number(v):
 try:
  x=float(v);return x if isfinite(x) and x>=0 else None
 except (ValueError,TypeError):return None

def attribute(archive,context,root=None,manual_dates=''):
 clean={};summary=[];known=invalid=0;dates=set(manual_dates.split(','))
 for t,r in sorted(archive.items()):
  load=number(r.get('load_kwh'));ev=number(context.get(t,{}).get('ev_kwh'));heat=number(r.get('ashp_kwh'))
  quality='EV meter missing; excluded from demand targets';base=None
  if load is not None and ev is not None:
   if ev<=load+.35:base=max(0,load-ev);quality='Measured house minus measured EV';known+=1
   else:quality='EV exceeds house boundary; excluded';invalid+=1
  out=dict(r,load_kwh='' if base is None else str(round(base,6)),raw_load_kwh=r.get('load_kwh',''),ev_kwh=ev)
  clean[t]=out
  export=number(r.get('export_kwh'));discharge=number(r.get('battery_discharge_kwh'))
  flags=[]
  if ev is not None and ev>.05:flags.append('EV charging measured')
  if export is not None and export>.1 and discharge is not None and discharge>.1:
   flags.append('battery export observed')
   if r['local_date'] in dates:flags.append('manual export reported by owner')
  summary.append(dict(utc_hour=t,local_date=r['local_date'],raw_house_kwh=load,ev_kwh=ev,
   house_ex_ev_kwh=base,ashp_kwh=heat,other_ex_ev_kwh=max(0,base-heat) if base is not None and heat is not None and heat<=base+.35 else None,
   export_kwh=export,battery_discharge_kwh=discharge,activity='; '.join(flags),quality=quality))
 info=dict(scope=SCOPE,hours=len(archive),measured_ev_hours=known,missing_ev_hours=len(archive)-known-invalid,
  inconsistent_ev_hours=invalid,policy='Subtract measured AC charger energy before training, reserve quantiles and scoring. Missing EV is never zero. Raw archive retained.')
 if root:
  root=Path(root);atomic_csv(root/'demand-attribution.csv',FIELDS,[{k:'' if v is None else v for k,v in r.items()} for r in summary])
  (root/'demand-attribution.json').write_text(json.dumps(info,indent=2),encoding='utf-8')
  daily=[]
  for day in sorted({r['local_date'] for r in summary}):
   rows=[r for r in summary if r['local_date']==day];complete=all(r['house_ex_ev_kwh'] is not None for r in rows)
   daily.append(dict(date=day,hours=len(rows),ev_measured_hours=sum(r['ev_kwh'] is not None for r in rows),
    raw_house_kwh=round(sum(r['raw_house_kwh'] or 0 for r in rows),4),
    ev_kwh=round(sum(r['ev_kwh'] for r in rows),4) if all(r['ev_kwh'] is not None for r in rows) else '',
    house_ex_ev_kwh=round(sum(r['house_ex_ev_kwh'] for r in rows),4) if complete else '',
    quality='Sum of present hours; use hours/coverage, not an assumed complete day'))
  atomic_csv(root/'demand-daily.csv',list(daily[0]) if daily else ['date','hours','ev_measured_hours','raw_house_kwh','ev_kwh','house_ex_ev_kwh','quality'],daily)
 return clean,info
