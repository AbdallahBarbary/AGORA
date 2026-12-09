# AGORA

A local Python prototype of agent-led irrigation on an 8 × 8 simulated tomato farm. Four zone agents forecast their cells' soil moisture and recommend irrigation; a Manager agent decides how the shared tank is spent; they talk through a message bus you can watch on the dashboard. The weather is fitted to NOAA data from Tucson, Arizona, and the water amounts follow FAO-56. The dashboard follows the [AGORA design mock-up](dashboard-preview.jpg) (warm dark panels, the field seen from above, a shared tank at the centre).

## Run

Requires Python 3.10 or later. The dashboard runs with the Python standard library. Install the optional PDF report dependency once if you want PDF export:

```powershell
cd path\to\AGORA
python -m pip install -r requirements.txt
python server.py
```

Open http://127.0.0.1:8765 in your browser. Keep the terminal running. Stop it with Ctrl+C.

Run checks with `python -m unittest -v` from this directory. Re-derive the FITTED numbers from the downloaded data with `python calibrate.py`. The data files are git-ignored; `data/README.md` says where to download them. Without them the app and tests still run, and only the calibration check is skipped.

## Agent policies

The dashboard defaults to **BDI + shared diagnosis**. **Baseline** is the reactive
comparison policy. **BDI + planning** is experimental and adds the Manager's
four-hour scheduler. With current tank pricing selected, the two BDI modes use the
same zone code, diagnostic investigation, and water-price signal.

Step the simulation and click a plot to see
its estimated and forecast moisture, goals, active intention, and whether that
intention was adopted, retained, revised, or completed. In **Details**, use
**Intention changes** to see transitions sent to the Manager. Switching policies
starts the scenario again from its seed. The guided walkthrough uses BDI in a separate example run.

**Weather-aware forecasts.** BDI uses measured air temperature and relative
humidity to estimate drying over the next hour. Before there are enough soil
readings to fit a trend, it projects that drying from the current soil estimate.
Once a trend is available, it adjusts the trend for the difference between
current and recent air conditions. This avoids applying the full weather effect
on top of a trend that already includes it. The humidity coefficient is an
uncalibrated assumption for the simulation exercise. Baseline still uses its
original estimator. In step 3 of the walkthrough, expand **Compare the same
soil reading in different weather** to see a controlled example.

BDI zones currently choose a protective dose by balancing squared forecast
moisture deficit against water cost, with monitoring as the alternative. They
retain their goal while it is still useful and check it against the next
observation and the Manager's allocation. The Manager still uses the existing
allocation policy for final proposals. Before allocation, every BDI zone reports
dry plots, downward trends, and urgent demand using the same code. The Manager
shares an outlook based on those reports and observed tank inflow. A zone can
defer a noncritical dose for a cycle when the shared outlook shows that urgent
requests, including those from another zone, can fill the current delivery slot. The selected
plot shows the original proposal and why it changed. Use **Zone evidence** and
**Shared outlook** in Details to inspect the exchange.

For a first-step example, select **Competing water needs** in BDI mode. North
starts critically dry and the other zones start moderately dry. After one step,
inspect an East, West, or South plot and look for a deferred protective dose.

To see plan repair, select **BDI + planning** and **Competing water needs**.
Click **Step one cycle**, then open **Irrigation plan**. The Manager compares
four-hour schedules using the zone forecasts, the tank balance, and the last
observed inflow. Only the first row is executed. Then choose **Pump failure** in
Simulation options and step again. The Manager checks the unfinished schedule
against the new supply and proposals, and shows how much of the old schedule was
still pending when it was revised. The forecast assumes the observed inflow
continues until the next observation. This is a planning policy that requires
no model training. The introductory walkthrough remains available for plain BDI.

In **BDI + planning**, select **24-hour forecast** under **Water pricing** to
try forecast pricing. **Current tank level** is the default for the same BDI
agents and planner. Before the zones propose doses, the Manager projects the tank one day
ahead using the latest observed inflow, any pending doses, and estimated
replacement demand from the usual day/night temperature cycle and current
drying conditions. Pending doses and replacement demand are combined by taking
the larger estimate each cycle to avoid counting the same need twice. The
forecast assumes current supply and drying anomalies persist and does not
assume today's shower persists. It is updated on the next observation.

