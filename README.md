# IWR6843 People Tracker

Real-time people tracking from a **TI IWR6843ISK** mmWave radar running the
**mmWave SDK 3.5 "3D People Tracking"** demo firmware. It configures the
sensor, parses the TLV data stream, and streams per-frame tracks to both a
human-readable console view and an **MQTT** topic as JSON — so other devices
can consume the data over the network.

A built-in **fake data generator** lets you exercise the full pipeline
(printing + MQTT) with no hardware attached.

```
radar UART  ─┐
             ├─► build_result() ──► Printer (human-readable console)
fake source ─┘   (per-frame dict)  └► MqttPublisher (JSON → radar/<id>/tracks)
```

## Features

- Sends the sensor config over the CLI UART with a **hardened start sequence**:
  `sensorStop → flushCfg → config → sensorStart`, waits out the slow
  calibration, and **retries the whole sequence up to 3×** if `sensorStart`
  doesn't confirm.
- **Guaranteed `sensorStop` on every exit** (normal, Ctrl-C, exception,
  SIGTERM/`timeout`) so the board is never left wedged.
- Parses the group-tracker **target-list TLV (type 1010)** → per-person
  ID + position (x, y, z) + velocity.
- Human-readable live view: per-frame count, each person's ID and coordinates,
  motion hint, plus `+ new track ID` / `- track ID … lost` on entry/exit.
- **MQTT publisher** (paho-mqtt) with auto-reconnect, publishing JSON to
  `radar/<sensor_id>/tracks`.
- `--source fake` generator (0–3 simulated walkers) through the identical path.

## Hardware

| | |
|---|---|
| Sensor | TI IWR6843ISK, mmWave SDK **03.05.00.04**, 3D People Tracking demo |
| USB bridge | Silicon Labs **CP2105** dual UART (`10c4:ea70`) |
| CLI port | `/dev/ttyUSB0` @ 115200 |
| Data port | `/dev/ttyUSB1` @ 921600 |

> The CP2105 exposes two serial ports. This project assumes CLI on `ttyUSB0`
> and the data stream on `ttyUSB1`. Adjust the constants if yours differ.

## Repository layout

| File | Purpose |
|------|---------|
| `people_tracker.py` | Main app — `--source radar\|fake`, start/stop, parse, print, publish |
| `fake_radar.py` | Simulated source (~10 Hz, 0–3 walkers, entries/exits) |
| `mqtt_listen.py` | MQTT subscriber for `radar/+/tracks`, pretty-prints JSON |
| `ISK_14m_extended.cfg` | Sensor config (3D People Tracking) sent at startup |
| `DEMO_RECORD.md` | Captured output from a verified live run |
| `NOTES.md` | Build/test notes |

## Requirements

- Python 3.9+
- `pyserial`, `paho-mqtt` (see `requirements.txt`)
- An MQTT broker (e.g. **mosquitto**) reachable from the publisher

```bash
pip install -r requirements.txt --break-system-packages
# or: sudo apt install python3-serial python3-paho-mqtt mosquitto mosquitto-clients
```

Your user must be able to read the serial ports (be in the `dialout` group):

```bash
sudo usermod -aG dialout "$USER"   # then re-login
```

## Configuration

All settings are constants at the top of each file. Key ones in
`people_tracker.py`:

```python
CLI_PORT   = "/dev/ttyUSB0"   ;  CLI_BAUD  = 115200
DATA_PORT  = "/dev/ttyUSB1"   ;  DATA_BAUD = 921600
CONFIG_PATH = ".../ISK_14m_extended.cfg"   # ships alongside the script
SENSOR_ID   = "radar1"                      # topic = radar/<SENSOR_ID>/tracks
MQTT_BROKER_HOST = "localhost"  ;  MQTT_BROKER_PORT = 1883
MAX_START_ATTEMPTS = 3          ;  SENSOR_START_TIMEOUT = 5.0
```

## Usage

**Real sensor:**
```bash
python3 people_tracker.py --source radar
```

**No hardware (simulated tracks through the same publish path):**
```bash
python3 people_tracker.py --source fake
```

**Printer only (no MQTT):**
```bash
python3 people_tracker.py --source fake --no-mqtt
```

**Watch the MQTT stream** (separate terminal):
```bash
python3 mqtt_listen.py
# or, independently:
mosquitto_sub -h localhost -t 'radar/+/tracks' -v
```

On a successful start you'll see `SENSOR STARTED — streaming`.

## MQTT interface

- **Topic:** `radar/<sensor_id>/tracks` (default `radar/radar1/tracks`)
- **Payload:** one JSON object per frame:

```json
{
  "sensor_id": "radar1",
  "timestamp": 1783493174.984,
  "frame": 1726,
  "count": 1,
  "tracks": [
    {"id": 0, "x": 0.655, "y": 1.896, "z": 0.669,
     "vx": -0.124, "vy": -0.36, "vz": -0.127}
  ]
}
```

Empty frames (`"count": 0`, `"tracks": []`) are published too, so subscribers
get a continuous heartbeat.

## Coordinate frame

Sensor at the origin, in **meters**:

- **X** — left (−) / right (+)
- **Y** — distance in front of the sensor
- **Z** — height relative to the sensor

`sensor_to_room(x, y, z)` in `people_tracker.py` is currently a **passthrough
stub** — a room transform (rotation + translation from the sensor's mounted
position) can be added there later; every consumer sees its output.

## Example output

```
+ new track ID 0
[07:46:14] 1 person detected (frame 1726)   [current count: 1]
   ID 0 ->  0.7m right, 1.9m ahead, +0.7m height   | dist 2.0m, moving toward
...
- track ID 0 lost
```

See `DEMO_RECORD.md` for a captured live run.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| No response to any CLI command | Wrong port, board unpowered/unflashed, or in flashing/SOP mode instead of functional mode |
| `sensorStart` never confirms | Handled automatically by the 3× retry; if it still fails, power-cycle the board |
| `[WARN] no bytes on /dev/ttyUSB1` | Sensor not streaming — check the start succeeded and the data port/baud |
| `[FATAL] serial port error` | Port missing — replug / power-cycle (the CP2105 can drop off USB) |
| Ports are `/dev/ttyACM*` not `ttyUSB*` | Different USB bridge (e.g. XDS110) — update `CLI_PORT`/`DATA_PORT` |
| Unrecognized TLV type logged once | Informational — other demo TLVs (e.g. 1020 point cloud, 1021 presence); only 1010 is parsed |

## License

Internal project — add a license before publishing externally.
