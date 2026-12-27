"""Native rolling collection and training, independent of external AI services."""
from .settings import default_history_start
from pathlib import Path
from datetime import datetime,timedelta
import json,os,time,hashlib
from .archive import update_archive,atomic_csv
from .heating_context import load_context,merge_context,context_summary,CHANNELS
from .ml_model import train,known_at,predict,FAMILY,value
from .heat_reconstruction import reconstruct
from .learning import indexed
from .source_audit import audit_recent
from .demand_attribution import attribute

# Verified existing entities; this module only READS them.
CONTEXT_SOURCES={
 'compressor_hz':'sensor.heat_pump_compressor_frequency',
 'ambient_c':'sensor.heat_pump_ambient_air_temperature',
 'flow_c':'sensor.heat_pump_flow_temperature','return_c':'sensor.heat_pump_return_temperature',
 'target_flow_c':'sensor.heat_pump_target_temperature','dhw_c':'sensor.dhw_temperature',
 'downstairs_room_c':'sensor.downstairs_thermostat_temperature','upstairs_room_c':'sensor.upstairs_thermostat_temperature',
 'downstairs_flow_c':'sensor.plant_room_downstairs_flow_temperature','upstairs_flow_c':'sensor.plant_room_upstairs_flow_temperature',
 'outdoor_c':'sensor.ecomax360i_outdoor_temperature_2'}

async def collect(learner):
 from homeassistant.components.recorder import get_instance
 from homeassistant.components.recorder.statistics import statistics_during_period
 from homeassistant.util import dt as dt_util
 c=learner.ctrl;now=dt_util.now();end=now.replace(minute=0,second=0,microsecond=0)
 if getattr(learner,'collected_at',0)>=end.timestamp():return
 energy={
  'load_kwh':c.config.get('load_energy_source','sensor.hanchu_inverter_load_energy_today'),
  'ashp_kwh':c.config.get('heat_energy_source','sensor.energy_phase_1_ashp_energy'),
  'solar_kwh':c.config.get('solar_energy_source','sensor.hanchu_inverter_solar_energy_today')}
 ev=c.config.get('ev_energy_source')
 if not ev:
  options=[s.entity_id for s in c.hass.states.async_all('sensor') if s.entity_id.startswith('sensor.myenergi_zappi_') and s.entity_id.endswith('_energy_used_today')]
  if len(options)==1:ev=options[0]
 auxiliary={'laundry_kwh':c.config.get('laundry_energy_source','sensor.energy_phase_1_laundry_energy')}
 if ev:auxiliary['ev_kwh']=ev
 ids=set(energy.values())|set(CONTEXT_SOURCES.values())|set(auxiliary.values())
 data=await get_instance(c.hass).async_add_executor_job(statistics_during_period,c.hass,
  dt_util.as_utc(end-timedelta(days=3)),dt_util.as_utc(end),ids,'hour',None,{'change','mean'})
 # Recover the complete available charger history once per process/source. Only
 # recent overlap is reread thereafter; zero is valid only when actually recorded.
 if not getattr(learner,'auxiliary_backfilled',False):
  start=datetime.fromisoformat(c.config.get('history_start',default_history_start())).replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
  extra=await get_instance(c.hass).async_add_executor_job(statistics_during_period,c.hass,
   dt_util.as_utc(start),dt_util.as_utc(end),set(auxiliary.values()),'hour',None,{'change'})
  for source,rows in extra.items():
   by={r['start']:r for r in rows};by.update({r['start']:r for r in data.get(source,[])})
   data[source]=list(by.values())
  learner.auxiliary_backfilled=True
 maps={field:indexed(data.get(source,[]),'change',0,40) for field,source in energy.items()}
 context={}
 for field,source in CONTEXT_SOURCES.items():
  low,high=next(((low,high) for key,(name,low,high) in CHANNELS.items() if name==field),(0,150))
  for ts,v in indexed(data.get(source,[]),'mean',low,high).items():
   context.setdefault(ts,dict(utc_hour=ts,source='ha_recorder'))[field]=v
 for field,source in auxiliary.items():
  for ts,v in indexed(data.get(source,[]),'change',0,40).items():
   context.setdefault(ts,dict(utc_hour=ts,source='ha_recorder'))[field]=v
 root=c.hass.config.path('battery_export_data')
 async with learner.archive_lock:
  def save():
   rows,info=update_archive(root,maps,dt_util.DEFAULT_TIME_ZONE)
   ctx=merge_context(root,list(context.values()))
   clean,attribution=attribute(rows,ctx,root,c.settings.get('reported_manual_export_dates',''))
   return rows,clean,info,ctx,attribution
  learner.raw_archive,learner.ml_archive,c.archive_info,learner.ml_context,learner.attribution=await c.hass.async_add_executor_job(save)
 learner.context_info=await c.hass.async_add_executor_job(context_summary,root)
 learner.collected_at=end.timestamp()

