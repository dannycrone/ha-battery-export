"""Similar-day learning across every reliable archived season; no hard age cutoff."""
from datetime import datetime,timedelta
from math import exp,sin,cos,pi,radians,sqrt
from .historical import percentile

def weighted_quantile(values,weights,q):
    pairs=sorted(zip(values,weights));total=sum(weights)
    if not pairs or total<=0:raise ValueError('No weighted samples')
    target=total*q/100;running=0
    for value,weight in pairs:
        running+=weight
        if running>=target:return value
    return pairs[-1][0]

def daylight_proxy(day):
    # Cyclic season distance rather than a calendar-month boundary.
    n=day.timetuple().tm_yday
    return sin(2*pi*n/365.2425),cos(2*pi*n/365.2425)

def build_days(archive,weather,tz):
    """Keep measured channels separate. Missing ASHP is never invented."""
    days={};biases=[]
    for ts,row in sorted(archive.items()):
        w=weather.get(ts,{})
        try:
            if row.get('outdoor_mean_c','')!='' and w.get('temperature_c','')!='':
                biases.append(float(row['outdoor_mean_c'])-float(w['temperature_c']))
        except (ValueError,TypeError):pass
    bias=percentile(biases,50) if biases else 0
    for ts,row in sorted(archive.items()):
        d=datetime.fromtimestamp(ts,tz);key=str(d.date());w=weather.get(ts,{})
        def number(v):
            try:return float(v) if v not in ('',None) else None
            except (TypeError,ValueError):return None
        measured=number(row.get('outdoor_mean_c'));regional=number(w.get('temperature_c'))
        temp=measured if measured is not None else regional+bias if regional is not None else None
        load=number(row.get('load_kwh'));pv=number(row.get('solar_kwh'))
        if temp is None or load is None:continue
        # Do not use duplicate local hours (autumn DST) as a fictitious 24h day.
        day=days.setdefault(key,dict(date=key,weekday=d.weekday(),hours={},duplicate=False))
        hr=str(d.hour)
        if hr in day['hours']:day['duplicate']=True
        day['hours'][hr]=dict(temp=temp,cloud=number(w.get('cloud_percent')),
            radiation=number(w.get('shortwave_wm2')),load=load,heat=number(row.get('ashp_kwh')),solar=pv,
            temperature_source='local_sensor' if measured is not None else 'regional_bias_adjusted')
    complete=[v for v in days.values() if len(v['hours'])==24 and not v['duplicate']]
    means={d['date']:sum(h['temp'] for h in d['hours'].values())/24 for d in complete}
    for d in complete:
        yesterday=str(datetime.fromisoformat(d['date']).date()-timedelta(days=1))
        d['previous_temperature']=means.get(yesterday)
    return complete,dict(regional_temperature_bias_c=round(bias,3),overlap_hours=len(biases),
        complete_matched_days=len(complete),weather_days=sum(any(h['cloud'] is not None for h in d['hours'].values()) for d in complete))

def choose_days(days,target,day,tz,half_life=180,count=24,previous_temperature=None,as_of=None):
    """Rank by matched weather trajectory, season, exact weekday and recency.

    Every historical day is eligible. Age weights have a floor, so older seasonal
    examples are retained. Future and same-day examples are strictly excluded.
    """
    sa,ca=daylight_proxy(day);ranked=[]
    for d in days:
        old=datetime.fromisoformat(d['date']).date()
        if old>=day or (as_of is not None and old>=as_of):continue
        overlap=[(r,d['hours'].get(str(datetime.fromtimestamp(r['ts'],tz).hour))) for r in target]
        overlap=[(r,h) for r,h in overlap if h]
        if len(overlap)<len(target) or not overlap:continue
        tdist=sum(((r['temperature']-h['temp'])/3)**2 for r,h in overlap)/len(overlap)
        cloud=[((r['cloud']-h['cloud'])/35)**2 for r,h in overlap if h['cloud'] is not None]
        cloud_dist=sum(cloud)/len(cloud) if cloud else .7
        radiation=[((r['radiation']-h['radiation'])/200)**2 for r,h in overlap if r.get('radiation') is not None and h['radiation'] is not None]
        sun_dist=sum(radiation)/len(radiation) if radiation else 0
        sb,cb=daylight_proxy(old);season=((sa-sb)**2+(ca-cb)**2)*.7
        weekday=0 if day.weekday()==d['weekday'] else .8 if (day.weekday()>=5)==(d['weekday']>=5) else 1.8
        lag=((previous_temperature-d['previous_temperature'])/4)**2*.3 if previous_temperature is not None and d.get('previous_temperature') is not None else 0
        distance=tdist+cloud_dist*.65+sun_dist*.5+season+weekday+lag
        age=(day-old).days;recent=.35+.65*exp(-age/max(30,half_life))
        weight=exp(-min(30,distance)/2)*recent
        ranked.append((distance,weight,d))
    ranked.sort(key=lambda x:x[0]);selected=ranked[:int(count)]
    total=sum(x[1] for x in selected)
    effective=total*total/sum(x[1]**2 for x in selected) if total else 0
    return selected,effective

