# AGORA: plan to meet the rubric

Branch `rubric-requirements`, cut from `2c9f72f` on 20 December 2026. Nothing in the code has been changed yet.

**Priority: the agents working on the real pots.** The simulation is kept for only two jobs: a safe place to test agent code shared with the pots, and a small simulated scaling test, because the rubric asks for "physical and simulated trials".

Every code file, test, web page and hardware file was read before writing this. For the slides, only the text was read. Items marked **(tested)** were confirmed by running the code. Items marked **(from code)** come from reading it.

## 1. Ground rules

1. `main` stays untouched until both teammates have checked this branch.
2. No changes to `AgoraRelay.ino`, the wiring or the USB messages, so nothing needs re-uploading to the Uno.
3. The browser's saved data (`agora.relay.v1`) is never overwritten or reformatted. The project gets a copy; restoring from it is a separate button that asks first.
4. The current watering rule keeps control of the pumps until the agents have been compared with it. There is always a switch back.
5. Pot safety limits stay: at most 10 mL and 2 seconds per pulse, 5 minutes between pulses on the same pot, one pump at a time, and a stop when the water is low.
6. Sample, simulated and live data are never mixed in a table, chart or log.
7. Every result we report comes from a saved, dated file. Failed runs are kept.

## 2. Problems found while reading

### Affecting the real pots

| # | Problem | Evidence | Fixed in |
|---|---|---|---|
| 1 | **Small doses lock the pumps.** The page expects moisture to rise by at least 2 points after every pulse. A 2 mL dose in a pot with a 200 mL span should only raise it by 1 point, so a correct dose is treated as a fault. If the span is above 500 mL, no dose can ever pass. | Doses tested; lock from code (`pots.js`, `showResponse`) | Step 1 |
| 2 | **A pot wetter than its "drained" calibration counts as a broken probe.** This can happen right after watering, and can lock the pumps. | From code (`pots.py`, `_level`) | Step 1 |
| 10 | **The Uno can silently refuse a pulse.** Each pulse must name the Uno's current 250 ms reading. If the command arrives after the next reading, the Uno ignores it without replying. The page then locks all pumps and counts a dose that never ran. | From code; timing modelled, not measured | Step 1 |
| 11 | **A second dose on the same pot can be sent too early.** The page and the Uno time the 5-minute wait separately. If the page finishes first, the Uno refuses and the pumps lock. | From code; timing modelled, not measured | Step 1 |
| 12 | **A wrong tag scan can erase calibration.** Assigning an invalid, unknown or different tag clears that station's dry, wet and span values. | From code (`pots.js`, `assign`) | Step 1 |
| 13 | **Tag, crop, calibration and log data exist only in one browser.** They're stored in `localStorage` for one browser and one address. Clearing the browser or using `localhost` instead of `127.0.0.1` loses them. | From code (`pots.js`) | Step 2 |
| 3 | **Sample and live requests look the same to the server.** Saving readings today would store practice data as real. | From code (`pots.js`, `assess`) | Step 2 |
| 4 | **The Manager's wait counter is wrong.** It counts plots that are being watered and misses voluntary deferrals. The pots will use this code once the agents run them. | Tested in simulation | Step 3 |

Problem numbers match the earlier version of this plan.

### Simulation only (low priority)

| # | Problem | Fixed in |
|---|---|---|
| 5 | One plot waited 88 hours below its stress line with no water (tested). | Step 8, if time allows |
| 6 | Message order changes between identical runs; the numbers don't (tested). | Step 0, a one-line fix in code shared with the pots |
| 7 | The policy selector is hidden on the dashboard (from code). | Step 8 |
| 8 | The README's policy table is out of date (tested). | Step 9 |
| 9 | `validate_model.py` needs a missing 2023 NOAA file (tested). | Not planned |

### Traps to avoid when changing the code

