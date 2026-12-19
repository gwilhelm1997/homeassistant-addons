"""Read-only YAML sensor. No broker client or control services."""
from datetime import timedelta
from math import ceil
from time import monotonic, time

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
    if any(not entity.startswith("sensor.") for entity in ids):
        raise vol.Invalid("power sources must be sensor entities")
    try:
        Settings(**config["settings"])
    except ValueError as error:
        raise vol.Invalid(str(error)) from error
    return config


PLATFORM_SCHEMA = vol.All(PLATFORM_SCHEMA.extend({
    **{vol.Optional(k): cv.entity_id for k in SOURCES},
    vol.Optional("simulate", default=False): cv.boolean,
    vol.Optional("invert_grid", default=False): cv.boolean,
    vol.Optional("invert_battery", default=False): cv.boolean,
    vol.Optional("require_measurement_time", default=False): cv.boolean,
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
        self.started_clock = monotonic()

    def read(self, key, invert=False):
        if self.config[key] == self.entity_id:
            raise ValueError("cannot use suggested power as a meter")
        state = self.hass.states.get(self.config[key])
        if state is None or state.attributes.get("restored"):
            raise ValueError(f"missing {key}")
        attrs = state.attributes
        # Do not promote a repeated report to a fresh measurement.
        stamp = state.last_updated.timestamp()
        if self.config["require_measurement_time"] and "measurement_time" not in attrs:
            raise ValueError(f"missing {key} measurement_time")
        if "measurement_time" in attrs:
            stamp = dt_util.parse_datetime(str(attrs["measurement_time"]))
            if stamp is None or stamp.tzinfo is None:
                raise ValueError(f"invalid {key} measurement_time")
            stamp = stamp.timestamp()
        if stamp <= self.started:
            raise ValueError(f"waiting for post-start {key}")
        try:
            value = float(state.state)
        except (TypeError, ValueError) as error:
            raise ValueError(f"unavailable {key}") from error
        return Reading(value * (-1 if invert else 1), stamp,
                       attrs.get("unit_of_measurement"), attrs.get("retained", False))

    async def async_update(self):
        now = time()
        clock = monotonic()
        cfg = self.config
        preview = self.preview
        try:
            if cfg["simulate"]:
                inputs = scenario(clock - self.started_clock, now)
            else:
                inputs = (self.read("grid_power", cfg["invert_grid"]),
                          self.read("battery_power", cfg["invert_battery"]),
                          self.read("charger_power") if "charger_power" in cfg else Reading(0, now))
            plan = preview.sample(now, *inputs, clock=clock)
        except ValueError as error:
            preview.age = None
            plan = preview.reject(str(error))
        except (TypeError, OverflowError, OSError):
            preview.age = None
            plan = preview.reject("waiting for valid post-start measurements")
        grid, battery, ev = preview.values or (None, None, None)
        assumed = not cfg["simulate"] and "charger_power" not in cfg
        settings = preview.planner.settings
        pending = preview.planner.pending
        self._attr_native_value = plan.watts
        self._attr_extra_state_attributes = dict(
            preview_only=True, simulated=cfg["simulate"], phases=plan.phases,
            amps_per_phase=plan.amps, reason=plan.reason,
            remaining_s=ceil(plan.remaining_s), oldest_source_s=preview.age,
            pending_phases=pending[0] if pending else None,
            inputs_valid=preview.values is not None, assumed_zero_ev=assumed,
            fixed_phases=settings.fixed_phases, reserve_w=settings.reserve_w,
            battery_power_w=battery,
            grid_import_w=grid, battery_discharge_w=None if battery is None else max(0, battery),
            measured_ev_w=None if assumed else ev, budget_w=preview.planner.budget,
            model_kw=settings.model_kw)
