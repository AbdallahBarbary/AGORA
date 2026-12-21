# AGORA • Simple RFID and relay build

**Automatic watering is enabled on connection. Pause before moving pots or changing calibration. Keep the tab visible and stay nearby.**

## 1 Lay out the farm

Use four draining pots with separate saucers on a 60 × 60 cm base. Put tomato and lettuce at the back, pepper and wheat at the front. Label each station, probe and tube 1 to 4. Keep the reservoir below the outlets and electronics above the trays, away from water.

## 2 Load the Uno with motor power disconnected

Install MFRC522 1.4.12 via Library Manager. Close Serial Monitor and disconnect the dashboard. To reproduce the tested build, run `arduino-cli compile --build-property "compiler.cpp.extra_flags=-DMFRC522_SPICLOCK=250000u" --fqbn arduino:avr:uno --upload -p COM5 hardware/AgoraRelay` with the correct port and motor power disconnected.

From the project folder run python server.py and open http://127.0.0.1:8765/relay in desktop Chrome or Edge. Select Connect Uno.

## 3 Register four tags

For RC522 use one dedicated 13.56 MHz MIFARE Classic 1K or 4K tag per pot. With power disconnected, wire 3.3V and common GND, MISO to D12, and use 5V to 3.3V level shifting for D9 → RST, D10 → SDA, D11 → MOSI and D13 → SCK. Leave IRQ open.

Hold one keychain on the RC522 and click Read tag. The Uno reads only the factory UID. The project maps the original blue keychain to ID 32. Other tags display their UID by default. To give a tag a local ID, enter a unique ID (1–32 letters or digits), click Link ID and confirm. Browser links override the project defaults. Choose a station and crop for a new ID or Look up tag for an existing one, then click Assign tag. Crop records stay in the browser. Reading pauses watering. Rescan after moving pots or reconnecting. Check all stations before resuming. A separate USB keyboard scanner can still enter IDs directly.

## 4 Calibrate the soil probes

Open Calibrate pot. Record the ADC number for a dry sample of the same mix and again after wetting and draining. Use at least 50 counts of separation. Enter the weight difference in grams as Span in mL. Check that adding water raises the displayed percentage. Repeat for each pot.

## 5 Test one pump before connecting the rest

For Pump 1 (North, D2), connect the Uno over USB with pump power unplugged. In Water manager click **Pause / stop**. Verify the wiring, fuse, flyback diode and cutoff, submerge the pump and secure its hose over a measuring cup. Once the float reads **Water above float** and the setup is ready, enable pump power, check the confirmation box and click **Test Pump 1 · 1 second**. Check the cup for flow and verify it stops. The dashboard confirms only the relay pulse. Use the physical cutoff if flow continues.

The manual test needs no soil reading or tag. The Uno stops on low water or loss of dashboard keepalives. Pump 1 has a five-minute cooldown. Automatic watering stays paused after the test.

Have the lab verify the normally open contacts and the cutoff. With the hose in a measuring cup, have the lab time a primed pump at 5 V. Divide collected mL by running seconds. Enter that rate for its station. Repeat for each pump. Use slower pumps if the smallest pulse delivers too much.

## 6 Automatic dosing

After setup, leave the input field. AGORA automatically sends eligible doses after a four-second settling period. The shared budget renews five minutes after the first pulse. Pause / stop interrupts watering. The last 50 results are saved in this browser. A missing follow-up, or a rise well below what the dose should cause, requires inspection before repeating. A dose too small to measure is logged as inconclusive and does not lock. If the Uno does not start a pulse, no water is counted and AGORA retries; three refusals in a row require inspection. AGORA limits a pulse to 0.2–2 seconds and at most 10 estimated mL. If the dose is too small, the pump stays off. Use the power cutoff if flow continues. Check the soil again in five minutes.

## Zone agents

Each pot has its own zone agent: North, East, West and South. Each agent keeps its own five-minute clock and asks the Manager for a round when its next look is due. An agent that stays silent for five seconds is left out of that round, so it can't hold up the others. In a round, each agent turns its own raw probe value into moisture, judges whether to trust it, and the four agents share what they see with the Manager and propose doses. They then negotiate over this round's water. Their decisions appear on each pot card and their messages under Agent messages this round. The agents decide the watering. The 10 mL, 2-second and 5-minute limits and the low-water stop still apply. For testing the page and pumps with fixed doses, choose Simple rule (testing only) under Water decided by; the agents' decisions are still shown. Choose Agents to switch back. Each round is a time slot. Water given in a round is reserved for that slot, and a pot that still needs more books its next dose in a later slot. If two pots want the same slot, the one with critical need wins. After that comes a pot not just watered, then the sooner deadline, then the pot further below its limit, then the longer wait. The other pot moves to the next slot; after three moves its need is recorded as unmet. A reservation is released when the pot no longer needs water or loses its reading. A pot that has waited three rounds below its stress line stops deferring and is treated as urgent. The round line on the page counts reservations delivered on time, missed, moved and unmet. A pot that loses its reading gets no water until two good rounds have passed. The server always starts with the agents deciding.

## The tank

Type how much water is in the tank under Water manager and click Set tank, for example 100 mL. The Manager takes every pulse off it, using the volume estimated from pump time. An interrupted pulse counts as its whole planned dose, because its real volume is unknown. As the tank empties the water price rises from ×1 to ×3, so the agents ask for less. The Manager never promises more than what is left, and any pot can use the water until the tank is empty. After refilling, type the new amount; it counts as a full tank. The amount survives a restart when recording is on. It is only an estimate: if the float reads low, the pumps stop whatever the page says. Without an amount, only the budget for each round limits the water. The simple rule for testing ignores the tank amount, but its pulses are still taken off it.

