"""Device scheduling regressions, without USB hardware or Tk."""
import threading
import unittest

from prefetch import DeviceGate


class DeviceGateTests(unittest.TestCase):
    def test_quarantine_has_priority_and_excludes_background_reads(self):
        gate = DeviceGate()
        order = []
        failures = []

        def work(priority, label):
            try:
                with gate.slot(priority=priority):
                    order.append(label)
            except Exception as exc:
                failures.append(exc)

        with gate.slot():
            foreground = threading.Thread(target=work, args=(True, "quarantine"))
            foreground.start()
            with gate.condition:
                self.assertTrue(gate.condition.wait_for(lambda: gate.foreground == 1, 1))
            background = threading.Thread(target=work, args=(False, "prefetch"))
            background.start()
            self.assertEqual(order, [])
        foreground.join(2)
        background.join(2)
        self.assertFalse(foreground.is_alive())
        self.assertFalse(background.is_alive())
        self.assertEqual(failures, [])
        self.assertEqual(order, ["quarantine", "prefetch"])

    def test_cancel_waiting_read_does_not_steal_or_leak_slot(self):
        gate = DeviceGate()
        stop, exited = threading.Event(), threading.Event()
        failures = []

        def work():
            try:
                with gate.slot(stop):
                    failures.append("Read should never start")
            except InterruptedError:
                pass
            finally:
                exited.set()

        with gate.slot():
            worker = threading.Thread(target=work)
            worker.start()
            stop.set()
            self.assertTrue(exited.wait(1))
            self.assertTrue(gate.active)
        worker.join(1)
        self.assertEqual(failures, [])
        with gate.slot():
            self.assertTrue(gate.active)
        self.assertFalse(gate.active)
