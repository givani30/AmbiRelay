"""Acknowledged direct ZHA writes and a bounded single-light benchmark."""

import asyncio
import logging
import math
from time import perf_counter

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry, entity_registry

LOGGER = logging.getLogger(__name__)


def current_zha_gateway(hass):
    """Return the active ZHA gateway proxy when ZHA is loaded."""
    try:
        from homeassistant.components.zha.helpers import get_zha_data
        return get_zha_data(hass).gateway_proxy
    except (ImportError, AttributeError):
        return None


def resolve_clusters(hass, entity_id):
    """Resolve the actual ZHA light rather than guessing its endpoint."""
    from homeassistant.components.zha.helpers import get_zha_data
    from zigpy.types import EUI64
    from zha.application.platforms.light import Light

    entity = entity_registry.async_get(hass).async_get(entity_id)
    if entity is None or entity.platform != "zha" or entity.disabled or not entity.device_id:
        raise HomeAssistantError("Select an enabled individual ZHA light.")
    device = device_registry.async_get(hass).async_get(entity.device_id)
    gateway = get_zha_data(hass).gateway_proxy
    if device is None or gateway is None or entity.config_entry_id != gateway.config_entry.entry_id:
        raise HomeAssistantError("The ZHA light gateway is unavailable.")
    identifier = next((value for domain, value in device.identifiers if domain == "zha"), "")
    try:
        ieee = EUI64.convert(identifier)
    except ValueError as error:
        raise HomeAssistantError("ZHA groups are unsupported.") from error
    proxy = gateway.device_proxies.get(ieee)
    light = proxy.device.platform_entities.get(("light", entity.unique_id)) if proxy else None
    if not isinstance(light, Light) or light._level_cluster is None or light._color_cluster is None:
        raise HomeAssistantError("The ZHA light has no supported level and color endpoint.")
    return light._level_cluster, light._color_cluster


async def fast_write(command, *, acknowledge=True, transition=0, **payload):
    await command(
        **payload, transition_time=transition, expect_reply=False,
        disable_default_response=True, ask_for_ack=acknowledge, retries=0,
    )


async def read_snapshot(level, color):
    levels, _ = await level.read_attributes(["current_level"], allow_cache=False)
    colors, _ = await color.read_attributes(["current_x", "current_y"], allow_cache=False)
    values = (levels.get("current_level"), colors.get("current_x"), colors.get("current_y"))
    if any(value is None for value in values):
        raise HomeAssistantError("Could not read the bulb level and XY values.")
    return tuple(map(int, values))


async def benchmark(runtime, entity_id):
    """Compare isolated Standard and Fast steps and verify restoration by readback."""
    hass = runtime.hass
    await runtime.begin_benchmark()
    current_task = asyncio.current_task()
    try:
        state = hass.states.get(entity_id)
        if state is None or state.state != "on" or state.attributes.get("color_mode") != "xy":
            raise HomeAssistantError("The benchmark requires an already-on XY light.")
        level, color = resolve_clusters(hass, entity_id)
        original = await read_snapshot(level, color)
        brightness, x, y = original
        if not (1 <= brightness <= 254 and 0 <= x <= 0xFEFF and 0 <= y <= 0xFEFF):
            raise HomeAssistantError("The bulb did not return valid restorable values.")
        if not 8 <= brightness <= 160:
            raise HomeAssistantError("Set the bulb to a moderate level (8–160 out of 254).")
        timings = {name: [] for name in ("standard_level", "fast_level", "standard_xy", "fast_xy")}

        async def pause(delay=0.35):
            if runtime.benchmark_stop.is_set():
                raise HomeAssistantError("Benchmark stopped during shutdown.")
            try:
                await asyncio.wait_for(runtime.benchmark_stop.wait(), delay)
            except TimeoutError:
                return
            raise HomeAssistantError("Benchmark stopped during shutdown.")

        async def sample(mode, channel, alternate):
            if runtime.benchmark_stop.is_set():
                raise HomeAssistantError("Benchmark stopped during shutdown.")
            target_level = brightness + (5 if alternate else 1)
            target_x = x + (2400 if alternate else 1200) if x <= 60000 else x - (
                2400 if alternate else 1200
            )
            target = (target_level, x, y) if channel == "level" else (brightness, target_x, y)
            current = hass.states.get(entity_id)
            if current is None or current.state != "on":
                raise HomeAssistantError("The light was switched off during the trial.")
            started = perf_counter()
            if mode == "standard":
                attrs = {"brightness": target_level} if channel == "level" else {
                    "xy_color": (target_x / 65535, y / 65535),
                }
                await hass.services.async_call(
                    "light", "turn_on", {"entity_id": entity_id, "transition": 0, **attrs},
                    blocking=True,
                )
            elif channel == "level":
                await fast_write(level.move_to_level, level=target_level)
            else:
                await fast_write(color.move_to_color, color_x=target_x, color_y=y)
            timings[f"{mode}_{channel}"].append(round(1000 * (perf_counter() - started), 2))
            await pause(0.35)
            return target

        observed = {}
        trial_error = None
        try:
            for mode in ("standard", "fast"):
                for channel in ("level", "xy"):
                    for index in range(10):
                        target = await sample(mode, channel, index % 2)
                    actual = await read_snapshot(level, color)
                    coordinate = 0 if channel == "level" else 1
                    observed[f"{mode}_{channel}"] = abs(actual[coordinate] - target[coordinate]) <= 1
                    if not observed[f"{mode}_{channel}"]:
                        raise HomeAssistantError(f"{mode} {channel} final readback missed the target.")
        except BaseException as error:
            trial_error = error
            raise
        finally:
            restore_error = None
            try:
                # Call the service explicitly because direct control can leave HA's cache stale.
                if (current := hass.states.get(entity_id)) is not None and current.state == "on":
                    await hass.services.async_call(
                        "light", "turn_on", {
                            "entity_id": entity_id, "brightness": brightness,
                            "xy_color": (x / 65535, y / 65535), "transition": 0,
                        }, blocking=True,
                    )
                    await asyncio.sleep(0.35)
                    restored = await read_snapshot(level, color)
                    if any(abs(actual - expected) > 1 for actual, expected in zip(restored, original)):
                        restore_error = HomeAssistantError("Restoration readback differs from the original values.")
                else:
                    restore_error = HomeAssistantError("The light became unavailable or turned off before restoration.")
            except BaseException as error:
                restore_error = error
            if restore_error is not None:
                if trial_error is not None:
                    LOGGER.warning("Benchmark restoration failed after trial error: %s", restore_error)
                else:
                    raise restore_error

        return {
            "restored": True,
            "readback_verified": observed,
            "timings_ms": {
                name: {
                    "samples": len(values),
                    "p50": sorted(values)[math.ceil(len(values) * 0.50) - 1],
                    "p95": sorted(values)[math.ceil(len(values) * 0.95) - 1],
                    "max": max(values),
                } for name, values in timings.items()
            },
        }
    finally:
        runtime.end_benchmark(current_task)
