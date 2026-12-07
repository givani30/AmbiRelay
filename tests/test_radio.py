"""Regression checks for direct command admission and completion."""

import unittest
from unittest.mock import AsyncMock, Mock

from tests._ha_stubs import install_stubs

install_stubs()

from homeassistant.util.color import color_RGB_to_xy

from custom_components.ambilight_room_sync.const import (
    COLOR_RATE, COMMAND_BUDGET, LEVEL_RATE, NATIVE_TRANSITION, REFRESH_INTERVAL,
)
from custom_components.ambilight_room_sync.radio import RadioScheduler


class RadioTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scheduler = RadioScheduler()
        self.level = Mock(move_to_level=AsyncMock())
        self.color = Mock(move_to_color=AsyncMock())
        self.candidates = {"lamp": ((255, 0, 0), 40, (self.level, self.color))}

    def choose(self, now, mode="zha_fast"):
        return self.scheduler.choose(self.candidates, {}, mode, now, 3, (20, 80))

    async def dispatch(self, operation, now, mode="zha_fast"):
        self.scheduler.admit(now, {}, operation)
        await self.scheduler.send(operation, mode, {}, now)

    async def test_independent_channels_and_budget(self):
        operation = self.choose(1)
        self.assertEqual(operation[2], "level")
        self.scheduler.admit(1, {}, operation)
        self.assertIsNone(self.choose(2))
        await self.scheduler.send(operation, "zha_fast", {}, 1)
        self.assertIsNone(self.choose(1.02))
        await self.dispatch(self.choose(1.05), 1.05)
        self.level.move_to_level.assert_awaited_once_with(
            level=40, transition_time=0, expect_reply=False,
            disable_default_response=True, ask_for_ack=True, retries=0,
        )
        x, y = color_RGB_to_xy(255, 0, 0)
        self.color.move_to_color.assert_awaited_once_with(
            color_x=int(x * 65535), color_y=int(y * 65535), transition_time=0,
            expect_reply=False, disable_default_response=True, ask_for_ack=True, retries=0,
        )
        self.assertIsNone(self.choose(2.5))

    async def test_streaming_repairs_held_target(self):
        for now in (1, 1.05):
            await self.dispatch(self.choose(now, "zha_streaming"), now, "zha_streaming")
        self.assertIsNone(self.choose(1.9, "zha_streaming"))
        await self.dispatch(self.choose(2.01, "zha_streaming"), 2.01, "zha_streaming")
        self.assertEqual(self.scheduler.counts["refreshes"], 1)
        self.assertFalse(self.level.move_to_level.await_args.kwargs["ask_for_ack"])

    async def test_failure_leaves_channel_eligible_for_latest_target(self):
        self.level.move_to_level.side_effect = ValueError("delivery failure")
        with self.assertRaises(ValueError):
            await self.dispatch(self.choose(1), 1)
        self.candidates["lamp"] = (None, 48, (self.level, self.color))
        self.assertEqual(self.choose(1.1)[2:4], ("level", 48))
        self.assertEqual(self.scheduler.counts["failed"], 1)
        self.assertFalse(self.scheduler.active)

    async def test_older_lamp_gets_next_slot(self):
        self.candidates = dict.fromkeys(("lamp", "other"), self.candidates["lamp"])
        for now, expected in (
            (1.0, ("lamp", "level")),
            (1.05, ("other", "level")),
            (1.1, ("lamp", "xy")),
            (1.15, ("other", "xy")),
        ):
            operation = self.choose(now)
            self.assertEqual(operation[1:3], expected)
            await self.dispatch(operation, now)

    async def test_cie_uv_deadband_and_direct_xy_input(self):
        self.candidates = {"lamp": ((0.701, 0.299), 40, (self.level, self.color))}
        await self.dispatch(self.choose(1.0), 1.0)
        await self.dispatch(self.choose(1.05), 1.05)
        self.color.move_to_color.assert_awaited_once()
        # Tiny chromaticity step well below XY_DEADBAND_UV (0.009) is suppressed.
        self.candidates["lamp"] = ((0.7015, 0.2992), 40, (self.level, self.color))
        self.assertIsNone(self.choose(2.0))
        # Large shift passes deadband.
        self.candidates["lamp"] = ((0.323, 0.329), 40, (self.level, self.color))
        operation = self.choose(2.0)
        self.assertEqual(operation[1:3], ("lamp", "xy"))
        self.assertEqual(operation[3], (0.323, 0.329))

    async def test_native_transition_uses_rounding(self):
        options = {NATIVE_TRANSITION: 150}
        operation = self.scheduler.choose(self.candidates, options, "zha_fast", 1.0, 3, (20, 80))
        self.scheduler.admit(1.0, options, operation)
        await self.scheduler.send(operation, "zha_fast", options, 1.0)
        self.assertEqual(self.level.move_to_level.await_args.kwargs["transition_time"], 2)

    async def test_real_change_preempts_overdue_streaming_refresh(self):
        self.candidates = {
            "held": ((255, 0, 0), 40, (self.level, self.color)),
            "active": ((0, 0, 255), 40, (self.level, self.color)),
        }
        await self.dispatch((0, "held", "level", 40, self.level, False), 1.0, "zha_streaming")
        await self.dispatch((0, "held", "xy", (255, 0, 0), self.color, False), 1.05, "zha_streaming")
        await self.dispatch((0, "active", "level", 40, self.level, False), 2.0, "zha_streaming")
        await self.dispatch((0, "active", "xy", (0, 0, 255), self.color, False), 2.05, "zha_streaming")
        self.candidates["active"] = ((0, 0, 255), 60, (self.level, self.color))
        # At 2.5s, "held" has an overdue refresh (age 1.5s >= 1.0s), while "active" has a fresh level change.
        operation = self.choose(2.5, "zha_streaming")
        self.assertEqual(operation[1:4], ("active", "level", 60))
        self.assertFalse(operation[5])

    def test_zero_or_invalid_rates_are_clamped(self):
        bad_options = {LEVEL_RATE: 0, COLOR_RATE: -5, COMMAND_BUDGET: 0, REFRESH_INTERVAL: 0}
        operation = self.scheduler.choose(self.candidates, bad_options, "zha_fast", 1.0, 3, (20, 80))
        self.assertIsNotNone(operation)
        self.scheduler.admit(1.0, bad_options, operation)
        self.assertEqual(self.scheduler.ready_at, 2.0)
