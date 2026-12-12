import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from core import Filters, Review, scan


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = patch("quarantine.desktop_folder", return_value=self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        for i, size in enumerate([(80, 40), (40, 80), (40, 40), (160, 90), (90, 160), (80, 60), (30, 30)]):
            Image.new("RGB", size).save(self.root / f"{i}.png")
        (self.root / "broken.jpg").write_bytes(b"not an image")
        (self.root / "ignored.txt").write_text("not an image")

    def photos(self):
        return scan(self.root, Filters())[0]

    def test_scan_and_corruption(self):
        photos, errors = scan(self.root, Filters())
        self.assertEqual(len(photos), 7)
        self.assertEqual(len(errors), 1)

    def test_filters(self):
        self.assertEqual(len(scan(self.root, Filters(orientation="Cuadrada"))[0]), 2)
        self.assertEqual(len(scan(self.root, Filters(ratio=16/9, tolerance=0))[0]), 1)
        self.assertEqual(len(scan(self.root, Filters(orientation="Vertical"))[0]), 2)
        self.assertEqual(len(scan(self.root, Filters(min_width=100))[0]), 1)
        self.assertEqual(len(scan(self.root, Filters(max_bytes=1))[0]), 0)

    def test_recursive(self):
        sub = self.root / "nested"
        sub.mkdir()
        Image.new("RGB", (10, 10)).save(sub / "extra.png")
        self.assertEqual(len(scan(self.root, Filters(), recursive=False)[0]), 7)
        self.assertEqual(len(self.photos()), 8)

    def test_emergency_window_and_rescue(self):
        trashed = []
        r = Review(self.photos(), move_photo=lambda p, folder: trashed.append(p))
        for _ in range(5):
            r.decide(True)
        self.assertEqual(trashed, [])
        r.decide(True)
        self.assertEqual(len(trashed), 1)
        self.assertEqual(len(r.pending), 5)
        r.rescue(r.pending[2])
        self.assertEqual(r.rescued, 1)
        r.decide(False)
        r.finish(True)
        self.assertEqual(r.deleted, 5)
        self.assertEqual(r.saved, 2)
        self.assertEqual(r.pending, [])

    def test_finish_keep_and_untouched(self):
        r = Review(self.photos(), move_photo=lambda p, folder: self.fail("Unexpected move"))
        r.decide(True)
        r.decide(True)
        r.finish(False)
        self.assertEqual(r.saved, 2)
        self.assertEqual(r.deleted, 0)
        self.assertEqual(r.index, 2)
        self.assertEqual(len(list(self.root.glob("*.png"))), 7)

    def test_changed_file_not_trashed(self):
        from unittest.mock import patch
        r = Review(self.photos())
        r.decide(True)
        r.pending[0].path.write_bytes(b"changed")
        with patch("quarantine.quarantine_folder", return_value=self.root / "quarantine"):
            r.finish(True)
        self.assertEqual(r.deleted, 0)
        self.assertEqual(len(r.errors), 1)

    def test_trash_failure(self):
        def fail(photo, folder):
            raise PermissionError("denied")
        r = Review(self.photos(), move_photo=fail)
        r.decide(True)
        r.finish(True)
        self.assertEqual(r.deleted, 0)
        self.assertEqual(len(r.errors), 1)
        self.assertTrue(r.photos[0].path.exists())


if __name__ == "__main__":
    unittest.main()
