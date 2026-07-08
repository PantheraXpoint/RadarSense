#!/usr/bin/env python3
"""
People-tracking reader for a TI IWR6843ISK mmWave radar running the
SDK 3.5 "3D People Tracking" demo firmware.

Pipeline (produce -> build -> consume):
    source (radar UART  OR  fake generator)
        -> raw per-frame track list (sensor frame)
        -> build_result()   (applies sensor_to_room, stamps metadata)
        -> consumers:  Printer (human-readable)  +  MqttPublisher (JSON)

Run:
    python3 people_tracker.py --source radar     # real sensor (default)
    python3 people_tracker.py --source fake      # simulated tracks, no sensor
    python3 people_tracker.py --source fake --no-mqtt   # printer only

Coordinate frame (sensor at origin):
    X = left(-) / right(+)
    Y = distance in front of the sensor
    Z = height relative to the sensor
"""

import argparse
import atexit
import json
import math
import os
import signal
import struct
import sys
import time
from datetime import datetime

import serial

import fake_radar

# ---------------------------------------------------------------------------
# Configuration — edit these if your wiring / paths / broker differ.
# ---------------------------------------------------------------------------
# Serial / sensor
CLI_PORT = "/dev/ttyUSB0"
CLI_BAUD = 115200
DATA_PORT = "/dev/ttyUSB1"
DATA_BAUD = 921600
# Config file ships alongside this script; override with an absolute path if needed.
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "ISK_14m_extended.cfg")

# Identity + MQTT
SENSOR_ID = "radar1"
MQTT_BROKER_HOST = "localhost"
MQTT_BROKER_PORT = 1883
MQTT_TOPIC_FMT = "radar/{sensor_id}/tracks"

# CLI protocol timing
CLI_PROMPT = b"mmwDemo:/>"    # printed by the CLI after every command
CLI_REPLY_TIMEOUT = 2.0       # max wait for a normal command's reply
SENSOR_START_TIMEOUT = 5.0    # sensorStart runs a slow calibration
MAX_START_ATTEMPTS = 3        # full stop->flush->config->start retries

# Display
HEARTBEAT_PERIOD = 1.0        # seconds between "no one detected" messages
STILL_SPEED = 0.15            # m/s below which a target counts as "still"
DATA_SILENCE_WARN = 2.0       # warn if the data port is silent this long

# TLV binary framing
MAGIC_WORD = bytes([0x02, 0x01, 0x04, 0x03, 0x06, 0x05, 0x08, 0x07])
FRAME_HEADER_FMT = "<8I"      # version,totalLen,platform,frame,cpuCycles,nObj,nTLV,subFrame
FRAME_HEADER_LEN = struct.calcsize(FRAME_HEADER_FMT)   # 32 bytes
TLV_HEADER_FMT = "<2I"        # type, length (length = payload bytes only)
TLV_HEADER_LEN = struct.calcsize(TLV_HEADER_FMT)       # 8 bytes
TLV_TARGET_LIST = 1010        # MMWDEMO_OUTPUT_MSG_TRACKERPROC_3D_TARGET_LIST

# gtrack 3D target descriptor: tid + pos(3) + vel(3) + acc(3) + ec[16] + g + conf
# = 4 + 9*4 + 16*4 + 4 + 4 = 112 bytes.  We unpack only tid + pos + vel.
TARGET_STRUCT_LEN = 112
TARGET_HEAD_FMT = "<I6f"


def sensor_to_room(x, y, z):
    """Transform a point from the sensor frame into room coordinates.

    Stub for now — returns the point unchanged.  A real room transform
    (rotation + translation from sensorPosition) will be added later.
    """
    return x, y, z


# ===========================================================================
# Build stage — one raw frame -> one result dict (the shared contract)
# ===========================================================================
def build_result(sensor_id, frame_number, tracks_raw):
    """Turn a raw per-frame track list into the canonical result dict.

    tracks_raw items are in the SENSOR frame with keys id,x,y,z,vx,vy,vz.
    sensor_to_room() is applied here so every consumer sees room coords.
    """
    tracks = []
    for t in tracks_raw:
        x, y, z = sensor_to_room(t["x"], t["y"], t["z"])
        tracks.append({
            "id": int(t["id"]),
            "x": round(x, 3), "y": round(y, 3), "z": round(z, 3),
            "vx": round(t["vx"], 3), "vy": round(t["vy"], 3), "vz": round(t["vz"], 3),
        })
    return {
        "sensor_id": sensor_id,
        "timestamp": round(time.time(), 3),
        "frame": frame_number,
        "count": len(tracks),
        "tracks": tracks,
    }


