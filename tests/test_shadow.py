"""Only synthetic data. No Home Assistant or device access."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys, types, unittest, tempfile, json

if 'battery_export' not in sys.modules:
    pkg = sys.modules['battery_export'] = types.ModuleType('battery_export')
    pkg.__path__ = [str(Path(__file__).resolve().parents[1]/'custom_components/battery_export')]
from battery_export.shadow import compare, schedule, ensemble, actual, periods
from battery_export.shadow_runtime import run


class ShadowTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026,12,29,20,tzinfo=timezone.utc)
        t = int(self.now.timestamp())
        self.end = t+12600
        self.rows = [dict(ts=t+i*3600,load=2,temperature=7,cloud=50) for i in range(4)]
        self.a = {t-i*3600:dict(load_kwh=1,outdoor_mean_c=7) for i in range(1,24*45)}
        self.inputs = {'sensor.upstairs_schedule_tuesday_decoded':'06:00-12:00, 12:00-22:00',
                       'number.upstairs_comfort_temperature':'20.5','number.upstairs_eco_temperature':'19'}

    def test_actual_schedule_switch_and_missing(self):
        self.assertEqual(schedule(self.inputs,self.now)[1],20.5)
        self.assertEqual(schedule(self.inputs,self.now+timedelta(hours=2))[1],19)
        self.assertIsNone(schedule({},self.now)[1])
        self.assertIsNone(periods('unavailable'))
        self.assertEqual(periods('12:00-24:00'),[(720,1440)])

    def test_past_only_and_no_mutation(self):
        rows = [dict(r) for r in self.rows]
        result = compare(self.now,self.end,rows,self.a,{}, {},self.inputs)
        self.assertEqual(result['analog'],3.5)
        self.assertEqual(result['production'],7)
        for r in rows:
            self.a[r['ts']] = dict(load_kwh=999)
        self.assertEqual(compare(self.now,self.end,rows,self.a,{}, {},self.inputs),result)
        self.assertEqual(self.rows,rows)
        self.assertEqual(len(result['schedules']),2)
        self.assertIsNone(compare(self.now,self.end,rows[:-1],self.a,{}, {},{}))

    def test_missing_is_not_zero(self):
        self.assertIsNone(actual({},[(123,1)]))
        self.assertIsNone(compare(self.now,self.end,self.rows,{int(self.now.timestamp()):{}}, {},{},{}))

    def test_weights_learn_both_directions(self):
        for y,w in [(1,0),(10,1)]:
            self.assertEqual(ensemble((1,10),[(1,10,y)]*20)[1],w)

    def test_forward_validation_survives_restarts_and_deduplicates(self):
        with tempfile.TemporaryDirectory() as path:
            def update(now,end):
                return run(Path(path),now,end,self.rows,self.a,{},{},self.inputs,24,180,())
            for _ in range(2):
                self.assertEqual(update(self.now,self.end)['pending'],1)
            later = self.now+timedelta(hours=6)
            self.assertEqual(update(later,None)['scored'],0)
            for r in self.rows:
                self.a[r['ts']] = dict(load_kwh=1)
            for _ in range(2):
                out = update(later,None)
                self.assertEqual(out['scored'],1)
                self.assertEqual(out['analog_mae'],0)


if __name__=='__main__':
    unittest.main()
