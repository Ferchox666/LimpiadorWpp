import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from PIL import Image

from adb import AdbSource
from core import Filters, Review, scan
from mtp import MtpSource
from quarantine import QuarantineSession, digest, move_local, publish, quarantine_folder
from test_mtp import FakeBridge


class QuarantineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.origin = self.root / "source"
        self.origin.mkdir()
        self.destination = self.root / "Desktop" / "Papelera_PhotoTinder"

    def test_local_sixth_and_finish_move_exact_bytes_without_overwrite(self):
        for i in range(7):
            Image.new("RGB", (10, 10), (i, 0, 0)).save(self.origin / f"{i}.png")
        photos, _ = scan(self.origin, Filters())
        expected = {p.name: p.path.read_bytes() for p in photos}
        self.destination.mkdir(parents=True)
        (self.destination / "0.png").write_bytes(b"existing")
        with patch("quarantine.quarantine_folder", return_value=self.destination):
            review = Review(photos)
            for _ in range(5):
                review.decide(True)
            self.assertTrue(all(p.path.exists() for p in photos))
            review.decide(True)
            self.assertFalse(photos[0].path.exists())
            self.assertEqual((self.destination / "0_1.png").read_bytes(), expected["0.png"])
            review.finish(True)
        self.assertEqual(review.deleted, 6)
        self.assertEqual(review.errors, [])
        self.assertTrue(photos[6].path.exists())
        self.assertEqual((self.destination / "0.png").read_bytes(), b"existing")
        for p in photos[1:6]:
            self.assertEqual((self.destination / p.name).read_bytes(), expected[p.name])
            self.assertFalse(p.path.exists())

    def test_local_verification_failure_leaves_original(self):
        Image.new("RGB", (10, 10)).save(self.origin / "x.png")
        photo = scan(self.origin, Filters())[0][0]
        with patch("quarantine.digest", side_effect=[b"original", b"mismatch"]):
            with self.assertRaises(OSError):
                move_local(photo, self.destination)
        self.assertTrue(photo.path.exists())
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_disk_flush_failure_preserves_original(self):
        Image.new("RGB", (10, 10)).save(self.origin / "x.png")
        photo = scan(self.origin, Filters())[0][0]
        with patch("quarantine.os.fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                move_local(photo, self.destination)
        self.assertTrue(photo.path.exists())
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_original_changed_during_copy_is_not_removed(self):
        Image.new("RGB", (10, 10)).save(self.origin / "x.png")
        photo = scan(self.origin, Filters())[0][0]
        def changed(*args):
            destination = publish(*args)
            photo.path.write_bytes(b"changed after copy")
            return destination
        with patch("quarantine.publish", side_effect=changed):
            with self.assertRaisesRegex(OSError, "Copia conservada"):
                move_local(photo, self.destination)
        self.assertTrue(photo.path.exists())
        self.assertTrue((self.destination / photo.name).exists())

    def test_remote_modes_verify_fresh_original_before_remove(self):
        for source_type in (MtpSource, AdbSource):
            with self.subTest(mode=source_type.__name__):
                bridge = FakeBridge(self.origin)
                source = source_type(bridge)
                self.addCleanup(source.cache.cleanup)
                photo = source.scan("folder", Filters())[0][0]
                expected = (self.origin / photo.name).read_bytes()
                original_delete = bridge.delete
                def checked_delete(entry):
                    copies = [p for p in self.destination.iterdir() if p.is_file()]
                    self.assertTrue(any(p.read_bytes() == expected for p in copies))
                    original_delete(entry)
                bridge.delete = checked_delete
                transferred_before = len(bridge.copied)
                result = source.move_photo(photo, self.destination)
                self.assertEqual(result.read_bytes(), expected)
                self.assertEqual(len(bridge.copied), transferred_before + 1)
                self.assertEqual(bridge.deleted, [photo.remote])
                self.assertFalse((self.origin / photo.name).exists())

    def test_remote_failure_or_cancel_never_removes_original(self):
        for source_type in (MtpSource, AdbSource):
            for failure in ("disconnect", "cancel", "short", "corrupt", "publish"):
                with self.subTest(mode=source_type.__name__, failure=failure):
                    bridge = FakeBridge(self.origin)
                    source = source_type(bridge)
                    self.addCleanup(source.cache.cleanup)
                    photo = source.scan("folder", Filters())[0][0]
                    def broken_copy(entry, destination):
                        if failure == "disconnect":
                            raise OSError("Disconnected")
                        if failure == "cancel":
                            raise InterruptedError("Cancelled")
                        data = b"x" if failure == "short" else b"x" * entry.size
                        (destination / entry.name).write_bytes(data)
                    if failure != "publish":
                        bridge.copy = broken_copy
                    with patch("mtp.publish", side_effect=OSError("disk full")):
                        with self.assertRaises((OSError, InterruptedError)):
                            source.move_photo(photo, self.destination)
                    self.assertEqual(bridge.deleted, [])
                    self.assertTrue((self.origin / photo.name).exists())

    def test_remote_remove_failure_keeps_verified_backup(self):
        bridge = FakeBridge(self.origin)
        source = MtpSource(bridge)
        self.addCleanup(source.cache.cleanup)
        photo = source.scan("folder", Filters())[0][0]
        bridge.fail_delete = True
        with self.assertRaisesRegex(OSError, "Copia conservada"):
            source.move_photo(photo, self.destination)
        self.assertEqual(digest(self.destination / photo.name), digest(self.origin / photo.name))

    def test_windows_redirected_desktop_is_created(self):
        import os
        if os.name != "nt":
            self.skipTest("Windows registry")
        import winreg
        desktop = self.root / "OneDrive" / "Escritorio"
        with patch.object(winreg, "QueryValueEx", return_value=(str(desktop), winreg.REG_EXPAND_SZ)):
            folder = quarantine_folder()
        self.assertEqual(folder, desktop / "Papelera_PhotoTinder_001")
        self.assertTrue(folder.is_dir())

    def test_numbers_follow_highest_existing_and_leave_legacy_intact(self):
        desktop = self.root
        for name in ("Papelera_PhotoTinder", "Papelera_PhotoTinder_001",
                     "Papelera_PhotoTinder_008", "Papelera_PhotoTinder_backup"):
            (desktop / name).mkdir()
        (desktop / "Papelera_PhotoTinder_009").write_bytes(b"occupied by a file")
        with patch("quarantine.desktop_folder", return_value=desktop):
            self.assertEqual(quarantine_folder().name, "Papelera_PhotoTinder_010")
            self.assertEqual(quarantine_folder().name, "Papelera_PhotoTinder_011")
        self.assertTrue((desktop / "Papelera_PhotoTinder").is_dir())
        self.assertEqual((desktop / "Papelera_PhotoTinder_009").read_bytes(), b"occupied by a file")

    def test_concurrent_reservations_never_share_destinations(self):
        with patch("quarantine.desktop_folder", return_value=self.root):
            with ThreadPoolExecutor(max_workers=4) as workers:
                folders = list(workers.map(lambda _: quarantine_folder(), range(8)))
        self.assertEqual(len(set(folders)), 8)
        self.assertTrue(all(folder.is_dir() for folder in folders))

    def test_counter_continues_beyond_three_digits(self):
        (self.root / "Papelera_PhotoTinder_999").mkdir()
        with patch("quarantine.desktop_folder", return_value=self.root):
            self.assertEqual(quarantine_folder().name, "Papelera_PhotoTinder_1000")

    def test_session_allocates_once_only_when_needed(self):
        with patch("quarantine.desktop_folder", return_value=self.root):
            session = QuarantineSession()
            self.assertIsNone(session.destination)
            self.assertEqual(list(self.root.glob("Papelera_PhotoTinder_*")), [])
            self.assertEqual(session.folder, session.folder)
            self.assertEqual(session.destination.name, "Papelera_PhotoTinder_001")
            self.assertEqual(QuarantineSession().folder.name, "Papelera_PhotoTinder_002")

    def test_each_local_review_uses_one_distinct_numbered_folder(self):
        with patch("quarantine.desktop_folder", return_value=self.root):
            destinations = []
            for _ in range(2):
                for i in range(7):
                    Image.new("RGB", (10, 10)).save(self.origin / f"{i}.png")
                review = Review(scan(self.origin, Filters())[0])
                for _ in range(6):
                    review.decide(True)
                review.finish(True)
                self.assertEqual(review.errors, [])
                self.assertEqual(review.deleted, 6)
                destinations.append(review.quarantine.destination)
                self.assertEqual(len(list(destinations[-1].glob("*.png"))), 6)
                self.assertEqual(len(list(self.origin.glob("*.png"))), 1)
            self.assertEqual([folder.name for folder in destinations],
                             ["Papelera_PhotoTinder_001", "Papelera_PhotoTinder_002"])

    def test_remote_reviews_reuse_session_folder_through_finish(self):
        with patch("quarantine.desktop_folder", return_value=self.root):
            for number, source_type in enumerate((MtpSource, AdbSource), 1):
                bridge = FakeBridge(self.origin)
                source = source_type(bridge)
                self.addCleanup(source.cache.cleanup)
                review = Review(source.scan("folder", Filters())[0], move_photo=source.move_photo)
                for _ in range(6):
                    review.decide(True)
                destination = review.quarantine.destination
                self.assertEqual(destination.name, f"Papelera_PhotoTinder_{number:03d}")
                review.finish(True)
                self.assertEqual(review.quarantine.destination, destination)
                self.assertEqual(review.errors, [])
                self.assertEqual(review.deleted, 6)
                self.assertEqual(len(list(destination.glob("*.png"))), 6)
