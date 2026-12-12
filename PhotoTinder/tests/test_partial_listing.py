"""A failed listing is not an empty folder or a failed aspect-ratio filter."""
import gc
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from adb import AdbBridge, AdbSource, identifier
from app import App
from core import Filters
from mtp import Entry, ListingError, ListingProgress, communicate_streaming


FOLDER = "/sdcard/Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images"


def records(*rows):
    return "".join("\0".join(row) + "\0" for row in rows)


class PartialListingTests(unittest.TestCase):
    def setUp(self):
        gc.disable()
        self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def wait(self, app, predicate):
        done = tk.BooleanVar(app, False)
        deadline = time.monotonic() + 4

        def check():
            if predicate() or time.monotonic() >= deadline:
                done.set(True)
            else:
                app.after(10, check)
        app.after(10, check)
        app.wait_variable(done)
        self.assertTrue(predicate())

    def test_timeout_retains_1776_records_and_reports_exact_path(self):
        data = records(*[("f", f"IMG-{i:04}.jpg", "123", "1") for i in range(1776)])
        timeout = subprocess.TimeoutExpired("adb", 300, output=data.encode(), stderr=b"")
        bridge = AdbBridge("fake-adb")
        process = Mock(returncode=0)
        with patch("adb.subprocess.Popen", return_value=process), \
                patch("adb.communicate_streaming", side_effect=timeout), \
                self.assertLogs("adb", level="ERROR") as logs:
            with self.assertRaises(ListingError) as raised:
                bridge.list(identifier("serial", FOLDER), progress=lambda _: None)
        error = raised.exception
        self.assertEqual(error.received, 1776)
        self.assertEqual(len(error.entries), 1776)
        self.assertIn("300 s", str(error))
        self.assertIn(FOLDER, str(error))
        self.assertIn(FOLDER, "\n".join(logs.output))
        self.assertEqual(error.entries[-1].name, "IMG-1775.jpg")
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        with patch.object(bridge, "list", side_effect=error), self.assertLogs("mtp", level="ERROR"):
            files, errors = source.snapshot(identifier("serial", FOLDER), Filters(ratio=1), False)
        self.assertEqual(len(files), 1776)
        self.assertEqual(len(errors), 1)
        stats = source.last_scan
        self.assertEqual((stats.received, stats.files, stats.candidates), (1776, 1776, 1776))
        self.assertEqual(stats.processed, 0)
        self.assertEqual(stats.ratio, 0)
        self.assertEqual(stats.phase, "enumeration_failed")
        self.assertIn("Listado incompleto", stats.description())
        self.assertNotIn("0/0", stats.description())

    def test_bad_metadata_and_trailing_fragment_do_not_discard_other_records(self):
        output = records(("f", "before.jpg", "12", "1"),
                         ("e", "missing á.jpg", "0", "No such file or directory"),
                         ("d", "Private", "0", "-"),
                         ("f", "after.jpg", "14", "2")) + "f\0unfinished.jpg\0"
        bridge = AdbBridge()
        with patch.object(bridge, "shell", return_value=output), self.assertLogs("adb", level="ERROR"):
            with self.assertRaises(ListingError) as raised:
                bridge.list(identifier("serial", FOLDER))
        error = raised.exception
        self.assertEqual([e.name for e in error.entries], ["before.jpg", "Private", "after.jpg"])
        self.assertIn(FOLDER + "/missing á.jpg", str(error))
        self.assertIn("No such file", str(error))
        self.assertIn("unfinished.jpg", str(error))

    def test_nonzero_exit_preserves_complete_records_and_stderr(self):
        bridge = AdbBridge("fake-adb")
        output = records(("f", "found.jpg", "12", "1"))
        with patch("adb.subprocess.Popen", return_value=Mock(returncode=1)), \
                patch("adb.communicate_streaming", return_value=(output, "error: device offline")), \
                self.assertLogs("adb", level="ERROR"):
            with self.assertRaises(ListingError) as raised:
                bridge.list(identifier("serial", FOLDER))
        self.assertEqual([e.name for e in raised.exception.entries], ["found.jpg"])
        self.assertIn("device offline", str(raised.exception))
        self.assertIn(FOLDER, str(raised.exception))

    def test_recursive_snapshot_flattens_all_files_before_batch_slicing(self):
        bridge = Mock()
        flat = [Entry(f"root/{i}", f"{i:04}.jpg", False, 123, "1") for i in range(501)]
        nested = [Entry("child/image", "nested.jpg", False, 123, "1")]
        bridge.list.side_effect = lambda folder, cancel=None: (
            flat + [Entry("child", "Sent", True)] if folder == "root" else nested)
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        files, errors = source.snapshot("root", Filters(ratio=1), True)
        self.assertEqual(errors, [])
        self.assertEqual(len(files), 502)
        self.assertEqual({e.id for e in files}, {e.id for e in flat + nested})
        self.assertEqual(len(files[:500]), 500)
        self.assertEqual(len(files[500:]), 2)
        self.assertEqual(source.last_scan.subfolders, 1)
        self.assertEqual(source.last_scan.skipped_folders, 0)
        files, _ = source.snapshot("root", Filters(ratio=1), False)
        self.assertEqual(len(files), 501)
        self.assertEqual(source.last_scan.skipped_folders, 1)
        self.assertIn("No recorridas por ámbito no recursivo: 1", source.last_scan.description())

    def test_partial_child_failure_preserves_siblings_and_child_files(self):
        bridge = Mock()
        child_file = Entry("child/found", "found.jpg", False, 10, "1")

        def listing(folder, cancel=None):
            if folder == "root":
                return [Entry("child", "a-child", True), Entry("last", "z-last.jpg", False, 10, "1")]
            raise ListingError("timeout", [child_file], ["child: timeout"], received=1)
        bridge.list.side_effect = listing
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        with self.assertLogs("mtp", level="ERROR"):
            files, errors = source.snapshot("root", Filters(ratio=1), True)
        self.assertEqual([e.id for e in files], ["child/found", "last"])
        self.assertEqual(source.last_scan.received, 3)
        self.assertEqual(errors, ["child: timeout"])

    def test_gui_failure_shows_reason_and_requires_explicit_partial_acceptance(self):
        image = self.root / "square.png"
        Image.new("RGB", (20, 20)).save(image)
        entry = Entry(identifier("serial", FOLDER + "/square.png"), image.name, False,
                      image.stat().st_size, "1")
        bridge = Mock()
        bridge.list.side_effect = ListingError("timeout", [entry], [FOLDER + ": ADB timeout 300 s"],
                                              received=1776)
        bridge.copy.side_effect = lambda e, dest, cancel=None: shutil.copyfile(image, dest / e.name)
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        app = App()
        self.addCleanup(app.destroy)
        app.mtp_source, app.mtp_folder = source, identifier("serial", FOLDER)
        app.folder.set("ADB: " + FOLDER)
        app.filter_screen()
        app.fields["ratio"].set("1:1")
        with patch("app.messagebox.askokcancel", return_value=True), \
                patch("app.messagebox.showerror") as dialog, \
                patch("app.messagebox.showinfo") as info, \
                self.assertLogs(level="ERROR") as logs:
            app.start_scan()
            self.wait(app, lambda: app.screen == "listing_error")
        self.assertIn(FOLDER, dialog.call_args.args[1])
        self.assertIn("300 s", dialog.call_args.args[1])
        self.assertIn("1776", dialog.call_args.args[1])
        self.assertIn(FOLDER, "\n".join(logs.output))
        info.assert_not_called()
        bridge.copy.assert_not_called()
        self.assertEqual(len(app.partial_files), 1)
        app.use_partial_listing()
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual(len(app.review.photos), 1)
        self.assertIn("LISTADO PARCIAL", app.batch_description())
        bridge.delete.assert_not_called()
        self.addCleanup(app.review_source.cache.cleanup)

    def test_cancel_keeps_visible_received_count_without_waiting_for_worker(self):
        entered, exited = threading.Event(), threading.Event()
        bridge = Mock()
        bridge.supports_progress = True

        def listing(folder, cancel=None, progress=None):
            progress(ListingProgress(1776, 165))
            entered.set()
            cancel.wait(3)
            exited.set()
            entries = [Entry(f"phone/{i}", f"{i}.jpg", False, 123, "1") for i in range(1776)]
            raise ListingError("cancelled", entries, [FOLDER + ": cancelado"],
                               received=1776, cancelled=True)
        bridge.list.side_effect = listing
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        app = App()
        self.addCleanup(app.destroy)
        app.mtp_source, app.mtp_folder = source, identifier("serial", FOLDER)
        app.folder.set("ADB: " + FOLDER)
        app.filter_screen()
        with patch("app.messagebox.askokcancel", return_value=True):
            app.start_scan()
        self.assertTrue(entered.wait(1))
        start = time.monotonic()
        app.cancel_scan()
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertEqual(app.screen, "filters")
        self.assertIn("1776", app.filter_notice.cget("text"))
        self.assertNotIn("0/0", app.filter_notice.cget("text"))
        self.assertTrue(exited.wait(1))
        self.wait(app, lambda: "Progreso final alcanzado" in app.filter_notice.cget("text"))
        self.assertIn("Candidatas: 1776", app.filter_notice.cget("text"))
        bridge.copy.assert_not_called()

    def test_streaming_cancellation_retains_raw_complete_records(self):
        cancel, got_data = threading.Event(), threading.Event()
        child = subprocess.Popen([sys.executable, "-u", "-c",
                                  "import sys,time; sys.stdout.buffer.write("
                                  "b'f\\x00one.jpg\\x00123\\x001\\x00');"
                                  "sys.stdout.flush(); time.sleep(30)"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, encoding="utf-8")
        self.addCleanup(lambda: child.kill() if child.poll() is None else None)

        def progress(data, seconds):
            if data:
                got_data.set()
                cancel.set()
        with self.assertRaises(InterruptedError) as raised:
            communicate_streaming(child, cancel=cancel, progress=progress)
        self.assertTrue(got_data.is_set())
        self.assertIn(b"one.jpg", raised.exception.output)
        self.assertIsNotNone(child.poll())


if __name__ == "__main__":
    unittest.main()