# ===========================================================================
# Consumer 1 — human-readable printer
# ===========================================================================
def motion_hint(vx, vy, vz):
    """Short description of how a target is moving, from its velocity."""
    speed = math.sqrt(vx * vx + vy * vy + vz * vz)
    if speed < STILL_SPEED:
        return "still"
    if abs(vy) >= abs(vx):
        return "moving toward" if vy < 0 else "moving away"
    return "moving left" if vx < 0 else "moving right"


class Printer:
    """Prints the live human-readable view: heartbeat, per-frame blocks,
    and +new / -lost entry/exit lines."""

    def __init__(self):
        self.prev_ids = set()
        self.last_heartbeat = 0.0

    def _format_track(self, t):
        x, y, z = t["x"], t["y"], t["z"]
        side = "right" if x >= 0 else "left"
        x_str = f"{abs(x):.1f}m {side}"
        y_str = f"{y:.1f}m ahead"
        z_str = f"{z:+.1f}m height"
        dist = math.sqrt(x * x + y * y)
        hint = motion_hint(t["vx"], t["vy"], t["vz"])
        return (f"   ID {t['id']} -> {x_str:>11}, {y_str:>10}, {z_str:>12}"
                f"   | dist {dist:.1f}m, {hint}")

    def __call__(self, result):
        now = datetime.fromtimestamp(result["timestamp"]).strftime("%H:%M:%S")
        tracks = result["tracks"]
        frame = result["frame"]

        current_ids = {t["id"] for t in tracks}
        for tid in sorted(current_ids - self.prev_ids):
            print(f"+ new track ID {tid}")
        for tid in sorted(self.prev_ids - current_ids):
            print(f"- track ID {tid} lost")
        self.prev_ids = current_ids

        if not tracks:
            if time.monotonic() - self.last_heartbeat >= HEARTBEAT_PERIOD:
                print(f"[{now}] scanning… no one detected (frame {frame})")
                self.last_heartbeat = time.monotonic()
            return

        self.last_heartbeat = time.monotonic()
        noun = "person" if len(tracks) == 1 else "people"
        print(f"[{now}] {len(tracks)} {noun} detected (frame {frame})"
              f"   [current count: {len(tracks)}]")
        for t in sorted(tracks, key=lambda t: t["id"]):
            print(self._format_track(t))

    def close(self):
        pass


# ===========================================================================
# Consumer 2 — MQTT publisher
# ===========================================================================
class MqttPublisher:
    """Publishes each result dict as JSON to radar/<sensor_id>/tracks.

    Uses connect_async + loop_start so the network runs on a background
    thread and paho auto-reconnects if the broker drops.
    """

    def __init__(self, host, port, sensor_id):
        import paho.mqtt.client as mqtt
        self.topic = MQTT_TOPIC_FMT.format(sensor_id=sensor_id)
        self.connected = False
        self.published = 0
        try:  # paho-mqtt 2.x
            from paho.mqtt.enums import CallbackAPIVersion
            self.client = mqtt.Client(CallbackAPIVersion.VERSION2,
                                      client_id=f"radar-pub-{sensor_id}")
        except Exception:  # paho-mqtt 1.x
            self.client = mqtt.Client(client_id=f"radar-pub-{sensor_id}")
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        try:
            self.client.connect_async(host, port, keepalive=60)
        except Exception as e:
            print(f"[mqtt] initial connect_async failed: {e}")
        self.client.loop_start()
        print(f"[mqtt] publishing to {host}:{port} topic '{self.topic}'")

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = True
        print(f"[mqtt] connected ({reason_code})")

    def _on_disconnect(self, client, userdata, *args):
        self.connected = False
        print("[mqtt] disconnected — will auto-reconnect")

    def __call__(self, result):
        info = self.client.publish(self.topic, json.dumps(result), qos=0)
        if info.rc == 0:
            self.published += 1

    def close(self):
        try:
            self.client.loop_stop()
            self.client.disconnect()
            print(f"[mqtt] closed ({self.published} messages published)")
        except Exception:
            pass


# ===========================================================================
# Radar CLI control — hardened start / stop
# ===========================================================================
def read_cli_reply(cli, timeout):
    """Read a CLI reply until the 'mmwDemo:/>' prompt appears (or timeout)."""
    deadline = time.monotonic() + timeout
    resp = bytearray()
    while time.monotonic() < deadline:
        chunk = cli.read(cli.in_waiting or 1)
        if chunk:
            resp.extend(chunk)
            if CLI_PROMPT in resp:
                break
    return resp.decode("ascii", errors="replace")


def _tidy(text):
    """Collapse a multi-line CLI reply into one line for logging."""
    return " ".join(p for p in text.splitlines() if p.strip())


