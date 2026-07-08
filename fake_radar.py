#!/usr/bin/env python3
"""
Fake radar source for the people-tracking pipeline.

Emits the SAME raw per-frame track lists the real radar parser produces —
`(frame_number, tracks_raw)` where each track is
`{"id", "x", "y", "z", "vx", "vy", "vz"}` in the sensor frame — so it can
drive the identical build/print/publish path in people_tracker.py with no
hardware attached.

Simulates 0–3 people walking smooth waypoint paths inside a ~6 m x 10 m area,
with IDs entering and leaving over time.

Run standalone to print a few sample frames:
    python3 fake_radar.py
"""

import math
import random
import time

# ---------------------------------------------------------------------------
# Configuration — tweak the simulated world here.
# ---------------------------------------------------------------------------
FPS = 10.0                     # frames per second (~10 Hz)
AREA_X = (-3.0, 3.0)           # left/right extent  -> 6 m wide
AREA_Y = (0.5, 10.0)           # front distance     -> ~9.5 m deep
Z_RANGE = (-0.2, 0.4)          # height relative to sensor
MAX_PEOPLE = 3
START_PEOPLE = 1               # how many are present at frame 1
SPAWN_PROB = 0.04              # per-frame chance to add a person (if < MAX)
DESPAWN_PROB = 0.015           # per-frame chance each person leaves
SPEED_RANGE = (0.4, 1.3)       # walking speed, m/s
WAYPOINT_REACH = 0.3           # m: how close before picking a new waypoint


class _Person:
    """A single simulated walker moving toward random waypoints."""

    def __init__(self, pid, rng):
        self.id = pid
        self.rng = rng
        self.x = rng.uniform(*AREA_X)
        self.y = rng.uniform(*AREA_Y)
        self.z = rng.uniform(*Z_RANGE)
        self.speed = rng.uniform(*SPEED_RANGE)
        self.vx = self.vy = self.vz = 0.0
        self._pick_target()

    def _pick_target(self):
        self.tx = self.rng.uniform(*AREA_X)
        self.ty = self.rng.uniform(*AREA_Y)
        self.speed = self.rng.uniform(*SPEED_RANGE)

    def step(self, dt):
        dx, dy = self.tx - self.x, self.ty - self.y
        dist = math.hypot(dx, dy)
        if dist < WAYPOINT_REACH:
            self._pick_target()
            self.vx = self.vy = self.vz = 0.0
            return
        ux, uy = dx / dist, dy / dist
        move = min(self.speed * dt, dist)
        self.x += ux * move
        self.y += uy * move
        self.vx = ux * self.speed
        self.vy = uy * self.speed
        # gentle vertical bob so vz isn't always zero
        self.z = max(Z_RANGE[0], min(Z_RANGE[1],
                     self.z + self.rng.uniform(-0.02, 0.02)))
        self.vz = 0.0

    def as_track(self):
        return {
            "id": self.id,
            "x": self.x, "y": self.y, "z": self.z,
            "vx": self.vx, "vy": self.vy, "vz": self.vz,
        }


def generate(fps=FPS, seed=None, max_frames=None, realtime=True):
    """Yield (frame_number, tracks_raw) forever (or up to max_frames).

    seed      : fix the RNG for reproducible runs (None = random).
    max_frames: stop after this many frames (None = run forever).
    realtime  : sleep 1/fps between frames to emit at ~fps (False = as fast
                as possible, for tests).
    """
    rng = random.Random(seed)
    dt = 1.0 / fps
    people = {}
    next_id = 1

    # Seed the world with a few walkers so there's immediate activity.
    for _ in range(min(START_PEOPLE, MAX_PEOPLE)):
        people[next_id] = _Person(next_id, rng)
        next_id += 1

    frame = 0
    while max_frames is None or frame < max_frames:
        frame += 1

        # Entries: maybe add a new walker (new ID) if there's room.
        if len(people) < MAX_PEOPLE and rng.random() < SPAWN_PROB:
            people[next_id] = _Person(next_id, rng)
            next_id += 1

        # Exits: each walker may leave.
        for pid in [p for p in people if rng.random() < DESPAWN_PROB]:
            del people[pid]

        # Advance everyone and snapshot.
        tracks = []
        for p in people.values():
            p.step(dt)
            tracks.append(p.as_track())

        yield frame, tracks

        if realtime:
            time.sleep(dt)


if __name__ == "__main__":
    print("Sample frames from fake_radar.generate(seed=42):")
    for frame, tracks in generate(seed=42, max_frames=8, realtime=False):
        ids = [t["id"] for t in tracks]
        print(f"  frame {frame:>3}: {len(tracks)} people {ids}")
        for t in tracks:
            print(f"      ID {t['id']}: "
                  f"x={t['x']:+.2f} y={t['y']:.2f} z={t['z']:+.2f} "
                  f"v=({t['vx']:+.2f},{t['vy']:+.2f},{t['vz']:+.2f})")
