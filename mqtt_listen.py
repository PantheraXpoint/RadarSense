#!/usr/bin/env python3
"""
MQTT subscriber for the people-tracking pipeline.

Subscribes to radar/+/tracks and pretty-prints the incoming JSON frames,
so you can watch tracks flow end-to-end (real sensor or fake generator).

Run:
    python3 mqtt_listen.py
"""

import json
from datetime import datetime

import paho.mqtt.client as mqtt

# ---------------------------------------------------------------------------
# Configuration.
# ---------------------------------------------------------------------------
MQTT_BROKER_HOST = "localhost"
MQTT_BROKER_PORT = 1883
MQTT_TOPIC = "radar/+/tracks"     # '+' = any sensor id


def _on_connect(client, userdata, flags, reason_code, properties=None):
    print(f"[connected: {reason_code}] subscribing to '{MQTT_TOPIC}'")
    client.subscribe(MQTT_TOPIC)


def _on_disconnect(client, userdata, *args):
    print("[disconnected — auto-reconnecting]")


def _on_message(client, userdata, msg):
    try:
        data = json.loads(msg.payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        print(f"[{msg.topic}] non-JSON payload ({e}): {msg.payload[:80]!r}")
        return

    ts = data.get("timestamp")
    when = datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "--:--:--"
    sensor = data.get("sensor_id", "?")
    frame = data.get("frame", "?")
    count = data.get("count", len(data.get("tracks", [])))

    print(f"[{when}] {msg.topic}  sensor={sensor}  frame={frame}  count={count}")
    for t in data.get("tracks", []):
        print(f"     ID {t.get('id')}: "
              f"x={t.get('x'):+.2f} y={t.get('y'):.2f} z={t.get('z'):+.2f}  "
              f"v=({t.get('vx'):+.2f},{t.get('vy'):+.2f},{t.get('vz'):+.2f})")


def main():
    try:  # paho-mqtt 2.x
        from paho.mqtt.enums import CallbackAPIVersion
        client = mqtt.Client(CallbackAPIVersion.VERSION2, client_id="radar-listener")
    except Exception:  # paho-mqtt 1.x
        client = mqtt.Client(client_id="radar-listener")

    client.on_connect = _on_connect
    client.on_disconnect = _on_disconnect
    client.on_message = _on_message
    client.reconnect_delay_set(min_delay=1, max_delay=30)

    print(f"Connecting to {MQTT_BROKER_HOST}:{MQTT_BROKER_PORT} …")
    client.connect(MQTT_BROKER_HOST, MQTT_BROKER_PORT, keepalive=60)
    try:
        client.loop_forever()
    except KeyboardInterrupt:
        print("\nStopping listener.")
        client.disconnect()


if __name__ == "__main__":
    main()
