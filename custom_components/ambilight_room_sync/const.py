"""Integration settings."""

DOMAIN = "ambilight_room_sync"
LIGHTS = "lights"
SOURCE = "color_source"
INCLUDE_OFF = "include_off_lights"
TV_ENTRY = "tv_entry"
SOURCES = ("average", "left", "top", "right", "bottom", "spatial")
BRIGHTNESS = "brightness"
INTENSITY = "intensity"
MIN_BRIGHTNESS = "min_brightness"
MAX_BRIGHTNESS = "max_brightness"
DEFAULT_MIN_BRIGHTNESS = 2
DEFAULT_MAX_BRIGHTNESS = 35
SMOOTHING = "smoothing_ms"
DEFAULT_SMOOTHING = 220
LAYOUT = "layout"
PRESET = "preset"
PRESETS = "presets"
UPDATE_RATE = "update_rate"
TRANSPORT = "transport"
TRANSPORT_MODES = ("standard", "zha_fast", "zha_streaming")
LEVEL_RATE = "level_rate"
COLOR_RATE = "color_rate"
COMMAND_BUDGET = "command_budget"
RADIO_CONCURRENCY = "radio_concurrency"
NATIVE_TRANSITION = "native_transition"
REFRESH_INTERVAL = "refresh_interval"
RADIO_DEFAULTS = {
    LEVEL_RATE: 10, COLOR_RATE: 5, COMMAND_BUDGET: 24, RADIO_CONCURRENCY: 1,
    NATIVE_TRANSITION: 0, REFRESH_INTERVAL: 1,
}
DEFAULT_UPDATE_RATE = 8
FLASH_RISE = "flash_rise_ms"
DEFAULT_FLASH_RISE = 55
WHITE_TEMPERATURE = "white_temperature"
PRESET_WHITE = "preset_white_temperature"
NEUTRAL_WHITE = 6500
WARMEST_WHITE = 2700
COLOR_STRENGTH = "color_strength"
COLOR_SMOOTHING = "color_smoothing_ms"
GROUP_IDENTICAL = "group_identical"
SPATIAL_MIX = "spatial_mix"
SPATIAL_DRIFT = "spatial_drift"
SPATIAL_DRIFT_PERIOD = 32
MAX_FLASH_RISE = 1200
MAX_FLASH_FADE = 2000
MAX_COLOR_SMOOTHING = 2000
CHILL_PRESET = "chill"
COLOR_THRESHOLD = 4
XY_DEADBAND_UV = 0.009

EFFECT_DEFAULTS = {
    MIN_BRIGHTNESS: DEFAULT_MIN_BRIGHTNESS,
    MAX_BRIGHTNESS: DEFAULT_MAX_BRIGHTNESS,
    SMOOTHING: DEFAULT_SMOOTHING,
    FLASH_RISE: DEFAULT_FLASH_RISE,
    UPDATE_RATE: DEFAULT_UPDATE_RATE,
    COLOR_STRENGTH: 100,
    COLOR_SMOOTHING: 90,
    SPATIAL_MIX: 30,
    SPATIAL_DRIFT: 0,
    PRESET_WHITE: None,
}
PRESET_DEFAULTS = {
    "movie": {
        MIN_BRIGHTNESS: 2, MAX_BRIGHTNESS: 20, SMOOTHING: 350, FLASH_RISE: 75,
        UPDATE_RATE: 9, COLOR_SMOOTHING: 120,
    },
    "game": {
        MIN_BRIGHTNESS: 2, MAX_BRIGHTNESS: 30, SMOOTHING: 130, FLASH_RISE: 25,
        UPDATE_RATE: 12, COLOR_SMOOTHING: 65,
    },
    CHILL_PRESET: {
        MIN_BRIGHTNESS: 42, MAX_BRIGHTNESS: 68, SMOOTHING: 1400, FLASH_RISE: 650,
        UPDATE_RATE: 4, COLOR_STRENGTH: 40, COLOR_SMOOTHING: 1000, PRESET_WHITE: 3500,
        SPATIAL_DRIFT: 30,
    },
}


def current_effect(options, key):
    default = EFFECT_DEFAULTS[key]
    if key == SPATIAL_DRIFT:
        default = PRESET_DEFAULTS.get(options.get(PRESET), {}).get(key, default)
    return options.get(key, default)


def brightness_controls(options):
    """Derive the midpoint and full span from stored brightness limits."""
    low = current_effect(options, MIN_BRIGHTNESS)
    high = current_effect(options, MAX_BRIGHTNESS)
    return {BRIGHTNESS: (low + high) / 2, INTENSITY: high - low}


def brightness_limits(brightness, intensity):
    half_span = intensity / 2
    return {MIN_BRIGHTNESS: brightness - half_span, MAX_BRIGHTNESS: brightness + half_span}


def white_temperature(options):
    override = options.get(PRESET_WHITE)
    return override if override is not None else options.get(WHITE_TEMPERATURE, NEUTRAL_WHITE)


LEGACY_CHILL_DEFAULTS = {
    MIN_BRIGHTNESS: 45, MAX_BRIGHTNESS: 75, SMOOTHING: 700, FLASH_RISE: 120, UPDATE_RATE: 6,
}


def effective_presets(options):
    """Fill in response settings introduced after a preset was saved."""
    saved = options.get(PRESETS, {})
    if saved.get(CHILL_PRESET) == LEGACY_CHILL_DEFAULTS:
        # Earlier releases stored factory values even when a user only applied a preset.
        saved = {key: values for key, values in saved.items() if key != CHILL_PRESET}
    return {
        key: {**EFFECT_DEFAULTS, **defaults, **saved.get(key, {})}
        for key, defaults in PRESET_DEFAULTS.items()
    }