The Manager broadcasts **×0** for projected surplus, increases the price
when projected reserves fall, and uses the highest price when projected
demand exceeds supply. **Manager overview** records the price actually sent
to the zones, along with projected spill, unmet demand, and ending tank
balance. Saved-run comparisons identify the pricing mode. The simulator's
physical tank limits and the Manager's authority to release water still apply.

In both BDI modes, new patterns of zone stress also trigger a **Contract Net**
investigation. The Manager calls for proposals, the four zones bid or refuse,
and the winning zone reports which dry plots share an edge. The report helps
distinguish clustered readings from isolated ones, while leaving the cause
undetermined from moisture alone. Open **Manager overview** for the finding
and **Details → Diagnostic tasks** for the conversation. The current incident
is kept until the set of affected zones changes. The protocol uses the same
zone code in North, East, West, and South and runs locally.

The **Farm cycle report** shows diagnostic findings in both BDI modes.
After each step, it brings together the agents' estimates, final requests and
deferrals, water actually delivered, and simulated soil moisture before and
after irrigation and weather. Expand the zone breakdown for threshold
crossings and diagnostic evidence. A saved snapshot includes the latest report.
Each BDI zone shares its own simulated air temperature and relative humidity
reading. The Manager compares those readings with the time-of-day reference
and allows for sensor error before asking whether several zones corroborate
hotter, drier conditions. Measured tank inflow is checked separately against
the scheduled supply. Both findings can appear in the same cycle. A soil
cluster by itself leaves the cause undetermined. The humidity model is a
synthetic observation for this exercise and does not change the soil-drying
equations. To try the cases, open **Manager overview**, trigger **Heatwave**
or **Pump failure** in Simulation options, and step one cycle.

## Moisture scale

Moisture is **percent of available water**: 0 = wilting point, 100 = field capacity. A cell is healthy at 60% or more, needs water below 60% (40% of its available water used up, the FAO-56 tomato depletion fraction), and is critical below 30%. The default plot stores 112 L per moisture point. Its size, root depth, and available water capacity determine that conversion.

## The dashboard

**Farm** (the main view), top to bottom:

- **Controls.** Play/Pause, Step one cycle, Skip one day and a Speed switch, with the simulated clock, air temperature and Reset. Below: the scenario, then the four events (Heatwave, Drought, Top up tank, Pump failure), each with a one-line explanation, and the events still running.
- **The field.** The 64 plots in their four zones, seen from above. Colour is soil moisture: brown below the critical line (30%), straw below the irrigation line (60%), green above; the numbers are each plot's real moisture. Blue pipes run from the shared tank at the centre (its dial shows how full it is; the pipes turn grey when it's empty). A blue badge marks plots watered this cycle; each zone shows its average, how many plots need water, a *Stressed* tag and *Receiving water* when it applies.
- **What the Manager is doing.** The farm assessment (normal, local or farm-wide), what was asked for and what was approved, reduced or rejected and why, and a *Water is short* box when the tank can't cover everything.
- **Water tank.** Litres left against the tank's capacity (30,000 L), how many days of average use that covers, the supply coming in (or that the pump has failed), and what has been used, supplied, topped up and overflowed. An empty tank shows a button to top it up.
- **Selected plot.** Click a plot: its real moisture, sensor reading, the agent's estimate and forecast, its recent history, and in plain sentences what its zone agent asked for and what the Manager decided. You can water it by hand from here.
- **Moisture over time.** Each zone's average over the last 7 days, with the 60% and 30% lines, heatwaves and droughts as shaded bands and water added as markers. Hover (or focus it and use the arrow keys) to read every zone at one moment.

