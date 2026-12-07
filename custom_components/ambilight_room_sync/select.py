"""Live color-source control."""

from homeassistant.components.select import SelectEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import SOURCE, SOURCES


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([AmbilightColorSource(entry)])


class AmbilightColorSource(SelectEntity):
    _attr_name = "Ambilight Color Source"
    _attr_should_poll = False
    _attr_options = list(SOURCES)
    _attr_translation_key = SOURCE

    def __init__(self, entry):
        self._entry = entry
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = f"{entry.entry_id}_{SOURCE}"

    @property
    def current_option(self):
        return self._entry.options.get(SOURCE, "average")

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._entry.runtime_data.signal, self._options_changed)
        )

    @callback
    def _options_changed(self):
        self.async_write_ha_state()

    async def async_select_option(self, option):
        await self._entry.runtime_data.mutate_options(lambda options: {**options, SOURCE: option})
