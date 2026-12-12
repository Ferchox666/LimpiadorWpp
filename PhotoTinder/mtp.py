"""Windows Shell MTP bridge. COM never runs in the GUI process.

Each request has its own killable PowerShell process. No persistent COM objects
cross threads; opaque Shell parsing names are not treated as filesystem paths.
"""
from dataclasses import dataclass, replace
import json
import base64
import logging
import math
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from PIL import Image

from core import EXTENSIONS, Filters, scan
from quarantine import publish, quarantine_folder

log = logging.getLogger(__name__)


def communicate_streaming(process, cancel=None, timeout=300, progress=None, request=None):
    """Read both pipes continuously, including on Windows.

    Windows communicate(timeout=...) does not expose partial reader-thread output.
    Dedicated pipe readers let us report complete NUL records while ADB is busy.
    """
    chunks = [[], []]
    failures = []

    def read_pipe(pipe, target):
        try:
            while True:
                chunk = pipe.buffer.read1(65536)
                if not chunk:
                    break
                target.append(chunk)
        except Exception as exc:
            failures.append(exc)
        finally:
            pipe.close()

    readers = [threading.Thread(target=read_pipe, args=(pipe, target), daemon=True)
               for pipe, target in zip((process.stdout, process.stderr), chunks)]
    started = last_report = time.monotonic()
    for reader in readers:
        reader.start()
    try:
        if request is not None:
            process.stdin.write(request)
            process.stdin.flush()
        process.stdin.close()
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Lectura cancelada.")
            now = time.monotonic()
            if now - started >= timeout:
                raise subprocess.TimeoutExpired(process.args, timeout)
            if process.poll() is not None and not any(r.is_alive() for r in readers):
                break
            if progress and now - last_report >= 0.25:
                progress(b"".join(chunks[0]), now - started)
                last_report = now
            if cancel is not None:
                cancel.wait(0.05)
            else:
                time.sleep(0.05)
        if failures:
            raise failures[0]
        return tuple(b"".join(parts).decode("utf-8") for parts in chunks)
    except Exception as exc:
        # Keep the bytes even on cancellation, timeout or a decoding failure.
        # Complete listing records must not disappear with the subprocess.
        exc.output = b"".join(chunks[0])
        exc.stderr = b"".join(chunks[1])
        raise
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=1)
        # Never wait indefinitely for a pipe inherited by another process.
        for reader in readers:
            reader.join(timeout=0.1)


def communicate(process, request=None, cancel=None, timeout=60, progress=None):
    """Drain pipes without blocking Tk; cancellation is only used for reads."""
    deadline = time.monotonic() + timeout
    first = True
    started = time.monotonic()
    last_report = started
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Lectura cancelada.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            try:
                return process.communicate(
                    request if first else None,
                    timeout=min(0.1, remaining) if cancel is not None or progress else remaining)
            except subprocess.TimeoutExpired as exc:
                now = time.monotonic()
                if progress and now - last_report >= 0.25:
                    progress(exc.output or b"", now - started)
                    last_report = now
                if cancel is None and not progress:
                    raise
            finally:
                first = False
    except (InterruptedError, subprocess.TimeoutExpired):
        process.kill()
        process.communicate()
        raise


@dataclass(frozen=True)
class Entry:
    id: str
    name: str
    folder: bool
    size: int = 0
    modified: str = ""


@dataclass
class Page:
    entries: list
    cursor: object
    done: bool


class ListingError(OSError):
    """An explicitly incomplete listing, with all safely decoded records."""
    def __init__(self, message, entries=(), errors=(), received=None, cancelled=False):
        super().__init__(message)
        self.entries = tuple(entries)
        self.errors = tuple(errors) or (message,)
        self.received = len(entries) if received is None else received
        self.cancelled = cancelled


@dataclass(frozen=True)
class ListingProgress:
    received: int
    seconds: float
    candidates: int = 0

    def description(self):
        return (f"Leyendo listado ADB · Elementos recibidos: {self.received}"
                f" · {self.seconds:.0f} s · Puedes cancelar")


