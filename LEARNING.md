# Learning model

This is a small independent implementation inspired by Chromium's
[GaussianTrainer](https://chromium.googlesource.com/chromium/src/+/6ca7b8e4809017221255608428ca742cc3caca7e/chrome/browser/chromeos/power/auto_screen_brightness/gaussian_trainer.cc)
and its
[documented parameters](https://chromium.googlesource.com/chromium/src/+/6ca7b8e4809017221255608428ca742cc3caca7e/chrome/browser/chromeos/power/auto_screen_brightness/gaussian_trainer.h).
It is not a verbatim port or a claim to match the current ChromeOS product.
No external Python packages, machine-learning runtime, network access, or
screen-content capture are involved.

## Curve update

Let x = log(1 + lux). Starting with the existing plugin's default brightness
points, resampled onto a finer low-light grid, predict by piecewise linear
interpolation in x. This interpolation preserves monotonicity without overshoot.

For a settled manual adjustment at x_user:

    delta = chosen_brightness - predicted_brightness
    b_i = clamp(b_i + delta * exp(-((x_i - x_user) / 0.65)^2), 1, 100)

Insert the user's exact (x_user, chosen_brightness) anchor, then constrain
points to its left to be no brighter, and points to its right to be no dimmer.
The latest adjustment wins where older points contradict it. Close anchors
are coalesced and the table is bounded to 128 points.

The global preference slider still shifts the curve. Learning first rebases
the curve at the current slider offset so a newly chosen value is honored
exactly, even with a nonzero slider setting. The reference offset is persisted.

Differences from Chromium: log1p handles zero and fractional lux, there is no
partial-update rate limit or global-curve outlier veto, and monotone linear
interpolation replaces its cubic spline and slope-ratio constraints. A single
settled adjustment is enough. In particular, teaching 1% at zero lux does not
scale down the whole daytime curve.

## Event handling

- Poll every two seconds; preserve fractional lux and a moving sample window.
- Compare observed raw panel brightness with the last confirmed write. All
  raw changes count, including one-percentage-point key steps.
- Stop automatic writes while a manual adjustment is settling. Wait at least
  three seconds after the last observed change (normally 4–6 seconds after the
  last keypress including polling).
- Train only with reasonably stable light: spread and movement are bounded
  in log1p(lux) space. Ambiguous continuously changing light is not trained.
- Pause the child controller while Omarchy is idle or locked. Also suppress
  control when the internal panel is DPMS-off, the lid is closed, or its raw
  brightness is zero. Do not learn restoration values on startup/resume.
- Use CLOCK_BOOTTIME to detect suspend gaps and discard pending observations.
  A six-second guard follows startup, reconnection, and wake.
- Serialize display writes with Omarchy's brightness-command lock and re-read
  brightness inside that lock to avoid overwriting a concurrent key adjustment.
- Own writes are recorded explicitly and are never training examples.
- Minimum automatic brightness is 1%. The deadband is zero hardware steps
  below 10%, so a 1% target really can be reached; above that it is about 0.5%.

Without intercepting/rebinding keys, the kernel cannot identify which program
changed a sysfs brightness value. This controller treats other changes during
an active, stable session as manual. Do not run another brightness automation
alongside it. The existing Omarchy keyboard-backlight service is independent.

## Persistence and reset

Models are separate per internal backlight device:

    $XDG_STATE_HOME/omarchy-auto-brightness/<device>.json

XDG_STATE_HOME defaults to ~/.local/state. Schema version, display identifier,
finite values, bounds, ordering and monotonicity are checked on load. Invalid
models pause control rather than being silently overwritten. Writes use a
mode-0600 temporary file, fsync, same-directory atomic replacement and directory
fsync. The controller holds a per-display runtime lock to prevent two writers.

The panel's reset button requires two clicks and sends a fixed `reset` command
through the already-running controller's stdin. It restores the default curve
but leaves the global preference slider unchanged. It is enabled while Auto
is running; it does not launch a second controller or delete arbitrary files.

IPC reset while running:

    omarchy-shell hz.auto-brightness-backend resetLearning

Reset while paused (also usable for recovery from a malformed model):

    ~/.config/omarchy/plugins/hz.auto-brightness/bin/auto-brightness --reset-learning

Tests cover exact anchors, local influence, monotonicity, contradictory and
repeated choices, bounded state, atomic persistence, failure handling, fractional
sensors, wake guards, own-write exclusion, and a full mocked process performing
low-light learning and reset through its parent pipe. Physical suspend/resume
and subjective calibration still need testing on each machine.
