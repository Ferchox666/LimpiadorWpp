"""Transactional, serializable batch cursors. Never use changing row offsets."""
from copy import deepcopy
from dataclasses import asdict, replace
import logging
import os
from pathlib import Path
import time

from core import EXTENSIONS
from mtp import Entry, ListingError, ListingProgress, Page, ScanProgress

log = logging.getLogger(__name__)


def candidate(entry, filters):
    return (not entry.folder
            and Path(entry.name).suffix.lower() in EXTENSIONS
            and filters.min_bytes <= entry.size <= filters.max_bytes)


class LocalPager:
    supports_paging = True

    def page(self, folder, cursor, limit, filters, cancel, progress=None):
        entries, count = [], 0
        after = cursor or ""
        started = time.monotonic()
        # Only names are sorted; stat/image work stops at the batch boundary.
        with os.scandir(folder) as listing:
            names = []
            for item in listing:
                if cancel.is_set():
                    raise InterruptedError("Enumeración local cancelada")
                names.append(item.name)
        names.sort()
        last_report = 0
        for name in names:
            if cancel.is_set():
                raise ListingError(f"{folder}: cancelado", entries, cancelled=True)
            if name <= after:
                continue
            path = Path(folder) / name
            try:
                if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                    continue
                directory = path.is_dir()
                size = path.stat().st_size if not directory and path.suffix.lower() in EXTENSIONS else 0
                entry = Entry(str(path), name, directory, size)
                entries.append(entry)
            except OSError as exc:
                raise ListingError(f"{path}: {exc}", entries) from exc
            count += candidate(entry, filters)
            if progress and time.monotonic() - last_report >= 0.25:
                progress(ListingProgress(len(entries), time.monotonic() - started, count))
                last_report = time.monotonic()
            if count >= limit:
                return Page(entries, name, False)
        return Page(entries, None, True)


class Enumerator:
    def __init__(self, bridge, folder, filters, recursive, state=None):
        self.bridge, self.filters, self.recursive = bridge, filters, recursive
        self.state = deepcopy(state) if state is not None else {
            "folders": [{"id": str(folder), "cursor": None}], "seen": [str(folder)]}
        self.stats = ScanProgress(recursive=recursive,
                                  skipped_start=self.state.get("start_skipped", 0))

    def skip(self, count, stop, details=None):
        """Advance bounded candidate pages without downloading or validating them."""
        if type(count) is not int or count < 0:
            raise ValueError("Cantidad inicial de imágenes a saltar no válida")
        errors = []
        remaining = count
        while remaining and self.state["folders"] and not stop.is_set():
            chunk, failures = self.take(min(500, remaining), stop, details)
            errors.extend(failures)
            if stop.is_set() or self.stats.incomplete:
                break
            remaining -= len(chunk)
            self.state["start_skipped"] = self.state.get("start_skipped", 0) + len(chunk)
            self.stats.skipped_start = self.state["start_skipped"]
            if details:
                details(replace(self.stats))
        return errors

    def take(self, limit, stop, details=None):
        """Return at most limit candidates and a proposed cursor.

        Caller commits state only after successful validation. A cancelled
        listing/download therefore retries the same batch, never skips it.
        """
        found, errors = [], []

        def report():
            if details:
                details(replace(self.stats))

        while self.state["folders"] and len(found) < limit and not stop.is_set():
            frame = self.state["folders"][0]
            self.stats.current = frame["id"]
            self.stats.folders += 1
            received_before = self.stats.received
            report()

            def progress(value):
                if isinstance(value, ListingProgress):
                    self.stats.received = received_before + value.received
                    self.stats.candidates = self.stats.detected = len(found) + value.candidates
                    self.stats.elapsed = value.seconds
                    report()
                elif details:
                    details(value)

            failed = False
            try:
                if getattr(self.bridge, "supports_paging", False) is True:
                    page = self.bridge.page(frame["id"], frame["cursor"], limit - len(found),
                                            self.filters, stop, progress)
                else:
                    # Compatibility with older/custom MTP bridges. Keep unread
                    # entries in the cursor instead of re-listing shifting rows.
                    cursor = frame["cursor"]
                    if cursor is None:
                        options = {"progress": progress} if getattr(
                            self.bridge, "supports_progress", False) is True else {}
                        items = self.bridge.list(frame["id"], cancel=stop, **options)
                    else:
                        items = [Entry(**item) for item in cursor["buffer"]]
                    end, count = 0, 0
                    for end, item in enumerate(items, 1):
                        count += candidate(item, self.filters)
                        if count >= limit - len(found):
                            break
                    rest = items[end:]
                    page = Page(items[:end], {"buffer": [asdict(e) for e in rest]}, not rest)
            except ListingError as exc:
                errors.extend(exc.errors)
                self.stats.errors += len(exc.errors)
                self.stats.received = received_before + exc.received
                page = Page(list(exc.entries), frame["cursor"], False)
                self.stats.incomplete = failed = True
                if exc.cancelled:
                    stop.set()
            except InterruptedError:
                stop.set()
                break
            except Exception as exc:
                log.exception("No se pudo continuar %s", frame["id"])
                errors.append(f"{frame['id']}: {exc}")
                self.stats.errors += 1
                self.stats.incomplete = True
                break
            self.stats.received = max(self.stats.received, received_before + len(page.entries))
            self.stats.candidates = self.stats.detected = len(found)
            for entry in page.entries:
                if entry.folder:
                    self.stats.subfolders += 1
                else:
                    self.stats.files += 1
                if entry.folder:
                    if not self.recursive:
                        self.stats.skipped_folders += 1
                    elif entry.id not in self.state["seen"]:
                        self.state["seen"].append(entry.id)
                        self.state["folders"].append({"id": entry.id, "cursor": None})
                elif Path(entry.name).suffix.lower() not in EXTENSIONS:
                    self.stats.unsupported += 1
                elif not self.filters.min_bytes <= entry.size <= self.filters.max_bytes:
                    self.stats.weight += 1
                else:
                    found.append(entry)
                    self.stats.candidates += 1
                    self.stats.detected += 1
            if len(found) > limit and not failed:
                raise ValueError("El transporte excedió el límite de candidatas del lote")
            if failed:
                break
            if page.done:
                self.state["folders"].pop(0)
            else:
                if page.cursor == frame["cursor"]:
                    raise ValueError(f"El cursor no avanzó: {frame['id']}")
                frame["cursor"] = page.cursor
            report()
        self.stats.phase = ("enumeration_cancelled" if stop.is_set() else
                            "enumeration_failed" if self.stats.incomplete else "enumerating")
        report()
        for reason in errors:
            log.error("Enumeración: %s", reason)
        return tuple(found), errors
