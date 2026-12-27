"""Native recorder/weather orchestration; prediction vintages persist locally."""
from datetime import timedelta, datetime
import time
import asyncio
from homeassistant.util import dt as dt_util
from .learning import build_learning, timeline, window_prediction, indexed
from .logic import cheap_window
from .archive import update_archive, archive_training
from .history_data import load_weather,append_vintages,merge_weather,coverage,load_vintages
from .weather_history import refresh_weather_history
from .seasonal import attach_seasonal
from . import ml_runtime

class Learner:
    def __init__(self,ctrl):
        self.ctrl=ctrl;self.model=None;self.weather=[];self.weather_at=0
        self.error='';self.forecasts={};self.windows={};self.solar_scores=[];self.live_scores=[]
        self.busy=False;self.last_bias=0
        self.archive_lock=asyncio.Lock()
        self.history_coverage={};self.weather_history_error=''
        self.rows_cache=None
        self.ml_archive={};self.ml_context={};self.ml_weather={}
        self.ml_error='';self.context_info={};self.reconstruction={};self.source_quality={};self.collected_at=0
        self.raw_archive={};self.attribution={};self.auxiliary_backfilled=False

    def restore(self,data):
        for k in ('model','forecasts','windows','solar_scores','live_scores'):
            if k in data: setattr(self,k,data[k])

    def data(self):
        return {k:getattr(self,k) for k in ('model','forecasts','windows','solar_scores','live_scores')}

    async def train(self,start,end):
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.statistics import statistics_during_period
        c=self.ctrl
        ids=[c.config.get('load_energy_source','sensor.hanchu_inverter_load_energy_today'),
             c.config.get('heat_energy_source','sensor.energy_phase_1_ashp_energy'),
             c.config.get('temperature_source','sensor.ecomax360i_outdoor_temperature_2'),
             c.config.get('solar_energy_source','sensor.hanchu_inverter_solar_energy_today')]
        extra=['sensor.hanchu_inverter_grid_import_today','sensor.hanchu_inverter_grid_export_today',
               'sensor.hanchu_inverter_battery_charge_today','sensor.hanchu_inverter_battery_discharge_today']
        # Initial backfill asks for a year; thereafter overlapping three-day repair.
        archive_start=end-timedelta(days=365)
        if c.archive_info.get('to_date'):
            last=datetime.fromisoformat(c.archive_info['to_date']).replace(tzinfo=dt_util.DEFAULT_TIME_ZONE)
            archive_start=min(end-timedelta(days=3),last-timedelta(days=2))
        data=await get_instance(c.hass).async_add_executor_job(statistics_during_period,
            c.hass,dt_util.as_utc(archive_start),dt_util.as_utc(end),set(ids+extra),'hour',None,{'change','mean'})
        fields=['load_kwh','ashp_kwh','outdoor_mean_c','solar_kwh','import_kwh','export_kwh','battery_charge_kwh','battery_discharge_kwh']
        maps={field:indexed(data.get(source,[]),'mean' if field=='outdoor_mean_c' else 'change',-30 if field=='outdoor_mean_c' else 0,45 if field=='outdoor_mean_c' else 40) for field,source in zip(fields,ids+extra)}
        async with self.archive_lock:
            archive,c.archive_info=await c.hass.async_add_executor_job(update_archive,
                c.hass.config.path('battery_export_data'),maps,dt_util.DEFAULT_TIME_ZONE,self.forecasts)
        # All reliable seasons remain eligible. Similarity and soft age weights
        # adapt to changes without deleting older seasonal examples.
        await ml_runtime.collect(self)
        archive=self.ml_archive
        args=archive_training(archive)
        model=await c.hass.async_add_executor_job(build_learning,*args,dt_util.DEFAULT_TIME_ZONE,
                                               c.hass.config.latitude,c.hass.config.longitude)
        await refresh_weather_history(c)
        root=c.hass.config.path('battery_export_data')
        weather=await c.hass.async_add_executor_job(load_weather,root)
        vintages=await c.hass.async_add_executor_job(load_vintages,root)
        model=await c.hass.async_add_executor_job(attach_seasonal,model,archive,weather,dt_util.DEFAULT_TIME_ZONE,vintages)
        try:
            model=await ml_runtime.prepare(self,model,archive,weather,vintages)
            self.ml_error=''
        except Exception as err:
            self.ml_error=type(err).__name__+': '+str(err)[:120]
            c.add_log('Nonlinear model unavailable; conservative fallback retained: '+self.ml_error)
        self.history_coverage=await c.hass.async_add_executor_job(coverage,root)
        # Score only forecasts issued before their target; never use refitted hindsight.
        full_args=archive_training(archive)
        load=indexed(full_args[0]);solar=indexed(full_args[3],high=15)
        for key,r in list(self.forecasts.items()):
            ts=int(key)
            if ts not in solar or ts+3600>end.timestamp(): continue
            self.solar_scores.append(dict(day=str(datetime.fromtimestamp(ts,dt_util.DEFAULT_TIME_ZONE).date()),
                actual=solar[ts],predicted=r['solar'],family=r.get('family','1.3.0')))
            del self.forecasts[key]
        # Keep cumulative scored history; reporting distinguishes daylight/night.
        for key,w in list(self.windows.items()):
            if w['end']>end.timestamp(): continue
            total=0;valid=True
            for ts,f in w['parts']:
                if int(ts) not in load: valid=False;break
                total+=load[int(ts)]*f
            self.live_scores.append(dict(day=key,actual=round(total,3),expected=w['expected'],
                valid=valid,cheap_start=w['cheap_start'],family=w.get('family','1.3.0'),
                remaining_hours=w.get('remaining_hours'),local_start_minute=w.get('local_start_minute')))
            del self.windows[key]
        self.model=model
        c.add_log(f'Weather learning updated: {model["hours_count"]} matched hours; {len(self.live_scores)} forward windows scored')

    async def refresh(self,now=None):
        if self.busy:return
        self.busy=True
        try:
            c=self.ctrl
            if self.model and self.model.get('ml'):
                await ml_runtime.collect(self)
            source=c.config.get('weather_source','weather.forecast_home')
            state=c.hass.states.get(source)
            if not state or state.state in ('unknown','unavailable') or state.attributes.get('temperature_unit')!='°C':
                raise ValueError('Weather source unavailable or not Celsius')
            response=await c.hass.services.async_call('weather','get_forecasts',
                {'entity_id':source,'type':'hourly'},blocking=True,return_response=True)
            weather=response.get(source,{}).get('forecast',[])
            if not weather: raise ValueError('No hourly weather forecast')
            # Providers may begin at the next full hour. Use the current weather
            # observation for the current partial hour, never interpolate a gap.
            current=int(time.time()//3600)*3600
            if not any(datetime.fromisoformat(w['datetime']).timestamp()==current for w in weather):
                stamp=getattr(state,'last_reported',state.last_updated).timestamp()
                if -5<=time.time()-stamp<=7200 and isinstance(state.attributes.get('temperature'),(int,float)):
                    weather=[dict(datetime=datetime.fromtimestamp(current,dt_util.UTC).isoformat(),
                        temperature=state.attributes['temperature'],cloud_coverage=state.attributes.get('cloud_coverage',100))]+weather
            self.weather=weather;self.weather_at=time.time();self.error=''
            rows=self.rows(dt_util.now())
            issued=int(time.time());root=c.hass.config.path('battery_export_data')
            snapshots=[dict(issued_at=issued,valid_utc_hour=int(r['ts']),lead_hours=round((r['ts']-issued)/3600,3),
                provider='ha:'+source,kind='issued_live',temperature_c=r['temperature'],cloud_percent=r['cloud'],
                shortwave_wm2=r.get('radiation') if r.get('radiation') is not None else '',
                predicted_load_kwh=round(r['load'],4),predicted_heat_kwh=round(r['heat'],4),
                predicted_solar_kwh=round(r['solar'],4),model_version=r.get('model_family','1.3.0')) for r in rows if r['ts']>issued]
            current_weather=dict(utc_hour=current,temperature_c=state.attributes.get('temperature'),
                cloud_percent=state.attributes.get('cloud_coverage'),wind_kmh=state.attributes.get('wind_speed'),
                source='ha:'+source,kind='current_analysis')
            async with self.archive_lock:
                await c.hass.async_add_executor_job(append_vintages,root,snapshots)
                await c.hass.async_add_executor_job(merge_weather,root,[current_weather])
            for r in rows:
                # Earliest available >=1h lead; immutable vintage, maximum 48h.
                if 3600<=r['ts']-time.time()<=48*3600:
                    self.forecasts.setdefault(str(int(r['ts'])),dict(solar=r['solar'],cloud=r['cloud'],temperature=r['temperature'],issued=time.time(),family=r.get('model_family','1.3.0')))
            cutoff=time.time()-10*86400
            self.forecasts={k:v for k,v in self.forecasts.items() if int(k)>=cutoff}
            await c.save()
        except Exception as err:
            self.error=type(err).__name__+': '+str(err)[:140]
        finally:
            self.busy=False;self.ctrl.publish()

    def rows(self,now):
        if not self.model:return []
        c=self.ctrl;bias=0
        observed=c.hass.states.get(c.config.get('temperature_source','sensor.ecomax360i_outdoor_temperature_2'))
        try:
            stamp=getattr(observed,'last_reported',observed.last_updated).timestamp()
            if -5<=time.time()-stamp<1800:
                current=next(w for w in self.weather if datetime.fromisoformat(w['datetime']).timestamp()<=now.timestamp()<datetime.fromisoformat(w['datetime']).timestamp()+3600)
                bias=max(-5,min(5,float(observed.state)-float(current['temperature'])))
        except (AttributeError,ValueError,TypeError,StopIteration,KeyError):pass
        self.last_bias=round(bias,2)
        key=(int(now.timestamp()//60),round(bias,1),id(self.model),self.weather_at,
             c.settings.get('learning_recency_days',180),c.settings.get('similar_day_count',24))
        if self.rows_cache and self.rows_cache[0]==key:return self.rows_cache[1]
        rows=timeline(self.model,self.weather,now,dt_util.DEFAULT_TIME_ZONE,
                        c.hass.config.latitude,c.hass.config.longitude,bias,
                        c.settings.get('learning_recency_days',180),c.settings.get('similar_day_count',24))
        if self.model.get('ml') and self.ml_archive:
            rows=ml_runtime.rows(self,rows,now)
        self.rows_cache=(key,rows)
        return rows

    def predict(self,now,historical,percentile_choice):
        if not self.ctrl.settings.get('weather_learning',True):return historical
        try:
            if not self.model or time.time()-self.weather_at>7200:return historical
            age=(now.date()-datetime.fromisoformat(self.model['to_date']).date()).days
            if not 0<=age<=8:return historical
            rows=self.rows(now)
            result=window_prediction(self.model,rows,now,self.ctrl.settings,historical,
                                     percentile_choice,self.live_scores,self.solar_scores)
            if result:
                # One independent reserve window per local day, at scheduled start.
                start=dt_util.parse_time(self.ctrl.settings['export_start'])
                current=now.hour*60+now.minute;scheduled=start.hour*60+start.minute
                key=str(now.date())
                active,next_window=cheap_window(now,self.ctrl.settings)
                if scheduled<=current<scheduled+15 and not active and next_window and key not in self.windows and not any(x['day']==key for x in self.live_scores):
                    end=next_window[0];parts=[]
                    for r in rows:
                        f=max(0,min(end,r['ts']+3600)-max(now.timestamp(),r['ts']))/3600
                        if f:parts.append((r['ts'],f))
                    self.windows[key]=dict(end=end,parts=parts,expected=result['expected_kwh'],cheap_start=self.ctrl.settings['cheap_start'],family='1.5.0' if result.get('prediction_engine')=='Metered nonlinear/weekday model' else '1.3.0',
                        remaining_hours=round((end-now.timestamp())/3600,3),local_start_minute=current+now.second/60)
                    self.ctrl.store.async_delay_save(self.ctrl.data,30)
            return result or historical
        except Exception as err:
            self.error=type(err).__name__+': '+str(err)[:140]
            return historical

    def diagnostics(self):
        m=self.model or {}
        rows=self.rows(dt_util.now()) if time.time()-self.weather_at<=7200 else []
        sun=[x for x in self.solar_scores if x['predicted']>.15]
        return dict(status='Learning' if rows else 'Historical fallback',error=self.error or 'None',
            trained_through=m.get('to_date'),matched_hours=m.get('hours_count',0),
            validation=m.get('validation'),weather_updated=self.weather_at,
            temperature_bias_c=self.last_bias,live_validation_days=len({r['day'] for r in self.live_scores if r['valid']}),
            solar_validation_hours=len(sun),solar_night_hours=len(self.solar_scores)-len(sun),
            solar_validation_days=len({x['day'] for x in sun}),seasonal=m.get('seasonal',{}),
            history_coverage=self.history_coverage,weather_history_error=self.weather_history_error or 'None',
            ml=ml_runtime.diagnostics(self),heating_context=self.context_info,heat_reconstruction=self.reconstruction,source_quality=self.source_quality,demand_attribution=self.attribution,
            next_24h=[{k:round(v,3) if isinstance(v,float) else v for k,v in r.items() if k not in ('analog_samples','similar_days')} for r in rows[:25]],
            forward_scores=self.live_scores[-7:])
