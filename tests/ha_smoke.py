"""Boot real HA Core with synthetic YAML in a disposable config directory."""
import asyncio
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import voluptuous as vol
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
        config.write_text("""sensor:
  - platform: grenz_evac
    grid_power: sensor.test_grid
    battery_power: sensor.test_battery
    invert_grid: true
    settings:
      start_s: 1
""")
    assert await bootstrap.async_from_config_dict(load_yaml(str(config)), hass)
    await hass.async_start()
    try:
        await hass.async_block_till_done()
        print(__version__, hass.states.get(ENTITY), flush=True)
        assert hass.states.get(ENTITY).state == "0"
        from custom_components.grenz_evac.sensor import PLATFORM_SCHEMA
        for invalid in ({"simulate": True, "grid_power": "sensor.a"},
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

        async def feed(grid, battery, **attrs):
            hass.states.async_set("sensor.test_grid", grid, {"unit_of_measurement": "kW", **attrs})
            hass.states.async_set("sensor.test_battery", battery, {"unit_of_measurement": "W"})
            await hass.services.async_call("homeassistant", "update_entity",
                                           {"entity_id": ENTITY}, blocking=True)
            return hass.states.get(ENTITY)

        assert (await feed("3", "0")).state == "0"
        await asyncio.sleep(1.1)
        result = await feed("3.01", "-1")
        print(result, flush=True)
        assert float(result.state) == 2760 and result.attributes["preview_only"]
        assert result.attributes["measured_ev_w"] is None
        rendered = card.async_render()
        assert "Grid export" in rendered and "Assumed zero" in rendered
        assert "Battery charging" in rendered and "SITE METERS" in rendered
        assert (await feed("3.01", "-1")).state == "0"
        assert "Suggestion paused" in card.async_render()
        assert (await feed("unavailable", "0")).state == "0"
        for attrs in ({"measurement_time": "2026-01-01T00:00:00"},
                      {"measurement_time": "2020-01-01T00:00:00+13:00"},
                      {"restored": True}, {"retained": True}, {"unit_of_measurement": "VA"}):
            result = await feed("3", "1", **attrs)
            assert not result.attributes["inputs_valid"], attrs
        stamp = datetime.now(timezone.utc).isoformat()
        assert (await feed("3", "2", measurement_time=stamp)).attributes["inputs_valid"]
        assert not (await feed("4", "3", measurement_time=stamp)).attributes["inputs_valid"]
    finally:
        await hass.async_stop()


with tempfile.TemporaryDirectory() as directory:
    shutil.copytree("custom_components/grenz_evac", Path(directory, "custom_components/grenz_evac"))
    sys.path.insert(0, directory)
    asyncio.run(check(directory, "--simulate" in sys.argv))
