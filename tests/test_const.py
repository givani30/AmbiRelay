"""Regression checks for configuration defaults, presets, and brightness limits."""

import unittest

from tests._ha_stubs import install_stubs

install_stubs()

from custom_components.ambilight_room_sync.const import (
    BRIGHTNESS,
    CHILL_PRESET,
    EFFECT_DEFAULTS,
    INTENSITY,
    LEGACY_CHILL_DEFAULTS,
    MAX_BRIGHTNESS,
    MIN_BRIGHTNESS,
    NEUTRAL_WHITE,
    PRESET,
    PRESETS,
    PRESET_WHITE,
    SPATIAL_DRIFT,
    WHITE_TEMPERATURE,
    brightness_controls,
    brightness_limits,
    current_effect,
    effective_presets,
    white_temperature,
)


class ConstTests(unittest.TestCase):
    def test_current_effect_uses_preset_drift_default(self):
        self.assertEqual(current_effect({}, SPATIAL_DRIFT), 0)
        self.assertEqual(current_effect({PRESET: CHILL_PRESET}, SPATIAL_DRIFT), 30)
        self.assertEqual(current_effect({PRESET: CHILL_PRESET, SPATIAL_DRIFT: 12}, SPATIAL_DRIFT), 12)

    def test_white_temperature_prefers_preset_override(self):
        self.assertEqual(white_temperature({}), NEUTRAL_WHITE)
        self.assertEqual(white_temperature({WHITE_TEMPERATURE: 4000}), 4000)
        self.assertEqual(white_temperature({WHITE_TEMPERATURE: 4000, PRESET_WHITE: 3200}), 3200)

    def test_effective_presets_drops_legacy_chill_defaults(self):
        presets = effective_presets({PRESETS: {CHILL_PRESET: dict(LEGACY_CHILL_DEFAULTS)}})
        self.assertEqual(presets[CHILL_PRESET][MIN_BRIGHTNESS], 42)
        self.assertEqual(presets[CHILL_PRESET][MAX_BRIGHTNESS], 68)
        self.assertEqual(set(presets["movie"]), set(EFFECT_DEFAULTS))

        custom_chill = effective_presets({PRESETS: {CHILL_PRESET: {MIN_BRIGHTNESS: 30}}})
        self.assertEqual(custom_chill[CHILL_PRESET][MIN_BRIGHTNESS], 30)

    def test_brightness_controls_round_trip(self):
        controls = brightness_controls({MIN_BRIGHTNESS: 10, MAX_BRIGHTNESS: 50})
        self.assertEqual(controls, {BRIGHTNESS: 30.0, INTENSITY: 40})
        self.assertEqual(brightness_limits(**controls), {MIN_BRIGHTNESS: 10.0, MAX_BRIGHTNESS: 50.0})
