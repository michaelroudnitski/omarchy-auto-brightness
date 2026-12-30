"""Persistent Gaussian-local brightness learning (Python standard library only).

Inspired by Chromium's GaussianTrainer, not a verbatim port. See LEARNING.md.
GPL-2.0-only, like the containing plugin.
"""
import bisect
import json
import math
import os
from pathlib import Path
import tempfile

LUX = (0, 5, 20, 50, 100, 200, 400, 700, 1200, 2000)
BRIGHTNESS = (12, 15, 22, 30, 40, 52, 65, 78, 90, 100)
GRID = (0, .1, .25, .5, 1, 2, 5, 10, 20, 50, 100, 200, 400, 700, 1200, 2000, 10000)
SIGMA = .65  # width in natural-log(1 + lux) space
MAX_POINTS = 128


def clamp(value, low=1., high=100.):
    return max(low, min(high, value))


def finite(value, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("Non-numeric brightness model value")
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError("Brightness model value out of range")
    return float(value)


def interpolate(x, points):
    index = bisect.bisect_right([p[0] for p in points], x)
    if index == 0:
        return points[0][1]
    if index == len(points):
        return points[-1][1]
    x0, y0 = points[index - 1]
    x1, y1 = points[index]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


class Model:
    def __init__(self, device, points=None, updates=0, offset=0):
        self.device = device
        self.points = points if points is not None else [
            [math.log1p(lux), interpolate(lux, list(zip(LUX, BRIGHTNESS)))]
            for lux in GRID]
        self.updates = updates
        self.offset = offset

    def predict(self, lux, offset=0):
        x = math.log1p(finite(lux, 0, 1e9))
        return clamp(interpolate(x, self.points) + offset - self.offset)

    def learned(self, lux, chosen, offset=0):
        """Return a new model; caller persists it before making it active."""
        x = math.log1p(finite(lux, 0, 1e9))
        chosen = clamp(finite(chosen, 0, 100))
        offset = finite(offset, -20, 20)
        points = [[px, clamp(py + offset - self.offset)] for px, py in self.points]
        delta = chosen - interpolate(x, points)
        points = [[px, clamp(py + delta * math.exp(-((px - x) / SIGMA) ** 2))]
                  for px, py in points]
        # Keep the exact latest preference; coalesce nearby nonzero anchors to
        # avoid accumulating one knot for every noisy sensor reading.
        points = [p for p in points if p[0] == 0 or abs(p[0] - x) > .08]
        points = [p for p in points if p[0] != x]
        points.append([x, chosen])
        points.sort()
        center = next(i for i, p in enumerate(points) if p[0] == x)
        # Newest preference wins when older preferences conflict. No cubic
        # overshoot or global slope-ratio constraint that darkens all daylight.
        for i in range(center - 1, -1, -1):
            points[i][1] = min(points[i][1], points[i + 1][1])
        for i in range(center + 1, len(points)):
            points[i][1] = max(points[i][1], points[i - 1][1])
        while len(points) > MAX_POINTS:
            candidates = [i for i in range(1, len(points) - 1) if points[i][0] != x]
            index = min(candidates, key=lambda i: points[i + 1][0] - points[i - 1][0])
            points.pop(index)
        return Model(self.device, points, self.updates + 1, offset)

    def document(self):
        return dict(version=1, device=self.device, points=self.points,
                    updates=self.updates, offset=self.offset)

    @classmethod
    def load(cls, path, device):
        try:
            with Path(path).open() as file:
                data = json.load(file)
        except FileNotFoundError:
            return cls(device)
        if not isinstance(data, dict) or data.get("version") != 1 or data.get("device") != device:
            raise ValueError("Unsupported brightness model or wrong display")
        updates = data.get("updates")
        if type(updates) is not int or updates < 0:
            raise ValueError("Invalid learned-update count")
        offset = finite(data.get("offset"), -20, 20)
        rows = data.get("points")
        if not isinstance(rows, list) or not 2 <= len(rows) <= MAX_POINTS:
            raise ValueError("Invalid brightness curve length")
        points = []
        for row in rows:
            if not isinstance(row, list) or len(row) != 2:
                raise ValueError("Invalid brightness curve point")
            points.append([finite(row[0], 0, math.log1p(1e9)), finite(row[1], 1, 100)])
        if points[0][0] != 0 or any(b[0] <= a[0] or b[1] < a[1]
                                  for a, b in zip(points, points[1:])):
            raise ValueError("Brightness curve must be monotonic and start at zero lux")
        return cls(device, points, updates, offset)

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".model-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(self.document(), file, allow_nan=False)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)  # same-directory, atomic; file mode 0600
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
