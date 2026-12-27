"""UI setup/import and editable read-only source mappings. No account credentials."""
from .settings import default_history_start
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from .settings import DOMAIN,SOURCES

ENERGY={
 'load_energy_source':'sensor.hanchu_inverter_load_energy_today',
 'heat_energy_source':'sensor.energy_phase_1_ashp_energy',
 'solar_energy_source':'sensor.hanchu_inverter_solar_energy_today',
 'ev_energy_source':'',
 'laundry_energy_source':'sensor.energy_phase_1_laundry_energy',
 'temperature_source':'sensor.ecomax360i_outdoor_temperature_2',
 'weather_source':'weather.forecast_home',
 'ev_soc_source':'',
 'ev_power_source':'',
 'ev_meter_power_source':'',
 'ev_state_source':''}

def schema(kind,values):
 fields={}
 for k,default in (SOURCES if kind=='telemetry' else ENERGY).items():
  required=kind=='telemetry' or k in ('load_energy_source','heat_energy_source','solar_energy_source','weather_source')
  value=values.get('sources',{}).get(k,default) if kind=='telemetry' else values.get(k,default)
  key=(vol.Required if required else vol.Optional)(k,description={'suggested_value':value})
  fields[key]=selector.EntitySelector(selector.EntitySelectorConfig(domain='weather' if k=='weather_source' else 'sensor'))
 return vol.Schema(fields)

class BatteryExportConfigFlow(config_entries.ConfigFlow,domain=DOMAIN):
 VERSION=1
 async def async_step_user(self,user_input=None):
  await self.async_set_unique_id('stationary_battery_controller')
  self._abort_if_unique_id_configured()
  if user_input is not None:
   self._sources=user_input
   return await self.async_step_learning()
  return self.async_show_form(step_id='user',data_schema=schema('telemetry',{}))
 async def async_step_learning(self,user_input=None):
  if user_input is not None:
   return self.async_create_entry(title='Hanchu battery export',data=dict(user_input,sources=self._sources,history_start=default_history_start()))
  return self.async_show_form(step_id='learning',data_schema=schema('learning',{}))
 async def async_step_import(self,user_input):
  await self.async_set_unique_id('stationary_battery_controller')
  self._abort_if_unique_id_configured()
  return self.async_create_entry(title='Hanchu battery export',data=user_input)
 @staticmethod
 @callback
 def async_get_options_flow(config_entry):return BatteryExportOptionsFlow()

class BatteryExportOptionsFlow(config_entries.OptionsFlow):
 async def async_step_init(self,user_input=None):
  return self.async_show_menu(step_id='init',menu_options=['dashboard','telemetry','learning'])
 async def _form(self,kind,user_input):
  if user_input is not None:
   options=dict(self.config_entry.options)
   if kind=='telemetry':options['sources']=user_input
   else:
    for key in ENERGY:options[key]=user_input.get(key,'')
   return self.async_create_entry(title='',data=options)
  values={**self.config_entry.data,**self.config_entry.options}
  return self.async_show_form(step_id=kind,data_schema=schema(kind,values))
 async def async_step_telemetry(self,user_input=None):return await self._form('telemetry',user_input)
 async def async_step_learning(self,user_input=None):return await self._form('learning',user_input)

 async def async_step_dashboard(self,user_input=None):
  if user_input is not None:return self.async_abort(reason='dashboard_link')
  return self.async_show_form(step_id='dashboard',data_schema=vol.Schema({}))