async def prepare(learner,model,archive,weather,vintages):
 from homeassistant.util import dt as dt_util
 c=learner.ctrl;root=Path(c.hass.config.path('battery_export_data'))
 context=await c.hass.async_add_executor_job(load_context,root)
 learner.source_quality=await audit_recent(c)
 # Flag independent counter inconsistencies; do not hide them as statistical outliers.
 # Preserve the original observations and require investigation before releasing
 # the validation floor; this task never rewrites HA recorder statistics.
 bad=set(learner.source_quality.get('inconsistent_days',[]))
 clean={t:r for t,r in archive.items() if r['local_date'] not in bad}
 def fingerprint():
  observations=[(t,r.get('load_kwh'),r.get('ashp_kwh'),r.get('solar_kwh')) for t,r in sorted(clean.items())]
  thermal=[(t,context[t]) for t in sorted(context)]
  return FAMILY+':hist-v2-ev-solar:'+hashlib.sha256(json.dumps([observations,thermal],sort_keys=True,default=str).encode()).hexdigest()
 signature=await c.hass.async_add_executor_job(fingerprint)
 path=root/'ml-model.json'
 def cached():
  try:
   value=json.loads(path.read_text(encoding='utf-8'))
   return value if value.get('signature')==signature and value.get('family')==FAMILY else None
  except (OSError,ValueError):return None
 ml=await c.hass.async_add_executor_job(cached)
 if ml is None:
  ml=await c.hass.async_add_executor_job(train,clean,weather,context,vintages,dt_util.DEFAULT_TIME_ZONE,
   c.hass.config.latitude,c.hass.config.longitude)
  ml['signature']=signature
  def save():
   p=path.with_suffix('.tmp');p.write_text(json.dumps(ml),encoding='utf-8');os.replace(p,path)
  await c.hass.async_add_executor_job(save)
 learner.reconstruction=await c.hass.async_add_executor_job(reconstruct,root,learner.raw_archive or archive,context,dt_util.DEFAULT_TIME_ZONE)
 learner.context_info=await c.hass.async_add_executor_job(context_summary,root)
 ml['source_inconsistencies']=len(bad)
 ml['source_audit_passed']=bool(learner.source_quality.get('audit_ok'))
 def report():
  public={k:v for k,v in ml.items() if k not in ('models','baseline','residual_days','actual_days','predicted_days','component_days')}
  (root/'ml-report.json').write_text(json.dumps(public,indent=2),encoding='utf-8')
  (root/'reconstruction-info.json').write_text(json.dumps(learner.reconstruction,indent=2),encoding='utf-8')
  (root/'event-estimates.json').write_text(json.dumps(c.event_meter.summaries(),indent=2),encoding='utf-8')
 await c.hass.async_add_executor_job(report)
 learner.ml_archive=archive;learner.ml_context=context;learner.ml_weather=weather
 previous=((learner.model or {}).get('ml') or {}).get('family')
 if previous!=FAMILY:
  # Old predictions stay in CSV journals, but cannot qualify the new model.
  learner.forecasts={};learner.windows={};learner.solar_scores=[];learner.live_scores=[]
  c.add_log('New metered model: live qualification starts afresh; old forecast journals retained')
 model['ml']=ml;model['version']=3
 c.add_log('Nonlinear training/selection ready: '+', '.join(k+'='+v for k,v in ml['chosen'].items()))
 return model

def rows(learner,base,now):
 from homeassistant.util import dt as dt_util
 c=learner.ctrl;known=known_at(now.timestamp(),learner.ml_archive,learner.ml_weather,learner.ml_context)
 for source,name in [('sensor.downstairs_thermostat_temperature','room_down'),('sensor.upstairs_thermostat_temperature','room_up'),('sensor.heat_pump_target_temperature','target')]:
  st=c.hass.states.get(source)
  try:
   if st and time.time()-getattr(st,'last_reported',st.last_updated).timestamp()<1800:
    v=value(st.state)
    if v is not None:known[name]=v
  except (ValueError,TypeError,AttributeError):pass
 return predict(learner.model['ml'],base,now,dt_util.DEFAULT_TIME_ZONE,c.hass.config.latitude,c.hass.config.longitude,known)

def diagnostics(learner):
 model=(learner.model or {}).get('ml')
 if not model:return dict(status='Historical fallback',error=getattr(learner,'ml_error','') or 'Awaiting ML training')
 return {k:v for k,v in model.items() if k not in ('models','baseline','residual_days','actual_days','predicted_days','component_days')}
