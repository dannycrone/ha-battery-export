"""Versioned weather, forecast vintages and source provenance beside energy CSVs."""
from pathlib import Path
import csv,json,os
from datetime import datetime,timezone
from .archive import atomic_csv

WEATHER_FIELDS=['utc_hour','temperature_c','cloud_percent','shortwave_wm2','wind_kmh','precip_mm','source','kind']
VINTAGE_FIELDS=['issued_at','valid_utc_hour','lead_hours','provider','kind','temperature_c','cloud_percent','shortwave_wm2','predicted_load_kwh','predicted_heat_kwh','predicted_solar_kwh','model_version']
PROVENANCE_FIELDS=['utc_hour','field','source','quality','retrieved_at']

def load_weather(root):
    path=Path(root)/'weather.csv'
    if not path.exists():return {}
    with path.open(encoding='utf-8',newline='') as f:
        result={}
        for r in csv.DictReader(f):
            ts=int(r['utc_hour']);row=dict(r)
            for k in WEATHER_FIELDS[1:6]:
                row[k]=float(r[k]) if r.get(k,'')!='' else None
            result[ts]=row
        return result

def merge_weather(root,items):
    root=Path(root);root.mkdir(parents=True,exist_ok=True);existing=load_weather(root)
    for row in items:
        ts=int(row['utc_hour']);old=existing.get(ts)
        # A saved current analysis is provisional; a completed reanalysis can replace it.
        if old and old.get('kind')=='reanalysis' and row.get('kind')!='reanalysis':continue
        combined=dict(old or {},**{k:v for k,v in row.items() if v is not None})
        existing[ts]=combined
    atomic_csv(root/'weather.csv',WEATHER_FIELDS,[{k:existing[t].get(k,'') if existing[t].get(k) is not None else '' for k in WEATHER_FIELDS} for t in sorted(existing)])
    return existing

def append_vintages(root,rows):
    """Immutable issued/valid/provider keys; separate monthly files keep growth bounded."""
    root=Path(root);root.mkdir(parents=True,exist_ok=True);groups={}
    for row in rows:
        key=datetime.fromtimestamp(float(row['issued_at']),timezone.utc).strftime('%Y-%m')
        groups.setdefault(key,[]).append(row)
    count=0
    for month,items in groups.items():
        path=root/('forecasts-'+month+'.csv');keys=set()
        if path.exists():
            with path.open(encoding='utf-8',newline='') as f:
                for r in csv.DictReader(f):keys.add((r['issued_at'],r['valid_utc_hour'],r['provider'],r['kind']))
        exists=path.exists()
        with path.open('a',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=VINTAGE_FIELDS)
            if not exists:writer.writeheader()
            for r in items:
                row={k:str(r.get(k,'')) if r.get(k) is not None else '' for k in VINTAGE_FIELDS}
                key=tuple(row[k] for k in ('issued_at','valid_utc_hour','provider','kind'))
                if key in keys:continue
                writer.writerow(row);keys.add(key);count+=1
            f.flush();os.fsync(f.fileno())
    return count

def source_notes(root,notes):
    path=Path(root)/'provenance.csv';existing={}
    if path.exists():
        with path.open(encoding='utf-8',newline='') as f:
            for r in csv.DictReader(f):existing[(r['utc_hour'],r['field'])]=r
    for r in notes:
        existing[(str(r['utc_hour']),r['field'])]={k:str(r.get(k,'')) for k in PROVENANCE_FIELDS}
    atomic_csv(path,PROVENANCE_FIELDS,[existing[k] for k in sorted(existing)])

def coverage(root):
    root=Path(root);weather=load_weather(root)
    paths=sorted(root.glob('forecasts-*.csv'));counts={};errors=[];scores={}
    for path in paths:
        with path.open(encoding='utf-8',newline='') as f:
            for r in csv.DictReader(f):
                key=r['provider']+':'+r['kind'];counts[key]=counts.get(key,0)+1
                actual=weather.get(int(r['valid_utc_hour']))
                if actual and actual.get('temperature_c') is not None and r.get('temperature_c'):
                    lead=float(r.get('lead_hours') or 0)
                    if lead>=12 and r['kind']=='archived_fixed_lead_24h':errors.append(abs(float(r['temperature_c'])-actual['temperature_c']))
                    if lead>=1:
                        bucket='1-6h' if lead<6 else '6-18h' if lead<18 else '18-30h' if lead<30 else '30h+'
                        score=scores.setdefault((key,bucket),dict(errors=[],cloud=[],hours=set()))
                        score['errors'].append(abs(float(r['temperature_c'])-actual['temperature_c']))
                        score['hours'].add(r['valid_utc_hour'])
                        if actual.get('cloud_percent') is not None and r.get('cloud_percent') not in ('',None):
                            score['cloud'].append(abs(float(r['cloud_percent'])-actual['cloud_percent']))
    return dict(weather_hours=len(weather),forecast_rows=counts,
        archived_weather_comparisons=len(errors),temperature_forecast_mae_c=round(sum(errors)/len(errors),2) if errors else None,
        scores_by_source=[dict(source=k[0],lead=k[1],comparisons=len(v['errors']),unique_hours=len(v['hours']),
            temperature_mae_c=round(sum(v['errors'])/len(v['errors']),2),
            cloud_mae_percent=round(sum(v['cloud'])/len(v['cloud']),1) if v['cloud'] else None) for k,v in scores.items()],
        weather_source_note='Regional reanalysis is an estimate; on-site temperature is preferred for the energy model',
        files=['hourly.csv','daily.csv','yearly.csv','weather.csv','provenance.csv']+[p.name for p in paths])

def load_vintages(root):
    rows=[]
    for path in sorted(Path(root).glob('forecasts-*.csv')):
        with path.open(encoding='utf-8',newline='') as f:rows.extend(csv.DictReader(f))
    return rows
