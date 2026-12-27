"""Safe, deterministic synthetic planning cases. No I/O or command imports."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .settings import SETTINGS
from .logic import decide, cheap_window, ordinary_window

def scenarios():
    s={k:v[2] for k,v in SETTINGS.items()}
    # Synthetic confirmed prices; installation defaults intentionally block export.
    s.update(night_price=5,export_price=15)
    s['enabled']=True
    s['dynamic_reserve']=False
    now=datetime(2026,12,26,21,0,tzinfo=ZoneInfo('Europe/London'))
    t=dict(soc=95.,capacity=40.96,load=4000.,solar=0.,battery=-4000.,grid=0.)
    results=[]
    def check(name,condition):
        assert condition,name
        results.append(name)
    def plan(changes=None,telemetry=None,at=None,**kwargs):
        return decide(at or now,{**s,**(changes or {})},{**t,**(telemetry or {})},**kwargs)
    check('ordinary standalone without Axle',plan()['run'])
    check('disabled gate',not plan({'enabled':False})['run'])
    check('mode disabled gate',not plan({'mode':'Disabled'})['run'])
    check('depleted reserve',not plan(telemetry={'soc':25})['run'])
    check('cold-weather protection raises reserve',plan({'protect_tonight':True,'protect_reserve':80},protect_end=now.timestamp()+3600)['reserve_soc']>=80)
    check('temporary reserve override',plan({'override_reserve':99},override_end=now.timestamp()+3600)['reserve_soc']==99)
    check('expired override ignored',plan({'override_reserve':99},override_end=now.timestamp()-1)['reserve_soc']<99)
    check('stale telemetry blocks',not plan(telemetry={'soc':None})['run'])
    check('NaN telemetry blocks',not plan(telemetry={'grid':float('nan')})['run'])
    check('latched command failure blocks restart',not plan(fault='command failed')['run'])
    check('inverter power limit cannot be falsely enforced',not plan({'battery_limit_kw':6})['run'])
    check('net grid export headroom',not plan(telemetry={'solar':12000})['run'])
    check('battery and meter power differ',plan()['estimated_net_export_kw']<12)
    check('energy target stops repeated segments',not plan({'energy_target':1},budget_used=1)['run'])
    check('insufficient revenue margin blocks ordinary',not plan({'export_price':1})['run'])
    check('capacity never assumes expansion',plan(telemetry={'capacity':61.44})['capacity_kwh']==40.96)
    check('final SOC cannot bypass reserve',plan({'final_soc':10,'normal_reserve':70,'safety_reserve':10})['reserve_soc']>=80)
    check('midnight cheap window active',cheap_window(datetime(2026,12,27,0,15,tzinfo=now.tzinfo),s)[0] is not None)
    at=datetime(2026,12,27,0,30,tzinfo=now.tzinfo)
    cross={**s,'export_start':'22:00:00','export_end':'02:00:00','export_deadline':'01:30:00','cheap_start':'03:00:00','cheap_end':'07:00:00','days':'sat'}
    check('cross-midnight export belongs to start day',ordinary_window(at,cross)[0][2]=='2026-12-26')
    check('equal window bounds disable',cheap_window(at,{**s,'cheap_start':'00:00:00','cheap_end':'00:00:00'})[0] is None)
    check('cheap window blocks manual',not plan(at=at,manual_end=at.timestamp()+600)['run'])
    event=dict(available=True,approved=True,start=now.timestamp()-60,end=now.timestamp()+3600,direction='export',id='fixture',simulated=False)
    axle={'mode':'Scheduled and Axle','axle_enabled':True,'import_supplier':'E.ON Next Drive Smart'}
    check('Axle priority over ordinary',plan(axle,event=event)['mode']=='Axle')
    check('manual priority over Axle',plan(axle,event=event,manual_end=now.timestamp()+600)['mode']=='Manual')
    check('IOG blocks Axle',plan({**axle,'import_supplier':'Intelligent Octopus Go'},event=event)['mode']!='Axle')
    check('cancelled event falls back to ordinary',plan(axle,event={'available':False})['mode']=='Ordinary')
    check('unavailable Axle never blocks ordinary',plan(axle,event={'available':False})['run'])
    check('import event not exported',plan(axle,event={**event,'direction':'import'})['mode']!='Axle')
    check('simulated event never drives live dispatch',plan(axle,event={**event,'simulated':True})['mode']!='Axle')
    check('separate event reserve needs authorisation',plan({**axle,'normal_reserve':50,'event_reserve':10},event=event)['reserve_soc']>=50)
    check('event reserve retains household need',plan({**axle,'event_reserve':10,'event_reserve_authorised':True,'final_soc':10},event=event)['reserve_soc']>10)
    check('event boundary missed during restart is evaluated',plan(axle,event={**event,'end':now.timestamp()-1})['mode']!='Axle')
    check('restart rearm stays disabled',not plan({**axle,'enabled':False},event=event)['run'])
    spring=datetime(2027,3,28,0,0,tzinfo=now.tzinfo)
    fall=datetime(2027,10,31,0,0,tzinfo=now.tzinfo)
    for label,at,hours in [('spring',spring,5),('autumn',fall,7)]:
        ws=cheap_window(at,{**s,'cheap_start':'00:00:00','cheap_end':'06:00:00'})[0]
        check(label+' DST duration in real seconds',ws[1]-ws[0]==hours*3600)
    check('no command crosses deadline',plan()['command_minutes']*60<plan()['deadline']-now.timestamp())
    check('instantaneous load is not extrapolated through evening',plan(telemetry={'load':10000})['reserve_soc']==plan()['reserve_soc'])
    check('missing historical model blocks export',not plan({'dynamic_reserve':True})['run'])
    return results

if __name__=='__main__':
    for item in scenarios(): print('PASS',item)
