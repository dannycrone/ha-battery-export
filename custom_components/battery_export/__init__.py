"""Standalone Hanchu export controller. All writes pass through one arbiter."""
from __future__ import annotations
import asyncio
from collections import deque
from datetime import datetime, timedelta
import logging
import math
import json
from pathlib import Path
import time as clock
import voluptuous as vol
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback, SupportsResponse
from homeassistant.helpers import discovery
from homeassistant import config_entries
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from .settings import DOMAIN, SETTINGS, SOURCES, CALIBRATION_SETTINGS, VERSION, default_history_start
from .logic import decide, cheap_window, protect_until
from .historical import build_model, forecast
from .learner_runtime import Learner
from .archive import import_archive, read_archive, archive_training
from .archive_api import ArchiveView
from .cloud_history import CloudHistory
from .event_accounting import EventMeter

_LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = vol.Schema({vol.Optional(DOMAIN): vol.Schema({
    vol.Optional('sources', default={}): dict,
    vol.Optional('inverter_sn', default=''): str,
    vol.Optional('load_energy_source', default='sensor.hanchu_inverter_load_energy_today'): str,
    vol.Optional('heat_energy_source', default='sensor.energy_phase_1_ashp_energy'): str,
    vol.Optional('temperature_source', default='sensor.ecomax360i_outdoor_temperature_2'): str,
    vol.Optional('solar_energy_source', default='sensor.hanchu_inverter_solar_energy_today'): str,
    vol.Optional('weather_source', default='weather.forecast_home'): str,
    vol.Optional('history_start', default=default_history_start): str,
    vol.Optional('ev_energy_source', default=''): str,
    vol.Optional('laundry_energy_source', default='sensor.energy_phase_1_laundry_energy'): str,
    vol.Optional('ev_soc_source', default=''): str,
    vol.Optional('ev_power_source', default=''): str,
    vol.Optional('ev_meter_power_source', default=''): str,
    vol.Optional('ev_state_source', default=''): str,
})}, extra=vol.ALLOW_EXTRA)

async def async_setup(hass, config):
    if DOMAIN in config:
        hass.async_create_task(hass.config_entries.flow.async_init(DOMAIN,
            context={'source':config_entries.SOURCE_IMPORT},data=config[DOMAIN]))
    return True

async def async_setup_entry(hass, entry):
    if DOMAIN in hass.data:
        return False  # A single arbiter/inverter installation, never two controllers.
    merged={**entry.data,**entry.options}
    merged['sources']={**entry.data.get('sources',{}),**entry.options.get('sources',{})}
    ctrl = Controller(hass, merged)
    ctrl.entry_id=entry.entry_id
    hass.data[DOMAIN] = ctrl
    await ctrl.load()
    if not hass.data.get(DOMAIN+'_static'):
        from homeassistant.components.http import StaticPathConfig
        await hass.http.async_register_static_paths([StaticPathConfig('/battery_export_static',str(Path(__file__).parent/'frontend'),False)])
        hass.data[DOMAIN+'_static']=True
    # Update only this integration's existing resource after a Marketplace upgrade.
    # Native collection APIs preserve all unrelated resources and dashboard edits.
    try:
        from homeassistant.components.lovelace import LOVELACE_DATA
        ll=hass.data.get(LOVELACE_DATA)
        if ll and ll.resource_mode=='storage':
            await ll.resources.async_get_info()
            for item in ll.resources.async_items():
                url='/battery_export_static/battery-export-cards.js?v='+VERSION
                if item['url'].split('?')[0]=='/battery_export_static/battery-export-cards.js' and item['url']!=url:
                    await ll.resources.async_update_item(item['id'],{'url':url,'res_type':'module'})
    except Exception as err:
        _LOGGER.warning('Battery dashboard resource update failed: %s',err)
    if not hass.data.get(DOMAIN+'_setup_panel'):
        from homeassistant.components.panel_custom import async_register_panel
        await async_register_panel(hass,frontend_url_path='battery-export-setup',
            webcomponent_name='battery-export-setup',
            module_url='/battery_export_static/setup.js?v='+VERSION,
            require_admin=True)
        hass.data[DOMAIN+'_setup_panel']=True
    if DOMAIN+'_archive_view' not in hass.data:
        hass.data[DOMAIN+'_archive_view']=ArchiveView(ctrl)
        hass.http.register_view(hass.data[DOMAIN+'_archive_view'])
    else:hass.data[DOMAIN+'_archive_view'].ctrl=ctrl
    # Adopt the existing unique IDs through HA's registry API; keep every ID and
    # dashboard/automation consumer unchanged during YAML-to-config-entry migration.
    from homeassistant.helpers import entity_registry as er
    registry=er.async_get(hass)
    for item in list(registry.entities.values()):
        if item.platform==DOMAIN and item.config_entry_id is None:
            registry.async_update_entity(item.entity_id,config_entry_id=entry.entry_id)
    await hass.config_entries.async_forward_entry_setups(entry,['sensor','number','switch','select','time','text','button'])
    hass.services.async_register(DOMAIN, 'simulate', ctrl.simulate_service,
        supports_response=SupportsResponse.OPTIONAL, schema=vol.Schema({}))
    hass.services.async_register(DOMAIN, 'stop', ctrl.stop_service, schema=vol.Schema({}))
    hass.services.async_register(DOMAIN,'import_archive',ctrl.import_archive_service,
        schema=vol.Schema({vol.Required('filename'):str}))
    hass.services.async_register(DOMAIN,'backfill_history',ctrl.backfill_service,schema=vol.Schema({}))
    async def start(event=None):
        await ctrl.start()
        try:
            from .shadow_runtime import attach
            await attach(ctrl)
        except Exception:
            _LOGGER.exception('Optional forecast observer unavailable')
    if hass.is_running:
        await start()
    else:
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, start)
    ctrl.unsubs.append(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, ctrl.shutdown))
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    return True

