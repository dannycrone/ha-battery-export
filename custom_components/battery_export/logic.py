"""Pure planning logic: no Home Assistant imports, I/O or inverter commands."""
from __future__ import annotations
from datetime import datetime, timedelta, time, timezone
from math import floor, isfinite

UTC = timezone.utc

def wall(day, value, tz, end=False):
    """Resolve local wall time; ambiguous end uses first fold (conservative).

    Nonexistent spring time advances to the first real minute. All durations
    below use POSIX timestamps, not wall-clock datetime subtraction.
    """
    t = time.fromisoformat(value)
    d = datetime.combine(day, t).replace(tzinfo=tz, fold=0)
    for _ in range(181):
        roundtrip = datetime.fromtimestamp(d.timestamp(), tz)
        if roundtrip.replace(tzinfo=None) == d.replace(tzinfo=None):
            return d.timestamp()
        d += timedelta(minutes=1)
    raise ValueError("Unresolvable local time")

def windows(now, start, end, days=None):
    result = []
    for offset in range(-1, 9):
        day = now.date() + timedelta(days=offset)
        if days is not None and day.strftime('%a').lower() not in days:
            continue
        if start == end:
            continue  # equal bounds mean disabled, never a 24h window
        finish = day + timedelta(days=int(end <= start))
        result.append((wall(day, start, now.tzinfo), wall(finish, end, now.tzinfo), str(day)))
    return result

def cheap_window(now, s):
    ts = now.timestamp()
    ws = windows(now, s['cheap_start'], s['cheap_end'])
    active = next((w for w in ws if w[0] <= ts < w[1]), None)
    future = next((w for w in ws if w[0] > ts), None)
    return active, future

def protect_until(now, settings):
    """Next configured charging start, even when charging is already active.

    Persist this absolute deadline; never roll it forward on restart/expiry.
    The same wall-time resolver as charging handles midnight and UK DST.
    """
    _, future=cheap_window(now,settings)
    if not future:
        raise ValueError('Protect tonight requires different cheap start and end times')
    return future[0]

def ordinary_window(now, s):
    days = {x.strip() for x in s['days'].lower().split(',')}
    ws = windows(now, s['export_start'], s['export_end'], days)
    trimmed = []
    for start, end, day in ws:
        d = datetime.fromtimestamp(start, now.tzinfo).date()
        deadline = wall(d + timedelta(days=int(s['export_deadline'] <= s['export_start'])), s['export_deadline'], now.tzinfo)
        trimmed.append((start, min(end, deadline), day))
    ts = now.timestamp()
    return (next((w for w in trimmed if w[0] <= ts < w[1]), None),
            next((w for w in trimmed if w[0] > ts), None))

