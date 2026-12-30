"""End-to-end wrapper/pipe/persistence test, with all hardware commands mocked."""
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
from brightness_model import Model


class ProcessTest(unittest.TestCase):
    def test_learn_low_brightness_and_reset_through_parent_pipe(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            commands = root / 'bin'
            commands.mkdir()
            runtime = root / 'runtime'
            runtime.mkdir()
            sensor = root / 'iio/iio:device9'
            sensor.mkdir(parents=True)
            (sensor / 'in_illuminance_raw').write_text('0')
            (sensor / 'in_illuminance_scale').write_text('.001')
            brightness = root / 'brightness'
            brightness.write_text('8')
            model_file = root / 'state/omarchy-auto-brightness/fixture-panel.json'
            Model('fixture-panel').learned(0, 1).save(model_file)
            mock = '''#!/usr/bin/python
import json, os, pathlib, sys
root = pathlib.Path(os.environ['TEST_ROOT'])
name = pathlib.Path(sys.argv[0]).name
if name == 'omarchy-hw-display':
    print('fixture-panel')
elif name == 'hyprctl':
    assert sys.argv[1:] == ['monitors', '-j']
    print(json.dumps([dict(name='eDP-1', dpmsStatus=True, disabled=False)]))
elif name == 'brightnessctl':
    args = sys.argv[1:]
    assert args[:2] == ['-d', 'fixture-panel'], args
    args = [v for v in args[2:] if v != '-q']
    if args == ['max']:
        print(400)
    elif args == ['get']:
        print((root / 'brightness').read_text())
    else:
        assert args[0] == 'set' and len(args) == 2, args
        raw = int(args[1])
        assert 4 <= raw <= 400, raw
        (root / 'brightness').write_text(str(raw))
else:
    raise AssertionError(name)
'''
            for name in ('omarchy-hw-display', 'hyprctl', 'brightnessctl'):
                path = commands / name
                path.write_text(mock)
                path.chmod(0o755)
            env = dict(os.environ, TEST_ROOT=str(root), XDG_RUNTIME_DIR=str(runtime),
                       XDG_STATE_HOME=str(root / 'state'),
                       AUTO_BRIGHTNESS_IIO_ROOT=str(root / 'iio'),
                       PATH=str(commands) + os.pathsep + os.environ['PATH'])
            process = subprocess.Popen([str(ROOT / 'bin/auto-brightness')], env=env,
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, bufsize=0)
            pending = b''
            seen = []

            def wait_for(predicate, timeout=16):
                nonlocal pending
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    while b'\n' in pending:
                        line, pending = pending.split(b'\n', 1)
                        state = json.loads(line)
                        seen.append(state)
                        self.assertFalse(state.get('error'), state)
                        if predicate(state):
                            return state
                    ready, _, _ = select.select([process.stdout], [], [], .2)
                    if ready:
                        data = os.read(process.stdout.fileno(), 8192)
                        if not data:
                            self.fail(f'Controller exited: {process.stderr.read()!r}')
                        pending += data
                self.fail(f'Controller timed out; states={seen}')

            try:
                # A saved 1% preference is applied exactly after startup guard.
                wait_for(lambda state: state.get('brightness') == 1)
                self.assertEqual(brightness.read_text(), '4')
                # One real raw-level change is learned after the settling delay.
                brightness.write_text('8')
                wait_for(lambda state: state.get('learnedCount') == 2)
                self.assertEqual(Model.load(model_file, 'fixture-panel').predict(0), 2)
                # Quickshell's reset command uses this same pipe, no second writer.
                process.stdin.write(b'reset\n')
                process.stdin.flush()
                wait_for(lambda state: state.get('learnedCount') == 0)
                self.assertEqual(Model.load(model_file, 'fixture-panel').predict(0), 12)
            finally:
                process.terminate()
                process.communicate(timeout=5)


if __name__ == '__main__':
    unittest.main()
