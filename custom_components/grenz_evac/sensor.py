"""Read-only Home Assistant YAML sensor. No charger or MQTT writes."""
from datetime import timedelta
from time import monotonic

import voluptuous as vol
from homeassistant.components.sensor import PLATFORM_SCHEMA, SensorEntity
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .planner import Planner

SCAN_INTERVAL = timedelta(seconds=10)
PLATFORM_SCHEMA = PLATFORM_SCHEMA.extend({
    vol.Required("grid_power"): cv.entity_id,
    vol.Required("battery_power"): cv.entity_id,
    vol.Optional("charger_power"): cv.entity_id,
    vol.Optional("invert_grid", default=False): cv.boolean,
    vol.Optional("invert_battery", default=False): cv.boolean,
})


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    async_add_entities([Preview(config)])


class Preview(SensorEntity):
    _attr_name = "Grenz EVAC suggested power"
    _attr_unique_id = "grenz_evac_preview_v1"
    _attr_native_unit_of_measurement = "W"
    _attr_icon = "mdi:ev-station"

    def __init__(self, config):
        self.config = config
        self.planner = Planner()

    def read_power(self, key):
        state = self.hass.states.get(self.config[key])
        if state is None:
            raise ValueError(key)
        timestamp = getattr(state, "last_reported", state.last_updated)
        if not 0 <= (dt_util.utcnow() - timestamp).total_seconds() <= 60:
            raise ValueError(key)
        scale = {"W": 1, "kW": 1000}.get(state.attributes.get("unit_of_measurement"))
        if scale is None:
            raise ValueError(key)
        return float(state.state) * scale

    async def async_update(self):
        try:
            grid = self.read_power("grid_power")
            batt = self.read_power("battery_power")
            ev = self.read_power("charger_power") if "charger_power" in self.config else 0
            plan = self.planner.update(monotonic(),
                -grid if self.config["invert_grid"] else grid,
                -batt if self.config["invert_battery"] else batt, ev)
        except (TypeError, ValueError, OverflowError):
            plan = self.planner.stop("missing, stale or invalid power reading")
        self._attr_native_value = plan.watts
        self._attr_extra_state_attributes = dict(phases=plan.phases,
            amps_per_phase=plan.amps, reason=plan.reason, preview_only=True)