| Trap | What we do |
|---|---|
| The pots page asks for advice every 1.2 seconds and ignores older answers. Slow answers mean no watering. | Keep answers under 300 ms. Today: 26 ms normally, up to 308 ms while the simulation skips 10 days (tested). |
| A database error inside pot advice drops the connection (tested). | Catch it, still return the advice, and show "not being recorded" on the page. |
| The agents plan in 30-minute cycles, but the page asks every 1.2 seconds. | Agents decide once per 5-minute round. Requests in between reuse that decision and repeat the safety checks. |
| Agent messages round to whole litres, so a 10 mL dose reads "0 L" (tested). | Run the pot agents in mL and give the messages a unit setting. |
| The agents think 30,000 L is a full tank, so 10 mL looks like an extreme shortage (price ×3, tested). | Set the pot tank size to the round's budget. |
| With normal pricing, the agents want to refill a pot to 100%: 100 mL where the stress line needs 20 mL (tested). | Give pots a separate, lower refill target. |
| The agents' evidence messages expect air temperature and humidity. The Uno has no air sensor. | Use the existing no-weather forecast path and skip the hot-air finding for pots. |
| The agents' trend needs 48 readings before it fits a slope. | Set the pot agents' reading count and spacing from the saved pot data. |
| The browser test opens the first foldout in a pot card and expects calibration. Focus in a pot input pauses watering. | Add new content below calibration, with no new inputs inside the cards. |
| Your teammate is editing `pots.js` and `pots.html` too. | Put new page code in a new file and keep edits to those two files small. |

## 3. What each requirement needs on the real pots

| Requirement | Already there | Work needed | Evidence we will show |
|---|---|---|---|
| **Core accuracy** | Live soil readings, timed pumps, request and allocation | Save every reading and dose. Planned, estimated and measured mL, unmet demand, on-time service, wait time, capacity breaches | Table per pot |
| **Decision strategy** | A simple rule chooses doses for the pots. The full agents only run in the simulation | Agents use the real readings and ask for an amount **and a time slot** | One real example each of irrigate, wait and release |
| **Dynamic adjustments** | Adjustable water budget per round | Agents negotiate over the real budget; deferred and unmet water is recorded | Two-pot trial before and after watering, repeated with less water |
| **Continuous improvement** | Nothing on the pots | Fixed, independent and cooperative schedules on the pots; metrics from saved data; forecast MAE and RMSE against the last reading; germination counts | Dated result files and comparison tables |
| **User interaction** | Live and sample labels, stress line, reasons | Reading time and age, units, trend, target range, scheduled and actual water, a sensor check | Page captures next to the raw sensor value |
| **Integration** | Nothing connects a pot reading to the agents | One trace number from reading to agent, negotiation, reservation, pump and next reading. Reconcile water | A full trace of one real dose, and a water balance |
| **Scalability** | Nothing measured | Physical: more requests per round at the same water budget. Simulated: more zones at the same capacity | One physical table and one simulated table, kept separate |
| **Invalid input** | Probe range checks, USB timeout, pump cooldown, low-water stop | Stale-sensor warning, recorded fallback and recovery, disputed reservations, retry limit, diagnosis checked against the known cause | Physical fault test results, including failures |
| **Presentation** | Slides | Physical demo script and updated slides | Rehearsed demo and a backup recording |
| **Documentation** | README and wiring guide | Layout, calibration, rules, limits, contributions, results | Final report with sources for every number |

## 4. The work, in order

Each step ends with all tests passing. Physical trials start in step 2, as soon as recording works.

### Step 0: safety net

- Run the 114 existing tests and your teammate's browser test before any change. The browser test needs Playwright, which is not installed here.
- Make agent message order repeatable (problem 6).
- Add `test_unchanged.py`. It records current simulation results so any accidental change to the shared agent code fails a test.
- Keep `test_pots.py` and `test_relay.cjs` unedited. New checks go in new tests.

**Done when:** all of these pass on the unchanged code.

### Step 1: fix the pump problems

These are fixes to the page and server only. Your teammate agrees to them first, because they change when pumps run or lock.

| Problem | Fix |
|---|---|
| 1 | Compare the rise with what the dose should cause. If it's too small to measure, record "inconclusive" instead of locking. |
| 2 | Allow a small margin past the wet calibration and treat it as fully wet. The dry side stays strict. |
| 10 | Send a pulse only right after a fresh reading. If the Uno never starts it, record "not started", keep the dose unspent, and don't lock. |
| 11 | Wait a few extra seconds on the page before repeating a dose on the same pot. |
| 12 | Keep calibration when a scan fails, and ask before clearing it. |

Also explain on the page when a dose is too small for the pump's shortest pulse.

**Done when:** the browser test passes, new tests cover each fix, and your teammate confirms one pump still runs into a measuring cup.

### Step 2: record the pots and back up the browser data

New `pot_log.py`, stored in `agora_pots.sqlite3` (kept out of Git, exported to CSV for results).