@dataclass
class ScanProgress:
    phase: str = "enumerating"
    current: str = ""
    recursive: bool = False
    folders: int = 0
    files: int = 0
    candidates: int = 0
    processed: int = 0
    matched: int = 0
    unsupported: int = 0
    weight: int = 0
    ratio: int = 0
    other_filters: int = 0
    errors: int = 0
    received: int = 0
    subfolders: int = 0
    skipped_folders: int = 0
    incomplete: bool = False
    detected: int = 0
    elapsed: float = 0
    skipped_start: int = 0

    def description(self):
        scope = "con subcarpetas" if self.recursive else "solo carpeta elegida"
        if self.phase in ("enumerating", "enumeration_failed", "enumeration_cancelled"):
            action = {"enumeration_failed": "Listado incompleto",
                      "enumeration_cancelled": "Listado cancelado"}.get(self.phase, "Enumerando")
            headline = (f"{action} ({scope}) · Elementos recibidos: {self.received} · Carpetas: {self.folders} · "
                         f"Archivos encontrados: {self.files} · Candidatas: {self.candidates} · {self.elapsed:.0f} s\n"
                         f"Imágenes validadas: {self.processed}. "
                         "La relación se evalúa después de descargar; el total aún no está confirmado.")
        else:
            action = {"transferring": "Transfiriendo", "validating": "Validando",
                      "done": "Análisis terminado", "cancelled": "Cancelado"}.get(self.phase, "Analizando")
            headline = (f"{action} ({scope}) · Validadas/procesadas: {self.processed}/{self.candidates} · "
                        f"Coinciden: {self.matched}")
        return (f"{headline}\nSubcarpetas detectadas: {self.subfolders} · "
                f"No recorridas por ámbito no recursivo: {self.skipped_folders}\n"
                f"Candidatas detectadas en esta carga: {self.detected or self.candidates}"
                + (" · LISTADO INCOMPLETO (total desconocido)" if self.incomplete else "")
                + (f"\nSaltadas por «Empezar desde»: {self.skipped_start} (sin analizar)"
                   if self.skipped_start else "") +
                f"\nOmitidas: No imágenes: {self.unsupported} · "
                f"Peso: {self.weight}\nRechazadas por relación: {self.ratio} · "
                f"Otros filtros: {self.other_filters} · Errores: {self.errors}\n"
                f"Actual: {self.current}")


class ShellBridge:
    supports_progress = True
    supports_paging = True
    supports_browse = True

    def browse(self, folder, cancel, entries, progress=None):
        self.call("browse", id=folder, cancel=cancel, entries=entries, progress=progress)

    def page(self, folder, cursor, limit, filters, cancel, progress=None):
        result = self.call("page", cancel=cancel, progress=progress, id=folder,
                           seen=(cursor or {}).get("seen", []), limit=limit,
                           min_bytes=math.ceil(filters.min_bytes),
                           max_bytes=math.floor(filters.max_bytes) if math.isfinite(filters.max_bytes) else None,
                           extensions=sorted(EXTENSIONS))
        return Page([Entry(**e) for e in result["entries"]],
                    {"seen": result["seen"]}, result["done"])

    def call(self, operation, cancel=None, progress=None, entries=None, **args):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Lectura MTP cancelada")
        if os.name != "nt":
            raise OSError("Celular / MTP solo está disponible en Windows.")
        request = json.dumps(dict(operation=operation, **args), ensure_ascii=True)
        # Windows PowerShell 5.1 reads -File as ANSI unless the file has a BOM.
        # Explicit UTF-8 loading also preserves Spanish exception messages.
        script = str(Path(__file__).with_name("mtp_shell.ps1")).replace("'", "''")
        command = f"& ([scriptblock]::Create([IO.File]::ReadAllText('{script}', [Text.Encoding]::UTF8)))"
        encoded = base64.b64encode(command.encode("utf-16le")).decode("ascii")
        process = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA",
             "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
        )
        consumed = 0

        def receive(data, seconds):
            nonlocal consumed
            data = data.encode("utf-8") if isinstance(data, str) else data
            end = data.rfind(b"\n") + 1
            batch = []
            for line in data[consumed:end].splitlines():
                if line.strip():
                    batch.append(Entry(**json.loads(line.decode("utf-8").lstrip("\ufeff"))))
            consumed = end
            for offset in range(0, len(batch), 100):
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Lectura MTP cancelada")
                entries(batch[offset:offset + 100])
            if progress:
                progress(f"MTP · Explorando carpetas/archivos · {seconds:.0f} s · Puedes cancelar")
        # communicate drains both pipes; bounded operations, including COM calls.
        try:
            if entries is not None:
                output, error = communicate_streaming(
                    process, cancel=cancel, timeout=300, progress=receive, request=request)
                receive(output, 0)
            else:
                output, error = communicate(process, request, cancel, **(
                    {"progress": lambda data, seconds: progress(
                        f"MTP · {operation} en curso · {seconds:.0f} s · Puedes cancelar")}
                    if progress else {}))
        except subprocess.TimeoutExpired:
            log.exception("MTP timeout: operation=%s args=%r", operation, args)
            raise OSError(
                f"El celular no respondió en {300 if entries is not None else 60} s. Desbloquéalo y activa Transferencia "
                "de archivos. Si era un borrado, su resultado es incierto: comprueba "
                "el teléfono; no se reintenta automáticamente."
            ) from None
        if process.returncode:
            log.error("MTP operation=%s args=%r exit=%s\nstderr=%s\nstdout=%s",
                      operation, args, process.returncode, error, output)
            raise OSError(error.strip() or "Error MTP: dispositivo desconectado o sin permisos.")
        if entries is not None:
            if consumed != len(output.encode("utf-8")):
                raise OSError("Listado MTP incompleto; fragmento final sin terminar")
            return
        try:
            return json.loads(output.lstrip("\ufeff"))
        except (ValueError, TypeError):
            log.exception("Respuesta MTP inválida: operation=%s stdout=%r stderr=%r",
                          operation, output, error)
            raise OSError("Respuesta MTP inválida; consulta el registro técnico.") from None

    def list(self, folder=None, cancel=None, progress=None):
        result = self.call("list", id=folder, cancel=cancel, **(
            {"progress": progress} if progress else {}))
        return [Entry(**entry) for entry in result]

    def copy(self, entry, destination, cancel=None, progress=None):
        self.call("copy", id=entry.id, size=entry.size, modified=entry.modified,
                  destination=str(destination), cancel=cancel, **(
                      {"progress": progress} if progress else {}))

    def delete(self, entry):
        self.call("delete", id=entry.id, size=entry.size, modified=entry.modified)


