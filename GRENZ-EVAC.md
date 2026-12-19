# Grenz EVAC solar preview 0.1.0

Read-only HA sensor, usable before the charger arrives. Companion to YpsilonTM/homeassistant-addons (sigenevlocal2mqtt). This preview does not require the bridge, send commands or provide electrical protection.

Copy custom_components/grenz_evac into /config/custom_components/grenz_evac. Merge into the existing sensor list in configuration.yaml, replace both example IDs, check configuration and restart.

```yaml
sensor:
  - platform: grenz_evac
    grid_power: sensor.net_grid_power
    battery_power: sensor.net_battery_power
    invert_grid: false
    invert_battery: false
    # charger_power: sensor.ev_real_power
```

Use signed three-phase net grid power (import positive) and signed battery power (discharge positive), W or kW. Invert if reversed. Use sources reporting at least every 60 s. Leave charger_power absent before installation. Once installed, use positive measured EV watts included in grid readings, never a requested setpoint. Charger telemetry should be zero when idle. Check the sensor's phases, amps_per_phase and reason attributes in Developer Tools. Compare with measured export over a sunny day.

Assumptions: 230 V, 6–16 A per phase, 250 W export reserve. Available watts = charger draw minus grid import minus battery discharge minus reserve. Start after 60 s stable. Request three phases above or at 4850 W before reserve, retain down to 4390 W. Phase changes require 90 s sustained and 300 s since last selection. Below minimum, output falls to zero immediately. Grid and battery readings can lag. This cannot guarantee zero imports or battery protection. No per-phase fuse modelling or live actuation.

Run from repository root: python3 -B -m unittest discover -s tests -p test_grenz.py
Hardware milestone: record EVAC model, firmware and add-on release. Compare requested and measured currents on all phases. Confirm manufacturer's allowed switching conditions, plugged-in restrictions and restart behaviour before adding any control path. Never bind preview directly to charger commands.