| Record | Contents |
|---|---|
| Trial | Name, schedule, start and end, code version, notes, outcome (including failed) |
| Setup copy | Tag-to-ID links, tag-to-crop registry, calibration, pump flow, soil tests and the watering log, as saved in the browser |
| Reading | Time, pot, raw value, moisture %, valid or the reason it isn't |
| Decision | Trace number, forecast, request, slot, allocation, reason, and whether the rule or the agents decided |
| Delivery | Trace number, planned mL, pump time, estimated mL, measured mL, result |
| Follow-up | Reading before and after, expected and actual change |
| Fault | Type, start, detected, recovered, fallback used |
| Germination | Pot, seed type, seeds sown, date, number sprouted |

- Requests are marked live or sample. Sample data is never stored.
- The page reports each pulse start and end. Unsent events wait in the browser under a separate storage name and are sent once.
- A "Save setup to project" button copies the browser data without changing it. A "Restore setup" button asks first and shows what will change. This covers problem 13.
- `/api/pots` keeps its current answer and adds a trace number.
- If the database fails, watering continues and the page shows that recording has stopped.

**Done when:** sample data is never stored, a repeated event is stored once, a saved setup can be restored in a fresh browser, and watering still works when the database is locked.

**Physical trials you can start after this step:** sensor check and dose accuracy (section 5).

### Step 3: connect the agents to the pots

New `pot_agents.py`: one zone agent per pot, the Manager, the message bus and negotiation, working in mL. The traps in section 2 are handled here.

1. **Advise:** the current rule waters. The agents' decisions are saved beside it and shown on the page.
2. **Compare:** review at least one day of saved decisions together.
3. **Bench test:** your teammate runs one pump into a measuring cup with the agents in control.
4. **Control:** switch the agents on from the page. Switching back takes one click.

Also in this step:
- Fix the wait counter (problem 4) and count waiting as time below the stress line without water.
- **Stale or invalid reading:** the agent waters nothing and shows its last estimate as old. It resumes after a set number of valid readings. Each fallback is recorded.
- If the server restarts, the agents rebuild their history from the log.

**Done when:** the browser test passes in both modes and one real dose can be traced from reading to next reading.

### Step 4: time slots and reservations on the pots

New `reservations.py`.

- A request names an amount, the earliest slot and the latest useful slot. A slot is one 5-minute round.
- States: requested, reserved, delivered, released, expired, disputed.
- Limits: the round's water budget, one pulse at a time, at most 10 mL per pot, one reservation per pot per slot.
- Disputes are settled by critical need, then deadline, then longest wait, then pot name. The loser is offered the next slot, at most 3 times, then recorded as unmet.
- A reservation is released when a new reading removes the need, and the water goes to the next pot.
- A maximum-wait rule moves a pot forward once it has waited too long.
- Reserved water must always equal delivered + released + expired + still waiting.

**Done when:** no slot is ever overbooked in randomised tests, a forced dispute resolves as expected, and the reservation totals add up.

### Step 5: the pots page

- Each pot shows its reading time and age, raw value and %, trend, target range, reserved slot, planned and delivered water, and the agent's reason.
- The agents' messages and negotiation are shown on the page.
- A "Check this value" panel shows how the raw number becomes a percentage, and lets you record a manual check.
- A clear warning appears for stale or disconnected sensors.

**Done when:** every number on a pot card can be matched to a saved record.

### Step 6: compare schedules and compute results

| Schedule on the pots | How it works |
|---|---|
| Fixed | A timetable set in advance from crop demand. Ignores the sensors. |
| Independent | Each pot's agent uses its own sensor and a quarter of the budget. No messages and no sharing. |
| Cooperative | All four agents with negotiation, reservations and the maximum-wait rule. |

`pot_results.py` builds every table from the saved log:

| Metric | Definition | Unit |
|---|---|---|
| Time in range | Share of time between the stress line and the target | % |
| Critical dryness events | Times a pot crosses below its critical line | count |
| Longest wait | Longest time below the stress line without water | hours |
| Shortfall | Protective water needed but not delivered | mL |
| On-time service | Reservations delivered in full in their slot | % |
| Capacity breaches | Rounds where released water went over the budget | count |
| Missed slots | Reservations not delivered in their slot | count |
| Planned vs measured water | Difference per pulse | mL |
| Forecast error | MAE and RMSE one hour ahead, compared with the last reading as a forecast | moisture points |
| Messages per round | Messages sent on the bus | count |
| Scheduling time | From readings received to schedule ready | ms |
| Sensor-to-dashboard delay | From USB message received to value shown; the Uno adds up to about 250 ms before that | ms |
| Schedules ready in time | Schedules finished before the first watering action | % |
| Diagnosis accuracy | Local or farm-wide answer compared with the known cause | % |
| Fallback frequency | Decisions made without a valid reading | % |
| Germination | Seeds sprouted out of seeds sown, by day | % |

