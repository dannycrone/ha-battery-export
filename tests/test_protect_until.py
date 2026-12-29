"""Calendar-aware protection deadlines; no Home Assistant or inverter access."""
import sys,types,unittest
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
if 'battery_export' not in sys.modules:
    root=next(p for p in Path(__file__).resolve().parents if (p/'custom_components/battery_export').is_dir())
    pkg=types.ModuleType('battery_export');pkg.__path__=[str(root/'custom_components/battery_export')]
    sys.modules['battery_export']=pkg
from battery_export.logic import protect_until

TZ=ZoneInfo('Europe/London')
class ProtectUntilTests(unittest.TestCase):
    def end(self,at,start='23:30:00',end='05:30:00'):
        now=datetime.fromisoformat(at).replace(tzinfo=TZ)
        return datetime.fromtimestamp(protect_until(now,dict(cheap_start=start,cheap_end=end)),TZ)
    def test_morning_protects_coming_evening(self):
        self.assertEqual(self.end('2026-12-29T08:00').isoformat(),'2026-12-29T23:30:00+00:00')
    def test_activation_during_cheap_window_uses_next_start(self):
        self.assertEqual(self.end('2026-12-29T01:00').isoformat(),'2026-12-29T23:30:00+00:00')
    def test_activation_at_start_or_later_uses_following_evening(self):
        self.assertEqual(self.end('2026-12-29T23:30').isoformat(),'2026-12-30T23:30:00+00:00')
        self.assertEqual(self.end('2026-12-29T23:45').isoformat(),'2026-12-30T23:30:00+00:00')
    def test_midnight_tariff_uses_next_date(self):
        self.assertEqual(self.end('2026-12-29T08:00','00:00:00','06:00:00').isoformat(),'2026-12-30T00:00:00+00:00')
    def test_spring_and_autumn_elapsed_durations(self):
        for at,hours in [('2026-03-28T23:45',22.75),('2026-10-24T23:45',24.75)]:
            now=datetime.fromisoformat(at).replace(tzinfo=TZ)
            self.assertAlmostEqual((self.end(at).timestamp()-now.timestamp())/3600,hours)
    def test_nonexistent_spring_time_uses_same_resolver_as_charging(self):
        self.assertEqual(self.end('2026-03-28T23:00','01:30:00','06:00:00').isoformat(),'2026-03-29T02:00:00+01:00')
    def test_ambiguous_autumn_time_uses_first_occurrence(self):
        target=self.end('2026-10-24T23:00','01:30:00','06:00:00')
        self.assertEqual(target.isoformat(),'2026-10-25T01:30:00+01:00')
        self.assertEqual(target.fold,0)
    def test_disabled_cheap_window_cannot_enable_protection(self):
        with self.assertRaises(ValueError):self.end('2026-12-29T08:00','00:00:00','00:00:00')

if __name__=='__main__':unittest.main()
