"""Regional reanalysis and genuine fixed-lead archived forecasts, kept distinct."""
from .settings import default_history_start
from datetime import datetime,timedelta,timezone
from pathlib import Path
from .history_data import merge_weather,append_vintages,coverage

def parse_weather(payload):
    h=payload.get('hourly',{});rows=[]
    mapping={'temperature_2m':'temperature_c','cloud_cover':'cloud_percent','shortwave_radiation':'shortwave_wm2','wind_speed_10m':'wind_kmh','precipitation':'precip_mm'}
    for i,t in enumerate(h.get('time',[])):
        row={out:h.get(key,[])[i] if i<len(h.get(key,[])) else None for key,out in mapping.items()}
        if row['temperature_c'] is None:continue
        rows.append(dict(utc_hour=int(t),source='open_meteo_regional',kind='reanalysis',**row))
    return rows

def parse_previous_runs(payload):
    h=payload.get('hourly',{});rows=[]
    for i,t in enumerate(h.get('time',[])):
        def value(key):
            a=h.get(key+'_previous_day1',[]);return a[i] if i<len(a) else None
        temp=value('temperature_2m')
        if temp is None:continue
        rows.append(dict(issued_at=int(t)-86400,valid_utc_hour=int(t),lead_hours=24,
            provider='open_meteo_ecmwf_ifs025',kind='archived_fixed_lead_24h',
            temperature_c=temp,cloud_percent=value('cloud_cover'),shortwave_wm2=value('shortwave_radiation'),
            predicted_load_kwh='',predicted_heat_kwh='',predicted_solar_kwh='',model_version='weather_provider_archive'))
    return rows

async def refresh_weather_history(ctrl,full=False):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
    from homeassistant.util import dt as dt_util
    import aiohttp
    root=Path(ctrl.hass.config.path('battery_export_data'))
    exists=await ctrl.hass.async_add_executor_job((root/'weather.csv').exists)
    end=dt_util.now().date()-timedelta(days=1)
    start=datetime.fromisoformat(ctrl.config.get('history_start',default_history_start())).date() if full or not exists else end-timedelta(days=20)
    base=dict(latitude=round(ctrl.hass.config.latitude,1),longitude=round(ctrl.hass.config.longitude,1),
        start_date=str(start),end_date=str(end),timezone='GMT',timeformat='unixtime')
    session=async_get_clientsession(ctrl.hass)
    requests=[('https://archive-api.open-meteo.com/v1/archive',dict(base,hourly='temperature_2m,cloud_cover,shortwave_radiation,wind_speed_10m,precipitation'),False),
        ('https://previous-runs-api.open-meteo.com/v1/forecast',dict(base,hourly='temperature_2m_previous_day1,cloud_cover_previous_day1,shortwave_radiation_previous_day1',models='ecmwf_ifs025'),True)]
    errors=[]
    for url,args,forecast in requests:
        try:
            async with session.get(url,params=args,timeout=aiohttp.ClientTimeout(total=90)) as response:
                response.raise_for_status();payload=await response.json()
            rows=parse_previous_runs(payload) if forecast else parse_weather(payload)
            if not rows:raise ValueError('No valid historical weather rows')
            async with ctrl.learner.archive_lock:
                await ctrl.hass.async_add_executor_job(append_vintages if forecast else merge_weather,root,rows)
        except Exception as err:errors.append(type(err).__name__)
    ctrl.learner.weather_history_error=', '.join(errors)
    ctrl.learner.history_coverage=await ctrl.hass.async_add_executor_job(coverage,root)
