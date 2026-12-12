"""GUI smoke test with temporary images and a simulated trash backend."""
import tempfile
import gc
import unittest
import threading
import time
import tkinter as tk
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import App
from core import Review, scan, Filters
from mtp import Entry
from theme import RATIOS
from adb import AdbSource
from test_mtp import FakeBridge


class AppTests(unittest.TestCase):
    def wait_for(self, app, predicate):
        done = tk.BooleanVar(app, False)
        deadline = time.monotonic() + 3
        def check():
            if predicate() or time.monotonic() >= deadline:
                done.set(True)
            else:
                app.after(10, check)
        app.after(10, check)
        app.wait_variable(done)
        self.assertTrue(predicate(), "La operación no terminó dentro del límite")

    def assert_visible(self, app, widget):
        self.assertTrue(widget.winfo_ismapped())
        self.assertGreaterEqual(widget.winfo_rootx(), app.winfo_rootx())
        self.assertGreaterEqual(widget.winfo_rooty(), app.winfo_rooty())
        self.assertLessEqual(widget.winfo_rootx() + widget.winfo_width(),
                             app.winfo_rootx() + app.winfo_width())
        self.assertLessEqual(widget.winfo_rooty() + widget.winfo_height(),
                             app.winfo_rooty() + app.winfo_height())

    def setUp(self):
        # Repeated Tk roots plus worker allocations can otherwise collect a
        # destroyed Tcl interpreter on a worker thread. Collect on the UI thread.
        gc.disable()
        self.addCleanup(gc.enable)
        self.addCleanup(gc.collect)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = patch("quarantine.desktop_folder", return_value=Path(temporary.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch.object(App, "decode", side_effect=lambda path, size: Image.new("RGBA", (10, 10)))
    def test_mtp_filters_counter_rescue_and_direct_delete_warning(self, _decode):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for i in range(7):
                Image.new("RGB", (40, 40)).save(root / f"{i}.png")
            photos, _ = scan(root, Filters())
            photos = [replace(p, remote=Entry(f"phone/{i}", f"remote-{i}.png",
                                             False, p.size, "date"))
                      for i, p in enumerate(photos)]
            app = App()
            try:
                app.mtp_folder = "phone/folder"
                app.folder.set("MTP: Teléfono / WhatsApp Images")
                app.filter_screen()
                self.assertEqual(app.screen, "filters")
                app.fields["ratio"].set("1:1")
                self.assertTrue(all(app.parse_filters().matches(p) for p in photos))
                # Declining the irreversible-delete notice must not start scanning.
                with patch("app.messagebox.askokcancel", return_value=False) as notice:
                    app.start_scan()
                    self.assertEqual(app.screen, "filters")
                    self.assertIn("Papelera_PhotoTinder", notice.call_args.args[1])
                deleted = []
                app.review = Review(photos, move_photo=lambda p, folder: deleted.append(p.remote))
                for _ in range(6):
                    app.review.decide(True)
                app.review_screen()
                self.assertEqual(len(deleted), 1)
                self.assertEqual(app.counter.cget("text"), "7 de 7")
                self.assertEqual(len(app.emergency.winfo_children()), 5)
                self.assertIn("En cuarentena", app.totals.cget("text"))
                self.assertIn("remote-6.png", app.filename.cget("text"))
                app.rescue(app.review.pending[0])
                self.assertEqual(len(app.emergency.winfo_children()), 4)
                app.review.finish(False)
                app.summary_screen(app.review)
                self.assertEqual(len(deleted), 1)
            finally:
                app.destroy()

    def test_folder_filters_review_and_summary(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            for i in range(7):
                Image.new("RGB", (80, 40), "blue").save(path / f"{i}.png")
            app = App()
            try:
                app.update()
                app.folder.set(folder)
                app.filter_screen()
                self.assertEqual(app.parse_filters(), Filters())
                app.fields["ratio"].set("2:1")
                self.assertEqual(app.parse_filters().ratio, 2)
                photos, errors = scan(path, app.parse_filters())
                self.assertEqual(len(photos), 7)
                self.assertEqual(errors, [])
                trashed = []
                app.review = Review(photos, move_photo=lambda p, folder: trashed.append(p))
                for _ in range(6):
                    app.review.decide(True)
                app.review_screen()
                app.geometry("880x760")
                app.after(450, app.quit)
                app.mainloop()
                for button in (app.keep_button, app.delete_button, app.finish_button):
                    self.assert_visible(app, button)
                for cell in app.emergency.winfo_children():
                    self.assert_visible(app, cell.winfo_children()[-1])
                self.assertEqual(len(app.emergency.winfo_children()), 5)
                self.assertEqual(len(trashed), 1)
                self.assertEqual(app.counter.cget("text"), "7 de 7")
                app.rescue(app.review.pending[0])
                self.assertEqual(app.review.rescued, 1)
                app.review.finish(False)
                app.summary_screen(app.review)
                app.update()
                self.assertEqual(app.screen, "summary")
            finally:
                app.destroy()

    def test_ratio_presets_custom_values_and_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            app = App()
            try:
                app.folder.set(folder)
                app.filter_screen()
                self.assertEqual(tuple(app.ratio_combo.cget("values")), RATIOS)
                for value in RATIOS:
                    app.ratio_combo.set(value)
                    expected = None if value == "Cualquiera" else (
                        float(value.split(":")[0]) / float(value.split(":")[1]))
                    self.assertEqual(app.parse_filters().ratio, expected)
                for value, expected in (("", None), ("1,5", 1.5), ("5:4", 1.25)):
                    app.ratio_combo.set(value)
                    self.assertEqual(app.parse_filters().ratio, expected)
                for value in ("oops", "1:0", "0", "-1", "nan", "inf", "1:2:3", "1e308:1e-308"):
                    app.ratio_combo.set(value)
                    with self.subTest(value=value), self.assertRaises((ValueError, ZeroDivisionError)):
                        app.parse_filters()
            finally:
                app.destroy()

    def test_rounded_theme_keeps_native_focus_and_disabled_button_states(self):
        from tkinter import ttk
        app = App()
        try:
            style = ttk.Style(app)
            self.assertIn("Rounded.button", str(style.layout("TButton")))
            self.assertIn("Rounded.Entry.field", str(style.layout("TEntry")))
            button = ttk.Button(app.body, text="Prueba")
            button.pack()
            self.assertLess(button.winfo_reqheight(), 60)
            self.assertLess(ttk.Entry(app.body).winfo_reqheight(), 50)
            self.assertLess(ttk.Combobox(app.body).winfo_reqheight(), 50)
            button.state(["disabled"])
            self.assertTrue(button.instate(["disabled"]))
            button.state(["!disabled", "focus"])
            self.assertTrue(button.instate(["focus"]))
        finally:
            app.destroy()

    def test_cancel_returns_immediately_preserves_filters_and_ignores_old_run(self):
        with tempfile.TemporaryDirectory() as folder:
            bridge = FakeBridge(Path(folder))
            original = bridge.list
            entered, release, old_exited = threading.Event(), threading.Event(), threading.Event()
            calls = []
            def listing(identifier, cancel=None):
                calls.append(cancel)
                if len(calls) == 1:
                    entered.set()
                    # Simulate a delayed decoder/transport ignoring cancellation.
                    release.wait(3)
                    old_exited.set()
                return original(identifier, cancel=cancel)
            bridge.list = listing
            app = App()
            source = AdbSource(bridge)
            try:
                self.assertFalse(app.recursive.get())
                app.mtp_source = source
                app.mtp_folder = "folder"
                app.folder.set("ADB: Teléfono / Fotos")
                app.device_mode = "ADB"
                app.filter_screen()
                app.fields["ratio"].set("1:1")
                app.fields["tolerance"].set("0")
                with patch("app.messagebox.askokcancel", return_value=True):
                    app.start_scan()
                    self.assertTrue(entered.wait(1))
                    first_stop = app.stop
                    start = time.monotonic()
                    app.cancel_scan()
                    self.assertLess(time.monotonic() - start, 0.5)
                    self.assertTrue(first_stop.is_set())
                    self.assertEqual(app.screen, "filters")
                    self.assertEqual(app.fields["ratio"].get(), "1:1")
                    self.assertEqual(app.fields["tolerance"].get(), "0")
                    self.assertIn("cancelado", app.filter_notice.cget("text"))
                    self.assertTrue(Path(source.cache.name).exists())
                    # A new device scan waits for the cancelled transport to
                    # release its slot rather than saturating ADB.
                    release.set()
                    app.start_scan()
                    self.assertIsNot(app.stop, first_stop)
                    self.assertFalse(app.stop.is_set())
                    self.wait_for(app, lambda: app.screen == "review")
                self.assertEqual(len(app.review.photos), 4)
                accepted_source = app.review_source
                release.set()
                self.wait_for(app, old_exited.is_set)
                app.after(200, app.quit)
                app.mainloop()
                self.assertEqual(app.screen, "review")
                self.assertIs(app.review_source, accepted_source)
                self.assertTrue(all(photo.path.exists() for photo in app.review.photos))
                self.assertEqual(bridge.deleted, [])
            finally:
                release.set()
                source.cache.cleanup()
                if app.review_source is not None:
                    app.review_source.cache.cleanup()
                app.destroy()


if __name__ == "__main__":
    unittest.main()
