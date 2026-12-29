"""Optional forecast observer. No dispatch callbacks, service calls or learner writes."""
from datetime import timedelta
import json
import logging
from pathlib import Path
from statistics import mean

from .shadow import WEEK, compare, actual
from .logic import cheap_window

_LOG = logging.getLogger(__name__)


def inputs(hass):
    keys = ['select.dhw_mode', 'sensor.dhw_temperature']
    for zone in ('upstairs','downstairs'):
        keys.extend([f'switch.{zone}_heating_enable',f'sensor.{zone}_thermostat_temperature',
                     f'number.{zone}_comfort_temperature',f'number.{zone}_eco_temperature'])
    for zone in ('downstairs','upstairs','dhw_dhw','heat_pump_heat_pump'):
        keys.extend(f'sensor.{zone}_schedule_{day}_decoded' for day in WEEK)
    return {key: state.state for key in keys if (state := hass.states.get(key)) is not None}


def run(root, now, end, rows, archive, context, weather, states, count, recency, bad):
    path = root/'shadow-validation.json'
    data = json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
    pending = data.setdefault('pending',{})
    completed = data.setdefault('completed',[])
    # No scoring partial days or duplicate overlapping starts within an hour.
    for key,item in list(pending.items()):
        if item['end']+3600 > now.timestamp():
            continue
        y = actual(archive,item['parts'])
        if y is not None:
            completed.append(dict(key=key, hour=item['hour'], actual=round(y,3),
                                  **{k:item[k] for k in ('hybrid','production','analog')}))
            del pending[key]
        elif item['end']+3*86400 < now.timestamp():
            del pending[key]
    del completed[:-126]
    schedules = data.setdefault('schedules',{})
    today = str(now.date())
    schedules[today] = {k:v for k,v in states.items() if 'schedule_' in k or k.startswith(('switch.','number.','select.'))}
    for day in sorted(schedules)[:-60]:
        del schedules[day]
    report = dict(status='Cheap window' if not end else 'Waiting for complete forecast')
    if end and rows and archive:
        hour = min((8,17,20),key=lambda h:abs(h-now.hour))
        history = data.get('seed',{}).get(str(hour),[]) + [
            [x['production'],x['analog'],x['actual']] for x in completed if x['hour']==hour]
        result = compare(now,end,rows,archive,context,weather,states,history[-42:],
                         count,recency,bad,schedules)
        if result:
            key = f'{today}-{hour}'
            if (now.hour == hour and now.minute<15) or not data.get('first'):
                if not data.get('first') and (now.hour != hour or now.minute>=15):
                    key += '-initial'
                    hour = -1
                pending.setdefault(key,dict(result,hour=hour))
                data['first'] = True
            report = {k:v for k,v in result.items() if k!='parts'}
            report.update(status='Shadow only',history_windows=len(history[-42:]))
    report.update(scored=len(completed),pending=len(pending))
    if completed:
        for k in ('production','analog','hybrid'):
            report[k+'_mae'] = round(mean(abs(x[k]-x['actual']) for x in completed),3)
    data['latest'] = report
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data),encoding='utf8')
    tmp.replace(path)
    return report


async def attach(ctrl):
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.util import dt as dt_util
    hass = ctrl.hass
    root = Path(hass.config.path('battery_export_data'))
    if not await hass.async_add_executor_job((root/'shadow-validation.json').is_file):
        return
    ctrl.shadow_report = dict(status='Waiting for first comparison')
    busy = False
    last = 0
    async def observe(_):
        nonlocal busy,last
        now = dt_util.now()
        learner = ctrl.learner
        if (busy or ctrl.stopping or learner.busy or not learner.rows_cache or
                not learner.ml_archive or now.timestamp()-last<580):
            return
        busy = True
        try:
            active, window = cheap_window(now,ctrl.settings)
            key,rows = learner.rows_cache
            current = (now.timestamp()-learner.weather_at<7200 and
                       abs(now.timestamp()-key[0]*60)<180 and rows and
                       rows[0].get('model_family') and (ctrl.plan.get('household_forecast') or {}).get('prediction_engine','').startswith('Metered'))
            result = await hass.async_add_executor_job(
                run,root,now,window[0] if window and not active else None,
                rows if current else [],learner.ml_archive,learner.ml_context,learner.ml_weather,
                inputs(hass),ctrl.settings['similar_day_count'],ctrl.settings['learning_recency_days'],
                tuple(learner.source_quality.get('inconsistent_days',[])))
            if not ctrl.stopping:
                ctrl.shadow_report = result
            if current or active:
                last = now.timestamp()
        except Exception as err:
            last = now.timestamp()
            ctrl.shadow_report = dict(status='Observer unavailable',error=type(err).__name__)
            _LOG.exception('Shadow forecast failed')
        finally:
            busy = False
    ctrl.unsubs.append(async_track_time_interval(hass,observe,timedelta(seconds=60)))
