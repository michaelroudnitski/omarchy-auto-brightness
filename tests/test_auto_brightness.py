"""Hardware-free tests: sensor fixtures, learned curves and controller events."""
import json
import math
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'lib'))
from brightness_model import Model, MAX_POINTS
from controller import Controller, Hardware


class Fixtures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.iio = self.root / 'iio'
        self.iio.mkdir()
        self.env = dict(os.environ, AUTO_BRIGHTNESS_IIO_ROOT=str(self.iio))

    def device(self, number=2, name='als', **channels):
        path = self.iio / f'iio:device{number}'
        path.mkdir()
        (path / 'name').write_text(name + '\n')
        for key, value in channels.items():
            (path / f'in_illuminance_{key}').write_text(str(value) + '\n')
        return path

    def probe(self):
        return subprocess.run(['bash', str(ROOT / 'bin/iio-sensor')], env=self.env,
                              text=True, capture_output=True, timeout=3)


class SensorTests(Fixtures):
    def test_asus_raw_scale(self):
        self.device(raw=473953, scale='.001', offset=0)
        self.assertEqual(self.probe().stdout, '473.953 iio-raw\n')

    def test_fractional_lux_not_rounded_to_darkness(self):
        self.device(raw=93, scale='.001')
        self.assertEqual(self.probe().stdout, '0.093 iio-raw\n')

    def test_original_macbook(self):
        self.device(name='acpi-als', input='123.4', scale='.001')
        self.assertEqual(self.probe().stdout, '123.4 iio-input\n')

    def test_offset_before_scale(self):
        self.device(raw=2500, offset=-500, scale='.01')
        self.assertEqual(self.probe().stdout, '20 iio-raw\n')

    def test_optional_offset(self):
        self.device(raw=2500, scale='.01')
        self.assertEqual(self.probe().stdout, '25 iio-raw\n')

    def test_zero_is_valid(self):
        self.device(raw=0, scale='.001')
        self.assertEqual(self.probe().stdout, '0 iio-raw\n')

    def test_discovery_skips_proximity_and_unknown_number(self):
        self.device(number=0, name='prox')
        self.device(number=1, name='prox')
        self.device(number=19, name='vendor-light', raw=2000, scale='.1')
        self.assertEqual(self.probe().stdout, '200 iio-raw\n')

    def test_sysfs_symlink(self):
        device = self.device(raw=3000, scale='.1')
        physical = self.root / 'physical-device'
        device.rename(physical)
        device.symlink_to(physical)
        self.assertEqual(self.probe().stdout, '300 iio-raw\n')

    def test_processed_channel_priority(self):
        self.device(input='12.5', raw=2000, scale=10)
        self.assertEqual(self.probe().stdout, '12.5 iio-input\n')

    def test_raw_without_scale_is_not_lux(self):
        self.device(raw=473953)
        self.assertNotEqual(self.probe().returncode, 0)

    def test_invalid_readings_rejected(self):
        cases = [dict(raw='', scale=1), dict(raw='unavailable', scale=1),
                 dict(raw=-1, scale=1), dict(raw='nan', scale=1),
                 dict(raw='inf', scale=1), dict(raw='1e3000', scale=1),
                 dict(raw=10, scale=0), dict(raw=10, scale=-1),
                 dict(raw=10, scale='broken'), dict(raw=10, scale=1, offset='bad')]
        for channels in cases:
            with self.subTest(channels=channels):
                path = self.device(**channels)
                self.assertNotEqual(self.probe().returncode, 0)
                shutil.rmtree(path)

    def test_reconnect_different_number(self):
        shutil.rmtree(self.device(raw=1000, scale='.001'))
        self.assertNotEqual(self.probe().returncode, 0)
        self.device(number=7, raw=2000, scale='.001')
        self.assertEqual(self.probe().stdout, '2 iio-raw\n')