## Watering a pot by hand

Each agent watches its probe between rounds. If moisture rises more than 10 points above its last look, and more than the pump's own doses explain, the agent asks the Manager to hold its water and checks at least three more readings, about four seconds in all. If the rise is real, it starts its belief afresh, drops its goal and gives its water back. The Manager cancels that pot's reservations and starts a new round at once, and the page says what happened, for example "North got wetter: 50% → 90%. It gave up its 10 mL, and East gets it." If the pump has already used this round's budget, the next pot is named and gets its water when the budget renews. Water added by hand is not taken off the tank. A smaller rise is not announced; the agent takes it into account at its next look. In the first five minutes after a pump dose, a rise must be larger to count: with a 200 mL span and a 10 mL dose, more than 25 points.

## What the agents tell the Manager

Only what it needs to decide: how far the pot is from its own limit now and in an hour, how long it can wait, how much water it would like and the least it needs. For example: "I'm 10% below my limit, and in an hour I'll be 15% below. I can't wait. I'd like 50 mL and need at least 20 mL." It also says when it is critical or can't trust its probe. The hour ahead needs at least three readings over ten minutes; until then the agent says it doesn't know yet.

The Manager puts critical pots first, then the pot that needs water soonest, then the one further below its limit now, then in an hour, then the longer wait. If several pots are critical in the same round, they share its water in proportion to what they need. Water already reserved for a round is still given first. The moisture, the limit and FAO-56 details are never sent; they stay on the pot cards and in the saved log.

## Choosing a crop

Each agent looks up its own crop in FAO-56 Table 22 (87 crops) and sets its stress line from it. If a plant isn't listed, choose Other, type its name and choose the closest group. The group sets the stress line, as an estimate; the typed name is only a label. A pot with an unknown crop gets no water.

## Pot cards

Each live pot card shows when the reading was taken and how old it is, the raw ADC value and the percentage it becomes, the target range, the water planned for this round and the next reserved dose, and the last pulse with its measured volume once recorded. A trend line shows the last few hours against the stress line and target band. Check this value shows the calculation from the raw value to the percentage and lets you record a reading taken another way. A red warning appears when a probe is disconnected, a reading is old or a reading is outside the pot's calibration. No water goes to that pot until it reads normally. The saved reading number matches the trace column in the downloads.

## Recording and backup

Start the dashboard with python server.py to record. Live readings, decisions, pulses, refused pulses and follow-up checks go to agora_pots.sqlite3 in the project folder. Sample readings are never recorded. Open Recording and backup on the RFID pots page to name a trial, record a measured volume after a pulse, record germination counts and download CSV files. Click Save setup to project after any change to tags, crops, calibration or pump flow. These live only in this browser until saved. Restore setup asks first and replaces this browser's copy.

## 7 Show the TA

Swap two pots, rescan, verify probes and recalibrate moved pots. Compare requests and the Manager’s allocation. Show the low-water lockout. Record three readings over at least 15 minutes of drying for a forecast. Compare it to a reading one hour later without intervening watering.

## Wiring

USB reader to laptop, USB Uno to laptop. Four 5 V capacitive probes to A0–A3 with 100 kΩ pull-downs, powered from Uno 5 V and GND. D8 to float closing to GND when wet. D2–D5 to active-LOW relay IN1–4 with 10 kΩ pull-ups to Uno 5 V. Use the external regulated 5 V supply for the relay board and pumps. Common ground with Uno, separate positives. Fused switched supply positive to COM1–4. Each NO to the corresponding pump positive. Pump negative to supply negative. One 1N4007 across each motor with its band to positive. Verify supply startup current and use a separate DC cutoff. Test with pumps disconnected before motor power. Use only the AgoraRelay sketch on this circuit. Disconnect motor power before USB.

## Limits

A single keyboard scanner requires manual selection and rescanning. Keep tags on the same plants. Live registration and cooldown records are local to the browser. Preview scans are temporary. A float only indicates whether water is available. Dose estimates use measured 0.2–60 mL/s flow and a timed relay pulse. Check for siphoning after stopping. Firmware blocks repeat pulses for five minutes on that line. The dashboard waits an extra 10 seconds and also checks the tag cooldown. Clearing a station or a failed scan keeps its calibration; a different tag at the station still needs recalibrating. A follow-up probe reading checks for change at 5–15 minutes. Keep the tab open. The optional soil chemistry log and leaf photo comparison are indicators only.

Run node hardware/test_relay.cjs, node hardware/test_pump_fixes.cjs, node hardware/test_recording.cjs, node hardware/test_agents.cjs, node hardware/test_page.cjs, node hardware/test_crops.cjs and node hardware/test_tank.cjs with Playwright Core and Chromium for simulated tests. Real hardware requires bench checks.

## Four-pot agent demo

Keep the pump adapter unplugged and pause automatic watering. Assign the four tags first, then enter these example values under **Calibrate pot**. Leave every flow field blank. The agents can discuss a 10 mL round while automatic pulses remain blocked.

| Station | Crop | Dry ADC | Drained ADC | Span (mL) |
| --- | --- | ---: | ---: | ---: |
| North | Artichoke | 450 | 311 | 200 |
| East | Apple | 390 | 332 | 200 |
| West | Banana | 450 | 338 | 200 |
| South | Barley | 450 | 301 | 200 |

The dry references and spans are illustrative. The drained fields use wet sample readings. Measure all references, retained water and pump flow before autonomous use. Dashboard backups and RFID assignments stay local.
