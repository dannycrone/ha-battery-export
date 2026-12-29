"""Exercise the real controller class offline; no HA/inverter/network imports."""
import ast,asyncio,json,logging,math,sys,types,unittest
from collections import deque
from pathlib import Path
from datetime import datetime,timedelta,timezone

root=next(p for p in Path(__file__).resolve().parents if (p/'custom_components/battery_export').is_dir())
if 'battery_export' not in sys.modules:
    pkg=types.ModuleType('battery_export');pkg.__path__=[str(root/'custom_components/battery_export')];sys.modules['battery_export']=pkg
from battery_export.settings import SETTINGS,SOURCES,CALIBRATION_SETTINGS
from battery_export.logic import decide,cheap_window,protect_until
from battery_export.event_accounting import EventMeter

class Store:
    def __init__(self,*a):self.saved={};self.loaded={}
    async def async_load(self):return self.loaded
    async def async_save(self,d):self.saved=d
    def async_delay_save(self,*a):pass
class Learner:
    def __init__(self,c):pass
    def restore(self,d):pass
    def data(self):return {}
class States:
    def __init__(self):self.values={}
    def get(self,k):return self.values.get(k)
class Hass:
    def __init__(self):self.states=States()
    async def async_add_executor_job(self,f,*a):return f(*a)

tree=ast.parse((root/'custom_components/battery_export/__init__.py').read_text(encoding='utf-8'))
klass=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Controller')
clock=types.SimpleNamespace(time=lambda:1002,monotonic=lambda:1002)
ns=dict(asyncio=asyncio,deque=deque,datetime=datetime,timedelta=timedelta,logging=logging,
    clock=clock,math=math,json=json,Path=Path,SETTINGS=SETTINGS,SOURCES=SOURCES,CALIBRATION_SETTINGS=CALIBRATION_SETTINGS,DOMAIN='battery_export',
    __file__=str(root/'custom_components/battery_export/__init__.py'),
    Store=Store,Learner=Learner,CloudHistory=lambda c:types.SimpleNamespace(status={}),EventMeter=EventMeter,
    callback=lambda f:f,async_dispatcher_send=lambda *a:None,_LOGGER=logging.getLogger('restart-test'),
    dt_util=types.SimpleNamespace(now=lambda:datetime.fromtimestamp(clock.time(),timezone.utc),DEFAULT_TIME_ZONE=timezone.utc),
    decide=decide,cheap_window=cheap_window,protect_until=protect_until)
exec(compile(ast.Module(body=[klass],type_ignores=[]),'offline-restart-controller','exec'),ns)
Controller=ns['Controller']

class RestartPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def make(self,enabled=True,session=None,fault=''):
        c=Controller(Hass(),{})
        c.store.loaded=dict(settings=dict(enabled=enabled),session=session,fault=fault,
            calibration_version=1,profile=dict(demand_scope='house_ex_ev_v1'))
        c.calls=[]
        async def command(a,m=None):c.calls.append((a,m))
        async def journal(*a):pass
        c.command=command;c.journal=journal;c.account=lambda t:None
        c.make_plan=lambda t:dict(run=not bool(c.fault),continue_run=not bool(c.fault),
            reason='Fault' if c.fault else 'Surplus',mode='Ordinary',window_key='ordinary:fixture',
            command_minutes=2,deadline=2000,history_ready=True)
        await c.load()
        return c
    def readings(self,c,stamp=None,status='idle',remaining=0):
        stamp=c.startup_at+1 if stamp is None else stamp
        for k,v in dict(soc=90,load=2000,solar=0,battery=-2000,grid=0,status=status,remaining=remaining).items():
            d=datetime.fromtimestamp(stamp,timezone.utc)
            c.hass.states.values[c.sources[k]]=types.SimpleNamespace(state=str(v),last_reported=d,last_updated=d)
    async def test_initial_idle_is_not_end_of_unconfirmed_segment(self):
        c=await self.make()
        c.startup_pending=False
        await c.start_owned(c.make_plan({}))
        c.session['issued']=clock.time()-20
        self.readings(c)
        await c._tick(True)
        self.assertFalse(c.fault)
        self.assertFalse(c.session['confirmed'])
        c.session['issued']=clock.time()-64
        self.readings(c,status='fast_discharging',remaining=58)
        c.hass.states.values[c.sources['grid']].state='-10691'
        await c._tick(True)
        self.assertTrue(c.session['confirmed'])
        self.assertEqual(c.calls,[('fast_discharge',2)])

    async def test_saved_enabled_disabled_and_invalid_setting(self):
        for value,expected in [(True,True),(False,False),('invalid',False)]:
            c=await self.make(value)
            self.assertEqual(c.settings['enabled'],expected);self.assertTrue(c.startup_pending)
            self.assertFalse(c.calls)
    async def test_first_install_stays_off(self):
        c=Controller(Hass(),{});await c.load()
        self.assertFalse(c.settings['enabled'])
    async def test_no_start_until_new_reports_and_checked_forecast(self):
        c=await self.make();self.readings(c,stamp=c.startup_at)
        c.startup_forecast_checked=True;await c._tick(True)
        self.assertTrue(c.startup_pending);self.assertFalse(c.calls)
        self.readings(c);c.startup_forecast_checked=False;await c._tick(True)
        self.assertTrue(c.startup_pending);self.assertFalse(c.calls)
        c.startup_forecast_checked=True;await c._tick(True)
        self.assertFalse(c.startup_pending);self.assertFalse(c.calls)
        await c._tick(True)
        self.assertEqual(c.calls,[('fast_discharge',2)])
    async def test_final_start_gate_cannot_skip_startup(self):
        c=await self.make();await c.start_owned(c.make_plan({}))
        self.assertFalse(c.calls)
    async def test_fault_persists_and_prevents_rearm(self):
        c=await self.make(fault='Start failed');self.readings(c);c.startup_forecast_checked=True
        await c._tick(True);await c._tick(True)
        self.assertEqual(c.fault,'Start failed');self.assertTrue(c.settings['enabled']);self.assertFalse(c.calls)
    async def test_manual_requests_and_event_approval_not_resumed(self):
        c=await self.make();self.assertEqual(c.manual_end,0);self.assertEqual(c.event_approval,'')
    def owner(self):
        return dict(issued=950,expires=1100,deadline=1200,window_key='ordinary:old',mode='Ordinary',confirmed=True)
    async def test_owned_running_session_is_stopped_before_new_start(self):
        c=await self.make(session=self.owner());self.readings(c,status='fast_discharging',remaining=70)
        c.startup_forecast_checked=True;await c._tick(True)
        self.assertEqual(c.calls,[('stop_fast_discharge',None)]);self.assertTrue(c.startup_pending)
        self.readings(c,stamp=c.session['last_stop'],status='idle',remaining=0)
        await c._tick(True);self.assertIsNotNone(c.session)
        self.readings(c,stamp=c.session['last_stop']+1,status='idle',remaining=0)
        await c._tick(True)
        self.assertIsNone(c.session);self.assertFalse(c.startup_pending)
        await c._tick(True)  # normal cooldown still applies
        self.assertEqual(c.calls,[('stop_fast_discharge',None)])
    async def test_ended_owned_session_needs_no_redundant_stop(self):
        c=await self.make(session=self.owner());self.readings(c);c.startup_forecast_checked=True
        await c._tick(True);self.assertIsNone(c.session);self.assertFalse(c.calls)
    async def test_unrelated_fast_charge_left_untouched(self):
        c=await self.make(session=self.owner());self.readings(c,status='fast_charging',remaining=70)
        c.startup_forecast_checked=True;await c._tick(True)
        self.assertIsNone(c.session);self.assertFalse(c.calls)
    async def test_unattributable_expired_or_malformed_lease_latches_fault(self):
        for owner in [dict(self.owner(),expires=0),{'bad':'lease'}]:
            c=await self.make(session=owner);self.readings(c,status='fast_discharging',remaining=70)
            c.startup_forecast_checked=True;await c._tick(True)
            self.assertTrue(c.fault);self.assertIsNone(c.session);self.assertFalse(c.calls)
    async def test_watchdog_also_honours_startup_gate(self):
        c=await self.make(session=self.owner());self.readings(c,stamp=c.startup_at,status='fast_discharging',remaining=70)
        await c.watchdog(None);self.assertTrue(c.startup_pending);self.assertFalse(c.calls)
    async def test_graceful_shutdown_preserves_choice_and_blocks_new_commands(self):
        for enabled in (True,False):
            c=await self.make(enabled);c.startup_pending=False
            await c.shutdown()
            self.assertEqual(c.store.saved['settings']['enabled'],enabled)
            self.assertTrue(c.stopping)
            await c.start_owned(c.make_plan({}))
            await c.tick(True)
            self.assertFalse(c.calls)
            restored=Controller(Hass(),{});restored.store.loaded=c.store.saved
            await restored.load()
            self.assertEqual(restored.settings['enabled'],enabled)
            self.assertTrue(restored.startup_pending)
    async def test_shutdown_stops_owned_session_without_disabling_preference(self):
        c=await self.make(session=self.owner());self.readings(c,status='fast_discharging',remaining=70)
        await c.shutdown()
        self.assertEqual(c.calls,[('stop_fast_discharge',None)])
        self.assertTrue(c.store.saved['settings']['enabled'])
        self.assertTrue(c.store.saved['session']['stopping'])

if __name__=='__main__':unittest.main()
