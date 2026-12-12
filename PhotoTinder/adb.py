"""ADB transport. No shell on the PC; Android arguments are shell-quoted."""
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import shlex
import shutil
import subprocess

from core import EXTENSIONS
from mtp import (Entry, ListingError, ListingProgress, MtpSource, Page,
                 communicate, communicate_streaming)

log = logging.getLogger(__name__)


def identifier(serial, path):
    return json.dumps([serial, path], ensure_ascii=False)


class AdbBridge:
    supports_progress = True
    supports_paging = True
    supports_browse = True

    @staticmethod
    def browse_script(path):
        # Directory-only globs avoid stat'ing thousands of loose files before
        # the first directory is sent. Never follow symlink children.
        return (
            f"cd {shlex.quote(path)} || exit 1; "
            'for f in .[!.]*/ ..?*/ */; do f=${f%/}; '
            '[ -d "$f" ] && [ ! -L "$f" ] || continue; '
            'printf \'%s\\0%s\\0%s\\0%s\\0\' d "$f" 0 -; done; '
            'for f in .[!.]* ..?* *; do '
            '[ -f "$f" ] && [ ! -L "$f" ] || continue; '
            's=$(stat -c %s -- "$f") || exit 1; '
            'printf \'f\\0%s\\0%s\\0-\\0\' "$f" "$s"; done')

    def browse(self, folder, cancel, entries, progress=None):
        if folder is None:
            entries(self.list(cancel=cancel, progress=progress))
            return
        serial, path = self.location(folder)
        consumed = 0

        def receive(data, seconds):
            nonlocal consumed
            data = data.encode("utf-8") if isinstance(data, str) else data
            fields = data[consumed:].split(b"\0")
            count = (len(fields) - 1) // 4
            batch = []
            for i in range(count):
                kind, name, size, modified = (
                    value.decode("utf-8") for value in fields[i * 4:i * 4 + 4])
                if kind not in ("d", "f") or not name or name in (".", "..") or "/" in name or not size.isdecimal():
                    raise OSError("Registro de exploración ADB inválido")
                batch.append(Entry(identifier(serial, str(PurePosixPath(path) / name)),
                                   name, kind == "d", int(size), modified))
            consumed += sum(len(value) + 1 for value in fields[:count * 4])
            for offset in range(0, len(batch), 100):
                if cancel.is_set():
                    raise InterruptedError("Lectura ADB cancelada")
                entries(batch[offset:offset + 100])
            if progress:
                progress(f"ADB · Explorando carpetas/archivos · {seconds:.0f} s · Puedes cancelar")

        output = self.shell(serial, self.browse_script(path), cancel, progress=receive)
        receive(output, 0)
        if consumed != len(output.encode("utf-8") if isinstance(output, str) else output):
            raise OSError("Listado ADB incompleto; fragmento final sin terminar")

    def __init__(self, executable=None):
        self.executable = executable
        self.notice = ""

    def run(self, *args, cancel=None, progress=None):
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Lectura ADB cancelada")
        executable = self.executable or shutil.which("adb")
        if not executable:
            raise OSError("No se encontró adb. Instala Android SDK Platform-Tools y "
                          "añade su carpeta al PATH; reinicia PhotoTinder.")
        process = subprocess.Popen(
            [executable, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, encoding="utf-8", errors="strict",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        try:
            if progress:
                output, error = communicate_streaming(
                    process, cancel=cancel, timeout=300, progress=progress)
            else:
                output, error = communicate(process, cancel=cancel, timeout=300)
        except subprocess.TimeoutExpired as exc:
            log.exception("ADB timeout: args=%r", args)
            failure = OSError("ADB no respondió en 300 s. Si era un borrado, el resultado "
                              "es incierto: comprueba el teléfono; no se reintenta.")
            failure.output = exc.output or b""
            failure.stderr = exc.stderr or b""
            raise failure from exc
        if process.returncode:
            log.error("ADB args=%r exit=%s stdout=%r stderr=%r",
                      args, process.returncode, output, error)
            failure = OSError(error.strip() or "Error ADB sin detalle.")
            failure.output, failure.stderr = output, error
            raise failure
        if cancel is not None and cancel.is_set():
            failure = InterruptedError("Lectura ADB cancelada")
            failure.output, failure.stderr = output, error
            raise failure
        return output

    @staticmethod
    def location(value):
        serial, path = json.loads(value)
        if not serial or not isinstance(path, str) or not path.startswith("/") or "\0" in path:
            raise ValueError("Identificador ADB inválido")
        return serial, path

    def shell(self, serial, script, cancel=None, progress=None):
        options = {"progress": progress} if progress else {}
        return self.run("-s", serial, "shell", script, cancel=cancel, **options)

    def page(self, folder, cursor, limit, filters, cancel, progress=None):
        return self.list(folder, cancel, progress, _page=(cursor, limit, filters))

    @staticmethod
    def page_script(path, cursor, limit, filters):
        if not isinstance(limit, int) or limit < 1:
            raise ValueError("Límite de lote inválido")
        group, after = (cursor["group"], cursor["name"]) if cursor else (0, "")
        if group not in (0, 1, 2) or not isinstance(after, str) or "\0" in after or "/" in after:
            raise ValueError("Cursor ADB inválido")
        patterns = "|".join("*." + "".join(f"[{c}{c.upper()}]" for c in ext[1:])
                            for ext in sorted(EXTENSIONS))
        weight = f'[ "$s" -ge {math.ceil(filters.min_bytes)} ]'
        if math.isfinite(filters.max_bytes):
            weight += f' && [ "$s" -le {math.floor(filters.max_bytes)} ]'
        # Glob groups have a fixed order; within each group LC_ALL=C supplies
        # bytewise keyset ordering. Removing earlier files cannot shift a cursor.
        return (
            f"LC_ALL=C; export LC_ALL; cd {shlex.quote(path)} || exit 1; "
            f"after={shlex.quote(after)}; ag={group}; n=0; "
            'for g in 0 1 2; do [ "$g" -lt "$ag" ] && continue; '
            'case "$g" in 0) set -- .[!.]*;; 1) set -- ..?*;; 2) set -- *;; esac; '
            'for f do '
            '[ "$g" -eq "$ag" ] && { [ "$f" = "$after" ] || [ "$after" \\> "$f" ]; } && continue; '
            '[ -e "$f" ] || continue; [ -L "$f" ] && continue; '
            'if [ -d "$f" ]; then printf \'%s\\0%s\\0%s\\0%s\\0\' "$g:d" "$f" 0 -; continue; fi; '
            '[ -f "$f" ] || continue; '
            f'case "$f" in {patterns}) ;; '
            '*) printf \'%s\\0%s\\0%s\\0%s\\0\' "$g:f" "$f" 0 -; continue;; esac; '
            'if meta=$(stat -c "%s %Y" -- "$f" 2>&1); then '
            's=${meta%% *}; m=${meta#* }; '
            'printf \'%s\\0%s\\0%s\\0%s\\0\' "$g:f" "$f" "$s" "$m"; '
            f'if {weight}; then n=$((n+1)); [ "$n" -ge {limit} ] && exit 0; fi; '
            'else printf \'%s\\0%s\\0%s\\0%s\\0\' "$g:e" "$f" 0 "$meta"; fi; '
            'done; done; printf \'z\\0\\0\\0\\0\'')

    def list(self, folder=None, cancel=None, progress=None, _page=None):
        if folder is None:
            self.notice = ""
            output = self.run("devices", "-l", cancel=cancel, **(
                {"progress": lambda data, seconds: progress(
                    f"Detectando dispositivos ADB · {seconds:.0f} s · Puedes cancelar")}
                if progress else {}))
            devices, blocked = [], []
            for line in output.splitlines():
                if cancel is not None and cancel.is_set():
                    raise InterruptedError("Lectura ADB cancelada")
                parts = line.split()
                if len(parts) < 2 or parts[0] == "List" or line.startswith("*"):
                    continue
                serial, state = parts[:2]
                if state == "device":
                    model = next((p[6:] for p in parts[2:] if p.startswith("model:")), serial)
                    devices.append(Entry(identifier(serial, "/sdcard"), model + " · " + serial, True))
                else:
                    blocked.append(f"{serial}: {state}")
            if blocked:
                # Do not silently hide unauthorized/offline devices.
                self.notice = ("Dispositivos ADB no disponibles: " + ", ".join(blocked) +
                               ". Desbloquéalo y acepta la huella RSA de Depuración USB; "
                               "si está offline, reconecta el cable.")
                if not devices:
                    raise OSError(self.notice)
            return devices
        serial, path = self.location(folder)
        # NUL-delimited records preserve spaces, tabs, Unicode and newlines.
        # Follow /sdcard itself (Android alias), but never descend symlink children.
        script = (
            f"cd {shlex.quote(path)} || exit 1; "
            "for f in .[!.]* ..?* *; do "
            '[ -e "$f" ] || continue; [ -L "$f" ] && continue; '
            'if [ -d "$f" ]; then printf \'%s\\0%s\\0%s\\0%s\\0\' d "$f" 0 -; '
            'elif [ -f "$f" ]; then '
            'if meta=$(stat -c "%s %Y" -- "$f" 2>&1); then '
            's=${meta%% *}; m=${meta#* }; '
            'printf \'f\\0%s\\0%s\\0%s\\0\' "$f" "$s" "$m"; '
            'else printf \'%s\\0%s\\0%s\\0%s\\0\' e "$f" 0 "$meta"; fi; fi; done')
        if _page is not None:
            script = self.page_script(path, *_page)
        def reading(data, seconds):
            delimiter = b"\0" if isinstance(data, bytes) else "\0"
            candidates = 0
            if _page is not None:
                parts = data.decode("utf-8", errors="replace").split("\0") if isinstance(data, bytes) else data.split("\0")
                filters = _page[2]
                for i in range((len(parts) - 1) // 4):
                    kind, name, size, _ = parts[i * 4:i * 4 + 4]
                    if (kind.endswith(":f")
                            and Path(name).suffix.lower() in EXTENSIONS and size.isdecimal()
                            and filters.min_bytes <= int(size) <= filters.max_bytes):
                        candidates += 1
            progress(ListingProgress(data.count(delimiter) // 4, seconds, candidates))
        failure = None
        try:
            # Stream also without a GUI callback, so all callers retain partial output.
            output = self.shell(serial, script, cancel, progress=reading if progress else lambda *_: None)
        except Exception as exc:
            failure = exc
            output = getattr(exc, "output", b"") or b""
        data = output.encode("utf-8") if isinstance(output, str) else output
        fields = data.split(b"\0")
        count = (len(fields) - 1) // 4
        entries, errors = [], []
        next_cursor, done = None, False
        if failure is not None:
            errors.append(f"{path}: {type(failure).__name__}: {failure}")
            stderr = getattr(failure, "stderr", b"") or b""
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            if stderr.strip() and stderr.strip() not in str(failure):
                errors.append(f"{path}: stderr ADB: {stderr.strip()}")
        if fields[-1] or (len(fields) - 1) % 4:
            errors.append(f"{path}: Listado ADB incompleto; {count} registros completos; "
                          f"fragmento final: {fields[count * 4:]!r}")
        for i in range(count):
            raw = fields[i * 4:i * 4 + 4]
            location = f"{path} / nombre en bytes {raw[1]!r}"
            try:
                kind, name, size, modified = (part.decode("utf-8") for part in raw)
                if _page is not None:
                    if kind == "z":
                        done = True
                        continue
                    group, kind = kind.split(":", 1)
                    if group not in ("0", "1", "2"):
                        raise ValueError("Grupo de cursor inválido")
                    next_cursor = {"group": int(group), "name": name}
                location = str(PurePosixPath(path) / name)
                if not name or name in (".", "..") or "/" in name:
                    raise ValueError("Nombre ADB inválido")
                if kind == "e":
                    raise OSError(f"stat: {modified}")
                if kind not in ("d", "f") or not size.isdecimal():
                    raise ValueError(f"Registro ADB inválido: {raw!r}")
                entries.append(Entry(identifier(serial, location), name, kind == "d", int(size), modified))
            except (ValueError, OSError) as exc:
                errors.append(f"{location}: {type(exc).__name__}: {exc}")
        cancelled = isinstance(failure, InterruptedError) or (cancel is not None and cancel.is_set())
        if errors or cancelled:
            if cancelled and not errors:
                errors.append(f"{path}: Lectura cancelada")
            message = (f"{path}\nListado {'cancelado' if cancelled else 'incompleto'} · "
                       f"Recibidos: {count} · Recuperados: {len(entries)}\n" + "\n".join(errors))
            logger = log.warning if cancelled else log.error
            logger("%s", message)
            raise ListingError(message, entries, errors, count, cancelled) from failure
        return Page(entries, next_cursor, done) if _page is not None else entries

    def check_script(self, entry):
        serial, path = self.location(entry.id)
        if entry.folder or PurePosixPath(path).name != entry.name:
            raise OSError("No es un archivo ADB válido")
        q = shlex.quote(path)
        check = (f'[ ! -L {q} ] && [ -f {q} ] && '
                 f'[ "$(stat -c %s -- {q})" = {shlex.quote(str(entry.size))} ] && '
                 f'[ "$(stat -c %Y -- {q})" = {shlex.quote(entry.modified)} ] || '
                 "{ echo 'El archivo cambió o no está disponible; no se toca' >&2; exit 1; }; ")
        return serial, path, check

    def copy(self, entry, destination, cancel=None, progress=None):
        # Android permits characters that Windows treats as separators or drive
        # syntax. Never let a remote name escape its transfer directory.
        name = Path(entry.name)
        if (name.name != entry.name or entry.name in ("", ".", "..")
                or (os.name == "nt" and (
                    any(c in entry.name for c in '<>:"/\\|?*')
                    or entry.name.endswith((".", " "))))):
            raise OSError("Nombre remoto incompatible con el sistema de archivos del PC")
        serial, path, check = self.check_script(entry)
        options = {"progress": lambda data, seconds: progress(
            f"Descargando/comprobando {entry.name} · {seconds:.0f} s · Puedes cancelar")} if progress else {}
        self.shell(serial, check, cancel=cancel, **options)
        # argv, not a local shell; remote paths are absolute.
        self.run("-s", serial, "pull", path, str(Path(destination) / entry.name),
                 cancel=cancel, **options)
        self.shell(serial, check, cancel=cancel, **options)

    def delete(self, entry):
        serial, path, check = self.check_script(entry)
        q = shlex.quote(path)
        self.shell(serial, check + f"rm -- {q} && "
                   f"if [ -e {q} ] || [ -L {q} ]; then "
                   "echo 'El teléfono no confirmó el borrado' >&2; exit 1; fi")


class AdbSource(MtpSource):
    """Share validation, filters and preview cache; only the transport differs."""
    def __init__(self, bridge=None):
        super().__init__(bridge or AdbBridge())
