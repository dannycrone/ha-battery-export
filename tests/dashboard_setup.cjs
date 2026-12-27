const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),path=require('node:path');
const code=fs.readFileSync(path.join(__dirname,'../custom_components/battery_export/frontend/setup.js'),'utf8');
let Panel;const destinations=[];
vm.runInNewContext(code,{HTMLElement:class{},customElements:{define:(name,klass)=>Panel=klass},window:{location:{assign:v=>destinations.push(v)}}});
async function scenario({exists=false,resource=true,empty=false,failSave=false,deny=false}={}){
 const calls=[];const panel=new Panel();panel.render=()=>{};
 panel._hass={callWS:async msg=>{calls.push(msg);switch(msg.type){
 case 'lovelace/resources/list':if(deny)throw {code:'unauthorized',message:'Admin access required'};return resource?[{id:'old',url:'/battery_export_static/battery-export-cards.js?v=1.6.0'}]:[];
 case 'lovelace/dashboards/list':return exists?[{url_path:'battery-export'}]:[];
 case 'lovelace/config':if(empty)throw {code:'config_not_found'};return {views:[{title:'My edited cards'}]};
 case 'lovelace/config/save':if(failSave)throw Error('Storage unavailable');return;
 default:return;
 }},fetchWithAuth:async()=>({ok:true,json:async()=>({views:[{title:'Today'}]})})};
 const before=destinations.length;await panel.install();return {calls,panel,navigated:destinations.length>before};
}
(async()=>{
 let x=await scenario({resource:false});assert(x.calls.some(c=>c.type==='lovelace/resources/create'));assert(x.calls.some(c=>c.type==='lovelace/dashboards/create'));assert(x.calls.some(c=>c.type==='lovelace/config/save'));assert(x.navigated);
 x=await scenario({exists:true});assert(!x.calls.some(c=>c.type.endsWith('/create')||c.type.endsWith('/save')));assert(x.navigated);
 x=await scenario({exists:true,empty:true});assert(!x.calls.some(c=>c.type==='lovelace/dashboards/create'));assert(x.calls.some(c=>c.type==='lovelace/config/save'));assert(x.navigated);
 x=await scenario({failSave:true});assert(!x.navigated);assert.match(x.panel.message,/Storage unavailable/);assert.equal(x.panel.busy,false);
 x=await scenario({deny:true});assert(!x.navigated);assert.match(x.panel.message,/Admin access required/);assert(!x.calls.some(c=>c.type.endsWith('/create')));
 x=await scenario();assert(x.calls.every(c=>c.type.startsWith('lovelace/')));assert(!x.calls.some(c=>JSON.stringify(c).includes('hanchu.')));
 console.log('6 dashboard setup scenarios passed: fresh install, preserve edited cards, retry empty save, storage failure, admin denial, no inverter commands');
})().catch(e=>{console.error(e);process.exit(1)});
