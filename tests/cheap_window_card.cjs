const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const definitions={};
class Element{attachShadow(){this.shadowRoot={innerHTML:'',querySelector:()=>null,querySelectorAll:()=>[],getElementById:()=>null};}}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../custom_components/battery_export/frontend/battery-export-cards.js'),'utf8'),{
 HTMLElement:Element,customElements:{define:(name,value)=>definitions[name]=value},window:{customCards:[]},Date
});
function render(active,section='tonight',end='05:30:00',attrs={},safe='27.8'){
 const card=new definitions['battery-export-card']();card.setConfig({section});
 card.hass={states:{
  'sensor.battery_export_status':{state:'Waiting',attributes:{cheap_window_active:active,
   capacity_kwh:40.96,reserve_soc:10,usable_kwh:35.2,telemetry:{soc:86},
   expected_household_kwh:active?0:17,expected_stored_at_cheap_kwh:7.5,
   expected_above_minimum_at_cheap_kwh:3.4,next_cheap:'2026-12-29T23:30:00Z',
   household_forecast:{expected_kwh:17,heating_kwh:5.5,other_kwh:11.5},fault:'None',reserve_buffer_kwh:1.854,...attrs}},
  'time.battery_export_cheap_end':{state:end},'number.battery_export_normal_reserve':{state:'10'},
  'sensor.battery_export_safe_export_kwh':{state:safe},'switch.battery_export_enabled':{state:'on'}
 }};return card.shadowRoot.innerHTML;
}
const cheap=render(true);
assert.match(cheap,/Cheap charging active/);assert.match(cheap,/05:30/);
assert.doesNotMatch(cheap,/Expected household use from now|Expected battery left then|ASHP remaining forecast/);
const daytime=render(false);
assert.match(daytime,/Expected household use from now/);assert.match(daytime,/17\.0 kWh/);
assert.match(daytime,/Expected battery left then/);assert.doesNotMatch(daytime,/Cheap charging active/);
const unavailable=render(true,'tonight','unavailable');
assert.match(unavailable,/Time unavailable/);assert.doesNotMatch(unavailable,/05:30/);
assert.match(render(true,'tonight','00:00:00'),/00:00/);
assert.match(render(true,'overview'),/>Paused</);assert.doesNotMatch(render(true,'overview'),/>27\.8</);
assert.match(render(false,'overview'),/AC surplus for export/);
const cautious={reserve_soc:95,usable_kwh:32.768,telemetry:{soc:80},expected_stored_at_cheap_kwh:5.8,
 expected_above_minimum_at_cheap_kwh:1.704,reason:'Outside export window',run:false};
