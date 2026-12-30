"""Display-only controller with a testable, hardware-independent learning loop."""
from collections import deque
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import re
import select
import subprocess
import sys
import time

from brightness_model import Model, clamp, finite

POLL_SECONDS = 2
SETTLE_SECONDS = 3
WAKE_GUARD_SECONDS = 6
MAX_LOG_SPREAD = .35


class Controller:
    def __init__(self, model, save, offset=0, speed=2, smoothing=5):
        self.model, self.save = model, save
        self.offset, self.speed = offset, speed
        self.samples = deque(maxlen=smoothing)
        self.expected = None
        self.pending = None
        self.last_tick = None
        self.was_active = False
        self.guard_until = 0

    def invalidate(self):
        self.expected = None
        self.pending = None
        self.samples.clear()
        self.was_active = False

    def frame(self, lux, raw, maximum, now, active=True):
        finite(lux, 0, 1e9)
        if type(raw) is not int or type(maximum) is not int or not 0 <= raw <= maximum or maximum <= 0:
            raise ValueError("Invalid display brightness")
        gap = self.last_tick is not None and now - self.last_tick > 8
        self.last_tick = now
        active = active and raw > 0  # never undo an explicit display-off value
        if not active:
            self.invalidate()
            self.expected = raw
        elif not self.was_active or self.expected is None or gap:
            self.invalidate()
            self.expected = raw
            self.guard_until = now + WAKE_GUARD_SECONDS
        self.was_active = active
        self.samples.append(lux)
        ambient = sum(self.samples) / len(self.samples)
        current = raw * 100 / maximum
        state = dict(lux=round(ambient, 6), brightness=round(current, 3),
                     target=round(self.model.predict(ambient, self.offset), 3),
                     manualOverride=False, learnedCount=self.model.updates,
                     pausedReason="", error="")
        if not active:
            state["pausedReason"] = "Display off"
            return state, None
        if now <= self.guard_until:
            self.expected = raw
            state["pausedReason"] = "Settling after start or wake"
            return state, None

        if raw != self.expected:
            if self.pending is None:
                self.pending = dict(start=now, changed=now, lux=ambient, raw=raw)
            else:
                self.pending.update(changed=now, raw=raw)
            self.expected = raw
        if self.pending is not None:
            state["manualOverride"] = True
            if now - self.pending["changed"] < SETTLE_SECONDS:
                return state, None
            logs = [math.log1p(value) for value in self.samples]
            stable = (max(logs) - min(logs) <= MAX_LOG_SPREAD and
                      abs(math.log1p(ambient) - math.log1p(self.pending["lux"])) <= MAX_LOG_SPREAD)
            if not stable:
                if now - self.pending["start"] < 30:
                    self.pending.update(lux=ambient, changed=now)
                    return state, None
                # Don't train an ambiguous adjustment during moving light.
                self.pending = None
                self.guard_until = now + WAKE_GUARD_SECONDS
                state["pausedReason"] = "Unstable light; adjustment not learned"
                return state, None
            candidate = self.model.learned(self.pending["lux"], current, self.offset)
            self.save(candidate)  # persist first; failure must not silently lose learning
            self.model = candidate
            self.pending = None
            state.update(manualOverride=False, learnedCount=self.model.updates)

        target = self.model.predict(ambient, self.offset)
        state["target"] = round(target, 3)
        minimum = max(1, math.ceil(maximum / 100))
        desired = max(minimum, min(maximum, int(target * maximum / 100 + .5)))
        # At low brightness even a single hardware step matters. A 3% deadband
        # would otherwise prevent a learned 1% target from ever being reached.
        tolerance = 0 if target <= 10 else max(1, int(maximum * .005))
        if abs(raw - desired) <= tolerance:
            return state, None
        step = max(1, int(maximum * self.speed / 100 + .5))
        request = min(raw + step, desired) if desired > raw else max(raw - step, desired)
        return state, max(minimum, request)

    def wrote(self, actual):
        self.expected = actual


def command(args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=3).stdout.strip()


