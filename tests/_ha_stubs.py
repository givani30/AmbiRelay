"""Minimal local stubs for Home Assistant, Philips TV, and voluptuous when absent."""

from functools import wraps
import importlib
import math
import sys
import types


def _make_module(name, attrs=None):
    mod = types.ModuleType(name)
    if attrs:
        for key, value in attrs.items():
            setattr(mod, key, value)
    return mod


def _ensure_package(name):
    parts = name.split(".")
    for index in range(1, len(parts) + 1):
        sub = ".".join(parts[:index])
        if sub not in sys.modules:
            try:
                importlib.import_module(sub)
                continue
            except ImportError:
                pass
            mod = _make_module(sub)
            mod.__path__ = []
            sys.modules[sub] = mod
            if index > 1:
                parent = sys.modules[".".join(parts[: index - 1])]
                setattr(parent, parts[index - 1], mod)


def _install_module(name, attrs):
    try:
        importlib.import_module(name)
        return
    except ImportError:
        pass
    if "." in name:
        _ensure_package(name.rsplit(".", 1)[0])
    mod = _make_module(name, attrs)
    sys.modules[name] = mod
    if "." in name:
        parent_name, attr_name = name.rsplit(".", 1)
        setattr(sys.modules[parent_name], attr_name, mod)


def _color_rgb_to_xy(r, g, b):
    if (r, g, b) == (0, 0, 0):
        return (0.0, 0.0)
    red, green, blue = r / 255.0, g / 255.0, b / 255.0
    red = ((red + 0.055) / 1.055) ** 2.4 if red > 0.04045 else red / 12.92
    green = ((green + 0.055) / 1.055) ** 2.4 if green > 0.04045 else green / 12.92
    blue = ((blue + 0.055) / 1.055) ** 2.4 if blue > 0.04045 else blue / 12.92

    X = red * 0.664511 + green * 0.154324 + blue * 0.162028
    Y = red * 0.283881 + green * 0.668433 + blue * 0.047685
    Z = red * 0.000088 + green * 0.072310 + blue * 0.986039
    total = X + Y + Z
    if total == 0:
        return (0.0, 0.0)
    return (round(X / total, 3), round(Y / total, 3))


def _color_xy_to_rgb(vx, vy):
    if vy <= 0:
        return (0, 0, 0)
    Y = 1.0
    X = (Y / vy) * vx
    Z = (Y / vy) * (1.0 - vx - vy)

    r = X * 1.656492 - Y * 0.354851 - Z * 0.255038
    g = -X * 0.707196 + Y * 1.655397 + Z * 0.036152
    b = X * 0.051713 - Y * 0.121364 + Z * 1.011530

    r, g, b = max(0.0, r), max(0.0, g), max(0.0, b)
    max_comp = max(r, g, b)
    if max_comp > 1.0:
        r, g, b = r / max_comp, g / max_comp, b / max_comp

    def inv_gamma(c):
        if c <= 0.0031308:
            return 12.92 * c
        return 1.055 * (c ** (1.0 / 2.4)) - 0.055

    rgb = [max(0, min(255, round(inv_gamma(c) * 255))) for c in (r, g, b)]
    return tuple(rgb)


def _color_temperature_to_rgb(kelvin):
    temp = kelvin / 100.0
    if temp <= 66:
        red = 255.0
        green = 99.4708025861 * math.log(temp) - 161.1195681661 if temp > 0 else 0.0
        blue = 0.0 if temp <= 19 else 138.5177312231 * math.log(temp - 10) - 305.0447927307
    else:
        red = 329.698727446 * ((temp - 60) ** -0.1332047592)
        green = 288.1221695283 * ((temp - 60) ** -0.0755148492)
        blue = 255.0
    return tuple(max(0.0, min(255.0, c)) for c in (red, green, blue))


