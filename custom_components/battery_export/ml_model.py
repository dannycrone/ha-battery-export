"""Meter-aware nonlinear forecasting. Training in executor; portable numeric trees.

No inverter calls. Missing electrical targets are never filled with inferred heat.
Selection and calibration use separate chronological dates. Outliers stay archived.
"""
from datetime import datetime,timedelta,timezone
from math import sin,cos,pi,isfinite,exp,ceil
from statistics import median
from .learning import elevation,fit_heat,heat_at
from .historical import percentile

FAMILY='1.5.0'
NAMES=['hour_sin','hour_cos','weekday','weekend','season_sin','season_cos',
 'forecast_temperature_c','forecast_cloud_percent','sun_elevation','sun_cloud_proxy',
 'known_temperature_c','known_24h_temperature_c','known_24h_heat_kwh','known_24h_house_kwh',
 'known_downstairs_room_c','known_upstairs_room_c','known_target_flow_c']

def value(v,default=None):
 try:
  n=float(v)
  return n if isfinite(n) else default
 except (ValueError,TypeError):return default

def feature(ts,temp,cloud,radiation,known,tz,latitude,longitude):
 d=datetime.fromtimestamp(ts,tz);h=d.hour+d.minute/60;n=d.timetuple().tm_yday
 return [sin(2*pi*h/24),cos(2*pi*h/24),d.weekday(),int(d.weekday()>=5),
  sin(2*pi*n/365.2425),cos(2*pi*n/365.2425),temp,cloud,
  max(0,elevation(ts+1800,latitude,longitude)),max(0,sin(max(0,elevation(ts+1800,latitude,longitude))*pi/180))*(1-.75*cloud/100),
  known.get('temperature',temp),known.get('temperature_mean',temp),known.get('heat',-1),known.get('load',-1),
  known.get('room_down',-1),known.get('room_up',-1),known.get('target',-1)]

