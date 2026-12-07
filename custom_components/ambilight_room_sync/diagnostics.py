"""Transport diagnostics for AmbiRelay."""

from .const import TRANSPORT
from .radio import timing_summary


def lamp_summary(lamp):
    return {
        "completed": lamp["completed"], "failed": lamp["failed"],
        "command_intervals_ms": timing_summary(lamp["intervals"]),
    }


async def async_get_config_entry_diagnostics(hass, entry):
    runtime = entry.runtime_data
    status = runtime.transport_status
    order = dict.fromkeys((*entry.options.get("lights", ()), *status))
    return {
        "requested_transport": entry.options.get(TRANSPORT, "standard"),
        "lights": {
            f"light_{index}": {
                **status.get(entity, {}),
                **({"direct": lamp_summary(lamp)} if (lamp := runtime.radio.lamp_metrics.get(entity)) else {}),
                **({"standard": lamp_summary(lamp)} if (lamp := runtime.standard_lamps.get(entity)) else {}),
            }
            for index, entity in enumerate(order, 1)
        },
        "standard_service_counts": dict(runtime.standard_counts),
        "standard_service_duration_ms": timing_summary(runtime.standard_samples_ms),
        **runtime.radio.diagnostics(),
    }
