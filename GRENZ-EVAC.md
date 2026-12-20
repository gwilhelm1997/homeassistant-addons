# Grenz EVAC solar preview 0.4.0

Read-only Home Assistant companion for the Sigen EVAC 22 4G T2-WH and the
11 kW variant. Power is a suggestion for a three-phase site and a Model Y
RWD under conservative assumptions. No control services, broker connection,
cloud, inverter, vehicle account or charger required. Never automate a charger
from these states. They provide no electrical protection.

For a site with an external phase guard, set `phase_headroom: sensor.example_spare_amps`
alongside `grid_power`. Supply the minimum additional whole-site allowance
in A per phase across all possible connections, accounting for both current
and power constraints on each phase. Include the oldest source timestamp
as `measurement_time` with an explicit offset. Without it HA last_updated is
used. Missing, repeated or older than ten seconds pauses the suggestion.
Below minimum current the preview stops and requires a stable restart.
The cap applies even in single-phase mode and gives no credit for existing
EV draw. If omitted there is no per-phase check. Predbat and other loads
need independent enforcement at their own controls.

## Try synthetic data first

1. Back up your HA configuration. Copy only `custom_components/grenz_evac`
   into `/config/custom_components/grenz_evac`. Leave the add-ons alone.
2. Merge [example YAML](examples/evac-preview.yaml) into configuration.yaml,
   appending the list entries under any existing sensor and template keys.
   Use one preview instance. Check configuration and restart HA.
3. Create a separate empty dashboard. Paste [dashboard YAML](examples/evac-dashboard.yaml)
   into its raw configuration editor. Check all three entity IDs if HA assigned suffixes.
   History needs Recorder with these entities included. The charts compare
   suggested and measured watts and track suggested phases. Keep trial history
   separate from any later site history by using an isolated configuration.
4. Look for **SIMULATION**. The synthetic day repeats every 20 minutes
   with a sample every 10 seconds. Expect zero at dawn, then around 90 seconds a 2,760 W suggestion for
   3,100 W export. Later, three-phase surplus gives way to loads, discharge,
   unplugging, conflicting mode feedback and a delayed meter. No real data is used.

To roll back, remove the trial dashboard, restore the previous YAML and component
directory (remove the new directory for a first install), check configuration
and restart. Remove orphaned trial entities from the registry if desired.

## Optional site meter preview

Replace just the example sensor entry. Use your own local IDs. Keep synthetic and
site configurations separate. Never commit local configuration.

```yaml
sensor:
  - platform: grenz_evac
    grid_power: sensor.example_site_net
    battery_power: sensor.example_battery_net
    invert_grid: false
    invert_battery: false
    require_measurement_time: true
    # Optional Predbat integration, see below
    # predbat_status: predbat.status
    # predbat_export_rates: predbat.rates_export
    # predbat_car_slot: binary_sensor.predbat_car_charging_slot
    # predbat_max_age_s: 600
    # charger_power: sensor.example_measured_ev
    settings:
      model_kw: 22
      fixed_phases: 0
      volts: 230
      min_a: 6
      max_a: 16
      reserve_w: 250
      start_s: 60
      dwell_s: 90
      cooldown_s: 300
      up_w: 0
      down_w: 0
```

Use signed whole-site grid including EV (+ import) and battery (+ discharge).
Choose inversion only after checking signs. Use W or kW. Omit charger_power
only before installation, when EV draw is assumed zero. Otherwise use measured
nonnegative AC watts including zero while idle, never a current setpoint.
The vehicle preview rejects EV draw above 12,144 W (3 × 16 A × 253 V).
This validation bound is independent of the configurable suggestion limit.
An omitted charger contributes zero to the calculation. Its measured series
stays unavailable. Invalid snapshots pause the suggestion and clear the balance.
Site mode only sees these meters. It cannot detect plug state or wiring.

