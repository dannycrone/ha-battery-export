"""Independent read-only cross-check of recorder totals against native Hanchu."""
from pathlib import Path
from datetime import datetime,timedelta
import json,os
from .archive import read_archive

async def audit_recent(ctrl,days=14):
 from homeassistant.util import dt as dt_util
 c=ctrl;root=Path(c.hass.config.path('battery_export_data'));path=root/'source-audit.json'
 today=dt_util.now().date()
 def existing():return json.loads(path.read_text()) if path.exists() else {}
 prior=await c.hass.async_add_executor_job(existing)
 if prior.get('audited_on')==str(today):return prior
 candidates=[(v['api'],sn) for v in c.hass.data.get('hanchu',{}).values() for sn in v.get('power_coordinators',{})]
 if len(candidates)!=1:return dict(error='Native Hanchu history client unavailable',days=[])
 api,sn=candidates[0];archive=await c.hass.async_add_executor_job(read_archive,root)
 totals={}
 for r in archive.values():
  if r.get('load_kwh','')!='':totals[r['local_date']]=totals.get(r['local_date'],0)+float(r['load_kwh'])
 checks=[]
 for i in range(days,0,-1):
  key=str(today-timedelta(days=i))
  try:
   flow=await api.async_fetch_energy_flow(sn,key)
   reported=float(flow.get('load') or 0);stored=totals.get(key)
   if reported<=0 or stored is None:continue
   diff=stored-reported
   checks.append(dict(date=key,archive_load_kwh=round(stored,3),native_load_kwh=round(reported,3),
    difference_kwh=round(diff,3),consistent=abs(diff)<=max(.5,reported*.05)))
  except Exception as err:checks.append(dict(date=key,error=type(err).__name__))
 consistent=sum(r.get('consistent') is True for r in checks)
 result=dict(audit_ok=consistent>=10 and all(r.get('consistent') is True for r in checks),consistent_days=consistent,audited_on=str(today),days=checks,source='hanchu_iess3_daily_vs_archived_hourly',
  inconsistent_days=[r['date'] for r in checks if r.get('consistent') is False],
  note='No inverter writes and no automatic history edits. Inconsistent days require source investigation, not outlier deletion.')
 def save():
  t=path.with_suffix('.tmp');t.write_text(json.dumps(result,indent=2),encoding='utf-8');os.replace(t,path)
 await c.hass.async_add_executor_job(save)
 return result
