"""Empirical remaining-household-energy model from recorder hourly changes.

Only aggregate quantiles are retained. No credentials or raw household history.
"""
from datetime import datetime, timedelta, timezone
from math import isfinite
from .logic import wall

def percentile(values, percent):
    a=sorted(values)
    if not a: raise ValueError('No samples')
    x=(len(a)-1)*percent/100
    low=int(x);frac=x-low
    return a[low]*(1-frac)+a[min(low+1,len(a)-1)]*frac

def build_model(rows, tz, cheap_start, as_of=None):
    """Use complete observed windows; reject missing, negative or impossible hours.

    Partial hours are apportioned uniformly because long-term data is hourly.
    Quantiles are taken over complete daily windows, not summed hourly quantiles.
    """
    clean={}
    for row in rows:
        value=row.get('change');stamp=row.get('start')
        if value is None or stamp is None: continue
        stamp=float(stamp)
        if stamp>1e11: stamp/=1000
        if isfinite(value) and 0<=value<=40:
            clean[int(stamp)]=float(value)
    days=sorted({datetime.fromtimestamp(ts,tz).date() for ts in clean})
    slots=[]
    for minute in range(0,1440,30):
        samples=[]
        for day in days:
            start=wall(day,f'{minute//60:02d}:{minute%60:02d}:00',tz)
            end=wall(day,cheap_start,tz)
            if end<start: end=wall(day+timedelta(days=1),cheap_start,tz)
            cursor=start;total=0.;valid=True
            while cursor<end:
                hour=int(cursor//3600)*3600
                if hour not in clean: valid=False;break
                stop=min(end,hour+3600)
                total+=clean[hour]*(stop-cursor)/3600
                cursor=stop
            if valid: samples.append(total)
        item={'minute':minute,'sample_count':len(samples)}
        if samples:
            item.update({f'p{p}':round(percentile(samples,p),4) for p in (50,80,90,95,99)})
            item['max']=round(max(samples),4)
        slots.append(item)
    if len(days)<14 or any(x['sample_count']<14 for x in slots):
        raise ValueError('At least 14 complete daily windows are required')
    return {'version':1,'cheap_start':cheap_start,'timezone':str(tz),
        'from':str(days[0]),'to':str(days[-1]),'complete_days':len(days),
        'as_of':as_of or datetime.now(timezone.utc).isoformat(),
        'resolution':'Hourly energy, apportioned for partial hours; 30-minute forecast grid',
        'source':'Whole-house load energy, including heating, laundry and any EV use; no solar credit',
        'slots':slots}

def forecast(model, now, cheap_start, percentile_choice=90):
    """Interpolate aggregate remaining-energy quantiles between adjacent grid slots."""
    if not model or model.get('cheap_start')!=cheap_start: return None
    try:
        age=(now.date()-datetime.fromisoformat(model['to']).date()).days
        if age<0 or age>8: return None
        minute=now.hour*60+now.minute+now.second/60
        i=int(minute//30);weight=(minute%30)/30
        a,b=model['slots'][i],model['slots'][(i+1)%48]
        if min(a['sample_count'],b['sample_count'])<14: return None
        choice=min((50,80,90,95,99),key=lambda p:abs(p-percentile_choice))
        interp=lambda key:a[key]*(1-weight)+b[key]*weight
        expected=interp('p50');upper=interp(f'p{choice}')
        return {'expected_kwh':round(expected,3),'required_kwh':round(upper,3),
            'uncertainty_kwh':round(max(0,upper-expected),3),'percentile':choice,
            'sample_count':min(a['sample_count'],b['sample_count']),
            'history_from':model['from'],'history_to':model['to'],'age_days':age,
            'resolution':model['resolution']}
    except (KeyError,ValueError,TypeError,IndexError):
        return None