def _command(cli, line, timeout):
    """Send one CLI command and return its (tidied) reply text."""
    cli.write((line + "\n").encode("ascii"))
    cli.flush()
    return read_cli_reply(cli, timeout)


def load_config_body(config_path):
    """Load config lines, dropping blanks/comments and the sensorStop/
    flushCfg/sensorStart lines (we drive those explicitly)."""
    body = []
    with open(config_path, "r") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("%"):
                continue
            if line.split()[0] in ("sensorStop", "flushCfg", "sensorStart"):
                continue
            body.append(line)
    return body


def stop_sensor(cli):
    """Best-effort sensorStop.  Safe to call repeatedly / on any exit path."""
    try:
        reply = _command(cli, "sensorStop", CLI_REPLY_TIMEOUT)
        print(f"[stop] sensorStop -> {_tidy(reply) or '(no reply)'}")
    except Exception as e:
        print(f"[stop] sensorStop failed: {e}")


def start_sensor(cli, config_path):
    """Run the full stop -> flush -> config -> start sequence, with retries.

    Raises RuntimeError if the sensor never confirms 'Done' to sensorStart
    after MAX_START_ATTEMPTS.  Prints 'SENSOR STARTED — streaming' on success.
    """
    body = load_config_body(config_path)
    print(f"Loaded {len(body)} config commands from {config_path}")

    for attempt in range(1, MAX_START_ATTEMPTS + 1):
        print(f"[start] attempt {attempt}/{MAX_START_ATTEMPTS}: "
              "sensorStop -> flushCfg -> config -> sensorStart")

        # 1. Stop (ignore "Sensor is already stopped").
        _command(cli, "sensorStop", CLI_REPLY_TIMEOUT)

        # 2. Flush old config; must confirm Done.
        flush = _command(cli, "flushCfg", CLI_REPLY_TIMEOUT)
        if "Done" not in flush:
            print(f"[start]   flushCfg did not confirm (got {_tidy(flush)!r}); retrying")
            continue

        # 3. Send the config body; abort this attempt on any Error.
        cfg_ok = True
        for line in body:
            reply = _command(cli, line, CLI_REPLY_TIMEOUT)
            if "Error" in reply:
                print(f"[start]   config Error on '{line}': {_tidy(reply)}")
                cfg_ok = False
                break
        if not cfg_ok:
            continue

        # 4. Start; wait out the slow calibration for a Done.
        start = _command(cli, "sensorStart", SENSOR_START_TIMEOUT)
        if "Done" in start:
            print("SENSOR STARTED — streaming")
            return
        print(f"[start]   sensorStart did not confirm within "
              f"{SENSOR_START_TIMEOUT}s (got {_tidy(start)!r}); retrying")

    raise RuntimeError(
        f"sensor failed to start after {MAX_START_ATTEMPTS} attempts — "
        "check power, wiring, SOP/functional mode, and the config file")


# ===========================================================================
# Radar source — parse the TLV stream into raw per-frame track lists
# ===========================================================================
def parse_target_list(payload):
    """Parse a type-1010 target-list TLV payload into raw track dicts."""
    tracks = []
    n = len(payload) // TARGET_STRUCT_LEN
    if len(payload) % TARGET_STRUCT_LEN != 0:
        print(f"  [warn] target-list payload {len(payload)}B is not a "
              f"multiple of {TARGET_STRUCT_LEN}B; parsing {n} target(s)")
    for i in range(n):
        tid, px, py, pz, vx, vy, vz = struct.unpack_from(
            TARGET_HEAD_FMT, payload, i * TARGET_STRUCT_LEN)
        tracks.append({"id": tid, "x": px, "y": py, "z": pz,
                       "vx": vx, "vy": vy, "vz": vz})
    return tracks


def parse_frame(frame, unknown_tlvs):
    """Parse one full frame (starting at the magic word) -> (frame_no, tracks)."""
    if len(frame) < len(MAGIC_WORD) + FRAME_HEADER_LEN:
        return None
    hdr = struct.unpack_from(FRAME_HEADER_FMT, frame, len(MAGIC_WORD))
    frame_number, num_tlvs = hdr[3], hdr[6]

    off = len(MAGIC_WORD) + FRAME_HEADER_LEN
    tracks = []
    for _ in range(num_tlvs):
        if off + TLV_HEADER_LEN > len(frame):
            break
        tlv_type, tlv_len = struct.unpack_from(TLV_HEADER_FMT, frame, off)
        off += TLV_HEADER_LEN
        payload = frame[off:off + tlv_len]
        off += tlv_len
        if tlv_type == TLV_TARGET_LIST:
            tracks = parse_target_list(payload)
        elif tlv_type not in unknown_tlvs:
            unknown_tlvs.add(tlv_type)
            print(f"  [info] unrecognized TLV type {tlv_type} "
                  f"({tlv_len} bytes) — logging once")
    return frame_number, tracks


