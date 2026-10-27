# Exhibition guide

How to run the project live at a stand. Background and limitations are in [PROJECT_GUIDE.md](PROJECT_GUIDE.md).

## What to bring

| Item | Purpose |
|---|---|
| Laptop with this project, charger | runs everything; no internet needed once set up |
| Small machine: fan, pump or motor | the thing being monitored |
| ESP32 or Arduino + MPU6050, USB data cable | vibration sensor (the strongest signal for a demo) |
| USB microphone (optional) | place it close to the machine; the built-in one also works |
| USB camera, ideally a UVC thermal camera (optional) | camera signal |

A normal webcam shows brightness, not heat. Do not present it as thermal imaging.

## Set up the vibration sensor (once)

1. Wire the MPU6050 as described at the top of [`vibration_sensor.ino`](../deploy/sensor/vibration_sensor/vibration_sensor.ino) and upload that sketch.
2. Close the Arduino Serial Monitor. Only one program can use the port.
3. Fix the sensor firmly to the machine. Tape and foam damp the vibration.

Any other board works if it sends one `x,y,z` line per sample at 115200 baud, at 50 samples per second or more.

## Run the live demo

1. Double-click `start_all.bat` and choose **Live sensors**.
2. Press **Find sensors**, then select the sensors to use.
3. Switch the machine on and let it run normally. Press **Start**. It learns "normal" for 30 seconds: do not touch the machine.
4. When it shows **Normal**, create a visible change: load the shaft, add a small weight to a fan blade behind its guard, or loosen a mount.
5. The changed signal is marked within about a second, and an alarm is logged after about 2 to 3 seconds. Remove the change and it returns to normal.

Press **Learn normal again** after moving a sensor, changing the speed, or when the hall gets louder.

Keep hands, hair and cables away from moving parts, and keep the guard on.

## If something goes wrong

| What you see | What to do |
|---|---|
| Vibration "not reachable" | Check the cable, close the Serial Monitor, press Find sensors |
| "sends no readable samples" | Wrong port, or the sketch is not uploaded |
| "Almost no sound is arriving" | Unmute the microphone in Windows sound settings |
| Sound keeps showing "Changed" | The hall noise changed. Learn normal again, or leave the microphone out |
| A sensor was unplugged | Plug it back in; it reconnects by itself |
| No sensor works at all | Switch to **Recorded data** and run the recorded demo |

## Rehearse without hardware

```powershell
backend\.venv\Scripts\python.exe scripts\simulate_vibration_sensor.py
```

In **Live sensors**, choose *Network address* and keep `socket://127.0.0.1:7007`. Press Enter in the simulator window to
switch the fault on and off. The dashboard shows a **SIMULATED SENSOR** tag; tell visitors so if you use it at the stand.

## What to tell visitors

- It learns how this machine normally behaves, then detects change. It does not name the fault or predict remaining life.
- The trained models are used only in **Recorded data**. They were trained on other machines, so they are not applied to live sensors.
- Sound alone is the least reliable signal. With the live settings on recorded clips of normal machines, false alarms
  occurred on 0 of 8 clips (fan), 2 of 8 (gearbox), 4 of 8 (pump) and 5 of 8 (bearing). Those clips were recorded at
  different times; a continuous run in one place has not been measured.
- Audio and camera pictures are analysed in memory and are not saved.
