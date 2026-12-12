"""Verified copy-before-remove operations shared by local, MTP and ADB."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import threading


def desktop_folder():
    desktop = Path(os.path.expanduser("~/Desktop"))
    if os.name == "nt":
        # Respect redirected/OneDrive desktops for the current Windows user.
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
                desktop = Path(os.path.expandvars(winreg.QueryValueEx(key, "Desktop")[0]))
        except FileNotFoundError:
            pass  # Unconfigured profile: use ~/Desktop, creating it below.
    desktop.mkdir(parents=True, exist_ok=True)
    return desktop


def quarantine_folder():
    """Atomically reserve the next session number; never reuse an old folder."""
    desktop = desktop_folder()
    numbers = []
    for path in desktop.iterdir():
        match = re.fullmatch(r"Papelera_PhotoTinder_(\d{3,})", path.name, re.IGNORECASE)
        if match:
            numbers.append(int(match[1]))
    number = max(numbers, default=0) + 1
    while True:
        folder = desktop / f"Papelera_PhotoTinder_{number:03d}"
        try:
            folder.mkdir()
            return folder
        except FileExistsError:
            number += 1


class QuarantineSession:
    """One lazily allocated destination for the whole review, across transports."""
    def __init__(self, destination=None):
        self._folder = destination
        self._lock = threading.Lock()

    @property
    def folder(self):
        with self._lock:
            if self._folder is None:
                self._folder = quarantine_folder()
            return self._folder

    @property
    def destination(self):
        """UI-safe lookup: displaying the destination must not create a folder."""
        return self._folder


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest() if hasattr(hashlib, "file_digest") else _digest(stream)


def _digest(stream):
    result = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        result.update(block)
    return result.digest()


def publish(source, folder, name):
    """Reserve a unique name, flush to disk, then verify bytes read back."""
    source, folder = Path(source), Path(folder)
    if Path(name).name != name or name in ("", ".", ".."):
        raise OSError("Nombre de archivo no válido para la cuarentena")
    expected = digest(source)
    stem, suffix = Path(name).stem, Path(name).suffix
    number = 0
    while True:
        destination = folder / (name if number == 0 else f"{stem}_{number}{suffix}")
        try:
            output = destination.open("xb")
            break
        except FileExistsError:
            number += 1
    try:
        with output, source.open("rb") as original:
            shutil.copyfileobj(original, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        if destination.stat().st_size != source.stat().st_size or digest(destination) != expected:
            raise OSError("La copia en cuarentena no coincide con el original")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return destination


def check_local(photo):
    stat = photo.path.stat()
    if photo.path.is_symlink() or (stat.st_size, stat.st_mtime_ns) != (photo.size, photo.modified):
        raise OSError("El archivo cambió desde el análisis; se conserva el origen")


def move_local(photo, folder=None):
    check_local(photo)
    folder = Path(folder) if folder is not None else quarantine_folder()
    folder.mkdir(parents=True, exist_ok=True)
    if photo.path.parent.resolve() == folder.resolve():
        raise OSError("El archivo ya está en Papelera_PhotoTinder; no se toca")
    destination = publish(photo.path, folder, photo.name)
    try:
        check_local(photo)
        if digest(photo.path) != digest(destination):
            raise OSError("El original cambió durante la copia")
        photo.path.unlink()
    except Exception as exc:
        raise OSError(f"Copia conservada en {destination}; no se confirmó el retiro del origen: {exc}") from exc
    return destination
