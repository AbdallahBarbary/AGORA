# AGORA • Simple RFID and relay build

**Automatic watering is enabled on connection. Pause before moving pots or changing calibration. Keep the tab visible and stay nearby.**

## 1 Lay out the farm

Use four draining pots with separate saucers on a 60 × 60 cm base. Put tomato and lettuce at the back, pepper and wheat at the front. Label each station, probe and tube 1 to 4. Keep the reservoir below the outlets and electronics above the trays, away from water.

## 2 Load the Uno with motor power disconnected

Upload hardware/AgoraRelay/AgoraRelay.ino in Arduino IDE. Close Serial Monitor. From the project folder run python server.py and open http://127.0.0.1:8765/relay in desktop Chrome or Edge. Plug in the USB reader separately. Select Connect Uno.

## 3 Register four tags

Attach one 125 kHz tag per pot. Choose a station and crop, click Tag ID, then scan. Press Assign tag if the reader does not send Enter. Later, use Look up tag. Scan again after moving pots or reconnecting. A tag identifies the registered pot, so update the tag if you change plants.

## 4 Calibrate the soil probes

Open Calibrate pot. Record the ADC number for a dry sample of the same mix and again after wetting and draining. Use at least 50 counts of separation. Enter the weight difference in grams as Span in mL. Check that adding water raises the displayed percentage. Repeat for each pot.

## 5 Test one pump before connecting the rest

Have the lab verify the normally open contacts and the cutoff. With the hose in a measuring cup, have the lab time a primed pump at 5 V. Divide collected mL by running seconds. Enter that rate for its station. Repeat for each pump. Use slower pumps if the smallest pulse delivers too much.

## 6 Automatic dosing

After setup, leave the input field. AGORA automatically sends eligible doses after a four-second settling period. The shared budget renews five minutes after the first pulse. Pause / stop interrupts watering. The last 50 results are saved in this browser. A missing or weak follow-up requires inspection before repeating. AGORA limits a pulse to 0.2–2 seconds and at most 10 estimated mL. If the dose is too small, the pump stays off. Use the power cutoff if flow continues. Check the soil again in five minutes.

## 7 Show the TA

Swap two pots, rescan, verify probes and recalibrate moved pots. Compare requests and the Manager’s allocation. Show the low-water lockout. Record three readings over at least 15 minutes of drying for a forecast. Compare it to a reading one hour later without intervening watering.

## Wiring

USB reader to laptop, USB Uno to laptop. Four 5 V capacitive probes to A0–A3 with 100 kΩ pull-downs, powered from Uno 5 V and GND. D8 to float closing to GND when wet. D2–D5 to active-LOW relay IN1–4 with 10 kΩ pull-ups to Uno 5 V. Use the external regulated 5 V supply for the relay board and pumps. Common ground with Uno, separate positives. Fused switched supply positive to COM1–4. Each NO to the corresponding pump positive. Pump negative to supply negative. One 1N4007 across each motor with its band to positive. Verify supply startup current and use a separate DC cutoff. Test with pumps disconnected before motor power. Use only the AgoraRelay sketch on this circuit. Disconnect motor power before USB.

## Limits

A single keyboard scanner requires manual selection and rescanning. Keep tags on the same plants. Live registration and cooldown records are local to the browser. Preview scans are temporary. A float only indicates whether water is available. Dose estimates use measured 0.2–60 mL/s flow and a timed relay pulse. Check for siphoning after stopping. Firmware blocks repeat pulses for five minutes on that line. The dashboard also checks the tag cooldown. A follow-up probe reading checks for change at 5–15 minutes. Keep the tab open. The optional soil chemistry log and leaf photo comparison are indicators only.

Run node hardware/test_relay.cjs with Playwright Core and Chromium for a simulated test. Real hardware requires bench checks.
