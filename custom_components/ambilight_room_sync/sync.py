"""Read TV colors and drive the selected Home Assistant lights."""

import asyncio
import logging
from collections import Counter, defaultdict, deque
from math import sin, tau
from time import perf_counter

import httpx
from haphilipsjs import GeneralFailure

from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_RGB_COLOR, ATTR_TRANSITION
from homeassistant.const import ATTR_ENTITY_ID, STATE_OFF, STATE_ON
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.state import async_reproduce_state

from .const import (
    DEFAULT_MAX_BRIGHTNESS, DEFAULT_MIN_BRIGHTNESS, DEFAULT_SMOOTHING, INCLUDE_OFF, LIGHTS,
    CHILL_PRESET, COLOR_SMOOTHING, COLOR_STRENGTH, COLOR_THRESHOLD, DEFAULT_FLASH_RISE,
    DEFAULT_UPDATE_RATE, EFFECT_DEFAULTS, FLASH_RISE, GROUP_IDENTICAL, PRESET, SPATIAL_DRIFT,
    SPATIAL_DRIFT_PERIOD, SPATIAL_MIX, UPDATE_RATE,
    LAYOUT, MAX_BRIGHTNESS, MIN_BRIGHTNESS, SMOOTHING, SOURCE, current_effect, white_temperature,
    TRANSPORT,
)

from .filter import LightFilter, frame_averages, frame_zones, mapped_signal
from .controls import preview_frame, transport_frame
from .fast import current_zha_gateway, resolve_clusters
from .radio import RadioScheduler, recent_rate, record_lamp, timing_summary

LOGGER = logging.getLogger(__name__)
MAX_BRIGHTNESS_DEADBAND = 3
RETRY_DELAY = 3
POWER_CHECK_INTERVAL = 3
COLOR_MODES = {"hs", "xy", "rgb", "rgbw", "rgbww"}


