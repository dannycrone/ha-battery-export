/* Small, independently editable Lovelace cards. Dispatch remains in the integration. */
const BE_SECTIONS=['overview','tonight','power','export_today','yesterday','model_summary','status','battery','reserve','forecast','learning','event','activity','data'];
class BatteryExportCard extends HTMLElement {
  setConfig(config){if(!BE_SECTIONS.includes(config.section||'battery'))throw Error('Unknown battery export section');this.config={entity:'sensor.battery_export_status',...config};if(!this.shadowRoot)this.attachShadow({mode:'open'});}
  static getConfigElement(){return document.createElement('battery-export-card-editor');}
  static getStubConfig(){return {entity:'sensor.battery_export_status',section:'battery'};}
  getCardSize(){return ['forecast','learning','data'].includes(this.config.section)?5:3;}
  getGridOptions(){return {columns:12,min_columns:6,rows:'auto'};}
  set hass(hass){this._hass=hass;if(this.inputBusy)return;const state=hass.states[this.config.entity];const inputs=[this.config.export_meter||'sensor.hanchu_inverter_grid_export_today','number.battery_export_export_price','number.battery_export_night_price','number.battery_export_efficiency','switch.battery_export_enabled','sensor.battery_export_safe_export_kwh','number.battery_export_normal_reserve','time.battery_export_cheap_end'];if(this.lastState===state&&this.lastHass&&inputs.every(id=>this.lastHass.states[id]===hass.states[id])&&Date.now()-this.updated<3000)return;this.lastState=state;this.lastHass=hass;this.updated=Date.now();this.render();}
  esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
  n(v,d=1){return v!==null&&v!==undefined&&v!==''&&Number.isFinite(Number(v))?Number(v).toFixed(d):'—';}
  when(v){return v?new Date(typeof v==='number'?v*1000:v).toLocaleString('en-GB',{timeZone:'Europe/London',day:'numeric',month:'short',hour:'2-digit',minute:'2-digit'}):'—';}
  rows(items){return `<dl>${items.map(([k,v])=>`<dt>${this.esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;}
  pounds(gbp){
    if(!Number.isFinite(gbp))return '—';
    const x=Math.abs(gbp);
    return (gbp<0?'−':'')+'£'+this.n(x,x>0&&x<0.1?4:2).replace(/(\.\d\d)0{1,2}$/,'$1').replace(/(\.\d{3})0$/,'$1');
  }
  yesterdayRange(now){
    // London midnight may be 23:00 UTC on the preceding date.
    const zone={timeZone:'Europe/London'};
    const [day,month,year]=now.toLocaleDateString('en-GB',zone).split('/').map(Number);
    const midnight=d=>{
      const utc=Date.UTC(year,month-1,d);
      const hour=Number(new Date(utc).toLocaleTimeString('en-GB',{...zone,hour:'2-digit',hourCycle:'h23'}));
      return utc-hour*3600000;
    };
    return [midnight(day-1),midnight(day)];
  }
  dailyTotals(data,ids,start,end){
    const states=this._hass.states;
    const number=key=>parseFloat(states['number.battery_export_'+key]?.state);
    const clock=key=>states['time.battery_export_'+key]?.state?.slice(0,5);
    const low=number('night_price')/100,high=number('day_price')/100,sell=number('export_price')/100;
    const standing=number('standing_charge')/100,eta=number('efficiency')/100;
    const from=clock('cheap_start'),to=clock('cheap_end');
    const series=ids.map(id=>new Map((data[id]||[]).map(r=>[Number(r.start),r.change])));
    const events=Object.keys(states).filter(id=>id.startsWith('event.octopus_energy_electricity_')&&id.endsWith('_previous_day_rates'));
    const prices=exp=>{
      const matches=events.filter(id=>id.endsWith('_export_previous_day_rates')===exp);
      const values=matches.length===1?states[matches[0]].attributes?.rates:[];
      return new Map((values||[]).map(x=>[Date.parse(x.start),x.value_inc_vat]));
    };
    const buy=prices(false),sales=prices(true);
    const rates=[...new Set([...buy.values()].filter(Number.isFinite))].sort((a,b)=>a-b);
    const fmt=new Intl.DateTimeFormat('en-GB',{timeZone:'Europe/London',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
    let cheap=0,peak=0,cheapCost=0,peakCost=0,exported=0,revenue=0,fallback=false;
    for(let t=start;t<end;t+=300000){
      const input=series[0].get(t),output=series[1].get(t);
      if(!Number.isFinite(input)||!Number.isFinite(output)||input< -1e-6||output< -1e-6)return null;
      const key=Math.floor(t/1800000)*1800000;
      const time=fmt.format(t);
      const scheduled=from>to?time>=from||time<to:time>=from&&time<to;
      const recorded=buy.get(key),sale=sales.get(key);
      if(!Number.isFinite(recorded)||!Number.isFinite(sale))fallback=true;
      if(!Number.isFinite(recorded)&&(!/^\d\d:\d\d$/.test(from)||!/^\d\d:\d\d$/.test(to)))return null;
      const price=Number.isFinite(recorded)?recorded:scheduled?low:high;
      const offPeak=Number.isFinite(recorded)&&rates.length===2?price===rates[0]:scheduled;
      if(offPeak){cheap+=input;cheapCost+=input*price;}
      else{peak+=input;peakCost+=input*price;}
      exported+=output;
      revenue+=output*(Number.isFinite(sale)?sale:sell);
    }
    const charging=eta>0&&eta<=1?exported*low/eta:NaN;
    return {cheap,peak,cheapCost,peakCost,standing,exported,revenue,charging,
      profit:revenue-charging,net:cheapCost+peakCost+standing-revenue,fallback};
  }
  yesterday(){
    const now=new Date(),[start,end]=this.yesterdayRange(now);
    const ids=[this.config.import_meter||'sensor.hanchu_inverter_grid_import_today',
      this.config.export_meter||'sensor.hanchu_inverter_grid_export_today'];
    const key=[start,...ids].join('|');
    if(this.dayKey!==key){this.dayKey=key;this.dayData=null;this.retryAt=0;this.dayBusy=false;}
    if(!this.dayBusy&&Date.now()>=this.retryAt){
      this.dayBusy=true;
      const request={type:'recorder/statistics_during_period',start_time:new Date(start).toISOString(),
        end_time:new Date(end).toISOString(),statistic_ids:ids,period:'5minute',types:['change']};
      this._hass.callWS(request).then(data=>{
        if(this.dayKey!==key)return;
        this.dayData=this.dailyTotals(data,ids,start,end);
      }).catch(()=>{if(this.dayKey===key)this.dayData=null;}).finally(()=>{
        if(this.dayKey!==key)return;
        this.retryAt=Date.now()+(this.dayData&&!this.dayData.fallback?3600000:300000);
        this.dayBusy=false;
        if(this.config.section==='yesterday')this.render();
      });
    }
    const d=this.dayData;
    if(!d)return this.dayBusy?'Loading grid readings…':'Waiting for complete import and export readings. Retrying automatically.';
    const energy=x=>this.n(x,2)+' kWh',money=x=>this.pounds(x);
    return this.rows([['Cheap import',energy(d.cheap)+' · '+money(d.cheapCost)],
      ['Peak import',energy(d.peak)+' · '+money(d.peakCost)],
      ['Standing charge',money(d.standing)],['Grid exported',energy(d.exported)],
      ['Export revenue',money(d.revenue)],['Estimated export profit',money(d.profit)]])+
      `<div class="surplus">Net electricity cost</div><b class="amount">${money(d.net)}</b>
      <details><summary>How the totals work</summary>
      <p>Imports plus the standing charge, less export revenue. Charging is already included in imports.</p>
      <small>Estimated export profit deducts ${money(d.charging)} for replacing all exports at the configured cheap rate, including losses. Direct solar needs no recharge. ${d.fallback?'Missing prices use configured rates.':'Uses yesterday’s Octopus rates.'} Standing charge and efficiency use current settings. Meter readings can differ from the supplier bill.</small></details>`;
  }
  chart(rows){
    if(!rows?.length)return '<p>Waiting for a validated hourly forecast.</p>';
    rows=rows.slice(0,24);const max=Math.max(3,...rows.map(r=>Math.max(r.load,r.solar))),step=720/rows.length;
    const bars=rows.map((r,i)=>`<g><title>${this.when(r.ts)}: ASHP ${this.n(r.heat)}; other excluding EV ${this.n(r.other)}; solar ${this.n(r.solar)} kWh; ${this.n(r.temperature)}°C</title><rect x="${i*step+2}" y="${140-r.load/max*118}" width="${step*.38}" height="${r.heat/max*118}" fill="#ef9a75"/><rect x="${i*step+2}" y="${140-r.other/max*118}" width="${step*.38}" height="${r.other/max*118}" fill="#8faed2"/><rect x="${i*step+step*.5}" y="${140-r.solar/max*118}" width="${step*.32}" height="${r.solar/max*118}" fill="#e4cd77"/>${i%3===0?`<text x="${i*step}" y="162">${new Date(r.ts*1000).toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit',timeZone:'Europe/London'})}</text>`:''}</g>`).join('');
    return `<p class="legend">🟠 ASHP · 🔵 Other excluding EV · 🟡 Solar · <span>— Temperature</span></p><svg viewBox="0 0 720 175" role="img" aria-label="Hourly forecast excluding EV charging">${bars}<polyline fill="none" stroke="#76d3c3" stroke-width="2" points="${rows.map((r,i)=>`${i*step+step/2},${130-(r.temperature+5)/30*110}`).join(' ')}"/></svg><small>Bars: hourly kWh, scale 0–${this.n(max)}. Temperature line: −5 to 25°C. Forecast solar is not guaranteed energy.</small>`;
  }
  render(){
    const st=this._hass?.states[this.config.entity];if(!st){this.shadowRoot.innerHTML='<ha-card><p>Battery export integration is unavailable.</p></ha-card>';return;}
    const a=st.attributes,f=a.household_forecast||{},l=a.learning||{},m=l.ml||{},t=a.telemetry||{},ar=a.archive||{},section=this.config.section||'battery';
    const floor=Math.max(10,Number(this._hass.states['number.battery_export_normal_reserve']?.state)),reserve=Number(a.reserve_soc||0),soc=Number(t.soc??0),safe=Number(this._hass.states['sensor.battery_export_safe_export_kwh']?.state);
    const aboveMinimum=a.usable_kwh==null||a.capacity_kwh==null?null:Math.max(0,Number(a.usable_kwh)-Number(a.capacity_kwh)*floor/100);
    const protectedKwh=Number(a.capacity_kwh||0)*reserve/100;
    const expectedLeft=a.expected_above_minimum_at_cheap_kwh,gridNeeded=Number(a.expected_grid_supply_kwh||0);
    let title='',body='';

    const cap=Number(a.capacity_kwh),stored=Number(a.usable_kwh);
    const ready=cap>0 && a.usable_kwh!=null && t.soc!=null && a.reserve_soc!=null &&
      [floor,stored,soc,reserve,a.reserve_buffer_kwh].every(Number.isFinite) &&
      !['unknown','unavailable'].includes(st.state);
    const held=protectedKwh+a.reserve_buffer_kwh;
    // Both bars use the entire battery as their scale. Never colour empty capacity.
    const bar=(energy,label,protectedEnergy=held)=>{
      const width=this.n(Math.max(0,Math.min(100,100*energy/cap)),3);
      const keep=this.n(Math.max(0,Math.min(Number(width),100*protectedEnergy/cap)),3);
      return `<div class="bar" role="img" aria-label="${this.esc(label)}">
        <div class="fill" style="width:${width}%"></div>
        ${a.cheap_window_active?'':`<div style="position:absolute;inset:0 auto 0 0;background:#efac7c;width:${keep}%"></div>`}
        <div class="zone" style="width:${Math.min(floor,Number(width))}%;background-color:#43526b"></div>
        <i class="floor" style="left:${floor}%"></i></div>`;
    };
    const headroom=safe>0 && safe<0.05?'&lt;0.1':this.n(safe);
    if(section==='overview'||section==='battery'){
      title='Your battery now';
      const enabled=this._hass.states['switch.battery_export_enabled']?.state==='on';
      const owned=a.owner && typeof a.owner==='object';
      const fault=a.fault&&a.fault!=='None';
      const eligible=enabled && !fault && a.run===true && a.command_minutes>0 &&
        t.status==='idle' && t.remaining===0 && a.startup_ready!==false &&
        !/cooling down|another inverter/i.test(a.reason);
      const decision=fault?'Fault':owned?st.state:a.cheap_window_active?'Paused':!enabled?'Export off':
        !ready?'Unavailable':eligible?'Eligible for '+this.n(a.command_minutes,0)+' min':'Export waiting';
      const why=fault?a.fault:owned?(a.owner.stop_reason||a.continue_reason||st.state):
        a.cheap_window_active?'Export pauses during cheap charging.':!enabled?'Export is switched off.':
        !ready?'Waiting for battery and reserve readings.':eligible?'Final checks apply before discharge.':a.reason;
      body=`<div class="overview"><div class="headline"><span class="pill">${this.esc(decision)}</span>
        <span class="level">${this.n(t.soc,0)}<small>%</small></span></div>
        ${ready?`<p>${this.n(stored)} kWh stored · <b>${this.n(aboveMinimum)} kWh usable</b> above ${this.n(floor,0)}%</p>
        ${bar(stored,'Stored '+this.n(stored)+' kWh, usable '+this.n(aboveMinimum)+' kWh')}
        <p class="legend">Dashed line = minimum${a.cheap_window_active?'':` · <span class="orange">Orange = protected</span>${stored>held?' · <span>Teal = surplus</span>':''}`}</p>
        ${a.cheap_window_active?'':`<div class="surplus">AC surplus for export</div><b class="amount">${headroom} kWh</b>
        <p class="brief">${!Number.isFinite(safe)?'Surplus reading unavailable.':safe===0?'All usable charge is reserved for the house.':'This is the AC energy available across timed discharges. Home use during discharge reduces what reaches the grid.'}</p>`}`:''}
        <p class="brief">${this.esc(why)}</p></div>`;
    }
    if(section==='tonight'){
      if(a.cheap_window_active){
        title='Cheap charging active';
        const configuredEnd=this._hass.states['time.battery_export_cheap_end']?.state;
        const endTime=typeof configuredEnd==='string'&&/^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/.test(configuredEnd)?configuredEnd.slice(0,5):null;
        body=this.rows([['Window ends',endTime||'Time unavailable'],['Export','Paused during cheap charging']])+`<p class="brief">The house is still using electricity. The battery forecast until the next cheap window resumes when this charging window ends.</p>`;
      }else{
      title='Forecast for '+(a.next_cheap?this.when(a.next_cheap).slice(-5):'—');
      const end=a.expected_stored_at_cheap_kwh;
      const excess=Math.max(0,stored-held);
      // Allocate only the cushion that exists. A larger target is not a forecast deficit.
      const cushion=Number(expectedLeft);
      const home=Math.min(cushion,Math.max(0,protectedKwh-(stored-cushion)));
      const buffer=Math.min(cushion-home,a.reserve_buffer_kwh);
      const loss=Math.max(0,excess-safe);
      const eta=Number(this._hass.states['number.battery_export_efficiency']?.state);
      const row=(name,value,kind='')=>`<div class="${kind}">${name}<b>${kind==='result'?headroom:(kind?'− ':'')+this.n(value)} kWh</b></div>`;
      const breakdown=()=>{
        if(a.event_spending_household)return 'This forecast excludes extra discharge for the approved event.';
        if(!Number.isFinite(safe))return 'Surplus reading unavailable.';
        if(gridNeeded>0||cushion<=0)return gridNeeded>0?'The house may need '+this.n(gridNeeded)+' kWh from the grid.':'The forecast reaches the minimum.';
        if(excess>cushion+.005||safe>excess+.005||(!safe&&excess>.005))return 'Waiting for matching forecast and surplus readings.';
        return `<div class="calc">
          ${row('Forecast cushion',cushion)}
          ${home>0?row('Held for higher home use',home,'held'):''}
          ${buffer>0?row('Safety buffer for starting',buffer,'held'):''}
          ${safe>0?row('Conversion loss'+(eta>0?' at '+this.n(eta,0)+'% efficiency':''),loss,'loss'):''}
          ${row('AC surplus for export',safe,'result')}
        </div>${safe===0?'<p>All of this cushion is reserved. None is spare for export.</p>':''}`;
      };
      const solar=f.solar_credit_kwh>0?'Includes '+this.n(f.solar_credit_kwh)+' kWh of future solar credit.':
        'Future solar is excluded until enough forecasts have been checked.';
      body=!ready||end==null||expectedLeft==null?'Forecast unavailable.':
        `<div class="overview"><div class="headline"><span class="pill">Without further export</span><span class="level">${this.n(100*end/cap,0)}<small>%</small></span></div>
        <p>${this.n(end)} kWh left · <b>${this.n(expectedLeft)} kWh cushion</b> above ${this.n(floor,0)}%</p>
        ${bar(end,'Forecast '+this.n(end)+' kWh including the minimum',Math.max(cap*floor/100,end-excess))}
        <p class="legend">Dashed line = minimum · <span class="orange">Orange = protected</span>${stored>held?' · <span>Teal = surplus</span>':''}</p></div>
        ${breakdown()}
        <small>Expected household use from now · ${this.n(a.expected_household_kwh)} kWh. ${solar}</small>
        <details><summary>How the controller decides</summary>
        <p>Household use and forecast error are AC energy. Battery figures include conversion losses. The error allowance protects against higher use.</p>
        ${this.rows([['Expected battery left then',this.n(end)+' kWh'],['Forecast solar before credit',this.n(f.solar_expected_kwh)+' kWh'],['ASHP remaining forecast',this.n(a.hours_to_cheap===0?0:f.heating_kwh)+' kWh'],['Other household remaining forecast',this.n(a.hours_to_cheap===0?0:f.other_kwh)+' kWh'],['Expected battery use including losses',this.n(a.expected_remaining_battery_kwh)+' kWh'],['Remaining-window error allowance',this.n(a.hours_to_cheap===0?0:(f.model_uncertainty_kwh??f.uncertainty_kwh))+' kWh'],['Historical fallback uplift',this.n(a.hours_to_cheap===0?0:(f.historical_floor_uplift_kwh||0))+' kWh'],['Export protection now (includes minimum)',this.n(protectedKwh)+' kWh ('+this.n(reserve,0)+'%)'],['Minimum battery energy',this.n(Number(a.capacity_kwh||0)*floor/100)+' kWh'],['Gap to reserve before buffers',this.n(a.reserve_shortfall_kwh)+' kWh'],['Extra buffer for new starts',this.n(a.reserve_buffer_kwh)+' kWh']])}<small>${f.reserve_policy==='rolling_calibrated'?'The rolling weather model uses measured-target calibration errors for only the remaining hours. The broad historical floor is not added. Live forecast validation is still building.':'Historical protection is retained when the calibrated model is unavailable, or extra protection is requested.'} The cautious export budget is not a prediction of consumption or a guaranteed shortfall. A full timed segment must fit after buffers. Potential AC discharge differs from net grid export because of home use and solar. No-export estimates exclude deliberately exporting for an Axle event.</small></details>`;
      }
    }

    if(section==='yesterday'){
      const [start]=this.yesterdayRange(new Date());
      title='Yesterday · '+new Date(start).toLocaleDateString('en-GB',{timeZone:'Europe/London',day:'numeric',month:'long'});
      body=this.yesterday();
    }
    if(section==='export_today'){
      title="Today's export";
      const read=id=>{
        const value=this._hass.states[id]?.state;
        return typeof value==='string' && value.trim() && Number.isFinite(Number(value))?Number(value):NaN;
      };
      const energy=read(this.config.export_meter||'sensor.hanchu_inverter_grid_export_today');
      const rate=read('number.battery_export_export_price');
      const cheap=read('number.battery_export_night_price');
      const efficiency=read('number.battery_export_efficiency');
      // Prices are p/kWh. Keep full precision until formatting the result.
      const revenue=energy*rate;
      const cost=efficiency>0 && efficiency<=100?energy*cheap*100/efficiency:NaN;
      const money=p=>this.pounds(p/100);
      body=!(energy>=0)?'<p>Daily grid export reading unavailable.</p>':
        this.rows([['Grid exported today',this.n(energy,2)+' kWh'],
          ['Export revenue',money(revenue)],['Estimated net profit',money(revenue-cost)]])+
        `<small>Whole-site meter, including small flows outside scheduled exports. Profit assumes all exported energy is replaced at the cheap rate.</small>
        <details><summary>Charging cost and rates</summary>${this.rows([
          ['Export rate',money(rate)+'/kWh'],['Cheap import',Number.isFinite(cheap)?'£'+this.n(cheap/100,5)+'/kWh':'—'],
          ['Efficiency',this.n(efficiency,1)+'%'],['Estimated charging cost',money(cost)]])}
        <small>Uses current settings for the whole day. Excludes standing charges and battery wear. Solar sent directly to the grid has no battery charging cost.</small></details>`;
    }
    if(section==='power'){
      const power=v=>v==null?'-':Math.abs(v)>=1000?this.n(Math.abs(v)/1000)+' kW':this.n(Math.abs(v),0)+' W';
      const battery=t.battery==null?'Battery unavailable':Math.abs(t.battery)<50?'Battery idle':t.battery<0?'Battery supplying home':'Battery charging';
      const grid=t.grid==null?'Grid unavailable':Math.abs(t.grid)<50?'Grid balanced':t.grid<0?'Exporting to grid':'Importing from grid';
      title='Power now';body=this.rows([['Home including car',power(t.load)],['Solar producing',power(t.solar)],[battery,power(t.battery)],[grid,power(t.grid)]]);
    }
    if(section==='model_summary'){
      title='Learning progress';body=this.rows([['Measured household hours',l.demand_attribution?.measured_ev_hours||0],['Solar training hours',m.counts?.solar||0],['Trained through',this.esc(l.trained_through||'Waiting')],['Live validation',l.live_validation_days?l.live_validation_days+' completed windows':'Building evidence']])+`<small>Each component uses the model that performs best on held-out data. Older records are retained; missing measurements are not invented.</small>`;
      const sh=a.shadow_forecast;
      if(sh?.status){
        const kwh=x=>this.n(x,2)+' kWh';
        body+='<h2 style="margin-top:24px">Shadow forecast</h2><small>Observation only. Export decisions still use the existing controller.</small>';
        if(sh.hybrid!=null){
          body+=`<p>Expected home use until ${this.when(sh.end)} · forecast made ${this.when(sh.issued)}</p>`;
          body+=this.rows([['Controller',kwh(sh.production)],['Similar days',kwh(sh.analog)],['Shadow estimate',kwh(sh.hybrid)]]);
          body+=`<p>${this.n(sh.share*100,0)}% weight on ${this.n(sh.matches,0)} similar days. The remaining weight uses the controller forecast.</p>
            <details><summary>Which days and heating settings?</summary>
            <p>Closest weighted matches for the same hours. Forecast average ${this.n(sh.target_c)} °C. Matching also considers weekday, cloud, season, recent use and heating demand.</p>
            ${this.rows(sh.examples.map(x=>[x.day+' · '+this.n(x.temp)+' °C',kwh(x.kwh)+' · '+this.n(x.weight)+'%']))}
            <p>Scheduled targets during this window, downstairs / upstairs</p>
            ${sh.schedules.map(([down,up,water,pump])=>`<p>${this.n(down)} / ${this.n(up)} °C · hot water ${water==null?'unknown':water?'scheduled':'outside schedule'} · heat pump ${pump==null?'unknown':pump?'scheduled':'outside schedule'}</p>`).join('')}
            <small>Older comparisons use measured temperatures where past schedules are unavailable. Recent daily use over 3, 7 and 14 days is ${sh.trends.map(kwh).join(' / ')}.</small></details>`;
        }else body+='<p>'+this.esc(sh.status)+'</p>';
        body+=`<p>${this.n(sh.scored||0,0)} complete live comparisons · ${this.n(sh.pending||0,0)} pending</p>`;
        if(sh.scored)body+=this.rows([['Controller mean absolute error',kwh(sh.production_mae)],['Shadow mean absolute error',kwh(sh.hybrid_mae)]]);
      }
    }
    if(section==='status'){title='Next scheduled export';body=this.rows([['Starts',this.when(a.next_export)],['Cheap charging',this.when(a.next_cheap)],['Status',this.esc(a.reason)]]);}
    if(section==='reserve'){title='Keep enough for tonight';body=`<p>From now until ${this.when(a.next_cheap)}. <b>EV charging excluded.</b></p>${this.rows([['Expected household total',this.n(f.expected_kwh)+' kWh'],['ASHP part',this.n(f.heating_kwh)+' kWh'],['Other household use',this.n(f.other_kwh)+' kWh'],['Model error allowance',this.n(f.model_uncertainty_kwh??f.uncertainty_kwh)+' kWh'],['Historical floor uplift',this.n(f.historical_floor_uplift_kwh||0)+' kWh'],['Conversion allowance',this.n(Math.max(0,(Number(a.demand_kwh)||0)-(Number(f.required_kwh)||0)))+' kWh'],['Solar credit',this.n(f.solar_credit_kwh||0)+' kWh']])}<details><summary>Why this allowance?</summary><p>${this.esc(f.learning_mode)}. New EV-separated targets start a fresh live validation record. Ordinary protection retains the dated household floor until qualified.</p>${(f.calibration_window?.largest_errors||[]).map(r=>`<p><b>${r.date}</b>: actual ${this.n(r.actual_kwh)} vs predicted ${this.n(r.predicted_kwh)} kWh; ASHP ${this.n(r.actual_heat_kwh)} vs ${this.n(r.predicted_heat_kwh)}; other excluding EV ${this.n(r.actual_other_kwh)} vs ${this.n(r.predicted_other_kwh)}.</p>`).join('')}<small>Retrospective whole-window errors using archived 24h weather forecasts, separately from live scores.</small></details>`;}
    if(section==='forecast'){title='Weather and household forecast';body=this.chart(l.next_24h);}
    if(section==='learning'){title='Your trained model';body=`<p>${this.esc(m.attribution||l.error||'Training in progress')}</p>${this.rows(Object.entries(m.selection_scores||{}).map(([k,v])=>[k+(v.selected==='ml'?' · boosted trees':' · measured weekday profile'),this.n(v.selected==='ml'?v.ml_mae_kwh:v.baseline_mae_kwh,3)+' kWh/h error']))}${this.rows([['Trained through',this.esc(l.trained_through||'Waiting')],['EV-separated hours',l.demand_attribution?.measured_ev_hours||0],['Missing EV hours excluded',l.demand_attribution?.missing_ev_hours||0],['Source audit',l.source_quality?.audit_ok?'Passed':'Awaiting / review needed'],['Curated heating context',l.heating_context?.hours||0],['Separate estimated ASHP hours',l.heat_reconstruction?.estimated_hours||0],['Live demand windows',l.live_validation_days||0],['Daylight solar checks',l.solar_validation_hours||0]])}<small>Only metered targets train and validate demand. Reconstructed historical ASHP remains estimated. Old seasons are retained where the required measurements exist.</small>`;}
    if(section==='event'){title='Axle event economics';body=`<p>${this.esc(a.axle?.reason||'Not connected')}</p>${this.rows([['Event start',this.when(a.axle?.start)],['Event end',this.when(a.axle?.end)],['Total receipt per net exported kWh',this.n(a.event_total_export_price_p,2)+'p'],['Replacement + wear per kWh',this.n(a.event_replacement_cost_p,2)+'p'],['Margin',this.n(a.event_margin_p,2)+'p'],['Household energy may be spent',a.event_spending_household?'Yes, this approved event only':'No'],['Projected event export',this.n(a.estimated_event_export_kwh)+' kWh'],['Projected receipts', '£'+this.n(a.estimated_event_revenue_gbp,2)],['Replacement allowance','£'+this.n(a.estimated_event_replacement_gbp,2)],['Projected benefit','£'+this.n(a.estimated_event_net_benefit_gbp,2)]])}<small>Preview uses editable event prices. It does not confirm supplier transfers or Axle participation. Protect tonight restores household protection. Net event imports reduce Axle-paid energy.</small><details><summary>Observed events</summary>${(a.event_estimates||[]).map(e=>`<p>${this.when(e.start)}: net ${this.n(e.net_kwh)} kWh; Axle estimate £${this.n(e.estimated_axle_gbp,2)}; coverage ${e.coverage_percent}%. ${this.esc(e.note)}</p>`).join('')||'<p>No live event observed.</p>'}</details>`;}
    if(section==='activity'){title='Health and recent decisions';body=this.rows([['Fault',this.esc(a.fault)],['Last command',this.esc(a.last_command)],['State confirmation',this.esc(a.last_confirmation)],['Forecast error',this.esc(a.profile_refresh_error)],['Safety simulations',this.esc(a.simulation)]])+`<details><summary>Recent activity</summary>${(a.recent_activity||[]).map(x=>`<p>${this.esc(x)}</p>`).join('')}</details>`;}
    if(section==='data'){title='Your recoverable energy record';body=`<div class="metrics"><div><b>${ar.days||0}</b><small>calendar dates</small></div><div><b>${ar.hours||0}</b><small>hourly records</small></div></div><p>${this.esc(ar.from_date)} → ${this.esc(ar.to_date)}</p><p>Original readings stay unchanged. EV-separated demand, operating context and event annotations are separate records.</p><div class="downloads">${[['learning-backup.zip','Full learning backup'],['demand-attribution.csv','House / EV / ASHP hourly CSV'],['demand-daily.csv','Daily demand CSV'],['hourly.csv','Original measured energy CSV'],['yearly.csv','Yearly measured totals CSV'],['heating-context.csv','Curated heating channels CSV'],['ashp-reconstruction.csv','Estimated ASHP CSV']].map(([file,label])=>`<button data-download="${file}">${label}</button>`).join('')}</div><p><label class="upload">Restore learning ZIP / hourly CSV<input type="file" id="restore" accept=".zip,.csv"></label></p><p><label class="upload">Import ecoNET history CSV<input type="file" id="econet" accept=".csv"></label></p><small>Imports require administrator access and disabled export. Save the learning ZIP off the HA device. Unused ecoNET channels are discarded.</small>`;}
    const open=this.shadowRoot.querySelector('details[open]');const wasOpen=!!open;
    const expanded=this.shadowRoot.querySelector('details[open]');
    this.shadowRoot.innerHTML=`<style>
      .surplus,.calc .result{color:#85dacb;font-weight:600}
      .surplus{margin-top:22px}.amount{font-size:34px;display:block;margin-top:4px}
      .calc{font-variant-numeric:tabular-nums;margin:16px 0}
      .calc div{display:flex;justify-content:space-between;gap:12px;padding:5px 0}
      .calc b{white-space:nowrap}.calc .held{color:#efac7c}
      .calc .result{border-top:1px solid #455568;margin-top:6px;padding-top:10px}
      :host{display:block}ha-card{padding:24px;border-radius:18px;background:var(--ha-card-background,#192538);height:auto;border:1px solid var(--divider-color,#344256);box-shadow:none}h2{font-size:19px;margin:0 0 18px;font-weight:600}p{line-height:1.55}small{display:block;color:var(--secondary-text-color,#a9b6c8);line-height:1.5}.lead{font-size:20px}.headline{display:flex;justify-content:space-between;align-items:center;margin:0 0 22px}.pill{font-size:13px;background:#75d3c314;border:1px solid #75d3c32b;padding:6px 12px;border-radius:20px;color:var(--primary-text-color)}.level{font-size:44px;white-space:nowrap;display:inline-flex;align-items:baseline;gap:2px;line-height:1}.level small{font-size:21px;display:inline;color:inherit}.brief{font-size:14px;color:var(--secondary-text-color);margin-bottom:0}.overview .metrics{margin-bottom:16px}dl{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:14px 18px;font-size:14px}dt{color:var(--secondary-text-color,#a9b6c8)}dd{margin:0;text-align:right;font-weight:600;overflow-wrap:anywhere;max-width:38ch}.soc{font-size:38px;display:flex;justify-content:flex-end;align-items:baseline;white-space:nowrap;gap:2px;margin:-47px 0 20px}.soc span{font-size:19px}.bar-value{position:absolute;z-index:3;left:50%;top:50%;transform:translate(-50%,-50%);white-space:nowrap;border-radius:5px;padding:2px 7px;font-size:12px;font-weight:600;line-height:18px;background:#102330d9;color:#fff;pointer-events:none}.overview .bar{height:34px}.bar{height:26px;border-radius:7px;position:relative;overflow:hidden;background:#2b3549}.fill{height:100%;background:linear-gradient(90deg,#509695,#79d4c2)}.zone{position:absolute;inset:0 auto 0 0;background:repeating-linear-gradient(125deg,#ffffff20 0 3px,transparent 3px 7px)}.floor{position:absolute;top:0;bottom:0;border-left:2px dashed #fff}.reserve{position:absolute;top:0;bottom:0;border-left:3px solid #efac7c}.legend{font-size:12px;color:var(--secondary-text-color,#a9b6c8);line-height:1.6}.legend span{color:#76d3c3}.legend .orange{color:#efac7c}.metrics{display:grid;grid-template-columns:1fr 1fr;gap:20px;margin:24px 0}.metrics b{font-size:28px;display:block;margin-bottom:5px}.explain{padding:14px;border-radius:10px;background:#75d3c30a;font-size:13px}svg{width:100%;overflow:visible}svg text{font-size:12px;fill:var(--secondary-text-color,#a9b6c8)}details{margin-top:20px}summary{cursor:pointer;color:#76d3c3}details p{font-size:13px}.downloads{display:grid;gap:8px}button,.upload{font:inherit;color:var(--primary-text-color);background:var(--secondary-background-color,#26374b);border:1px solid var(--divider-color);border-radius:9px;padding:12px;cursor:pointer;text-align:left}.upload{display:block}input[type=file]{max-width:100%;margin-top:10px}.message{color:#76d3c3;font-size:13px}@media(max-width:500px){ha-card{padding:17px}.soc{font-size:30px}h2{max-width:65%;font-size:17px}dl{gap:12px}.metrics b{font-size:25px}}</style><ha-card><h2>${this.esc(this.config.title||title)}</h2>${body}<p class="message" aria-live="polite">${this.esc(this.message||'')}</p></ha-card>`;
    if(expanded)this.shadowRoot.querySelector('details')?.setAttribute('open','');
    if(wasOpen&&this.shadowRoot.querySelector('details'))this.shadowRoot.querySelector('details').open=true;
    this.shadowRoot.querySelectorAll('[data-download]').forEach(b=>b.onclick=()=>this.download(b.dataset.download));
    for(const id of ['restore','econet']){const input=this.shadowRoot.getElementById(id);if(input){input.onfocus=()=>this.inputBusy=true;input.onblur=()=>this.inputBusy=false;input.onchange=()=>this.upload(input.files?.[0],id);}}
  }
  async download(file){try{const r=await this._hass.fetchWithAuth('/api/battery_export/archive/'+file);if(!r.ok)throw Error(await r.text());const blob=await r.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='battery-export-'+file;a.click();setTimeout(()=>URL.revokeObjectURL(url),10000);this.message='Downloaded. Save a copy off this device.';}catch(e){this.message=String(e);}this.render();}
  async upload(file,id){if(!file)return;this.inputBusy=true;this.message='Importing; keep export disabled.';try{const name=id==='econet'?'econet.csv':file.name.toLowerCase().endsWith('.zip')?'restore.zip':'restore.csv';const r=await this._hass.fetchWithAuth('/api/battery_export/archive/'+name,{method:'POST',body:file});if(!r.ok)throw Error(await r.text());this.message='Import and model refresh completed.';}catch(e){this.message=String(e);}finally{this.inputBusy=false;this.render();}}
}
class BatteryExportCardEditor extends HTMLElement {
 setConfig(c){this.config=c;this.render();}set hass(h){this._hass=h;this.render();}
 render(){if(!this.config||!this._hass)return;if(!this.shadowRoot)this.attachShadow({mode:'open'});this.shadowRoot.innerHTML='<ha-form></ha-form>';const f=this.shadowRoot.querySelector('ha-form');f.hass=this._hass;f.data=this.config;f.schema=[{name:'section',required:true,selector:{select:{options:BE_SECTIONS}}},{name:'title',selector:{text:{}}},{name:'entity',required:true,selector:{entity:{domain:'sensor'}}}];f.computeLabel=s=>({section:'Card section',title:'Optional title',entity:'Controller status sensor'}[s.name]||s.name);f.addEventListener('value-changed',e=>this.dispatchEvent(new CustomEvent('config-changed',{detail:{config:{...this.config,...e.detail.value}},bubbles:true,composed:true})));}
}
customElements.define('battery-export-card',BatteryExportCard);
customElements.define('battery-export-card-editor',BatteryExportCardEditor);
window.customCards=window.customCards||[];
window.customCards.push({type:'battery-export-card',name:'Battery export section',description:'Independent battery, reserve, forecast, event or data card with visual editor.'});
