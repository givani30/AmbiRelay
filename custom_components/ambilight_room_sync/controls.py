"""Dashboard actions and repeatable synthetic light sources."""

from math import sin, tau

import voluptuous as vol

from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError

from .const import (
    DOMAIN, EFFECT_DEFAULTS, LAYOUT, LIGHTS, PRESET, PRESETS, PRESET_DEFAULTS,
    PRESET_WHITE, SOURCES, TRANSPORT, TRANSPORT_MODES, current_effect, effective_presets,
)
from .fast import benchmark


def whole_seconds(value):
    if isinstance(value, bool):
        raise vol.Invalid("Duration must be a whole number of seconds.")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise vol.Invalid("Duration must be a whole number of seconds.")


def preview_frame(elapsed):
    black = (0, 0, 0)
    colors = (black,) * 3
    if 1 <= elapsed < 2.5:
        colors = ((150, 70, 18), (60, 45, 70), (25, 82, 170))
    elif 2.5 <= elapsed < 3.15:
        colors = ((255, 255, 255),) * 3
    return {"layer1": {
        edge: {str(index): dict(zip("rgb", color)) for index in range(count)}
        for edge, count, color in zip(("left", "top", "right"), (3, 6, 3), colors)
    }}


def transport_frame(elapsed, cycles_per_second):
    """Provide a smooth repeatable workload with different signals at each edge."""
    layer = {}
    for index, (edge, count) in enumerate((("left", 3), ("top", 6), ("right", 3))):
        phase = tau * (elapsed * cycles_per_second + index / 3)
        red = round(95 + 62 * sin(phase))
        green = round(95 + 44 * sin(phase * 0.8 + 1))
        blue = round(95 + 62 * sin(phase * 1.2 + 2))
        layer[edge] = {
            str(zone): {"r": red, "g": green, "b": blue} for zone in range(count)
        }
    return {"layer1": layer}


def register_controls(hass, entry, runtime):
    async def transport_benchmark(call):
        entity_id = call.data["entity_id"]
        if entity_id not in entry.options[LIGHTS]:
            raise HomeAssistantError("Select a light configured for AmbiRelay.")
        return await benchmark(runtime, entity_id)

    async def diagnostics(call):
        return runtime.live_diagnostics()

    for service, handler, schema in (
        ("benchmark_zha_fast", transport_benchmark, vol.Schema({vol.Required("entity_id"): str})),
        ("transport_diagnostics", diagnostics, None),
    ):
        hass.services.async_register(
            DOMAIN, service, handler, schema=schema, supports_response=SupportsResponse.ONLY,
        )
        entry.async_on_unload(lambda name=service: hass.services.async_remove(DOMAIN, name))

    async def preset(call):
        name = call.data[PRESET]
        if call.service == "save_preset":
            def apply(options):
                saved = dict(options.get(PRESETS, {}))
                saved[name] = {key: current_effect(options, key) for key in EFFECT_DEFAULTS}
                return {**options, PRESETS: saved, PRESET: name}
        else:
            def apply(options):
                return {**options, **effective_presets(options)[name], PRESET: name}
        await runtime.mutate_options(apply)

    async def shared_white(call):
        await runtime.mutate_options(lambda options: {**options, PRESET_WHITE: None})

    async def layout(call):
        entity = call.data["entity_id"]

        def apply(options):
            if entity not in options[LIGHTS]:
                raise HomeAssistantError("Add this light in integration settings first.")
            layout = dict(options.get(LAYOUT, {}))
            placement = {**layout.get(entity, {}), **{
                key: value for key, value in call.data.items() if key not in ("entity_id", "unplaced")
            }}
            if call.data.get("unplaced"):
                placement.pop("x", None)
                placement.pop("y", None)
            layout[entity] = placement
            return {**options, LAYOUT: layout}

        await runtime.mutate_options(apply)

    async def preview(call):
        if call.service == "start_preview":
            await runtime.start_preview()
        else:
            await runtime.stop_preview()

    async def transport_workload(call):
        await runtime.start_transport_workload(call.data["seconds"], call.data["cycles_per_second"])

    async def set_transport(call):
        await runtime.update_options({TRANSPORT: call.data[TRANSPORT]})

    preset_schema = vol.Schema({vol.Required(PRESET): vol.In(PRESET_DEFAULTS)})
    layout_schema = vol.Schema({
        vol.Required("entity_id"): str,
        vol.Optional("x"): vol.All(vol.Coerce(float), vol.Range(min=-1, max=1)),
        vol.Optional("y"): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional("source"): vol.In(("default", *SOURCES)),
        vol.Optional("included"): bool,
        vol.Optional("unplaced"): bool,
    })
    for name, handler, schema in (
        ("apply_preset", preset, preset_schema),
        ("save_preset", preset, preset_schema),
        ("set_light_layout", layout, layout_schema),
        ("use_shared_white", shared_white, None),
        ("start_preview", preview, None),
        ("stop_preview", preview, None),
        ("set_transport", set_transport, vol.Schema({
            vol.Required(TRANSPORT): vol.In(TRANSPORT_MODES),
        })),
        ("start_transport_workload", transport_workload, vol.Schema({
            vol.Required("seconds"): vol.All(whole_seconds, vol.Range(min=5, max=600)),
            vol.Optional("cycles_per_second", default=0.2): vol.All(
                vol.Coerce(float), vol.Range(min=0.1, max=1)
            ),
        })),
    ):
        hass.services.async_register(DOMAIN, name, handler, schema=schema)
        entry.async_on_unload(lambda name=name: hass.services.async_remove(DOMAIN, name))
