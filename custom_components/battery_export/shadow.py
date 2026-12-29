"""Read-only forecast challenger. No HA, dispatch or inverter dependencies."""
from datetime import datetime, timedelta
from heapq import nsmallest
from math import exp, isfinite, cos, pi

DAY = 86400
HOUR = 3600
WEEK = 'monday tuesday wednesday thursday friday saturday sunday'.split()


def num(x):
    try:
        x = float(x)
        return x if isfinite(x) else None
    except (TypeError, ValueError):
        return None


def periods(value):
    """Decoded half-open ranges, including adjacent noon blocks and 24:00."""
    def minutes(t):
        h, m = map(int, t.split(':'))
        if not (0 <= h < 24 and 0 <= m < 60 or h == 24 and not m):
            raise ValueError
        return h*60 + m
    try:
        spans = [tuple(minutes(v) for v in item.split('-')) for item in value.split(',')]
        return spans if all(a < b for a, b in spans) else None
    except (ValueError, AttributeError):
        return None


def schedule(states, instant):
    """Read decoded zone periods and actual comfort/eco targets. No assumed defaults."""
    minute = instant.hour*60 + instant.minute
    suffix = '_schedule_' + WEEK[instant.weekday()] + '_decoded'
    def active(zone):
        spans = periods(states.get('sensor.' + zone + suffix))
        return None if spans is None else any(a <= minute < b for a, b in spans)
    targets = []
    for zone in ('downstairs', 'upstairs'):
        flag = active(zone)
        if states.get('switch.'+zone+'_heating_enable') == 'off':
            targets.append(0.)
        elif flag is None:
            targets.append(None)
        else:
            preset = 'comfort' if flag else 'eco'
            targets.append(num(states.get(f'number.{zone}_{preset}_temperature')))
    dhw = active('dhw_dhw') if states.get('select.dhw_mode') == 'schedule' else None
    return (*targets, dhw, active('heat_pump_heat_pump'))


def actual(archive, parts):
    total = 0.
    for ts, fraction in parts:
        load = num(archive.get(ts, {}).get('load_kwh'))
        if load is None:
            return None
        total += load*fraction
    return total


def ensemble(values, history):
    # Learn a convex blend from completed windows in the same horizon band.
    # Shrink towards production when evidence is sparse.
    if not history:
        return .75*values[0]+.25*values[1], .25
    def loss(i):
        w = i/10
        return (sum(abs((1-w)*p+w*a-y) for p,a,y in history) +
                2*abs(w-.25))
    w = min(range(11), key=loss)/10
    return values[0]*(1-w)+values[1]*w, w

def trend(archive, end):
    """Mean daily usage over 3, 7 and 14 days. Reject incomplete days."""
    result = []
    daily = []
    for day in range(1, 15):
        start = end - day*DAY
        energy = actual(archive, ((start+i*HOUR, 1) for i in range(24)))
        if energy is not None:
            daily.append(energy)
        if day in (3, 7, 14):
            result.append(round(sum(daily)/len(daily), 2) if len(daily)*2 >= day else None)
    return result


def distance(x, y, scale, missing=.5):
    return min(9., ((x-y)/scale)**2) if x is not None and y is not None else missing


def events(day):
    # Calendar effects known in advance. Never label real usage from future data.
    return (day.month, day.day) in ((12,24),(12,25),(12,26),(12,31),(1,1))


