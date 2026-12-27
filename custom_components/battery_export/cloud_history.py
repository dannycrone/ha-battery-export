"""Read-only Hanchu history import. Never calls an inverter-control method.

Daily totals stay daily. Hourly energy is accepted only when minute power coverage
is at least 95% and agrees with the corresponding daily total within 15%.
"""
from .settings import default_history_start
import asyncio,csv,json,os
from pathlib import Path
from datetime import datetime,timedelta,timezone
from .archive import read_archive,update_archive,atomic_csv
from .history_data import source_notes

FLOW={'load':'load_kwh','pv':'solar_kwh','gridImport':'import_kwh','gridExport':'export_kwh',
      'batCharge':'battery_charge_kwh','batDisCharge':'battery_discharge_kwh'}
POWER={'loadEpsPwr':('load_kwh',None),'pvTtPwr':('solar_kwh',None),
       'meterPPwr':('import_kwh','export_kwh'),'batP':('battery_charge_kwh','battery_discharge_kwh')}

def integrate_minutes(points,start,end,totals):
    clean={}
    for p in points:
        try:
            ts=float(p['dataTimeTs']);ts=ts/1000 if ts>1e11 else ts
            if start-120<=ts<=end+120:clean[ts]=p
        except (KeyError,TypeError,ValueError):continue
    ordered=sorted(clean);energy={};coverage={}
    for a,b in zip(ordered,ordered[1:]):
        if not 0<b-a<=120:continue
        left=max(start,a);right=min(end,b)
        if right<=left:continue
        for field,(positive,negative) in POWER.items():
            try:
                x,y=float(clean[a][field]),float(clean[b][field])
                from math import isfinite
                if not isfinite(x+y) or max(abs(x),abs(y))>40000:continue
            except (KeyError,TypeError,ValueError):continue
            cursor=left
            while cursor<right:
                hr=int(cursor//3600)*3600;stop=min(right,hr+3600)
                v1=x+(y-x)*(cursor-a)/(b-a);v2=x+(y-x)*(stop-a)/(b-a)
                # Exact split of linear power crossing zero.
                def positive_area(u,v):
                    if u>=0 and v>=0:return (u+v)/2
                    if u<=0 and v<=0:return 0
                    high=max(u,v);return high*high/(2*abs(v-u))
                for key,area in [(positive,positive_area(v1,v2)),(negative,positive_area(-v1,-v2))]:
                    if key:
                        energy.setdefault(key,{}).setdefault(hr,0)
                        energy[key][hr]+=area*(stop-cursor)/3600000
                        coverage.setdefault(key,{}).setdefault(hr,0)
                        coverage[key][hr]+=stop-cursor
                cursor=stop
    result={};checks={}
    for flow,key in FLOW.items():
        hours=energy.get(key,{})
        good={h:round(v,6) for h,v in hours.items() if coverage[key][h]>=3420}
        observed=sum(hours.values());reported=totals.get(flow)
        try:
            reported=float(reported)
            agrees=abs(observed-reported)<=max(.5,reported*.15)
        except (TypeError,ValueError):agrees=False
        checks[key]=dict(covered_hours=len(good),integrated_kwh=round(observed,3),daily_agrees=agrees)
        if agrees:result[key]=good
    return result,checks

class CloudHistory:
    def __init__(self,ctrl):
        self.ctrl=ctrl;self.status={'state':'Not started'};self.task=None

    async def run(self,force=False):
        c=self.ctrl
        if self.task and not self.task.done():return
        self.task=asyncio.current_task()
        root=Path(c.hass.config.path('battery_export_data'))
        from homeassistant.util import dt as dt_util
        tz=dt_util.DEFAULT_TIME_ZONE;end=dt_util.now().date()-timedelta(days=1)
        start=datetime.fromisoformat(c.config.get('history_start',default_history_start())).date()
        try:
            status_path=root/'history_import.json'
            def prior_status():
                return json.loads(status_path.read_text(encoding='utf-8')) if status_path.exists() else {}
            prior=await c.hass.async_add_executor_job(prior_status)
            if not force and prior.get('state')=='Completed':
                through=datetime.fromisoformat(prior['to_date']).date()
                if through>=end:self.status=prior;return
                start=max(start,through+timedelta(days=1))
            candidates=[(v['api'],sn) for v in c.hass.data.get('hanchu',{}).values() for sn in v.get('power_coordinators',{})]
            if len(candidates)!=1:raise ValueError('History requires exactly one configured Hanchu inverter')
            api,sn=candidates[0]
            original=await c.hass.async_add_executor_job(read_archive,root)
            existing_dates={}
            for ts,r in original.items():
                if r.get('load_kwh','')!='' and r.get('solar_kwh','')!='':
                    existing_dates[r['local_date']]=existing_dates.get(r['local_date'],0)+1
            staged={k:{} for k in FLOW.values()};daily=[];notes=[];counts={'requested_days':0,'daily_days':0,'hourly_days':0,'no_hourly_days':0,'failed_days':0}
            cursor=start
            self.status=dict(state='Importing',from_date=str(start),to_date=str(end),**counts)
            while cursor<=end:
                key=str(cursor)
                if existing_dates.get(key,0)>=24:
                    cursor+=timedelta(days=1);continue
                if c.settings['enabled'] or c.session:
                    raise ValueError('History import paused: export must remain disabled')
                counts['requested_days']+=1
                try:
                    totals=await api.async_fetch_energy_flow(sn,key)
                    if not any(float(totals.get(k) or 0)>0 for k in FLOW):
                        self.status.update(current_date=key,**counts);c.publish()
                        await asyncio.sleep(.25)
                        cursor+=timedelta(days=1);continue
                    daily.append(dict(date=key,**{field:totals.get(flow,'') for flow,field in FLOW.items()},source='hanchu_iess3_daily',quality='reported_daily_total'))
                    counts['daily_days']+=1
                    a=datetime.combine(cursor,datetime.min.time(),tz).timestamp()
                    b=datetime.combine(cursor+timedelta(days=1),datetime.min.time(),tz).timestamp()
                    points=await api.async_fetch_power_minute_chart(sn,int(a*1000),int(b*1000))
                    maps,checks=integrate_minutes(points,a,b,totals)
                    any_hours=False
                    for field,values in maps.items():
                        for ts,value in values.items():
                            if original.get(ts,{}).get(field,'')!='':continue
                            staged[field][ts]=value;any_hours=True
                            notes.append(dict(utc_hour=ts,field=field,source='hanchu_iess3_minute_power',
                                quality='integrated_95pct_coverage_daily_checked',retrieved_at=dt_util.now().isoformat()))
                    counts['hourly_days' if any_hours else 'no_hourly_days']+=1
                except Exception as err:
                    counts['failed_days']+=1
                    self.status['last_error']=type(err).__name__ # never log raw account-bearing API payloads
                self.status.update(current_date=key,**counts);c.publish()
                if counts['requested_days']%7==0:
                    await self.flush(root,staged,daily,notes,tz)
                    staged={k:{} for k in FLOW.values()};daily=[];notes=[]
                await asyncio.sleep(.25)
                cursor+=timedelta(days=1)
            await self.flush(root,staged,daily,notes,tz)
            self.status.update(state='Completed',**counts)
            c.add_log(f'Hanchu read-only history import completed: {counts["hourly_days"]} days supplied reliable hourly detail; {counts["no_hourly_days"]} daily-only days retained')
            await c.refresh_profile()
        except Exception as err:
            self.status.update(state='Stopped',last_error=type(err).__name__+': '+str(err)[:120])
            c.add_log('Read-only history import stopped: '+type(err).__name__)
        finally:
            await c.hass.async_add_executor_job(self.save_status,root)
            c.publish()

    def save_status(self,root):
        path=root/'history_import.json';tmp=path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.status,indent=2),encoding='utf-8');os.replace(tmp,path)

    async def flush(self,root,maps,daily,notes,tz):
        c=self.ctrl
        async with c.learner.archive_lock:
            def write():
                # Recheck now, because recorder may have supplied a delayed hour.
                current=read_archive(root)
                fill={k:{t:v for t,v in rows.items() if current.get(t,{}).get(k,'')==''} for k,rows in maps.items()}
                _,info=update_archive(root,fill,tz)
                path=root/'station_daily.csv';old={}
                if path.exists():
                    with path.open(encoding='utf-8',newline='') as f:
                        for r in csv.DictReader(f):old[r['date']]=r
                for r in daily:old[r['date']]=r
                fields=['date']+list(FLOW.values())+['source','quality']
                atomic_csv(path,fields,[old[k] for k in sorted(old)])
                accepted=[r for r in notes if int(r['utc_hour']) in fill.get(r['field'],{})]
                if accepted:source_notes(root,accepted)
                self.save_status(root)
                return info
            c.archive_info=await c.hass.async_add_executor_job(write)
