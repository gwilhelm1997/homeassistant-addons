"""Boot real HA Core with synthetic YAML in a disposable config directory."""
import asyncio
import shutil
import sys
import tempfile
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
        if simulate:
            assert hass.states.get(ENTITY).attributes["simulated"]
            assert hass.states.get("sensor.grenz_evac_suggested_phases").state == "0"
            dashboard = load_yaml("examples/evac-dashboard.yaml")
            content = dashboard["views"][0]["cards"][0]["content"]
            rendered = Template(content, hass).async_render()
            print(rendered)
            assert "SIMULATION" in rendered and "insufficient surplus" in rendered
            return

        async def feed(grid, battery):
            hass.states.async_set("sensor.test_grid", grid, {"unit_of_measurement": "kW"})
            hass.states.async_set("sensor.test_battery", battery, {"unit_of_measurement": "W"})
            await hass.services.async_call("homeassistant", "update_entity",
                                           {"entity_id": ENTITY}, blocking=True)
            return hass.states.get(ENTITY)

        assert (await feed("3", "0")).state == "0"
        await asyncio.sleep(1.1)
        result = await feed("3.01", "-1")
        print(result, flush=True)
        assert float(result.state) == 2760 and result.attributes["preview_only"]
        assert (await feed("3.01", "-1")).state == "0"
        assert (await feed("unavailable", "0")).state == "0"
    finally:
        await hass.async_stop()


with tempfile.TemporaryDirectory() as directory:
    shutil.copytree("custom_components/grenz_evac", Path(directory, "custom_components/grenz_evac"))
    sys.path.insert(0, directory)
    asyncio.run(check(directory, "--simulate" in sys.argv))
