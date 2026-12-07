"""Verify service payloads and transport-specific restoration."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tests._ha_stubs import install_stubs

install_stubs()

import httpx
from haphilipsjs import GeneralFailure
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError

from custom_components.ambilight_room_sync.const import INCLUDE_OFF, LIGHTS, TRANSPORT
from custom_components.ambilight_room_sync.fast import benchmark
from custom_components.ambilight_room_sync.sync import RoomSync


class SyncTransportTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.entity = "light.test"
        self.original = State(self.entity, "on", {
            "brightness": 43, "xy_color": (0.25, 0.3), "color_mode": "xy",
            "supported_color_modes": ["xy"],
        })
        self.service = AsyncMock()
        hass = SimpleNamespace(
            states=Mock(get=Mock(return_value=self.original)),
            services=SimpleNamespace(async_call=self.service),
        )
        self.runtime = RoomSync(
            hass, SimpleNamespace(entry_id="test", options={INCLUDE_OFF: False}), Mock()
        )

    async def test_standard_changes_only_the_changed_attribute(self):
        last = {self.entity: ((0, 0, 255), 43)}
        active = {}
        await self.runtime.send_update(
            {self.entity: ((255, 0, 0), 43)}, {self.entity}, last, active
        )
        await asyncio.gather(*active)
        payload = self.service.await_args.args[2]
        self.assertEqual(payload["rgb_color"], (255, 0, 0))
        self.assertNotIn("brightness", payload)
        self.assertEqual(last[self.entity], ((255, 0, 0), 43))

    async def test_restore_writes_explicitly_when_ha_cache_matches(self):
        self.runtime.originals[self.entity] = self.original
        self.runtime.direct_lights.add(self.entity)
        await self.runtime.restore_light(self.entity)
        self.service.assert_awaited_once_with(
            "light", "turn_on",
            {"entity_id": self.entity, "brightness": 43, "xy_color": (0.25, 0.3), "transition": 0.4},
            blocking=True,
        )
        self.assertFalse(self.runtime.originals)
        self.assertFalse(self.runtime.direct_lights)

    async def test_manual_off_does_not_reenable_light_on_restore(self):
        self.runtime.originals[self.entity] = self.original
        self.runtime.direct_lights.add(self.entity)
        self.runtime.hass.states.get.return_value = State(self.entity, "off")
        await self.runtime.restore_light(self.entity)
        self.service.assert_not_awaited()
        self.assertFalse(self.runtime.originals)

    async def test_unsupported_direct_light_uses_standard_with_reason(self):
        self.runtime.entry.options[TRANSPORT] = "zha_fast"
        active = {}
        with patch(
            "custom_components.ambilight_room_sync.sync.resolve_clusters",
            side_effect=ImportError("ZHA unavailable"),
        ):
            await self.runtime.send_update(
                {self.entity: ((255, 0, 0), 45)}, {self.entity}, {}, active
            )
        await asyncio.gather(*active)
        self.service.assert_awaited_once()
        self.assertEqual(self.runtime.transport_status[self.entity], {
            "mode": "standard", "reason": "ZHA unavailable",
        })

    async def test_initial_power_on_preserves_off_snapshot(self):
        off = State(self.entity, "off", {"supported_color_modes": ["xy"]})
        self.runtime.hass.states.get.return_value = off
        self.runtime.entry.options.update({TRANSPORT: "zha_fast", INCLUDE_OFF: True})
        active = {}
        await self.runtime.send_update(
            {self.entity: ((255, 0, 0), 45)}, {self.entity}, {}, active
        )
        await asyncio.gather(*active)
        self.assertIs(self.runtime.originals[self.entity], off)
        self.assertEqual(self.runtime.transport_status[self.entity], {
            "mode": "standard", "reason": "Power-on uses Standard",
        })
        self.assertEqual(self.service.await_args.args[2]["brightness"], 45)
        self.assertEqual(self.service.await_args.args[2]["rgb_color"], (255, 0, 0))

    async def test_stop_drains_inflight_write_before_restore(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def hold_write(**kwargs):
            entered.set()
            await release.wait()

        level = SimpleNamespace(move_to_level=hold_write)
        self.runtime.entry.options.update({TRANSPORT: "zha_fast", LIGHTS: [self.entity]})
        self.runtime.preview_started = asyncio.get_running_loop().time()
        self.runtime.diagnostic_preview = True
        with (
            patch("custom_components.ambilight_room_sync.sync.resolve_clusters", return_value=(level, Mock())),
            patch("custom_components.ambilight_room_sync.sync.async_dispatcher_send"),
        ):
            self.runtime.task = asyncio.create_task(self.runtime.run())
            try:
                await asyncio.wait_for(entered.wait(), 1)
                stopping = asyncio.create_task(self.runtime.stop())
                await asyncio.sleep(0)
                self.service.assert_not_awaited()
                self.assertFalse(stopping.done())
            finally:
                release.set()
                await self.runtime.stop()
        await stopping
        self.service.assert_awaited_once()

    async def test_isolated_direct_failure_preserves_next_admission(self):
        operation = (0, self.entity, "level", 42, Mock(), False)
        with patch.object(self.runtime.radio, "send", new=AsyncMock(side_effect=ValueError("NCP failure"))):
            await self.runtime.send_direct(operation, "zha_fast", {}, 1)
            self.assertTrue(self.runtime._ready(self.entity))
            self.assertEqual(self.runtime.direct_failures[self.entity], 1)

    async def test_read_frame_survives_transient_http_and_json_errors(self):
        self.runtime.tv.getReq = AsyncMock(side_effect=httpx.ConnectTimeout("timeout"))
        frame, powered = await self.runtime.read_frame(True, True)
        self.assertIsNone(frame)
        self.assertFalse(powered)

        self.runtime.tv.getReq = AsyncMock(return_value={"power": "On"})
        self.runtime.tv.getAmbilightMeasured = AsyncMock(side_effect=ValueError("bad json"))
        frame, powered = await self.runtime.read_frame(True, False)
        self.assertIsNone(frame)
        self.assertFalse(powered)

        self.runtime.tv.getReq = AsyncMock(side_effect=GeneralFailure())
        frame, powered = await self.runtime.read_frame(True, True)
        self.assertIsNone(frame)
        self.assertFalse(powered)

    async def test_unexpected_run_crash_clears_enabled_and_notifies(self):
        self.runtime.enabled = True
        with patch("custom_components.ambilight_room_sync.sync.async_dispatcher_send") as send:
            async def boom():
                raise RuntimeError("boom")

            task = asyncio.create_task(boom())
            self.runtime.task = task
            await asyncio.gather(task, return_exceptions=True)
            self.runtime._session_finished(task)
        self.assertFalse(self.runtime.enabled)
        send.assert_called_once()

    async def test_mutate_options_wakes_direct_loop_on_exclusion(self):
        def update_entry(entry, options):
            entry.options = options

        self.runtime.hass.config_entries = SimpleNamespace(async_update_entry=update_entry)
        self.runtime.entry.options = {
            INCLUDE_OFF: False,
            LIGHTS: [self.entity],
            TRANSPORT: "zha_fast",
        }
        self.runtime.hass.states.get.return_value = self.original
        level = SimpleNamespace(move_to_level=AsyncMock())
        color = SimpleNamespace(move_to_color=AsyncMock())
        self.runtime.preview_started = asyncio.get_running_loop().time()
        self.runtime.diagnostic_preview = True
        with (
            patch("custom_components.ambilight_room_sync.sync.resolve_clusters", return_value=(level, color)),
            patch("custom_components.ambilight_room_sync.sync.async_dispatcher_send"),
        ):
            self.runtime.task = asyncio.create_task(self.runtime.run())
            try:
                await asyncio.sleep(0.05)
                self.assertIn(self.entity, self.runtime.originals)
                await self.runtime.mutate_options(
                    lambda opts: {**opts, "layout": {self.entity: {"included": False}}}
                )
                for _ in range(20):
                    if self.entity not in self.runtime.originals:
                        break
                    await asyncio.sleep(0.02)
                self.assertNotIn(self.entity, self.runtime.originals)
            finally:
                await self.runtime.stop()

    async def test_close_aborts_and_awaits_active_benchmark_restoration(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_read(attrs, allow_cache=False):
            if "current_level" in attrs:
                return {"current_level": 50}, {}
            return {"current_x": 20000, "current_y": 20000}, {}

        async def slow_service(domain, service, data, blocking=True):
            if not entered.is_set():
                entered.set()
                await release.wait()

        self.runtime.hass.services.async_call = AsyncMock(side_effect=slow_service)
        self.runtime.tv.aclose = AsyncMock()
        level = SimpleNamespace(read_attributes=AsyncMock(side_effect=slow_read), move_to_level=AsyncMock())
        color = SimpleNamespace(read_attributes=AsyncMock(side_effect=slow_read), move_to_color=AsyncMock())
        with patch("custom_components.ambilight_room_sync.fast.resolve_clusters", return_value=(level, color)):
            bench = asyncio.create_task(benchmark(self.runtime, self.entity))
            await asyncio.wait_for(entered.wait(), 1)
            closing = asyncio.create_task(self.runtime.close())
            await asyncio.sleep(0)
            self.assertTrue(self.runtime.benchmark_stop.is_set())
            self.assertFalse(closing.done())
            release.set()
            await asyncio.wait_for(closing, 2)
            with self.assertRaises(HomeAssistantError):
                await bench
        self.assertIsNone(self.runtime.benchmark_task)
        self.runtime.tv.aclose.assert_awaited_once()

    async def test_benchmark_does_not_mask_trial_error_on_restore_failure(self):
        async def snap(attrs, allow_cache=False):
            if "current_level" in attrs:
                return {"current_level": 50}, {}
            return {"current_x": 20000, "current_y": 20000}, {}

        calls = 0

        def state_get(_entity):
            nonlocal calls
            calls += 1
            return self.original if calls <= 2 else State(self.entity, "off")

        self.runtime.hass.states.get.side_effect = state_get
        level = SimpleNamespace(read_attributes=AsyncMock(side_effect=snap), move_to_level=AsyncMock())
        color = SimpleNamespace(read_attributes=AsyncMock(side_effect=snap), move_to_color=AsyncMock())
        with patch("custom_components.ambilight_room_sync.fast.resolve_clusters", return_value=(level, color)):
            with self.assertRaisesRegex(HomeAssistantError, "switched off during the trial"):
                await benchmark(self.runtime, self.entity)
        self.assertIsNone(self.runtime.benchmark_task)

    async def test_cluster_cache_reuses_and_invalidates_on_gateway_change_or_failure(self):
        self.runtime.entry.options[TRANSPORT] = "zha_fast"
        gw1 = object()
        gw2 = object()
        clusters_a = (SimpleNamespace(move_to_level=AsyncMock()), SimpleNamespace(move_to_color=AsyncMock()))
        clusters_b = (SimpleNamespace(move_to_level=AsyncMock()), SimpleNamespace(move_to_color=AsyncMock()))
        with (
            patch("custom_components.ambilight_room_sync.sync.current_zha_gateway", side_effect=[gw1, gw1, gw2, gw2]),
            patch(
                "custom_components.ambilight_room_sync.sync.resolve_clusters",
                side_effect=[clusters_a, clusters_b, clusters_b],
            ) as resolve,
        ):
            active = {}
            await self.runtime.send_update({self.entity: ((255, 0, 0), 45)}, {self.entity}, {}, active, sampled_at=1.0)
            await asyncio.gather(*active)
            active.clear()
            await self.runtime.send_update({self.entity: ((0, 255, 0), 50)}, {self.entity}, {}, active, sampled_at=2.0)
            await asyncio.gather(*active)
            self.assertEqual(resolve.call_count, 1)

            # Gateway object change invalidates cached clusters.
            active.clear()
            await self.runtime.send_update({self.entity: ((0, 0, 255), 55)}, {self.entity}, {}, active, sampled_at=3.0)
            await asyncio.gather(*active)
            self.assertEqual(resolve.call_count, 2)

            # Direct send failure invalidates cached clusters immediately.
            with patch.object(self.runtime.radio, "send", new=AsyncMock(side_effect=ValueError("fail"))):
                await self.runtime.send_direct((0, self.entity, "level", 60, clusters_b[0], False), "zha_fast", {}, 4.0)
            self.assertNotIn(self.entity, self.runtime.cluster_cache)

    async def test_frame_one_observe_tracks_coalescing_without_double_counting(self):
        self.runtime.entry.options[TRANSPORT] = "zha_fast"
        entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_level(**kwargs):
            entered.set()
            await release.wait()

        level = SimpleNamespace(move_to_level=slow_level)
        color = SimpleNamespace(move_to_color=AsyncMock())
        with patch("custom_components.ambilight_room_sync.sync.resolve_clusters", return_value=(level, color)):
            active = {}
            # Frame 1 puts level in-flight and queues xy in pending.
            await self.runtime.send_update(
                {self.entity: ((255, 0, 0), 45)}, {self.entity}, {}, active,
                sampled_at=1.0, xy_commands={self.entity: (0.701, 0.299)},
            )
            await asyncio.wait_for(entered.wait(), 1)
            # Repeated inner-loop tick with same sampled_at must not double-count coalescing.
            await self.runtime.send_update(
                {self.entity: ((0, 255, 0), 55)}, {self.entity}, {}, active,
                sampled_at=1.0, xy_commands={self.entity: (0.172, 0.747)},
            )
            self.assertEqual(self.runtime.radio.counts["coalesced"], 0)
            # Frame 2 replaces pending xy target (1 coalesce) and queues pending level=55.
            await self.runtime.send_update(
                {self.entity: ((0, 255, 0), 55)}, {self.entity}, {}, active,
                sampled_at=2.0, xy_commands={self.entity: (0.172, 0.747)},
            )
            self.assertEqual(self.runtime.radio.counts["coalesced"], 1)
            # Frame 3 replaces both pending level=55 and pending xy target (+2 coalesces = 3).
            await self.runtime.send_update(
                {self.entity: ((0, 0, 255), 65)}, {self.entity}, {}, active,
                sampled_at=3.0, xy_commands={self.entity: (0.136, 0.04)},
            )
            self.assertEqual(self.runtime.radio.counts["coalesced"], 3)
            release.set()
            await asyncio.gather(*active)
