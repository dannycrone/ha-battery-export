"""Cumulative, portable CSV archive independent of recorder retention.

CSV is authoritative; replacement is atomic. Repeated imports are idempotent by
UTC hour. No credentials, identifiers or coordinates are stored. Keep off-device
copies: a second folder on one HA disk does not protect against disk loss.
"""
import csv
import json
import os
from pathlib import Path
from datetime import datetime,timezone
from .learning import indexed

FIELDS=['utc_hour','local_date','local_hour','load_kwh','ashp_kwh','solar_kwh',
        'import_kwh','export_kwh','battery_charge_kwh','battery_discharge_kwh',
        'outdoor_mean_c','forecast_cloud_percent','forecast_temperature_c']
ENERGY=FIELDS[3:10]

def atomic_csv(path,fields,rows):
    temp=path.with_suffix('.tmp')
    with temp.open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
        f.flush();os.fsync(f.fileno())
    os.replace(temp,path)

def read_archive(root):
    path=Path(root)/'hourly.csv'
    if not path.exists():return {}
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        if reader.fieldnames!=FIELDS:raise ValueError('Archive schema does not match hourly.csv v1')
        result={}
        for row in reader:
            ts=int(row['utc_hour'])
            if ts%3600:raise ValueError('UTC hour must align to one hour')
            for k in FIELDS[3:]:
                if row[k]=='':continue
                v=float(row[k])
                from math import isfinite
                if not isfinite(v) or (k in ENERGY and not 0<=v<=40):raise ValueError('Invalid archive value: '+k)
            result[ts]=row
    return result

def update_archive(root,maps,tz,forecasts=None):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    rows=read_archive(root)
    for ts in sorted(set().union(*(set(v) for v in maps.values()))):
        d=datetime.fromtimestamp(ts,tz)
        row=rows.setdefault(ts,dict.fromkeys(FIELDS,''))
        row.update(utc_hour=str(ts),local_date=str(d.date()),local_hour=d.strftime('%H:%M %z'))
        for k,m in maps.items():
            if ts in m:row[k]=str(round(m[ts],6))
        vintage=(forecasts or {}).get(str(ts),{})
        for k,field in [('cloud','forecast_cloud_percent'),('temperature','forecast_temperature_c')]:
            if k in vintage:row[field]=str(vintage[k])
    atomic_csv(root/'hourly.csv',FIELDS,[rows[t] for t in sorted(rows)])
    daily={}
    for ts,row in sorted(rows.items()):daily.setdefault(row['local_date'],[]).append(row)
    fields=['date','hours_present','expected_hours','complete_load_day']+ENERGY+['outdoor_mean_c','outdoor_min_hourly_c','outdoor_max_hourly_c','forecast_cloud_mean_percent']
    summaries=[]
    from .logic import wall
    from datetime import timedelta
    for day,rs in daily.items():
        d=datetime.fromisoformat(day).date();expected=round((wall(d+timedelta(days=1),'00:00:00',tz)-wall(d,'00:00:00',tz))/3600)
        entry=dict(date=day,hours_present=len(rs),expected_hours=expected,
                   complete_load_day=str(len(rs)==expected and all(r['load_kwh']!='' for r in rs)).lower())
        for k in ENERGY:
            entry[k]=round(sum(float(r[k]) for r in rs),4) if len(rs)==expected and all(r[k]!='' for r in rs) else ''
        temps=[float(r['outdoor_mean_c']) for r in rs if r['outdoor_mean_c']!='']
        clouds=[float(r['forecast_cloud_percent']) for r in rs if r['forecast_cloud_percent']!='']
        entry.update(outdoor_mean_c=round(sum(temps)/len(temps),3) if temps else '',
            outdoor_min_hourly_c=min(temps) if temps else '',outdoor_max_hourly_c=max(temps) if temps else '',
            forecast_cloud_mean_percent=round(sum(clouds)/len(clouds),2) if clouds else '')
        summaries.append(entry)
    atomic_csv(root/'daily.csv',fields,summaries)
    years=[]
    for year in sorted({r['date'][:4] for r in summaries}):
        rs=[r for r in summaries if r['date'].startswith(year)]
        item=dict(year=year,days_present=len(rs),complete_load_days=sum(r['complete_load_day']=='true' for r in rs))
        for k in ENERGY:
            valid=[r[k] for r in rs if r[k]!=''];item[k]=round(sum(valid),4) if valid else ''
            item[k+'_days']=len(valid)
        years.append(item)
    yf=['year','days_present','complete_load_days']+sum(([k,k+'_days'] for k in ENERGY),[])
    atomic_csv(root/'yearly.csv',yf,years)
    return rows,dict(hours=len(rows),days=len(summaries),from_date=summaries[0]['date'] if summaries else None,
        to_date=summaries[-1]['date'] if summaries else None,years=years,
        location='battery_export_data',files=['hourly.csv','daily.csv','yearly.csv'])

def archive_training(rows):
    keys=['load_kwh','ashp_kwh','outdoor_mean_c','solar_kwh']
    return [[{'start':ts,'mean' if k=='outdoor_mean_c' else 'change':float(r[k])}
             for ts,r in sorted(rows.items()) if r[k]!=''] for k in keys]

def import_archive(root,filename,tz):
    """Only read a staged CSV inside this archive folder, with strict schema."""
    root=Path(root).resolve();src=(root/filename).resolve()
    if src.parent!=root or src.name in ('hourly.csv','daily.csv','yearly.csv') or src.suffix.lower()!='.csv':
        raise ValueError('Upload a separately named .csv inside battery_export_data first')
    # Parse using identical validation, then merge with existing data; existing wins.
    import tempfile,shutil
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        shutil.copy2(src,Path(tmp)/'hourly.csv');incoming=read_archive(tmp)
    current=read_archive(root)
    maps={k:{ts:float(r[k]) for ts,r in incoming.items() if r[k]!=''} for k in FIELDS[3:]}
    for k in maps:
        maps[k].update({ts:float(r[k]) for ts,r in current.items() if r[k]!=''})
    return update_archive(root,maps,tz)