def decide(now, s, telemetry, *, manual_end=0, event=None, override_end=0,
           protect_end=0, history_kw=0, history_forecast=None, budget_used=0, fault=''):
    ts = now.timestamp()
    out = dict(mode='Disabled', run=False, reason='Master disabled', deadline=0,
               reserve_soc=100., available_kwh=0., usable_kwh=0., command_minutes=0)
    cheap, next_cheap = cheap_window(now, s)
    ordinary, next_export = ordinary_window(now, s)
    out['next_cheap'] = datetime.fromtimestamp(next_cheap[0], now.tzinfo).isoformat() if next_cheap else None
    out['next_export'] = datetime.fromtimestamp(next_export[0], now.tzinfo).isoformat() if next_export else None
    # Values must have been validated/freshened by the runtime. Missing = no export.
    required = ('soc', 'load', 'solar', 'battery', 'grid')
    if any(not isinstance(telemetry.get(k), (float, int)) or not isfinite(telemetry[k]) for k in required):
        out['reason'] = 'Telemetry missing or stale'
        return out
    cap = min(s['capacity_kwh'], telemetry.get('capacity') or s['capacity_kwh'])
    soc = telemetry['soc']
    if not 0 <= soc <= 100 or cap <= 0:
        out['reason'] = 'Invalid SOC or capacity'
        return out
    eta = s['efficiency'] / 100
    hours = max(0, (next_cheap[0] - ts) / 3600) if next_cheap else 48
    if cheap:
        hours = 0
    demand_kw = s['household_kw']
    winter = s['winter_multiplier'] if now.month in (10,11,12,1,2,3) else 1
    if cheap:
        demand_kwh=0
    elif s['dynamic_reserve'] and history_forecast:
        # Forecast total remaining observed household energy, not instantaneous
        # power extrapolated throughout the evening. Historical spread is safety.
        demand_kwh = history_forecast['required_kwh'] * winter / eta
        demand_kw = history_forecast['expected_kwh'] / hours if hours>0 else 0
    else:
        demand_kwh = demand_kw * hours * winter / eta
    candidate = 'Manual' if manual_end > ts else 'Ordinary' if ordinary and s['ordinary_enabled'] else 'Waiting'
    deadline = manual_end if candidate == 'Manual' else ordinary[1] if candidate == 'Ordinary' else 0
    event_ok = bool(event and event.get('available') and not event.get('simulated')
        and event.get('direction') == 'export' and event.get('start', 0) + s['event_start_offset']*60 <= ts
        < event.get('end', 0) - s['event_end_offset']*60)
    axle_allowed = (s['axle_enabled'] and s['mode'] == 'Scheduled and Axle'
        and s['import_supplier'] != 'Intelligent Octopus Go' and s['allowed_event_type'] == 'Export only')
    if candidate != 'Manual' and axle_allowed and event_ok and event.get('approved'):
        candidate, deadline = 'Axle', event['end'] - s['event_end_offset']*60
    floor_soc = s['normal_reserve']
    if candidate == 'Axle' and s['event_reserve_authorised'] and not (s['protect_tonight'] and protect_end>ts):
        floor_soc = s['event_reserve']
    normal_reserve = max(10, floor_soc+s['safety_reserve']+demand_kwh/cap*100)
    event_margin = s.get('event_reward',0)+s.get('event_export_price',s['export_price'])-s.get('event_replacement_price',s['day_price'])/eta-s['wear_cost']
    event_economic = bool(candidate=='Axle' and s['event_reserve_authorised']
        and s.get('event_allow_peak_import',False) and s.get('event_prices_confirmed',False)
        and event_margin>=s.get('event_minimum_margin',0)
        and not (s['protect_tonight'] and protect_end>ts))
    # Only an approved, real Axle event may deliberately replace later demand
    # with paid grid imports. Manual/ordinary paths always retain household need.
    reserve = max(10, floor_soc + s['safety_reserve'],
                  floor_soc + (0 if event_economic else demand_kwh / cap * 100) + s['safety_reserve'])
    if s['protect_tonight'] and protect_end > ts:
        reserve = max(reserve, s['protect_reserve'])
    if override_end > ts:
        reserve = max(reserve, s['override_reserve'])
    reserve = min(100, max(reserve, s['final_soc']))
    # No-export projection is distinct from the risk-adjusted dispatch reserve.
    # Keep the minimum only once. A below-floor result means later grid supply,
    # not permission to discharge through the inverter minimum.
    expected_ac=0 if cheap else history_forecast.get('expected_net_kwh',history_forecast['expected_kwh']) if s['dynamic_reserve'] and history_forecast else demand_kw*hours
    expected_household=0 if cheap else history_forecast['expected_kwh'] if s['dynamic_reserve'] and history_forecast else demand_kw*hours
    expected_battery=expected_ac*winter/eta
    minimum_kwh=cap*max(10,s['normal_reserve'])/100
    stored=soc*cap/100
    expected_end=min(cap,stored-expected_battery)
    available = max(0., (soc-reserve)*cap/100)
    budget = max(0., s['energy_target']-budget_used) if s['energy_target'] > 0 else float('inf')
    # Conservative worst-case battery drain includes losses at full 12 kW.
    drain_kw = 12 / eta
    reaction_seconds = s['freshness_seconds'] + 5 + 20 + 30
    reaction_buffer = drain_kw * reaction_seconds / 3600
    start_deadband = cap*s['hysteresis_soc']/100
    buffer = reaction_buffer + start_deadband
    export_kw = max(0., 12*eta + telemetry['solar']/1000 - telemetry['load']/1000)
    # Choose a bounded segment from the configured maximum/deadline/budget.
    # Wait for that whole segment to fit, rather than chasing one-minute crumbs.
    segment = floor(min(s['command_minutes'], max(0,deadline-ts-30)/60,
                        budget/max(export_kw,.1)*60))
    minutes = segment if segment>=1 and available-buffer>=drain_kw*segment/60 else 0
    out.update(mode=candidate, deadline=deadline, reserve_soc=round(reserve,2),
               available_kwh=round(available*eta,3), usable_kwh=round(soc*cap/100,3),
               capacity_kwh=cap, hours_to_cheap=round(hours,2), demand_kw=round(demand_kw*winter,2),
               demand_kwh=round(demand_kwh,3), reserve_buffer_kwh=round(buffer,3),
               reaction_buffer_kwh=round(reaction_buffer,3),start_deadband_kwh=round(start_deadband,3),
               planned_segment_minutes=max(0,segment),
               margin_p=s['export_price']-s['night_price']/eta-s['wear_cost'],
               estimated_net_export_kw=round(export_kw,2), command_minutes=max(0,minutes),
               household_forecast=history_forecast,
               cheap_window_active=bool(cheap),expected_household_kwh=round(expected_household*winter,3),
               energy_above_minimum_kwh=round(max(0,stored-minimum_kwh),3),
               expected_remaining_battery_kwh=round(expected_battery,3),
               expected_stored_at_cheap_kwh=round(max(minimum_kwh,expected_end),3),
               expected_above_minimum_at_cheap_kwh=round(max(0,expected_end-minimum_kwh),3),
               expected_grid_supply_kwh=round(max(0,minimum_kwh-expected_end)*eta,3),
               reserve_shortfall_kwh=round(max(0,cap*reserve/100-stored),3),
               projection_assumption='No further export or charging; forecast household demand excludes EV; inverter minimum retained',
               household_reserve_soc=round(min(100,normal_reserve),2),
               event_spending_household=event_economic,event_margin_p=round(event_margin,3),
               event_total_export_price_p=s.get('event_reward',0)+s.get('event_export_price',s['export_price']),
               event_replacement_cost_p=round(s.get('event_replacement_price',s['day_price'])/eta+s['wear_cost'],3),
               estimated_later_import_kwh=round(max(0,demand_kwh-max(0,(reserve-floor_soc)*cap/100))*eta,3) if event_economic else 0,
               estimated_event_export_kwh=round(min(max(0,(available-buffer)*eta),export_kw*max(0,deadline-ts)/3600),3) if candidate=='Axle' else 0,
               window_key=('manual:'+str(manual_end) if candidate=='Manual' else
                           'axle:'+str(event.get('id')) if candidate=='Axle' else
                           'ordinary:'+ordinary[2] if ordinary else 'none'))
    reason = None
    if not s['enabled'] or s['mode']=='Disabled': reason='Master disabled'
    elif fault: reason='Fault latched: '+fault
    elif cheap: reason='Cheap charging window: export blocked'
    elif s['dynamic_reserve'] and not history_forecast and not event_economic: reason='Historical forecast unavailable, stale or awaiting tariff-window refresh'
    elif hours > s['forecast_horizon'] and not event_economic: reason='Reserve horizon exceeds configured maximum'
    elif candidate=='Waiting': reason='Outside export window'
    elif candidate=='Ordinary' and s['mode']=='Manual only': reason='Manual-only mode'
    elif candidate=='Ordinary' and out['margin_p'] < s['minimum_margin']: reason='Export margin too small'
    elif candidate=='Axle' and s.get('event_allow_peak_import',False) and not s.get('event_prices_confirmed',False): reason='Confirm Axle-event export and replacement prices first'
    elif candidate=='Axle' and event_margin < s.get('event_minimum_margin',0): reason='Axle reward does not cover conservative replacement cost and wear'
    elif s['battery_limit_kw'] < 12: reason='Native fast discharge cannot enforce a lower power setpoint'
    elif 12 + telemetry['solar']/1000 - telemetry['load']/1000 > s['grid_limit_kw']-s['grid_headroom_kw']: reason='Insufficient net export headroom'
    elif abs(min(0,telemetry['battery']))/1000 > s['battery_limit_kw']+.1: reason='Battery power exceeds stop threshold'
    elif max(0,-telemetry['grid'])/1000 > s['grid_limit_kw']: reason='Net grid export exceeds stop threshold'
    elif budget <= 0: reason='Window export-energy target reached'
    # All mode, telemetry, economics, deadline and power gates above apply both
    # to starts and to an owned running segment. Start hysteresis is not a stop
    # threshold: running needs the reaction buffer, not room for ANOTHER segment.
    continue_reason=reason
    if not continue_reason and available<=reaction_buffer:
        continue_reason='Household reserve and reaction buffer reached'
    if not reason and (minutes<1 or available<=buffer):
        reason='Waiting for surplus for a complete bounded segment or deadline/budget exhausted'
    out['continue_run']=continue_reason is None
    out['continue_reason']=continue_reason or 'Owned timed segment may continue above reserve and reaction buffer'
    out['estimated_event_revenue_gbp']=round(out['estimated_event_export_kwh']*out['event_total_export_price_p']/100,2)
    out['estimated_event_replacement_gbp']=round(out['estimated_event_export_kwh']*out['event_replacement_cost_p']/100,2)
    out['estimated_event_net_benefit_gbp']=round(out['estimated_event_revenue_gbp']-out['estimated_event_replacement_gbp'],2)
    out['reason'] = reason or ('Profitable Axle event: later household import authorised above emergency floor' if event_economic else 'Surplus available above household reserve')
    out['run'] = reason is None
    if reason=='Master disabled': out['mode']='Disabled'
    return out