class ModelTests(Fixtures):
    def test_baseline_control_points(self):
        model = Model('test')
        for lux, brightness in [(0, 12), (5, 15), (100, 40), (400, 65), (2000, 100)]:
            self.assertAlmostEqual(model.predict(lux), brightness)

    def test_one_dark_adjustment_is_exact(self):
        model = Model('test').learned(0, 1)
        self.assertEqual(model.predict(0), 1)
        self.assertEqual(model.updates, 1)

    def test_dark_learning_does_not_shift_daylight(self):
        initial = Model('test')
        model = initial.learned(0, 1)
        self.assertAlmostEqual(model.predict(400), initial.predict(400), places=8)
        self.assertAlmostEqual(model.predict(2000), 100)

    def test_users_explicit_65_percent_preference(self):
        model = Model('test').learned(37.598, 65)
        self.assertEqual(model.predict(37.598), 65)
        self.assertGreater(model.predict(35), 60)
        self.assertGreaterEqual(model.predict(400), 65)

    def test_distinct_dark_and_indoor_preferences(self):
        model = Model('test').learned(37.598, 65).learned(0, 1)
        self.assertEqual(model.predict(0), 1)
        self.assertAlmostEqual(model.predict(37.598), 65, places=8)

    def test_latest_conflicting_preference_wins(self):
        model = Model('test').learned(100, 90).learned(100, 30)
        self.assertEqual(model.predict(100), 30)
        self.assertTrue(all(a[1] <= b[1] for a, b in zip(model.points, model.points[1:])))

    def test_nearby_corrections_coalesce(self):
        model = Model('test')
        for i in range(100):
            model = model.learned(100 + i / 100, 50)
        self.assertLess(len(model.points), 25)

    def test_random_training_stays_monotone_bounded_and_exact(self):
        rng = random.Random(41)
        model = Model('test')
        for _ in range(250):
            lux, brightness = math.expm1(rng.uniform(0, 16)), rng.uniform(1, 100)
            model = model.learned(lux, brightness)
            self.assertAlmostEqual(model.predict(lux), brightness)
            self.assertLessEqual(len(model.points), MAX_POINTS)
            self.assertTrue(all(1 <= y <= 100 for _, y in model.points))
            self.assertTrue(all(a[0] < b[0] and a[1] <= b[1]
                                for a, b in zip(model.points, model.points[1:])))

    def test_offset_does_not_prevent_exact_learning(self):
        model = Model('test').learned(0, 1, offset=10)
        self.assertEqual(model.predict(0, 10), 1)
        self.assertEqual(model.predict(0, 15), 6)

    def test_persists_across_restart_private_and_atomic(self):
        path = self.root / 'state/test.json'
        Model('test').learned(0, 1).learned(37.598, 65).save(path)
        restored = Model.load(path, 'test')
        self.assertAlmostEqual(restored.predict(0), 1)
        self.assertEqual(restored.predict(37.598), 65)
        self.assertEqual(restored.updates, 2)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(path.parent.glob('.model-*')), [])

    def test_failed_atomic_replace_preserves_previous_model(self):
        path = self.root / 'test.json'
        Model('test').save(path)
        previous = path.read_bytes()
        with patch('brightness_model.os.replace', side_effect=OSError('disk failure')):
            with self.assertRaises(OSError):
                Model('test').learned(0, 1).save(path)
        self.assertEqual(path.read_bytes(), previous)
        self.assertEqual(list(self.root.glob('.model-*')), [])

    def test_corrupt_file_is_not_silently_overwritten(self):
        path = self.root / 'test.json'
        path.write_text('broken')
        with self.assertRaises(ValueError):
            Model.load(path, 'test')
        self.assertEqual(path.read_text(), 'broken')

    def test_invalid_model_schemas(self):
        path = self.root / 'test.json'
        cases = [dict(version=2), dict(device='other'), dict(updates=True),
                 dict(offset=float('nan')), dict(points=[[0, 50], [1, 10]]),
                 dict(points=[[0, 10], [0, 20]]), dict(points=[[0, 0], [1, 50]])]
        for change in cases:
            with self.subTest(change=change):
                document = Model('test').document()
                document.update(change)
                path.write_text(json.dumps(document))
                with self.assertRaises(ValueError):
                    Model.load(path, 'test')

    def test_reset_restores_baseline(self):
        path = self.root / 'test.json'
        Model('test').learned(0, 1).save(path)
        Model('test').save(path)
        restored = Model.load(path, 'test')
        self.assertEqual(restored.updates, 0)
        self.assertEqual(restored.predict(0), 12)


