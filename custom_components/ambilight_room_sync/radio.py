"""Bounded admission and channel tracking for direct ZHA updates."""

from collections import Counter, deque
from math import ceil, hypot
from time import perf_counter

from homeassistant.util.color import color_RGB_to_xy

from .const import (
    COLOR_RATE, COMMAND_BUDGET, LEVEL_RATE, NATIVE_TRANSITION, RADIO_CONCURRENCY, RADIO_DEFAULTS,
    REFRESH_INTERVAL, XY_DEADBAND_UV,
)
from .fast import fast_write


def xy_to_uv(xy):
    """Convert CIE 1931 xy chromaticity to perceptual CIE 1976 UCS (u', v')."""
    x, y = xy
    denom = -2 * x + 12 * y + 3
    if denom <= 1e-6:
        return (0.0, 0.0)
    return (4 * x / denom, 9 * y / denom)


def _to_xy(value):
    if value is None:
        return None
    if len(value) == 2:
        return (float(value[0]), float(value[1]))
    return color_RGB_to_xy(*value)


def timing_summary(values):
    samples = sorted(values)
    return {
        "samples": len(samples),
        **{
            name: round(samples[ceil(len(samples) * fraction) - 1], 2)
            for name, fraction in (("p50", 0.50), ("p95", 0.95), ("p99", 0.99), ("max", 1))
            if samples
        },
    }


def recent_rate(timestamps, now, started, window=5):
    elapsed = min(window, now - started)
    if elapsed < 0.5:
        return 0
    return round(sum(stamp >= now - elapsed for stamp in timestamps) / elapsed, 1)


def record_lamp(metrics, entity, completed=None):
    lamp = metrics.setdefault(entity, {
        "completed": 0, "failed": 0, "intervals": deque(maxlen=128), "previous": None,
    })
    if completed is None:
        lamp["failed"] += 1
        return
    lamp["completed"] += 1
    if lamp["previous"] is not None:
        lamp["intervals"].append((completed - lamp["previous"]) * 1000)
    lamp["previous"] = completed


