"""Local, bounded, explainable weather learning. No external AI or dependencies.

Energy is AC kWh. Training uses prior completed hours only. Validation is temporal,
not a random split. Live forecast vintages are scored separately from hindsight.
"""
from datetime import datetime, timedelta, timezone
from math import sin, cos, radians, pi, isfinite
from .historical import percentile
from .logic import wall, cheap_window

def indexed(rows, field='change', low=0, high=40):
    result={}
    for r in rows:
        v=r.get(field); t=r.get('start')
        if t is None or not isinstance(v,(int,float)) or not isfinite(v) or not low<=v<=high: continue
        t=float(t); t=t/1000 if t>1e11 else t
        result[int(t)]=float(v)
    return result

def elevation(ts, latitude, longitude):
    """Approximate solar elevation (degrees); only a predictor, not astronomy control."""
    d=datetime.fromtimestamp(ts,timezone.utc); n=d.timetuple().tm_yday
    b=2*pi*(n-81)/364
    eot=9.87*sin(2*b)-7.53*cos(b)-1.5*sin(b)
    hour=d.hour+d.minute/60+longitude/15+eot/60
    dec=radians(23.45*sin(2*pi*(284+n)/365))
    from math import asin, degrees
    return degrees(asin(sin(radians(latitude))*sin(dec)+cos(radians(latitude))*cos(dec)*cos(radians(15*(hour-12)))))

def fit_heat(rows,tz):
    means={}
    for h in range(24):
        a=[r for r in rows if datetime.fromtimestamp(r['ts'],tz).hour==h]
        means[h]=(sum(x['temp'] for x in a)/len(a),sum(x['heat'] for x in a)/len(a)) if a else (8,0)
    num=den=0.
    for r in rows:
        mt,mh=means[datetime.fromtimestamp(r['ts'],tz).hour]
        num+=(r['temp']-mt)*(r['heat']-mh);den+=(r['temp']-mt)**2
    # Warm weather cannot be learned to increase heating. Ridge limits unstable slopes.
    slope=min(0.,num/(den+40))
    return {'slope':slope,'hours':[{'temp':means[h][0],'heat':means[h][1]} for h in range(24)]}

def heat_at(fit,temp,hour):
    p=fit['hours'][hour]
    return max(0,min(12,p['heat']+fit['slope']*(temp-p['temp'])))

def build_learning(load,heat,temp,solar,tz,latitude,longitude):
    l,h,t,p=indexed(load),indexed(heat,high=15),indexed(temp,'mean',-30,45),indexed(solar,high=15)
    rows=[dict(ts=ts,load=l[ts],heat=h[ts],temp=t[ts],solar=p.get(ts))
          for ts in sorted(l.keys()&h.keys()&t.keys()) if h[ts]<=l[ts]+.35]
    if len(rows)<336: raise ValueError('Need at least 336 aligned load/ASHP/temperature hours')
    split=rows[-1]['ts']-14*86400
    train=[r for r in rows if r['ts']<split];test=[r for r in rows if r['ts']>=split]
    if len(train)<168 or len(test)<168: raise ValueError('Insufficient chronological validation history')
    fit=fit_heat(train,tz)
    errs=[];base=[]
    for r in test:
        hr=datetime.fromtimestamp(r['ts'],tz).hour
        errs.append(abs(r['heat']-heat_at(fit,r['temp'],hr)))
        base.append(abs(r['heat']-fit['hours'][hr]['heat']))
    model=fit_heat(rows,tz)
    other=[];pv=[]
    for hr in range(24):
        # Weekday/weekend patterns; retain all other usage (including any EV).
        groups=[]
        for weekend in (False,True):
            a=[max(0,r['load']-r['heat']) for r in rows if datetime.fromtimestamp(r['ts'],tz).hour==hr and (datetime.fromtimestamp(r['ts'],tz).weekday()>=5)==weekend]
            groups.append(percentile(a,50) if len(a)>=7 else percentile([max(0,r['load']-r['heat']) for r in rows if datetime.fromtimestamp(r['ts'],tz).hour==hr],50))
        other.append(groups)
        ratios=[]
        for r in rows:
            if datetime.fromtimestamp(r['ts'],tz).hour!=hr or r['solar'] is None: continue
            sun=max(0,sin(radians(elevation(r['ts']+1800,latitude,longitude))))
            if sun>.03: ratios.append(r['solar']/sun)
        pv.append(percentile(ratios,90) if ratios else 0)
    # Whole-day residual vectors preserve correlated appliance/heating surprises.
    days={}
    for r in rows:
        d=datetime.fromtimestamp(r['ts'],tz); hr=d.hour
        prediction=heat_at(model,r['temp'],hr)+other[hr][int(d.weekday()>=5)]
        days.setdefault(str(d.date()),{})[str(hr)]=r['load']-prediction
    model.update(version=1,from_date=str(datetime.fromtimestamp(rows[0]['ts'],tz).date()),
        to_date=str(datetime.fromtimestamp(rows[-1]['ts'],tz).date()),hours_count=len(rows),
        temp_min=min(t.values()),temp_max=max(t.values()),other=other,pv=pv,
        residual_days=[v for v in days.values() if len(v)==24],
        validation={'hours':len(test),'weather_mae_kwh':round(sum(errs)/len(errs),3),
                    'clock_only_mae_kwh':round(sum(base)/len(base),3),
                    'improves':sum(errs)<=sum(base),'kind':'Held-out actual temperature; not archived forecast accuracy'})
    return model