class ControllerTests(Fixtures):
    def controller(self, model=None, **kwargs):
        path = self.root / 'model.json'
        return Controller(model or Model('test'), lambda m: m.save(path), **kwargs)

    def ready(self, c, lux=100, raw=160):
        c.frame(lux, raw, 400, 0)
        return c.frame(lux, raw, 400, 7)

    def test_initial_and_wake_values_are_not_training(self):
        c = self.controller()
        for now, raw in [(0, 260), (2, 160), (4, 80), (6, 100)]:
            state, request = c.frame(100, raw, 400, now)
            self.assertIsNone(request)
            self.assertFalse(state['manualOverride'])
        self.assertEqual(c.model.updates, 0)

    def test_learns_after_keypresses_settle(self):
        c = self.controller()
        self.ready(c)
        for now, raw in [(8, 180), (10, 200), (12, 220), (14, 220)]:
            state, request = c.frame(100, raw, 400, now)
            self.assertTrue(state['manualOverride'])
            self.assertIsNone(request)
            self.assertEqual(c.model.updates, 0)
        state, request = c.frame(100, 220, 400, 16)
        self.assertIsNone(request)
        self.assertFalse(state['manualOverride'])
        self.assertEqual(c.model.predict(100), 55)
        self.assertEqual(c.model.updates, 1)
        self.assertEqual(Model.load(self.root / 'model.json', 'test').predict(100), 55)

    def test_setting_the_existing_brightness_does_not_train(self):
        c = self.controller()
        self.ready(c)
        for now in range(8, 20, 2):
            state, request = c.frame(100, 160, 400, now)
            self.assertFalse(state['manualOverride'])
            self.assertIsNone(request)
        self.assertEqual(c.model.updates, 0)

    def test_one_percent_adjustment_is_detected(self):
        c = self.controller()
        self.ready(c)
        c.frame(100, 156, 400, 8)
        c.frame(100, 156, 400, 12)
        self.assertEqual(c.model.predict(100), 39)

    def test_low_target_reached_despite_tiny_difference(self):
        c = self.controller(Model('test').learned(0, 1))
        self.ready(c, lux=0, raw=5)
        state, request = c.frame(0, 5, 400, 8)
        self.assertEqual(state['target'], 1)
        self.assertEqual(request, 4)

    def test_own_ramp_is_never_learned(self):
        c = self.controller()
        raw = 40
        for now in range(0, 70, 2):
            _, request = c.frame(100, raw, 400, now)
            if request is not None:
                self.assertLessEqual(abs(request - raw), 8)
                raw = request
                c.wrote(raw)
        self.assertEqual(raw, 160)
        self.assertEqual(c.model.updates, 0)
        self.assertFalse((self.root / 'model.json').exists())

    def test_smoothing_preserves_fractional_history(self):
        c = self.controller(smoothing=3)
        for now, lux in enumerate([.1, .2, .3, .4]):
            state, _ = c.frame(lux, 160, 400, now)
        self.assertAlmostEqual(state['lux'], .3)

    def test_suspend_gap_discards_pending_adjustment(self):
        c = self.controller()
        self.ready(c)
        c.frame(100, 200, 400, 8)
        state, request = c.frame(100, 120, 400, 100)
        self.assertIsNone(request)
        self.assertFalse(state['manualOverride'])
        self.assertEqual(c.model.updates, 0)

    def test_display_off_and_resume_not_learned(self):
        c = self.controller()
        self.ready(c)
        for now, raw, active in [(8, 40, False), (10, 0, False), (12, 120, True), (14, 160, True)]:
            state, request = c.frame(100, raw, 400, now, active=active)
            self.assertIsNone(request)
            self.assertFalse(state['manualOverride'])
        self.assertEqual(c.model.updates, 0)

    def test_explicit_zero_is_not_undone_or_learned(self):
        c = self.controller()
        self.ready(c)
        state, request = c.frame(100, 0, 400, 8)
        self.assertIsNone(request)
        self.assertEqual(state['pausedReason'], 'Display off')
        self.assertEqual(c.model.updates, 0)

    def test_sensor_error_invalidates_pending_learning(self):
        c = self.controller()
        self.ready(c)
        c.frame(100, 200, 400, 8)
        c.invalidate()
        state, request = c.frame(100, 120, 400, 12)
        self.assertIsNone(request)
        self.assertFalse(state['manualOverride'])
        self.assertEqual(c.model.updates, 0)

    def test_unstable_light_not_immediately_learned(self):
        c = self.controller()
        self.ready(c)
        c.frame(100, 200, 400, 8)
        c.frame(300, 200, 400, 10)
        state, request = c.frame(600, 200, 400, 12)
        self.assertIsNone(request)
        self.assertEqual(c.model.updates, 0)

    def test_save_failure_does_not_activate_unpersisted_model(self):
        c = self.controller()
        self.ready(c)
        c.frame(100, 200, 400, 8)
        c.save = lambda _: (_ for _ in ()).throw(OSError('disk full'))
        with self.assertRaises(OSError):
            c.frame(100, 200, 400, 12)
        self.assertEqual(c.model.updates, 0)

    def test_hardware_write_race_does_not_overwrite_user(self):
        hardware = object.__new__(Hardware)
        hardware.runtime, hardware.device = self.root, 'fixture-panel'
        hardware.read_brightness = lambda: 260
        with patch('controller.command') as command:
            self.assertIsNone(hardware.write(160, 168))
            command.assert_not_called()

    def test_hardware_write_explicitly_targets_display(self):
        hardware = object.__new__(Hardware)
        hardware.runtime, hardware.device = self.root, 'fixture-panel'
        hardware.read_brightness = lambda: 160
        with patch('controller.command') as command:
            self.assertEqual(hardware.write(160, 168), 160)
            command.assert_called_once_with(['brightnessctl', '-d', 'fixture-panel', '-q', 'set', '168'])


if __name__ == '__main__':
    unittest.main()
