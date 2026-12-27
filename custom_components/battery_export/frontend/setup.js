/* First-run dashboard setup using HA's native WebSocket API. No inverter calls. */
class BatteryExportSetup extends HTMLElement {
  set hass(hass){this._hass=hass;this.render();}
  connectedCallback(){this.render();}
  render(){
    if(!this.shadowRoot)this.attachShadow({mode:'open'});
    this.shadowRoot.innerHTML=`<style>:host{display:block;padding:32px;max-width:650px;margin:auto;color:var(--primary-text-color)}ha-card{padding:28px}h1{font-size:24px}p{line-height:1.6;color:var(--secondary-text-color)}button{font:inherit;border:0;border-radius:10px;padding:14px 22px;background:var(--primary-color);color:var(--text-primary-color);cursor:pointer}a{color:var(--primary-color)}</style><ha-card><h1>Battery export dashboard</h1><p>Create the editable dashboard and register its cards automatically. Existing dashboards and card customisations are preserved. Export stays disabled.</p><button ${this.busy?'disabled':''}>${this.busy?'Preparing dashboard...':'Create or open dashboard'}</button><p role="status"></p><p><a href="/config/integrations/integration/battery_export">Back to the installed integration</a></p></ha-card>`;
    this.shadowRoot.querySelector('[role=status]').textContent=this.message||'';
    this.shadowRoot.querySelector('button').onclick=()=>this.install();
  }
  async install(){
    if(this.busy||!this._hass)return;this.busy=true;this.message='';this.render();
    try{
      const h=this._hass,base='/battery_export_static/battery-export-cards.js',url=base+'?v=1.6.0';
      const resources=await h.callWS({type:'lovelace/resources/list'}),resource=resources.find(r=>r.url.split('?')[0]===base);
      if(!resource)await h.callWS({type:'lovelace/resources/create',url,res_type:'module'});
      else if(resource.url!==url)await h.callWS({type:'lovelace/resources/update',resource_id:resource.id,url,res_type:'module'});
      const dashboards=await h.callWS({type:'lovelace/dashboards/list'}),exists=dashboards.some(d=>d.url_path==='battery-export');
      let needsConfig=!exists;
      if(exists){
        try{await h.callWS({type:'lovelace/config',url_path:'battery-export'});}
        catch(e){if(e.code==='config_not_found')needsConfig=true;else throw e;}
      }
      if(needsConfig){
        const response=await h.fetchWithAuth('/battery_export_static/dashboard.json');if(!response.ok)throw Error('Dashboard template is unavailable');
        const config=await response.json();
        if(!exists)await h.callWS({type:'lovelace/dashboards/create',url_path:'battery-export',title:'Battery Export',icon:'mdi:battery-heart-variant',show_in_sidebar:true,require_admin:false,mode:'storage'});
        await h.callWS({type:'lovelace/config/save',url_path:'battery-export',config});
      }
      window.location.assign('/battery-export/control');
    }catch(e){this.message=e.message||String(e);this.busy=false;this.render();}
  }
}
customElements.define('battery-export-setup',BatteryExportSetup);
