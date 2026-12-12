import threading
import gc
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from app import App
from device_picker import DevicePicker
from mtp import Entry


class PickerTests(unittest.TestCase):
    def setUp(self):
        gc.disable()
        self.addCleanup(gc.enable)
        self.app = App()
        self.callback_errors = []
        self.app.report_callback_exception = lambda *error: self.callback_errors.append(error)
        self.addCleanup(self.cleanup_app)

    def cleanup_app(self):
        app, self.app = self.app, None
        app.destroy()
        del app
        gc.collect()  # Tcl objects must be collected on the UI thread.

    def tearDown(self):
        self.assertEqual(self.callback_errors, [], "Excepción en un callback de Tkinter")

    def wait_for(self, predicate):
        done = tk.BooleanVar(self.app, False)
        attempts = [0]

        def check():
            attempts[0] += 1
            if predicate() or attempts[0] >= 200:
                done.set(True)
            else:
                self.app.after(10, check)
        self.app.after(10, check)
        self.app.wait_variable(done)
        self.assertTrue(predicate(), "La carga no terminó dentro del límite de la prueba")

    def test_navigation_error_preserves_listing_history_refresh_and_choice(self):
        bridge = Mock()
        def listing(folder, cancel=None):
            if folder is None:
                return [Entry("phone", "Teléfono", True)]
            if folder == "phone":
                return [Entry("storage", "Almacenamiento interno", True)]
            if folder == "storage":
                return [Entry("bad", "Bloqueada", True), Entry("image", "Foto.png", False, 123)]
            raise OSError("COM 0x80004005 exact detail")
        bridge.list.side_effect = listing
        chosen = Mock()
        picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), "MTP", chosen)
        self.addCleanup(lambda: picker.close() if picker.winfo_exists() else None)
        self.wait_for(lambda: not picker.loading)
        self.assertEqual(str(picker.select.cget("state")), "disabled")
        picker.tree.selection_set("0")
        picker.enter()
        self.wait_for(lambda: not picker.loading)
        self.assertEqual(str(picker.select.cget("state")), "disabled")
        picker.tree.selection_set("0")
        picker.enter()
        self.wait_for(lambda: not picker.loading)
        self.assertEqual(str(picker.select.cget("state")), "normal")
        self.assertEqual(len(picker.tree.get_children()), 2)
        picker.tree.selection_set("1")  # File double-click must not navigate.
        picker.enter()
        self.assertFalse(picker.loading)
        picker.tree.selection_set("0")
        with self.assertLogs("device_picker", level="ERROR") as logs:
            picker.enter()
            self.wait_for(lambda: not picker.loading)
        self.assertIn("0x80004005", "\n".join(logs.output))
        self.assertEqual(picker.current[0], "storage")
        self.assertEqual(len(picker.history), 2)
        self.assertEqual(len(picker.tree.get_children()), 2)
        self.assertIn("Desbloquéalo", picker.status.cget("text"))
        self.assertEqual(str(picker.select.cget("state")), "disabled")
        picker.refresh_current()
        self.wait_for(lambda: not picker.loading)
        picker.choose()
        self.assertEqual(chosen.call_args.args[0], "storage")

    def test_slow_cancel_keeps_ui_alive_and_ignores_stale_result(self):
        released = threading.Event()
        def listing(folder, cancel=None):
            cancel.wait(2)
            released.set()
            return [Entry("late", "No debe aparecer", True)]
        bridge = SimpleNamespace(list=listing)
        picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), "ADB", Mock())
        self.addCleanup(lambda: picker.close() if picker.winfo_exists() else None)
        self.assertTrue(picker.loading)
        self.app.update()
        picker.cancel()
        self.wait_for(released.is_set)
        self.app.after(100, self.app.quit)
        self.app.mainloop()
        self.assertEqual(picker.tree.get_children(), ())
        self.assertEqual(picker.current[0], None)
        self.assertIn("cancelada", picker.status.cget("text"))

    def test_large_directory_is_sorted_and_rendered_in_batches(self):
        bridge = Mock()
        bridge.list.return_value = [
            Entry(str(i), f"Foto {i:04}.png", False, 123) for i in range(1200, 0, -1)]
        bridge.list.return_value.append(Entry("folder", "Z carpeta", True))
        picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), "ADB", Mock())
        self.addCleanup(lambda: picker.close() if picker.winfo_exists() else None)
        self.wait_for(lambda: not picker.loading)
        self.assertEqual(len(picker.tree.get_children()), 1201)
        self.assertEqual(picker.entries[0].name, "Z carpeta")
        self.assertEqual(picker.entries[1].name, "Foto 0001.png")

    def streaming_bridge(self):
        stopped = threading.Event()
        opened = []

        def browse(folder, cancel, entries):
            opened.append(folder)
            if folder is None:
                entries([Entry("images", "WhatsApp Images", True)])
            elif folder == "images":
                entries([Entry("sent", "Sent", True)])
                # File enumeration is deliberately never completed.
                cancel.wait(3)
                stopped.set()
                entries([Entry("late", "Resultado obsoleto.png", False, 10)])
            elif folder == "sent":
                entries([Entry("photo", "Enviada.png", False, 100)])

        return SimpleNamespace(supports_browse=True, browse=browse), stopped, opened

    def test_open_sent_during_loading_cancels_old_listing_all_remote_modes(self):
        for mode in ("ADB", "MTP"):
            with self.subTest(mode=mode):
                bridge, stopped, opened = self.streaming_bridge()
                picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), mode, Mock())
                try:
                    self.wait_for(lambda: not picker.loading)
                    picker.tree.selection_set("0")
                    picker.enter()
                    self.wait_for(lambda: picker.streaming and bool(picker.entries))
                    self.assertTrue(picker.loading)
                    self.assertEqual(picker.entries[0].name, "Sent")
                    picker.tree.selection_set("0")
                    picker.controls()
                    self.assertEqual(str(picker.select_marked.cget("state")), "normal")
                    self.assertEqual(picker.current[0], "images")  # One click did not open Sent.
                    picker.enter()
                    self.wait_for(lambda: not picker.loading)
                    self.assertTrue(stopped.is_set())
                    self.assertEqual(picker.current[0], "sent")
                    self.assertEqual([e.name for e in picker.entries], ["Enviada.png"])
                    self.assertEqual(opened, [None, "images", "sent"])
                    self.assertEqual(str(picker.select.cget("state")), "normal")
                finally:
                    picker.close()

    def test_choose_sent_without_opening_cancels_remaining_files(self):
        bridge, stopped, opened = self.streaming_bridge()
        chosen = Mock()
        picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), "ADB", chosen)
        self.wait_for(lambda: not picker.loading)
        picker.tree.selection_set("0")
        picker.enter()
        self.wait_for(lambda: picker.streaming and bool(picker.entries))
        picker.tree.selection_set("0")
        picker.choose_marked()
        self.wait_for(stopped.is_set)
        self.assertEqual(chosen.call_args.args[0], "sent")
        self.assertEqual(opened, [None, "images"])

    def test_cancel_stream_keeps_partial_folders_selectable(self):
        bridge, stopped, opened = self.streaming_bridge()
        picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), "ADB", Mock())
        self.addCleanup(lambda: picker.close() if picker.winfo_exists() else None)
        self.wait_for(lambda: not picker.loading)
        picker.tree.selection_set("0")
        picker.enter()
        self.wait_for(lambda: picker.streaming and bool(picker.entries))
        picker.cancel()
        self.wait_for(stopped.is_set)
        self.assertFalse(picker.loading)
        self.assertIn("parcial", picker.status.cget("text"))
        picker.tree.selection_set("0")
        picker.controls()
        self.assertEqual(str(picker.select_marked.cget("state")), "normal")
        self.assertEqual([e.name for e in picker.entries], ["Sent"])

    def test_progressive_batches_keep_selection_and_directories_above_files(self):
        resume, stopped = threading.Event(), threading.Event()

        def browse(folder, cancel, entries):
            entries([Entry("sent", "Sent", True), Entry("photo", "1.png", False, 10)])
            resume.wait(2)
            if not cancel.is_set():
                entries([Entry("album", "Album", True)] +
                        [Entry(str(i), f"{i}.png", False, 10) for i in range(2, 402)])
            stopped.set()

        bridge = SimpleNamespace(supports_browse=True, browse=browse)
        picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), "ADB", Mock())
        self.addCleanup(lambda: picker.close() if picker.winfo_exists() else None)
        self.wait_for(lambda: len(picker.tree.get_children()) == 2)
        self.assertTrue(picker.loading)
        picker.tree.selection_set("0")
        resume.set()
        self.wait_for(lambda: not picker.loading)
        self.assertTrue(stopped.is_set())
        self.assertEqual(picker.tree.selection(), ("0",))
        self.assertEqual([picker.entries[int(i)].name for i in picker.tree.get_children()[:2]],
                         ["Album", "Sent"])
        self.assertEqual(len(picker.tree.get_children()), 403)

    def test_selection_visible_at_minimum_and_medium_sizes_all_modes(self):
        for mode in ("Local", "MTP", "ADB"):
            bridge = Mock()
            bridge.list.return_value = []
            picker = DevicePicker(self.app, SimpleNamespace(bridge=bridge), mode, Mock())
            try:
                self.wait_for(lambda: not picker.loading)
                for size in ("650x440", "800x500", "880x600"):
                    picker.geometry(size)
                    picker.path.config(text="Carpeta muy larga / " * 30)
                    picker.status.config(text="Error con instrucciones detalladas. " * 20)
                    self.app.update()
                    button = picker.select
                    self.assertTrue(button.winfo_ismapped())
                    self.assertEqual(button.winfo_height(), button.winfo_reqheight())
                    self.assertGreaterEqual(button.winfo_rooty(), picker.winfo_rooty())
                    self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                         picker.winfo_rooty() + picker.winfo_height())
                    self.assertLessEqual(button.winfo_rootx() + button.winfo_width(),
                                         picker.winfo_rootx() + picker.winfo_width())
                    marked = picker.select_marked
                    self.assertTrue(marked.winfo_ismapped())
                    self.assertGreaterEqual(marked.winfo_rootx(), picker.winfo_rootx())
                    self.assertLessEqual(marked.winfo_rootx() + marked.winfo_width(),
                                         picker.winfo_rootx() + picker.winfo_width())
            finally:
                picker.close()

    def test_adb_uses_same_filters_and_direct_delete_notice(self):
        self.app.mtp_folder = '["serial", "/sdcard/DCIM"]'
        self.app.device_mode = "ADB"
        self.app.folder.set("ADB: Dispositivos / Pixel")
        self.app.filter_screen()
        self.assertEqual(self.app.screen, "filters")
        self.app.fields["ratio"].set("1:1")
        self.assertEqual(self.app.parse_filters().ratio, 1)
        from unittest.mock import patch
        with patch("app.messagebox.askokcancel", return_value=False) as notice:
            self.app.start_scan()
        self.assertIn("ADB", notice.call_args.args[0])
        self.assertEqual(self.app.screen, "filters")


if __name__ == "__main__":
    unittest.main()
