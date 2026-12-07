"""Convert Ambilight readings into stable light commands."""

from functools import lru_cache
from math import exp, expm1

from homeassistant.util.color import color_RGB_to_xy, color_temperature_to_rgb, color_xy_to_RGB

from .const import DEFAULT_FLASH_RISE, NEUTRAL_WHITE

MIN_COLOR_SIGNAL = 12
COLOR_RESPONSE = 0.09
ZONE_SPATIAL_SIGMA = 0.75
LETTERBOX_COVERAGE_REF = 0.35
LETTERBOX_BOOST = 0.35
INTENSITY_GAMMA = 1.8


def _zone_sort_key(key):
    text = str(key)
    return (0, int(text), text) if text.isdigit() else (1, 0, text)


def frame_zones(frame):
    """Read valid pixels in spatial order once for all lamp mappings."""
    layer = (frame or {}).get("layer1")
    if not isinstance(layer, dict):
        return {}
    zones = {}
    for edge, values in layer.items():
        if isinstance(values, dict):
            ordered = sorted(values.items(), key=lambda item: _zone_sort_key(item[0]))
            pixels = [
                tuple(pixel.get(channel) for channel in "rgb")
                for _, pixel in ordered if isinstance(pixel, dict)
            ]
            zones[edge] = [
                pixel for pixel in pixels
                if all(isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 255 for value in pixel)
            ]
    return zones


