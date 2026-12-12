"""Scanning and safe, five-item delayed quarantine operations (no GUI dependency)."""
from dataclasses import dataclass
from pathlib import Path
import math
import logging
import threading
import time
import warnings

from PIL import Image, ImageOps
from quarantine import QuarantineSession, move_local

EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tif", ".tiff", ".ico"}


@dataclass(frozen=True)
class Photo:
    path: Path
    size: int
    modified: int
    width: int
    height: int
    remote: object = None

    @property
    def name(self):
        return self.remote.name if self.remote is not None else self.path.name


@dataclass
class Filters:
    min_bytes: float = 0
    max_bytes: float = math.inf
    orientation: str = "Cualquiera"
    ratio: float | None = None
    tolerance: float = 0.03
    min_width: int = 0
    max_width: float = math.inf
    min_height: int = 0
    max_height: float = math.inf

    def matches(self, photo):
        w, h = photo.width, photo.height
        if not (self.min_bytes <= photo.size <= self.max_bytes):
            return False
        if not (self.min_width <= w <= self.max_width and self.min_height <= h <= self.max_height):
            return False
        if self.orientation == "Horizontal" and w <= h:
            return False
        if self.orientation == "Vertical" and w >= h:
            return False
        if self.orientation == "Cuadrada" and w != h:
            return False
        return self.ratio is None or abs(w / h - self.ratio) <= self.ratio * self.tolerance


def snapshot(folder, recursive=True, stop=None, progress=None):
    """Freeze candidate paths before any review can move files."""
    paths, errors = [], []
    stop = stop or threading.Event()
    last_report = 0

    def walk(directory):
        nonlocal last_report
        try:
            entries = sorted(directory.iterdir(), key=lambda p: p.name.casefold())
        except OSError as exc:
            errors.append(f"{directory}: {exc}")
            return
        for path in entries:
            if stop.is_set():
                return
            try:
                if path.is_symlink():
                    continue
                if path.is_dir():
                    if recursive:
                        yield from walk(path)
                elif path.suffix.lower() in EXTENSIONS and path.is_file():
                    if progress and time.monotonic() - last_report >= 0.1:
                        progress(f"Enumerando · Imágenes detectadas: {len(paths) + 1}")
                        last_report = time.monotonic()
                    paths.append(path)
                    yield path
            except OSError as exc:
                errors.append(f"{path}: {exc}")

    for _ in walk(Path(folder)):
        pass
    return tuple(paths), errors


def scan(folder, filters, recursive=True, stop=None, progress=None, paths=None):
    """Validate a frozen batch, or scan a folder for non-batched callers."""
    stop = stop or threading.Event()
    if paths is None:
        paths, errors = snapshot(folder, recursive, stop)
    else:
        paths, errors = tuple(paths), []
    photos = []
    visited = 0
    for path in paths:
        if stop.is_set():
            break
        visited += 1
        try:
            before = path.stat()
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(path) as image:
                    image.verify()
                with Image.open(path) as image:
                    # Respect EXIF orientation; fully decode to detect truncation.
                    oriented = ImageOps.exif_transpose(image)
                    oriented.load()
                    w, h = oriented.size
            after = path.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError("El archivo cambió durante el análisis")
            photo = Photo(path, after.st_size, after.st_mtime_ns, w, h)
            if filters.matches(photo):
                photos.append(photo)
        except Exception as exc:
            errors.append(f"{path}: {exc}")
        if progress:
            progress(visited, len(photos))
    return photos, errors


class Review:
    def __init__(self, photos, move_photo=None):
        self.photos = photos
        self.index = 0
        self.pending = []
        self.saved = 0
        self.rescued = 0
        self.deleted = 0
        self.errors = []
        self.move_photo = move_photo
        self.quarantine = QuarantineSession()

    def decide(self, delete):
        if self.index >= len(self.photos):
            return
        photo = self.photos[self.index]
        self.index += 1
        if delete:
            self.pending.append(photo)
            if len(self.pending) > 5:
                self._move(self.pending.pop(0))
        else:
            self.saved += 1

    def rescue(self, photo):
        self.pending.remove(photo)
        self.saved += 1
        self.rescued += 1

    def _move(self, photo):
        try:
            if photo.remote is not None:
                if self.move_photo is None:
                    raise OSError("No hay conexión al celular; se conserva el origen")
                self.move_photo(photo, folder=self.quarantine.folder)
                self.deleted += 1
                return
            (self.move_photo or move_local)(photo, folder=self.quarantine.folder)
            self.deleted += 1
        except Exception as exc:
            logging.getLogger(__name__).exception("Traslado a cuarentena fallido: %s", photo.name)
            self.errors.append(f"{photo.name}: {exc}")

    def finish(self, delete_pending):
        for photo in list(self.pending):
            if delete_pending:
                self._move(photo)
            else:
                self.rescue(photo)
        self.pending.clear()