def timeline(model,weather,now,tz,lat,lon,bias=0,half_life=180,count=24):
    """Use forecast temperatures/clouds, never actual future observations."""
    result=[]
    for w in weather:
        try:
            ts=datetime.fromisoformat(w['datetime']).timestamp()
            temp=float(w['temperature']);cloud=float(w.get('cloud_coverage',100))
            if not isfinite(temp) or not -30<=temp<=45 or not 0<=cloud<=100: continue
            if ts+3600<=now.timestamp() or ts>now.timestamp()+48*3600: continue
            d=datetime.fromtimestamp(ts,tz);hr=d.hour
            adjusted=temp+bias*max(0,1-max(0,ts-now.timestamp())/(6*3600))
            heat=heat_at(model,adjusted,hr)
            other=model['other'][hr][int(d.weekday()>=5)]
            sun=max(0,sin(radians(elevation(ts+1800,lat,lon))))
            pv=min(12.32,model['pv'][hr]*sun*(1-.75*cloud/100))
            result.append(dict(ts=ts,temperature=round(adjusted,2),cloud=cloud,radiation=w.get('shortwave_radiation'),
                heat=heat,other=other,load=heat+other,solar=pv))
        except (KeyError,TypeError,ValueError,OverflowError): continue
    if model.get('version',1)>=2:
        from .seasonal import predict_days
        return predict_days(model,sorted(result,key=lambda r:r['ts']),now,tz,half_life,count)
    return sorted(result,key=lambda r:r['ts'])

