"""MTP contract tests: no phone needed and no real deletions."""
from pathlib import Path
import shutil
import base64
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image

from core import Filters, Review
from mtp import Entry, MtpSource, ShellBridge


class FakeBridge:
    def __init__(self, root):
        self.root = root
        self.entries = []
        for i in range(8):
            path = root / f"{i}.png"
            Image.new("RGB", (40, 40) if i % 2 else (80, 40)).save(path)
            self.entries.append(Entry(f"device/{i}", path.name, False,
                                      path.stat().st_size, "snapshot"))
        (root / "broken.jpg").write_bytes(b"corrupt")
        self.entries.append(Entry("bad", "broken.jpg", False, 7))
        self.copied, self.deleted = [], []
        self.fail_copy = self.fail_delete = False

    def list(self, folder, cancel=None):
        return self.entries if folder == "folder" else []

    def copy(self, entry, destination, cancel=None):
        self.copied.append(entry)
        if self.fail_copy:
            raise OSError("El celular no respondió")
        shutil.copyfile(self.root / entry.name, destination / entry.name)

    def delete(self, entry):
        if self.fail_delete:
            raise PermissionError("Bloqueado o cambiado desde el análisis")
        (self.root / entry.name).unlink()
        self.deleted.append(entry)


class MtpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bridge = FakeBridge(Path(self.temp.name))
        self.source = MtpSource(self.bridge)
        self.addCleanup(self.source.cache.cleanup)
        self.destination = Path(self.temp.name) / "quarantine"
        patcher = patch("quarantine.quarantine_folder", return_value=self.destination)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_metadata_filters_cache_and_corrupt_file(self):
        progress = []
        photos, errors = self.source.scan("folder", Filters(ratio=1, tolerance=0),
                                          progress=lambda *args: progress.append(args))
        self.assertEqual(len(photos), 4)
        self.assertEqual(len(errors), 1)
        self.assertTrue(progress)
        self.assertEqual(photos[0].name, "1.png")
        self.assertEqual((photos[0].width, photos[0].height), (40, 40))
        self.assertTrue(all(p.path.exists() for p in photos))
        self.assertFalse(list(Path(self.source.cache.name).rglob("transfer-*")))
        self.assertEqual(self.bridge.deleted, [])

    def test_weight_rejects_before_usb_transfer(self):
        photos, errors = self.source.scan("folder", Filters(max_bytes=1))
        self.assertEqual((photos, errors, self.bridge.copied), ([], [], []))

    def test_five_pending_rescue_keep_and_finish(self):
        photos, _ = self.source.scan("folder", Filters())
        review = Review(photos, move_photo=self.source.move_photo)
        for _ in range(5):
            review.decide(True)
        self.assertEqual(self.bridge.deleted, [])
        review.decide(False)
        self.assertEqual(self.bridge.deleted, [])
        review.decide(True)
        self.assertEqual(self.bridge.deleted, [photos[0].remote])
        self.assertEqual(len(review.pending), 5)
        rescued = review.pending[2]
        review.rescue(rescued)
        review.finish(True)
        self.assertEqual(review.deleted, 5)
        self.assertNotIn(rescued.remote, self.bridge.deleted)
        self.assertNotIn(photos[7].remote, self.bridge.deleted)
        self.assertEqual(review.saved, 2)

    def test_no_backend_cannot_delete_cached_file(self):
        photos, _ = self.source.scan("folder", Filters())
        review = Review(photos)
        review.decide(True)
        review.finish(True)
        self.assertEqual(review.deleted, 0)
        self.assertEqual(len(review.errors), 1)
        self.assertTrue(photos[0].path.exists())

    def test_failed_locked_or_changed_delete_not_counted_or_retried(self):
        photos, _ = self.source.scan("folder", Filters())
        self.bridge.fail_delete = True
        review = Review(photos, move_photo=self.source.move_photo)
        review.decide(True)
        review.finish(True)
        review.finish(True)
        self.assertEqual(review.deleted, 0)
        self.assertEqual(len(review.errors), 1)
        self.assertEqual(self.bridge.deleted, [])

    def test_finish_no_and_cancel_leave_phone_intact(self):
        stop = threading.Event()
        stop.set()
        self.assertEqual(self.source.scan("folder", Filters(), stop=stop), ([], []))
        photos, _ = self.source.scan("folder", Filters())
        review = Review(photos, move_photo=self.source.move_photo)
        review.decide(True)
        review.finish(False)
        self.assertEqual(self.bridge.deleted, [])
        self.assertEqual(review.saved, 1)

    def test_failed_transfer_continues(self):
        self.bridge.fail_copy = True
        photos, errors = self.source.scan("folder", Filters())
        self.assertEqual(photos, [])
        self.assertEqual(len(errors), 9)

    def test_recursive_and_failed_folder(self):
        original = self.bridge.list
        def listing(folder, cancel=None):
            if folder == "root":
                return [Entry("folder", "WhatsApp Images", True),
                        Entry("locked", "Bloqueada", True)]
            if folder == "locked":
                raise OSError("sin permisos")
            return original(folder, cancel=cancel)
        self.bridge.list = listing
        self.assertEqual(self.source.scan("root", Filters(), recursive=False), ([], []))
        photos, errors = self.source.scan("root", Filters())
        self.assertEqual(len(photos), 8)
        self.assertEqual(len(errors), 2)

    @patch("mtp.subprocess.Popen")
    def test_bridge_loads_utf8_script_and_logs_exact_com_error(self, popen):
        worker = popen.return_value
        worker.returncode = 1
        worker.communicate.return_value = ("", "COMException 0x80004005: Desbloquéalo")
        with self.assertLogs("mtp", level="ERROR") as logs:
            with self.assertRaisesRegex(OSError, "Desbloquéalo"):
                ShellBridge().list("phone")
        command = popen.call_args.args[0]
        decoded = base64.b64decode(command[-1]).decode("utf-16le")
        self.assertIn("[Text.Encoding]::UTF8", decoded)
        self.assertIn("0x80004005", "\n".join(logs.output))

    @patch("mtp.subprocess.Popen")
    def test_bridge_invalid_json_has_diagnostic(self, popen):
        popen.return_value.returncode = 0
        popen.return_value.communicate.return_value = ("broken response", "")
        with self.assertLogs("mtp", level="ERROR") as logs:
            with self.assertRaisesRegex(OSError, "inválida"):
                ShellBridge().list("phone")
        self.assertIn("broken response", "\n".join(logs.output))

    @patch("mtp.subprocess.Popen")
    def test_bridge_timeout_kills_worker_and_does_not_retry(self, popen):
        worker = popen.return_value
        worker.communicate.side_effect = [
            subprocess.TimeoutExpired("powershell", 60), ("", "")]
        with self.assertRaisesRegex(OSError, "incierto"):
            ShellBridge().call("delete", id="fake")
        worker.kill.assert_called_once()
        popen.assert_called_once()


if __name__ == "__main__":
    unittest.main()