async def _options_updated(hass,entry):
    await hass.config_entries.async_reload(entry.entry_id)

async def async_unload_entry(hass,entry):
    ctrl=hass.data.get(DOMAIN)
    if ctrl:await ctrl.shutdown()
    unloaded=await hass.config_entries.async_unload_platforms(entry,['sensor','number','switch','select','time','text','button'])
    if unloaded:
        hass.data.pop(DOMAIN,None)
        if hass.data.pop(DOMAIN+'_setup_panel',False):
            from homeassistant.components.frontend import async_remove_panel
            async_remove_panel(hass,'battery-export-setup')
        for name in ('simulate','stop','import_archive','backfill_history'):hass.services.async_remove(DOMAIN,name)
    return unloaded

class Controller:
    def __init__(self, hass, config):
        self.hass, self.config = hass, config
        self.sources = {**SOURCES, **config.get('sources',{})}
        self.store = Store(hass, 1, DOMAIN+'.controller')
        self.settings = {k:v[2] for k,v in SETTINGS.items()}
        self.lock = asyncio.Lock()
        self.session = None
        self.manual_end = self.override_end = self.protect_end = 0
        self.fault = ''
        self.last_command = self.last_confirmation = 'None'
        self.plan = {}
        self.log = deque(maxlen=35)
        self.profile = None
        self.learner = Learner(self)
        self.cloud_history = CloudHistory(self)
        self.archive_info = {}
        self.profile_error = ''
        self.refreshing_profile = False
        self.calibration_version = 0
        self.budgets = {}
        self.last_plan = self.last_finish = 0
        self.last_sample = None
        self.event_approval = ''
        self.event = {'available':False, 'reason':'Not connected'}
        self.unsubs = []
        self.stopping = False
        self.heartbeat = 0
        self.started = False
        self.startup_pending = False
        self.startup_at = 0
        self.startup_reason = ''
        self.startup_forecast_checked = False
        self.total_net_export = self.total_revenue = 0
        self.simulation_result = 'Not run'
        self.event_meter=EventMeter()

    async def load(self):
        self.startup_pending=True
        self.startup_at=clock.time()
        self.startup_reason='Waiting for fresh post-start inverter readings'
        self.startup_forecast_checked=False
        d = await self.store.async_load() or {}
        # Validate restored settings against the same supported entity bounds.
        for k,v in d.get('settings',{}).items():
            if k in SETTINGS:
                try:
                    self.settings[k] = self.validate(k,v)
                except (ValueError, TypeError):
                    pass
        # Preserve the validated saved choice. A new/malformed setting keeps the
        # default False; startup readiness is a separate command gate.
        self.session = d.get('session')
        self.override_end = d.get('override_end',0)
        self.protect_end = d.get('protect_end',0)
        self.log.extend(d.get('log',[]))
        self.calibration_version=d.get('calibration_version',0)
        if self.calibration_version<1:
            self.settings.update(CALIBRATION_SETTINGS)
            self.calibration_version=1
            self.add_log('Applied historical calibration: actual remaining-time forecast, no fixed 60% floor')
        self.budgets = d.get('budgets',{})
        self.fault = d.get('fault','')
        self.last_command = d.get('last_command','None')
        self.last_confirmation = d.get('last_confirmation','None')
        self.total_net_export = d.get('total_net_export',0)
        self.total_revenue = d.get('total_revenue',0)
        self.profile = d.get('profile')
        self.learner.restore(d.get('learner',{}))
        self.event_meter=EventMeter(d.get('event_ledger',{}))
        if (self.profile or {}).get('demand_scope')!='house_ex_ev_v1':
            self.profile=None
            self.learner.model=None
            self.learner.forecasts={};self.learner.windows={};self.learner.live_scores=[];self.learner.solar_scores=[]
            self.add_log('EV-separated demand scope: retraining required; old raw readings retained')
        self.archive_info=d.get('archive_info',{})
        if not self.profile:
            def initial_profile():
                path=Path(__file__).with_name('calibration_model.json')
                model=json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
                return model if model and model.get('demand_scope')=='house_ex_ev_v1' else None
            self.profile=await self.hass.async_add_executor_job(initial_profile)
        self.add_log('Restored export '+('enabled' if self.settings['enabled'] else 'disabled')+'; startup checks and owned-session reconciliation pending')
        await self.save()

    def data(self):
        return {k:getattr(self,k) for k in ('settings','session','override_end','protect_end',
            'profile','calibration_version','budgets','fault','last_command','last_confirmation','total_net_export','total_revenue')} | {'log':list(self.log),'learner':self.learner.data(),'archive_info':self.archive_info,'event_ledger':self.event_meter.ledger}

    async def save(self):
        await self.store.async_save(self.data())

    def publish(self):
        async_dispatcher_send(self.hass, DOMAIN+'_update')

    def add_log(self, message):
        self.log.append(dt_util.now().isoformat(timespec='seconds')+' '+message)
        self.store.async_delay_save(self.data, 30)

    @staticmethod
    def validate(key, value):
        spec = SETTINGS[key]
        kind = spec[0]
        if kind=='number':
            value = float(value)
            if not math.isfinite(value) or not spec[3] <= value <= spec[4]: raise ValueError(key)
        elif kind=='switch':
            if not isinstance(value,bool): raise ValueError(key)
        elif kind=='select':
            if value not in spec[3]: raise ValueError(key)
        elif kind=='time':
            from datetime import time as daytime
            value = daytime.fromisoformat(str(value)).isoformat()
        elif kind=='text':
            value = str(value).strip()
            if len(value)>200: raise ValueError(key)
            if key=='days' and any(x.strip() not in ('mon','tue','wed','thu','fri','sat','sun') for x in value.split(',')):
                raise ValueError('Use comma separated mon,tue,wed,thu,fri,sat,sun')
            if key.endswith('source') and value and not value.startswith(('sensor.','binary_sensor.')):
                raise ValueError('Use a real sensor entity id or leave blank')
        return value

    async def set_setting(self, key, value):
        value = self.validate(key,value)
        if key in ('axle_enabled','axle_auto') and value and self.settings['import_supplier']=='Intelligent Octopus Go':
            raise ValueError('Axle blocked while Intelligent Octopus Go is selected')
        protection_end=None
        if key=='protect_tonight':
            # Calculate before mutating: an invalid/disabled charging window
            # must not leave a partly enabled protection switch behind.
            protection_end=protect_until(dt_util.now(),self.settings) if value else 0
        elif key in ('cheap_start','cheap_end') and self.settings['protect_tonight'] and self.protect_end>clock.time():
            updated={**self.settings,key:value}
            try:
                protection_end=protect_until(dt_util.now(),updated)
            except ValueError:
                self.add_log('Charging window temporarily disabled; existing protection deadline retained')
        self.settings[key] = value
        if key=='import_supplier' and value=='Intelligent Octopus Go':
            self.settings['axle_enabled'] = self.settings['axle_auto'] = False
            self.event_approval = ''
        if protection_end is not None:
            self.protect_end=protection_end
            if protection_end>clock.time():
                self.add_log('Protect tonight until '+datetime.fromtimestamp(protection_end,dt_util.DEFAULT_TIME_ZONE).isoformat())
        if key=='enabled' and not value:
            self.manual_end = 0
        self.add_log(f'Setting {key} changed to {value}')
        await self.save()
        self.publish()
        if key in ('cheap_start','history_days'):
            await self.refresh_profile()
        await self.tick(force=True)

    async def start(self):
        if self.started: return
        self.started = True
        self.unsubs.append(async_track_time_interval(self.hass, self.periodic, timedelta(seconds=10)))
        self.unsubs.append(async_track_time_interval(self.hass, self.watchdog, timedelta(seconds=5)))
        self.unsubs.append(async_track_time_interval(self.hass, self.refresh_profile, timedelta(hours=12)))
        self.unsubs.append(async_track_time_interval(self.hass,self.learner.refresh,timedelta(minutes=30)))
        self.unsubs.append(async_track_state_change_event(self.hass, list(self.sources.values()), self.source_changed))
        await self.tick(force=True)
        self.hass.async_create_task(self.refresh_profile())
        self.hass.async_create_task(self.cloud_history.run())

    async def refresh_profile(self, now=None):
        """Read native long-term statistics in recorder's executor; retain aggregates."""
        if self.refreshing_profile: return
        self.refreshing_profile=True
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period
            end=dt_util.start_of_local_day()
            start=end-timedelta(days=int(self.settings['history_days']))
            source=self.config.get('load_energy_source','sensor.hanchu_inverter_load_energy_today')
            rows=await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,self.hass,dt_util.as_utc(start),dt_util.as_utc(end),
                {source},'hour',None,{'change'})
            try:
                await self.learner.train(start,end)
                await self.learner.refresh()
            except Exception as err:
                self.learner.error=type(err).__name__+': '+str(err)[:150]
                self.add_log('Weather learning retained historical fallback: '+self.learner.error)
            archived=self.learner.ml_archive
            available=archive_training({ts:r for ts,r in archived.items() if start.timestamp()<=ts<end.timestamp()})[0]
            model=await self.hass.async_add_executor_job(build_model,available or rows.get(source,[]),dt_util.DEFAULT_TIME_ZONE,self.settings['cheap_start'])
            self.profile=model
            self.profile['demand_scope']='house_ex_ev_v1'
            self.profile['source']='Measured whole-house load minus measured EV charger energy; includes ASHP and other household use'
            self.profile_error=''
            self.add_log(f'Historical forecast refreshed: {model["complete_days"]} days through {model["to"]}')
            await self.save()
        except Exception as err:
            self.profile_error=type(err).__name__+': '+str(err)[:150]
            self.add_log('Historical refresh failed; last valid dated model retained: '+self.profile_error)
            _LOGGER.warning('Historical forecast refresh failed: %s',err)
        finally:
            self.refreshing_profile=False
            self.startup_forecast_checked=True
            self.publish()

    @callback
    def source_changed(self, event):
        # Re-evaluate safety promptly; starts still obey the planning/cooldown gates.
        self.hass.async_create_task(self.tick())

    async def periodic(self, now):
        await self.tick()

        # One representative grid sensor refreshes the shared Hanchu power
        # coordinator (grid, battery, timer and status). Never hold the arbiter
        # lock for polling. A refresh by itself is not confirmation.
        owner = self.session
        if (not owner or self.stopping or self.startup_pending or self.lock.locked()
                or owner.get('confirmed') or owner.get('stopping') or self.fault
                or not self.settings['enabled']):
            return
        elapsed = clock.time()-owner['issued']
        attempt = owner.get('confirmation_polls',0)
        if (attempt >= 2 or elapsed < (30,65)[attempt]
                or elapsed >= self.settings['confirmation_seconds']
                or clock.time() >= min(owner['deadline'],owner['expires'])-5):
            return
        owner['confirmation_polls'] = attempt+1
        try:
            await asyncio.wait_for(self.hass.services.async_call(
                'homeassistant','update_entity',{'entity_id':self.sources['grid']},
                blocking=True), timeout=12)
        except Exception as err:
            _LOGGER.warning('Confirmation sensor refresh failed: %s',type(err).__name__)
        if self.session is owner and not self.stopping:
            await self.tick()

    def read(self, key, numeric=True):
        state = self.hass.states.get(self.sources[key])
        if not state or state.state in ('unknown','unavailable','None',''):
            return None
        stamp = getattr(state,'last_reported',state.last_updated).timestamp()
        if not -5 <= clock.time()-stamp <= self.settings['freshness_seconds']:
            return None
        try:
            value = float(state.state) if numeric else state.state
            return value if not numeric or math.isfinite(value) else None
        except ValueError:
            return None

    def telemetry(self):
        t = {k:self.read(k) for k in ('soc','capacity','load','solar','battery','grid','remaining')}
        t['status'] = self.read('status',False)
        # A design-capacity sensor can be static. Cap it at installed size either way.
        raw = self.hass.states.get(self.sources['capacity'])
        try:
            t['capacity'] = min(float(raw.state),self.settings['capacity_kwh']) if raw else self.settings['capacity_kwh']
        except (ValueError,TypeError):
            t['capacity'] = self.settings['capacity_kwh']
        return t

    def observation(self,key):
        """Optional EV context, read only and never a dispatch dependency."""
        source=self.config.get(key,'')
        if not source:
            patterns={'ev_soc_source':('enyaq','_battery_state_of_charge'),
                'ev_power_source':('enyaq','_charging_power'),
                'ev_state_source':('enyaq','_charging_state'),
                'ev_meter_power_source':('myenergi_zappi_','_power_ct_internal_load')}
            contains,suffix=patterns[key]
            candidates=[st.entity_id for st in self.hass.states.async_all('sensor') if contains in st.entity_id and st.entity_id.endswith(suffix)]
            if len(candidates)!=1:return None
            source=candidates[0]
        st=self.hass.states.get(source)
        if not st or clock.time()-getattr(st,'last_reported',st.last_updated).timestamp()>1800:return None
        if st.state in ('unavailable','unknown','None'):return None
        if key=='ev_state_source':return st.state
        try:
            value=float(st.state)
            if not math.isfinite(value):return None
            if key=='ev_meter_power_source' and st.attributes.get('unit_of_measurement')=='kW':value*=1000
            return value
        except (ValueError,TypeError):return None

    def source_event(self):
        """Normalise official REST attributes or explicitly mapped community sensors.

        No guessed Axle IDs, API calls, registration or credentials. Poll-health uses
        last_reported; API updated_at is event revision time, not a heartbeat.
        """
        s = self.settings
        source = s['axle_source']
        if source:
            st = self.hass.states.get(source)
            if not st or st.state in ('unknown','unavailable'):
                return {'available':False,'reason':'Axle source unavailable'}
            attrs = st.attributes
            vals = [attrs.get('start_time'),attrs.get('end_time'),attrs.get('import_export')]
            stamps = [getattr(st,'last_reported',st.last_updated).timestamp()]
        elif all(s[k] for k in ('axle_start_source','axle_end_source','axle_direction_source')):
            sts = [self.hass.states.get(s[k]) for k in ('axle_start_source','axle_end_source','axle_direction_source')]
            if any(st is None or st.state in ('unknown','unavailable') for st in sts):
                return {'available':False,'reason':'Mapped Axle source unavailable'}
            vals = [st.state for st in sts]
            stamps = [getattr(st,'last_reported',st.last_updated).timestamp() for st in sts]
        else:
            return {'available':False,'reason':'Not connected; standalone operation available'}
        if any(clock.time()-stamp > s['event_freshness'] or stamp > clock.time()+5 for stamp in stamps):
            return {'available':False,'reason':'Axle source stale'}
        try:
            dates = [dt_util.parse_datetime(str(v)) for v in vals[:2]]
            if any(v is None or v.tzinfo is None for v in dates): raise ValueError()
            start,end = [v.timestamp() for v in dates]
            if not start < end or end-start>86400: raise ValueError()
        except (ValueError,TypeError,AttributeError):
            return {'available':False,'reason':'No valid scheduled event (or event cancelled)'}
        identity = f'{start}:{end}:{vals[2]}'
        return dict(available=True,start=start,end=end,direction=str(vals[2]).lower(),id=identity,
                    approved=s['axle_auto'] or self.event_approval==identity,simulated=False,
                    reason='Source connected; Self Dispatch must be confirmed in Axle')

    def account(self,t):
        """Integrate observed whole-property net export only while owning discharge.

        No interpolation through stale gaps, and no reward income invented.
        """
        st = self.hass.states.get(self.sources['grid'])
        if not self.session or t.get('grid') is None or not st:
            self.last_sample = None
            return
        stamp = getattr(st,'last_reported',st.last_updated).timestamp()
        export = max(0,-t['grid'])/1000
        if self.last_sample and stamp > self.last_sample[0]:
            elapsed = stamp-self.last_sample[0]
            if elapsed<=self.settings['freshness_seconds'] and self.session.get('confirmed'):
                energy = (export+self.last_sample[1])/2*elapsed/3600
                key = self.session['window_key']
                self.budgets[key] = self.budgets.get(key,0)+energy
                self.total_net_export += energy
                self.total_revenue += energy*self.settings['export_price']/100
        self.last_sample = (stamp,export)

    def make_plan(self,t):
        now = dt_util.now()
        event = self.source_event()
        self.event = event
        percentile_choice=int(self.settings['reserve_confidence'][:2])
        if self.settings['protect_tonight'] and self.protect_end>clock.time(): percentile_choice=99
        hist=forecast(self.profile,now,self.settings['cheap_start'],percentile_choice)
        hist=self.learner.predict(now,hist,percentile_choice)
        kwargs = dict(manual_end=self.manual_end,event=event,override_end=self.override_end,
            protect_end=self.protect_end,history_forecast=hist,fault=self.fault)
        p = decide(now,self.settings,t,**kwargs)
        p = decide(now,self.settings,t,budget_used=self.budgets.get(p.get('window_key'),0),**kwargs)
        p['history_ready'] = bool(hist)
        p['solar_credit_kwh'] = hist.get('solar_credit_kwh',0) if hist else 0
        p['reserve_method'] = hist.get('learning_mode',f'Historical {percentile_choice}th percentile') if hist and self.settings['dynamic_reserve'] else 'Fixed allowance'
        st=self.hass.states.get(self.sources['grid'])
        if st and t.get('grid') is not None and self.settings['axle_enabled']:
            stamp=getattr(st,'last_reported',st.last_updated).timestamp()
            self.event_meter.observe(event,stamp,t['grid'],self.settings)
        if hist and hist.get('weather_out_of_range') and not p.get('event_spending_household'):
            p['run']=False;p['reason']='Forecast temperature outside learned range; export protected'
            p['continue_run']=False;p['continue_reason']=p['reason']
        p['profile_refresh_error']=self.profile_error or 'None'
        legacy=self.hass.states.get('automation.hanchu_evening_battery_dump')
        if legacy and legacy.state=='on':
            p['run']=False
            p['reason']='Legacy battery dump automation must stay disabled'
            p['continue_run']=False;p['continue_reason']=p['reason']
        p['startup_ready']=not self.startup_pending
        p['startup_reason']=self.startup_reason
        if self.startup_pending:
            p['run']=p['continue_run']=False
            if self.settings['enabled'] and not self.fault:
                p['reason']=p['continue_reason']=self.startup_reason
                p['mode']='Waiting'
        return p

    async def reconcile_startup(self,t,p):
        """Never start/resume a command here. Observe, reconcile, then release gate."""
        required=('soc','load','solar','battery','grid','status','remaining')
        for key in required:
            st=self.hass.states.get(self.sources[key])
            stamp=getattr(st,'last_reported',st.last_updated).timestamp() if st else 0
            if t.get(key) is None or not st or stamp<=self.startup_at:
                self.startup_reason='Waiting for fresh post-start inverter readings'
                return
        now=clock.time()
        if self.session:
            owner=self.session
            valid=isinstance(owner,dict) and all(isinstance(owner.get(k),(int,float)) and math.isfinite(owner[k]) for k in ('issued','expires','deadline')) and bool(owner.get('window_key'))
            if not valid:
                self.fault='Invalid restored discharge ownership; review required'
                self.session=None
                self.add_log(self.fault)
                await self.save()
            elif t['status']=='idle' and t['remaining']==0:
                if owner.get('stopping') and any(getattr(self.hass.states.get(self.sources[k]),'last_reported',self.hass.states.get(self.sources[k]).last_updated).timestamp()<=owner.get('last_stop',0) for k in ('status','remaining')):
                    self.startup_reason='Waiting for post-stop idle and zero-timer confirmation'
                    return
                self.session=None;self.last_finish=now
                self.last_confirmation=dt_util.now().isoformat()+' startup: fresh idle and zero timer'
                self.add_log('Prior owned discharge reconciled idle; it will not be resumed')
                await self.save()
            elif t['status']=='fast_charging':
                self.session=None
                self.add_log('Startup released old ownership: unrelated fast charge left alone')
                await self.save()
            elif (t['status']=='fast_discharging' and now<=owner['expires']+self.settings['freshness_seconds']
                    and t['remaining']<=max(0,owner['expires']-now)+90):
                self.startup_reason='Reconciling previously owned timed discharge'
                await self.stop_owned(self.startup_reason)
                return
            else:
                self.fault='Restored session cannot be attributed to active inverter operation; review required'
                self.session=None
                self.add_log(self.fault)
                await self.save()
        if self.settings['dynamic_reserve'] and (not self.startup_forecast_checked or not p.get('history_ready')):
            self.startup_reason='Waiting for a checked valid household reserve forecast'
            return
        self.startup_pending=False
        self.startup_reason='Startup checks passed'
        self.add_log('Startup checks passed; saved export choice retained')
        await self.save()

    async def tick(self, force=False):
        if self.stopping: return
        if self.lock.locked(): return
        async with self.lock:
            try:
                await self._tick(force)
                self.heartbeat = clock.monotonic()
            except Exception as err:
                _LOGGER.exception('Export controller evaluation failed')
                self.fault = 'Controller error: '+type(err).__name__
                self.add_log(self.fault)
                if self.session: await self.stop_owned('Controller evaluation error')
                await self.save()
            finally:
                self.publish()

    async def _tick(self,force):
        if self.settings['protect_tonight'] and clock.time()>=self.protect_end:
            self.settings['protect_tonight']=False
            self.protect_end=0
            self.add_log('Protect tonight expired')
            await self.save()
        t = self.telemetry()
        self.account(t)
        p = self.make_plan(t)
        self.plan = p
        now = clock.time()
        if self.startup_pending:
            await self.reconcile_startup(t,p)
            return  # a new command can only be considered on a later tick
        if self.session:
            owner = self.session
            if now > owner['expires'] + self.settings['freshness_seconds'] and t['status'] == 'fast_discharging':
                self.fault='Old ownership lease expired; active discharge cannot be attributed safely'
                self.session=None
                self.add_log(self.fault)
                await self.save()
                return
            # Evidence of another operation: don't send a stop to it.
            if t['status']=='fast_charging' or (t.get('remaining') is not None and t['remaining']>max(0,owner['expires']-now)+90):
                self.fault='External operation replaced controller session; ownership released'
                self.session=None
                self.add_log(self.fault)
                await self.save()
                return
            if owner.get('stopping'):
                await self.stop_owned(owner.get('stop_reason','Stopping'))
                return
            if t['status'] is None or t.get('remaining') is None:
                await self.stop_owned('Status/telemetry unavailable')
                return
            # Idle can be a pre-command poll. Retain ownership through
            # confirmation, including the running gates and timeout below.
            if owner.get('confirmed') and t['status']=='idle' and t['remaining']==0:
                self.add_log('Timed discharge ended; idle confirmed')
                self.last_confirmation=dt_util.now().isoformat()+' idle'
                self.session=None
                self.last_finish=now
                await self.save()
                return
            if t['status'] not in ('idle','fast_discharging'):
                await self.stop_owned('Unrecognised inverter status')
                return
            if not owner.get('confirmed'):
                status_state=self.hass.states.get(self.sources['status'])
                battery_state=self.hass.states.get(self.sources['battery'])
                grid_state=self.hass.states.get(self.sources['grid'])
                new_reports=all(st and getattr(st,'last_reported',st.last_updated).timestamp()>owner['issued'] for st in (status_state,battery_state,grid_state))
                if now-owner['issued']>self.settings['confirmation_seconds']:
                    self.fault='Start not physically confirmed before timeout'
                    await self.stop_owned(self.fault)
                    return
                if new_reports and t['status']=='fast_discharging' and t.get('battery') is not None and t['battery'] < -200 and t.get('grid') is not None and t['grid'] < -200:
                    owner['confirmed']=True
                    self.last_confirmation=dt_util.now().isoformat()+' fast discharge and net export observed'
                    self.add_log('Physical start confirmed by fresh status, battery power and grid export')
                    await self.journal('physical_start_confirmed',owner['mode'],owner['issued'],now)
                    await self.save()
            why=None
            if not p.get('continue_run',p['run']): why=p.get('continue_reason',p['reason'])
            elif p.get('window_key')!=owner['window_key'] or p['mode']!=owner['mode']: why='Mode or event timing changed'
            elif now>=owner['expires']-5 or now>=owner['deadline']: why='Timed segment/deadline ended'
            if why: await self.stop_owned(why)
            return
        if not p['run']:
            return
        if not force and now-self.last_plan<self.settings['control_seconds']:
            return
        self.last_plan=now
        if now-self.last_finish<self.settings['cooldown_seconds']:
            self.plan['reason']='Cooling down between bounded commands'
            return
        if t['status']!='idle' or t.get('remaining')!=0:
            self.plan['reason']='Another inverter operation is active or status unavailable'
            return
        await self.start_owned(p)

    async def command(self,action,minutes=None):
        payload={'action':action}
        if minutes is not None: payload['duration_minutes']=int(minutes)
        if self.config.get('inverter_sn'): payload['inverter_sn']=self.config['inverter_sn']
        # Service success is just acceptance. Fresh telemetry confirms effects later.
        await asyncio.wait_for(self.hass.services.async_call('hanchu','fast_charge_discharge',payload,blocking=True),timeout=20)

    async def start_owned(self,p):
        # Final gate, immediately before journal and command. Never called by simulation.
        if not self.settings['enabled'] or self.settings['mode']=='Disabled' or self.fault or self.startup_pending or self.stopping: return
        now=clock.time()
        minutes=int(p['command_minutes'])
        if not 1<=minutes<=5: return
        self.session=dict(mode=p['mode'],window_key=p['window_key'],issued=now,
            expires=now+minutes*60,deadline=p['deadline'],confirmed=False,stopping=False,stop_attempts=0,last_stop=0)
        self.last_command=dt_util.now().isoformat()+f' start {minutes} min ({p["mode"]})'
        self.add_log(self.last_command)
        await self.journal('command_requested',p['mode'],now,now+minutes*60)
        await self.save()  # Write-ahead ownership survives error/restart during request.
        try:
            await self.command('fast_discharge',minutes)
        except Exception as err:
            self.fault='Start command failed or outcome uncertain: '+type(err).__name__
            self.add_log(self.fault)
            await self.stop_owned(self.fault)
        await self.save()

    async def stop_owned(self,reason):
        if not self.session: return
        owner=self.session
        t=self.telemetry()
        now=clock.time()
        if t['status']=='fast_charging':
            self.session=None
            self.add_log('Stop skipped: unrelated fast charge owns inverter')
            await self.save()
            return
        # Require a fresh report after stop request to confirm, rather than old idle.
        st=self.hass.states.get(self.sources['status'])
        stamp=getattr(st,'last_reported',st.last_updated).timestamp() if st else 0
        if owner.get('stopping') and t['status']=='idle' and t.get('remaining')==0 and stamp>owner.get('last_stop',0):
            self.last_confirmation=dt_util.now().isoformat()+' stopped; fresh idle and zero timer'
            self.add_log('Stop confirmed: '+reason)
            await self.journal('physical_stop_confirmed',owner['mode'],owner['issued'],now)
            self.session=None
            self.last_finish=now
            await self.save()
            return
        owner['stopping']=True
        owner['stop_reason']=reason
        if now-owner.get('last_stop',0)<30: return
        if owner.get('stop_attempts',0)>=3:
            self.fault='Stop unconfirmed after 3 attempts; inverter timer is final backstop'
            if now>owner['expires']+self.settings['freshness_seconds'] and t['status']=='idle' and t.get('remaining')==0:
                self.session=None
                self.last_finish=now
                self.add_log('Timed expiry finally confirmed idle; fault remains latched')
                await self.save()
            return
        owner['last_stop']=now
        owner['stop_attempts']=owner.get('stop_attempts',0)+1
        self.last_command=dt_util.now().isoformat()+' stop: '+reason
        self.add_log(self.last_command)
        await self.save()
        try:
            await self.command('stop_fast_discharge')
        except Exception as err:
            self.fault='Stop command failed or outcome uncertain: '+type(err).__name__
            self.add_log(self.fault)
        await self.save()

    async def watchdog(self,now):
        """Independent 5s safety evaluator; can stop if planner errors or stalls."""
        if not self.session or self.stopping: return
        if self.lock.locked(): return  # service is independently bounded to 20s
        async with self.lock:
            try:
                t=self.telemetry()
                p=self.make_plan(t)
                if self.startup_pending:
                    await self.reconcile_startup(t,p)
                    self.publish()
                    return
                why=None
                if not self.settings['enabled']: why='Disabled'
                elif self.session.get('stopping'): why=self.session.get('stop_reason','Stopping')
                elif clock.time()>=min(self.session['expires'],self.session['deadline']): why='Watchdog deadline'
                elif clock.monotonic()-self.heartbeat>max(60,self.settings['control_seconds']*2): why='Planner heartbeat missed'
                elif not p.get('continue_run',p['run']): why='Watchdog: '+p.get('continue_reason',p['reason'])
                elif p.get('window_key')!=self.session['window_key']: why='Watchdog event/mode changed'
                if why: await self.stop_owned(why)
            except Exception as err:
                self.fault='Watchdog fault: '+type(err).__name__
                self.settings['enabled']=False
                if self.session: await self.stop_owned(self.fault)
            self.publish()

    async def button(self,key):
        if key=='stop':
            await self.set_setting('enabled',False)
        elif key=='manual':
            if not self.settings['enabled'] or self.settings['mode']=='Disabled':
                raise ValueError('Enable master and an operating mode first; manual export obeys all reserves')
            self.manual_end=clock.time()+self.settings['manual_minutes']*60
            self.add_log('Manual request until '+datetime.fromtimestamp(self.manual_end,dt_util.DEFAULT_TIME_ZONE).isoformat())
            await self.tick(force=True)
        elif key=='protect':
            await self.set_setting('protect_tonight',True)
        elif key=='override':
            self.override_end=clock.time()+self.settings['override_hours']*3600
            self.add_log('Temporary reserve applied')
            await self.save()
            await self.tick(force=True)
        elif key=='reset_fault':
            if self.settings['enabled'] or self.session: raise ValueError('Disable and wait for owned session to stop first')
            self.fault=''
            self.add_log('Fault reset; still disabled')
            await self.save()
            await self.tick(force=True)
        elif key=='approve_event':
            e=self.source_event()
            if self.settings['import_supplier']=='Intelligent Octopus Go' or not self.settings['axle_enabled'] or not e.get('available'):
                raise ValueError('Axle is unavailable or participation is blocked')
            self.event_approval=e['id']
            self.add_log('Approved only the current event revision')
            await self.tick(force=True)
        elif key=='simulate':
            await self.simulate_service(None)
        elif key=='refresh_learning':
            await self.refresh_profile()
        self.publish()

    async def stop_service(self,call):
        await self.button('stop')

    async def backfill_service(self,call):
        if self.settings['enabled'] or self.session:raise ValueError('History import needs export disabled')
        self.hass.async_create_task(self.cloud_history.run(force=True))

    async def import_archive_service(self,call):
        if self.settings['enabled'] or self.session:
            raise ValueError('Disable export and wait for idle before importing history')
        if self.refreshing_profile:raise ValueError('Learning refresh in progress; retry shortly')
        root=self.hass.config.path('battery_export_data')
        _,self.archive_info=await self.hass.async_add_executor_job(import_archive,root,call.data['filename'],dt_util.DEFAULT_TIME_ZONE)
        self.add_log('CSV archive restored/merged; original staged CSV retained')
        await self.refresh_profile()

    async def simulate_service(self,call):
        from .validation import scenarios
        # This module has no route to command(), services, or live settings.
        results=scenarios()
        self.simulation_result=f'{len(results)} safe scenarios passed'
        self.add_log(self.simulation_result+'; no inverter commands issued')
        self.publish()
        await self.save()
        return {'results':results,'live_commands':0}

    async def journal(self,action,mode,start,end):
        def write():
            root=Path(self.hass.config.path('battery_export_data'));root.mkdir(parents=True,exist_ok=True)
            with (root/'dispatch-journal.jsonl').open('a',encoding='utf-8') as f:
                f.write(json.dumps(dict(action=action,mode=mode,start=start,end=end,quality='Command journal; physical confirmation recorded separately'))+'\n')
        await self.hass.async_add_executor_job(write)

    async def shutdown(self,event=None):
        self.stopping=True  # gate queued/new work without overwriting user choice
        self.manual_end=0
        for unsub in self.unsubs: unsub()
        async with self.lock:
            if self.session: await self.stop_owned('Home Assistant shutdown')
            await self.save()

    def status(self):
        if self.session:
            return 'Stopping' if self.session.get('stopping') else 'Exporting' if self.session.get('confirmed') else 'Confirming'
        if self.fault: return 'Fault'
        mode=self.plan.get('mode','Disabled')
        if mode in ('Manual','Ordinary','Axle') and not self.plan.get('run'):
            return mode+' request blocked'
        return mode

    def attributes(self):
        return {**self.plan,'fault':self.fault or 'None','last_command':self.last_command,
            'last_confirmation':self.last_confirmation,'owner':self.session or 'None',
            'axle':self.event,'override_expires':self.override_end,'protect_expires':self.protect_end,
            'recent_activity':list(reversed(self.log))[:15],
            'observed_net_export_kwh':round(self.total_net_export,3),
            'estimated_export_revenue_gbp':round(self.total_revenue,3),
            'accounting_note':'Whole-property net export observed while owned; includes solar; excludes Axle rewards and stale gaps',
            'simulation':self.simulation_result,
            'event_estimates':self.event_meter.summaries(),
            'telemetry':self.telemetry(),
            'shadow_forecast':getattr(self,'shadow_report',{}),'learning':self.learner.diagnostics(),'archive':self.archive_info,'history_import':self.cloud_history.status,
            'equipment_note':'40.96 kWh installed ceiling; native 12 kW fast discharge; DNO limit 12 kW user confirmed; thresholds cannot enforce a lower inverter setpoint',
            'reserve_note':'Ordinary/manual export retains household need. Confirmed profitable Axle events may replace later household energy with imports above the authorised emergency floor. Protect tonight retains household need.'}
