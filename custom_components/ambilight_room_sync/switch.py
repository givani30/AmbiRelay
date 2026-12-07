"""Switch that starts and stops AmbiRelay."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import COLOR_SMOOTHING, COLOR_STRENGTH, PRESET_WHITE, DOMAIN, EFFECT_DEFAULTS, FLASH_RISE, LAYOUT, LIGHTS, PRESET, SMOOTHING, SPATIAL_DRIFT, SPATIAL_MIX, UPDATE_RATE, current_effect, effective_presets
from .const import (
    COMMAND_BUDGET, LEVEL_RATE, MAX_BRIGHTNESS, MIN_BRIGHTNESS, NATIVE_TRANSITION,
    RADIO_DEFAULTS, TRANSPORT,
)


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([AmbilightSwitch(entry)])


class AmbilightSwitch(SwitchEntity):
    # Keep the existing entity ID and dashboard references stable.
    _attr_name = "Ambilight Room Sync"
    _attr_icon = "mdi:television-ambient-light"
    _attr_should_poll = False

    def __init__(self, entry):
        self._entry = entry
        self._runtime = entry.runtime_data
        self._attr_device_info = entry.runtime_data.device_info
        self._attr_unique_id = entry.entry_id
        self._control_entities = set()

    @property
    def is_on(self):
        return self._runtime.enabled

    @property
    def extra_state_attributes(self):
        options = self._entry.options
        preset = options.get(PRESET)
        presets = effective_presets(options)
        registry = entity_registry.async_get(self.hass)
        controls = {
            key: entity
            for key in (FLASH_RISE, SMOOTHING, UPDATE_RATE, COLOR_STRENGTH, COLOR_SMOOTHING, SPATIAL_MIX, SPATIAL_DRIFT)
            if (entity := registry.async_get_entity_id("number", DOMAIN, f"{self._entry.entry_id}_{key}"))
        }
        self._control_entities.update(controls.values())
        return {
            "response_controls": controls,
            "source_active": self._runtime.source_active,
            "transport": options.get(TRANSPORT, "standard"),
            "response_model": {
                "minimum": current_effect(options, MIN_BRIGHTNESS),
                "maximum": current_effect(options, MAX_BRIGHTNESS),
                "level_rate": options.get(LEVEL_RATE, RADIO_DEFAULTS[LEVEL_RATE]),
                "command_budget": options.get(COMMAND_BUDGET, RADIO_DEFAULTS[COMMAND_BUDGET]),
                "transition": options.get(NATIVE_TRANSITION, RADIO_DEFAULTS[NATIVE_TRANSITION]),
            },
            "white_override": options.get(PRESET_WHITE) is not None,
            "preview_active": self._runtime.preview_started is not None,
            "preset": preset or "custom",
            "preset_modified": preset in presets and any(
                current_effect(options, key) != presets[preset][key]
                for key in EFFECT_DEFAULTS
            ),
            "lights": options[LIGHTS],
            "layout": options.get(LAYOUT, {}),
        }

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._runtime.signal, self._dashboard_changed)
        )

        self.async_on_remove(self.hass.bus.async_listen(
            entity_registry.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed
        ))

    @callback
    def _registry_changed(self, event):
        entity_id = event.data.get("entity_id", "")
        old_entity_id = event.data.get("old_entity_id", "")
        if not (entity_id.startswith("number.") or old_entity_id.startswith("number.")):
            return
        if entity_id in self._control_entities or old_entity_id in self._control_entities:
            self.async_write_ha_state()
            return
        item = entity_registry.async_get(self.hass).async_get(entity_id)
        if item is not None and item.config_entry_id == self._entry.entry_id:
            self.async_write_ha_state()

    @callback
    def _dashboard_changed(self):
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs):
        await self._runtime.start()
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs):
        await self._runtime.stop()
        self.async_write_ha_state()