def known_at(issued,archive,weather,context):
 """Only hours completed before issue. No same-day/future target leakage."""
 end=int(issued//3600)*3600;stamps=range(end-86400,end,3600)
 a=[archive.get(t,{}) for t in stamps]
 temps=[]
 for t,r in zip(stamps,a):
  v=value(r.get('outdoor_mean_c'),value(context.get(t,{}).get('outdoor_c'),value(weather.get(t,{}).get('temperature_c'))))
  if v is not None:temps.append(v)
 k={}
 if temps:k.update(temperature=temps[-1],temperature_mean=sum(temps)/len(temps))
 for key,name in [('ashp_kwh','heat'),('load_kwh','load')]:
  vals=[value(r.get(key)) for r in a]
  if all(v is not None for v in vals):k[name]=sum(vals)
 # Context must also be before issue; last known <= 3h, not future operation.
 for t in range(end-3600,end-4*3600,-3600):
  c=context.get(t,{})
  for source,dest in [('downstairs_room_c','room_down'),('upstairs_room_c','room_up'),('target_flow_c','target')]:
   v=value(c.get(source))
   if dest not in k and v is not None:k[dest]=v
 return k

def dataset(archive,weather,context,vintages,tz,latitude,longitude):
 fixed={int(r['valid_utc_hour']):r for r in vintages if r.get('kind')=='archived_fixed_lead_24h'}
 rows=[];cache={}
 for ts,r in sorted(archive.items()):
  load=value(r.get('load_kwh'));heat=value(r.get('ashp_kwh'));solar=value(r.get('solar_kwh'))
  if load is None and solar is None:continue
  f=fixed.get(ts);w=weather.get(ts,{})
  # Prefer genuine forecasts for training/validation; no retrospective actual
  # weather is silently presented as forecast skill.
  if not f or value(f.get('temperature_c')) is None:continue
  issued=ts-86400
  if issued not in cache:cache[issued]=known_at(issued,archive,weather,context)
  temp=float(f['temperature_c']);cloud=value(f.get('cloud_percent'),100)
  x=feature(ts,temp,cloud,f.get('shortwave_wm2'),cache[issued],tz,latitude,longitude)
  measured=load is not None and heat is not None and 0<=heat<=12 and heat<=load+.35
  rows.append(dict(ts=ts,date=str(datetime.fromtimestamp(ts,tz).date()),hour=datetime.fromtimestamp(ts,tz).hour,
   x=x,temp=temp,load=load,heat=heat if measured else None,other=max(0,load-heat) if measured else None,solar=solar))
 return rows

def pack(estimator):
 trees=[]
 for row in estimator.estimators_:
  t=row[0].tree_
  trees.append(dict(left=t.children_left.tolist(),right=t.children_right.tolist(),feature=t.feature.tolist(),
   threshold=t.threshold.tolist(),value=t.value[:,0,0].tolist()))
 return dict(initial=float(estimator.init_.constant_.reshape(-1)[0]),rate=float(estimator.learning_rate),trees=trees,
  importance=estimator.feature_importances_.tolist())

def infer(model,x):
 result=model['initial']
 for t in model['trees']:
  n=0
  while t['left'][n]!=-1:n=t['left'][n] if x[t['feature'][n]]<=t['threshold'][n] else t['right'][n]
  result+=model['rate']*t['value'][n]
 return max(0,result)

def fit(rows,key):
 import numpy as np
 selected=[r for r in rows if r.get(key) is not None]
 if len(selected)<336:raise ValueError('Insufficient measured '+key+' targets')
 last=rows[-1]['ts']
 weights=[.2+.8*exp(-(last-r['ts'])/(180*86400)) for r in selected]
 # Histogram gradient boosting: portable JSON, no compiled sklearn dependency.
 x=np.asarray([r['x'] for r in selected],dtype=float);y=np.asarray([r[key] for r in selected],dtype=float)
 w=np.asarray(weights);prediction=np.full(len(y),float(np.median(y)));initial=float(prediction[0]);rate=.055
 cuts=[np.unique(np.quantile(x[:,j],np.linspace(0,1,34)[1:-1])) for j in range(x.shape[1])]
 bins=[np.searchsorted(c,x[:,j],side='left') for j,c in enumerate(cuts)]
 importance=np.zeros(x.shape[1]);trees=[]
 for _ in range(90):
  error=y-prediction;delta=max(.02,float(np.quantile(np.abs(error),.85)));residual=np.clip(error,-delta,delta)
  tree=dict(left=[],right=[],feature=[],threshold=[],value=[]);updates=np.zeros(len(y))
  def node(ids,depth):
   index=len(tree['left']);sw=w[ids];sr=residual[ids];total=float(sw.sum());s=float((sw*sr).sum())
   for name,v in [('left',-1),('right',-1),('feature',-2),('threshold',0.),('value',s/total)]:tree[name].append(v)
   best=None;gain=0.
   if depth<3 and len(ids)>=60:
    for j,c in enumerate(cuts):
     if not len(c):continue
     b=bins[j][ids];count=np.cumsum(np.bincount(b,minlength=len(c)+1))[:-1]
     mass=np.cumsum(np.bincount(b,weights=sw,minlength=len(c)+1))[:-1]
     sums=np.cumsum(np.bincount(b,weights=sw*sr,minlength=len(c)+1))[:-1]
     valid=(count>=30)&(len(ids)-count>=30)&(mass>0)&(mass<total)
     scores=np.where(valid,sums*sums/np.maximum(mass,1e-12)+(s-sums)**2/np.maximum(total-mass,1e-12)-s*s/total,-np.inf)
     split=int(np.argmax(scores))
     if scores[split]>gain:gain=float(scores[split]);best=(j,split)
   if best is None:updates[ids]=s/total
   else:
    j,k=best;left=ids[bins[j][ids]<=k];right=ids[bins[j][ids]>k]
    tree['feature'][index]=j;tree['threshold'][index]=float(cuts[j][k]);importance[j]+=gain
    tree['left'][index]=node(left,depth+1);tree['right'][index]=node(right,depth+1)
   return index
  node(np.arange(len(y)),0);prediction+=rate*updates;trees.append(tree)
 result=dict(initial=initial,rate=rate,trees=trees,importance=(importance/max(float(importance.sum()),1e-12)).tolist(),trainer='histogram_boosting_v1')
 # Independent tree traversal must match training updates before acceptance.
 if max(abs(max(0,float(prediction[i]))-infer(result,selected[i]['x'])) for i in range(max(0,len(selected)-40),len(selected)))>1e-5:
  raise ValueError('Portable model verification failed')
 result['targets']=len(selected)
 return result

def make_baseline(rows,tz):
 heatrows=[dict(ts=r['ts'],temp=r['temp'],heat=r['heat']) for r in rows if r['heat'] is not None]
 h=fit_heat(heatrows,tz)
 # Use local-hour conditional medians for habits; no missing ASHP subtraction.
 other={};solar={}
 for hour in range(24):
  for weekday in range(7):
   a=[r['other'] for r in rows if r['other'] is not None and r['hour']==hour and r['x'][2]==weekday]
   if len(a)<7:a=[r['other'] for r in rows if r['other'] is not None and r['hour']==hour and bool(r['x'][3])==(weekday>=5)]
   if not a:a=[r['other'] for r in rows if r['other'] is not None and r['hour']==hour]
   other[str(hour)+':'+str(weekday)]=median(a) if a else 0
  a=[r['solar'] for r in rows if r['solar'] is not None and r['hour']==hour]
  solar[str(hour)]=median(a) if a else 0
 return dict(heat=h,other=other,solar=solar)

def baseline_predict(model,r):
 return dict(heat=heat_at(model['heat'],r['temp'],r['hour']),
  other=model['other'][str(r['hour'])+':'+str(int(r['x'][2]))],
  solar=model['solar'][str(r['hour'])] if r['x'][8]>0 else 0)

def train(archive,weather,context,vintages,tz,latitude,longitude,now=None):
 import time
 started=time.monotonic();rows=dataset(archive,weather,context,vintages,tz,latitude,longitude)
 if not rows:raise ValueError('No measured/forecast-aligned ML history')
 last=datetime.fromisoformat(rows[-1]['date']).date();calibration_start=last-timedelta(days=13)
 # Six weekly rolling origins plus older seasonal test weeks when measured
 # labels existed. Every prediction is trained on strictly earlier dates.
 starts={last-timedelta(days=41-7*i) for i in range(6)}
 starts.update(last-timedelta(days=n) for n in (180,120,60))
 tests=[]
 for day in sorted(starts):
  before=[r for r in rows if r['date']<str(day)]
  after=[r for r in rows if str(day)<=r['date']<str(day+timedelta(days=7))]
  if len(before)<672 or len([r for r in before if r['heat'] is not None])<336 or len(after)<120:continue
  models={k:fit(before,k) for k in ('heat','other','solar')};base=make_baseline(before,tz)
  for r in after:
   if r['heat'] is None:continue
   ml={k:min(12.32 if k=='solar' else 40,infer(models[k],r['x'])) for k in models}
   if r['x'][8]<=0:ml['solar']=0
   tests.append(dict(date=r['date'],hour=r['hour'],actual_heat=r['heat'],actual_other=r['other'],actual_solar=r['solar'],
    actual_load=r['load'],ml=ml,baseline=baseline_predict(base,r)))
 selection=[r for r in tests if r['date']<str(calibration_start)]
 calibration=[r for r in tests if r['date']>=str(calibration_start)]
 if len(selection)<168 or len(calibration)<168:raise ValueError('Insufficient separate selection/calibration history')
 chosen={};scores={}
 for k in ('heat','other','solar'):
  a=[r for r in selection if r['actual_'+k] is not None]
  ml=sum(abs(r['ml'][k]-r['actual_'+k]) for r in a)/len(a)
  base=sum(abs(r['baseline'][k]-r['actual_'+k]) for r in a)/len(a)
  chosen[k]='ml' if ml<=base*.98 else 'baseline'
  scores[k]=dict(ml_mae_kwh=round(ml,4),baseline_mae_kwh=round(base,4),selected=chosen[k],hours=len(a))
 residual={};actual={};pred={};components={};cal_errors=[];base_errors=[]
 for r in calibration:
  predicted=sum(r[chosen[k]][k] for k in ('heat','other'))
  residual.setdefault(r['date'],{})[str(r['hour'])]=r['actual_load']-predicted
  actual.setdefault(r['date'],{})[str(r['hour'])]=r['actual_load']
  pred.setdefault(r['date'],{})[str(r['hour'])]=predicted
  components.setdefault(r['date'],{})[str(r['hour'])]={k:{'actual':r['actual_'+k],'predicted':r[chosen[k]][k]} for k in ('heat','other')}
  cal_errors.append(abs(r['actual_load']-predicted))
  base_errors.append(abs(r['actual_load']-r['baseline']['heat']-r['baseline']['other']))
 full={k:fit(rows,k) for k in ('heat','other','solar')}
 baseline=make_baseline(rows,tz)
 labelled=[r for r in rows if r['heat'] is not None]
 return dict(family=FAMILY,features=NAMES,models=full,baseline=baseline,chosen=chosen,
  from_date=rows[0]['date'],to_date=rows[-1]['date'],labelled_from=labelled[0]['date'],labelled_hours=len(labelled),
  counts={k:full[k]['targets'] for k in full},selection_scores=scores,
  calibration=dict(from_date=str(calibration_start),to_date=str(last),days=len(residual),hours=len(cal_errors),
   selected_house_mae_kwh=round(sum(cal_errors)/len(cal_errors),4),baseline_house_mae_kwh=round(sum(base_errors)/len(base_errors),4),
   kind='Untouched chronological calibration; genuine archived 24h weather forecasts; electrical targets measured'),
  residual_days=residual,actual_days=actual,predicted_days=pred,component_days=components,
  validation_months=sorted({r['date'][:7] for r in tests}),
  training_seconds=round(time.monotonic()-started,2),
  attribution='Heat and other targets use the SAME measured hours. Older total-only days never become non-heating labels.',
  outlier_policy='Huber loss reduces extreme influence; all valid observations retained; upper bands include actual forecast misses')

def predict(model,base,now,tz,latitude,longitude,known):
 out=[]
 for r in base:
  x=feature(r['ts'],r['temperature'],r['cloud'],r.get('radiation'),known,tz,latitude,longitude)
  item=dict(hour=datetime.fromtimestamp(r['ts'],tz).hour,temp=r['temperature'],x=x)
  b=baseline_predict(model['baseline'],item);p={}
  for k in ('heat','other','solar'):
   p[k]=infer(model['models'][k],x) if model['chosen'][k]=='ml' else b[k]
  if x[8]<=0:p['solar']=0
  p['solar']=min(12.32,p['solar']);p['heat']=min(12,p['heat']);p['other']=min(40,p['other'])
  out.append(dict(r,heat=p['heat'],other=p['other'],load=p['heat']+p['other'],solar=p['solar'],
   local_hour=datetime.fromtimestamp(r['ts'],tz).hour,local_date=str(datetime.fromtimestamp(r['ts'],tz).date()),model_family=FAMILY,match_status='Separately metered nonlinear/conditional model',similar_days=[],analog_samples=[]))
 return out

def window_band(model,parts,q):
 samples=[]
 anchor=datetime.fromisoformat(parts[0][0]['local_date']).date()
 for day,res in model['residual_days'].items():
  vectors=[];start=datetime.fromisoformat(day).date()
  for r,f in parts:
   date=str(start+(datetime.fromisoformat(r['local_date']).date()-anchor));hr=str(r['local_hour'])
   if hr not in model['residual_days'].get(date,{}):break
   vectors.append((date,hr,f))
  if len(vectors)!=len(parts):continue
  error=sum(model['residual_days'][d][h]*f for d,h,f in vectors)
  actual=sum(model['actual_days'][d][h]*f for d,h,f in vectors)
  predicted=sum(model['predicted_days'][d][h]*f for d,h,f in vectors)
  item=dict(date=day,error_kwh=round(error,3),actual_kwh=round(actual,3),predicted_kwh=round(predicted,3))
  if all(d in model.get('component_days',{}) for d,h,f in vectors):
   for k in ('heat','other'):
    item['actual_'+k+'_kwh']=round(sum(model['component_days'][d][h][k]['actual']*f for d,h,f in vectors),3)
    item['predicted_'+k+'_kwh']=round(sum(model['component_days'][d][h][k]['predicted']*f for d,h,f in vectors),3)
  samples.append(item)
 if len(samples)<10:return None
 ordered=sorted(s['error_kwh'] for s in samples)
 band=max(0,ordered[min(len(ordered)-1,max(0,ceil(len(ordered)*q/100)-1))])
 return dict(band_kwh=band,days=len(samples),coverage=sum(s['error_kwh']<=band+1e-9 for s in samples)/len(samples),
  largest_errors=sorted(samples,key=lambda s:s['error_kwh'],reverse=True)[:5],
  method='Nearest-rank quantile of whole remaining-window out-of-sample errors; consecutive days retained across midnight')
