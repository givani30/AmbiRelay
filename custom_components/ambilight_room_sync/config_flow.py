"""Configure the TV and lights from Home Assistant."""

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_API_VERSION, CONF_HOST, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers import entity_registry, selector

from .const import (
    COLOR_RATE, COMMAND_BUDGET, LEVEL_RATE, NATIVE_TRANSITION, RADIO_CONCURRENCY, RADIO_DEFAULTS,
    REFRESH_INTERVAL, TRANSPORT, TRANSPORT_MODES,
    BRIGHTNESS, INTENSITY, brightness_controls, brightness_limits, DEFAULT_SMOOTHING, DOMAIN, INCLUDE_OFF, LIGHTS,
    GROUP_IDENTICAL, MAX_BRIGHTNESS, MAX_FLASH_FADE, MIN_BRIGHTNESS, SMOOTHING, SOURCE, SOURCES, TV_ENTRY, NEUTRAL_WHITE, WARMEST_WHITE, WHITE_TEMPERATURE,
)


def transport_schema():
    return vol.Schema({
        vol.Optional(GROUP_IDENTICAL, default=False): selector.BooleanSelector(),
        vol.Optional(TRANSPORT, default="standard"): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(TRANSPORT_MODES), translation_key=TRANSPORT)
        ),
        **{
            vol.Optional(key, default=RADIO_DEFAULTS[key]): selector.NumberSelector(
                selector.NumberSelectorConfig(min=minimum, max=maximum, step=step)
            )
            for key, minimum, maximum, step in (
                (LEVEL_RATE, 1, 20, 1), (COLOR_RATE, 1, 15, 1), (COMMAND_BUDGET, 5, 60, 1),
                (RADIO_CONCURRENCY, 1, 5, 1),
                (NATIVE_TRANSITION, 0, 300, 100), (REFRESH_INTERVAL, 0.5, 2, 0.5),
            )
        },
    })


def light_schema(excluded):
    defaults = brightness_controls({})
    return {
        vol.Required(LIGHTS): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="light", multiple=True, exclude_entities=excluded)
        ),
        vol.Required(SOURCE, default="average"): selector.SelectSelector(
            selector.SelectSelectorConfig(options=list(SOURCES), translation_key=SOURCE)
        ),
        vol.Required(INCLUDE_OFF, default=False): selector.BooleanSelector(),
        vol.Optional(WHITE_TEMPERATURE, default=NEUTRAL_WHITE): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=WARMEST_WHITE, max=NEUTRAL_WHITE, step=100, unit_of_measurement="K",
                mode=selector.NumberSelectorMode.SLIDER,
            )
        ),
        vol.Required(BRIGHTNESS, default=defaults[BRIGHTNESS]): brightness_selector(1, 100, 0.5),
        vol.Required(INTENSITY, default=defaults[INTENSITY]): brightness_selector(0, 99, 1),
        vol.Required(SMOOTHING, default=DEFAULT_SMOOTHING): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0, max=MAX_FLASH_FADE, step=20, unit_of_measurement="ms", mode=selector.NumberSelectorMode.SLIDER
            )
        ),
    }


def brightness_selector(minimum, maximum, step):
    return selector.NumberSelector(selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, unit_of_measurement="%", mode=selector.NumberSelectorMode.SLIDER
    ))


def validate_options(options):
    if not options[LIGHTS]:
        return {LIGHTS: "select_lights"}
    limits = brightness_limits(options[BRIGHTNESS], options[INTENSITY])
    if limits[MIN_BRIGHTNESS] < 1 or limits[MAX_BRIGHTNESS] > 100:
        return {INTENSITY: "invalid_brightness_range"}
    return {}


def room_options(user_input):
    options = dict(user_input)
    limits = brightness_limits(options.pop(BRIGHTNESS), options.pop(INTENSITY))
    return {**options, **limits}


def tv_light_entities(hass):
    return [
        item.entity_id for item in entity_registry.async_get(hass).entities.values()
        if item.domain == "light" and item.platform == "philips_js"
    ]


class AmbilightConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Use a paired Philips TV config entry."""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return AmbilightOptionsFlow()

    async def async_step_user(self, user_input=None):
        self._async_abort_entries_match()
        tvs = {
            entry.entry_id: f"{entry.title} ({entry.data[CONF_HOST]})"
            for entry in self.hass.config_entries.async_entries("philips_js")
            if not entry.disabled_by
            and str(entry.data.get(CONF_API_VERSION)) == "6"
            and all(entry.data.get(key) for key in (CONF_HOST, CONF_USERNAME, CONF_PASSWORD))
        }
        if not tvs:
            return self.async_abort(reason="no_paired_tv")
        errors = {}
        if user_input is not None:
            errors = validate_options(user_input)
            if not errors:
                return self.async_create_entry(
                    title="AmbiRelay",
                    data={TV_ENTRY: user_input.pop(TV_ENTRY)},
                    options=room_options(user_input),
                )
        schema = vol.Schema({
            vol.Required(TV_ENTRY, default=next(iter(tvs))): vol.In(tvs),
            **light_schema(tv_light_entities(self.hass)),
        })
        return self.async_show_form(
            step_id="user", data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )


class AmbilightOptionsFlow(config_entries.OptionsFlow):
    """Keep room setup and transport engineering separate."""

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(step_id="init", menu_options=["room", "transport"])

    async def async_step_room(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = validate_options(user_input)
            if not errors:
                return await self.save_options(room_options(user_input))
        schema = vol.Schema(light_schema(tv_light_entities(self.hass)))
        return self.async_show_form(
            step_id="room",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input if user_input is not None else {
                    **self.config_entry.options, **brightness_controls(self.config_entry.options),
                }
            ),
            errors=errors,
        )

    async def async_step_transport(self, user_input=None):
        if user_input is not None:
            return await self.save_options(user_input)
        return self.async_show_form(
            step_id="transport",
            data_schema=self.add_suggested_values_to_schema(
                transport_schema(), self.config_entry.options
            ),
        )

    async def save_options(self, changes):
        runtime = getattr(self.config_entry, "runtime_data", None)
        options = (
            await runtime.merge_options_for_flow(changes) if runtime is not None
            else {**self.config_entry.options, **changes}
        )
        return self.async_create_entry(title="", data=options)
