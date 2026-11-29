# SPDX-License-Identifier: GPL-3.0-or-later
#
# Tests for two programs on one screen: library/smartmonitor/watch.py and after_write_failure in smartmonitor.py.
# Run from the project folder: python -m unittest tests.library.smartmonitor.test_watch -v

import argparse
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, ROOT)

from library.smartmonitor import watch  # noqa: E402

LOOKS_PER_S = round(1 / watch.LOOK_S)


def seconds(n, look):
    return look * round(n * LOOKS_PER_S)


class Screen:
    """What the program sees at every look: 'X' = plugged in, '.' = gone; the last look repeats forever.
    The clock moves with the looks (one look = LOOK_S), so the string is a timeline."""

    def __init__(self, looks):
        self.looks, self.index, self.now = looks, 0, 0.0

    def present(self):
        look = self.looks[min(self.index, len(self.looks) - 1)]
        self.index += 1
        return look == "X"

    def sleep(self, pause):
        self.now += pause

    def clock(self):
        return self.now

    def wait(self, **options):
        watch.wait_after_failure(self.present, sleep=self.sleep, clock=self.clock, **options)
        return self.now


class WatchTest(unittest.TestCase):
    def test_another_program_uploads_a_theme(self):
        # Gone when we look (restarting into its upload mode), back for the upload, gone again, back with its theme.
        upload = seconds(17, "X") + seconds(1, ".") + "X"
        with self.assertRaises(watch.ForeignUpload):
            Screen(seconds(1, ".") + upload).wait()
        # Our write failed on the old handle when the screen was already back in its upload mode.
        with self.assertRaises(watch.ForeignUpload):
            Screen(upload).wait()

    def test_cable_out_and_back_in(self):
        self.assertAlmostEqual(Screen(seconds(5, ".") + "X").wait(), 5 + watch.QUIET_S, delta=0.5)
        # Windows still listed the screen for a moment after it was pulled out: the same restart, not a second one.
        self.assertAlmostEqual(Screen("X" + seconds(5, ".") + "X").wait(), 5 + watch.QUIET_S, delta=0.5)

    def test_wobbly_plug_is_one_restart(self):
        looks = seconds(1, ".") + seconds(1, "X") + seconds(1, ".") + "X"
        self.assertAlmostEqual(Screen(looks).wait(), 3 + watch.QUIET_S, delta=0.5)

    def test_screen_never_left(self):
        self.assertAlmostEqual(Screen("X").wait(), watch.QUIET_S, delta=0.5)

    def test_long_gone_keeps_waiting(self):
        self.assertAlmostEqual(Screen(seconds(600, ".") + "X").wait(), 600 + watch.QUIET_S, delta=0.5)

    def test_back_for_a_while_then_gone_again_counts(self):
        # Twice pulled out within QUIET_S looks the same as an upload by another program: that is the price.
        with self.assertRaises(watch.ForeignUpload):
            Screen(seconds(2, ".") + seconds(10, "X") + seconds(2, ".") + "X").wait()

    def test_no_restart_then_pulled_out_once_carries_on(self):
        # Writes failed while the screen stayed there (it hangs): pulling it out once is not a second restart.
        looks = seconds(10, "X") + seconds(3, ".") + "X"
        self.assertAlmostEqual(Screen(looks).wait(assume_back=False), 13 + watch.QUIET_S, delta=0.5)
        with self.assertRaises(watch.ForeignUpload):  # right after a first failure it may be an upload mode
            Screen(looks).wait(assume_back=True)

    def test_pulled_out_by_hand_is_no_restart(self):
        # Away longer than RESTART_S is a hand on the cable, also right after a start or a first failure.
        looks = seconds(10, "X") + seconds(8, ".") + "X"
        self.assertAlmostEqual(Screen(looks).wait(assume_back=True), 18 + watch.QUIET_S, delta=0.5)
        self.assertAlmostEqual(Screen(looks).wait(quiet_s=watch.START_S), 18 + watch.START_S, delta=0.5)
        # Also a second pull after it came back once, when it stays out long enough.
        looks = seconds(2, ".") + seconds(10, "X") + seconds(8, ".") + "X"
        self.assertAlmostEqual(Screen(looks).wait(), 20 + watch.QUIET_S, delta=0.5)

    def test_no_restart_still_sees_a_whole_upload(self):
        looks = seconds(10, "X") + seconds(1, ".") + seconds(17, "X") + seconds(1, ".") + "X"
        with self.assertRaises(watch.ForeignUpload):
            Screen(looks).wait(assume_back=False)

    def test_at_the_start(self):
        self.assertAlmostEqual(Screen("X").wait(quiet_s=watch.START_S), watch.START_S, delta=0.5)
        # Started halfway another program's upload: its closing restart comes within START_S.
        with self.assertRaises(watch.ForeignUpload):
            Screen(seconds(10, "X") + seconds(1, ".") + "X").wait(quiet_s=watch.START_S)
        # Started while it was still restarting into its upload mode.
        with self.assertRaises(watch.ForeignUpload):
            Screen(seconds(1, ".") + seconds(17, "X") + seconds(1, ".") + "X").wait(quiet_s=watch.START_S)