def radar_frames(data):
    """Generator: yield (frame_number, tracks_raw) from the data UART forever.

    Resync on the magic word; partial-read safe; warns if the port goes silent.
    """
    buf = bytearray()
    unknown_tlvs = set()
    total_bytes = 0
    last_warn = 0.0
    start = time.monotonic()

    while True:
        chunk = data.read(data.in_waiting or 1)
        if chunk:
            buf.extend(chunk)
            total_bytes += len(chunk)

        now = time.monotonic()
        if total_bytes == 0 and now - start > DATA_SILENCE_WARN and now - last_warn > DATA_SILENCE_WARN:
            ts = datetime.now().strftime("%H:%M:%S")
            print(f"[{ts}] [WARN] no bytes on {DATA_PORT} ({now - start:.0f}s) — "
                  "sensor not streaming. Check power / config / wiring / SOP mode.")
            last_warn = now

        while True:
            idx = buf.find(MAGIC_WORD)
            if idx < 0:
                if len(buf) > len(MAGIC_WORD):
                    del buf[:-len(MAGIC_WORD)]
                break
            if idx > 0:
                del buf[:idx]
            if len(buf) < len(MAGIC_WORD) + FRAME_HEADER_LEN:
                break
            total_len = struct.unpack_from(FRAME_HEADER_FMT, buf, len(MAGIC_WORD))[1]
            if total_len < len(MAGIC_WORD) + FRAME_HEADER_LEN or total_len > 0x100000:
                del buf[:len(MAGIC_WORD)]
                continue
            if len(buf) < total_len:
                break
            frame = bytes(buf[:total_len])
            del buf[:total_len]
            parsed = parse_frame(frame, unknown_tlvs)
            if parsed is not None:
                yield parsed


# ===========================================================================
# Run modes
# ===========================================================================
def dispatch(consumers, result):
    for c in consumers:
        c(result)


def run_radar(consumers):
    """Real sensor: open ports, start it, stream frames — always stop on exit."""
    cli = data = None
    done = {"stopped": False}

    def cleanup():
        if done["stopped"]:
            return
        done["stopped"] = True
        if cli is not None:
            stop_sensor(cli)
            cli.close()
        if data is not None:
            data.close()
        print("Ports closed.")

    atexit.register(cleanup)  # backstop for hard exits
    try:
        cli = serial.Serial(CLI_PORT, CLI_BAUD, timeout=0.1)
        data = serial.Serial(DATA_PORT, DATA_BAUD, timeout=0.1)
        start_sensor(cli, CONFIG_PATH)
        print("Source: RADAR. Ctrl-C to stop.\n")
        for frame_number, tracks_raw in radar_frames(data):
            dispatch(consumers, build_result(SENSOR_ID, frame_number, tracks_raw))
    finally:
        cleanup()


def run_fake(consumers):
    """Fake generator: identical build + consume path, no sensor."""
    print("Source: FAKE generator (~10 Hz). Ctrl-C to stop.\n")
    for frame_number, tracks_raw in fake_radar.generate():
        dispatch(consumers, build_result(SENSOR_ID, frame_number, tracks_raw))


# ===========================================================================
# Entry point
# ===========================================================================
def parse_args(argv=None):
    p = argparse.ArgumentParser(description="IWR6843 people-tracking reader.")
    p.add_argument("--source", choices=("radar", "fake"), default="radar",
                   help="data source: real sensor (default) or fake generator")
    p.add_argument("--no-mqtt", action="store_true",
                   help="disable the MQTT publisher (printer only)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)

    # SIGTERM -> clean exit so finally/atexit run (kills, `timeout`, etc.).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    consumers = [Printer()]
    if not args.no_mqtt:
        try:
            consumers.append(MqttPublisher(MQTT_BROKER_HOST, MQTT_BROKER_PORT, SENSOR_ID))
        except Exception as e:
            print(f"[mqtt] disabled (publisher init failed: {e})")

    try:
        if args.source == "fake":
            run_fake(consumers)
        else:
            run_radar(consumers)
    except KeyboardInterrupt:
        print("\nInterrupted by user.")
    except serial.SerialException as e:
        print(f"\n[FATAL] serial port error: {e}")
        print(f"        Is the sensor plugged in? Expected {CLI_PORT} (CLI) "
              f"and {DATA_PORT} (data).")
        return 1
    except RuntimeError as e:
        print(f"\n[FATAL] {e}")
        return 1
    finally:
        for c in consumers:
            close = getattr(c, "close", None)
            if close:
                close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
