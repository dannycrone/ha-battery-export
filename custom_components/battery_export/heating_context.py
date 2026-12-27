"""Curated operating telemetry. This file NEVER turns frequency into measured kWh."""
import csv,json,math,os
from pathlib import Path
from datetime import datetime,timezone
from .archive import atomic_csv

# Only installed, useful channels. Circuits 2/3 are the two active UFH circuits.
# Invalid 999/-999 sentinel values and nonexistent circuits never enter the archive.
CHANNELS={
 'Compressor actual frequency':('compressor_hz',0,150),
 'Ambient temperature from heat pump':('ambient_c',-30,45),
 'Outlet temperature':('flow_c',0,85),'Inlet temperature':('return_c',0,85),
 'Water pump speed':('pump_state',0,100),'Heat pump work mode':('work_mode',0,20),
 'Circuit 2 thermostat temperature':('downstairs_room_c',5,35),
 'Circuit 3 thermostat temperature':('upstairs_room_c',5,35),
 'Heat pump set temp.':('target_flow_c',15,80),
 'DHW temperature':('dhw_c',0,85),
 'Circuit 2 temperature':('downstairs_flow_c',0,70),
 'Circuit 3 temperature':('upstairs_flow_c',0,70),
 'External temperature':('outdoor_c',-30,45),
 '3-way valve position':('valve_position',0,10),
}
FIELDS=['utc_hour']+[v[0] for v in CHANNELS.values()]+['compressor_on_fraction','ev_kwh','laundry_kwh','coverage_minutes','source']

def validate_rows(rows):
 for r in rows:
  t=int(r['utc_hour'])
  if t%3600:raise ValueError('Context UTC hour must align')
  for k in FIELDS[1:-1]:
   if r.get(k) in ('',None):continue
   v=float(r[k])
   if not math.isfinite(v):raise ValueError('Nonfinite context value')
   bounds=next(((a,b) for name,(field,a,b) in CHANNELS.items() if field==k),None)
   if bounds and not bounds[0]<=v<=bounds[1]:raise ValueError('Out of range context '+k)
   if k in ('ev_kwh','laundry_kwh') and not 0<=v<=40:raise ValueError('Context energy out of range')
   if k=='compressor_on_fraction' and not 0<=v<=1:raise ValueError('Invalid compressor fraction')
   if k=='coverage_minutes' and not 0<=v<=60:raise ValueError('Invalid context coverage')
 return rows

def load_context(root):
 p=Path(root)/'heating-context.csv'
 if not p.exists():return {}
 with p.open(encoding='utf-8-sig',newline='') as f:
  rd=csv.DictReader(f)
  if rd.fieldnames!=FIELDS:raise ValueError('Heating context schema mismatch')
  return {int(r['utc_hour']):{k:(float(v) if k not in ('source','utc_hour') and v!='' else None if v=='' else v) for k,v in r.items()} for r in rd}

def merge_context(root,rows):
 root=Path(root);root.mkdir(parents=True,exist_ok=True);old=load_context(root)
 for r in rows:
  t=int(r['utc_hour']);current=old.get(t,{})
  # Local recorder means have priority over portal samples on an overlapping hour.
  if current.get('source')=='ha_recorder' and r.get('source')!='ha_recorder':continue
  old[t]=dict(current,**{k:v for k,v in r.items() if v not in ('',None)})
 atomic_csv(root/'heating-context.csv',FIELDS,[{k:old[t].get(k) if old[t].get(k) is not None else '' for k in FIELDS} for t in sorted(old)])
 return old

def parse_exports(paths,tz):
 """Portal CSV clock is UK local. Infer autumn fold only from sequential reversal."""
 samples={};files=[];discarded=set()
 for path in paths:
  previous=None;fold=0;count=0
  with Path(path).open(encoding='utf-8-sig',newline='') as f:
   rd=csv.DictReader(f,delimiter=';')
   if 'Time' not in (rd.fieldnames or []):raise ValueError('Not an ecoNET history export')
   discarded.update(set(rd.fieldnames)-set(CHANNELS)-{'Time','Connection'})
   for row in rd:
    local=datetime.fromisoformat(row['Time'])
    if previous is not None and local<previous:fold=1
    # Fold applies only to the ambiguous repeated hour, not subsequent days.
    a=local.replace(tzinfo=tz,fold=0);b=local.replace(tzinfo=tz,fold=1)
    stamp=local.replace(tzinfo=tz,fold=fold if a.utcoffset()!=b.utcoffset() else 0).timestamp()
    previous=local
    connected=str(row.get('Connection','')).lower() in ('true','1','1.0')
    r=samples.setdefault(stamp,{})
    r['_connected']=connected
    for name,(key,low,high) in CHANNELS.items():
     try:v=float(row.get(name,''))
     except (ValueError,TypeError):continue
     r[key]=v if math.isfinite(v) and low<=v<=high else None
    count+=1
  files.append(dict(rows=count,columns=len(rd.fieldnames or [])))
 sums={};covered={}
 times=sorted(samples);held={}
 for a,b in zip(times,times[1:]):
  if not samples[a].get('_connected') or not 0<b-a<=1200:
   held={};continue # no invented data through outages
  # Portal CSV is change-compressed. Blank fields mean unchanged while
  # Connection continues to report; sentinel values explicitly invalidate a field.
  for k,v in samples[a].items():
   if k=='_connected':continue
   if v is None:held.pop(k,None)
   else:held[k]=v
  segment=dict(held)
  if 'compressor_hz' in held:segment['compressor_on_fraction']=float(held['compressor_hz']>0)
  cursor=a
  while cursor<b:
   hour=int(cursor//3600)*3600;stop=min(b,hour+3600);seconds=stop-cursor
   for key,v in segment.items():
    sums.setdefault(hour,{}).setdefault(key,0);covered.setdefault(hour,{}).setdefault(key,0)
    sums[hour][key]+=v*seconds;covered[hour][key]+=seconds
   cursor=stop
 rows=[]
 for t,s in sorted(sums.items()):
  r={k:round(v/covered[t][k],4) for k,v in s.items() if covered[t][k]>=2700}
  if not r:continue
  rows.append(dict(utc_hour=t,**r,coverage_minutes=round(max(covered[t].values())/60,1),source='econet24_portal'))
 return rows,dict(files=files,samples=len(samples),curated_hours=len(rows),channels=list(CHANNELS),
  discarded_channels=sorted(discarded),electrical_energy_available=False,
  note='Operating telemetry only. No electrical energy channel; no measured ASHP kWh fabricated.')

def context_summary(root):
 rows=load_context(root);counts={k:sum(r.get(k) is not None for r in rows.values()) for k in FIELDS[1:-2]}
 return dict(hours=len(rows),from_utc=min(rows) if rows else None,to_utc=max(rows) if rows else None,channel_hours=counts,
  excluded='Unused circuits 1/4/5/6/7, unverified buffer probes, absent AHS and unsupported/sentinel channels',electrical_energy_available=False)