Each poll needs new, distinct source measurements since startup, no older than
60 seconds, within 15 seconds of each other. Supply a timezone-aware ISO 8601
`measurement_time` attribute, especially for unchanged readings. The example
requires it for every configured meter. With `require_measurement_time: false`
(the compatibility default), HA last_updated is a fallback for missing timestamps.
A repeated last_reported does not count. Slow or
unchanged sources may keep the preview at zero. Restored or explicitly retained
states are rejected. HA cannot always identify a retained MQTT payload or
distinguish unrelated attribute updates from a genuine measurement. Do not
use unvalidated bridge entities. Use trusted source timestamps. There are no
local-time schedules. HA uses a monotonic clock for elapsed timers and UTC
timestamps for freshness, independent of NZ daylight saving.

Budget = measured EV − grid − positive battery discharge − reserve, floored at
zero. Whole amps round down. Both models allow 6–16 A settings only. Voltage
range is 207–253 V. Fixed phases 1 or 3 bypass selection, 0 uses hysteresis.
Thresholds are gross W before reserve. Zero derives down from the three-phase
minimum plus reserve (4,390 W), and up from down plus twice the voltage
(4,850 W). Require up > down ≥ minimum including reserve. Timers must be
positive integer seconds. Invalid data and gaps over 30 seconds in either
polls or individual measurement times reset stability.
Selection cooldown survives interruptions in memory only. A restart discards
it and waits for new readings. Meter lag can still allow imports or discharge.

## Using Predbat alongside EVAC

Keep Predbat in charge of the battery. Enable `predbat_status` under the site
sensor only, using your actual prefix. If Predbat plans the car too, enable
`predbat_car_slot` with its binary sensor. Leave this option out if you do
not run car planning. The guard is opt-in. It never writes back to Predbat,
creates a charging schedule, or adds forecast energy to the measured budget.

| Predbat signal | EVAC response |
|---|---|
| Healthy `Demand`, no active configured slot | Apply the normal solar budget and timing rules |
| Configured export tariff at or above Predbat's high threshold | Reserve all surplus for export even in Demand |
| Charging, exporting, freezing, holding, holiday or any other plan | Pause and leave that plan alone |
| Configured car slot on | Yield to Predbat even if there is solar surplus |
| Missing, stale, future, out-of-order or unhealthy status, or missing configured slot | Pause until valid readings return |

Enable `predbat_export_rates` with `predbat_status` to protect high-rate periods.
EVAC checks both the current rate and timestamped rate changes through the
next 10-second poll. The published schedule supplies offsets, weekends and
exceptions. Missing coverage, invalid rates and stale reports pause the
preview. A delayed high rate can extend the pause until Predbat refreshes.
This reserves surplus in the suggestion only. It does not force grid export.

A pause clears pending suggestions and the budget, preserves the in-memory
phase cooldown and requires fresh stable surplus to resume. Meter values
remain visible when valid. The dashboard displays the plan and its age.
The preview does not start charging during a slot. A separate automation
controlling the car remains responsible for its actions.

