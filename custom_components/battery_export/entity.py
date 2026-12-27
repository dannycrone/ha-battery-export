"""Supported Home Assistant entities for settings and diagnostics."""
from datetime import time
from homeassistant.const import MATCH_ALL
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.components.sensor import SensorEntity
from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.select import SelectEntity
from homeassistant.components.time import TimeEntity
from homeassistant.components.text import TextEntity, TextMode
from homeassistant.components.button import ButtonEntity
from .settings import DOMAIN, SETTINGS, BUTTONS, VERSION

class Base(Entity):
    _attr_should_poll = False
    def __init__(self,ctrl,key,label):
        self.ctrl,self.key=ctrl,key
        self._attr_unique_id=DOMAIN+'_'+key
        self._attr_name='Battery Export '+label
        self.entity_id=self.platform+'.battery_export_'+key
        self._attr_device_info={'identifiers':{(DOMAIN,'controller')},'name':'Hanchu battery export','manufacturer':'Local controller','model':'Stationary battery export','sw_version':VERSION}
    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass,DOMAIN+'_update',self.async_write_ha_state))

class Setting(Base):
    @property
    def extra_state_attributes(self):
        return {'setting_key':self.key,'persistent':self.key!='enabled'}

class ExportNumber(Setting,NumberEntity):
    platform='number'
    _attr_mode=NumberMode.BOX
    def __init__(self,ctrl,key,spec):
        super().__init__(ctrl,key,spec[1])
        self._attr_native_min_value,self._attr_native_max_value=spec[3:5]
        self._attr_native_step=spec[5]
        self._attr_native_unit_of_measurement=spec[6]
    @property
    def native_value(self): return self.ctrl.settings[self.key]
    async def async_set_native_value(self,value): await self.ctrl.set_setting(self.key,value)

class ExportSwitch(Setting,SwitchEntity):
    platform='switch'
    @property
    def is_on(self): return self.ctrl.settings[self.key]
    async def async_turn_on(self,**kwargs): await self.ctrl.set_setting(self.key,True)
    async def async_turn_off(self,**kwargs): await self.ctrl.set_setting(self.key,False)

class ExportSelect(Setting,SelectEntity):
    platform='select'
    def __init__(self,ctrl,key,spec):
        super().__init__(ctrl,key,spec[1]);self._attr_options=spec[3]
    @property
    def current_option(self): return self.ctrl.settings[self.key]
    async def async_select_option(self,option): await self.ctrl.set_setting(self.key,option)

class ExportTime(Setting,TimeEntity):
    platform='time'
    @property
    def native_value(self): return time.fromisoformat(self.ctrl.settings[self.key])
    async def async_set_value(self,value): await self.ctrl.set_setting(self.key,value.isoformat())

class ExportText(Setting,TextEntity):
    platform='text'
    _attr_native_min=0
    _attr_native_max=200
    _attr_mode=TextMode.TEXT
    @property
    def native_value(self): return self.ctrl.settings[self.key]
    async def async_set_value(self,value): await self.ctrl.set_setting(self.key,value)

class ExportButton(Base,ButtonEntity):
    platform='button'
    async def async_press(self): await self.ctrl.button(self.key)

class ExportSensor(Base,SensorEntity):
    # Detailed live reports are archived independently, not duplicated every tick.
    _unrecorded_attributes = frozenset({MATCH_ALL})
    platform='sensor'
    def __init__(self,ctrl,key,label,unit=None):
        super().__init__(ctrl,key,label)
        self._attr_native_unit_of_measurement=unit
    @property
    def native_value(self):
        if self.key=='status': return self.ctrl.status()
        live={'house_power':'load','solar_power':'solar','battery_power':'battery','grid_power':'grid'}
        if self.key in live:return self.ctrl.telemetry().get(live[self.key])
        if self.key=='axle_status': return self.ctrl.event.get('reason','Not connected')[:250]
        observations={'ev_soc':'ev_soc_source','ev_charging_power':'ev_power_source','ev_meter_power':'ev_meter_power_source','ev_charging_state':'ev_state_source'}
        if self.key in observations:return self.ctrl.observation(observations[self.key])
        paths={'expected_household_kwh':('household_forecast','expected_kwh'),
            'expected_heat_kwh':('household_forecast','heating_kwh'),'expected_other_kwh':('household_forecast','other_kwh'),
            'model_allowance_kwh':('household_forecast','model_uncertainty_kwh'),'validation_uplift_kwh':('household_forecast','historical_floor_uplift_kwh')}
        if self.key in paths:
            a,b=paths[self.key];return self.ctrl.plan.get(a,{}).get(b)
        if self.key=='safe_export_kwh':
            p=self.ctrl.plan;return round(max(0,p.get('available_kwh',0)-p.get('reserve_buffer_kwh',0)*self.ctrl.settings['efficiency']/100),3)
        return self.ctrl.plan.get(self.key)
    @property
    def extra_state_attributes(self):
        return self.ctrl.attributes() if self.key=='status' else {}

CLASSES={'number':ExportNumber,'switch':ExportSwitch,'select':ExportSelect,'time':ExportTime,'text':ExportText}
async def setup_platform(hass,kind,async_add_entities):
    ctrl=hass.data[DOMAIN]
    if kind=='sensor':
        entities=[ExportSensor(ctrl,'status','Status'),ExportSensor(ctrl,'axle_status','Axle availability')]
        entities += [ExportSensor(ctrl,k,label,unit) for k,label,unit in (
            ('house_power','House power','W'),('solar_power','Solar power','W'),
            ('battery_power','Battery power','W'),('grid_power','Grid power','W'),
            ('reserve_soc','Required reserve','%'),('available_kwh','Available net export','kWh'),
            ('usable_kwh','Stored battery energy','kWh'),('capacity_kwh','Capacity used','kWh'),
            ('safe_export_kwh','Safe export after command buffer','kWh'),
            ('expected_household_kwh','Expected household excluding EV','kWh'),('expected_heat_kwh','Expected ASHP','kWh'),
            ('expected_other_kwh','Expected other excluding EV','kWh'),('model_allowance_kwh','Model uncertainty','kWh'),
            ('validation_uplift_kwh','Temporary validation uplift','kWh'),
            ('event_margin_p','Axle margin after replacement','p/kWh'),('estimated_event_revenue_gbp','Estimated event receipts','GBP'),
            ('estimated_event_replacement_gbp','Estimated event replacement cost','GBP'),('estimated_event_net_benefit_gbp','Estimated event net benefit','GBP'))]
        entities += [ExportSensor(ctrl,k,label,unit) for k,label,unit in (
            ('ev_soc','Car battery SOC (read only)','%'),('ev_charging_power','Car charging power (read only)','kW'),
            ('ev_meter_power','EV charger AC power (read only)','W'),('ev_charging_state','Car charging state (read only)',None))]
    elif kind=='button':
        entities=[ExportButton(ctrl,k,label) for k,label in BUTTONS.items()]
    else:
        entities=[]
        for key,spec in SETTINGS.items():
            if spec[0]!=kind: continue
            if kind in ('number','select'): entities.append(CLASSES[kind](ctrl,key,spec))
            else: entities.append(CLASSES[kind](ctrl,key,spec[1]))
    async_add_entities(entities)
