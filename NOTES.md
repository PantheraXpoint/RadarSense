# People-tracking pipeline — build notes (2026-07-07)

Built and self-tested **without the sensor** (you're away from it). Everything
hardware-independent is done and verified; the radar path is written and
unit-tested against a mock, ready for you to confirm on hardware tomorrow.

## Files

| File | Purpose |
|------|---------|
| `people_tracker.py` | Main. `--source radar` (real) or `--source fake` (simulated). Produce → `build_result()` → consumers (Printer + MQTT). |
| `fake_radar.py` | Simulated source: 0–3 people on smooth paths at ~10 Hz, IDs entering/leaving. Same output shape as the real parser. |
| `mqtt_listen.py` | Subscriber for `radar/+/tracks`, pretty-prints incoming JSON. |

All tunables are constants at the top of each file (ports, bauds, config path,
`SENSOR_ID`, broker host/port, sim area, etc.).

## What changed / was added

1. **Hardened sensor start/stop** (`start_sensor`)
   - Explicit `sensorStop` → `flushCfg` (waits for `Done`) → config body → `sensorStart`.
   - `sensorStart` gets up to **5 s** for its slow calibration `Done`.
   - If it doesn't confirm, the **whole** stop→flush→resend→start sequence retries
     up to **3×**, then fails with a clear `[FATAL]` message.
   - Prints **`SENSOR STARTED — streaming`** once confirmed.
   - `sensorStop` runs on **every** exit path: normal, `Ctrl-C`, exception, and
     `SIGTERM`/`timeout` (a SIGTERM handler turns it into a clean exit so
     `try/finally` + `atexit` run). Guarded so it stops exactly once.

2. **Produce/consume split** — `build_result()` returns one dict per frame:
   ```json
   {"sensor_id":"sensor1","timestamp":1783447736.79,"frame":2,"count":1,
    "tracks":[{"id":1,"x":-2.29,"y":8.14,"z":0.21,"vx":0.82,"vy":-0.91,"vz":0.0}]}
   ```
   `sensor_to_room()` is applied here (still a passthrough stub). The same dict
   feeds both the **Printer** (unchanged human-readable format) and the **MQTT
   publisher** — real and fake sources go through the identical path.

3. **MQTT publisher** — paho-mqtt, `connect_async` + `loop_start` (background
   thread, auto-reconnect with backoff). Publishes JSON to
   `radar/<sensor_id>/tracks`.

4. **Fake generator** + **subscriber** as above.

## How I tested it (no sensor)

- **Mock-serial unit tests** (`scratchpad/test_harness.py`) — **14/14 passed**:
  clean start; retry after a failed `sensorStart` then success; give up + raise
  after 3 attempts; guaranteed `sensorStop`/port-close on `KeyboardInterrupt`
  and on normal completion.
- **End-to-end over live MQTT** (mosquitto is running here): ran
  `people_tracker.py --source fake` for 10 s with both `mqtt_listen.py` and an
  independent `mosquitto_sub` subscribed.
  - **96/96 messages valid JSON** with all required keys.
  - Counts varied over the run (0 ×16, 1 ×53, 2 ×27) — people entering/leaving.
  - Clean shutdown on SIGTERM: `[mqtt] closed (96 messages published)`.
- **Graceful degradation**: `--source radar` with no sensor now prints a clean
  `[FATAL] serial port error … Is the sensor plugged in?` (no traceback);
  `--no-mqtt` runs printer-only.

## To run tomorrow

```bash
# Terminal 1 — watch the stream
python3 mqtt_listen.py

# Terminal 2 — fake (no sensor needed)
python3 people_tracker.py --source fake

# Terminal 2 — real sensor (needs /dev/ttyUSB0 + ttyUSB1 present)
python3 people_tracker.py --source radar
```

## Open item (needs hardware)

The intermittent `sensorStart` from last night should now be absorbed by the
3× retry — please confirm on the board. Note the `/dev/ttyUSB*` ports were
**absent** during this build (CP2105 disconnected again while unattended), so
you'll likely need to replug / power-cycle the board first.