**Details** has the agents' message feed (filterable; unchanged repeats are folded) and the decision table, with search, priority and zone filters and a CSV export. **Run history** saves a persistent snapshot of the current simulation to a local SQLite archive. Name each run if you like, select up to four saved runs, compare their moisture, critical plots, tank, water use and latest-cycle decisions, and download a PDF for an archived run. The archive is stored in `agora_runs.sqlite3` beside the server; it is local to this machine and ignored by Git.

Thresholds, sizes, names and amounts on screen come from the server's settings. The page loads its two typefaces (Instrument Sans, IBM Plex Mono) from Google Fonts and falls back to system fonts offline.

## Demonstration

**Water supply.** The farm gets a steady inflow into its tank of **31,000 L a day**, its daily water quota: about what it uses on an average day (64 plots × 0.09% of available water per cycle × 48 cycles × 112 L = 30,966 L). The tank holds **30,000 L**, about a day's quota, as a buffer for bursts of refills; inflow beyond that overflows.

The scenario selector resets to seed 42 for a repeatable walkthrough. **Healthy farm** starts with ordinary moisture and supply. **One zone dries out** starts North much drier to exercise prioritization. **Heatwave week** raises demand and suppresses rain on days 2–5. **Water shortage** starts with a quarter tank and halves normal inflow. **Competing water needs** creates simultaneous demand from multiple zones. Outcomes depend on policy, weather, and seed.

