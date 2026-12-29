const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const definitions={};
class Element{attachShadow(){this.shadowRoot={innerHTML:'',querySelector:()=>null,querySelectorAll:()=>[],getElementById:()=>null};}}
vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../custom_components/battery_export/frontend/battery-export-cards.js'),'utf8'),{
 HTMLElement:Element,customElements:{define:(name,value)=>definitions[name]=value},window:{customCards:[]},Date
});
function render(active,section='tonight',end='05:30:00'){
 const card=new definitions['battery-export-card']();card.setConfig({section});
 card.hass={states:{
  'sensor.battery_export_status':{state:'Waiting',attributes:{cheap_window_active:active,
   capacity_kwh:40.96,reserve_soc:10,usable_kwh:35.2,telemetry:{soc:86},
   expected_household_kwh:active?0:17,expected_stored_at_cheap_kwh:7.5,
   expected_above_minimum_at_cheap_kwh:3.4,next_cheap:'2026-12-29T23:30:00Z',
   household_forecast:{expected_kwh:17,heating_kwh:5.5,other_kwh:11.5},fault:'None'}},
  'time.battery_export_cheap_end':{state:end},'number.battery_export_normal_reserve':{state:'10'},
  'sensor.battery_export_safe_export_kwh':{state:'27.8'},'switch.battery_export_enabled':{state:'on'}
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
assert.match(render(false,'overview'),/kWh spare to export/);
console.log('6 card checks passed: active window, normal forecast, unavailable end, midnight end, paused surplus, normal surplus');
