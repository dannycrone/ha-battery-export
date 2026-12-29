"""Offline rolling-origin replay. Run from the repository with a private archive path."""
import csv
import json
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

base = next(p for p in Path(__file__).resolve().parents if (p/'custom_components/battery_export').is_dir())
pkg = sys.modules['battery_export'] = types.ModuleType('battery_export')
pkg.__path__ = [str(base / 'custom_components/battery_export')]
from battery_export.archive import read_archive
from battery_export.heating_context import load_context
from battery_export.history_data import load_weather, load_vintages
from battery_export.demand_attribution import attribute
from battery_export import ml_model as ml

root = Path(sys.argv[1])
tz = ZoneInfo('Europe/London')
lat, lon = map(float, sys.argv[3:5])
context = load_context(root)
for path in root.glob('shadow-ev-*.csv'):
    with path.open() as file:
        for stamp, ev in csv.reader(file):
            context.setdefault(int(stamp), {})['ev_kwh'] = float(ev)
archive, _ = attribute(read_archive(root), context)
weather = load_weather(root)
rows = ml.dataset(archive, weather, context, load_vintages(root), tz, lat, lon)
end = datetime.fromisoformat(rows[-1]['date']).date()
cache = root / 'shadow-replay.json'


def replay():
    # Retrain weekly on strictly earlier dates. Include both candidates to
    # select heat and other with previous folds only, never the test week.
    results = []
    for week in reversed(range(16)):
        start = end - timedelta(days=7*week+6)
        train = [r for r in rows if r['date'] < str(start)]
        models = {key: ml.fit(train, key) for key in ('heat', 'other')}
        baseline = ml.make_baseline(train, tz)
        print('Fitted through', train[-1]['date'], flush=True)
        for offset in range(7):
            date = start + timedelta(days=offset)
            day = [r for r in rows if r['date'] == str(date)]
            for hour in (8, 17, 20):
                issue = datetime.combine(date, datetime.min.time(), tz).replace(hour=hour)
                known = ml.known_at(issue.timestamp(), archive, weather, context)
                values = []
                for r in day:
                    if r['hour'] < hour:
                        continue
                    if r['heat'] is None or r['load'] is None:
                        break
                    ts, temp, cloud = r['ts'], r['temp'], r['x'][7]
                    x = ml.feature(ts, temp, cloud, None, known, tz, lat, lon)
                    b = ml.baseline_predict(baseline, r)
                    values.append(dict(ts=ts, temperature=temp, cloud=cloud, actual=r['load'],
                        heat=r['heat'], other=r['other'], bh=b['heat'], bo=b['other'],
                        mh=min(12, ml.infer(models['heat'], x)), mo=min(40, ml.infer(models['other'], x))))
                if len(values) == 24-hour:
                    results.append([str(start), issue.isoformat(), values])
    cache.write_text(json.dumps(results))
    return results


data = replay() if '--fit' in sys.argv else json.loads(cache.read_text())

from battery_export.shadow import compare
from collections import defaultdict
from statistics import mean
import time, tracemalloc
states = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8-sig'))
if '--no-schedule' in sys.argv:
    states = {}
scores = defaultdict(list)
selection = []
last = None
for week, stamp, values in data:
    if last != week:
        choice = {}
        for name,h in [('heat','h'), ('other','o')]:
            def error(which):
                return sum(abs(r[which+h]-r[name]) for r in selection)
            choice[name] = ('m' if selection and error('m') <= .98*error('b') else 'b')+h
        last = week
    issue = datetime.fromisoformat(stamp).astimezone(tz)
    if issue.hour == 8:
        selection.extend(values)
    if len(selection)<336:
        continue
    for r in values:
        r['load'] = sum(r[key] for key in choice.values())
    finish = issue.replace(hour=23,minute=30).timestamp()
    past = scores[issue.hour]
    history = [(x['production'],x['analog'],x['actual']) for x in past[-42:]]
    out = compare(issue,finish,values,archive,context,weather,states,history)
    if out:
        out['actual'] = sum(r['actual']*(.5 if i==len(values)-1 else 1) for i,r in enumerate(values))
        past.append(out)

for hour, series in scores.items():
    test = series[28:]
    print(hour,len(test),test[0]['issued'],test[-1]['issued'])
    for key in ('production','analog','hybrid'):
        misses = [r['actual']-r[key] for r in test]
        print(key, 'MAE',round(mean(map(abs,misses)),3),'bias actual-pred',round(mean(misses),3),
              'P90 miss',round(sorted(misses)[int(.9*len(test))],3),'max miss',round(max(misses),3))
    print('last share',test[-1]['share'])
if '--seed' in sys.argv:
    seed = {str(hour):[[x['production'],x['analog'],round(x['actual'],4)] for x in series[-42:]]
            for hour,series in scores.items()}
    (root/'shadow-seed.json').write_text(json.dumps(seed))
tracemalloc.start()
begin = time.perf_counter()
out = compare(issue,finish,values,archive,context,weather,states,history)
print('Incremental traced bytes',tracemalloc.get_traced_memory(),'seconds with tracing',time.perf_counter()-begin)
