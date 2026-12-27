"""Estimated past ASHP energy from operating telemetry; never a metered label."""
from datetime import datetime,timedelta
from math import ceil
from .ml_model import fit,infer,value,FAMILY
from .archive import atomic_csv

NAMES=['compressor_hz','compressor_on_fraction','ambient_c','flow_c','return_c',
 'target_flow_c','dhw_c','downstairs_room_c','upstairs_room_c','valve_position']
FIELDS=['utc_hour','ashp_estimated_kwh','lower_kwh','upper_kwh','source','quality','model_family']

def reconstruct(root,archive,context,tz):
 rows=[]
 for ts,c in sorted(context.items()):
  if any(c.get(k) is None for k in ('compressor_hz','ambient_c','flow_c','return_c')):continue
  x=[value(c.get(k),-1) for k in NAMES]
  h=value(archive.get(ts,{}).get('ashp_kwh'))
  load=value(archive.get(ts,{}).get('load_kwh'))
  if load is None:continue
  rows.append(dict(ts=ts,x=x,heat=h if h is not None and 0<=h<=load+.35 else None,load=load))
 labelled=[r for r in rows if r['heat'] is not None]
 if len(labelled)<672:return dict(status='Insufficient measured overlap',estimated_hours=0)
 cut=labelled[-1]['ts']-14*86400;early=[r for r in labelled if r['ts']<cut];late=[r for r in labelled if r['ts']>=cut]
 if len(early)<336 or len(late)<168:return dict(status='Insufficient separate validation',estimated_hours=0)
 trial=fit(early,'heat');errors=[abs(infer(trial,r['x'])-r['heat']) for r in late]
 uncertainty=sorted(errors)[min(len(errors)-1,ceil(.9*len(errors))-1)]
 model=fit(labelled,'heat');bounds=[(min(r['x'][i] for r in labelled),max(r['x'][i] for r in labelled)) for i in range(len(NAMES))]
 estimates=[];outside=0
 for r in rows:
  if r['heat'] is not None:continue
  # No reconstruction beyond calibrated compressor / hydraulic conditions.
  if any(not bounds[i][0]-max(2,(bounds[i][1]-bounds[i][0])*.1)<=r['x'][i]<=bounds[i][1]+max(2,(bounds[i][1]-bounds[i][0])*.1) for i in (0,2,3,4)):
   outside+=1;continue
  predicted=min(r['load'],12,infer(model,r['x']))
  estimates.append(dict(utc_hour=r['ts'],ashp_estimated_kwh=round(predicted,4),
   lower_kwh=round(max(0,predicted-uncertainty),4),upper_kwh=round(min(r['load'],predicted+uncertainty),4),
   source='operating_telemetry_model',quality='estimated_not_metered_not_a_training_target',model_family=FAMILY))
 atomic_csv(root/'ashp-reconstruction.csv',FIELDS,estimates)
 return dict(status='Estimated history reconstructed',estimated_hours=len(estimates),measured_training_hours=len(labelled),
  validation_hours=len(late),validation_mae_kwh=round(sum(errors)/len(errors),4),hourly_error_90_kwh=round(uncertainty,4),
  unsupported_hours=outside,features=NAMES,
  note='Estimates only, stored separately. Never replace electrical readings, train other-demand labels or score forecasts as actual.')
