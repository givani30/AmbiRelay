"""Home Assistant lifecycle for AmbiRelay."""

from pathlib import Path

import httpx
from haphilipsjs import PhilipsTV

from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HassJob
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

from homeassistant.components.http import StaticPathConfig

from .const import DOMAIN, TV_ENTRY
from .controls import register_controls
from .sync import RoomSync

PLATFORMS = [Platform.NUMBER, Platform.SELECT, Platform.SWITCH]


async def async_setup(hass, config):
    await hass.http.async_register_static_paths([
        StaticPathConfig(
            "/ambilight-room-sync/card.js",
            str(Path(__file__).with_name("card.js")),
            False,
        )
    ])
    return True


async def async_setup_entry(hass, entry):
    tv_entry = hass.config_entries.async_get_entry(entry.data[TV_ENTRY])
    if tv_entry is None or tv_entry.disabled_by:
        raise ConfigEntryError("The paired Philips TV integration is missing or disabled.")
    tv = PhilipsTV(
        tv_entry.data[CONF_HOST], 6, secured_transport=True,
        username=tv_entry.data[CONF_USERNAME], password=tv_entry.data[CONF_PASSWORD],
    )
    tv.session.timeout = httpx.Timeout(1.0)
    entry.runtime_data = runtime = RoomSync(hass, entry, tv)
    runtime.device_info = DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)}, name="AmbiRelay",
        entry_type=DeviceEntryType.SERVICE,
    )
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await runtime.close()
        raise

    register_controls(hass, entry, runtime)

    async def _options_updated(hass, updated_entry):
        if updated_entry.options is not runtime._notified_options:
            runtime.notify_options_changed()

    entry.async_on_unload(entry.add_update_listener(_options_updated))

    if hasattr(hass, "async_add_shutdown_job"):
        # Drain writes and restore while ZHA is still running.
        entry.async_on_unload(hass.async_add_shutdown_job(HassJob(runtime.close)))
    else:
        async def on_shutdown(event):
            await runtime.close()

        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, on_shutdown))
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.close()
    return True
