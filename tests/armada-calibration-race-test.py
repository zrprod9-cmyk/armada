import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "decky/armada-control/py_modules"))
from armada_control import calibration


class FakeFd:
    def __init__(self, events):
        self.closed = False
        self.events = events

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.close()

    def fileno(self):
        return 42

    def close(self):
        self.closed = True
        self.events.append("close_fd")


class CalibrationSessionRaceTest(unittest.TestCase):
    def setUp(self):
        calibration._closed_tokens.clear()
        calibration._calibration_session_token = None
        calibration._session_fd = None
        calibration._session_device = None
        calibration._recording = None
        calibration._ranges_stale = False

    def test_stalled_open_and_rapid_close_never_leaves_intercept_stuck(self):
        events = []
        entered_open = threading.Event()
        release_open = threading.Event()
        fake_dev = {"event": "event0", "path": "/dev/input/event0", "name": "Retroid Pocket Controller", "source": "sysfs"}

        def slow_open():
            entered_open.set()
            self.assertTrue(release_open.wait(5))
            events.append("open_fd")
            fd = FakeFd(events)
            calibration._session_fd = fd
            calibration._session_device = fake_dev
            return fake_dev

        with (
            patch.object(calibration, "open_session_device", side_effect=slow_open),
            patch.object(calibration, "begin_calibration_intercept", side_effect=lambda: events.append("overlay") or True),
            patch.object(calibration, "end_calibration_intercept", side_effect=lambda: events.append("reset") or True),
        ):
            t_begin = threading.Thread(target=calibration.begin_session, args=("tok1",))
            t_begin.start()
            self.assertTrue(entered_open.wait(5))
            t_end = threading.Thread(target=calibration.end_session, args=("tok1",))
            t_end.start()
            time.sleep(0.05)
            release_open.set()
            t_begin.join(timeout=5)
            t_end.join(timeout=5)

        self.assertIsNone(calibration._calibration_session_token)
        self.assertIsNone(calibration._session_fd)
        self.assertEqual(events, ["open_fd", "overlay", "close_fd", "reset"])

    def test_out_of_order_end_before_begin_prevents_intercept(self):
        events = []
        with (
            patch.object(calibration, "open_session_device", side_effect=lambda: events.append("open")),
            patch.object(calibration, "begin_calibration_intercept", side_effect=lambda: events.append("overlay") or True),
            patch.object(calibration, "end_calibration_intercept", side_effect=lambda: events.append("reset") or True),
        ):
            self.assertFalse(calibration.end_session("tok2"))
            self.assertFalse(calibration.begin_session("tok2"))
        self.assertEqual(events, [])
        self.assertIsNone(calibration._calibration_session_token)

    def test_concurrent_controller_state_during_open_close_never_throws_attribute_error(self):
        fake_dev = {"event": "event0", "path": "/dev/input/event0", "name": "Retroid Pocket Controller", "source": "sysfs"}
        errors = []
        stop = threading.Event()

        def fake_open_session():
            calibration._session_fd = FakeFd([])
            calibration._session_device = fake_dev
            return fake_dev

        def poller():
            while not stop.is_set():
                try:
                    calibration.controller_state()
                except Exception as exc:
                    errors.append(exc)

        with (
            patch.object(calibration, "open_session_device", side_effect=fake_open_session),
            patch.object(calibration, "calibration_event", return_value=fake_dev),
            patch.object(calibration, "read_backend_controls", return_value={"left_x": {"value": 0, "min": -1408, "max": 1408, "fuzz": 0}}),
            patch.object(calibration, "begin_calibration_intercept", return_value=True),
            patch.object(calibration, "end_calibration_intercept", return_value=True),
            patch("builtins.open", side_effect=lambda *_a, **_kw: FakeFd([])),
        ):
            t = threading.Thread(target=poller)
            t.start()
            for i in range(40):
                tok = f"t-{i}"
                calibration.begin_session(tok)
                calibration.end_session(tok)
            stop.set()
            t.join(timeout=5)
        self.assertEqual(errors, [])

    def test_force_end_session_cleans_up_on_unload(self):
        events = []
        calibration._calibration_session_token = "tok3"
        calibration._session_fd = FakeFd(events)
        calibration._session_device = {"event": "event0"}
        with patch.object(calibration, "end_calibration_intercept", side_effect=lambda: events.append("reset") or True):
            self.assertTrue(calibration.force_end_session())
            self.assertFalse(calibration.force_end_session())
        self.assertIsNone(calibration._calibration_session_token)
        self.assertIsNone(calibration._session_fd)
        self.assertEqual(events, ["close_fd", "reset"])


if __name__ == "__main__":
    unittest.main()