def window_prediction(model,rows,now,settings,historical,percentile_choice,live_scores,solar_scores):
    active,next_window=cheap_window(now,settings)
    if active: return historical
    if not next_window or not historical: return None
    start=now.timestamp();end=next_window[0];cursor=start;parts=[]
    for r in rows:
        a=max(start,r['ts']); b=min(end,r['ts']+3600)
        if b<=a: continue
        if a>cursor+1: return None
        parts.append((r,(b-a)/3600));cursor=b
    if cursor<end-1: return None
    expected=sum(r['load']*f for r,f in parts)
    heat=sum(r['heat']*f for r,f in parts);pv=sum(r['solar']*f for r,f in parts)
    residuals=[]
    for day in model['residual_days']:
        if all(str(datetime.fromtimestamp(r['ts'],now.tzinfo).hour) in day for r,f in parts):
            residuals.append(sum(day[str(datetime.fromtimestamp(r['ts'],now.tzinfo).hour)]*f for r,f in parts))
    if len(residuals)<14: return None
    family='1.5.0' if model.get('ml') and all(r.get('model_family')=='1.5.0' for r,f in parts) else '1.3.0'
    live=[x for x in live_scores if x.get('valid') and x.get('cheap_start')==settings['cheap_start'] and x.get('family','1.3.0')==family]
    # A 17:00 forecast miss is not a 23:00 remaining-hour error. Only compare
    # forward windows with the same local start and elapsed duration; old
    # scores without this metadata remain evidence, not an all-evening buffer.
    duration=(end-start)/3600
    minute=now.hour*60+now.minute+now.second/60
    matched_live=[x for x in live if isinstance(x.get('remaining_hours'),(int,float))
        and isinstance(x.get('local_start_minute'),(int,float))
        and abs(x['remaining_hours']-duration)<=.25
        and min(abs(x['local_start_minute']-minute),1440-abs(x['local_start_minute']-minute))<=15]
    live_errors=[x['actual']-x['expected'] for x in matched_live]
    band=max(0,percentile(residuals,percentile_choice),percentile(live_errors,percentile_choice) if live_errors else 0)
    from .seasonal import matched_window_band
    similar_band=matched_window_band(rows,parts,expected,percentile_choice)
    if similar_band and all(r.get('effective_similar_days',0)>=4 for r,f in parts):
        band=max(similar_band,percentile(live_errors,percentile_choice) if live_errors else 0)
    ml=model.get('ml') if all(r.get('model_family')=='1.5.0' for r,f in parts) else None
    calibrated=None
    if ml:
        from .ml_model import window_band
        calibrated=window_band(ml,parts,percentile_choice)
        if calibrated:band=max(calibrated['band_kwh'],percentile(live_errors,percentile_choice) if live_errors else 0)
    valid_sun=[x for x in solar_scores if x['predicted']>.15 and x.get('family','1.3.0')==family]
    sun_days={x['day'] for x in valid_sun}
    solar_factor=min(1,max(0,percentile([x['actual']/x['predicted'] for x in valid_sun],10))) if len(sun_days)>=14 and len(valid_sun)>=30 else 0
    # Reserve peak cumulative deficit, never spend afternoon sun before sunrise.
    cumulative=peak=0
    for r,f in parts:
        cumulative+=(r['load']-r['solar']*solar_factor)*f
        peak=max(peak,cumulative)
    candidate=peak+band
    graduated=len({x['day'] for x in live})>=14 and model['validation']['improves']
    if ml:graduated=len({x['day'] for x in live})>=14 and calibrated is not None and not ml.get('source_inconsistencies',0) and ml.get('source_audit_passed',False) and ml['calibration']['selected_house_mae_kwh']<=ml['calibration']['baseline_house_mae_kwh']
    # Audited, chronologically calibrated metered models already include a
    # remaining-window error quantile. Do not add an unrelated raw-demand
    # quantile from colder evenings on top. Live qualification is reported
    # honestly and continues; missing/audit-failed models keep the fallback.
    rolling_calibrated=bool(ml and calibrated and calibrated['days']>=10
        and ml.get('calibration',{}).get('days',0)>=14
        and not ml.get('source_inconsistencies',0) and ml.get('source_audit_passed',False)
        and ml['calibration']['selected_house_mae_kwh']<=ml['calibration']['baseline_house_mae_kwh'])
    keep_historical_floor=not (graduated or rolling_calibrated) or settings.get('protect_tonight',False)
    required=max(candidate,historical['required_kwh']) if keep_historical_floor else candidate
    outside=any(r['temperature']<model['temp_min']-1 or r['temperature']>model['temp_max']+1 for r,f in parts)
    return dict(historical,expected_kwh=round(expected,3),required_kwh=round(required,3),
        uncertainty_kwh=round(max(0,required-expected),3),model_uncertainty_kwh=round(band,3),
        historical_floor_uplift_kwh=round(max(0,required-candidate),3),
        candidate_required_kwh=round(candidate,3),calibration_window=calibrated,
        expected_net_kwh=round(cumulative,3),expected_peak_deficit_kwh=round(peak,3),
        historical_reference_kwh=historical['required_kwh'],
        reserve_policy='rolling_calibrated' if rolling_calibrated and not keep_historical_floor else 'historical_safety_floor' if keep_historical_floor else 'rolling_live_validated',
        matching_live_windows=len(matched_live),remaining_hours=round(duration,3),
        prediction_engine='Metered nonlinear/weekday model' if ml else 'Similar-day statistical model',
        component_targets='Same measured household/ASHP hours' if ml else 'Mixed historical ASHP coverage',
        heating_kwh=round(heat,3),
        other_kwh=round(expected-heat,3),solar_expected_kwh=round(pv,3),
        solar_credit_kwh=round(pv*solar_factor,3),solar_factor=round(solar_factor,3),
        weather_min_c=round(min(r['temperature'] for r,f in parts),1),
        weather_max_c=round(max(r['temperature'] for r,f in parts),1),
        weather_out_of_range=outside,live_validation_days=len({x['day'] for x in live}),
        learning_mode=('Rolling calibrated model; live validation building' if not graduated else 'Rolling calibrated model; live validated') if rolling_calibrated and not keep_historical_floor else ('Metered model active' if ml else 'Weather model active') if graduated and not keep_historical_floor else ('Metered model with historical safety floor' if ml else 'Learning with historical safety floor'),
        solar_learning_days=len(sun_days),model_validation=model['validation'],
        similar_days=parts[0][0].get('similar_days',[]),
        effective_similar_days=min((r.get('effective_similar_days',0) for r,f in parts),default=0),
        match_method=parts[0][0].get('match_status','Broad weather model'))
