# Adaptive brightness for Omarchy — local IIO/learning adaptation

Based on [huangzuo's MacBook plugin](https://github.com/huangzuo/macbook-auto-brightness-plugin),
commit `bb3941c4de126a02f99f8a8268d2af56872726ad`. Local adaptations add general
IIO sensor support and persistent, light-specific preference learning.
GPL-2.0-only; see LICENSE. The plugin ID remains `hz.auto-brightness`.

## Using it

- **Left-click the sun icon:** open controls.
- **Right-click:** toggle automatic brightness.
- **Use normal brightness keys:** after you finish adjusting, the plugin
  remembers that brightness for similar light conditions. Allow about 4–6
  seconds for polling/settling. A six-second no-learning guard follows wake,
  startup or sensor reconnection.
- **Preference slider:** shift the whole curve brighter or dimmer.
- **Reset learned preferences:** click twice in the panel while Auto is active.

Learning is local to the light level, not just a global offset. Choosing 1% in
darkness does not make the daytime curve 1%. Nearby light levels blend smoothly.
The automatic floor is 1%, and learned settings survive restarts and reboots.
Newer choices take precedence when preferences contradict one another.

See [LEARNING.md](LEARNING.md) for the source algorithm, exact adaptation,
persistence format, safeguards, and limitations.

## Hardware and dependencies

- Omarchy 4.x / Quickshell on Hyprland; Python 3 standard library, Bash, awk,
  brightnessctl and omarchy-hw-display (already installed on this machine).
- IIO ambient light: either `in_illuminance_input` in lux (original MacBook
  support), or `in_illuminance_raw` with `in_illuminance_scale` and optional
  `in_illuminance_offset`. Conversion is `(raw + offset) * scale`.
- Discovery uses channel files, not fixed device numbers or sensor names.
- Some Intel ISH `als` devices report a scale of 0.001, so raw readings need
  converting; sensors that already expose lux need no conversion.
- Only the internal backlight selected by Omarchy is controlled. Keyboard
  lighting, external displays, night light, and keybindings remain untouched.

No systemd unit, root privileges, new packages, or network calls. Omarchy owns
the child process and stops it when automatic control or the plugin is disabled.

## Local files

Development: `~/dev/omarchy-auto-brightness`
Installed: `~/.config/omarchy/plugins/hz.auto-brightness`
Learned model: `~/.local/state/omarchy-auto-brightness/<backlight-device>.json`
(one file per internal backlight device, e.g. the name in `/sys/class/backlight/`)

This repo is the fork carrying the adaptation: `main` tracks
`https://github.com/michaelroudnitski/omarchy-auto-brightness`, and the original
plugin is kept as the `upstream` remote. Do not overwrite the adaptation with a
blind upstream update/reset. Review and test upstream changes before merging and
deploying. The upstream installation command installs the original MacBook-only
version, not this adaptation.

```
Panel.qml                    native widget and controls
Service.qml                  lifecycle, idle/lock guards, status and reset IPC
bin/auto-brightness           launcher (Python -B avoids hot-reload bytecode writes)
bin/iio-sensor                sensor adapter and read-only probe
lib/controller.py            control/learning event loop and hardware boundary
lib/brightness_model.py      Gaussian-local curve, validation and persistence
tests/                       fixture and mocked-process tests
```

## Diagnostics and disabling

```sh
omarchy-shell hz.auto-brightness-backend status
bash ~/.config/omarchy/plugins/hz.auto-brightness/bin/iio-sensor
omarchy plugin disable hz.auto-brightness
```

Disabling leaves the display at its current brightness. Use normal brightness
keys to choose a manual level. To remove the code and widget:

```sh
omarchy plugin remove hz.auto-brightness
```

The learned model remains in user state unless you explicitly reset/remove it.
Backups and local validation records are under
`~/.local/state/omarchy-auto-brightness/`.

## Validation

```sh
omarchy plugin validate .
bash -n bin/auto-brightness bin/iio-sensor
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v
```

Tests never write real display brightness: temporary IIO fixtures, fake clocks,
and mocked hardware commands cover learning, persistence and lifecycle.
