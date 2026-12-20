"""Boot real HA Core with synthetic YAML in a disposable config directory."""
import asyncio
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from homeassistant import bootstrap, core, loader
from homeassistant.const import __version__
from homeassistant.helpers.template import Template
from homeassistant.util.yaml import load_yaml

ENTITY = "sensor.grenz_evac_suggested_power"


async def check(directory, simulate):
    hass = core.HomeAssistant(directory)
    loader.async_setup(hass)
    config = Path(directory, "configuration.yaml")
    if simulate:
        shutil.copyfile("examples/evac-preview.yaml", config)
    else:
        config.write_text("""template: !include request.yaml
input_text:
  example_ev_request:
    initial: "SOLAR:80"
input_number:
  example_reserve:
    min: 0
    max: 5000
    initial: 250
sensor:
  - platform: grenz_evac
    grid_power: sensor.test_grid
    phase_headroom: sensor.test_cap
    battery_power: sensor.test_battery
    invert_grid: true
    predbat_status: predbat.status
    predbat_export_rates: predbat.rates_export
    predbat_car_slot: binary_sensor.predbat_car_charging_slot
    settings:
      start_s: 1
    setting_entities:
      reserve_w: input_number.example_reserve
""")
        shutil.copyfile("examples/evac-request.yaml", Path(directory, "request.yaml"))
    assert await bootstrap.async_from_config_dict(load_yaml(str(config)), hass)
    await hass.async_start()
    try:
        await hass.async_block_till_done()
        print(__version__, hass.states.get(ENTITY), flush=True)
        assert hass.states.get(ENTITY).state == "0"
        from custom_components.grenz_evac.sensor import PLATFORM_SCHEMA, vol
        for invalid in ({"simulate": True, "grid_power": "sensor.a"},
                        {"simulate": True, "predbat_export_rates": "predbat.rates_export"},
                        {"simulate": True, "predbat_status": "predbat.status"},
                        {"grid_power": "sensor.a", "battery_power": "sensor.b",
                         "predbat_car_slot": "binary_sensor.slot"},
                        {"grid_power": "sensor.a", "battery_power": "sensor.a"},
                        {"simulate": True, "settings": {"max_a": 32}},
                        {"simulate": True, "settings": {"volts": True}},
                        {"simulate": True, "settings": {"max_amp": 10}}):
            try:
                PLATFORM_SCHEMA({"platform": "grenz_evac", **invalid})
            except vol.Invalid:
                continue
            raise AssertionError(f"accepted invalid YAML {invalid}")
        dashboard = load_yaml("examples/evac-dashboard.yaml")
        content = dashboard["views"][0]["cards"][0]["content"]
        card = Template(content, hass)
        if simulate:
            assert hass.states.get(ENTITY).attributes["simulated"]
            assert hass.states.get("sensor.grenz_evac_suggested_phases").state == "0"
            assert float(hass.states.get("sensor.grenz_evac_measured_power").state) == 0
            rendered = card.async_render()
            print(rendered)
            assert "SIMULATION" in rendered and "insufficient surplus" in rendered
            assert "Power balance" in rendered and "EV draw" in rendered
            hass.states.async_set(ENTITY, "unavailable")
            assert "Preview unavailable" in card.async_render()
            return

        async def change(domain, action, entity, **kwargs):
            await hass.services.async_call(domain, action, {"entity_id": entity, **kwargs}, blocking=True)
            await hass.async_block_till_done()

        request = "input_text.example_ev_request"
        mode_id, target_id = "select.grenz_evac_mode", "number.grenz_evac_target"
        assert hass.states.get(mode_id).state == "Solar"
        for option in ("Off-peak", "Boost", "Bypass", "Pause", "Solar"):
            await change("select", "select_option", mode_id, option=option)
            assert hass.states.get(request).state == option.upper().replace("-", "_") + ":80"
        await change("number", "set_value", target_id, value=98)
        assert hass.states.get(request).state == "SOLAR:98"
        await change("input_text", "set_value", request, value="BYPASS:75")
        assert hass.states.get(mode_id).state == "Bypass"
        assert float(hass.states.get(target_id).state) == 75
        await change("input_text", "set_value", request, value="bad")
        assert hass.states.get(mode_id).state == hass.states.get(target_id).state == "unavailable"

        async def feed(grid, battery, **attrs):
            hass.states.async_set("sensor.test_grid", grid, {"unit_of_measurement": "kW", **attrs})
            hass.states.async_set("sensor.test_battery", battery, {"unit_of_measurement": "W"})
            await hass.services.async_call("homeassistant", "update_entity",
                                           {"entity_id": ENTITY}, blocking=True)
            return hass.states.get(ENTITY)

        def plan(mode="Demand", age=0, error=False, state=None, slot="off"):
            stamp = datetime.now(timezone(timedelta(hours=13))) - timedelta(seconds=age)
            hass.states.async_set("predbat.status", state or mode, {
                "run_state": mode, "error": error,
                "last_updated": stamp.strftime("%Y-%m-%dT%H:%M:%S%z")})
            hass.states.async_set("binary_sensor.predbat_car_charging_slot", slot)

        assert (await feed("2.9", "1")).attributes["predbat_pause"] == "Predbat unavailable"
        plan()
        def tariff(current, scheduled):
            now = datetime.now(timezone.utc)
            hass.states.async_set("predbat.rates_export", current, {
                "threshold": 22, "results": {
                    (now - timedelta(hours=1)).isoformat(): scheduled,
                    (now + timedelta(hours=1)).isoformat(): 15}})

        assert (await feed("2.8", "2")).attributes["predbat_pause"] == "export tariff unavailable or stale"
        tariff("15", 15)
        assert (await feed("3.2", "3")).state == "0"
        def capacity(value, **attrs):
            hass.states.async_set("sensor.test_cap", value, {
                "unit_of_measurement": "A", "measurement_time": datetime.now(timezone.utc).isoformat(),
                **attrs})
        capacity(16)
        initial = await feed("3", "0")
        assert initial.state == "0" and initial.attributes["remaining_s"] == 1, initial
        await asyncio.sleep(1.1)
        capacity(16)
        result = await feed("3.01", "-1")
        print(result, flush=True)
        assert float(result.state) == 2760 and result.attributes["preview_only"]
        assert result.attributes["measured_ev_w"] is None
        rendered = card.async_render()
        assert "Grid export" in rendered and "Assumed zero" in rendered
        assert "Battery charging" in rendered and "SITE METERS" in rendered
        assert "Predbat · Demand" in rendered
        assert "Off peak" in rendered
        capacity(7.9)
        limited = await feed("3.02", "-2")
        assert float(limited.state) == 1610 and "Tightest phase" in card.async_render()
        assert (await feed("3.03", "-3")).state == "0"
        capacity(16, unit_of_measurement="W")
        assert not (await feed("3.04", "-4")).attributes["inputs_valid"]
        capacity(16, measurement_time=(datetime.now(timezone.utc)-timedelta(seconds=11)).isoformat())
        assert not (await feed("3.05", "-5")).attributes["inputs_valid"]
        for i, prices in enumerate((("15", 22), ("22", 15))):
            tariff(*prices)
            peak = await feed(str(12 + i), str(40 + i))
            assert peak.state == "0" and peak.attributes["peak_export"], peak
            assert peak.attributes["budget_w"] is None and peak.attributes["remaining_s"] == 0
            assert "peak export priority" in card.async_render()
        tariff("15", 15)
        capacity(16)
        recovery = await feed("12", "42")
        assert recovery.state == "0" and recovery.attributes["pending_phases"] == 3, recovery
        assert 90 <= recovery.attributes["remaining_s"] <= 300, recovery
        capacity(16)
        assert (await feed("3", "43")).attributes["remaining_s"] == 1
        plan("Exporting")
        result = await feed("6", "1")
        assert result.state == "0" and result.attributes["predbat_pause"]
        assert "Predbat · Exporting" in card.async_render()
        for index, options in enumerate((dict(mode="Charging"), dict(mode="Hold for car"),
                                         dict(mode=""), dict(age=601), dict(age=-60),
                                         dict(age=30), dict(error=True), dict(state="Warn: test"),
                                         dict(slot="on"), dict(slot="unavailable"))):
            plan(**options)
            blocked = await feed("5." + str(index), str(index+2))
            assert blocked.attributes["inputs_valid"] and blocked.attributes["predbat_pause"], options
            assert blocked.state == "0" and blocked.attributes["budget_w"] is None
        plan()
        capacity(16)
        restarted = await feed("3.01", "-1")
        assert restarted.state == "0" and restarted.attributes["remaining_s"] == 1
        assert (await feed("3.01", "-1")).state == "0"
        assert "Suggestion paused" in card.async_render()
        assert (await feed("unavailable", "0")).state == "0"
        for attrs in ({"measurement_time": "2026-01-01T00:00:00"},
                      {"measurement_time": "2020-01-01T00:00:00+13:00"},
                      {"restored": True}, {"retained": True}, {"unit_of_measurement": "VA"}):
            result = await feed("3", "1", **attrs)
            assert not result.attributes["inputs_valid"], attrs
        stamp = datetime.now(timezone.utc).isoformat()
        capacity(16)
        assert (await feed("3", "2", measurement_time=stamp)).attributes["inputs_valid"]
        capacity(16)
        assert not (await feed("4", "3", measurement_time=stamp)).attributes["inputs_valid"]
        await change("input_number", "set_value", "input_number.example_reserve", value=1500)
        capacity(16)
        changed = await feed("2", "4")
        assert changed.attributes["applied_settings"]["reserve_w"] == 1500
        assert changed.state == "0" and changed.attributes["budget_w"] == 496
        hass.states.async_set("input_number.example_reserve", "unavailable")
        invalid = await feed("12", "5")
        assert invalid.state == "0" and not invalid.attributes["settings_valid"]
    finally:
        await hass.async_stop()


with tempfile.TemporaryDirectory() as directory:
    shutil.copytree("custom_components/grenz_evac", Path(directory, "custom_components/grenz_evac"))
    sys.path.insert(0, directory)
    asyncio.run(check(directory, "--simulate" in sys.argv))