Each table states the unit, number of trials, spread and change from the first dated run. "Unseen trials" are later runs on the pots, done after the settings are frozen.

**Done when:** one command rebuilds every table from saved files.

### Step 7: physical trials

Done by the team. See section 5.

### Step 8: small simulated tests

- A scaling test with more zones and requests at the same capacity. Results are labelled simulated.
- Label the main dashboard "Simulated data".
- If time allows: the plot that waited 88 hours (problem 5), and bring back the policy selector (problem 7).

### Step 9: documents

Update the README, replace the old policy table, update the wiring guide for any page changes, write the report and refresh the slides. The report covers layout, sensor placement and calibration, agent rules, setup, limits, contributions and all results, including failures.

## 5. Physical trials

| Trial | When | What to do |
|---|---|---|
| Sensor check | After step 2 | Compare the displayed value with the raw reading and a manual check for each pot |
| Dose accuracy | After step 2 | Planned against measured mL for each pump, at least 5 pulses each |
| Forecast | After step 2 | Compare one-hour forecasts with the reading an hour later, with no watering in between |
| Agents advising | Step 3 | At least one day of agent decisions saved beside the current rule's |
| Two competing pots | After step 4 | Both below their stress line, water for one; then repeat with less |
| Disconnected probe | After step 4 | Unplug one probe, record the warning, fallback and recovery |
| Low water | After step 4 | Drop the float, record that the pumps stop and how the agents react |
| Schedules | After step 6 | Fixed, independent and cooperative for equal periods from similar starting moisture |
| More requests | After step 6 | Lower the budget per round so more requests compete, then record timing and waits |
| Germination | From planting | Same seed type and number per group, counted daily |

## 6. Files that will change

| File | Change | Risk to the hardware |
|---|---|---|
| `web/pots.js`, `web/pots.html`, `web/pots.css` | Pump fixes, small connections to new code | **High.** These control the pumps, and your teammate edits them too |
| `pots.py` | Wet-side margin | Medium |
| `server.py` | New addresses, error handling, logging | Medium |
| `pot_log.py`, `pot_agents.py`, `reservations.py`, `pot_results.py`, `web/pots-live.js` | New | Low until the agents get control |
| `agents.py`, `negotiation.py`, `bdi.py`, `diagnostics.py` | Units, message order, wait counter, missing air data | Medium: shared by the pots and the simulation |
| `engine.py`, `web/app.js`, `web/index.html` | Scaling settings, "Simulated data" label | None |
| `hardware/AgoraRelay/AgoraRelay.ino` | **None** | None |

## 7. What only the team can do

**Start now, because it can't be sped up**
- Plant the seeds. Record the date, seed type and number per pot. Lettuce and wheat usually sprout first; peppers can take two weeks or more.
- Push any unfinished hardware code.
- Don't clear the browser on the calibration laptop. Always open `http://127.0.0.1:8765/relay`.

**Before step 1:** agree to the pump fixes.

**Before step 3:** send the calibration numbers, pump flow rates and test notes.

**Please confirm with the TA**
- Is one set of four pots, running one schedule at a time, accepted as "matched conditions"?
- Is weighing or a measuring cup accepted for actual water? There is no flow meter.
- Should germination be compared between schedules, or only reported?

**Still unknown:** the submission date, and the marks per item (cut off in the screenshots).

## 8. If time runs short

Do not skip steps 0–3: without them, the agents can't run the hardware safely. After that, keep steps 4 and 5. If time is still short, drop step 8 except the scaling test, then run fewer schedule trials in step 6. Run fewer trials before dropping a whole requirement.

## 9. Limits we should state openly

- Four pots are a small demonstration, not proof of how a real farm would perform.
- Pump volumes are estimates unless measured.
- Moisture % is relative to each pot's own calibration.
- Physical schedules run one after another, so the weather and plants differ between them.
- Scaling beyond four pots is shown only in simulation.
