"""Contain/upscale geometry and truly bounded enumeration, without a phone."""
from copy import deepcopy
import gc
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from adb import AdbBridge, AdbSource, identifier
from app import App
from core import Filters, Review, scan
from mtp import Entry, Page, ShellBridge
from paging import Enumerator, LocalPager


class ViewerPagingTests(unittest.TestCase):
    def setUp(self):
        gc.disable()
        self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def wait(self, app, predicate):
        ready = tk.BooleanVar(app, False)
        deadline = time.monotonic() + 5

        def check():
            if predicate() or time.monotonic() > deadline:
                ready.set(True)
            else:
                app.after(15, check)
        app.after(15, check)
        app.wait_variable(ready)
        self.assertTrue(predicate())

    def test_contain_upscales_small_images_preserves_corners_and_exif(self):
        for name, dimensions, box, expected in (
                ("small.png", (20, 10), (600, 400), (600, 300)),
                ("tall.png", (10, 40), (600, 400), (100, 400)),
                ("wide.png", (400, 10), (600, 400), (600, 15)),
                ("large.png", (1200, 800), (300, 100), (150, 100))):
            image = Image.new("RGB", dimensions, "white")
            image.putpixel((0, 0), (255, 0, 0))
            image.putpixel((dimensions[0] - 1, dimensions[1] - 1), (0, 0, 255))
            path = self.root / name
            image.save(path)
            fitted = App.decode(path, box)
            self.assertEqual(fitted.size, expected)
            self.assertLessEqual(fitted.width, box[0])
            self.assertLessEqual(fitted.height, box[1])
            if name == "small.png":
                self.assertGreater(fitted.getpixel((0, 0))[0], 240)
                self.assertGreater(fitted.getpixel((599, 299))[2], 240)
        exif = Image.Exif()
        exif[274] = 6
        rotated = self.root / "rotated.jpg"
        Image.new("RGB", (80, 40)).save(rotated, exif=exif)
        self.assertEqual(App.decode(rotated, (600, 400)).size, (200, 400))

    def test_sidebar_and_preview_fit_actual_viewport_after_resize(self):
        for i in range(7):
            Image.new("RGB", (20, 20), "blue").save(self.root / f"{i}.png")
        photos, _ = scan(self.root, Filters())
        app = App()
        self.addCleanup(app.destroy)
        app.review = Review(photos, move_photo=lambda *args, **kwargs: None)
        for _ in range(5):
            app.review.decide(True)
        app.review_screen()
        for dimensions in ("1120x880", "880x760", "1350x950", "900x800"):
            app.geometry(dimensions)
            self.wait(app, lambda: app.preview_timer is None and app.preview_image is not None
                      and app.preview_image.width() <= app.viewport.winfo_width()
                      and app.preview_image.height() <= app.viewport.winfo_height()
                      and app.preview_image.height() > 250)
            self.assertGreater(app.viewport.winfo_height(), 300)
            self.assertEqual(app.preview_image.width(), app.preview_image.height())
            sidebar = app.emergency.master
            self.assertGreaterEqual(sidebar.winfo_rootx(),
                                    app.viewport.winfo_rootx() + app.viewport.winfo_width())
            cells = app.emergency.winfo_children()
            self.assertEqual(len(cells), 5)
            self.assertEqual(sorted(c.winfo_rooty() for c in cells),
                             [c.winfo_rooty() for c in cells])
            self.assertTrue(all(c.winfo_children()[-1].winfo_ismapped() for c in cells))
            last = cells[-1].winfo_children()[-1]
            self.assertLessEqual(last.winfo_rooty() + last.winfo_height(),
                                 app.winfo_rooty() + app.winfo_height())

    def test_local_cursor_survives_removing_entire_first_500(self):
        for i in range(503):
            (self.root / f"{i:04}.jpg").write_bytes(b"image")
        enumerator = Enumerator(LocalPager(), self.root, Filters(), False)
        first, errors = enumerator.take(500, threading.Event())
        self.assertEqual((len(first), errors), (500, []))
        self.assertTrue(enumerator.state["folders"])
        committed = json.loads(json.dumps(enumerator.state))
        for entry in first:
            Path(entry.id).unlink()
        later = Enumerator(LocalPager(), self.root, Filters(), False, committed)
        second, errors = later.take(500, threading.Event())
        self.assertEqual([e.name for e in second], ["0500.jpg", "0501.jpg", "0502.jpg"])
        self.assertEqual(errors, [])
        self.assertFalse(later.state["folders"])

    def test_portrait_review_uses_height_and_keeps_cards_and_actions_visible(self):
        for i in range(7):
            Image.new("RGB", (1200, 1600), "blue").save(self.root / f"vertical-{i}.png")
        photos, _ = scan(self.root, Filters())
        app = App()
        self.addCleanup(app.destroy)
        app.review = Review(photos)
        for _ in range(5):
            app.review.decide(True)
        app.review_screen()
        for dimensions in ("880x760", "1120x880", "900x800"):
            with self.subTest(dimensions=dimensions):
                app.geometry(dimensions)
                self.wait(app, lambda: app.preview_timer is None and app.preview_image is not None
                          and app.preview_image.height() >= app.viewport.winfo_height() - 10)
                self.assertGreater(app.viewport.winfo_height(), 490)
                self.assertAlmostEqual(app.preview_image.width() / app.preview_image.height(),
                                       1200 / 1600, delta=0.005)
                self.assertFalse(app.rescue_scrollbar.winfo_ismapped())
                for cell in app.emergency.winfo_children():
                    self.assertGreaterEqual(cell.winfo_rooty(), app.rescue_canvas.winfo_rooty())
                    self.assertLessEqual(cell.winfo_rooty() + cell.winfo_height(),
                                         app.rescue_canvas.winfo_rooty() + app.rescue_canvas.winfo_height())
                for button in (app.keep_button, app.delete_button,
                               app.pause_button, app.finish_button):
                    self.assertTrue(button.winfo_ismapped())
                    self.assertGreaterEqual(button.winfo_rootx(), app.winfo_rootx())
                    self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                         app.winfo_rootx() + app.winfo_width())
                    self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                         app.winfo_rooty() + app.winfo_height())
                    self.assertEqual(button.winfo_height(), button.winfo_reqheight())

    def test_rescue_column_scrolls_when_height_is_insufficient(self):
        for i in range(7):
            Image.new("RGB", (20, 20)).save(self.root / f"{i}.png")
        photos, _ = scan(self.root, Filters())
        app = App()
        self.addCleanup(app.destroy)
        app.review = Review(photos)
        for _ in range(5):
            app.review.decide(True)
        app.review_screen()
        # Simulate a short available area (or larger fonts) independently of
        # the window manager's minimum-size constraints.
        sidebar = app.rescue_canvas.master
        sidebar.grid_configure(sticky="nw")
        sidebar.configure(height=180)
        self.wait(app, lambda: app.rescue_scrollbar.winfo_ismapped())
        app.rescue_canvas.yview_moveto(1)
        app.update_idletasks()
        last = app.emergency.winfo_children()[-1].winfo_children()[-1]
        self.assertLessEqual(last.winfo_rooty() + last.winfo_height(),
                             app.rescue_canvas.winfo_rooty() + app.rescue_canvas.winfo_height())
        self.assertGreaterEqual(last.winfo_rooty(), app.rescue_canvas.winfo_rooty())
        last.invoke()
        self.assertEqual(app.review.rescued, 1)


    def test_paging_recursion_resumes_queued_subfolders_without_dropping_siblings(self):
        child = self.root / "a-child"
        child.mkdir()
        for folder, names in ((self.root, ["1.jpg", "2.jpg", "3.jpg"]),
                              (child, ["4.jpg", "5.jpg"])):
            for name in names:
                (folder / name).write_bytes(b"image")
        state, names = None, []
        for _ in range(4):
            enumerator = Enumerator(LocalPager(), self.root, Filters(), True, state)
            batch, _ = enumerator.take(2, threading.Event())
            names.extend(e.name for e in batch)
            state = enumerator.state
            if not state["folders"]:
                break
        self.assertEqual(sorted(names), ["1.jpg", "2.jpg", "3.jpg", "4.jpg", "5.jpg"])
        self.assertEqual(len(names), len(set(names)))

    def test_transactional_cursor_is_not_changed_by_cancelled_next_page(self):
        bridge = Mock()
        bridge.supports_paging = True
        initial = {"folders": [{"id": "phone", "cursor": {"name": "last.jpg"}}], "seen": ["phone"]}
        original = deepcopy(initial)
        stop = threading.Event()

        def cancel(*args):
            stop.set()
            raise InterruptedError()
        bridge.page.side_effect = cancel
        enumerator = Enumerator(bridge, "phone", Filters(), False, initial)
        files, errors = enumerator.take(500, stop)
        self.assertEqual((files, errors), ((), []))
        self.assertEqual(initial, original)
        self.assertEqual(enumerator.stats.phase, "enumeration_cancelled")

    def test_gui_prefetches_one_page_during_review_and_reuses_ready_result(self):
        image = self.root / "image.png"
        Image.new("RGB", (20, 20)).save(image)
        entries = [Entry(f"phone/{i}", f"{i}.png", False, image.stat().st_size, "1")
                   for i in range(501)]
        bridge = Mock()
        bridge.supports_paging = True
        bridge.page.side_effect = [Page(entries[:500], {"name": "499"}, False),
                                   Page(entries[500:], None, True)]
        bridge.copy.side_effect = lambda e, dest, cancel=None: shutil.copyfile(image, dest / e.name)
        source = AdbSource(bridge)
        self.addCleanup(source.cache.cleanup)
        app = App()
        self.addCleanup(app.destroy)
        app.mtp_source, app.mtp_folder = source, "phone"
        app.folder.set("ADB: Phone")
        app.filter_screen()
        with patch("app.messagebox.askokcancel", return_value=True):
            app.start_scan()
        self.wait(app, lambda: app.screen == "review")
        self.wait(app, lambda: app.prefetch is not None and app.prefetch.result is not None)
        self.assertEqual(bridge.page.call_count, 2)
        bridge.list.assert_not_called()
        self.assertEqual(len(app.review.photos), 500)
        self.assertEqual(bridge.copy.call_count, 501)
        self.assertIn("listo", app.prefetch_label.cget("text"))
        # Speculative enumeration must not change the committed checkpoint.
        self.assertEqual(len(app.batch_files), 500)
        self.assertIn("Total por determinar", app.batch_description())
        for _ in range(500):
            app.review.decide(False)
        app.summary_screen(app.review)
        app.start_scan(True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual(bridge.page.call_count, 2)
        self.assertEqual(bridge.copy.call_count, 501)
        self.assertEqual(app.review.saved, 500)
        self.assertEqual([p.name for p in app.review.photos], ["500.png"])
        self.assertIn("501 a 501 de 501", app.batch_description())
        self.assertFalse(app.has_next_batch())
        self.addCleanup(app.review_source.cache.cleanup)

    def test_mtp_paging_passes_seen_ids_not_shifting_row_offset(self):
        bridge = ShellBridge()
        with patch.object(bridge, "call", return_value={
                "entries": [], "seen": ["old-id"], "done": True}) as call:
            result = bridge.page("folder", {"seen": ["old-id"]}, 500, Filters(),
                                 threading.Event())
        self.assertTrue(result.done)
        self.assertEqual(call.call_args.kwargs["seen"], ["old-id"])
        self.assertEqual(call.call_args.kwargs["limit"], 500)
        self.assertNotIn("offset", call.call_args.kwargs)

    def test_cancel_ready_prefetch_keeps_cursor_and_can_retry(self):
        for i in range(5):
            Image.new("RGB", (10, 10)).save(self.root / f"{i}.png")
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(self.root))
        app.filter_screen()
        app.fields["batch_size"].set("2")
        app.start_scan()
        self.wait(app, lambda: app.screen == "review" and app.prefetch is not None
                  and app.prefetch.result is not None)
        committed = deepcopy(app.enumeration_state)
        app.cancel_prefetch()
        self.assertEqual(app.enumeration_state, committed)
        self.assertEqual(len(app.batch_files), 2)
        self.assertEqual(app.batch_offset, 0)
        app.prepare_next_batch()
        self.wait(app, lambda: app.prefetch.result is not None)
        for _ in range(2):
            app.review.decide(False)
        app.summary_screen(app.review)
        app.start_scan(True)
        self.wait(app, lambda: app.screen == "review")
        self.assertEqual([p.name for p in app.review.photos], ["2.png", "3.png"])
        self.assertEqual(app.review.saved, 2)

    def test_exact_batch_boundary_confirms_end_without_replacing_completed_review(self):
        for i in range(2):
            Image.new("RGB", (10, 10)).save(self.root / f"{i}.png")
        app = App()
        self.addCleanup(app.destroy)
        app.folder.set(str(self.root))
        app.filter_screen()
        app.fields["batch_size"].set("2")
        app.start_scan()
        self.wait(app, lambda: app.screen == "review")
        app.review.decide(False)
        app.review.decide(False)
        completed = app.review.photos
        app.summary_screen(app.review)
        self.assertTrue(app.has_next_batch())
        with patch("app.messagebox.showinfo") as notice:
            app.start_scan(True)
            self.wait(app, lambda: app.screen == "summary")
        self.assertEqual(notice.call_args.args[0], "Fin de la carpeta")
        self.assertIs(app.review.photos, completed)
        self.assertEqual(app.batch_offset, 0)
        self.assertEqual(app.review.saved, 2)
        self.assertFalse(app.has_next_batch())

    def test_real_adb_shell_script_stops_at_500_and_resumes_by_name(self):
        bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if not bash.exists():
            self.skipTest("Requires Git Bash to exercise the Android-compatible shell script")
        folder = self.root / "photos"
        folder.mkdir()
        for i in range(503):
            (folder / f"{i:04}.JPG").write_bytes(b"x")
        stat_log = self.root / "stats.log"
        bridge = AdbBridge()

        def shell(serial, script, cancel=None, progress=None):
            script = script.replace("cd /phone ||", f"cd {shlex.quote(folder.as_posix())} ||")
            # Real shell iteration with a cheap stat substitute. Its log proves
            # that no metadata for file 501 is read while building batch 1.
            script = ("stat() { printf '%s\\n' \"$4\" >> "
                      + shlex.quote(stat_log.as_posix()) + "; printf '1 1\\n'; }; " + script)
            result = subprocess.run([str(bash), "-c", script], capture_output=True, encoding="utf-8",
                                    timeout=45)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout
        with patch.object(bridge, "shell", side_effect=shell):
            first = bridge.page(identifier("serial", "/phone"), None, 500, Filters(), threading.Event())
            self.assertEqual(len(first.entries), 500)
            self.assertFalse(first.done)
            self.assertEqual(len(stat_log.read_text().splitlines()), 500)
            for e in first.entries:
                (folder / e.name).unlink()
            second = bridge.page(identifier("serial", "/phone"), first.cursor, 500,
                                 Filters(), threading.Event())
            self.assertEqual([e.name for e in second.entries], ["0500.JPG", "0501.JPG", "0502.JPG"])
            self.assertTrue(second.done)
            self.assertEqual(len(stat_log.read_text().splitlines()), 503)
            folder = self.root / "hidden-and-quotes"
            folder.mkdir()
            expected = {".a.jpg", ".z.jpg", "..a.jpg", "A.jpg", "quote ' $; á.JpG",
                        ".trashed-123-image.jpg", ".TRASHED-456-image.JPG", "ignored-image.jpg"}
            for name in expected:
                (folder / name).write_bytes(b"x")
            cursor, found = None, []
            for _ in range(5):
                page = bridge.page(identifier("serial", "/phone"), cursor, 2,
                                   Filters(), threading.Event())
                found.extend(e.name for e in page.entries)
                for e in page.entries:
                    (folder / e.name).unlink()
                cursor = page.cursor
                if page.done:
                    break
            self.assertEqual(set(found), expected)
            self.assertEqual(len(found), len(expected))


if __name__ == "__main__":
    unittest.main()
