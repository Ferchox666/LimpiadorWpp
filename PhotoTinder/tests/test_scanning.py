"""Cancellation and diagnostic regressions; no ADB installation/phone needed."""
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image

from adb import AdbBridge, AdbSource, identifier
from core import Filters
from mtp import Entry
from test_mtp import FakeBridge


class ScanTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.bridge = FakeBridge(self.root)
        self.source = AdbSource(self.bridge)
        self.addCleanup(self.source.cache.cleanup)

    def test_cancel_during_listing_or_copy_stops_before_next_file(self):
        for operation in ("list", "copy"):
            with self.subTest(operation=operation):
                stop, entered, finished = threading.Event(), threading.Event(), threading.Event()
                original = getattr(self.bridge, operation)
                passed_flags, result = [], []
                def blocking(*args, cancel=None):
                    passed_flags.append(cancel)
                    entered.set()
                    if not cancel.wait(2):
                        raise AssertionError("No se recibió la cancelación")
                    raise InterruptedError("Cancelled")
                def work():
                    try:
                        result.append(self.source.scan("folder", Filters(), stop=stop))
                    finally:
                        finished.set()
                with patch.object(self.bridge, operation, side_effect=blocking):
                    worker = threading.Thread(target=work)
                    worker.start()
                    try:
                        self.assertTrue(entered.wait(1))
                        start = time.monotonic()
                        stop.set()
                        self.assertTrue(finished.wait(1))
                        self.assertLess(time.monotonic() - start, 1)
                    finally:
                        stop.set()
                        worker.join(3)
                self.assertEqual(passed_flags, [stop])
                self.assertEqual(result, [([], [])])
                self.assertEqual(self.source.last_scan.phase, "cancelled")
                self.assertEqual(self.bridge.deleted, [])
                self.assertFalse(list(Path(self.source.cache.name).rglob("transfer-*")))
                self.assertEqual(getattr(self.bridge, operation), original)

    def test_running_adb_read_and_pull_are_killed_not_waited_to_timeout(self):
        # Real sleeping child processes prove kill/reap, but never execute adb.
        real_popen = subprocess.Popen
        for arguments in (("devices",), ("-s", "serial", "pull", "/a.jpg", "unused")):
            with self.subTest(command=arguments):
                stop, launched, done = threading.Event(), threading.Event(), threading.Event()
                children, errors = [], []
                def spawn(*args, **kwargs):
                    child = real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)
                    children.append(child)
                    launched.set()
                    return child
                bridge = AdbBridge(executable="fake-adb")
                def work():
                    try:
                        bridge.run(*arguments, cancel=stop)
                    except Exception as exc:
                        errors.append(exc)
                    finally:
                        done.set()
                with patch("adb.subprocess.Popen", side_effect=spawn):
                    worker = threading.Thread(target=work)
                    worker.start()
                    try:
                        self.assertTrue(launched.wait(2))
                        start = time.monotonic()
                        stop.set()
                        self.assertTrue(done.wait(1.5))
                        self.assertLess(time.monotonic() - start, 1.5)
                        self.assertIsNotNone(children[0].poll())
                    finally:
                        stop.set()
                        for child in children:
                            if child.poll() is None:
                                child.kill()
                                child.communicate()
                        worker.join(3)
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], InterruptedError)

    def test_copy_forwards_same_event_to_both_checks_and_pull(self):
        bridge = AdbBridge()
        entry = Entry(identifier("serial", "/sdcard/a.png"), "a.png", False, 123, "1")
        stop = threading.Event()
        with patch.object(bridge, "run", return_value="") as run:
            bridge.copy(entry, self.root, cancel=stop)
        self.assertEqual(len(run.call_args_list), 3)
        self.assertTrue(all(call.kwargs["cancel"] is stop for call in run.call_args_list))
        self.assertEqual(run.call_args_list[1].args[2], "pull")

    def test_already_cancelled_does_not_spawn_a_process(self):
        stop = threading.Event()
        stop.set()
        with patch("adb.subprocess.Popen") as popen:
            with self.assertRaises(InterruptedError):
                AdbBridge(executable="fake-adb").run("devices", cancel=stop)
        popen.assert_not_called()

    def test_enumeration_is_not_reported_as_validated_or_zero_matches(self):
        states = []
        self.source.scan("folder", Filters(ratio=1), details=states.append)
        enumerating = [state for state in states if state.phase == "enumerating"]
        self.assertTrue(enumerating)
        self.assertTrue(all(state.processed == 0 for state in enumerating))
        self.assertTrue(all("Coinciden:" not in state.description() for state in enumerating))
        self.assertEqual(states[-1].phase, "done")
        self.assertEqual(states[-1].processed, 9)
        self.assertEqual(states[-1].matched, 4)
        self.assertEqual(states[-1].ratio, 4)
        self.assertEqual(states[-1].errors, 1)

    def test_prefix_is_not_excluded_and_technical_filters_have_distinct_counts(self):
        square, wide = self.bridge.entries[1], self.bridge.entries[0]
        trashed = replace(square, id="trash", name=".trashed-1700000000-old.png")
        (self.root / trashed.name).write_bytes((self.root / square.name).read_bytes())
        self.bridge.entries = [square, wide, trashed, Entry("text", "readme.txt", False, 3),
                               replace(square, id="large", name="large.png", size=100000)]
        photos, errors = self.source.scan("folder", Filters(ratio=1, max_bytes=1000))
        stats = self.source.last_scan
        self.assertEqual([photo.name for photo in photos], [trashed.name, square.name])
        self.assertEqual(errors, [])
        self.assertEqual((stats.files, stats.candidates, stats.processed, stats.matched), (5, 3, 3, 2))
        self.assertEqual((stats.unsupported, stats.weight, stats.ratio), (1, 1, 1))
        self.assertEqual(self.bridge.copied, [trashed, wide, square])
        # Disabling only ratio admits both; no workaround silently removes filters.
        photos, _ = self.source.scan("folder", Filters(max_bytes=1000))
        self.assertEqual(len(photos), 3)

    def test_zero_matches_reports_ratio_instead_of_silent_zero(self):
        self.bridge.entries = [self.bridge.entries[0]]
        photos, errors = self.source.scan("folder", Filters(ratio=1))
        self.assertEqual((photos, errors), ([], []))
        self.assertEqual(self.source.last_scan.ratio, 1)
        self.assertEqual(self.source.last_scan.errors, 0)

    def test_recursion_is_controlled_only_by_explicit_flag(self):
        original = self.bridge.list
        calls = []
        def listing(folder, cancel=None):
            calls.append(folder)
            if folder == "root":
                return [Entry("folder", "nested", True),
                        Entry("ignored", ".trashed-123-folder", True)]
            return original(folder, cancel=cancel)
        with patch.object(self.bridge, "list", side_effect=listing):
            self.assertEqual(self.source.scan("root", Filters(), recursive=False), ([], []))
            self.assertEqual(calls, ["root"])
            calls.clear()
            photos, _ = self.source.scan("root", Filters(), recursive=True)
        self.assertEqual(len(photos), 8)
        self.assertEqual(calls, ["root", "ignored", "folder"])

    def test_ratio_respects_exif_orientation(self):
        path = self.root / "rotated.jpg"
        image = Image.new("RGB", (80, 40))
        exif = Image.Exif()
        exif[274] = 6
        image.save(path, exif=exif)
        self.bridge.entries = [Entry("rotated", path.name, False, path.stat().st_size, "1")]
        photos, errors = self.source.scan("folder", Filters(ratio=1 / 2, tolerance=0))
        self.assertEqual(errors, [])
        self.assertEqual((photos[0].width, photos[0].height), (40, 80))