def load_program():
    spec = importlib.util.spec_from_file_location("smartmonitor_program", os.path.join(ROOT, "smartmonitor.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Transport:
    def __init__(self, failing_opens=()):
        self.closed = self.opened = 0
        self.failing_opens = list(failing_opens)  # errors the next opens raise, in turn

    def close(self):
        self.closed += 1

    def open(self):
        self.opened += 1
        if self.failing_opens:
            raise self.failing_opens.pop(0)


class Wait:
    """Stands in for watch.wait_after_failure: remembers how it was called, raises what it is told to."""

    def __init__(self, raises=None):
        self.calls, self.raises = [], raises

    def __call__(self, present, **options):
        self.calls.append(options)
        if self.raises:
            raise self.raises


class AfterWriteFailureTest(unittest.TestCase):
    def setUp(self):
        self.program = load_program()
        self.tmp = tempfile.TemporaryDirectory()
        self.program.STATE_FILE = os.path.join(self.tmp.name, "smartmonitor-state.json")
        self.program.write_state({"uploaded_sha256": "abc", "theme": "ops", "ops_names": ["Bakkerij"]})
        self.lines = []

    def tearDown(self):
        self.tmp.cleanup()

    def state(self):
        with open(self.program.STATE_FILE, encoding="utf-8") as stream:
            return json.load(stream)

    def test_other_program_uploaded_stops_and_forgets_our_theme(self):
        transport = Transport()
        with self.assertRaises(SystemExit) as stopped:
            self.program.after_write_failure(transport, OSError("weg"), 1, say=self.lines.append,
                                             wait=Wait(watch.ForeignUpload()))
        self.assertEqual(stopped.exception.code, 1)
        self.assertEqual(self.state(), {"uploaded_sha256": None, "theme": "ops", "ops_names": ["Bakkerij"]},
                         "the next start puts its own theme back")
        self.assertIn("Even niets sturen", self.lines[0])
        self.assertIn("een ander programma er zijn eigen thema op", self.lines[-1])
        self.assertIn("oplaadde", self.lines[-1])
        self.assertEqual((transport.closed, transport.opened), (1, 0), "closed, never opened again")

    def test_quiet_again_carries_on(self):
        wait = Wait()
        transport = Transport()
        for failures in (1, 2, 5):
            self.program.after_write_failure(transport, OSError("weg"), failures, say=self.lines.append,
                                             wait=wait, present=lambda: True)
        self.assertEqual([c["assume_back"] for c in wait.calls], [True, False, False],
                         "only right after a first failure can a screen that is there be in an upload mode")
        self.assertEqual({c["quiet_s"] for c in wait.calls}, {watch.QUIET_S})
        self.assertEqual((transport.closed, transport.opened), (3, 3))
        self.assertEqual(self.state()["uploaded_sha256"], "abc", "our theme is still on it")
        self.assertEqual(len(self.lines), 2, "the long message once, then the hint at the 5th failure")
        self.assertIn("Trek het schermpje even uit", self.lines[1])
        self.assertIn(f"{watch.QUIET_S:.0f} s rustig", self.lines[1])

    def test_opening_fails_right_after_the_wait_watches_again(self):
        from library.smartmonitor.transport import ScreenNotFound
        wait = Wait()
        transport = Transport(failing_opens=[ScreenNotFound("weg"), OSError("open failed")])
        self.program.after_write_failure(transport, OSError("weg"), 1, say=self.lines.append, wait=wait)
        self.assertEqual(len(wait.calls), 3, "no blind retry: back to watching after every failed open")
        self.assertEqual([c["assume_back"] for c in wait.calls], [True, False, False])
        self.assertEqual(transport.opened, 3)

    def test_at_the_start(self):
        wait = Wait()
        transport = Transport()
        self.program.settle_at_start(transport, say=self.lines.append, wait=wait)
        self.assertEqual(wait.calls, [{"quiet_s": watch.START_S, "assume_back": True}])
        self.assertEqual((transport.closed, transport.opened), (1, 1))
        self.assertIn(f"Eerst {watch.START_S:.0f} s kijken", self.lines[0])
        with self.assertRaises(SystemExit):
            self.program.settle_at_start(Transport(), say=self.lines.append, wait=Wait(watch.ForeignUpload()))
        self.assertIsNone(self.state()["uploaded_sha256"])
        self.assertIn("Net na het starten herstartte het schermpje vanzelf", self.lines[-1])


class Stop(Exception):
    """Ends the endless loop of cmd_run / cmd_ops in a test."""


class WiringTest(unittest.TestCase):
    """cmd_run and cmd_ops really use the guard: wait at the start (not with --upload), watch after a failed write."""

    def setUp(self):
        self.program = load_program()
        self.tmp = tempfile.TemporaryDirectory()
        self.program.STATE_FILE = os.path.join(self.tmp.name, "smartmonitor-state.json")
        self.calls, self.lines = [], []
        program = self.program
        program.take_lock = lambda *args, **kwargs: None
        program.open_screen = lambda transport, **kwargs: self.calls.append("open") or True
        program.settle_at_start = lambda transport, **kwargs: self.calls.append("settle")

        def failed(transport, error, failures, **kwargs):
            self.calls.append(("watch", failures))
            raise Stop()
        program.after_write_failure = failed

    def tearDown(self):
        self.tmp.cleanup()

    def transport_class(self):
        calls = self.calls

        class FailingTransport:
            def __init__(self, path=None):
                pass

            def write(self, report):
                calls.append("write")
                raise OSError("weg")

            def close(self):
                pass
        return FailingTransport

    def run_dashboard(self, upload):
        program = self.program
        compiled = mock.Mock(data=b"thema", tags={}, metrics={})
        compiled.name = "test"
        program.compile_or_exit = lambda folder: compiled
        program.check_metrics = lambda compiled, metrics: None
        program.Metrics = lambda custom: mock.Mock(read=lambda names, wait=False: {})
        program.upload = lambda transport, compiled, folder: self.calls.append("upload")
        program.write_state({"uploaded_sha256": program.digest(b"thema")})
        args = argparse.Namespace(theme=None, interval=1, upload=upload)
        with mock.patch("library.smartmonitor.transport.HidTransport", self.transport_class()), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(Stop):
            program.cmd_run(args, {"theme": "x", "interval": 1})
        return self.calls

    def run_ops(self, upload):
        from library.smartmonitor import ops
        program, calls = self.program, self.calls
        program.ops_settings = lambda args: ({"url": "https://ops.example.org", "key": "msk_" + "A" * 43, "seconds": 5,
                                              "orientation": "landscape", "upside_down": False}, False)
        program.ops_logger = lambda: self.lines.append

        class Poller:
            last_status = 0

            def __init__(self, url, key):
                pass

            def poll_once(self):
                return 0

            def start(self):
                pass

            def snapshot(self):
                return {"payload": None}

        class Screen:
            def __init__(self, *args, **kwargs):
                pass

            def ensure_theme(self, state, force=False):
                calls.append("upload")

            def tick(self, moment):
                calls.append("write")
                raise OSError("weg")

        args = argparse.Namespace(upload=upload, url=None, key=None, seconds=None, orientation=None, upside_down=None)
        with mock.patch("library.smartmonitor.transport.HidTransport", self.transport_class()), \
                mock.patch.object(ops, "Poller", Poller), mock.patch.object(ops, "OpsScreen", Screen), \
                self.assertRaises(Stop):
            program.cmd_ops(args, {})
        return calls

    def test_dashboard_waits_at_the_start_and_watches_after_a_failed_write(self):
        self.assertEqual(self.run_dashboard(upload=False), ["open", "settle", "write", ("watch", 1)])

    def test_dashboard_with_upload_takes_the_screen_at_once(self):
        self.assertEqual(self.run_dashboard(upload=True), ["open", "upload", "write", ("watch", 1)])

    def test_ops_waits_at_the_start_and_watches_after_a_failed_write(self):
        self.assertEqual(self.run_ops(upload=False), ["open", "settle", "write", ("watch", 1)])

    def test_ops_with_upload_takes_the_screen_at_once(self):
        self.assertEqual(self.run_ops(upload=True), ["open", "upload", "write", ("watch", 1)])


if __name__ == "__main__":
    unittest.main()
