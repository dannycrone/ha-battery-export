"""Deliberately small diagnostics without credentials, serials or raw history."""
from .settings import DOMAIN,VERSION

async def async_get_config_entry_diagnostics(hass,entry):
 c=hass.data[DOMAIN]
 return dict(version=VERSION,entry_version=entry.version,status=c.status(),fault=c.fault or None,
  enabled=c.settings['enabled'],axle_enabled=c.settings['axle_enabled'],
  owned_session=bool(c.session),last_command=c.last_command,last_confirmation=c.last_confirmation,
  source_mappings={k:bool(v) for k,v in c.sources.items()},
  attribution=c.learner.attribution,source_quality=c.learner.source_quality,
  model=c.learner.model.get('ml',{}).get('chosen',{}) if c.learner.model else {},
  restore_note='A full HA backup retains settings and model Store; the learning ZIP retains portable observations.')