class MtpSource:
    def __init__(self, bridge=None):
        self.bridge = bridge or ShellBridge()
        self.cache = tempfile.TemporaryDirectory(prefix="PhotoTinder-MTP-")
        self.last_scan = None

    def snapshot(self, folder, filters, recursive=True, stop=None, details=None):
        """Enumerate metadata once; no image is downloaded here."""
        stop = stop or threading.Event()
        errors, candidates = [], []
        seen = set()
        stats = ScanProgress(recursive=recursive)
        last_report = 0

        def report(force=False):
            nonlocal last_report
            self.last_scan = replace(stats)
            now = time.monotonic()
            if details and (force or now - last_report >= 0.1) and not stop.is_set():
                details(replace(stats))
                last_report = now

        def walk(identifier):
            if stop.is_set() or identifier in seen:
                return
            seen.add(identifier)
            stats.folders += 1
            stats.current = str(identifier)
            report(force=True)
            received_before = stats.received
            partial = False

            def listing_progress(state):
                if isinstance(state, ListingProgress):
                    stats.received = received_before + state.received
                    report(force=True)
                elif details and not stop.is_set():
                    details(state)

            try:
                options = {}
                if getattr(self.bridge, "supports_progress", False) is True and details:
                    options["progress"] = listing_progress
                entries = self.bridge.list(identifier, cancel=stop, **options)
                stats.received = max(stats.received, received_before + len(entries))
            except ListingError as exc:
                partial = stats.incomplete = True
                entries = exc.entries
                stats.received = max(stats.received, received_before + exc.received)
                errors.extend(exc.errors)
                stats.errors += len(exc.errors)
                for reason in exc.errors:
                    log.error("Enumeración incompleta: %s", reason)
                if exc.cancelled:
                    stop.set()
            except InterruptedError:
                stop.set()
                return
            except Exception as exc:
                if stop.is_set():
                    return
                log.exception("No se pudo enumerar la carpeta remota %r", identifier)
                errors.append(f"{identifier}: {exc}")
                stats.errors += 1
                stats.incomplete = True
                return
            for entry in sorted(entries, key=lambda e: e.name.casefold()):
                if stop.is_set() and not partial:
                    return
                if not entry.folder:
                    stats.files += 1
                else:
                    stats.subfolders += 1
                if entry.folder:
                    if recursive:
                        walk(entry.id)
                    else:
                        stats.skipped_folders += 1
                elif Path(entry.name).suffix.lower() not in EXTENSIONS:
                    stats.unsupported += 1
                elif not filters.min_bytes <= entry.size <= filters.max_bytes:
                    stats.weight += 1
                else:
                    candidates.append(entry)
                    stats.candidates += 1
                    stats.detected += 1
                report()

        walk(folder)
        stats.phase = ("enumeration_cancelled" if stop.is_set() else
                       "enumeration_failed" if stats.incomplete else "enumerating")
        self.last_scan = replace(stats)
        report(force=True)
        log.info("Enumeración de %s:\n%s", folder, stats.description())
        return tuple(candidates), errors

    def scan(self, folder, filters, recursive=True, stop=None, progress=None, details=None,
             candidates=None, enumeration=None):
        stop = stop or threading.Event()
        photos, errors = [], []
        if candidates is None:
            candidates, errors = self.snapshot(folder, filters, recursive, stop, details)
            stats = replace(self.last_scan)
        else:
            candidates = tuple(candidates)
            stats = (replace(enumeration, candidates=len(candidates)) if enumeration is not None
                     else ScanProgress(recursive=recursive, candidates=len(candidates)))
        last_report = 0

        def report(force=False):
            nonlocal last_report
            self.last_scan = replace(stats)
            now = time.monotonic()
            if details and (force or now - last_report >= 0.1) and not stop.is_set():
                details(replace(stats))
                last_report = now

        if stop.is_set():
            stats.phase = ("enumeration_cancelled" if stats.phase == "enumeration_cancelled"
                           and stats.received else "cancelled")
            self.last_scan = replace(stats)
            return [], errors
        report(force=True)
        root = Path(tempfile.mkdtemp(prefix="scan-", dir=self.cache.name))
        for index, entry in enumerate(candidates):
            if stop.is_set():
                break
            # Separate transfer directories prevent name collisions or partial-file reuse.
            transfer = root / f"transfer-{index}"
            transfer.mkdir(exist_ok=True)
            stats.current = entry.name
            stats.phase = "transferring"
            report(force=True)
            try:
                options = {}
                if getattr(self.bridge, "supports_progress", False) is True and details:
                    options["progress"] = lambda text: details(
                        f"Procesadas: {stats.processed}/{stats.candidates} · {text}")
                self.bridge.copy(entry, transfer, cancel=stop, **options)
                if stop.is_set():
                    break
                paths = list(transfer.iterdir())
                if len(paths) != 1 or paths[0].stat().st_size != entry.size:
                    raise OSError("Transferencia incompleta o tamaño cambiado")
                stats.phase = "validating"
                report(force=True)
                local, failures = scan(transfer, Filters(), recursive=False, stop=stop)
                if stop.is_set():
                    break
                if failures or not local:
                    raise OSError("; ".join(failures) or "Imagen no legible")
                photo = replace(local[0], size=entry.size, remote=entry)
                if filters.matches(photo):
                    # Keep only an oriented preview, not thousands of originals.
                    from PIL import ImageOps
                    preview = root / f"preview-{index}.png"
                    with Image.open(photo.path) as image:
                        image = ImageOps.exif_transpose(image)
                        if stop.is_set():
                            break
                        image.thumbnail((1600, 1600))
                        if stop.is_set():
                            break
                        image.convert("RGBA").save(preview)
                    if stop.is_set():
                        break
                    photos.append(replace(photo, path=preview))
                    stats.matched += 1
                elif (filters.ratio is not None and
                      abs(photo.width / photo.height - filters.ratio) > filters.ratio * filters.tolerance):
                    stats.ratio += 1
                else:
                    stats.other_filters += 1
            except InterruptedError:
                stop.set()
                break
            except Exception as exc:
                if stop.is_set():
                    break
                log.exception("No se pudo transferir/validar %r", entry)
                errors.append(f"{entry.id}: {exc}")
                stats.errors += 1
            finally:
                try:
                    for path in transfer.iterdir():
                        path.unlink(missing_ok=True)
                    transfer.rmdir()
                except OSError as exc:
                    errors.append(f"Caché temporal de {entry.name}: {exc}")
                    stats.errors += 1
            stats.processed += 1
            if progress and not stop.is_set():
                progress(index + 1, len(photos))
            report()
        stats.phase = "cancelled" if stop.is_set() else "done"
        self.last_scan = replace(stats)
        report(force=True)
        log.info("Análisis de %s:\n%s", folder, stats.description())
        return photos, errors

    def move_photo(self, photo, folder=None):
        if photo.remote is None:
            raise OSError("El elemento no pertenece al celular")
        folder = Path(folder) if folder is not None else quarantine_folder()
        folder.mkdir(parents=True, exist_ok=True)
        # Never use the downscaled preview as a backup. Fetch a fresh original
        # into an isolated directory, then fully decode before committing it.
        with tempfile.TemporaryDirectory(prefix=".transfer-", dir=folder) as temporary:
            transfer = Path(temporary)
            self.bridge.copy(photo.remote, transfer)
            paths = list(transfer.iterdir())
            if (len(paths) != 1 or paths[0].is_symlink() or not paths[0].is_file()
                    or paths[0].name != photo.name or paths[0].stat().st_size != photo.size):
                raise OSError("Transferencia incompleta; se conserva el original en el celular")
            valid, errors = scan(transfer, Filters(), recursive=False)
            if errors or len(valid) != 1:
                raise OSError("Transferencia no legible; se conserva el original en el celular")
            destination = publish(paths[0], folder, photo.name)
        try:
            # Both transports recheck the remote snapshot immediately before removal.
            self.bridge.delete(photo.remote)
        except Exception as exc:
            raise OSError(f"Copia conservada en {destination}; no se confirmó el retiro "
                          f"del celular: {exc}") from exc
        return destination
