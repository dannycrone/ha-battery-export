"""Start hysteresis must not abort an already safe bounded segment."""
import sys
import types
import unittest
from pathlib import Path
from datetime import datetime, timezone

if 'battery_export' not in sys.modules:
    root=next(p for p in Path(__file__).resolve().parents if (p/'custom_components/battery_export').is_dir())
    package=types.ModuleType('battery_export');package.__path__=[str(root/'custom_components/battery_export')]
    sys.modules['battery_export']=package
from battery_export.logic import decide
from battery_export.settings import SETTINGS

class SegmentTests(unittest.TestCase):
    def fixture(self):
        now=datetime(2026,12,28,21,tzinfo=timezone.utc)
        s={k:v[2] for k,v in SETTINGS.items()}
        s.update(enabled=True,dynamic_reserve=True,export_price=12,night_price=3.327)
        t=dict(soc=40,capacity=40.96,load=2500,solar=0,battery=-2500,grid=0)
        h=dict(expected_kwh=8,required_kwh=8)
        return now,s,t,h
    def test_wait_for_whole_segment_not_one_minute_crumb(self):
        now,s,t,h=self.fixture()
        base=decide(now,s,t,history_forecast=h)
        # Leave 0.30 kWh after the start buffer: enough for one minute, not two.
        stored=base['reserve_soc']/100*40.96+base['reserve_buffer_kwh']+.30
        t['soc']=stored/40.96*100
        p=decide(now,s,t,history_forecast=h)
        self.assertFalse(p['run']);self.assertEqual(p['command_minutes'],0)
        self.assertTrue(p['continue_run'])
    def test_running_keeps_reaction_buffer_but_not_start_deadband(self):
        now,s,t,h=self.fixture();p=decide(now,s,t,history_forecast=h)
        reserve=p['reserve_soc']/100*40.96
        t['soc']=(reserve+p['reaction_buffer_kwh']+.2)/40.96*100
        p=decide(now,s,t,history_forecast=h)
        self.assertFalse(p['run']);self.assertTrue(p['continue_run'])
        t['soc']=(reserve+p['reaction_buffer_kwh']-.01)/40.96*100
        self.assertFalse(decide(now,s,t,history_forecast=h)['continue_run'])
    def test_can_start_complete_configured_segment(self):
        now,s,t,h=self.fixture();p=decide(now,s,t,history_forecast=h)
        self.assertTrue(p['run']);self.assertEqual(p['command_minutes'],2)
    def test_disable_fault_stale_and_power_gate_stop_both_paths(self):
        now,s,t,h=self.fixture()
        for edit,telemetry,extra in [({'enabled':False},{},{}),({}, {}, {'fault':'unconfirmed'}),
                ({},{'soc':None},{}),({'battery_limit_kw':6},{},{})]:
            p=decide(now,{**s,**edit},{**t,**telemetry},history_forecast=h,**extra)
            self.assertFalse(p['run']);self.assertFalse(p.get('continue_run',False))
    def test_budget_and_deadline_can_bound_shorter_segment(self):
        now,s,t,h=self.fixture();s['energy_target']=.2
        p=decide(now,s,t,history_forecast=h)
        self.assertLessEqual(p['command_minutes'],1)
        p=decide(now,{**s,'energy_target':0},t,manual_end=now.timestamp()+100,history_forecast=h)
        self.assertEqual(p['command_minutes'],1)
    def test_cancelled_or_expired_window_cannot_continue(self):
        now,s,t,h=self.fixture()
        p=decide(now.replace(hour=23,minute=25),s,t,history_forecast=h)
        self.assertFalse(p['continue_run'])

if __name__=='__main__':unittest.main()
