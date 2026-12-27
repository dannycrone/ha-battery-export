"""Rolling forecasts must not confuse household use with an export safety budget."""
import sys
import types
import unittest
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

if 'battery_export' not in sys.modules:
    root=next(p for p in Path(__file__).resolve().parents if (p/'custom_components/battery_export').is_dir())
    package=types.ModuleType('battery_export')
    package.__path__=[str(root/'custom_components/battery_export')]
    sys.modules['battery_export']=package
from battery_export.learning import window_prediction
from battery_export.logic import decide, cheap_window
from battery_export.settings import SETTINGS

TZ=ZoneInfo('Europe/London')

class RollingReserveTests(unittest.TestCase):
    def fixture(self,now=None,cheap='23:30:00'):
        now=now or datetime(2026,12,27,15,tzinfo=TZ)
        s={k:v[2] for k,v in SETTINGS.items()}
        s.update(cheap_start=cheap,cheap_end='06:00:00' if cheap!='06:00:00' else '08:00:00')
        residual={};actual={};predicted={}
        for i in range(20):
            day=str((now-timedelta(days=30-i)).date())
            residual[day]={str(h):.5 for h in range(24)}
            actual[day]={str(h):2.5 for h in range(24)}
            predicted[day]={str(h):2 for h in range(24)}
        ml=dict(source_audit_passed=True,source_inconsistencies=0,
            calibration=dict(days=14,selected_house_mae_kwh=.5,baseline_house_mae_kwh=.7),
            residual_days=residual,actual_days=actual,predicted_days=predicted)
        model=dict(residual_days=list(residual.values()),ml=ml,temp_min=-5,temp_max=20,
            validation=dict(improves=True))
        rows=[];ts=int(now.timestamp()//3600)*3600
        for i in range(36):
            t=ts+i*3600;local=datetime.fromtimestamp(t,TZ)
            rows.append(dict(ts=t,temperature=8,heat=1,other=1,load=2,solar=0,
                effective_similar_days=20,model_family='1.5.0',local_date=str(local.date()),local_hour=local.hour))
        hist=dict(expected_kwh=24,required_kwh=35)
        return now,s,model,rows,hist

    def predict(self,fixture,live=None):
        now,s,m,r,h=fixture
        return window_prediction(m,r,now,s,h,90,live or [],[])

    def test_audited_calibration_replaces_broad_historical_floor(self):
        p=self.predict(self.fixture())
        self.assertEqual(p['reserve_policy'],'rolling_calibrated')
        self.assertEqual(p['historical_floor_uplift_kwh'],0)
        self.assertAlmostEqual(p['required_kwh'],17+4.25)
        self.assertEqual(p['live_validation_days'],0)

    def test_remaining_hours_and_error_shrink_as_evening_passes(self):
        early=self.predict(self.fixture())
        late=self.predict(self.fixture(datetime(2026,12,27,22,30,tzinfo=TZ)))
        self.assertEqual(late['expected_kwh'],2)
        self.assertEqual(late['model_uncertainty_kwh'],.5)
        self.assertLess(late['required_kwh'],early['required_kwh'])

    def test_failed_audit_or_calibration_keeps_historical_protection(self):
        for edit in ({'source_audit_passed':False},{'source_inconsistencies':1},
                     {'calibration':dict(days=5,selected_house_mae_kwh=.5,baseline_house_mae_kwh=.7)}):
            f=self.fixture();f[2]['ml'].update(edit)
            self.assertGreaterEqual(self.predict(f)['required_kwh'],35)

    def test_protect_tonight_explicitly_retains_extra_historical_protection(self):
        f=self.fixture();f[1]['protect_tonight']=True
        self.assertGreaterEqual(self.predict(f)['required_kwh'],35)

    def test_full_evening_live_error_not_reused_for_last_hour(self):
        f=self.fixture(datetime(2026,12,27,22,30,tzinfo=TZ))
        score=dict(valid=True,day='2026-12-26',family='1.5.0',cheap_start=f[1]['cheap_start'],
            actual=30,expected=10,remaining_hours=6.5,local_start_minute=17*60)
        self.assertEqual(self.predict(f,[score])['model_uncertainty_kwh'],.5)
        score.update(remaining_hours=1,local_start_minute=22.5*60,actual=3,expected=2)
        self.assertEqual(self.predict(f,[score])['model_uncertainty_kwh'],1)

    def test_missing_forecast_hour_cannot_relax_reserve(self):
        f=self.fixture();del f[3][2]
        self.assertIsNone(self.predict(f))

    def test_rolling_midnight_dst_uses_elapsed_hours(self):
        for day,hours in [('2026-03-28',7),('2026-10-24',9),('2026-12-27',8)]:
            f=self.fixture(datetime.fromisoformat(day+'T22:00:00').replace(tzinfo=TZ),'06:00:00')
            p=self.predict(f)
            self.assertEqual(p['remaining_hours'],hours)
            self.assertEqual(p['expected_kwh'],hours*2)

    def test_projection_keeps_minimum_once_and_does_not_fit_user_target(self):
        now,s,m,r,h=self.fixture();s.update(normal_reserve=10,efficiency=95)
        forecast=self.predict((now,s,m,r,h))
        t=dict(soc=62,capacity=40.96,load=1000,solar=0,battery=-1000,grid=0)
        p=decide(now,s,t,history_forecast=forecast)
        self.assertAlmostEqual(p['energy_above_minimum_kwh'],21.299,places=3)
        self.assertAlmostEqual(p['expected_above_minimum_at_cheap_kwh'],21.2992-17/.95,places=3)
        self.assertAlmostEqual(p['expected_stored_at_cheap_kwh']-4.096,p['expected_above_minimum_at_cheap_kwh'],places=3)
        self.assertEqual(p['expected_grid_supply_kwh'],0)
        self.assertFalse(p['run'])

    def test_expected_depletion_reports_grid_supply_not_subminimum_discharge(self):
        now,s,m,r,h=self.fixture();s.update(normal_reserve=10,efficiency=95)
        t=dict(soc=20,capacity=40.96,load=1000,solar=0,battery=-1000,grid=0)
        p=decide(now,s,t,history_forecast=self.predict((now,s,m,r,h)))
        self.assertEqual(p['expected_above_minimum_at_cheap_kwh'],0)
        self.assertEqual(p['expected_stored_at_cheap_kwh'],4.096)
        self.assertGreater(p['expected_grid_supply_kwh'],0)

    def test_active_cheap_window_has_no_remaining_precharge_demand(self):
        now,s,m,r,h=self.fixture(datetime(2026,12,27,23,45,tzinfo=TZ))
        t=dict(soc=62,capacity=40.96,load=1000,solar=0,battery=-1000,grid=0)
        p=decide(now,s,t,history_forecast=h)
        self.assertEqual(p['demand_kwh'],0)
        self.assertEqual(p['expected_remaining_battery_kwh'],0)
        self.assertAlmostEqual(p['expected_stored_at_cheap_kwh'],25.395,places=3)

if __name__=='__main__':unittest.main()