def summarize(pixels, weights=None):
    if not pixels:
        return None
    if weights is None:
        weights = (1.0,) * len(pixels)
    w_all = sum(w for w in weights if w > 0)
    if w_all <= 0:
        return None

    full_sum = 0.0
    active_sum = 0.0
    w_active = 0.0
    chroma_weight_sum = 0.0
    weighted_rgb = [0.0, 0.0, 0.0]
    fallback_rgb = [0.0, 0.0, 0.0]

    for pixel, weight in zip(pixels, weights):
        if weight <= 0:
            continue
        r, g, b = pixel
        peak = max(r, g, b)
        peak_norm = peak / 255
        luma = (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255
        raw_intensity = 0.65 * luma + 0.35 * peak_norm
        full_sum += weight * raw_intensity
        if peak >= MIN_COLOR_SIGNAL:
            w_active += weight
            active_sum += weight * raw_intensity
            sat = (peak - min(r, g, b)) / peak
            cw = weight * peak_norm * (0.25 + sat ** 1.5)
            chroma_weight_sum += cw
            weighted_rgb[0] += r * cw
            weighted_rgb[1] += g * cw
            weighted_rgb[2] += b * cw
            fallback_rgb[0] += r * weight
            fallback_rgb[1] += g * weight
            fallback_rgb[2] += b * weight

    if w_active <= 0:
        return (0.0, 0.0, 0.0, 0.0)

    full_intensity = full_sum / w_all
    active_intensity = active_sum / w_active
    coverage = min(1.0, (w_active / w_all) / LETTERBOX_COVERAGE_REF)
    blended = full_intensity + (active_intensity - full_intensity) * coverage * LETTERBOX_BOOST
    intensity = blended ** INTENSITY_GAMMA

    if chroma_weight_sum > 0:
        red, green, blue = (channel / chroma_weight_sum for channel in weighted_rgb)
    else:
        red, green, blue = (channel / w_active for channel in fallback_rgb)
    return (red, green, blue, intensity)


def frame_averages(frame, zones=None):
    if zones is None:
        zones = frame_zones(frame)
    averages = {edge: summarize(pixels) for edge, pixels in zones.items()}
    averages["average"] = summarize([pixel for pixels in zones.values() for pixel in pixels])
    return averages


def _horizontal_edge_summary(edge, x, averages, zones):
    pixels = zones.get(edge) if zones else None
    if pixels and len(pixels) > 1:
        n = len(pixels)
        weights = [
            exp(-(((-1.0 + 2.0 * index / (n - 1)) - x) / ZONE_SPATIAL_SIGMA) ** 2)
            for index in range(n)
        ]
        return summarize(pixels, weights)
    return averages.get(edge)


def mapped_signal(averages, source, position=None, *, spatial_mix=1, zones=None):
    average = averages.get("average")
    if source == "spatial" and position is not None and average:
        x, y = position
        local_weight = (1 - y) * spatial_mix
        nearby = []
        side = "left" if x < 0 else "right"
        side_weight = abs(x) * local_weight
        if averages.get(side) is not None and side_weight > 0:
            nearby.append((averages[side], side_weight))
        center_weight = (1 - abs(x)) * local_weight
        horiz_edges = [
            edge for edge in ("top", "bottom")
            if (zones and zones.get(edge)) or averages.get(edge) is not None
        ]
        if horiz_edges and center_weight > 0:
            each_weight = center_weight / len(horiz_edges)
            for edge in horiz_edges:
                summary = _horizontal_edge_summary(edge, x, averages, zones)
                if summary is not None:
                    nearby.append((summary, each_weight))
        if nearby:
            average = tuple(
                room + sum((edge[index] - room) * weight for edge, weight in nearby)
                for index, room in enumerate(average)
            )
        values = average
    elif source in ("average", "spatial"):
        values = average
    else:
        values = averages.get(source)
    if values is None:
        return None
    red, green, blue, intensity = values
    peak = max(red, green, blue)
    color = tuple(channel / peak * 255 for channel in (red, green, blue)) if peak >= MIN_COLOR_SIGNAL else None
    return color, intensity


def frame_signal(frame, source):
    return mapped_signal(frame_averages(frame), source)


def blend(previous, target, elapsed, response):
    if previous is None or response == 0:
        return target
    return previous + (target - previous) * -expm1(-elapsed / response)


def blend_smooth(mid, current, target, elapsed, response):
    """Exact 2nd-order critically damped step: instant onset without initial snap."""
    if current is None or mid is None or response <= 0:
        return target, target
    if elapsed <= 0:
        return mid, current
    stage = response / 1.8
    u = elapsed / stage
    decay = exp(-u)
    new_mid = target + (mid - target) * decay
    new_current = target + ((current - target) + (mid - target) * u) * decay
    return new_mid, new_current


@lru_cache(maxsize=40)
def white_gains(kelvin):
    neutral = color_temperature_to_rgb(NEUTRAL_WHITE)
    warm = color_temperature_to_rgb(kelvin)
    return tuple(min(1, target / reference) for target, reference in zip(warm, neutral))


def warm_highlights(color, intensity, kelvin, warm_neutrals=False):
    """Warm the target hue before it enters the temporal filter."""
    if kelvin >= NEUTRAL_WHITE:
        return color
    saturation = 1 - min(color) / max(color)
    neutral_weight = max(0, 1 - saturation / 0.30)
    highlight_weight = 1 if warm_neutrals else max(0, min(1, (intensity - 0.30) / 0.35))
    weight = neutral_weight * highlight_weight
    return tuple(
        channel * (1 - weight * (1 - gain))
        for channel, gain in zip(color, white_gains(kelvin))
    )


class LightFilter:
    """Respond quickly to rising brightness and smooth the return to darkness."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.xy = None
        self._xy_mid = None
        self.color = None
        self.intensity = None
        self._intensity_mid = None
        self.updated_at = None

    def update(self, signal, now, minimum, maximum, smoothing_ms,
               white_temperature=NEUTRAL_WHITE, flash_rise_ms=DEFAULT_FLASH_RISE,
               color_response_ms=None, color_strength=100, warm_neutrals=False):
        color, intensity = signal
        elapsed = now - self.updated_at if self.updated_at is not None else 0
        self.updated_at = now
        release = smoothing_ms / 1000
        attack = flash_rise_ms / 1000
        response = release if self.intensity is not None and intensity < self.intensity else attack
        self._intensity_mid, self.intensity = blend_smooth(
            self._intensity_mid, self.intensity, intensity, elapsed, response
        )

        if color is not None or warm_neutrals:
            ambient_white = tuple(255 * gain for gain in white_gains(white_temperature))
            if color is None:
                target = ambient_white
            else:
                target = warm_highlights(color, self.intensity, white_temperature, warm_neutrals)
                if color_strength < 100:
                    target = tuple(
                        white + (channel - white) * color_strength / 100
                        for channel, white in zip(target, ambient_white)
                    )
                    peak = max(target)
                    target = tuple(channel / peak * 255 for channel in target)
            target_xy = color_RGB_to_xy(*target)
            response = min(release, COLOR_RESPONSE) if color_response_ms is None else color_response_ms / 1000
            if self.xy is None or self._xy_mid is None:
                self._xy_mid = self.xy = target_xy
            else:
                mid_x, x = blend_smooth(self._xy_mid[0], self.xy[0], target_xy[0], elapsed, response)
                mid_y, y = blend_smooth(self._xy_mid[1], self.xy[1], target_xy[1], elapsed, response)
                self._xy_mid = (mid_x, mid_y)
                self.xy = (x, y)
            color = color_xy_to_RGB(*self.xy)
            self.color = color

        percent = minimum + (maximum - minimum) * self.intensity
        return color, round(255 * percent / 100)