const view=(attrs,safe='0',section='overview')=>render(false,section,undefined,attrs,safe);
assert.match(view(cautious),/28.7 kWh usable/);
assert.match(view(cautious),/background:#efac7c;width:80.000%/);
assert.match(view(cautious),/All usable charge is reserved/);
assert.match(view(cautious),/0.0 kWh/);
const projection=view(cautious,'0','tonight');
assert.match(projection,/1.7 kWh cushion/);
assert.match(projection,/cushion is reserved/);
assert.match(projection,/Future solar is excluded/);
const surplus={...cautious,reserve_soc:72,telemetry:{soc:80,status:'idle',remaining:0}};
assert.match(view(surplus,'1.352'),/Export waiting/);
assert.match(view(surplus,'1.352'),/Outside export window/);
const start={...surplus,run:true,command_minutes:2,reason:'Surplus available'};
assert.match(view(start,'1.352'),/Eligible for 2 min/);
assert.doesNotMatch(view({...start,reason:'Cooling down between bounded commands'}),/Eligible for/);
assert.match(view({...cautious,owner:{confirmed:true},continue_reason:'Segment may continue'}),/Segment may continue/);
assert.doesNotMatch(view({...start,usable_kwh:null},'unavailable'),/Eligible for|NaN/);

assert.match(projection,/Held for higher home use<b>− 1.7 kWh/);
assert.doesNotMatch(projection,/Safety buffer for starting|Conversion loss|Teal = surplus/);
const example={...surplus,reserve_soc:58.83,usable_kwh:30.72,expected_stored_at_cheap_kwh:15.72,
 expected_above_minimum_at_cheap_kwh:11.624,telemetry:{soc:75}};
const split=view(example,'4.532','tonight');
for(const value of ['11.6','− 5.0','− 1.9','− 0.2','4.5'])assert.ok(split.includes(value+' kWh'));
const partial=view({...example,reserve_soc:73},'0','tonight');
assert.match(partial,/Safety buffer for starting<b>− 0.8 kWh/);
assert.doesNotMatch(partial,/Conversion loss/);
assert.match(view({...example,expected_above_minimum_at_cheap_kwh:0,expected_grid_supply_kwh:2},'0','tonight'),/2.0 kWh from the grid/);
assert.match(view(example,'unavailable','tonight'),/Surplus reading unavailable/);
assert.match(view({...example,event_spending_household:true},'4.532','tonight'),/approved event/);
assert.doesNotMatch(cheap,/AC surplus for export/);
console.log('Cheap window and surplus breakdown checks passed');
const observation={status:'Shadow only',issued:'2026-12-29T20:18:00Z',end:1798587000,production:5.871,
 analog:5.443,hybrid:5.443,share:1,matches:24,examples:[{day:'2026-12-08',kwh:3.41,temp:8.9,weight:7.8}],
 schedules:[[22.5,20.5,false,true],[22.5,19,false,true]],trends:[56,52,54],scored:0,pending:1};
const shadow=view({shadow_forecast:observation},'0','model_summary');
assert.match(shadow,/Observation only/);
assert.match(shadow,/5.44 kWh/);
assert.match(shadow,/2026-12-08/);
assert.match(shadow,/19.0 °C/);
assert.equal(view({...cautious,shadow_forecast:observation}),view(cautious));
console.log('Shadow forecast display and separation passed');
const daily=new definitions['battery-export-card']();
daily.setConfig({section:'export_today'});
const baseStatus={attributes:{},state:'Waiting'};
function earnings(kwh,rate='12',night='3.327',eta='95'){
 daily.hass={states:{
  'sensor.battery_export_status':baseStatus,
  'sensor.hanchu_inverter_grid_export_today':{state:kwh},
  'number.battery_export_export_price':{state:rate},
  'number.battery_export_night_price':{state:night},
  'number.battery_export_efficiency':{state:eta}
 }};
 return daily.shadowRoot.innerHTML;
}
const yesterday=earnings('9.6');
assert.match(yesterday,/9.60 kWh/);
assert.match(yesterday,/£1.15/);
assert.match(yesterday,/£0.82/);
assert.match(yesterday,/£0.34/);
assert.match(earnings('0.1'),/£0.0085/);
assert.match(earnings('0'),/£0.00/);
assert.match(earnings('1','1'),/−£0.025/);
assert.match(earnings('unavailable'),/reading unavailable/);
assert.doesNotMatch(earnings('5','unknown','unknown','0'),/NaN|Infinity|£0.00/);
assert.match(earnings('10','15','5','100'),/£1.00/);
console.log('Daily export and charging cost tests passed');
assert.match(earnings('0.1'),/£0\.012</);
const span=date=>daily.yesterdayRange(new Date(date+'T12:00:00Z'));
for(const [date,hours] of [['2026-03-30',23],['2026-10-26',25],['2026-12-30',24]]){
 const [s,e]=span(date);assert.equal((e-s)/3600000,hours);
}
const [begin,finish]=span('2026-12-30');
const states=daily._hass.states;
for(const [id,state] of Object.entries({night_price:'3.327',day_price:'25.0959',standing_charge:'49.3416',efficiency:'95'})){
 states['number.battery_export_'+id]={state};
}
const times=Array.from({length:288},(_,i)=>begin+i*300000);
const pair={buy:times.map((start,i)=>({start,change:i===0?96.6:i===100?0.3:0})),sell:times.map((start,i)=>({start,change:i===263?9.6:0}))};
for(const exp of [true,false]){
 const rates=times.filter((_,i)=>i%6===0).map((t,i)=>({start:new Date(t).toISOString(),value_inc_vat:exp?0.12:i<11||i===47?0.03327:0.250959}));
 states['event.octopus_energy_electricity_test_'+(exp?'export_':'')+'previous_day_rates']={attributes:{rates}};
}
const calc=()=>daily.dailyTotals(pair,['buy','sell'],begin,finish);
const totals=calc();
assert.equal(daily.pounds(totals.net),'£2.63');
assert.equal(daily.pounds(totals.profit),'£0.82');
assert.equal(totals.cheap,96.6);assert.equal(totals.peak,0.3);
pair.buy.pop();assert.equal(calc(),null);
console.log('Yesterday totals, missing intervals and UK clock changes passed');
