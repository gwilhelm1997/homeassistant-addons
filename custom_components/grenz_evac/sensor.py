"""Read-only YAML sensor. No broker client or control services."""
from datetime import timedelta
from math import ceil
from time import monotonic, time

import voluptuous as vol
from homeassistant.components.sensor import PLATFORM_SCHEMA, SensorEntity
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .planner import Settings, export_priority, valid
from .preview import Preview, Reading, scenario

SCAN_INTERVAL = timedelta(seconds=10)
SOURCES = ("grid_power", "battery_power", "charger_power")
TUNABLE = (*vars(Settings()), "predbat_max_age_s", "export_lookahead_s")


def validate(config):
    helpers = config["setting_entities"]
    if (config["simulate"] and helpers or
            any(not entity.startswith(("input_number.", "input_select.")) for entity in helpers.values())
            or len(set(helpers.values())) != len(helpers)):
        raise vol.Invalid("use distinct number or select helpers on a site preview")
    ids = [config[k] for k in (*SOURCES, "phase_headroom") if k in config]
    if "predbat_export_rates" in config and "predbat_status" not in config:
        raise vol.Invalid("predbat_export_rates requires predbat_status")
    if "predbat_car_slot" in config and "predbat_status" not in config:
        raise vol.Invalid("predbat_car_slot requires predbat_status")
    if "predbat_car_slot" in config and not config["predbat_car_slot"].startswith("binary_sensor."):
        raise vol.Invalid("use a binary sensor for the Predbat car slot")
    if config["simulate"]:
        if ids or "predbat_status" in config:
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
    vol.Optional("phase_headroom"): cv.entity_id,
    vol.Optional("simulate", default=False): cv.boolean,
    vol.Optional("invert_grid", default=False): cv.boolean,
    vol.Optional("invert_battery", default=False): cv.boolean,
    vol.Optional("require_measurement_time", default=False): cv.boolean,
    vol.Optional("predbat_status"): cv.entity_id,
    vol.Optional("predbat_export_rates"): cv.entity_id,
    vol.Optional("predbat_car_slot"): cv.entity_id,
    vol.Optional("predbat_max_age_s", default=600): vol.All(int, vol.Range(min=60, max=1800)),
    vol.Optional("settings", default=dict): {vol.Optional(k): int for k in vars(Settings())},
    vol.Optional("setting_entities", default=dict): {vol.Optional(k): cv.entity_id for k in TUNABLE},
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
        self.last_plan = None
        self.last_headroom = None

    def read_settings(self):
        values = dict(self.config["settings"])
        for name, entity in self.config["setting_entities"].items():
            state = self.hass.states.get(entity)
            if state is None or state.attributes.get("restored"):
                raise ValueError(f"missing {name}")
            try:
                value = float(state.state)
                if not value.is_integer():
                    raise ValueError
                values[name] = int(value)
            except (ValueError, OverflowError):
                raise ValueError(f"invalid {name}") from None
        age = values.pop("predbat_max_age_s", self.config["predbat_max_age_s"])
        lookahead = values.pop("export_lookahead_s", 10)
        if not 60 <= age <= self.config["predbat_max_age_s"] or not 10 <= lookahead <= 1800:
            raise ValueError("invalid Predbat timing")
        return Settings(**values), age, lookahead

    def predbat(self, now, limit, lookahead):
        """Read only the plan heartbeat and optional slot. Never use forecast watts."""
        if "predbat_status" not in self.config:
            return {}
        info = {"predbat_pause": "Predbat unavailable", "predbat_enabled": True}
        status = self.hass.states.get(self.config["predbat_status"])
        if (not status or status.state in ("unavailable", "unknown", "")
                or status.attributes.get("restored")):
            return info
        attrs = status.attributes
        try:
            updated = dt_util.parse_datetime(str(attrs.get("last_updated", "")))
            if updated is None or updated.tzinfo is None:
                return info
            stamp = updated.timestamp()
        except (ValueError, OverflowError, OSError):
            return info
        age = now - stamp
        if not 0 <= age <= limit or (self.last_plan is not None and stamp < self.last_plan):
            info["predbat_pause"] = "Predbat plan stale or out of order"
            return info
        self.last_plan = stamp
        info["predbat_age_s"] = int(age)
        if attrs.get("error") is not False or status.state.startswith(("Warn:", "Error:")):
            info["predbat_pause"] = "Predbat warning or error"
            return info
        mode = attrs.get("run_state")
        if not isinstance(mode, str) or not mode:
            info["predbat_pause"] = "waiting for Predbat plan"
            return info
        info["predbat_mode"] = mode if mode in (
            "Demand", "Charging", "Exporting", "Hold for car", "Freeze charging",
            "Freeze exporting", "Hold charging", "Hold exporting", "Read-Only",
        ) else "Other plan"
        if "predbat_export_rates" in self.config:
            rates = self.hass.states.get(self.config["predbat_export_rates"])
            info["predbat_pause"] = "export tariff unavailable or stale"
            if (not rates or rates.attributes.get("restored")
                    or not 0 <= now - rates.last_reported.timestamp() <= limit):
                return info
            try:
                info["peak_export"] = export_priority(
                    now, float(rates.state), rates.attributes.get("threshold"),
                    rates.attributes.get("results"), lookahead)
            except (ValueError, TypeError, OverflowError, OSError):
                return info
            if info["peak_export"]:
                info["predbat_pause"] = "peak export priority"
                return info
        if mode != "Demand":
            info["predbat_pause"] = "yielding to Predbat plan"
            return info
        if "predbat_car_slot" in self.config:
            slot = self.hass.states.get(self.config["predbat_car_slot"])
            if (not slot or slot.state not in ("on", "off") or slot.attributes.get("restored")
                    or not 0 <= now - slot.last_reported.timestamp() <= limit):
                info["predbat_pause"] = "Predbat car slot unavailable or stale"
                return info
            info["predbat_car_slot"] = slot.state
            if slot.state == "on":
                info["predbat_pause"] = "Predbat car slot active"
                return info
        info["predbat_pause"] = None
        return info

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
        guard = {}
        applied = None
        cap = None
        try:
            options, age, lookahead = self.read_settings()
            applied = dict(vars(options), predbat_max_age_s=age, export_lookahead_s=lookahead)
            if options != preview.planner.settings:
                # Keep meter timestamps and phase cooldown across adjustments.
                preview.planner.stop("settings changed")
                preview.planner.settings = options
            guard = self.predbat(now, age, lookahead)
            if cfg["simulate"]:
                inputs = scenario(clock - self.started_clock, now)
            else:
                inputs = (self.read("grid_power", cfg["invert_grid"]),
                          self.read("battery_power", cfg["invert_battery"]),
                          self.read("charger_power") if "charger_power" in cfg else Reading(0, now))
                if "phase_headroom" in cfg and not guard.get("predbat_pause"):
                    reading = self.read("phase_headroom")
                    if (reading.unit != "A" or reading.retained is not False
                            or not valid(reading.value) or not 0 <= reading.value <= 1000
                            or not 0 <= now - reading.stamp <= 10
                            or (self.last_headroom is not None and reading.stamp <= self.last_headroom)):
                        raise ValueError("invalid or stale phase headroom")
                    self.last_headroom = reading.stamp
                    cap = reading.value
            plan = preview.sample(now, *inputs, clock=clock, pause=guard.get("predbat_pause"),
                                  headroom=cap)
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
            applied_settings=applied, settings_valid=applied is not None,
            amps_per_phase=plan.amps, reason=plan.reason, phase_headroom_a=cap,
            remaining_s=ceil(plan.remaining_s), oldest_source_s=preview.age,
            pending_phases=pending[0] if pending else None,
            inputs_valid=preview.values is not None, assumed_zero_ev=assumed,
            fixed_phases=settings.fixed_phases, reserve_w=settings.reserve_w,
            battery_power_w=battery,
            grid_import_w=grid, battery_discharge_w=None if battery is None else max(0, battery),
            measured_ev_w=None if assumed else ev, budget_w=preview.planner.budget,
            model_kw=settings.model_kw, **guard)