**Events** (in the controls, any time): **Heatwave** (+10 °C for 2 days), **Drought** (no rain, drying ×1.5 for 3 days), **Pump failure** (no supply into the tank for 1 day) and **Top up tank** (adds 5,000 L, up to the tank's capacity). In the selected-plot panel, **Water by hand** adds 1,000 L to one plot without using the tank.

**Guided walkthrough.** Choose **Start guided walkthrough** at the top of the
Farm view. Seven screens explain the farm, sensor reading, first proposal,
shared evidence, revised proposal, allocation, and outcome. **Back** and **Next**
reveal one stage of the same recorded BDI cycle at a time. The example runs in
a separate farm, so opening or leaving it does not reset the live run.

**Playback.** Each cycle is 30 simulated minutes, whatever the speed:

| Speed | Wall-clock |
|---|---|
| Slow (default) | 1 cycle every 3 seconds (a day in 144 s) |
| Normal | 4 cycles a second (a day in 12 s) |
| Fast | a day in 4 s |

**Step one cycle** advances exactly one cycle and **Skip one day** advances 48; both pause playback. Speed only changes how fast you see it: results are the same at every speed and repeat exactly with the seed.

Click any plot to read, in plain sentences, what its zone agent asked for and what the Manager decided. **Details** shows the message feed and the decision table; filter it by zone or priority and export it as CSV.

## How it works

1. Each zone agent builds its **beliefs** from plot readings, local temperature and humidity, recent history, and the Manager’s tank outlook. Probes have a fixed offset, fresh jitter, and occasional dropouts. When a reading is missing, the zone carries its estimate forward using recent trend and actual delivered water. The farm map displays simulator ground truth separately.
2. The zone compares its **desires** to protect crops and conserve shared water. It proposes an **intention** for each plot, with its estimated urgency and water request. All zones use the same decision code.
3. Zones share observations and proposed needs through the message bus. The Manager publishes a farm-wide diagnosis and the shared supply constraint. Zones use this evidence to revise their intentions. The dashboard shows the first proposal, shared evidence, revised decision, and delivery.
4. In planning mode, the Manager evaluates candidate schedules over several cycles under the tank, pump, and per-plot emitter limits. It carries forward unfinished slots and replans after the next observations. The actuator applies only the current slot. Baseline, BDI, and planning use the same simulator and physical limits.
5. Rain and irrigation increase stored soil water up to field capacity. Losses vary with seasonal daylight, time of day, temperature, rain, crop stage, and local soil drying rates. The FAO-56-style stress coefficient reduces transpiration as soil dries below the stress line. The FAO-33 equation turns the accumulated evapotranspiration deficit into a modeled relative yield index.

Defaults for a 30-minute step are 2,000 L total delivery and 150 L per 100 m² plot. These follow from configurable rates of 4,000 L/hour and 3 mm/hour. A full tank can still leave requests pending. The display distinguishes released water, pending requests, tank overflow, and water draining past field capacity.

`server.py` exposes the state and step/reset/refill/event actions on a local HTTP server; a step can advance up to 480 cycles at once (that's how fast playback and **Skip one day** work). `web/` provides the custom browser interface. State lives in memory and is shared between browser tabs. Restarting the server resets it. The simulation advances only while the browser runs it or the user requests a step.

`calibrate.py` re-derives the FITTED weather numbers from the NOAA data in `data/uscrn/` and compares them with the code. `test_engine.py` holds the unit tests. `data/` holds the downloaded calibration data (git-ignored, apart from its README).

## PDF run report

Open **Details** and choose **Download report (PDF)** to create a concise, two-page report from the current in-memory simulation run. It uses AGORA's charcoal, green, soil-amber, and water-blue palette. Page one highlights run metrics, moisture and allocation charts, the Manager assessment, and follow-up recommendations. Page two keeps only the key model settings, limitations, recent events, and clickable source references. It intentionally omits an executive summary, milestone summary, and system architecture/how-it-works section. The report labels results as simulated and does not claim ML performance; the full settings catalogue remains in this README.

The report timestamp uses `Africa/Cairo` by default and also includes UTC. Set `AGORA_REPORT_TIMEZONE` to an IANA timezone (for example `America/Phoenix`) before starting the server to use another local display timezone. Save a run from the dashboard to retain it across resets and server restarts.

## Numbers and sources

Every tunable number in the project, taken from the code (`engine.py` `Config`, `TANK`, `MOISTURE`; `environment.py` `EnvironmentConfig`; `agents.py` `AgentConfig`; `messaging.py`). **FITTED** = estimated from real data, **REFERENCE** = taken from a published source, **ASSUMPTION** = a modelling choice. The data is described in `data/README.md`. Moisture is % of available water (AW): 0 = wilting point, 100 = field capacity.

**Reproducing the FITTED values:** `python calibrate.py` reads `data/uscrn/`, re-derives every FITTED number, prints it next to the value in the code and marks any difference. All of them currently match. A test runs the same check whenever the data files are present.

| Number | Value in the code | Type | Source / note | Where |
|---|---|---|---|---|
| Cell size | 100 m² | ASSUMPTION | 10 m × 10 m cells | `Config.cell_area_m2` |
| Root depth | 0.7 m | REFERENCE | FAO-56 Table 22, tomato (0.7–1.5 m; the shallow end) | `Config.root_depth_m` |
| Available water per metre of soil | 160 mm/m (0.16 m³/m³) | REFERENCE | UMN Extension, loam. A stand-in for FAO-56 Table 19 that still needs verifying (see Known limitations) | `Config.available_water_mm_per_m` |
| Total available water per cell | 11,200 L (112 mm) | REFERENCE (derived) | 100 m² × 0.7 m × 160 mm/m | follows from the three above |
| Litres per point | 112 L | REFERENCE (derived) | 11,200 L ÷ 100 points, so 1 point = 1% of AW; a test checks it against the three inputs | `Config.litres_per_point` |
| Irrigation trigger | 60% | REFERENCE | FAO-56 Table 22, tomato depletion fraction p = 0.40 (40% of AW used up) | `Config.trigger` |
| Target | 100% (field capacity) | ASSUMPTION | Irrigation refills a cell to field capacity | `Config.target` |
| Critical level | 30% | ASSUMPTION | Well past the stress line; served first in shortages | `Config.critical` |
| Daily water use | ~5 mm/day → 0.09% of AW per 30-min cycle at the mean temperature | REFERENCE ⚠ | "FAO-56 tomato water use" ÷ 112 mm AW; a prototype midseason crop-demand setting. Cites FAO-56 generally, not a table or an ET₀ × Kc calculation | `EnvironmentConfig.base_drying_rate` |
| Heat effect | +2% drying per °C above the mean (−2% below), floor ×0.2 | FITTED (floor: ASSUMPTION) | USCRN Tucson day-to-day soil moisture loss on rain-free days. Noisy: `calibrate.py` estimates 1.6% (90% range 0.4–2.8%), and other choices of days give 1.6–3.2%. 2% sits inside that range, so it was kept | `drying_per_degree`, `min_drying_factor` |
| Temperature cycle | mean 22.6 °C, ±5.6 °C, hottest at 15.2 h (17.0–28.2 °C) | FITTED | NOAA USCRN hourly, Tucson 11 W, 2024–2025. The sine is the daily cycle's main harmonic; the real hour-by-hour average runs 16.7–28.6 °C | `mean_temp`, `temp_amplitude`, `peak_hour` |
| Shower chance | 0.0037 per dry 30-min cycle (~65 showers a year) | FITTED | NOAA USCRN hourly precipitation, Tucson 11 W, 2024–2025 | `rain_chance` |
| Shower length | 2–6 cycles (1–3 h), uniform; mean 2 h | FITTED (a range chosen to keep the mean) | Data: mean 2.05 h, typical 1–4 h (10th–90th percentile), full range 1–9 h. The range keeps the data's mean length rather than covering every shower | `rain_ticks` |
| Rain per cycle | 0.40–1.12% of AW per rainy cycle, uniform; mean 0.76 | FITTED (a range chosen to keep the mean) | Data: per-hour intensity median 0.40, mean 0.76, middle half 0.18–0.94, heaviest hours more. The range runs from the median and keeps the mean, so annual rain matches (model 197% of AW a year, data 202%) | `rain_points` |
| Evaporation while raining | ×0.3 | ASSUMPTION | Cloudy, humid air | `rain_drying_factor` |
| Cell drying spread | each cell × 0.8–1.2 (1 ± 0.2), smoothed in patches, farm average exactly 1 | ASSUMPTION | | `drying_spread`, `smoothing_passes` = 3 |
| Sensor noise | ±9.375 points, uniform | ASSUMPTION | METER TEROS 10 tech specs: ±0.015 m³/m³, the midpoint of the ±0.01–0.02 soil-specific-calibration accuracy, ÷ 0.16 m³/m³. Worst case: generic calibration ±0.03 m³/m³ = ±18.75 points | `Config.sensor_noise` |
| Water supply | 31,000 L a day, steady, into the tank | ASSUMPTION (the farm's daily water quota) | About the farm's average daily water use: 64 plots × 0.09% × 48 cycles × 112 L = 30,966 L | `Config.supply_litres_per_day` |
| Tank capacity | 30,000 L | ASSUMPTION | About one day's quota, a buffer for bursts of refills; inflow beyond it overflows | `Config.tank_capacity_litres` |
| Scenarios | supply ×1 / ×1.5 / ×1 / ×0.5; tank full / full / full / a quarter; moisture 55–100% (One zone: North 18–36%; Water shortage 50–90%); Heatwave week: heatwave and drought on days 2–5 | ASSUMPTION (scenario settings) | | `engine.SCENARIO` |
| Top-up / hand-watering | 5,000 L into the tank (up to capacity) / 1,000 L onto one plot | ASSUMPTION | Dashboard events | `refill_litres`, `manual_water_litres` |
| Heatwave / drought / pump failure | +10 °C for 2 days / no rain and drying ×1.5 for 3 days / no supply for 1 day | ASSUMPTION | Dashboard events | `heatwave_*`, `drought_*`, `pump_failure_ticks` |
| Decision cycle | 30 minutes | ASSUMPTION | | `Config.tick_minutes` |
| "Stressed" zone | more than a quarter of its cells (> 4 of 16) estimated below the trigger | ASSUMPTION (project design) | | `AgentConfig.stressed_share` |
| "Farm-wide" problem | 3 or more stressed zones (1–2 = local) | ASSUMPTION (project design) | | `AgentConfig.farm_wide_zones` |
| Urgency below critical | points below 30% count double | ASSUMPTION (project design) | | `AgentConfig.critical_stress_weight` |
| Utility weights | benefit 0.5, urgency 0.3, cost 0.2 | ASSUMPTION | The project deck | `AgentConfig` |
| Water price | ×1 when the tank is full (30,000 L), rising to ×3 when empty | ASSUMPTION | A full tank counts as plentiful | `comfortable_tank`, `scarcity_price` |
| Forecasting | 1 h ahead; 96-reading (2-day) window; trend from 48 readings; act from 4 readings unless critical; part of the gap = ½ | ASSUMPTION | | `AgentConfig` |
| Feed folding | an unchanged repeat within 6 cycles (3 h) folds into one entry | ASSUMPTION | | `MessageBus.fold_cycles` |
| Guided walkthrough | One BDI cycle in Competing water needs, revealed in seven manual steps | ASSUMPTION (example setting) | | `server.py` `walkthrough` |

### Numbers still without a label or a precise source

- **Daily water use** (~5 mm/day) cites FAO-56 in general, not a table or an ET₀ × crop-coefficient calculation.
- **Temperature shape:** the daily cycle is a pure sine wave, an unlabelled modelling choice. The real Tucson cycle is lopsided (slow evening cooling), which the sine flattens by 0.3 °C at the cool end and 0.4 °C at the hot end.
- **Display only:** the Manager calls water "scarce" above 50% scarcity in its broadcast text. It doesn't affect any decision.
- **Farm layout and run settings:** 8 × 8 grid in four 4 × 4 zones, seed 42 (`engine.py`). These are structural rather than calibration numbers.
- **Display and memory limits (not model parameters):** 60 history points per cell, 500 decisions in the log, 20 events, 150 feed entries sent to the browser, 300 kept on the bus, a 1,000,000 L refill limit, a 4 KB request limit and port 8765.

### Known limitations

- **Available water is a stand-in.** 160 mm/m for loam comes from UMN Extension and is used in place of a value from FAO-56 Table 19, which still needs verifying for this soil. Total available water per cell, litres per point, and every litre amount in the project scale with it.
- **The heat effect comes from day-to-day data, not hourly.** USCRN's hourly soil moisture at Tucson was too noisy to show a usable hourly dry-down, so the heat effect comes from day-to-day losses on rain-free days. It's noisy: the main estimate is 1.6% with a 90% range of 0.4–2.8%, and other choices of days give up to 3.2%. It also can't show how drying changes within a day.
- **The sensor profile is configurable and synthetic.** ±9.375 points assumes a soil-specific calibration that reaches the middle of METER's ±0.01–0.02 m³/m³ claim. METER's generic figure (±0.03 m³/m³ = ±18.75 points) is the worst case, and independent tests found errors near ±0.03 m³/m³ even after calibration. Each probe also has its own seeded fixed offset and seeded dropout process. The fault frequencies are assumptions.
- **Rain uses even ranges, not the real distribution.** Showers and their intensity are drawn evenly from ranges that keep the data's averages and annual total. Real Tucson rain is lumpier: most showers last an hour, and a few heavy storms bring much of the year's rain.
- **The water supply is a modelling choice.** A steady 31,000 L a day into a 30,000 L tank stands in for a real allocation: it doesn't vary by season, time of day or a water authority's schedule, and the tank has no losses.
- **The USCRN station only measures soil moisture at 5 and 10 cm**, shallower than the 0.7 m root zone, and 2024 has nightly gaps from 1 January to 20 February.

### Model notes

Each cell dries at the base rate times its own drying scale. The scales sit around 1 (about 0.8–1.2), come in slow- and fast-drying patches made with the same smoothing as the starting moisture, and average exactly 1 across the farm, so the base rate is the farm-average rate. The agents' water cost is a share of the cell's available water, not litres, so their decisions don't change when the litres-per-point conversion does. None of this is an agronomic recommendation.

The farm map shows internal simulator state. Agents receive noisy sensor values (not clipped, so they can read past 0 or 100) and act on their smoothed estimate; the selected-plot panel shows the real moisture, the raw reading, the estimate and the forecast separately. History retains 60 points; the decision log and export retain the latest 500 per-cell decisions. Zone totals describe the latest cycle, while tank usage is cumulative.

The agents use a BDI decision model, shared diagnostic evidence, and receding-horizon planning. The trend estimator uses simulated sensor history. AGORA simulates irrigation. Temperature control, seeding, lateral water movement, and hardware actuation remain outside the simulation.

## Validation and repeated evaluation

- `python validate_model.py` replays real rain, temperature, and solar radiation against soil moisture measured at 5 and 10 cm. It fits a separate shallow-layer parameter on 2024–2025, keeps 2023 held out, and compares with persistence, which predicts that the last moisture observation will hold. The 2023 replay had an MAE of 0.0047 versus 0.0062 m³/m³ at 24 hours (329 windows), and 0.0065 versus 0.0094 at 48 hours (163 windows). See [data/README.md](data/README.md) for files. This checks the shallow-soil water balance. Field validation of the 0.7 m tomato root zone and crop yield requires corresponding field measurements.
- `python evaluate.py --seeds 20 --days 10 --workers 4` compares three policies over four scenarios with matched random seeds. It reports mean and sample standard deviation for dry and critical plot-steps, water delivered, tank overflow, final tank volume, and relative yield index. Current-level pricing is fixed across policies for this comparison. Use `--first-seed` and repeatable `--scenario` options to select a different batch.
- Weather calibration reflects the Tucson station; the daily solar curve, seasonal temperature amplitude, crop-stage curve, and soil/emitter settings are configurable prototype assumptions. The crop index is relative to modeled water-unlimited yield over the same run.

Physical model references are [FAO-56 water stress](https://www.fao.org/4/X0490E/x0490e0e.htm) and [FAO crop yield response to water](https://www.fao.org/4/i2800e/i2800e.pdf).



### Before and after the simulation changes

The reference is commit `9cffa43`. The comparison holds the policy, scenario, run
length (10 days), and seed range (42–61) fixed. It measures the combined effect
of changes to delivery, weather, soil, and sensors. For example, using BDI in
the one-zone drought:

| Measure (mean ± sample standard deviation) | Reference | Current |
|---|---:|---:|
| Highest delivery in any 30-minute cycle per run | 29,911 ± 400 L | 2,000 ± 0 L |
| Irrigation delivered over 10 days | 173,299 ± 38,106 L | 182,831 ± 37,217 L |
| Critical plot-steps | 8.3 ± 8.2 | 41.5 ± 28.2 |

A critical plot-step counts one plot below the critical line at the end of one
cycle. The revised farm can still run short of delivery capacity while the tank
has water. The earlier simulator could eliminate a large soil deficit in one
step. The reference run has no yield index, so compare that metric within the
current model. To reproduce the version comparison, extract commit `9cffa43`
into a separate folder and run
`python evaluate.py --reference path/to/reference --seeds 20 --days 10 --workers 4`.

### Policy comparison on the current simulation

All policies use the same simulator, scenarios, seeds, and current-level water
pricing. Compare BDI with baseline for the combined effect of the BDI policy and
agent coordination. Compare planning with BDI for the added scheduling effect.
The evaluator prints matched per-seed differences and their spread.

| Scenario | Baseline irrigation | BDI irrigation | Baseline yield index | BDI yield index |
|---|---:|---:|---:|---:|
| Healthy | 192,245 L | 99,144 L | 99.5% | 93.6% |
| One zone dries out | 281,824 L | 182,831 L | 99.1% | 91.5% |
| Heatwave | 279,179 L | 193,797 L | 98.2% | 91.1% |
| Water shortage | 159,108 L | 105,348 L | 95.7% | 89.8% |

In the one-zone drought, BDI averaged 41.5 critical plot-steps versus 47.5 for
baseline. It also had more plot-steps below the ordinary stress line and more
tank overflow. In the other three scenarios the critical count was zero for all
policies. Planning tracked BDI on all four scenarios at the reported precision
for yield and stress. Its role is an experimental comparison and a demonstration
of schedule repair after a change in inflow.
