"""Battery export number platform."""
from .entity import setup_platform

async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    await setup_platform(hass, "number", async_add_entities)

async def async_setup_entry(hass, entry, async_add_entities):
    await setup_platform(hass, 'number', async_add_entities)
