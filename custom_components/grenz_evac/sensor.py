"""Read-only YAML sensor. No broker client or control services."""
from datetime import timedelta
from math import ceil
from time import time

import voluptuous as vol
from homeassistant.components.sensor import PLATFORM_SCHEMA, SensorEntity
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .planner import Settings
from .preview import Preview, Reading, scenario

SCAN_INTERVAL = timedelta(seconds=10)
SOURCES = ("grid_power", "battery_power", "charger_power")


def validate(config):
    ids = [config[k] for k in SOURCES if k in config]
    if config["simulate"]:
        if ids:
            raise vol.Invalid("simulation cannot mix in site data")
    elif not all(k in config for k in SOURCES[:2]) or len(ids) != len(set(ids)):
        raise vol.Invalid("use distinct grid, battery and optional charger entities")
    Settings(**config["settings"])
    return config


PLATFORM_SCHEMA = vol.All(PLATFORM_SCHEMA.extend({
    **{vol.Optional(k): cv.entity_id for k in SOURCES},
    vol.Optional("simulate", default=False): cv.boolean,
    vol.Optional("invert_grid", default=False): cv.boolean,
    vol.Optional("invert_battery", default=False): cv.boolean,
    vol.Optional("settings", default=dict): {vol.Optional(k): int for k in vars(Settings())},
}), validate)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    async_add_entities([SolarPreview(config)], True)


class SolarPreview(SensorEntity):
    _attr_name = "Grenz EVAC suggested power"
    _attr_unique_id = "grenz_evac_preview_v1"
    _attr_native_unit_of_measurement = "W"
    _attr_icon = "mdi:ev-station"

    def __init__(self, config):
        self.config = config
        self.preview = Preview(Settings(**config["settings"]))
        self.started = time()

    def read(self, key, invert=False):
        state = self.hass.states.get(self.config[key])
        if state is None or state.attributes.get("restored"):
            raise ValueError(f"missing {key}")
        attrs = state.attributes
        # Do not promote a repeated report to a fresh measurement.
        stamp = state.last_updated.timestamp()
        if "measurement_time" in attrs:
            stamp = dt_util.parse_datetime(str(attrs["measurement_time"]))
            if stamp is None or stamp.tzinfo is None:
                raise ValueError("invalid measurement_time")
            stamp = stamp.timestamp()
        if stamp <= self.started:
            raise ValueError("waiting for post-start measurements")
        return Reading(float(state.state) * (-1 if invert else 1), stamp,
                       attrs.get("unit_of_measurement"), attrs.get("retained", False))

    async def async_update(self):
        now = time()
        cfg = self.config
        preview = self.preview
        try:
            if cfg["simulate"]:
                inputs = scenario(now - self.started, now)
            else:
                inputs = (self.read("grid_power", cfg["invert_grid"]),
                          self.read("battery_power", cfg["invert_battery"]),
                          self.read("charger_power") if "charger_power" in cfg else Reading(0, now))
            plan = preview.sample(now, *inputs)
        except (TypeError, ValueError, OverflowError):
            preview.age = None
            plan = preview.reject("waiting for valid post-start measurements")
        grid, battery, ev = preview.values or (None, None, None)
        self._attr_native_value = plan.watts
        self._attr_extra_state_attributes = dict(
            preview_only=True, simulated=cfg["simulate"], phases=plan.phases,
            amps_per_phase=plan.amps, reason=plan.reason,
            remaining_s=ceil(plan.remaining_s), oldest_source_s=preview.age,
            grid_import_w=grid, battery_discharge_w=None if battery is None else max(0, battery),
            measured_ev_w=ev, budget_w=preview.planner.budget,
            model_kw=preview.planner.settings.model_kw)