class RoomSync:
    """Own a TV session and preserve light settings during sync."""

    def __init__(self, hass, entry, tv):
        self.hass = hass
        self.entry = entry
        self.tv = tv
        self.stop_event = asyncio.Event()
        self.wake_event = asyncio.Event()
        self.poll_wake = asyncio.Event()
        self.retry_at = {}
        self.direct_failures = {}
        self.lock = asyncio.Lock()
        self.options_lock = asyncio.Lock()
        self.options_version = 0
        self._notified_options = None
        self.task = None
        self.benchmark_task = None
        self.benchmark_stop = asyncio.Event()
        self.closed = False
        self.originals = {}
        self.direct_lights = set()
        self.owned_on = set()
        self.manual_off = set()
        self.transport_status = {}
        self.cluster_cache = {}
        self._observed_sample = None
        self.radio = RadioScheduler()
        self.standard_counts = Counter()
        self.standard_samples_ms = deque(maxlen=256)
        self.standard_lamps = {}
        self.standard_completed_at = deque(maxlen=512)
        self.sampled_at = deque(maxlen=80)
        self.metrics_started = perf_counter()
        self.source_active = False
        self.enabled = False
        self.preview_started = None
        self.preview_duration = 5
        self.diagnostic_preview = False
        self.workload_frequency = 0.2
        self.signal = f"ambilight_dashboard_{entry.entry_id}"

    @property
    def running(self):
        return self.task is not None and not self.task.done()

    def _ensure_running(self):
        if not self.running:
            self.stop_event.clear()
            self.task = self.entry.async_create_background_task(
                self.hass, self.run(), "Ambilight room sync"
            )
            self.task.add_done_callback(self._session_finished)
        self.wake_event.set()
        self.poll_wake.set()

    def notify_options_changed(self):
        self.options_version += 1
        self.wake_event.set()
        self.poll_wake.set()
        async_dispatcher_send(self.hass, self.signal)

    async def mutate_options(self, transform):
        async with self.options_lock:
            options = transform(dict(self.entry.options))
            self.hass.config_entries.async_update_entry(self.entry, options=options)
            self._notified_options = options
            self.notify_options_changed()
            return options

    async def update_options(self, changes):
        return await self.mutate_options(lambda options: {**options, **changes})

    async def merge_options_for_flow(self, changes):
        async with self.options_lock:
            return {**self.entry.options, **changes}

    async def begin_benchmark(self):
        async with self.lock:
            if (
                self.closed or self.enabled or self.running
                or self.originals or self.benchmark_task is not None
            ):
                raise HomeAssistantError("Stop room sync and preview before running the benchmark.")
            self.benchmark_stop.clear()
            self.benchmark_task = asyncio.current_task()

    def end_benchmark(self, task):
        if self.benchmark_task is task:
            self.benchmark_task = None

    def live_diagnostics(self):
        now = perf_counter()
        def rate(stamps):
            return recent_rate(stamps, now, self.metrics_started) if self.running else 0

        return {
            "running": self.running,
            "source_active": self.source_active,
            "source_rate": rate(self.sampled_at),
            "level_rate": rate(self.radio.completed_at["level"]),
            "color_rate": rate(self.radio.completed_at["xy"]),
            "standard_rate": rate(self.standard_completed_at),
            "standard_counts": dict(self.standard_counts),
            "standard_timing": timing_summary(self.standard_samples_ms),
            "effective_modes": dict(Counter(item["mode"] for item in self.transport_status.values())),
            "fallbacks": sorted({item["reason"] for item in self.transport_status.values() if "reason" in item}),
            **self.radio.diagnostics(),
        }

    def _session_finished(self, task):
        if self.task is not task or task.cancelled():
            return
        error = task.exception()
        if error is not None:
            LOGGER.error("AmbiRelay stopped due to an unexpected error", exc_info=error)
            self.enabled = False
            self.preview_started = None
            async_dispatcher_send(self.hass, self.signal)
            return
        if not self.closed and not self.stop_event.is_set() and (self.enabled or self.preview_started is not None):
            self._ensure_running()

    async def start(self):
        async with self.lock:
            if self.benchmark_task is not None:
                raise HomeAssistantError("Wait for the ZHA benchmark to finish first.")
            if not self.closed:
                self.enabled = True
                self._ensure_running()

    async def stop(self):
        async with self.lock:
            self.enabled = False
            self.preview_started = None
            await self._stop()

    async def start_preview(self):
        async with self.lock:
            if self.benchmark_task is not None:
                raise HomeAssistantError("Wait for the ZHA benchmark to finish first.")
            if not self.closed:
                self.preview_started = asyncio.get_running_loop().time()
                self.preview_duration = 5
                self.diagnostic_preview = False
                self._ensure_running()
                async_dispatcher_send(self.hass, self.signal)

    async def start_transport_workload(self, seconds, cycles_per_second):
        async with self.lock:
            if (
                self.closed or self.enabled or self.running
                or self.originals or self.benchmark_task is not None
            ):
                raise HomeAssistantError("Stop Room Sync and preview before starting the workload.")
            self.preview_started = asyncio.get_running_loop().time()
            self.preview_duration = seconds
            self.diagnostic_preview = True
            self.workload_frequency = cycles_per_second
            self._ensure_running()
            async_dispatcher_send(self.hass, self.signal)

    async def stop_preview(self):
        async with self.lock:
            self.preview_started = None
            self.wake_event.set()
            self.poll_wake.set()
            if not self.enabled:
                await self._stop()
            async_dispatcher_send(self.hass, self.signal)

    async def close(self):
        async with self.lock:
            if not self.closed:
                self.closed = True
                benchmark_task = self.benchmark_task
                self.benchmark_stop.set()
                self.poll_wake.set()
                try:
                    await self._stop()
                finally:
                    if (
                        benchmark_task is not None
                        and benchmark_task is not asyncio.current_task()
                        and not benchmark_task.done()
                    ):
                        await asyncio.gather(benchmark_task, return_exceptions=True)
                    await self.tv.aclose()

    async def _stop(self):
        self.stop_event.set()
        self.wake_event.set()
        self.poll_wake.set()
        if self.running:
            await self.task
        elif self.originals:
            await self.restore(force=True)
        self.task = None

    def _ready(self, entity):
        return asyncio.get_running_loop().time() >= self.retry_at.get(entity, 0)

    def _retry_later(self, entity, action, error):
        self.retry_at[entity] = asyncio.get_running_loop().time() + RETRY_DELAY
        LOGGER.warning("Could not %s %s: %s", action, entity, error)

    async def restore_light(self, entity):
        try:
            original = self.originals[entity]
            state = self.hass.states.get(entity)
            if original.state == STATE_ON and state is not None and state.state == STATE_OFF:
                # Treat a reported manual off as a user's override even during teardown.
                pass
            elif entity in self.direct_lights:
                await self.restore_direct(entity, original)
            else:
                await async_reproduce_state(self.hass, original, reproduce_options={"transition": 0.4})
        except Exception as error:
            self._retry_later(entity, "restore", error)
        else:
            del self.originals[entity]
            self.direct_lights.discard(entity)
            self.owned_on.discard(entity)
            self.cluster_cache.pop(entity, None)
            self.radio.forget(entity)
            self.retry_at.pop(entity, None)

    async def restore_direct(self, entity, original):
        state = self.hass.states.get(entity)
        if state is None or state.state not in (STATE_ON, STATE_OFF):
            raise HomeAssistantError("Light is unavailable during direct transport restoration.")
        if state.state == STATE_OFF and not self.entry.options[INCLUDE_OFF]:
            return
        data = {ATTR_ENTITY_ID: entity}
        service = "turn_off"
        if original.state == STATE_ON:
            service = "turn_on"
            data[ATTR_TRANSITION] = 0.4
            for key in ("brightness", {
                "xy": "xy_color", "hs": "hs_color", "color_temp": "color_temp_kelvin",
                "rgb": "rgb_color", "rgbw": "rgbw_color", "rgbww": "rgbww_color",
            }.get(original.attributes.get("color_mode"))):
                if key in original.attributes and original.attributes[key] is not None:
                    data[key] = original.attributes[key]
        await self.hass.services.async_call("light", service, data, blocking=True)

    async def restore(self, *, force=False):
        await asyncio.gather(*(
            self.restore_light(entity) for entity in tuple(self.originals) if force or self._ready(entity)
        ))

    async def send_update(self, commands, included, last_updates, in_flight, sampled_at=None, xy_commands=None):
        for task in tuple(in_flight):
            if task.done():
                if not task.cancelled():
                    await task
                del in_flight[task]
        busy = {entity for targets in in_flight.values() for entity in targets}
        excluded = set(self.originals) - included - busy
        for entity in excluded:
            if self._ready(entity):
                in_flight[asyncio.create_task(self.restore_light(entity))] = (entity,)
        for entity in set(last_updates) - included:
            last_updates.pop(entity)
        for entity in set(self.transport_status) - included:
            self.transport_status.pop(entity)
        for entity in set(self.cluster_cache) - included:
            self.cluster_cache.pop(entity)
        options = self.entry.options
        mode = options.get(TRANSPORT, "standard")
        floor = round(255 * options.get(MIN_BRIGHTNESS, DEFAULT_MIN_BRIGHTNESS) / 100)
        ceiling = round(255 * options.get(MAX_BRIGHTNESS, DEFAULT_MAX_BRIGHTNESS) / 100)
        brightness_step = max(1, min(MAX_BRIGHTNESS_DEADBAND, round((ceiling - floor) / 20)))
        transition = max(0.1, round(1 / options.get(UPDATE_RATE, DEFAULT_UPDATE_RATE), 2))
        groups = defaultdict(list)
        direct = {}
        observed_direct = {}
        current_gw = current_zha_gateway(self.hass) if mode != "standard" and commands else None
        for entity, (color, brightness) in commands.items():
            xy_target = xy_commands.get(entity, color) if xy_commands is not None else color
            if entity in busy or not self._ready(entity):
                if mode != "standard" and self.transport_status.get(entity, {}).get("mode") == mode:
                    observed_direct[entity] = (xy_target, brightness)
                continue
            state = self.hass.states.get(entity)
            if state is None:
                continue
            if state.state == STATE_OFF and entity in self.owned_on:
                self.manual_off.add(entity)
            if state.state == STATE_OFF and (entity in self.manual_off or not options[INCLUDE_OFF]):
                self.originals.pop(entity, None)
                self.direct_lights.discard(entity)
                self.owned_on.discard(entity)
                self.cluster_cache.pop(entity, None)
                self.radio.forget(entity)
                last_updates.pop(entity, None)
                self.transport_status.pop(entity, None)
                continue
            if (state.state not in (STATE_ON, STATE_OFF)
                    or not COLOR_MODES.intersection(state.attributes.get("supported_color_modes") or ())):
                continue
            if state.state == STATE_ON:
                self.manual_off.discard(entity)
                self.owned_on.add(entity)
            if mode != "standard":
                reason = "Power-on uses Standard" if state.state == STATE_OFF else None
                if not reason and "xy" not in state.attributes.get("supported_color_modes", ()):
                    reason = "XY color control is unavailable"
                if not reason:
                    try:
                        cached = self.cluster_cache.get(entity)
                        if cached is not None and current_gw is not None and cached[0] is current_gw:
                            clusters = cached[1]
                        else:
                            clusters = resolve_clusters(self.hass, entity)
                            if current_gw is not None:
                                self.cluster_cache[entity] = (current_gw, clusters)
                    except (HomeAssistantError, AttributeError, ImportError, TypeError) as error:
                        self.cluster_cache.pop(entity, None)
                        reason = str(error)
                    else:
                        direct[entity] = xy_target, brightness, clusters
                        observed_direct[entity] = (xy_target, brightness)
                        last_updates.pop(entity, None)
                        self.transport_status[entity] = {"mode": mode}
                        endpoint = getattr(clusters[0], "endpoint", None)
                        lqi = getattr(getattr(endpoint, "device", None), "lqi", None)
                        if isinstance(lqi, int):
                            self.transport_status[entity]["lqi"] = int(lqi)
                        continue
                self.cluster_cache.pop(entity, None)
                self.transport_status[entity] = {"mode": "standard", "reason": reason}
                self.radio.forget(entity)
            else:
                self.transport_status[entity] = {"mode": "standard"}
            prior_color, prior_brightness = last_updates.get(entity, (None, None))
            color_changed = color is not None and (
                prior_color is None or max(abs(a - b) for a, b in zip(color, prior_color)) >= COLOR_THRESHOLD
            )
            brightness_changed = prior_brightness is None or (
                brightness != prior_brightness and (
                    brightness in (floor, ceiling) or abs(brightness - prior_brightness) >= brightness_step
                )
            )
            if not color_changed and not brightness_changed:
                continue
            self.originals.setdefault(entity, state)
            group = None if options.get(GROUP_IDENTICAL, False) else entity
            # Keep both initial attributes when a light must be switched on.
            groups[
                color if color_changed or state.state == STATE_OFF else None,
                brightness if brightness_changed or state.state == STATE_OFF else None,
                group,
            ].append(entity)

        if mode != "standard" and sampled_at is not None and sampled_at != self._observed_sample:
            self.radio.observe(observed_direct)
            self._observed_sample = sampled_at

        # A lamp belongs to at most one in-flight update, even in a batch.
        for (color, brightness, _), entities in groups.items():
            task = asyncio.create_task(self.send_lights(entities, color, brightness, transition, last_updates))
            in_flight[task] = entities

        now = asyncio.get_running_loop().time()
        operation = self.radio.choose(direct, options, mode, now, brightness_step, (floor, ceiling))
        if operation is not None:
            entity = operation[1]
            self.originals.setdefault(entity, self.hass.states.get(entity))
            self.direct_lights.add(entity)
            self.radio.admit(now, options, operation)
            task = asyncio.create_task(self.send_direct(operation, mode, options, now, sampled_at))
            scheduler = self.radio
            task.add_done_callback(lambda _: scheduler.release(operation))
            in_flight[task] = (entity,)

    async def send_direct(self, operation, mode, options, now, sampled_at=None):
        entity = operation[1]
        try:
            await self.radio.send(operation, mode, options, now, sampled_at)
        except Exception as error:
            self.cluster_cache.pop(entity, None)
            failures = self.direct_failures.get(entity, 0) + 1
            if failures >= 3:
                self.direct_failures.pop(entity, None)
                self._retry_later(entity, "complete direct send after three consecutive failures", error)
            else:
                self.direct_failures[entity] = failures
                LOGGER.debug("Direct send failed for %s: %s", entity, error)
        else:
            self.direct_failures.pop(entity, None)
        finally:
            self.wake_event.set()

    async def send_lights(self, entities, color, brightness, transition, last_updates):
        settings = {ATTR_ENTITY_ID: entities, ATTR_TRANSITION: transition}
        if brightness is not None:
            settings[ATTR_BRIGHTNESS] = brightness
        if color is not None:
            settings[ATTR_RGB_COLOR] = color
        started = perf_counter()
        self.standard_counts["attempted"] += 1
        try:
            await self.hass.services.async_call("light", "turn_on", settings, blocking=True)
        except Exception as error:
            self.standard_counts["failed"] += 1
            for entity in entities:
                record_lamp(self.standard_lamps, entity)
                self._retry_later(entity, "update", error)
            return
        finally:
            duration = (perf_counter() - started) * 1000
            self.standard_samples_ms.append(duration)
            LOGGER.debug("Light dispatch %s took %.0f ms", entities, duration)
        self.standard_counts["completed"] += 1
        completed = perf_counter()
        self.standard_completed_at.append(completed)
        for entity in entities:
            record_lamp(self.standard_lamps, entity, completed)
            self.retry_at.pop(entity, None)
            prior_color, prior_brightness = last_updates.get(entity, (None, None))
            last_updates[entity] = (
                color if color is not None else prior_color,
                brightness if brightness is not None else prior_brightness,
            )

    async def read_frame(self, check_power, powered):
        try:
            if check_power:
                power = await self.tv.getReq("ambilight/power")
                powered = bool(power and power.get("power") == "On")
            if powered and not self.stop_event.is_set():
                return await self.tv.getAmbilightMeasured(), powered
        except (GeneralFailure, httpx.HTTPError, OSError, ValueError) as error:
            LOGGER.debug("TV Ambilight feed unavailable: %s", error)
            powered = False
        return None, powered

    async def poll_tv(self, latest):
        """Publish only the latest TV sample; network reads never block dispatch."""
        loop = asyncio.get_running_loop()
        next_check = 0
        powered = False
        while not self.stop_event.is_set():
            if not self.enabled or self.preview_started is not None:
                next_check = 0
                self.poll_wake.clear()
                if not self.stop_event.is_set() and (not self.enabled or self.preview_started is not None):
                    try:
                        await asyncio.wait_for(self.poll_wake.wait(), 0.25)
                    except TimeoutError:
                        pass
                continue
            started = loop.time()
            check_power = started >= next_check
            if check_power:
                next_check = started + POWER_CHECK_INTERVAL
            try:
                frame, powered = await self.read_frame(check_power, powered)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                LOGGER.warning("Unexpected error reading TV Ambilight feed: %s", error)
                frame, powered = None, False
                next_check = loop.time() + RETRY_DELAY
            if frame is not None or powered != latest[1]:
                latest[:] = frame, powered, perf_counter()
                self.wake_event.set()
            interval = 1 / max(1, self.entry.options.get(UPDATE_RATE, DEFAULT_UPDATE_RATE))
            delay = max(0, started + interval - loop.time()) if powered else max(0, next_check - loop.time())
            self.poll_wake.clear()
            if not self.stop_event.is_set() and self.enabled and self.preview_started is None and delay > 0:
                try:
                    await asyncio.wait_for(self.poll_wake.wait(), delay)
                except TimeoutError:
                    pass

    async def run(self):
        loop = asyncio.get_running_loop()
        latest = [None, False, None]
        previous_tv_stamp = None
        last_frame = None
        last_updates = {}
        filters = {}
        powered = False
        in_flight = {}
        previous_preview = None
        preview_sample_at = 0
        restored_on_exit = False
        session_started = loop.time()
        active_mode = self.entry.options.get(TRANSPORT, "standard")
        self.radio = RadioScheduler()
        self.standard_counts.clear()
        self.standard_samples_ms.clear()
        self.standard_completed_at.clear()
        self.standard_lamps.clear()
        self.sampled_at.clear()
        self.metrics_started = perf_counter()
        self.owned_on.clear()
        self.manual_off.clear()
        self.direct_failures.clear()
        self.transport_status.clear()
        self.cluster_cache.clear()
        self._observed_sample = None
        reader = asyncio.create_task(self.poll_tv(latest))
        try:
            while not self.stop_event.is_set():
                if reader.done():
                    reader.result()
                self.wake_event.clear()
                started = loop.time()
                preview = self.preview_started
                if preview is not None and started - preview >= self.preview_duration:
                    self.preview_started = preview = None
                    async_dispatcher_send(self.hass, self.signal)
                if preview is None and not self.enabled:
                    # Complete restoration before accepting another standalone session.
                    if in_flight:
                        await asyncio.gather(*in_flight, return_exceptions=True)
                        in_flight.clear()
                    await self.restore(force=True)
                    if self.preview_started is None and not self.enabled:
                        restored_on_exit = True
                        return
                    continue
                if preview != previous_preview:
                    filters.clear()
                    previous_preview = preview
                    preview_sample_at = 0

                interval = 1 / self.entry.options.get(UPDATE_RATE, DEFAULT_UPDATE_RATE)
                freshness = max(0.3, 1.5 * interval)
                if preview is not None:
                    if started < preview_sample_at:
                        try:
                            await asyncio.wait_for(self.wake_event.wait(), preview_sample_at - started)
                        except TimeoutError:
                            pass
                        continue
                    preview_sample_at = started + interval
                    elapsed = started - preview
                    frame = (
                        transport_frame(elapsed, self.workload_frequency)
                        if self.diagnostic_preview else preview_frame(elapsed)
                    )
                    sampled_at = perf_counter()
                else:
                    frame, powered, sampled_at = latest
                    if sampled_at == previous_tv_stamp or (
                        sampled_at is not None and perf_counter() - sampled_at > freshness
                    ):
                        frame = None
                    previous_tv_stamp = sampled_at

                now = loop.time()
                seen_options = self.options_version
                options = self.entry.options
                mode = options.get(TRANSPORT, "standard")
                if mode != active_mode:
                    if in_flight:
                        await asyncio.gather(*in_flight, return_exceptions=True)
                        in_flight.clear()
                    active_mode = mode
                    last_updates.clear()
                    self.transport_status.clear()
                    self.cluster_cache.clear()
                    self._observed_sample = None
                    self.radio = RadioScheduler()
                    self.standard_counts.clear()
                    self.standard_samples_ms.clear()
                    self.standard_completed_at.clear()
                    self.standard_lamps.clear()
                    self.sampled_at.clear()
                    self.metrics_started = perf_counter()
                    continue
                preset = options.get(PRESET)
                color_response = options.get(COLOR_SMOOTHING, EFFECT_DEFAULTS[COLOR_SMOOTHING])
                spatial_mix = current_effect(options, SPATIAL_MIX) / 100
                drift = current_effect(options, SPATIAL_DRIFT) / 100
                origin = preview if preview is not None else session_started
                sweep = sin(tau * (now - origin) / SPATIAL_DRIFT_PERIOD) if drift else 0
                layout = options.get(LAYOUT, {})
                included = {
                    entity for entity in options[LIGHTS]
                    if layout.get(entity, {}).get("included", True)
                }
                zones = frame_zones(frame)
                averages = frame_averages(frame, zones=zones)
                commands = {}
                xy_commands = {}
                for entity in sorted(included):
                    placement = layout.get(entity, {})
                    source = placement.get("source", "default")
                    if source == "default":
                        source = options.get(SOURCE, "average")
                    position = None
                    if source == "spatial" and "x" in placement and "y" in placement:
                        position = (placement["x"], placement["y"])
                    mapping = (source, position)
                    if entity not in filters or filters[entity][0] != mapping:
                        filters[entity] = (mapping, LightFilter())
                    sampled_position = position
                    if position is not None and drift:
                        x, y = position
                        sampled_position = (x + (sweep - x) * drift, y)
                    signal = mapped_signal(
                        averages, source, sampled_position, spatial_mix=spatial_mix, zones=zones
                    )
                    if signal is not None:
                        flt = filters[entity][1]
                        commands[entity] = flt.update(
                            signal, now,
                            options.get(MIN_BRIGHTNESS, DEFAULT_MIN_BRIGHTNESS),
                            options.get(MAX_BRIGHTNESS, DEFAULT_MAX_BRIGHTNESS),
                            options.get(SMOOTHING, DEFAULT_SMOOTHING),
                            white_temperature(options),
                            options.get(FLASH_RISE, DEFAULT_FLASH_RISE),
                            color_response_ms=color_response,
                            color_strength=options.get(COLOR_STRENGTH, EFFECT_DEFAULTS[COLOR_STRENGTH]),
                            warm_neutrals=preset == CHILL_PRESET,
                        )
                        if commands[entity][0] is not None and flt.xy is not None:
                            xy_commands[entity] = flt.xy
                if commands:
                    last_frame = now
                    self.sampled_at.append(perf_counter())
                elif last_frame is not None and now - last_frame >= 3:
                    included = set()
                    filters.clear()

                if not self.stop_event.is_set():
                    await self.send_update(
                        commands, included, last_updates, in_flight, sampled_at, xy_commands=xy_commands
                    )

                source_active = bool(commands)
                if source_active != self.source_active and (source_active or not included or not powered):
                    self.source_active = source_active
                    async_dispatcher_send(self.hass, self.signal)

                deadline = preview_sample_at if preview is not None else started + interval
                if commands and preview is None and mode != "standard":
                    deadline = loop.time() + max(0, freshness - (perf_counter() - sampled_at))
                if preview is None and not powered and not self.originals and not in_flight:
                    deadline = started + POWER_CHECK_INTERVAL
                if commands and options.get(TRANSPORT, "standard") != "standard":
                    while not self.stop_event.is_set():
                        tick = loop.time()
                        if (tick >= deadline or self.preview_started != preview
                                or (preview is None and (not self.enabled or latest[2] != sampled_at))
                                or self.options_version != seen_options
                                or self.entry.options.get(TRANSPORT, "standard") != active_mode):
                            break
                        if self.radio.has_slot(options) and self.radio.ready_at <= tick:
                            await self.send_update(
                                commands, included, last_updates, in_flight, sampled_at, xy_commands=xy_commands
                            )
                        wake_at = deadline
                        if self.radio.has_slot(options) and self.radio.ready_at > tick:
                            wake_at = min(wake_at, self.radio.ready_at)
                        elif not self.radio.active:
                            # A held target can become eligible when its channel cap clears.
                            wake_at = min(wake_at, tick + 0.025)
                        self.wake_event.clear()
                        try:
                            await asyncio.wait_for(self.wake_event.wait(), max(0, wake_at - loop.time()))
                        except TimeoutError:
                            pass
                if preview is None and latest[2] != sampled_at:
                    continue
                delay = max(0, deadline - loop.time())
                try:
                    await asyncio.wait_for(self.wake_event.wait(), delay)
                except TimeoutError:
                    pass
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            self.source_active = False
            async_dispatcher_send(self.hass, self.signal)
            try:
                if in_flight:
                    await asyncio.gather(*in_flight, return_exceptions=True)
            finally:
                if not restored_on_exit:
                    await self.restore(force=True)