class RadioScheduler:
    """Admit bounded commands from the most recent source frame."""

    def __init__(self):
        self.ready_at = 0.0
        self.last = {}
        self.pending = {}
        self.submitted = {}
        self.repaired = set()
        self.counts = Counter()
        self.samples_ms = deque(maxlen=256)
        self.completed_at = {key: deque(maxlen=320) for key in ("level", "xy")}
        self.target_age_ms = deque(maxlen=256)
        self.admission_age_ms = deque(maxlen=256)
        self.lamp_metrics = {}
        self.active = 0
        self.peak_active = 0

    def has_slot(self, options):
        limit = int(options.get(RADIO_CONCURRENCY, RADIO_DEFAULTS[RADIO_CONCURRENCY]))
        return self.active < max(1, min(5, limit))

    def observe(self, commands):
        """Count changed channel targets replaced before admission."""
        for key in tuple(self.pending):
            if key[0] not in commands:
                del self.pending[key]
        for entity, (color, brightness) in commands.items():
            xy_value = _to_xy(color)
            norm_xy = (round(xy_value[0], 4), round(xy_value[1], 4)) if xy_value is not None else None
            for channel, value in (("level", max(1, min(254, brightness))), ("xy", norm_xy)):
                key = (entity, channel)
                previous = self.pending.get(key)
                if value is not None and previous is not None and value != previous:
                    self.counts["coalesced"] += 1
                operation = self.submitted.get(key)
                if operation is not None:
                    latest = operation[3]
                else:
                    latest = self.last.get(key, (0, None))[1]
                if channel == "xy" and latest is not None:
                    latest_xy = _to_xy(latest)
                    latest = (round(latest_xy[0], 4), round(latest_xy[1], 4))
                if value is None or value == latest:
                    self.pending.pop(key, None)
                else:
                    self.pending[key] = value

    def forget(self, entity):
        for channel in ("level", "xy"):
            self.last.pop((entity, channel), None)
            self.pending.pop((entity, channel), None)
            self.repaired.discard((entity, channel))

    def choose(self, candidates, options, mode, now, brightness_step, limits):
        if not self.has_slot(options) or now < self.ready_at:
            return None
        refresh = max(0.25, float(options.get(REFRESH_INTERVAL, RADIO_DEFAULTS[REFRESH_INTERVAL])))
        eligible = []
        for entity, (color, brightness, clusters) in candidates.items():
            native_level = max(1, min(254, brightness))
            xy_value = _to_xy(color)
            for channel, value, cluster, rate_key in (
                ("level", native_level, clusters[0], LEVEL_RATE),
                ("xy", xy_value, clusters[1], COLOR_RATE),
            ):
                if value is None:
                    continue
                sent_at, previous = self.last.get((entity, channel), (float("-inf"), None))
                age = now - sent_at
                rate = max(0.5, float(options.get(rate_key, RADIO_DEFAULTS[rate_key])))
                if age < 1 / rate:
                    continue
                if previous is None:
                    changed = True
                elif channel == "level":
                    changed = value != previous and (
                        brightness in limits or abs(value - previous) >= brightness_step
                    )
                else:
                    u1, v1 = xy_to_uv(value)
                    u2, v2 = xy_to_uv(previous)
                    changed = hypot(u1 - u2, v1 - v2) >= XY_DEADBAND_UV
                refresh_due = age >= refresh * (5 if (entity, channel) in self.repaired else 1)
                if changed or (mode == "zha_streaming" and refresh_due):
                    eligible.append((sent_at, entity, channel, value, cluster, not changed))
        return min(eligible, default=None, key=lambda item: (item[5], item[0], item[2], item[1]))

    def admit(self, now, options, operation):
        self.pending.pop(operation[1:3], None)
        self.submitted[operation[1:3]] = operation
        budget = max(1.0, float(options.get(COMMAND_BUDGET, RADIO_DEFAULTS[COMMAND_BUDGET])))
        self.ready_at = now + 1 / budget
        self.active += 1
        self.peak_active = max(self.peak_active, self.active)
        self.counts["attempted"] += 1

    def release(self, operation):
        key = operation[1:3]
        if self.submitted.get(key) is operation:
            del self.submitted[key]
            self.active -= 1

    async def send(self, operation, mode, options, now, sampled_at=None):
        _, entity, channel, value, cluster, refresh = operation
        started = perf_counter()
        if sampled_at is not None:
            self.admission_age_ms.append((started - sampled_at) * 1000)
        kwargs = {
            "acknowledge": mode == "zha_fast",
            "transition": round(float(options.get(NATIVE_TRANSITION, RADIO_DEFAULTS[NATIVE_TRANSITION])) / 100),
        }
        try:
            if channel == "level":
                await fast_write(cluster.move_to_level, level=value, **kwargs)
            else:
                x, y = _to_xy(value)
                value = (x, y)
                await fast_write(
                    cluster.move_to_color,
                    color_x=min(0xFEFF, int(x * 65535)), color_y=min(0xFEFF, int(y * 65535)),
                    **kwargs,
                )
        except Exception:
            self.counts["failed"] += 1
            record_lamp(self.lamp_metrics, entity)
            raise
        else:
            key = (entity, channel)
            self.last[key] = now, value
            if refresh:
                self.repaired.add(key)
            else:
                self.repaired.discard(key)
            completed = perf_counter()
            self.counts[f"{channel}_completed"] += 1
            self.completed_at[channel].append(completed)
            self.counts["refreshes"] += refresh
            record_lamp(self.lamp_metrics, entity, completed)
            if sampled_at is not None:
                self.target_age_ms.append((completed - sampled_at) * 1000)
        finally:
            self.samples_ms.append((perf_counter() - started) * 1000)
            self.release(operation)

    def diagnostics(self):
        return {
            "direct_command_counts": dict(self.counts),
            "direct_send_duration_ms": timing_summary(self.samples_ms),
            "direct_target_age_ms": timing_summary(self.target_age_ms),
            "direct_admission_age_ms": timing_summary(self.admission_age_ms),
            "direct_in_flight": self.active,
            "direct_peak_in_flight": self.peak_active,
        }
