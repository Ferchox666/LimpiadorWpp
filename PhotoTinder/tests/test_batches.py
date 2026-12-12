"""Batch and checkpoint regressions; only temporary images and fake devices."""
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

from app import App
from adb import AdbBridge, AdbSource
import checkpoint
from core import Filters, scan, snapshot
from device_picker import DevicePicker
from mtp import Entry, Page
from paging import Enumerator, LocalPager
from types import SimpleNamespace


class BatchTests(unittest.TestCase):
    def setUp(self):
        gc.disable()
        self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "desktop").mkdir()
        patcher = patch("quarantine.desktop_folder", return_value=self.root / "desktop")
        patcher.start()
        self.addCleanup(patcher.stop)

    def photos(self, count):
        image = self.root / "source"
        image.mkdir()
        for index in range(count):
            Image.new("RGB", (10, 10)).save(image / f"{index:04}.png")
        return image

    def wait(self, app, predicate):
        done = tk.BooleanVar(app, False)
        deadline = time.monotonic() + 5

        def check():
            if predicate() or time.monotonic() >= deadline:
                done.set(True)
            else:
                app.after(10, check)
        app.after(10, check)
        app.wait_variable(done)
        self.assertTrue(predicate())

    def test_default_500_boundary_snapshot_does_not_shift_after_removal(self):
        root = self.photos(503)
        files, errors = snapshot(root, False)
        self.assertEqual(errors, [])
        first, _ = scan(root, Filters(), paths=files[:500])
        self.assertEqual(len(first), 500)
        for photo in first:
            photo.path.unlink()
        second, errors = scan(root, Filters(), paths=files[500:1000])
        self.assertEqual([p.name for p in second], ["0500.png", "0501.png", "0502.png"])
        self.assertEqual(errors, [])

    def test_remote_batch_downloads_only_slice_and_never_relists(self):
        root = self.photos(503)
        entries = tuple(Entry(str(p), p.name, False, p.stat().st_size, "1")
                        for p in sorted(root.iterdir()))
        bridge = Mock()
        bridge.list.return_value = list(entries)
        bridge.copy.side_effect = lambda e, dest, cancel=None: shutil.copyfile(
            Path(e.id), dest / e.name)
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        frozen, _ = source.snapshot("phone", Filters(), False)
        photos, errors = source.scan("phone", Filters(), candidates=frozen[:500])
        self.assertEqual((len(photos), errors), (500, []))
        self.assertEqual(bridge.copy.call_count, 500)
        bridge.list.return_value = []  # Remote contents may have changed meanwhile.
        photos, errors = source.scan("phone", Filters(), candidates=frozen[500:])
        self.assertEqual((len(photos), errors), (3, []))
        self.assertEqual(bridge.list.call_count, 1)
        bridge.delete.assert_not_called()

    def test_single_click_selects_unopened_folder_all_modes(self):
        app = App()
        self.addCleanup(app.destroy)
        for mode in ("Local", "ADB", "MTP"):
            bridge = Mock()
            bridge.list.side_effect = lambda folder, cancel=None: [
                Entry("heavy", "WhatsApp Images", True), Entry("file", "a.png", False)]
            chosen = Mock()
            picker = DevicePicker(app, SimpleNamespace(bridge=bridge), mode, chosen)
            self.wait(app, lambda: not picker.loading)
            if mode == "MTP":
                picker.tree.selection_set("0")
                picker.enter()  # Open device, but NOT the heavy storage/folder row.
                self.wait(app, lambda: not picker.loading)
            calls = bridge.list.call_count
            picker.tree.selection_set("1")
            picker.controls()
            self.assertEqual(str(picker.select_marked.cget("state")), "disabled")
            picker.tree.selection_set("0")
            picker.controls()
            self.assertEqual(str(picker.select_marked.cget("state")), "normal")
            picker.choose_marked()
            self.assertEqual(chosen.call_args.args[0], "heavy")
            self.assertEqual(bridge.list.call_count, calls)

    def test_gui_batches_pause_totals_checkpoint_and_restore(self):
        root = self.photos(5)
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(root))
        app.filter_screen()
        self.assertEqual(app.fields["batch_size"].get(), "500")
        app.fields["batch_size"].set("2")
        app.start_scan()
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual(len(app.review.photos), 2)
        self.assertIn("1 a 2", app.batch_description())
        self.assertIn("Total por determinar", app.batch_description())
        self.assertEqual(len(app.batch_files), 2)
        app.review.decide(False)
        app.pause_review()
        self.assertEqual(app.screen, "paused")
        app.review_screen()
        self.assertEqual(app.review.index, 1)
        app.review.decide(False)
        app.review.finish(False)
        app.summary_screen(app.review)
        save = self.root / "progress.json"
        with patch("app.filedialog.asksaveasfilename", return_value=str(save)), \
                patch("app.messagebox.showinfo"):
            app.save_progress()
        state = checkpoint.load(save)
        self.assertEqual(state["saved"], 2)
        self.assertEqual(state["remaining"], ())
        self.assertEqual(state["filters"], Filters())
        # New process/session would reconstruct the same state without previews.
        app.folder_screen()
        with patch("app.filedialog.askopenfilename", return_value=str(save)):
            app.restore_progress()
        self.assertEqual(app.screen, "summary")
        app.start_scan(next_batch=True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0002.png", "0003.png"])
        self.assertEqual(app.review.saved, 2)
        self.assertIn("3 a 4", app.batch_description())
        self.assertIn("Total por determinar", app.batch_description())
        app.review.decide(False)
        app.review.finish(False)  # Early conclude: one image remains in this batch.
        app.summary_screen(app.review)
        with patch("app.filedialog.asksaveasfilename", return_value=str(save)), \
                patch("app.messagebox.showinfo"):
            app.save_progress()
        app.folder_screen()
        with patch("app.filedialog.askopenfilename", return_value=str(save)):
            app.restore_progress()
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0003.png"])
        self.assertEqual(app.review.saved, 3)
        app.review.decide(False)
        app.review.finish(False)
        app.summary_screen(app.review)
        app.start_scan(next_batch=True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0004.png"])
        self.assertFalse(app.has_next_batch())

    def test_empty_filtered_batch_allows_next_batch(self):
        root = self.photos(3)
        Image.new("RGB", (20, 10)).save(root / "0002.png")
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(root))
        app.filter_screen()
        app.fields["batch_size"].set("2")
        app.orientation.set("Horizontal")
        with patch("app.messagebox.showinfo"):
            app.start_scan()
            self.wait(app, lambda: app.screen == "summary")
        self.assertTrue(app.has_next_batch())
        app.start_scan(next_batch=True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0002.png"])

    def test_start_300_skips_downloads_then_prefetches_800_without_relisting(self):
        image = self.root / "image.png"
        Image.new("RGB", (10, 10)).save(image)
        entries = [Entry(str(i), f"{i:04}.png", False, image.stat().st_size, "1")
                   for i in range(1, 804)]
        bridge = Mock()
        bridge.supports_paging = True
        bridge.supports_progress = False

        def page(folder, cursor, limit, filters, cancel, progress=None):
            after = cursor or 0
            end = min(after + limit, len(entries))
            return Page(entries[after:end], end, end == len(entries))

        bridge.page.side_effect = page
        bridge.copy.side_effect = lambda e, dest, cancel=None: shutil.copyfile(image, dest / e.name)
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        app = App()
        self.addCleanup(app.destroy)
        app.mtp_source, app.mtp_folder = source, "phone"
        app.folder.set("ADB: Phone")
        app.filter_screen()
        self.assertEqual(app.fields["start_index"].get(), "1")
        app.fields["start_index"].set("300")
        with patch("app.messagebox.askokcancel", return_value=True):
            app.start_scan()
        self.wait(app, lambda: app.screen == "review" and app.prefetch is not None
                  and app.prefetch.result is not None)
        self.assertEqual(len(app.review.photos), 500)
        self.assertEqual(app.review.photos[0].name, "0300.png")
        self.assertEqual(app.review.photos[-1].name, "0799.png")
        self.assertIn("300 a 799", app.batch_description())
        self.assertEqual(len(app.batch_files), 500)
        self.assertEqual(app.enumeration_state["start_skipped"], 299)
        self.assertEqual(bridge.copy.call_count, 504)
        self.assertEqual([call.args[2] for call in bridge.page.call_args_list], [299, 500, 500])
        for _ in range(500):
            app.review.decide(False)
        app.summary_screen(app.review)
        app.start_scan(True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos],
                         ["0800.png", "0801.png", "0802.png", "0803.png"])
        self.assertIn("800 a 803 de 803", app.batch_description())
        self.assertEqual(bridge.copy.call_count, 504)
        self.assertEqual(bridge.page.call_count, 3)
        bridge.delete.assert_not_called()
        self.addCleanup(app.review_source.cache.cleanup)

    def test_local_start_checkpoint_and_cursor_resume_after_removing_previous_files(self):
        root = self.photos(8)
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(root))
        app.filter_screen()
        app.fields["batch_size"].set("2")
        app.fields["start_index"].set("3")
        app.start_scan()
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0002.png", "0003.png"])
        self.assertIn("3 a 4", app.batch_description())
        for _ in range(2):
            app.review.decide(False)
        app.summary_screen(app.review)
        save = self.root / "start.json"
        with patch("app.filedialog.asksaveasfilename", return_value=str(save)), \
                patch("app.messagebox.showinfo"):
            app.save_progress()
        state = checkpoint.load(save)
        self.assertEqual(state["start_index"], 3)
        self.assertEqual(state["enumeration_state"]["start_skipped"], 2)
        app.folder_screen()
        # Prior removals do not shift a saved keyset cursor.
        for index in range(4):
            (root / f"{index:04}.png").unlink()
        with patch("app.filedialog.askopenfilename", return_value=str(save)):
            app.restore_progress()
        app.start_scan(True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0004.png", "0005.png"])
        self.assertIn("5 a 6", app.batch_description())
        self.assertEqual(app.review.saved, 2)

    def test_start_beyond_end_reports_actual_total_without_review(self):
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(self.photos(3)))
        app.filter_screen()
        app.fields["start_index"].set("300")
        with patch("app.messagebox.showinfo") as info:
            app.start_scan()
            self.wait(app, lambda: app.screen == "summary")
        self.assertIn("3 candidatas disponibles", info.call_args.args[1])
        self.assertIn("de 3 detectadas", app.batch_description())
        self.assertFalse(app.has_next_batch())
        self.assertEqual(app.review.photos, [])

    def test_start_rejects_non_positive_or_fractional_input(self):
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(self.photos(1)))
        app.filter_screen()
        for text in ("0", "-1", "1.5", "", "hola"):
            app.fields["start_index"].set(text)
            with self.subTest(text=text), patch("app.messagebox.showerror") as error:
                app.start_scan()
                error.assert_called_once()
                self.assertEqual(app.screen, "filters")

    def test_skip_is_bounded_and_recurses_without_analyzing_files(self):
        root = self.photos(3)
        child = root / "Sent"
        child.mkdir()
        for index in range(3):
            Image.new("RGB", (10, 10)).save(child / f"{index}.png")
        enumerator = Enumerator(LocalPager(), root, Filters(), True)
        self.assertEqual(enumerator.skip(4, threading.Event()), [])
        photos, errors = enumerator.take(2, threading.Event())
        self.assertEqual(errors, [])
        self.assertEqual([entry.name for entry in photos], ["1.png", "2.png"])
        self.assertEqual(enumerator.state["start_skipped"], 4)

    def test_large_skip_uses_pages_of_at_most_500(self):
        bridge = Mock()
        bridge.supports_paging = True

        def page(folder, cursor, limit, filters, cancel, progress=None):
            after = cursor or 0
            return Page([Entry(str(i), f"{i}.png", False, 10)
                         for i in range(after, after + limit)],
                        after + limit, False)

        bridge.page.side_effect = page
        enumerator = Enumerator(bridge, "phone", Filters(), False)
        self.assertEqual(enumerator.skip(1199, threading.Event()), [])
        photos, errors = enumerator.take(500, threading.Event())
        self.assertEqual(errors, [])
        self.assertEqual(photos[0].name, "1199.png")
        self.assertEqual([call.args[2] for call in bridge.page.call_args_list],
                         [500, 500, 199, 500])
        bridge.copy.assert_not_called()

    def test_skip_counts_format_and_weight_candidates_not_all_entries(self):
        for name, data in (("0.txt", b"xxx"), ("1.png", b"x"),
                           (".trashed-0.png", b"xxx"), ("2.png", b"xx"), ("3.png", b"xxx")):
            (self.root / name).write_bytes(data)
        enumerator = Enumerator(LocalPager(), self.root, Filters(min_bytes=2), False)
        self.assertEqual(enumerator.skip(2, threading.Event()), [])
        photos, errors = enumerator.take(1, threading.Event())
        self.assertEqual(errors, [])
        self.assertEqual([entry.name for entry in photos], ["3.png"])

    def test_local_paging_includes_all_prefixes_and_prefixed_subfolders(self):
        folder = self.root / ".trashed-123-folder"
        folder.mkdir()
        expected = {".trashed-1.png", ".TRASHED-2.png", ".hidden.png",
                    "ignored.png", "normal.png"}
        for name in expected:
            Image.new("RGB", (10, 10)).save(folder / name)
        state, found = None, []
        while True:
            enumerator = Enumerator(LocalPager(), self.root, Filters(), True, state)
            batch, errors = enumerator.take(2, threading.Event())
            self.assertEqual(errors, [])
            found.extend(Path(entry.id) for entry in batch)
            state = enumerator.state
            if not state["folders"]:
                break
        self.assertEqual({path.name for path in found}, expected)
        photos, errors = scan(folder, Filters(ratio=1), paths=found)
        self.assertEqual(errors, [])
        self.assertEqual({photo.name for photo in photos}, expected)

    def test_cancelling_initial_skip_does_not_download_or_commit_cursor(self):
        bridge = Mock()
        bridge.supports_paging = True
        original = {"folders": [{"id": "phone", "cursor": None}], "seen": ["phone"]}
        stop = threading.Event()

        def page(*args):
            stop.set()
            raise InterruptedError("Cancelled skip")

        bridge.page.side_effect = page
        enumerator = Enumerator(bridge, "phone", Filters(), False, original)
        self.assertEqual(enumerator.skip(299, stop), [])
        self.assertIsNone(original["folders"][0]["cursor"])
        self.assertNotIn("start_skipped", original)
        self.assertEqual(enumerator.stats.phase, "enumeration_cancelled")
        bridge.copy.assert_not_called()

    def test_real_streaming_progress_and_cancel_before_process_exits(self):
        real_popen = subprocess.Popen
        stop, reported, finished = threading.Event(), threading.Event(), threading.Event()
        children, states, errors = [], [], []

        def spawn(*args, **kwargs):
            child = real_popen([sys.executable, "-u", "-c",
                               "import sys,time; sys.stdout.write('d\\0DCIM\\00\\0-\\0'); "
                               "sys.stdout.flush(); time.sleep(30)"], **kwargs)
            children.append(child)
            return child

        def progress(data, seconds):
            states.append((data, seconds))
            reported.set()

        def work():
            try:
                AdbBridge("fake-adb").run("shell", "simulated", cancel=stop, progress=progress)
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()

        with patch("adb.subprocess.Popen", side_effect=spawn):
            worker = threading.Thread(target=work)
            worker.start()
            try:
                self.assertTrue(reported.wait(3))
                self.assertIn(b"DCIM", states[0][0])
                self.assertIsNone(children[0].poll())
                start = time.monotonic()
                stop.set()
                self.assertTrue(finished.wait(1))
                self.assertLess(time.monotonic() - start, 1)
                self.assertIsNotNone(children[0].poll())
            finally:
                stop.set()
                worker.join(3)
        self.assertIsInstance(errors[0], InterruptedError)

    def test_cancel_next_remote_batch_keeps_completed_progress_and_snapshot(self):
        root = self.photos(5)
        entries = [Entry(str(p), p.name, False, p.stat().st_size, "1")
                   for p in sorted(root.iterdir())]
        entered, exited = threading.Event(), threading.Event()
        bridge = Mock()
        bridge.list.return_value = entries

        def copy(entry, destination, cancel=None):
            if entry.name == "0002.png":
                entered.set()
                cancel.wait(3)
                exited.set()
                raise InterruptedError()
            shutil.copyfile(entry.id, destination / entry.name)

        bridge.copy.side_effect = copy
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        app = App()
        self.addCleanup(app.destroy)
        app.mtp_source = source
        app.mtp_folder = "phone"
        app.folder.set("ADB: Phone")
        app.filter_screen()
        app.fields["batch_size"].set("2")
        with patch("app.messagebox.askokcancel", return_value=True):
            app.start_scan()
        self.wait(app, lambda: app.screen == "review")
        app.review.decide(False)
        app.review.decide(False)
        app.summary_screen(app.review)
        first_source = app.review_source
        frozen = app.batch_files
        app.start_scan(True)
        self.assertTrue(entered.wait(2))
        start = time.monotonic()
        app.cancel_scan()
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertEqual(app.screen, "summary")
        self.assertEqual(app.batch_offset, 0)
        self.assertEqual(app.review.saved, 2)
        self.assertIs(app.batch_files, frozen)
        self.assertIs(app.review_source, first_source)
        self.assertTrue(exited.wait(1))
        # Retrying uses the same uncommitted cursor. Allow the next transfer.
        bridge.copy.side_effect = lambda e, dest, cancel=None: shutil.copyfile(
            e.id, dest / e.name)
        app.start_scan(True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0002.png", "0003.png"])
        self.assertEqual(bridge.list.call_count, 1)
        bridge.delete.assert_not_called()
        self.addCleanup(app.review_source.cache.cleanup)
        self.addCleanup(first_source.cache.cleanup)

    def test_quarantine_and_counts_are_shared_by_consecutive_batches(self):
        root = self.photos(4)
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(root))
        app.filter_screen()
        app.fields["batch_size"].set("2")
        app.start_scan()
        self.wait(app, lambda: app.screen == "review")
        app.review.decide(True)
        app.review.decide(False)
        app.review.finish(True)
        destination = app.review.quarantine.destination
        self.assertFalse((root / "0000.png").exists())
        app.summary_screen(app.review)
        app.start_scan(True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["0002.png", "0003.png"])
        app.review.decide(True)
        app.review.decide(False)
        app.review.finish(True)
        self.assertEqual(app.review.deleted, 2)
        self.assertEqual(app.review.saved, 2)
        self.assertEqual(app.review.quarantine.destination, destination)
        self.assertEqual(sorted(p.name for p in destination.iterdir()), ["0000.png", "0002.png"])

    def test_adb_uses_300_second_timeout(self):
        bridge = AdbBridge("fake-adb")
        with patch("adb.subprocess.Popen") as popen, patch("adb.communicate") as communicate:
            popen.return_value.returncode = 0
            communicate.return_value = ("", "")
            bridge.run("devices")
            self.assertEqual(communicate.call_args.kwargs["timeout"], 300)

    def test_remote_checkpoint_roundtrip_and_invalid_batch(self):
        from adb import identifier
        files = (Entry(identifier("serial", "/sdcard/á\n.png"), "á\n.png", False, 123, "1"),)
        path = self.root / "remote.json"
        checkpoint.save(path, files=files, remaining=files, remote=True, filters=Filters(ratio=1),
                        batch_size=500, offset=0, mode="ADB",
                        folder=identifier("serial", "/sdcard"), saved=3, rescued=1, deleted=5)
        state = checkpoint.load(path)
        self.assertEqual(state["files"], files)
        self.assertEqual(state["remaining"], files)
        self.assertEqual(state["filters"], Filters(ratio=1))
        path.write_text(path.read_text(encoding="utf-8").replace('"batch_size": 500', '"batch_size": 0'),
                        encoding="utf-8")
        with self.assertRaises(ValueError):
            checkpoint.load(path)


if __name__ == "__main__":
    unittest.main()
