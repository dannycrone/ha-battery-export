"""Portable full learning backup: energy, weather, vintages and provenance."""
from pathlib import Path
import csv,io,json,re,shutil,tempfile,zipfile
from datetime import datetime,timezone
from .archive import FIELDS,read_archive,import_archive,atomic_csv
from .heating_context import FIELDS as CONTEXT_FIELDS,load_context,merge_context,validate_rows
from .heat_reconstruction import FIELDS as RECON_FIELDS
from .history_data import WEATHER_FIELDS,VINTAGE_FIELDS,PROVENANCE_FIELDS,merge_weather,load_weather,append_vintages,source_notes

def allowed(name):
    if name in ('demand-attribution.csv','demand-daily.csv','demand-attribution.json','dispatch-journal.jsonl','event-estimates.json'):return True
    return name in ('hourly.csv','daily.csv','yearly.csv','weather.csv','provenance.csv','station_daily.csv','history_import.json','metadata.json','heating-context.csv','ashp-reconstruction.csv','heating-import.json','source-audit.json','ml-report.json','reconstruction-info.json') or bool(re.fullmatch(r'forecasts-\d{4}-\d{2}\.csv',name))

def make_backup(root):
    root=Path(root);dest=root/'learning-backup.zip';tmp=dest.with_suffix('.tmp')
    with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.iterdir()):
            if p.is_file() and allowed(p.name) and p.name!='metadata.json':z.write(p,p.name)
        z.writestr('metadata.json',json.dumps({'schema_version':1,'created_utc':datetime.now(timezone.utc).isoformat(),
            'archive':'battery_export','notes':'Forecast provider/kind and provenance distinguish observations, reanalysis, archived runs and live predictions.'}))
    tmp.replace(dest);return dest

def read_rows(data,fields):
    reader=csv.DictReader(io.StringIO(data.decode('utf-8-sig')))
    if reader.fieldnames!=fields:raise ValueError('Unexpected learning CSV schema')
    rows=list(reader)
    if any(None in row or any(v is None for v in row.values()) for row in rows):raise ValueError('Incomplete CSV record')
    return rows

