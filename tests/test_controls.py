"""Regression checks for service validation, serialized options, and frame generators."""

from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests._ha_stubs import install_stubs

install_stubs()

import voluptuous as vol

from custom_components.ambilight_room_sync.const import (
    DOMAIN, LAYOUT, LIGHTS, PRESET, PRESETS, PRESET_WHITE, SMOOTHING,
)
from custom_components.ambilight_room_sync.controls import (
    preview_frame, register_controls, transport_frame, whole_seconds,
)
from custom_components.ambilight_room_sync.sync import RoomSync


class ControlsTests(unittest.IsolatedAsyncioTestCase):
    def test_whole_seconds_validation(self):
        self.assertEqual(whole_seconds(5), 5)
        self.assertEqual(whole_seconds(5.0), 5)
        for bad in (5.9, True, False, "5", None):
            with self.assertRaises(vol.Invalid):
                whole_seconds(bad)

    def test_synthetic_frames_have_valid_rgb_channels(self):
        for frame in (preview_frame(1.5), transport_frame(0.75, 0.4)):
            layer = frame["layer1"]
            self.assertEqual(set(layer), {"left", "top", "right"})
            for zones in layer.values():
                for pixel in zones.values():
                    for ch in ("r", "g", "b"):
                        self.assertIsInstance(pixel[ch], int)
                        self.assertTrue(0 <= pixel[ch] <= 255)

    async def test_service_mutations_serialize_and_bump_options_version(self):
        services = {}
        entry = SimpleNamespace(
            entry_id="test",
            options={LIGHTS: ["light.a"], SMOOTHING: 300, PRESET_WHITE: 3500},
        )

        def update_entry(target, options):
            target.options = options

        def register(domain, name, handler, schema=None, supports_response=None):
            services[name] = (handler, schema)

        hass = SimpleNamespace(
            config_entries=SimpleNamespace(async_update_entry=update_entry),
            services=SimpleNamespace(async_register=register, async_remove=lambda d, n: None),
        )
        entry.async_on_unload = lambda fn: None
        runtime = RoomSync(hass, entry, SimpleNamespace())
        with patch("custom_components.ambilight_room_sync.sync.async_dispatcher_send"):
            register_controls(hass, entry, runtime)

            _, workload_schema = services["start_transport_workload"]
            self.assertEqual(workload_schema({"seconds": 10.0})["seconds"], 10)
            with self.assertRaises(vol.Invalid):
                workload_schema({"seconds": 10.5})

            await services["save_preset"][0](SimpleNamespace(service="save_preset", data={PRESET: "movie"}))
            self.assertEqual(entry.options[PRESETS]["movie"][SMOOTHING], 300)
            self.assertEqual(runtime.options_version, 1)

            await services["use_shared_white"][0](SimpleNamespace(service="use_shared_white", data={}))
            self.assertIsNone(entry.options[PRESET_WHITE])
            self.assertEqual(runtime.options_version, 2)

            await services["set_light_layout"][0](
                SimpleNamespace(service="set_light_layout", data={"entity_id": "light.a", "x": -0.5, "y": 0.2})
            )
            self.assertEqual(entry.options[LAYOUT]["light.a"], {"x": -0.5, "y": 0.2})
            self.assertEqual(runtime.options_version, 3)