class Hardware:
    def __init__(self):
        self.device = command(["omarchy-hw-display"])
        if not re.fullmatch(r"[A-Za-z0-9_.:-]+", self.device):
            raise ValueError("No valid internal display backlight")
        self.maximum = int(command(["brightnessctl", "-d", self.device, "max"]))
        if self.maximum <= 0:
            raise ValueError("Invalid maximum brightness")
        self.sensor = Path(__file__).resolve().parents[1] / "bin/iio-sensor"
        self.runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))

    def read_brightness(self):
        return int(command(["brightnessctl", "-d", self.device, "get"]))

    def read_lux(self):
        value, source = command(["bash", str(self.sensor)]).split()
        return finite(float(value), 0, 1e9), source

    def active(self):
        for path in Path('/proc/acpi/button/lid').glob('*/state'):
            if 'closed' in path.read_text().lower():
                return False
        monitors = json.loads(command(["hyprctl", "monitors", "-j"]))
        return any(m.get("name", "").startswith(("eDP-", "LVDS-", "DSI-")) and
                   m.get("dpmsStatus") is True and not m.get("disabled", False)
                   for m in monitors)

    def write(self, expected, requested):
        # Share the stock brightness key command's lock. Check again inside it,
        # so a key pressed during a sensor read is not overwritten or self-taught.
        path = self.runtime / "omarchy-brightness-display.lock"
        with path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return None
            if self.read_brightness() != expected:
                return None
            command(["brightnessctl", "-d", self.device, "-q", "set", str(requested)])
            return self.read_brightness()


def model_path(device):
    state = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state")))
    return state / "omarchy-auto-brightness" / f"{device}.json"


def emit(state):
    print(json.dumps(state, allow_nan=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("offset", nargs="?", default=0, type=int)
    parser.add_argument("speed", nargs="?", default=2, type=int)
    parser.add_argument("smoothing", nargs="?", default=5, type=int)
    parser.add_argument("--reset-learning", action="store_true",
                        help="Reset saved preferences while the plugin is paused")
    args = parser.parse_args()
    try:
        hardware = Hardware()
        path = model_path(hardware.device)
        # Only one model writer/controller for this display per session.
        lock = (hardware.runtime / f"hz-auto-brightness-{hardware.device}.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.reset_learning:
            Model(hardware.device).save(path)
            emit(dict(learnedCount=0, error=""))
            return 0
    except BlockingIOError:
        emit(dict(error="Controller already running; use the panel to reset preferences"))
        return 1
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        emit(dict(error=str(error)))
        return 1

    def make_controller(model):
        return Controller(model, lambda m: m.save(path),
                          int(clamp(args.offset, -20, 20)),
                          int(clamp(args.speed, 1, 5)), int(clamp(args.smoothing, 1, 10)))

    controller = None
    input_open = True
    next_tick = 0.
    while True:
        now = time.clock_gettime(time.CLOCK_BOOTTIME)  # includes suspend time
        if now >= next_tick:
            try:
                if controller is None:
                    controller = make_controller(Model.load(path, hardware.device))
                raw = hardware.read_brightness()
                if not hardware.active():
                    state, _ = controller.frame(0., raw, hardware.maximum, now, active=False)
                else:
                    lux, source = hardware.read_lux()
                    state, request = controller.frame(lux, raw, hardware.maximum, now)
                    state["sensor"] = source
                    if request is not None:
                        actual = hardware.write(raw, request)
                        if actual is not None:
                            controller.wrote(actual)
                            state["brightness"] = round(actual * 100 / hardware.maximum, 3)
                state["modelPath"] = str(path)
                emit(state)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                if controller:
                    controller.invalidate()
                emit(dict(error=str(error), modelPath=str(path)))
            next_tick = time.clock_gettime(time.CLOCK_BOOTTIME) + POLL_SECONDS
        # Only fixed commands over the parent-owned stdin pipe, not a socket
        # or shell evaluator. Reset goes through this single model writer.
        if input_open:
            ready, _, _ = select.select([sys.stdin], [], [], .2)
            if ready:
                line = sys.stdin.readline()
                if not line:
                    input_open = False
                elif line.strip() == "reset":
                    try:
                        fresh = Model(hardware.device)
                        fresh.save(path)
                        controller = make_controller(fresh)
                        next_tick = 0.
                    except (OSError, ValueError) as error:
                        emit(dict(error=str(error)))
        else:
            time.sleep(.2)


if __name__ == "__main__":
    raise SystemExit(main())