def predict_days(model,base,now,tz,half_life=180,count=24,as_of=None):
    days=model.get('analog_days',[])
    if len(days)<14:return base
    groups={}
    for r in base:groups.setdefault(str(datetime.fromtimestamp(r['ts'],tz).date()),[]).append(r)
    out=[]
    for key,rs in groups.items():
        target_day=datetime.fromisoformat(key).date()
        previous_key=str(target_day-timedelta(days=1))
        prev=next((d for d in days if d['date']==previous_key),None)
        previous=sum(x['temp'] for x in prev['hours'].values())/24 if prev else None
        selected,effective=choose_days(days,rs,target_day,tz,half_life,count,previous,as_of or now.date())
        if len(selected)<7 or effective<4:
            out.extend(dict(r,match_status='Sparse similar days; broad weather fallback') for r in rs);continue
        total=sum(w for _,w,_ in selected)
        for r in rs:
            hr=str(datetime.fromtimestamp(r['ts'],tz).hour)
            load=sum(w*d['hours'][hr]['load'] for _,w,d in selected)/total
            heats=[(w,d['hours'][hr]['heat']) for _,w,d in selected if d['hours'][hr]['heat'] is not None]
            heat=sum(w*v for w,v in heats)/sum(w for w,v in heats) if heats else r['heat']
            sun=[(w,d['hours'][hr]['solar']) for _,w,d in selected if d['hours'][hr]['solar'] is not None]
            solar=sum(w*v for w,v in sun)/sum(w for w,v in sun) if sun else r['solar']
            if r['solar']==0:solar=0 # astronomical darkness, never an optimistic solar night
            examples=[dict(date=d['date'],weekday=d['weekday'],weight=round(w/total,4),
                temperature_c=round(d['hours'][hr]['temp'],1),cloud_percent=d['hours'][hr]['cloud'],
                load_kwh=round(d['hours'][hr]['load'],3)) for _,w,d in selected[:7]]
            out.append(dict(r,load=max(0,load),heat=min(load,max(0,heat)),other=max(0,load-heat),
                solar=min(12.32,max(0,solar)),effective_similar_days=round(effective,1),
                similar_days=examples,match_status='Weather and weekday matched across all history',
                analog_samples=[dict(date=d['date'],weight=w,load=d['hours'][hr]['load']) for _,w,d in selected]))
    return sorted(out,key=lambda r:r['ts'])

def matched_window_band(rows,parts,expected,q):
    """Weighted whole-window upper band; never sum independent hourly peaks."""
    samples={}
    for r,f in parts:
        for a in r.get('analog_samples',[]):
            d=samples.setdefault(a['date'],dict(load=0,weight=a['weight'],parts=0))
            d['load']+=a['load']*f;d['parts']+=1
    # Windows crossing local midnight need separate daily samples; use the existing
    # correlated broad residual band rather than pretending one day spans both.
    good=[v for v in samples.values() if v['parts']==len(parts)]
    if len(good)<7:return 0
    upper=weighted_quantile([v['load'] for v in good],[v['weight'] for v in good],q)
    return max(0,upper-expected)

def attach_seasonal(model,archive,weather,tz,forecast_rows=None):
    days,info=build_days(archive,weather,tz)
    model=dict(model,version=2,analog_days=days,seasonal=info)
    if days:
        model['from_date']=days[0]['date'];model['to_date']=days[-1]['date']
        model['hours_count']=sum(len(d['hours']) for d in days)
        temps=[h['temp'] for d in days for h in d['hours'].values()]
        model['temp_min']=min(temps);model['temp_max']=max(temps)
        model['seasonal'].update(training_start=days[0]['date'],training_end=days[-1]['date'],
            months=sorted({d['date'][:7] for d in days}),seasonal_coverage='Observed history; a complete year is not assumed')
    # Genuine provider fixed-lead archived weather, retrospective energy algorithm.
    forecasts={int(r['valid_utc_hour']):r for r in forecast_rows or [] if r.get('kind')=='archived_fixed_lead_24h'}
    absolute=[];solar_errors=[];baseline=[];tested=[]
    for d in days[-28:]:
        day=datetime.fromisoformat(d['date']).date();prior=[x for x in days if x['date']<d['date']]
        if len(prior)<28:continue
        now=datetime.combine(day,datetime.min.time(),tz);base=[];truth=[]
        for hr in range(24):
            ts=int(now.timestamp())+hr*3600;f=forecasts.get(ts);actual=d['hours'].get(str(hr))
            if not f or not actual or f.get('temperature_c','') in ('',None):continue
            base.append(dict(ts=ts,temperature=float(f['temperature_c']),cloud=float(f['cloud_percent']) if f.get('cloud_percent') not in ('',None) else 100,
                radiation=float(f['shortwave_wm2']) if f.get('shortwave_wm2') not in ('',None) else None,
                load=0,heat=0,other=0,solar=1 if float(f.get('shortwave_wm2') or 0)>0 else 0))
            truth.append(actual)
        if len(base)!=24:continue
        pred=predict_days(model,base,now,tz,as_of=day)
        if any(not r.get('analog_samples') for r in pred):continue
        tested.append(d['date'])
        for hr,(r,a) in enumerate(zip(pred,truth)):
            absolute.append(abs(r['load']-a['load']))
            prev=[p['hours'][str(hr)]['load'] for p in prior]
            baseline.append(abs(percentile(prev,50)-a['load']))
            if a.get('solar') is not None:solar_errors.append(abs(r['solar']-a['solar']))
    model['seasonal']['backtest']=dict(kind='Retrospective walk-forward using archived 24h-lead ECMWF forecasts; not live controller predictions',
        days=len(tested),hours=len(absolute),house_mae_kwh=round(sum(absolute)/len(absolute),3) if absolute else None,
        clock_baseline_mae_kwh=round(sum(baseline)/len(baseline),3) if baseline else None,
        solar_mae_kwh=round(sum(solar_errors)/len(solar_errors),3) if solar_errors else None,
        from_date=tested[0] if tested else None,to_date=tested[-1] if tested else None)
    return model