def install_stubs():
    """Install lightweight stubs only for modules not already present."""
    # haphilipsjs
    class GeneralFailure(Exception):
        pass

    class PhilipsTV:
        def __init__(self, *args, **kwargs):
            self.session = types.SimpleNamespace(timeout=None)

        async def aclose(self):
            pass

    _install_module("haphilipsjs", {"GeneralFailure": GeneralFailure, "PhilipsTV": PhilipsTV})

    # voluptuous
    class Invalid(Exception):
        pass

    class _Marker:
        def __init__(self, schema, default=...):
            self.schema = schema
            self.default = default

        def __hash__(self):
            return hash(self.schema)

        def __eq__(self, other):
            return self.schema == getattr(other, "schema", other)

    class Required(_Marker):
        pass

    class Optional(_Marker):
        pass

    def All(*validators):
        def _validate(val):
            for fn in validators:
                val = fn(val)
            return val
        return _validate

    def Coerce(typ):
        def _validate(val):
            try:
                return typ(val)
            except (TypeError, ValueError) as exc:
                raise Invalid(str(exc)) from exc
        return _validate

    def Range(min=None, max=None):
        def _validate(val):
            if min is not None and val < min:
                raise Invalid(f"value must be at least {min}")
            if max is not None and val > max:
                raise Invalid(f"value must be at most {max}")
            return val
        return _validate

    def In(container):
        def _validate(val):
            if val not in container:
                raise Invalid(f"not a valid value: {val!r}")
            return val
        return _validate

    class Schema:
        def __init__(self, schema):
            self.schema = schema

        def __call__(self, data):
            if not isinstance(data, dict):
                raise Invalid("expected a dictionary")
            out = {}
            for key, validator in self.schema.items():
                if isinstance(key, _Marker):
                    name = key.schema
                    if name in data:
                        val = data[name]
                    elif key.default is not ...:
                        val = key.default() if callable(key.default) else key.default
                    elif isinstance(key, Required):
                        raise Invalid(f"missing required key {name}")
                    else:
                        continue
                else:
                    name = key
                    if name not in data:
                        continue
                    val = data[name]
                if validator is bool:
                    if not isinstance(val, bool):
                        raise Invalid("expected bool")
                elif validator is str:
                    if not isinstance(val, str):
                        raise Invalid("expected str")
                elif callable(validator):
                    val = validator(val)
                out[name] = val
            return out

    _install_module("voluptuous", {
        "Invalid": Invalid,
        "Schema": Schema,
        "Required": Required,
        "Optional": Optional,
        "All": All,
        "Coerce": Coerce,
        "Range": Range,
        "In": In,
    })

    # homeassistant
    class HomeAssistantError(Exception):
        pass

    class ConfigEntryError(HomeAssistantError):
        pass

    _install_module("homeassistant.exceptions", {
        "HomeAssistantError": HomeAssistantError,
        "ConfigEntryError": ConfigEntryError,
    })

    _install_module("homeassistant.const", {
        "ATTR_ENTITY_ID": "entity_id",
        "STATE_OFF": "off",
        "STATE_ON": "on",
        "CONF_API_VERSION": "api_version",
        "CONF_HOST": "host",
        "CONF_PASSWORD": "password",
        "CONF_USERNAME": "username",
        "EVENT_HOMEASSISTANT_STOP": "homeassistant_stop",
        "Platform": types.SimpleNamespace(NUMBER="number", SELECT="select", SWITCH="switch"),
    })

    class State:
        def __init__(self, entity_id, state, attributes=None):
            self.entity_id = entity_id
            self.state = state
            self.attributes = dict(attributes or {})

    class SupportsResponse:
        ONLY = "only"

    class HassJob:
        def __init__(self, target):
            self.target = target

    def callback(func):
        return func

    _install_module("homeassistant.core", {
        "State": State,
        "SupportsResponse": SupportsResponse,
        "HassJob": HassJob,
        "callback": callback,
    })

    _install_module("homeassistant.components.light", {
        "ATTR_BRIGHTNESS": "brightness",
        "ATTR_RGB_COLOR": "rgb_color",
        "ATTR_TRANSITION": "transition",
    })

    class _BaseEntity:
        hass = None
        def async_on_remove(self, func):
            pass
        def async_write_ha_state(self):
            pass

    class SwitchEntity(_BaseEntity):
        pass

    class NumberEntity(_BaseEntity):
        pass

    class NumberMode:
        SLIDER = "slider"

    class SelectEntity(_BaseEntity):
        pass

    class StaticPathConfig:
        def __init__(self, url_path, path, cache_headers):
            self.url_path = url_path
            self.path = path
            self.cache_headers = cache_headers

    _install_module("homeassistant.components.switch", {"SwitchEntity": SwitchEntity})
    _install_module("homeassistant.components.number", {"NumberEntity": NumberEntity, "NumberMode": NumberMode})
    _install_module("homeassistant.components.select", {"SelectEntity": SelectEntity})
    _install_module("homeassistant.components.http", {"StaticPathConfig": StaticPathConfig})

    _install_module("homeassistant.helpers.dispatcher", {
        "async_dispatcher_send": lambda hass, signal, *args: None,
        "async_dispatcher_connect": lambda hass, signal, target: (lambda: None),
    })

    async def async_reproduce_state(hass, state, reproduce_options=None):
        pass

    _install_module("homeassistant.helpers.state", {"async_reproduce_state": async_reproduce_state})
    _install_module("homeassistant.helpers.device_registry", {
        "DeviceEntryType": types.SimpleNamespace(SERVICE="service"),
        "DeviceInfo": dict,
        "async_get": lambda hass: types.SimpleNamespace(async_get=lambda did: None),
    })
    _install_module("homeassistant.helpers.entity_registry", {
        "EVENT_ENTITY_REGISTRY_UPDATED": "entity_registry_updated",
        "async_get": lambda hass: types.SimpleNamespace(
            async_get=lambda eid: None,
            async_get_entity_id=lambda *args: None,
            entities={},
        ),
    })

    _install_module("homeassistant.util.color", {
        "color_RGB_to_xy": _color_rgb_to_xy,
        "color_xy_to_RGB": _color_xy_to_rgb,
        "color_temperature_to_rgb": _color_temperature_to_rgb,
    })
