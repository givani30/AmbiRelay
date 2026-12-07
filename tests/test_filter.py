"""Regression checks for Ambilight signal extraction, spatial mapping, and CIE xy filtering."""

import math
import unittest

from tests._ha_stubs import install_stubs

install_stubs()

from custom_components.ambilight_room_sync.filter import (
    LightFilter,
    frame_averages,
    frame_zones,
    mapped_signal,
    summarize,
)


def _pixel(rgb):
    return {"r": rgb[0], "g": rgb[1], "b": rgb[2]}


class FilterTests(unittest.TestCase):
    def test_frame_zones_sorts_numerically_and_rejects_booleans(self):
        frame = {
            "layer1": {
                "top": {
                    "10": _pixel((0, 0, 255)),
                    "2": _pixel((0, 255, 0)),
                    "0": _pixel((255, 0, 0)),
                    "bad_bool": {"r": True, "g": 0, "b": 0},
                    "bad_range": {"r": 256, "g": 0, "b": 0},
                }
            }
        }
        zones = frame_zones(frame)
        self.assertEqual(zones["top"], [(255, 0, 0), (0, 255, 0), (0, 0, 255)])

    def test_saturation_weighting_preserves_vivid_color_and_neutral_white(self):
        # Mix vivid red with muted dark-gray background pixels.
        pixels = [(240, 20, 20), (100, 100, 100), (100, 100, 100), (100, 100, 100)]
        r, g, b, _ = summarize(pixels)
        self.assertGreater(r, g * 1.4)
        self.assertGreater(r, b * 1.4)

        wr, wg, wb, _ = summarize([(200, 200, 200), (180, 180, 180)])
        self.assertAlmostEqual(wr, wg, places=5)
        self.assertAlmostEqual(wg, wb, places=5)

    def test_letterbox_black_bars_credits_and_all_black_behavior(self):
        # 50% active bright cyan + 50% black letterbox bars stays meaningfully above unboosted baseline.
        letterboxed = [(0, 220, 220)] * 4 + [(0, 0, 0)] * 4
        _, _, _, letterbox_intensity = summarize(letterboxed)
        self.assertGreater(letterbox_intensity, 0.22)

        # Sparse credits (~5% lit) stay dim.
        credits_pixels = [(200, 200, 200)] + [(0, 0, 0)] * 19
        _, _, _, credits_intensity = summarize(credits_pixels)
        self.assertLess(credits_intensity, 0.25)
        self.assertGreater(letterbox_intensity, credits_intensity * 3)

        # All-black frame drops intensity to 0, driving LightFilter to min_brightness.
        _, _, _, black_intensity = summarize([(0, 0, 0)] * 6)
        self.assertEqual(black_intensity, 0.0)

        flt = LightFilter()
        flt.update(((255, 0, 0), 0.8), 0.0, 5, 50, 0, warm_neutrals=False)
        color_off, bri_off = flt.update((None, 0.0), 1.0, 5, 50, 0, warm_neutrals=False)
        self.assertIsNone(color_off)
        self.assertEqual(bri_off, round(255 * 5 / 100))

        flt_warm = LightFilter()
        flt_warm.update(((255, 0, 0), 0.8), 0.0, 5, 50, 0, white_temperature=3500, warm_neutrals=True)
        warm_color, warm_bri = flt_warm.update(
            (None, 0.0), 1.0, 5, 50, 0, white_temperature=3500, color_response_ms=0, warm_neutrals=True
        )
        self.assertIsNotNone(warm_color)
        self.assertGreater(warm_color[0], warm_color[2])
        self.assertEqual(warm_bri, round(255 * 5 / 100))

    def test_perceptual_luma_makes_blue_dimmer_than_white(self):
        _, _, _, blue_intensity = summarize([(0, 0, 220)])
        _, _, _, white_intensity = summarize([(220, 220, 220)])
        self.assertLess(blue_intensity, white_intensity * 0.65)

    def test_per_zone_spatial_sampling_and_four_sided_support(self):
        # Top edge split red on left -> blue on right.
        frame_3 = {
            "layer1": {
                "left": {"0": _pixel((255, 0, 0))},
                "top": {
                    "0": _pixel((255, 0, 0)),
                    "1": _pixel((255, 0, 0)),
                    "2": _pixel((0, 0, 255)),
                    "3": _pixel((0, 0, 255)),
                },
                "right": {"0": _pixel((0, 0, 255))},
            }
        }
        zones_3 = frame_zones(frame_3)
        avg_3 = frame_averages(frame_3, zones=zones_3)
        left_color, _ = mapped_signal(avg_3, "spatial", (-0.6, 0.0), spatial_mix=1.0, zones=zones_3)
        right_color, _ = mapped_signal(avg_3, "spatial", (0.6, 0.0), spatial_mix=1.0, zones=zones_3)
        self.assertGreater(left_color[0], left_color[2])
        self.assertGreater(right_color[2], right_color[0])

        # 4-sided TV with bright green bottom edge influences center lamp when present.
        frame_4 = {
            "layer1": {
                **frame_3["layer1"],
                "bottom": {str(i): _pixel((0, 255, 0)) for i in range(4)},
            }
        }
        zones_4 = frame_zones(frame_4)
        avg_4 = frame_averages(frame_4, zones=zones_4)
        center_color, _ = mapped_signal(avg_4, "spatial", (0.0, 0.0), spatial_mix=1.0, zones=zones_4)
        self.assertGreater(center_color[1], 100)

    def test_cie_xy_temporal_smoothing_stays_peak_normalized_without_dip(self):
        flt = LightFilter()
        red_rgb, _ = flt.update(((255, 0, 0), 1.0), 0.0, 10, 80, 200, color_response_ms=200)
        self.assertEqual(max(red_rgb), 255)
        start_xy = flt.xy

        mid_rgb, _ = flt.update(((0, 0, 255), 1.0), 0.1, 10, 80, 200, color_response_ms=200)
        mid_xy = flt.xy
        self.assertEqual(max(mid_rgb), 255)
        # No (128, 0, 128) magnitude dip; peak channel remains 255.
        self.assertLess(mid_xy[0], start_xy[0])
        self.assertLess(mid_xy[1], start_xy[1])

        end_rgb, _ = flt.update(((0, 0, 255), 1.0), 1.5, 10, 80, 200, color_response_ms=200)
        self.assertEqual(max(end_rgb), 255)
        self.assertGreater(end_rgb[2], 240)
        self.assertLess(flt.xy[0], mid_xy[0])
        self.assertLess(flt.xy[1], mid_xy[1])

    def test_midtone_compression_calms_midgray_while_preserving_peak(self):
        _, _, _, mid_intensity = summarize([(128, 128, 128)])
        _, _, _, peak_intensity = summarize([(255, 255, 255)])
        self.assertLess(mid_intensity, 0.35)
        self.assertAlmostEqual(peak_intensity, 1.0, places=6)

    def test_gradual_second_order_onset_and_zero_response_snap(self):
        flt = LightFilter()
        flt.update(((255, 0, 0), 0.0), 0.0, 0, 100, 350, flash_rise_ms=350, color_response_ms=350)
        start_x = flt.xy[0]

        # First 125 ms frame moves immediately (> 0) but less abruptly than 1st-order exp (-expm1(-125/350)).
        flt.update(((0, 0, 255), 1.0), 0.125, 0, 100, 350, flash_rise_ms=350, color_response_ms=350)
        first_order_step = 1 - math.exp(-0.125 / 0.350)
        self.assertGreater(flt.intensity, 0.0)
        self.assertLess(flt.intensity, first_order_step)

        target_x = 0.136
        color_progress = (start_x - flt.xy[0]) / (start_x - target_x)
        self.assertGreater(color_progress, 0.0)
        self.assertLess(color_progress, first_order_step)

        # Continues monotonically without overshoot.
        prev_intensity = flt.intensity
        prev_x = flt.xy[0]
        for step in range(2, 16):
            flt.update(((0, 0, 255), 1.0), 0.125 * step, 0, 100, 350, flash_rise_ms=350, color_response_ms=350)
            self.assertGreaterEqual(flt.intensity, prev_intensity)
            self.assertLessEqual(flt.intensity, 1.0)
            self.assertLessEqual(flt.xy[0], prev_x)
            self.assertGreaterEqual(flt.xy[0], target_x - 1e-6)
            prev_intensity = flt.intensity
            prev_x = flt.xy[0]

        # Zero response still snaps immediately.
        rgb, bri = flt.update(((0, 255, 0), 0.25), 5.0, 0, 100, 0, flash_rise_ms=0, color_response_ms=0)
        self.assertAlmostEqual(flt.intensity, 0.25, places=6)
        self.assertEqual(bri, round(255 * 0.25))
        self.assertGreater(rgb[1], 245)
