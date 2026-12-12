"""Serialize device reads and give quarantine operations priority over prefetch."""
from contextlib import contextmanager
import threading


class DeviceGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.active = False
        self.foreground = 0

    @contextmanager
    def slot(self, cancel=None, priority=False):
        with self.condition:
            if priority:
                self.foreground += 1
            try:
                while self.active or (self.foreground and not priority):
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError("Precarga cancelada")
                    self.condition.wait(0.05)
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Precarga cancelada")
                self.active = True
            finally:
                if priority:
                    self.foreground -= 1
                self.condition.notify_all()
        try:
            yield
        finally:
            with self.condition:
                self.active = False
                self.condition.notify_all()


class BackgroundBridge:
    """Keep a whole listing/copy atomic, including its verification commands."""
    def __init__(self, bridge, gate):
        self.bridge, self.gate = bridge, gate

    def __getattr__(self, name):
        return getattr(self.bridge, name)

    def page(self, folder, cursor, limit, filters, cancel, progress=None):
        with self.gate.slot(cancel):
            return self.bridge.page(folder, cursor, limit, filters, cancel, progress)

    def list(self, folder, cancel=None, **options):
        with self.gate.slot(cancel):
            return self.bridge.list(folder, cancel=cancel, **options)

    def copy(self, entry, destination, cancel=None, **options):
        with self.gate.slot(cancel):
            return self.bridge.copy(entry, destination, cancel=cancel, **options)
