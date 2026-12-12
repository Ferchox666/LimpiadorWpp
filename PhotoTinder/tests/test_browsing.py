"""Incremental explorer transport: preserve records split across pipe reads."""
import json
import threading
import unittest
from unittest.mock import Mock, patch

from adb import AdbBridge, identifier
from mtp import Entry, ShellBridge


class BrowsingTests(unittest.TestCase):
    def test_adb_stream_emits_directories_before_command_finishes_without_duplicates(self):
        bridge = AdbBridge()
        name = "foto 'á'\n.png"
        first = "\0".join(["d", "Sent", "0", "-", ""]).encode("utf-8")
        data = first + "\0".join(["f", name, "123", "-", ""]).encode("utf-8")
        received = []

        def shell(serial, script, cancel, progress):
            progress(first + data[len(first):len(first) + 8], 0.25)
            self.assertEqual([e.name for e in received], ["Sent"])
            progress(data, 0.5)
            return data.decode("utf-8")

        with patch.object(bridge, "shell", side_effect=shell):
            bridge.browse(identifier("serial", "/sdcard/WhatsApp Images"),
                          threading.Event(), received.extend)
        self.assertEqual([e.name for e in received], ["Sent", name])
        self.assertTrue(received[0].folder)
        self.assertEqual(received[1].size, 123)

    def test_adb_browse_directory_pass_precedes_file_stat(self):
        script = AdbBridge.browse_script("/sdcard/WhatsApp Images")
        self.assertLess(script.index('.[!.]*/'), script.index("stat"))
        self.assertIn('[ ! -L "$f" ]', script)

    def test_adb_browse_partial_record_is_not_silently_complete(self):
        bridge = AdbBridge()
        with patch.object(bridge, "shell", return_value="f\0partial"):
            with self.assertRaisesRegex(OSError, "incompleto"):
                bridge.browse(identifier("serial", "/sdcard"),
                              threading.Event(), Mock())

    def test_mtp_stream_handles_unicode_and_final_flush_without_duplicates(self):
        bridge = ShellBridge()
        directory = Entry("folder/Sent", "Sent", True)
        photo = Entry("folder/á", "á\n.png", False, 100)
        first = json.dumps(directory.__dict__) + "\n"
        data = first + json.dumps(photo.__dict__, ensure_ascii=False) + "\n"
        received = []

        def communicate(process, cancel, timeout, progress, request):
            self.assertEqual(json.loads(request)["operation"], "browse")
            self.assertEqual(timeout, 300)
            progress((first + data[len(first):len(first) + 5]).encode("utf-8"), 0.25)
            self.assertEqual(received, [directory])
            # Include an incomplete UTF-8 character in the cumulative pipe data.
            encoded = data.encode("utf-8")
            progress(encoded[:encoded.index("á".encode("utf-8")) + 1], 0.5)
            return data, ""

        with patch("mtp.subprocess.Popen") as popen, \
                patch("mtp.communicate_streaming", side_effect=communicate):
            popen.return_value.returncode = 0
            bridge.browse("folder", threading.Event(), received.extend)
        self.assertEqual(received, [directory, photo])

    def test_mtp_browse_error_keeps_emitted_folders_and_reports_failure(self):
        bridge = ShellBridge()
        directory = Entry("folder/Sent", "Sent", True)
        data = json.dumps(directory.__dict__) + "\n"
        received = []
        with patch("mtp.subprocess.Popen") as popen, \
                patch("mtp.communicate_streaming", return_value=(data, "USB disconnected")):
            popen.return_value.returncode = 1
            with self.assertRaisesRegex(OSError, "USB disconnected"):
                bridge.browse("folder", threading.Event(), received.extend)
        self.assertEqual(received, [directory])
