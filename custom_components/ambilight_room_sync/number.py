"""Live brightness and smoothing controls."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .const import (
    BRIGHTNESS,
    INTENSITY,
    DEFAULT_MAX_BRIGHTNESS,
    DEFAULT_MIN_BRIGHTNESS,
    DEFAULT_SMOOTHING,
    MAX_BRIGHTNESS,
    MIN_BRIGHTNESS,
    SMOOTHING,
    NEUTRAL_WHITE,
    WARMEST_WHITE,
    WHITE_TEMPERATURE,
    DEFAULT_FLASH_RISE,
    DEFAULT_UPDATE_RATE,
    FLASH_RISE,
    UPDATE_RATE,
    COLOR_SMOOTHING, COLOR_STRENGTH, EFFECT_DEFAULTS, MAX_COLOR_SMOOTHING,
    MAX_FLASH_FADE, MAX_FLASH_RISE, PRESET, PRESET_WHITE, SPATIAL_DRIFT, SPATIAL_MIX,
    brightness_controls, brightness_limits, current_effect, white_temperature,
)

CONTROLS = {
    SPATIAL_MIX: ("Ambilight Spatial Mix", EFFECT_DEFAULTS[SPATIAL_MIX], "%", 1),
    SPATIAL_DRIFT: ("Ambilight Position Drift", EFFECT_DEFAULTS[SPATIAL_DRIFT], "%", 1),
    COLOR_STRENGTH: ("Ambilight Screen Color Strength", EFFECT_DEFAULTS[COLOR_STRENGTH], "%", 1),
    COLOR_SMOOTHING: ("Ambilight Color Smoothing", EFFECT_DEFAULTS[COLOR_SMOOTHING], "ms", 10),
    UPDATE_RATE: ("Ambilight Update Rate", DEFAULT_UPDATE_RATE, "Hz", 1),
    FLASH_RISE: ("Ambilight Flash Rise", DEFAULT_FLASH_RISE, "ms", 5),
    MIN_BRIGHTNESS: ("Ambilight Brightness", DEFAULT_MIN_BRIGHTNESS, "%", 0.5),
    MAX_BRIGHTNESS: ("Ambilight Intensity", DEFAULT_MAX_BRIGHTNESS, "%", 1),
    SMOOTHING: ("Ambilight Dimming Smoothing", DEFAULT_SMOOTHING, "ms", 20),
    WHITE_TEMPERATURE: ("Ambilight White Temperature", NEUTRAL_WHITE, "K", 100),
}


BRIGHTNESS_CONTROLS = {
    MIN_BRIGHTNESS: (BRIGHTNESS, "number.ambilight_minimum_brightness"),
    MAX_BRIGHTNESS: (INTENSITY, "number.ambilight_maximum_brightness"),
}


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([AmbilightNumber(entry, key) for key in CONTROLS])


class AmbilightNumber(NumberEntity):
    _attr_mode = NumberMode.SLIDER
    _attr_should_poll = False

    def __init__(self, entry, key):
        self._entry = entry
        self._attr_device_info = entry.runtime_data.device_info
        self._key = key
        self._brightness_control = None
        if key in BRIGHTNESS_CONTROLS:
            self._brightness_control, self.entity_id = BRIGHTNESS_CONTROLS[key]
        self._signal = entry.runtime_data.signal
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        (
            self._attr_name, self._default,
            self._attr_native_unit_of_measurement, self._attr_native_step,
        ) = CONTROLS[key]

    @property
    def native_value(self):
        if self._brightness_control:
            return brightness_controls(self._entry.options)[self._brightness_control]
        if self._key == WHITE_TEMPERATURE:
            return white_temperature(self._entry.options)
        return current_effect(self._entry.options, self._key)

    def _limits(self, options):
        if self._key in (FLASH_RISE, COLOR_STRENGTH, COLOR_SMOOTHING, SPATIAL_MIX, SPATIAL_DRIFT, SMOOTHING, MAX_BRIGHTNESS):
            minimum = 0
        elif self._key == UPDATE_RATE:
            minimum = 2
        elif self._key == WHITE_TEMPERATURE:
            minimum = WARMEST_WHITE
        elif self._key == MIN_BRIGHTNESS:
            minimum = 1 + brightness_controls(options)[INTENSITY] / 2
        else:
            minimum = 1

        if self._key == FLASH_RISE:
            maximum = MAX_FLASH_RISE
        elif self._key == COLOR_SMOOTHING:
            maximum = MAX_COLOR_SMOOTHING
        elif self._key == UPDATE_RATE:
            maximum = 12
        elif self._key == WHITE_TEMPERATURE:
            maximum = NEUTRAL_WHITE
        elif self._key == SMOOTHING:
            maximum = MAX_FLASH_FADE
        elif self._key == MIN_BRIGHTNESS:
            maximum = 100 - brightness_controls(options)[INTENSITY] / 2
        elif self._key == MAX_BRIGHTNESS:
            midpoint = brightness_controls(options)[BRIGHTNESS]
            maximum = 2 * min(midpoint - 1, 100 - midpoint)
        else:
            maximum = 100
        return minimum, maximum

    @property
    def native_min_value(self):
        return self._limits(self._entry.options)[0]

    @property
    def native_max_value(self):
        return self._limits(self._entry.options)[1]

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self._signal, self._on_limit_updated)
        )

    @callback
    def _on_limit_updated(self):
        self.async_write_ha_state()

    async def async_set_native_value(self, value):
        def apply(options):
            minimum, maximum = self._limits(options)
            if not minimum <= value <= maximum:
                raise HomeAssistantError("Value is outside the current Ambilight limits.")
            key = PRESET_WHITE if self._key == WHITE_TEMPERATURE and options.get(PRESET) else self._key
            changes = {key: value}
            if self._brightness_control:
                controls = brightness_controls(options)
                controls[self._brightness_control] = value
                changes = brightness_limits(**controls)
            return {**options, **changes}

        await self._entry.runtime_data.mutate_options(apply)
