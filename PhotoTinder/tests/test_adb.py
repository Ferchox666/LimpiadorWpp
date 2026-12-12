"""ADB tests use mocked processes/transport; never execute adb or rm."""
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from adb import AdbBridge, AdbSource, identifier
from core import Filters, Review
from mtp import Entry, communicate


class AdbTests(unittest.TestCase):
    def setUp(self):
        self.bridge = AdbBridge()

    def test_detect_devices_and_preserve_serial(self):
        with patch.object(self.bridge, "run", return_value=
                          "List of devices attached\nabc device product:x model:Pixel_8\n"
                          "other unauthorized\n"):
            entries = self.bridge.list()
        self.assertEqual(json.loads(entries[0].id), ["abc", "/sdcard"])
        self.assertIn("unauthorized", self.bridge.notice)

    def test_unauthorized_and_offline_explained(self):
        for state in ("unauthorized", "offline"):
            with self.subTest(state=state), patch.object(
                    self.bridge, "run", return_value=f"List of devices attached\nabc {state}\n"):
                with self.assertRaisesRegex(OSError, "RSA"):
                    self.bridge.list()

    @patch("adb.shutil.which", return_value=None)
    def test_missing_adb_explains_install(self, _which):
        with self.assertRaisesRegex(OSError, "Platform-Tools"):
            self.bridge.list()

    def test_unicode_spaces_quotes_and_nul_records(self):
        name = "foto 'á'; $x\n.png"
        with patch.object(self.bridge, "shell") as shell:
            # Build records explicitly to avoid Python's octal escape syntax.
            shell.return_value = "\0".join(["d", "DCIM", "0", "-", "f", name, "123", "1700", ""])
            entries = self.bridge.list(identifier("serial", "/sdcard/fotos 'á'"))
        self.assertTrue(entries[0].folder)
        self.assertEqual(entries[1].name, name)
        self.assertEqual(entries[1].size, 123)
        self.assertIn(shlex.quote("/sdcard/fotos 'á'"), shell.call_args.args[1])
        self.assertEqual(json.loads(entries[1].id)[1], "/sdcard/fotos 'á'/" + name)

    def test_malformed_list_does_not_look_empty(self):
        with patch.object(self.bridge, "shell", return_value="permission denied"):
            with self.assertRaisesRegex(OSError, "incompleto"):
                self.bridge.list(identifier("abc", "/sdcard"))

    def test_delete_checks_metadata_quotes_path_and_confirms_absence(self):
        path = "/sdcard/foo 'á'; echo BAD.jpg"
        entry = Entry(identifier("abc", path), Path(path).name, False, 123, "1700")
        with patch.object(self.bridge, "shell") as shell:
            self.bridge.delete(entry)
        serial, script = shell.call_args.args
        self.assertEqual(serial, "abc")
        self.assertIn('stat -c %s -- ' + shlex.quote(path), script)
        self.assertIn('stat -c %Y -- ' + shlex.quote(path), script)
        self.assertIn("rm -- " + shlex.quote(path), script)
        self.assertLess(script.index("stat"), script.index("rm --"))
        self.assertIn("no confirmó", script)

    def test_changed_file_never_reaches_pull(self):
        entry = Entry(identifier("abc", "/sdcard/a.jpg"), "a.jpg", False, 5, "1")
        with patch.object(self.bridge, "shell", side_effect=OSError("cambió")), \
                patch.object(self.bridge, "run") as run:
            with self.assertRaises(OSError):
                self.bridge.copy(entry, Path("unused"))
            run.assert_not_called()

    def test_remote_name_cannot_escape_transfer_directory(self):
        entry = Entry(identifier("abc", "/sdcard/../escape.jpg"),
                      "../escape.jpg", False, 5, "1")
        with patch.object(self.bridge, "run") as run:
            with self.assertRaisesRegex(OSError, "incompatible"):
                self.bridge.copy(entry, Path("unused"))
            run.assert_not_called()

    @patch("adb.subprocess.Popen")
    def test_adb_error_and_timeout_are_not_retried(self, popen):
        self.bridge.executable = "fake-adb"
        process = popen.return_value
        process.returncode = 1
        process.communicate.return_value = ("", "exact error: device offline")
        with self.assertLogs("adb", level="ERROR") as logs:
            with self.assertRaisesRegex(OSError, "exact error"):
                self.bridge.run("devices")
        self.assertIn("exact error", "\n".join(logs.output))
        process.communicate.side_effect = [subprocess.TimeoutExpired("adb", 60), ("", "")]
        with self.assertLogs("adb", level="ERROR"):
            with self.assertRaisesRegex(OSError, "incierto"):
                self.bridge.run("-s", "abc", "shell", "simulated-delete")
        process.kill.assert_called_once()
        self.assertEqual(popen.call_count, 2)

    def test_cancel_terminates_read_process(self):
        process, cancel = Mock(), threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            communicate(process, cancel=cancel)
        process.kill.assert_called_once()
        process.communicate.assert_called_once_with()

    def test_adb_scan_filters_five_rescue_finish_and_failed_delete(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            patcher = patch("quarantine.desktop_folder", return_value=root)
            patcher.start()
            self.addCleanup(patcher.stop)
            entries = []
            for i in range(8):
                path = root / f"{i}.png"
                Image.new("RGB", (40, 40)).save(path)
                entries.append(Entry(identifier("abc", "/sdcard/" + path.name),
                                     path.name, False, path.stat().st_size, "1"))
            bridge = Mock()
            bridge.list.return_value = entries
            bridge.copy.side_effect = lambda entry, dest, cancel=None: shutil.copyfile(
                root / entry.name, dest / entry.name)
            source = AdbSource(bridge)
            self.addCleanup(source.cache.cleanup)
            photos, errors = source.scan(identifier("abc", "/sdcard"), Filters(ratio=1))
            self.assertEqual((len(photos), errors), (8, []))
            bridge.delete.assert_not_called()
            review = Review(photos, move_photo=source.move_photo)
            for _ in range(5):
                review.decide(True)
            bridge.delete.assert_not_called()
            review.decide(False)
            review.decide(True)
            bridge.delete.assert_called_once_with(photos[0].remote)
            rescued = review.pending[0]
            review.rescue(rescued)
            bridge.delete.side_effect = OSError("offline")
            with self.assertLogs("core", level="ERROR"):
                review.finish(True)
            self.assertEqual(review.deleted, 1)
            self.assertEqual(len(review.errors), 4)
            self.assertEqual(review.saved, 2)
            calls = bridge.delete.call_count
            review.finish(True)
            self.assertEqual(bridge.delete.call_count, calls)


if __name__ == "__main__":
    unittest.main()