def compare(now, finish, rows, archive, context, weather, states, history=(), count=24,
            recency=180, bad=(), schedules=None):
    """Compare local clock hours only. Analogues must end before forecast issue."""
    tz = now.tzinfo
    issue = now.timestamp()
    start = int(issue//HOUR)*HOUR
    base = {int(r['ts']): r for r in rows}
    parts = [(ts, (min(finish,ts+HOUR)-max(issue,ts))/HOUR)
             for ts in range(start, int(finish), HOUR)]
    if not parts or any(ts not in base for ts,_ in parts):
        return None
    times = [datetime.fromtimestamp(ts, tz) for ts,_ in parts]
    features = []
    for (ts, frac), local in zip(parts, times):
        # Account for half-hour changes, including a partial current hour.
        slots = []
        for delta in (0,1800):
            seconds = min(ts+delta+1800, finish)-max(issue,ts+delta)
            if seconds > 0:
                slots.append((seconds/HOUR, schedule(states, local+timedelta(seconds=delta))))
        features.append(slots)
    recent = trend(archive, start)
    latest = context.get(start-HOUR, {})
    current = [num(states.get('sensor.'+z+'_thermostat_temperature')) for z in ('downstairs','upstairs')]
    rooms = ('downstairs_room_c','upstairs_room_c')
    current = [x if x is not None else num(latest.get(k)) for x,k in zip(current,rooms)]
    water = num(states.get('sensor.dhw_temperature', latest.get('dhw_c')))
    hours = sum(f for _,f in parts)
    production = sum(base[t]['load']*f for t,f in parts)
    candidates = []
    oldest = datetime.fromtimestamp(min(archive), tz).date()
    for age in range(1, (now.date()-oldest).days+1):
        delta = timedelta(days=age)
        day = now.date()-delta
        if str(day) in bad:
            continue
        first = int((times[0]-delta).timestamp())
        if first+len(times)*HOUR > start or num(archive.get(first,{}).get('load_kwh')) is None:
            continue
        previous = context.get(first-HOUR, {})
        dist = (0 if day.weekday()==now.weekday() else
                .7 if (day.weekday()<5)==(now.weekday()<5) else 1.8)
        dist += .45*(1-cos(2*pi*age/365.25)) + 2*(events(day)!=events(now.date()))
        energy = temperature = 0.
        for i,(ts,f) in enumerate(parts):
            old = first+i*HOUR
            local = datetime.fromtimestamp(old,tz)
            record = archive.get(old,{})
            val = num(record.get('load_kwh'))
            met = weather.get(old,{})
            temp = num(record.get('outdoor_mean_c'))
            if temp is None:
                temp = num(met.get('temperature_c'))
            if (val is None or temp is None or local.hour != times[i].hour
                    or str(local.date()) in bad):
                break
            energy += val*f
            temperature += temp*f
            dist += f/hours*(distance(base[ts]['temperature'],temp,3)
                             + .35*distance(base[ts]['cloud'],num(met.get('cloud_percent')),35))
            # For older days without logged schedules, compare measured room
            # deficits against today's planned targets, not invented past settings.
            for fraction, target in features[i]:
                penalty = 0.
                for j, key in enumerate(rooms):
                    if target[j] and target[3] is not False and current[j] is not None:
                        room = num(previous.get(key))
                        penalty += distance(max(0,target[j]+.5-current[j]),
                                            max(0,target[j]+.5-room) if room is not None else None,1)
                if target[2]:
                    penalty += distance(water,num(previous.get('dhw_c')),5)
                if schedules and str(local.date()) in schedules:
                    past = schedule(schedules[str(local.date())], local)
                    penalty += sum(x!=y for x,y in zip(target,past) if None not in (x,y))
                dist += .45*fraction*penalty/hours
        else:
            past_trend = trend(archive,first)
            dist += sum(.18*distance(x,y,10) for x,y in zip(recent,past_trend))
            candidates.append((dist,age,energy,temperature/hours,str(day)))
    chosen = nsmallest(max(1,min(int(count),60)), candidates)
    if len(chosen)<4:
        return None
    weights = [exp(-min(30,d)/2)*(.35+.65*exp(-age/max(recency,30)))
               for d,age,*_ in chosen]
    total = sum(weights)
    analog = sum(w*r[2] for w,r in zip(weights,chosen))/total
    hybrid, share = ensemble((production,analog),history)
    examples = [dict(day=r[4],kwh=round(r[2],2),temp=round(r[3],1),
                     weight=round(100*w/total,1)) for w,r in
                sorted(zip(weights,chosen),reverse=True)[:4]]
    return dict(issued=now.isoformat(), end=finish, production=round(production,3),
                analog=round(analog,3), hybrid=round(hybrid,3), share=share,
                matches=len(chosen), examples=examples, trends=recent,
                target_c=round(sum(base[t]['temperature']*f for t,f in parts)/hours,1),
                schedules=[list(x) for x in dict.fromkeys(x for slots in features for _,x in slots)],
                parts=parts)