def restore_backup(root,payload,tz):
    root=Path(root);validated={}
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        if sum(i.file_size for i in z.infolist())>100*1024*1024:raise ValueError('Expanded backup exceeds 100 MB')
        for i in z.infolist():
            if Path(i.filename).name!=i.filename or not allowed(i.filename) or i.is_dir():raise ValueError('Unexpected backup member')
            if i.filename in validated:raise ValueError('Duplicate backup member')
            validated[i.filename]=z.read(i)
    if 'hourly.csv' not in validated:raise ValueError('Backup needs hourly.csv')
    # Validate everything before writing any authoritative file.
    hourly=read_rows(validated['hourly.csv'],FIELDS)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        (Path(tmp)/'hourly.csv').write_bytes(validated['hourly.csv']);read_archive(tmp)
    weather=read_rows(validated['weather.csv'],WEATHER_FIELDS) if 'weather.csv' in validated else []
    forecasts=[]
    for name,data in validated.items():
        if name.startswith('forecasts-'):forecasts.extend(read_rows(data,VINTAGE_FIELDS))
    from math import isfinite
    for row in weather:
        int(row['utc_hour'])
        for key in WEATHER_FIELDS[1:6]:
            if row[key]!='' and not isfinite(float(row[key])):raise ValueError('Nonfinite weather value')
    for row in forecasts:
        float(row['issued_at']);int(row['valid_utc_hour']);float(row['lead_hours'])
        for k in ('temperature_c','cloud_percent','shortwave_wm2','predicted_load_kwh','predicted_heat_kwh','predicted_solar_kwh'):
            if row[k]!='' and not isfinite(float(row[k])):raise ValueError('Nonfinite forecast value')
    notes=read_rows(validated['provenance.csv'],PROVENANCE_FIELDS) if 'provenance.csv' in validated else []
    station_fields=['date','load_kwh','solar_kwh','import_kwh','export_kwh','battery_charge_kwh','battery_discharge_kwh','source','quality']
    station=read_rows(validated['station_daily.csv'],station_fields) if 'station_daily.csv' in validated else []
    context=validate_rows(read_rows(validated['heating-context.csv'],CONTEXT_FIELDS)) if 'heating-context.csv' in validated else []
    reconstruction=read_rows(validated['ashp-reconstruction.csv'],RECON_FIELDS) if 'ashp-reconstruction.csv' in validated else []
    for row in reconstruction:
        if int(row['utc_hour'])%3600:raise ValueError('Reconstruction hour must align')
        for k in ('ashp_estimated_kwh','lower_kwh','upper_kwh'):
            if not isfinite(float(row[k])) or not 0<=float(row[k])<=40:raise ValueError('Invalid reconstructed energy')
    for name in ('heating-import.json','source-audit.json','ml-report.json','reconstruction-info.json'):
        if name in validated:json.loads(validated[name])
    for name in ('demand-attribution.json','event-estimates.json'):
        if name in validated:json.loads(validated[name])
    if 'dispatch-journal.jsonl' in validated:
        for line in validated['dispatch-journal.jsonl'].decode('utf-8').splitlines():
            row=json.loads(line)
            if row.get('mode') not in ('Ordinary','Manual','Axle') or not isfinite(float(row['start'])) or not isfinite(float(row['end'])):raise ValueError('Invalid dispatch journal')
    if 'demand-attribution.csv' in validated:
        from .demand_attribution import FIELDS as DEMAND_FIELDS
        read_rows(validated['demand-attribution.csv'],DEMAND_FIELDS)
    backup=root.parent/'backups'/('battery-export-data-before-restore-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    shutil.copytree(root,backup)
    staged=root/'restored-bundle-hourly.csv';staged.write_bytes(validated['hourly.csv'])
    _,info=import_archive(root,staged.name,tz)
    current=load_weather(root)
    if weather:merge_weather(root,[{k:(float(v) if k in WEATHER_FIELDS[1:6] and v!='' else v) for k,v in r.items()} for r in weather if int(r['utc_hour']) not in current])
    if forecasts:append_vintages(root,forecasts)
    if notes:
        # Existing provenance wins, matching existing hourly readings.
        path=root/'provenance.csv';old=[]
        if path.exists():
            with path.open(encoding='utf-8',newline='') as f:old=list(csv.DictReader(f))
        source_notes(root,notes+old)
    if station:
        path=root/'station_daily.csv';by_date={r['date']:r for r in station}
        if path.exists():
            with path.open(encoding='utf-8',newline='') as f:
                for r in csv.DictReader(f):by_date[r['date']]=r
        atomic_csv(path,station_fields,[by_date[k] for k in sorted(by_date)])
    if context:
        current_context=load_context(root)
        combined=[dict(r,**{k:v for k,v in current_context.get(int(r['utc_hour']),{}).items() if v is not None}) for r in context]
        merge_context(root,combined)
    if reconstruction:
        path=root/'ashp-reconstruction.csv';by_hour={r['utc_hour']:r for r in reconstruction}
        if path.exists():
            with path.open(encoding='utf-8',newline='') as f:
                for r in csv.DictReader(f):by_hour[r['utc_hour']]=r
        atomic_csv(path,RECON_FIELDS,[by_hour[k] for k in sorted(by_hour,key=int)])
    # Informational reports are retained, but never grant dispatch permission.
    for name in ('demand-attribution.csv','demand-daily.csv','demand-attribution.json','dispatch-journal.jsonl','event-estimates.json'):
        if name in validated and not (root/name).exists():(root/name).write_bytes(validated[name])
    for name in ('heating-import.json','source-audit.json','ml-report.json','reconstruction-info.json'):
        if name in validated and not (root/name).exists():(root/name).write_bytes(validated[name])
    return info