Before enabling, check [Predbat output data](https://springfall2008.github.io/batpred/output-data/)
and HA Developer Tools → States. Verify `run_state`, boolean `error` and the
timezone-aware `last_updated` attribute on the status entity. Older versions
without these fields stay paused. The default timeout is 600 seconds, adjustable
from 60 to 1800. The optional slot must also report within that interval,
even if unchanged. Select a timeout longer than the normal plan update period.
The guard evaluates the last reported plan at each poll. It cannot predict
the next update or stop an existing charger. Never use the busy switch or
forecast power sensors as substitutes for the physical meters.

## Reproduce checks from repository root

```sh
python -B -m unittest discover -s tests -p 'test_grenz*.py'
python -B evac_sim.py > day.csv
# In a disposable Linux Python 3.14 environment
python -m pip install homeassistant==2026.12.3
python tests/ha_smoke.py
python tests/ha_smoke.py --simulate
```

The standard suite replays 50 reproducible 24-hour traces twice, with and
without simulated plan holds, at 10-second intervals (864,000 samples).
They vary clouds, household load, battery flow,
EV feedback, configuration and bad readings. A separate calculation based
on synthetic generation and household load checks every suggested wattage.
Run just these traces with `python -B -m unittest discover -s tests -p test_grenz_days.py -v`.
The Core checks cover YAML validation, meter updates, the simulation and
dashboard template output. They do not exercise a physical device or browser.

The fake subscription receives typed synthetic frames only. It does not
implement MQTT transport. The independent Transition test model uses fictional
5 s zero hold, 30 s overall timeout and 300 s cycle lockout. Faults latch
for the lifetime of the exercise. No model state can issue an actual request.

## Bridge review and hardware checklist

Based on [YpsilonTM/homeassistant-addons](https://github.com/YpsilonTM/homeassistant-addons/tree/b2752feb3337e45775c4c141ca920106eec4a946/sigenevlocal2mqtt)
0.2.1, MIT. Bridge and image unchanged. The unofficial bridge may affect
warranty or terms. Source review only, no broker or EVAC connected.

- Under `sigen_evac_local`, check availability and status independently.
  Power is power_w. current/state is a setpoint. Tag states under tag/ID/state
  for 11213, 11215, 11217 are A/B/C amperes. active_phases counts magnitudes
  ≥0.3 A. Idle zero does not identify mode. Values can be retained.
- Tag 12520 names 1_phase, 3_phase, 3_phase_4wire and biphase. This is
  proprietary feedback. Do not infer wiring or switching support from labels.
- Record exact model, hardware revision, firmware, vehicle software, bridge
  commit and HA version privately. Confirm standalone LAN operation and
  offline behaviour, units, signs, freshness and actual currents independently.
- Obtain manufacturer conditions and explicit approval before any hardware
  switching test. Require qualified supervision, verified circuit and vehicle
  limits, independent interlocks and a persistent reboot-safe lockout first.
  Verify each permitted mode and both directions if supported. Record plug
  restrictions, interruption times, current on all phases, restart and faults.
  Keep automatic switching disabled. No known-good firmware is established.

## Five-mode controller rehearsal

Run `python -B -m unittest discover -s tests -p "test_grenz_control.py"` from the
repository root. The controller in `evac_control.py` runs separately from the
read-only integration. Rehearsal.tick takes normalized device feedback and HA
state dictionaries for the request, Predbat status, export tariff and low-rate
slot. Use ISO timestamps with offsets. Only pass a new request after explicit
arming for this plug session. The plan timestamp must cover all tariff inputs.
The demonstration uses a fixed three-phase connection and no phase commands.

| Request | Action when permitted |
| --- | --- |
| BOOST | Charge now without waiting for surplus or cheap rates. Pause for peak export. |
| BYPASS | Charge even during peak export. Ignore solar, price and Predbat schedules. Keep per-phase import limits. |
| OFF_PEAK | Charge inside the Predbat low-rate slot. |
| SOLAR | Require stable surplus net of house battery discharge in Demand. |
| PAUSE | Request stop even without a vehicle percentage or grid allowance. |

A request includes a target from 1 through 100. Target completion holds until
a different request. All starts require fresh vehicle SOC, verified charger
feedback and a current allocation on each phase. Insufficient allocation
stops charging. Except in Bypass, starts also require an allowed Predbat
state and tariff coverage through the next 30 seconds. Switching from Bypass
to another charging mode restores peak export priority immediately. Eligible
requests resume after verified stop and a new current acknowledgement.
Faults require investigation and a newly armed session.

The test adapter records non-retained current/set and command messages only
in memory under simulation/. Feedback always carries commissioned=false.
Never route those messages to real hardware. A commissioning adapter still
needs independent fail-stop behaviour, verified units, identity and freshness,
an authoritative stop signal, and a single site allocator. The allocator must
include pending loads and reserve capacity until stop is confirmed. Only the
remainder can go to other loads. The conservative example gives no credit for
measured EV current and can curtail early. The tests do not establish device
compatibility, charging speed, vehicle SOC accuracy or electrical protection.
