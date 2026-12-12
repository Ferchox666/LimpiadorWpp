"""PhotoTinder: local, keyboard-first desktop image review."""
import math
import logging
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont
from pathlib import Path
from types import SimpleNamespace
import warnings
from dataclasses import replace

from PIL import Image, ImageOps, ImageTk

from core import Filters, Review, scan
from mtp import MtpSource
from adb import AdbSource
from device_picker import DevicePicker, LocalBridge
from theme import PANEL, CARD, TEXT, MUTED, RATIOS, apply_theme
import checkpoint
from quarantine import QuarantineSession
from paging import Enumerator, LocalPager
from prefetch import BackgroundBridge, DeviceGate


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("PhotoTinder · Carpetas locales y celular")
        self.mtp_source = None
        self.review_source = None
        self.mtp_folder = None
        self.device_mode = "MTP"
        self.geometry("1120x880")
        self.minsize(880, 760)
        apply_theme(self)
        self.events = queue.Queue()
        self.decode_slots = threading.Semaphore(2)
        self.stop = threading.Event()
        self.review = None
        self.busy = False
        self.generation = 0
        self.screen = ""
        self.error_log = []
        self.scan_report = None
        self.active_scan_source = None
        self.listing_notice = ""
        self.cancelled_scan_token = None
        self.cancel_return_generation = None
        self.batch_files = None
        self.batch_offset = 0
        self.batch_size = 500
        self.start_index = 1
        self.resume_candidates = None
        self.enumeration_state = None
        self.enumeration_complete = True
        self.prefetch = None
        self.device_gate = DeviceGate()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Right>", lambda _: self.decide(True))
        self.bind("<Left>", lambda _: self.decide(False))
        self.after(80, self.poll)
        self.folder_screen()

    def clear(self, screen):
        if getattr(self, "preview_timer", None) is not None:
            self.after_cancel(self.preview_timer)
            self.preview_timer = None
        self.screen = screen
        self.generation += 1
        for widget in self.winfo_children():
            widget.destroy()
        compact = screen == "review"
        self.body = ttk.Frame(self, style="Round.TFrame", padding=12 if compact else 24)
        self.body.pack(fill="both", expand=True, padx=8 if compact else 18, pady=8 if compact else 18)
        ttk.Label(self.body, text="PhotoTinder · Revisión" if compact else "PhotoTinder",
                  style="Review.Title.TLabel" if compact else "Title.TLabel").pack(anchor="w")
        if not compact:
            ttk.Label(self.body, text="Menos ruido. Más recuerdos.", style="Muted.TLabel").pack(anchor="w", pady=(0, 8))

    def folder_screen(self):
        self.cancel_prefetch()
        self.batch_files = None
        self.batch_offset = 0
        self.start_index = 1
        self.resume_candidates = None
        self.listing_notice = ""
        self.enumeration_state = None
        self.enumeration_complete = True
        self.review = None
        self.scan_report = None
        if self.review_source is not None:
            self.review_source.cache.cleanup()
            self.review_source = None
        self.mtp_folder = None
        if self.mtp_source is not None:
            self.mtp_source.cache.cleanup()
            self.mtp_source = None
        self.clear("folder")
        ttk.Label(self.body, text="1 · Elige cualquier carpeta de imágenes", font=("Segoe UI", 16)).pack(pady=(40, 20))
        self.folder = tk.StringVar()
        ttk.Entry(self.body, textvariable=self.folder).pack(fill="x", pady=(8, 12))
        row = ttk.Frame(self.body)
        row.pack(fill="x", pady=(0, 12))
        ttk.Button(row, text="Carpeta local…", command=self.choose_folder).pack(side="left")
        ttk.Button(row, text="Celular / MTP…", command=self.choose_mtp).pack(side="left", padx=10)
        ttk.Button(row, text="Android / ADB…", command=self.choose_adb).pack(side="left")
        ttk.Button(self.body, text="Reanudar progreso guardado…",
                   command=self.restore_progress).pack(anchor="w", pady=6)
        self.recursive = tk.BooleanVar(value=False)
        ttk.Checkbutton(self.body, text="Incluir subcarpetas (no se siguen enlaces simbólicos)", variable=self.recursive).pack(anchor="w", pady=10)
        card = ttk.Frame(self.body, style="Card.TFrame", padding=18)
        card.pack(fill="x", pady=20)
        ttk.Label(card, style="Card.TLabel", text="Tus imágenes se quedan contigo",
                  font=("Segoe UI", 12, "bold")).pack(anchor="w")
        ttk.Label(card, style="Card.TLabel", text="JPG · JPEG · PNG · WEBP · BMP · GIF · TIFF · ICO\n"
                  "Todo se procesa localmente. Los descartes se mueven a una carpeta numerada\n"
                  "Papelera_PhotoTinder_001, 002… en tu Escritorio; nunca se mezclan sesiones.",
                  wraplength=740).pack(anchor="w", pady=(8, 0))
        ttk.Button(self.body, text="Siguiente → Filtros opcionales", style="Primary.TButton",
                   command=self.filter_screen).pack(anchor="e")

    def choose_folder(self):
        def chosen(path, _label):
            self.mtp_folder = None
            self.folder.set(path)
        DevicePicker(self, SimpleNamespace(bridge=LocalBridge()), "Local", chosen)

    def choose_mtp(self):
        self.choose_device("MTP")

    def choose_adb(self):
        self.choose_device("ADB")

    def choose_device(self, mode):
        source = AdbSource() if mode == "ADB" else MtpSource()

        def chosen(identifier, label):
            if self.mtp_source is not None:
                self.mtp_source.cache.cleanup()
            self.mtp_source = source
            self.device_mode = mode
            self.mtp_folder = identifier
            self.folder.set(mode + ": " + label)

        dialog = DevicePicker(self, source, mode, chosen)
        # A cancelled selector must not change the previously selected backend.
        dialog.bind("<Destroy>", lambda event: source.cache.cleanup()
                    if event.widget is dialog and self.mtp_source is not source else None)

    def filter_screen(self):
        is_mtp = self.mtp_folder is not None and self.folder.get().startswith(("MTP: ", "ADB: "))
        self.root_folder = self.folder.get() if is_mtp else Path(self.folder.get()).expanduser()
        if not is_mtp:
            self.mtp_folder = None
        if not is_mtp and (not self.folder.get().strip() or not self.root_folder.is_dir()):
            messagebox.showerror("Carpeta", "Selecciona una carpeta válida.")
            return
        self.include_subfolders = self.recursive.get()
        self.clear("filters")
        actions = ttk.Frame(self.body)
        actions.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Button(actions, text="← Cambiar carpeta", command=self.folder_screen).pack(side="left")
        ttk.Button(actions, text="Analizar y comenzar →", style="Primary.TButton",
                   command=self.start_scan).pack(side="right")
        # Only the filter content scrolls; navigation stays accessible at all sizes.
        area = ttk.Frame(self.body)
        area.pack(fill="both", expand=True)
        canvas = tk.Canvas(area, background=PANEL, highlightthickness=0, borderwidth=0)
        scrollbar = ttk.Scrollbar(area, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        content = ttk.Frame(canvas)
        window = canvas.create_window(0, 0, window=content, anchor="nw")
        content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        ttk.Label(content, text="2 · Parámetros opcionales", font=("Segoe UI", 16, "bold")).pack(anchor="w", pady=16)
        ttk.Label(content, text=str(self.root_folder), wraplength=740, style="Muted.TLabel").pack(anchor="w")
        ttk.Label(content, text=("Ámbito: carpeta elegida y todas sus subcarpetas."
                                if self.include_subfolders else
                                "Ámbito: solo la carpeta elegida, sin subcarpetas."),
                  style="Muted.TLabel").pack(anchor="w", pady=(8, 0))
        self.filter_notice = ttk.Label(content, text="", style="Muted.TLabel", wraplength=740)
        self.filter_notice.pack(anchor="w")
        ttk.Label(content, text="Campos vacíos o «Cualquiera»: sin filtro. Todos los filtros se combinan.").pack(anchor="w", pady=12)
        form = ttk.Frame(content)
        form.pack(fill="x")
        self.fields = {}

        def field(key, label, row, default=""):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="w", pady=7)
            value = tk.StringVar(value=default)
            ttk.Entry(form, textvariable=value, width=24).grid(row=row, column=1, sticky="w", padx=16)
            self.fields[key] = value

        field("min_size", "Peso mínimo", 0)
        field("max_size", "Peso máximo", 1)
        self.unit = tk.StringVar(value="MB")
        ttk.Combobox(form, textvariable=self.unit, values=["KB", "MB"], state="readonly", width=6).grid(row=0, column=2)
        ttk.Label(form, text="Unidad para ambos pesos (1024)").grid(row=1, column=2, sticky="w")
        self.orientation = tk.StringVar(value="Cualquiera")
        ttk.Label(form, text="Orientación").grid(row=2, column=0, sticky="w", pady=7)
        ttk.Combobox(form, textvariable=self.orientation, values=["Cualquiera", "Horizontal", "Vertical", "Cuadrada"], state="readonly").grid(row=2, column=1, padx=16, sticky="w")
        ttk.Label(form, text="Relación de aspecto", style="TLabel").grid(row=3, column=0, sticky="w", pady=7)
        self.fields["ratio"] = tk.StringVar(value="Cualquiera")
        self.ratio_combo = ttk.Combobox(form, textvariable=self.fields["ratio"],
                                       values=RATIOS, width=22)
        self.ratio_combo.grid(row=3, column=1, padx=16, sticky="w")
        ttk.Label(form, text="O escribe una relación / decimal",
                  style="Muted.TLabel").grid(row=3, column=2, sticky="w")
        field("tolerance", "Tolerancia relativa de relación (%)", 4, "3")
        field("min_w", "Ancho mínimo (píxeles)", 5)
        field("max_w", "Ancho máximo (píxeles)", 6)
        field("min_h", "Alto mínimo (píxeles)", 7)
        field("max_h", "Alto máximo (píxeles)", 8)
        field("batch_size", "Imágenes por lote", 9, str(self.batch_size))
        field("start_index", "Empezar desde el N.º", 10, str(self.start_index))
        ttk.Label(content, text="1 empieza al principio; 300 salta las primeras 299 candidatas "
                  "(formato y peso admitidos, antes de evaluar dimensiones/relación).\n"
                  "Se usa el orden de enumeración del modo elegido, con el ámbito actual de subcarpetas. "
                  "No es el número mostrado por la galería.\n"
                  "Si retiraste o añadiste archivos, los números pueden cambiar. Para retomar sin "
                  "desplazamientos, usa «Guardar progreso» y «Reanudar progreso guardado».",
                  wraplength=740, style="Muted.TLabel").pack(anchor="w", pady=8)
        ttk.Label(content, text="La orientación respeta EXIF. Cuadrada exige ancho = alto.\nPara cuadrados aproximados, usa relación 1:1 con tolerancia y orientación Cualquiera.",
                  wraplength=740, style="Muted.TLabel").pack(anchor="w", pady=14)

    def parse_filters(self):
        def number(key, default, integer=False):
            text = self.fields[key].get().strip().replace(",", ".")
            value = float(text) if text else default
            if text and (not math.isfinite(value) or value < 0 or (integer and not value.is_integer())):
                raise ValueError("Usa números positivos (o cero), y píxeles enteros.")
            return value

        factor = 1024 if self.unit.get() == "KB" else 1024 ** 2
        ratio_text = self.fields["ratio"].get().strip().replace(",", ".")
        ratio = None
        if ratio_text and ratio_text.casefold() != "cualquiera":
            parts = ratio_text.split(":")
            if len(parts) > 2:
                raise ValueError("Relación inválida.")
            values = [float(p) for p in parts]
            if any(not math.isfinite(v) or v <= 0 for v in values):
                raise ValueError("La relación debe ser mayor que cero.")
            ratio = values[0] / values[1] if len(values) == 2 else values[0]
            if not math.isfinite(ratio) or ratio <= 0:
                raise ValueError("La relación debe ser positiva y finita.")
        result = Filters(
            min_bytes=number("min_size", 0) * factor,
            max_bytes=number("max_size", math.inf) * factor,
            orientation=self.orientation.get(), ratio=ratio,
            tolerance=number("tolerance", 3) / 100,
            min_width=number("min_w", 0, True), max_width=number("max_w", math.inf, True),
            min_height=number("min_h", 0, True), max_height=number("max_h", math.inf, True),
        )
        for low, high in [(result.min_bytes, result.max_bytes), (result.min_width, result.max_width), (result.min_height, result.max_height)]:
            if low > high:
                raise ValueError("El mínimo no puede superar al máximo.")
        return result

    def start_scan(self, next_batch=False, resume_current=False, background=False):
        if next_batch:
            if not background and (self.busy or (not resume_current and (
                    not self.has_next_batch() or self.review.pending
                    or self.review.index < len(self.review.photos)))):
                return
            filters = self.scan_filters
            offset = self.batch_offset if resume_current else self.batch_offset + self.batch_size
        else:
            self.cancel_prefetch()
            try:
                filters = self.parse_filters()
                size = int(self.fields["batch_size"].get())
                if size < 1:
                    raise ValueError("El tamaño de lote debe ser un entero mayor que cero.")
                start_index = int(self.fields["start_index"].get())
                if start_index < 1:
                    raise ValueError("«Empezar desde» debe ser un entero mayor o igual a 1.")
            except (ValueError, ZeroDivisionError) as exc:
                messagebox.showerror("Revisa los filtros", str(exc))
                return
            self.batch_size = size
            self.start_index = start_index
            self.scan_filters = filters
            self.batch_files = None
            self.batch_offset = offset = 0
            self.enumeration_state = None
            self.enumeration_complete = False
        if not next_batch and self.mtp_folder and not messagebox.askokcancel(
                f"{self.device_mode}: mover a cuarentena",
                "Las imágenes descartadas se mueven a una nueva carpeta numerada "
                "Papelera_PhotoTinder_001, 002… en el Escritorio, exclusiva de esta revisión.\n\n"
                "Las últimas 5 se pueden rescatar. Al marcar una sexta, la más antigua "
                "se transfiere y verifica antes de retirarla del teléfono. "
                "Concluir permite mover también las pendientes.\n\n"
                "Si falla la transferencia, el original se conserva. "
                "Puedes recuperar las imágenes desde la carpeta de cuarentena."):
            return
        if not next_batch:
            self.scan_settings = ({key: value.get() for key, value in self.fields.items()},
                                  self.unit.get(), self.orientation.get())
            self.listing_notice = ""
        if not background:
            self.scanning_next_batch = next_batch
        # Capture all inputs and allocate a separate cache per run. An old,
        # cancelled worker must never read a new run's Event or delete its previews.
        job = self.prefetch if next_batch and not resume_current and not background else None
        stop = job.stop if job is not None else threading.Event()
        source = (MtpSource(BackgroundBridge(self.mtp_source.bridge, self.device_gate))
                  if self.mtp_folder and job is None else None)
        if not background:
            self.stop = stop
            self.active_scan_source = job.source if job is not None else source
        folder = self.mtp_folder or self.root_folder
        recursive = self.include_subfolders
        files = self.batch_files
        batch_size = self.batch_size
        start_index = self.start_index
        resumed = self.resume_candidates if resume_current else None
        cursor_state = self.enumeration_state
        exhausted = self.enumeration_complete
        if background:
            job = SimpleNamespace(stop=stop, source=source, result=None, waiting=None,
                                  offset=offset, done=threading.Event(), completed=None)
            self.prefetch = job
            token = None
        else:
            self.scan_report = None
            if job is not None and job.result is not None:
                # Keep the current screen painted until the ready result is adopted.
                self.screen = "scan"
                self.generation += 1
            else:
                self.clear("scan")
                scope = "Incluye subcarpetas" if recursive else "Solo la carpeta elegida"
                ratio = self.scan_settings[0]["ratio"]
                ttk.Label(self.body, text=f"Analizando · {scope} · Relación: {ratio or 'Cualquiera'}",
                          font=("Segoe UI", 14, "bold"), wraplength=840).pack(anchor="w", pady=20)
                self.status = ttk.Label(self.body, text="Preparando el siguiente lote…" if job else
                                        "Leyendo la carpeta…", wraplength=840)
                self.status.pack(anchor="w", fill="x", pady=20)
                self.batch_label = ttk.Label(self.body, text="Detectando imágenes para organizar los lotes…",
                                             wraplength=840)
                self.batch_label.pack(anchor="w", pady=8)
                bar = ttk.Progressbar(self.body, mode="indeterminate")
                bar.pack(fill="x")
                bar.start()
                ttk.Button(self.body, text="Cancelar análisis", command=self.cancel_scan).pack(pady=20)
            token = self.generation
            if job is not None:
                job.waiting = token
                if job.result is not None:
                    self.prefetch = None
                    self.events.put(("scanned", (token, *job.result)))
                return

        def work():
            photos, errors, error = [], [], None
            frozen = files
            enumeration = None
            proposed_state, complete = cursor_state, exhausted
            try:
                def detail(state):
                    if source is not None and hasattr(state, "phase"):
                        source.last_scan = state
                    if not background:
                        self.events.put(("progress", (token, state)))
                if frozen is None or (next_batch and not resume_current and not exhausted):
                    pager = source.bridge if source is not None else LocalPager()
                    enumerator = Enumerator(pager, folder, filters, recursive, cursor_state)
                    if frozen is None and start_index > 1:
                        errors.extend(enumerator.skip(start_index - 1, stop, detail))
                    chunk = ()
                    if not stop.is_set() and not enumerator.stats.incomplete:
                        chunk, failures = enumerator.take(batch_size, stop, detail)
                        errors.extend(failures)
                    enumeration = enumerator.stats
                    proposed_state = enumerator.state
                    complete = not proposed_state["folders"]
                    chunk = chunk if source is not None else tuple(Path(e.id) for e in chunk)
                    frozen = tuple(frozen or ()) + tuple(chunk)
                if not stop.is_set() and not (enumeration and enumeration.incomplete):
                    batch = tuple(frozen[offset:offset + batch_size]) if resumed is None else resumed
                    if not background and batch:
                        self.events.put(("batch", (token, offset,
                                                   min(batch_size, len(frozen) - offset),
                                                   len(frozen) if complete else -1)))
                    if source is not None:
                        photos, failures = source.scan(
                            folder, filters, recursive, stop,
                            details=detail, candidates=batch, enumeration=enumeration)
                    else:
                        def local_progress(n, m):
                            if enumeration is not None:
                                enumeration.phase = "validating"
                                enumeration.processed, enumeration.matched = n, m
                                detail(replace(enumeration))
                            else:
                                detail((n, m))
                        photos, failures = scan(
                            folder, filters, recursive, stop,
                            local_progress, paths=batch)
                        if enumeration is not None:
                            enumeration.phase = "cancelled" if stop.is_set() else "done"
                            enumeration.errors += len(failures)
                    errors.extend(failures)
            except Exception as exc:
                if not stop.is_set():
                    logging.getLogger(__name__).exception("Error de análisis")
                    error = str(exc)
            finally:
                result_source = source
                report = source.last_scan if source is not None else enumeration
                if report is not None:
                    logging.getLogger(__name__).info("Resultado de carga %s:\n%s\n%s",
                        folder, report.description(), "\n".join(errors))
                elif errors:
                    logging.getLogger(__name__).error("Incidencias de análisis %s:\n%s",
                                                       folder, "\n".join(errors))
                if stop.is_set() and source is not None:
                    try:
                        source.cache.cleanup()
                        result_source = None
                    except OSError:
                        logging.getLogger(__name__).exception("No se pudo limpiar la caché cancelada")
                result = (photos, errors, error, result_source,
                          frozen, offset, report, proposed_state, complete)
                if background:
                    job.completed = result
                    job.done.set()
                self.events.put(("prefetched", (job, result)) if background else
                                ("scanned", (token, *result)))
        threading.Thread(target=work, daemon=True).start()

    def cancel_prefetch(self):
        job = self.prefetch
        self.prefetch = None
        if job is not None:
            job.stop.set()
            def cleanup():
                job.done.wait()
                if job.completed[3] is not None:
                    try:
                        job.completed[3].cache.cleanup()
                    except OSError:
                        logging.getLogger(__name__).exception("No se pudo limpiar la precarga")
            threading.Thread(target=cleanup, daemon=True).start()

    def prepare_next_batch(self):
        if self.prefetch is None and self.has_next_batch():
            self.start_scan(next_batch=True, background=True)
        self.update_prefetch_status()

    def update_prefetch_status(self):
        if self.screen not in ("review", "summary"):
            return
        job = self.prefetch
        text = "Sin más imágenes" if not self.has_next_batch() else "Siguiente lote: pendiente"
        if job is not None:
            text = f"Preparando lote {job.offset // self.batch_size + 1} en segundo plano…"
            if job.result is not None:
                photos, errors, error, source, frozen, offset, report, cursor, complete = job.result
                if error or (report is not None and report.incomplete):
                    text = "Siguiente lote: error de preparación (ver al continuar)"
                elif complete and len(frozen) <= offset:
                    text = "Sin más imágenes"
                else:
                    text = f"Siguiente lote: listo · {len(photos)} coincidencias"
        if getattr(self, "prefetch_label", None) is not None and self.prefetch_label.winfo_exists():
            self.prefetch_label.config(text=text)

    def move_remote_photo(self, photo, folder=None):
        with self.device_gate.slot(priority=True):
            return self.mtp_source.move_photo(photo, folder=folder)

    @staticmethod
    def release_scan_source(source):
        # Deleting hundreds of previews must not block Tk after a cancellation.
        def cleanup():
            try:
                source.cache.cleanup()
            except OSError:
                logging.getLogger(__name__).exception("No se pudo limpiar la caché del análisis")
        threading.Thread(target=cleanup, daemon=True).start()

    def cancel_scan(self):
        if self.screen != "scan":
            return
        report = self.active_scan_source.last_scan if self.active_scan_source is not None else None
        last_progress = report.description() if report is not None else self.status.cget("text")
        logging.getLogger(__name__).info("Cancelación solicitada en %s:\n%s",
                                         self.root_folder, last_progress)
        self.cancelled_scan_token = self.generation
        self.stop.set()
        self.cancel_prefetch()
        if self.scanning_next_batch:
            self.summary_screen(self.review)
            self.cancel_notice = ttk.Label(
                self.body, text="Carga cancelada. Progreso alcanzado:\n" + last_progress, wraplength=840)
            self.cancel_notice.pack(anchor="w", before=self.summary_log)
            self.cancel_return_generation = self.generation
            return
        values, unit, orientation = self.scan_settings
        # Return immediately; the worker kills its own active read/pull and
        # cleans only its private cache. Generation checks discard late events.
        self.filter_screen()
        for key, value in values.items():
            self.fields[key].set(value)
        self.unit.set(unit)
        self.orientation.set(orientation)
        self.filter_notice.config(text="Análisis cancelado. No se movió ni borró ningún archivo. "
                                       "Puedes ajustar los filtros y volver a intentarlo.\n"
                                       "Progreso alcanzado antes de cancelar:\n" + last_progress)
        self.cancel_return_generation = self.generation

    def poll(self):
        try:
            # Yield to Tk input even if a very fast scan produces a large queue.
            for _ in range(100):
                kind, data = self.events.get_nowait()
                if kind == "prefetched":
                    job, result = data
                    if job is not self.prefetch or job.stop.is_set():
                        continue
                    job.result = result
                    if job.waiting is not None:
                        self.prefetch = None
                        self.events.put(("scanned", (job.waiting, *result)))
                    else:
                        self.update_prefetch_status()
                elif kind == "batch":
                    token, offset, count, total = data
                    if self.screen == "scan" and token == self.generation:
                        self.batch_label.config(text=self.batch_description(offset, count, total))
                elif kind == "progress":
                    token, state = data
                    if self.screen != "scan" or token != self.generation or self.stop.is_set():
                        continue
                    self.status.config(text=state.description() if hasattr(state, "description") else
                                       state if isinstance(state, str) else
                                       f"Imágenes procesadas en el lote: {state[0]} · Coinciden: {state[1]}")
                elif kind == "scanned":
                    token, photos, errors, error, source, frozen, offset, report, cursor, complete = data
                    if self.screen != "scan" or token != self.generation:
                        if (report is not None and token == self.cancelled_scan_token
                                and self.generation == self.cancel_return_generation):
                            # The killed reader may recover additional complete
                            # records after the immediate return to the UI.
                            text = ("Análisis cancelado. No se movió ni borró ningún archivo.\n"
                                    "Progreso final alcanzado:\n" + report.description())
                            if errors:
                                text += "\n\n" + "\n".join(errors[:10])
                            if self.screen == "filters":
                                self.filter_notice.config(text=text)
                            elif self.screen == "summary":
                                self.cancel_notice.config(text=text)
                        if source is not None:
                            self.release_scan_source(source)
                        continue
                    if self.stop.is_set():
                        if source is not None:
                            self.release_scan_source(source)
                        self.cancel_scan()
                        continue
                    self.scan_report = report
                    if report is not None and report.phase == "enumeration_failed":
                        if source is not None:
                            self.release_scan_source(source)
                        self.partial_files = frozen[offset:]
                        self.partial_prefix = frozen[:offset]
                        self.partial_offset = offset
                        self.error_log = (self.error_log if self.scanning_next_batch else []) + errors
                        self.enumeration_error_screen(report, errors)
                        continue
                    if error:
                        if source is not None:
                            self.release_scan_source(source)
                        messagebox.showerror("Error de análisis", self.diagnostic_text(report, [error] + errors))
                        if self.scanning_next_batch:
                            self.summary_screen(self.review)
                        else:
                            self.folder_screen()
                        continue
                    if self.review_source is not None:
                        self.release_scan_source(self.review_source)
                    self.review_source = source
                    reached_end = complete and len(frozen) <= offset and self.scanning_next_batch
                    self.batch_files = frozen
                    if not reached_end:
                        self.batch_offset = offset
                    self.enumeration_state = cursor
                    self.enumeration_complete = complete
                    self.resume_candidates = None
                    self.error_log = (self.error_log if self.scanning_next_batch else []) + errors
                    if reached_end:
                        messagebox.showinfo("Fin de la carpeta",
                                             "No quedan más candidatas. Todos los lotes están completos.")
                        self.summary_screen(self.review)
                        continue
                    if self.scanning_next_batch and self.review is not None:
                        self.review.photos = photos
                        self.review.index = 0
                    else:
                        self.review = Review(photos, move_photo=(
                            self.move_remote_photo if self.mtp_folder else None))
                    if not photos:
                        diagnostic = self.diagnostic_text(self.scan_report, errors)
                        explanation = "Este lote no tiene imágenes legibles que cumplan los filtros."
                        if complete and not frozen and self.start_index > 1:
                            explanation = (
                                f"El inicio solicitado ({self.start_index}) supera las "
                                f"{(cursor or {}).get('start_skipped', 0)} candidatas disponibles. "
                                "No se analizó ni modificó ninguna imagen.")
                        messagebox.showinfo("Análisis con errores" if errors else "Sin coincidencias",
                                              f"{explanation}\n\n"
                                              f"{diagnostic}\n\n"
                                            "Comprueba el ámbito y los filtros. Relación 1:1 solo admite "
                                            "imágenes aproximadamente cuadradas (según la tolerancia).")
                        self.summary_screen(self.review)
                    else:
                        self.review_screen()
                elif kind == "preview":
                    token, request, image, error = data
                    if (token == self.generation and self.screen == "review"
                            and request == self.preview_request):
                        if image is not None:
                            self.preview_image = ImageTk.PhotoImage(image)
                            self.preview.config(image=self.preview_image, text="")
                        else:
                            self.error_log.append(f"Vista previa: {self.filename.cget('text')}: {error}")
                            self.preview.config(image="", text=f"No se puede visualizar:\n{error}\nPuedes conservarla o marcarla.")
                elif kind == "decided":
                    self.busy = False
                    self.render_review()
                elif kind == "finished":
                    self.busy = False
                    self.summary_screen(self.review)
        except queue.Empty:
            pass
        self.after(80, self.poll)

    def review_screen(self):
        self.clear("review")
        info = (self.batch_description().split(" · El total", 1)[0] + " · "
                if self.batch_files is not None else "")
        info += f"{len(self.review.photos)} coincidencias · {len(self.error_log)} errores"
        self.review_info = ttk.Label(self.body, text=info, style="Muted.TLabel")
        self.review_info.pack(anchor="w", pady=(1, 0))
        if self.listing_notice:
            ttk.Label(self.body, text=self.listing_notice, style="Muted.TLabel",
                      wraplength=800).pack(anchor="w")
        self.prefetch_label = ttk.Label(self.body, style="Muted.TLabel")
        self.prefetch_label.pack(anchor="w")
        self.prepare_next_batch()
        self.filename = ttk.Label(self.body, width=1, anchor="w")
        self.filename.pack(fill="x")
        footer = ttk.Frame(self.body)
        footer.pack(side="bottom", fill="x", pady=(4, 0))
        workspace = ttk.Frame(self.body)
        workspace.pack(fill="both", expand=True, pady=(3, 0))
        workspace.rowconfigure(0, weight=1)
        workspace.columnconfigure(0, weight=1)
        self.viewport = tk.Frame(workspace, bg=PANEL, width=1, height=1)
        self.viewport.grid(row=0, column=0, sticky="nsew")
        # place keeps the decoded image's requested size out of geometry
        # negotiation: the viewport, not the image, defines the available area.
        self.preview = tk.Label(self.viewport, bg=PANEL, fg=TEXT, text="Cargando…",
                                borderwidth=0, highlightthickness=0)
        self.preview.place(relx=0, rely=0, relwidth=1, relheight=1)
        sidebar = ttk.Frame(workspace, width=220, height=1)
        sidebar.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
        sidebar.grid_propagate(False)
        sidebar.columnconfigure(0, weight=1)
        sidebar.rowconfigure(1, weight=1)
        ttk.Label(sidebar, text="Emergencia · últimas 5\nRescatar conserva el original.",
                  font=("Segoe UI", 9), wraplength=215).grid(
                      row=0, column=0, columnspan=2, sticky="w", pady=(0, 2))
        # A height-independent canvas prevents five cards from determining the
        # workspace's requested height. Scrolling is only needed at extreme DPI.
        self.rescue_canvas = tk.Canvas(sidebar, bg=PANEL, height=1, width=1,
                                       highlightthickness=0, borderwidth=0)
        self.rescue_canvas.grid(row=1, column=0, sticky="nsew")
        self.rescue_scrollbar = ttk.Scrollbar(sidebar, orient="vertical",
                                             command=self.rescue_canvas.yview)
        self.rescue_canvas.configure(yscrollcommand=self.rescue_scrollbar.set)
        self.emergency = ttk.Frame(self.rescue_canvas)
        self.rescue_window = self.rescue_canvas.create_window(
            0, 0, anchor="nw", window=self.emergency)
        self.rescue_canvas.bind("<Configure>", self.resize_rescues)
        self.emergency.bind("<Configure>", self.resize_rescues)
        self.rescue_canvas.bind("<MouseWheel>", self.scroll_rescues)
        self.preview_request = 0
        self.preview_timer = None
        self.viewport.bind("<Configure>", self.resize_preview)
        controls = ttk.Frame(footer)
        controls.pack(fill="x", pady=(0, 3))
        self.counter = ttk.Label(controls, font=("Segoe UI", 11, "bold"))
        self.counter.pack(side="left")
        self.delete_button = ttk.Button(controls, text="Marcar para cuarentena →",
                                        style="Review.TButton", command=lambda: self.decide(True))
        self.delete_button.pack(side="right")
        self.keep_button = ttk.Button(controls, text="← Conservar", style="Review.Choose.TButton", command=lambda: self.decide(False))
        self.keep_button.pack(side="right", padx=6)
        self.quarantine_notice = ttk.Label(footer, style="Muted.TLabel", wraplength=920)
        self.quarantine_notice.pack(anchor="w")
        bottom = ttk.Frame(footer)
        bottom.pack(fill="x")
        self.totals = ttk.Label(bottom)
        self.totals.configure(wraplength=420)
        self.totals.pack(side="left")
        self.finish_button = ttk.Button(bottom, text="Concluir / Mover pendientes", style="Review.Primary.TButton", command=self.finish)
        self.finish_button.pack(side="right")
        self.pause_button = ttk.Button(bottom, text="Pausar", style="Review.TButton", command=self.pause_review)
        self.pause_button.pack(side="right", padx=6)
        self.body.bind("<Configure>", self.resize_review_text)
        self.render_review()

    def resize_review_text(self, _event=None):
        if self.screen != "review":
            return
        width = max(200, self.body.winfo_width() - 24)
        self.quarantine_notice.configure(wraplength=width)
        self.review_info.configure(wraplength=width)
        self.totals.configure(wraplength=max(
            160, width - self.finish_button.winfo_reqwidth() - self.pause_button.winfo_reqwidth() - 18))
        text = " ".join(getattr(self, "filename_text", "").split())
        font = tkfont.Font(font=self.filename.cget("font") or ttk.Style(self).lookup("TLabel", "font"))
        if font.measure(text) > width:
            low, high = 0, len(text)
            while low < high:
                middle = (low + high + 1) // 2
                if font.measure(text[:middle] + "…") <= width:
                    low = middle
                else:
                    high = middle - 1
            text = text[:low] + "…"
        self.filename.configure(text=text)

    def resize_rescues(self, _event=None):
        if self.screen != "review":
            return
        self.rescue_canvas.itemconfigure(self.rescue_window, width=self.rescue_canvas.winfo_width())
        height = self.emergency.winfo_reqheight()
        self.rescue_canvas.configure(scrollregion=(0, 0, self.rescue_canvas.winfo_width(), height))
        if height > self.rescue_canvas.winfo_height():
            self.rescue_scrollbar.grid(row=1, column=1, sticky="ns")
        else:
            self.rescue_scrollbar.grid_remove()
            self.rescue_canvas.yview_moveto(0)

    def scroll_rescues(self, event):
        self.rescue_canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def render_review(self):
        r = self.review
        self.quarantine_notice.config(text=(
            f"Cuarentena: {r.quarantine.destination.name} · Ruta completa al concluir."
            if r.quarantine.destination else
            "Destino: nueva carpeta Papelera_PhotoTinder_001, 002… en el Escritorio."))
        self.generation += 1
        self.preview.config(image="", text="Cargando…")
        self.preview_image = None
        for widget in self.emergency.winfo_children():
            widget.destroy()
        self.thumbs = []
        # Thumbnail decoding is also off the UI thread; text rescue buttons are
        # immediately available even if the image is no longer readable.
        for photo in r.pending:
            cell = ttk.Frame(self.emergency, style="Card.TFrame", padding=(5, 3))
            cell.pack(side="top", fill="x", pady=2)
            cell.columnconfigure(1, weight=1)
            thumb = tk.Label(cell, bg=CARD, fg=MUTED, width=8, height=2, text="…")
            thumb.grid(row=0, column=0, rowspan=2, padx=(0, 6))
            ttk.Label(cell, text=" ".join(photo.name.split())[:18], style="Card.TLabel",
                      font=("Segoe UI", 9), width=15).grid(row=0, column=1, sticky="ew")
            ttk.Button(cell, text="Rescatar", style="Rescue.Card.TButton",
                        command=lambda p=photo: self.rescue(p)).grid(row=1, column=1, sticky="ew")
            for widget in (cell, *cell.winfo_children()):
                widget.bind("<MouseWheel>", self.scroll_rescues)
            self.load_thumb(photo, thumb, self.generation)
        destination = "En cuarentena"
        self.totals.config(text=f"Conservadas: {r.saved} · {destination}: {r.deleted} · Pendientes: {len(r.pending)} · Errores: {len(r.errors)}")
        done = r.index == len(r.photos)
        self.finish_button.config(text=("Concluir lote → Siguiente" if done and self.has_next_batch()
                                        else "Concluir / Mover pendientes"))
        for button in (self.keep_button, self.delete_button):
            button.config(state="disabled" if done else "normal")
        if done:
            self.counter.config(text=f"{r.index} de {len(r.photos)} · Lote terminado")
            self.filename_text = "Puedes rescatar pendientes antes de concluir."
            self.resize_review_text()
            self.preview.config(text="Todas revisadas. Pulsa «Concluir» para resolver las pendientes.")
            return
        photo = r.photos[r.index]
        self.counter.config(text=f"{r.index + 1} de {len(r.photos)}" + (
            f" · Quedan {len(r.photos) - r.index} en este lote" if self.batch_files is not None else ""))
        self.filename_text = f"{photo.name} · {photo.width} × {photo.height} · {photo.size / 1024:.1f} KB"
        self.resize_review_text()
        self.resize_preview()

    def resize_preview(self, _event=None):
        if self.screen != "review":
            return
        if self.preview_timer is not None:
            self.after_cancel(self.preview_timer)
        self.preview_request += 1
        if self.preview_image is not None and (
                self.preview_image.width() > self.viewport.winfo_width()
                or self.preview_image.height() > self.viewport.winfo_height()):
            self.preview.config(image="", text="Ajustando…")
        token = self.generation
        self.preview_timer = self.after(80, lambda: self.load_preview(token))

    def load_preview(self, token):
        self.preview_timer = None
        if self.screen != "review" or token != self.generation:
            return
        if self.review.index >= len(self.review.photos):
            return
        photo = self.review.photos[self.review.index]
        size = (max(1, self.viewport.winfo_width() - 8),
                max(1, self.viewport.winfo_height() - 8))
        self.preview_request += 1
        request = self.preview_request

        def work():
            try:
                with self.decode_slots:
                    if token != self.generation:
                        return
                    image = self.decode(photo.path, size)
                self.events.put(("preview", (token, request, image, None)))
            except Exception as exc:
                self.events.put(("preview", (token, request, None, str(exc))))
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def decode(path, size):
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source)
                scale = min(size[0] / image.width, size[1] / image.height)
                target = (max(1, min(size[0], int(image.width * scale))),
                          max(1, min(size[1], int(image.height * scale))))
                image = image.resize(target, Image.Resampling.LANCZOS)
                return image.convert("RGBA")

    def load_thumb(self, photo, label, token):
        # Use the same queue for all Tk operations (Tk must stay on main thread).
        def work():
            try:
                with self.decode_slots:
                    if token != self.generation:
                        return
                    image = self.decode(photo.path, (64, 40))
            except Exception:
                image = None
            self.thumbnail_events.put((token, label, image))
        if not hasattr(self, "thumbnail_events"):
            self.thumbnail_events = queue.Queue()
            self.after(80, self.poll_thumbnails)
        threading.Thread(target=work, daemon=True).start()

    def poll_thumbnails(self):
        try:
            while True:
                token, label, image = self.thumbnail_events.get_nowait()
                if token == self.generation and label.winfo_exists():
                    if image:
                        thumb = ImageTk.PhotoImage(image)
                        self.thumbs.append(thumb)
                        label.config(image=thumb, width=64, height=40)
                    else:
                        label.config(text="Sin vista", width=8, height=2)
        except queue.Empty:
            pass
        self.after(80, self.poll_thumbnails)

    def decide(self, delete):
        if self.screen != "review" or self.busy or self.review.index >= len(self.review.photos):
            return
        self.busy = True
        self.counter.config(text="Procesando…")
        def work():
            self.review.decide(delete)
            self.events.put(("decided", None))
        threading.Thread(target=work, daemon=True).start()

    def rescue(self, photo):
        if not self.busy and photo in self.review.pending:
            self.review.rescue(photo)
            self.render_review()

    def finish(self):
        if self.busy:
            return
        count = len(self.review.pending)
        action = "mover las pendientes a la cuarentena de esta sesión"
        answer = messagebox.askyesnocancel(
            "Concluir revisión",
            f"Pendientes: {count}. Movidas correctamente: {self.review.deleted}.\n\n"
            f"Sí: {action}.\n"
            "No: salvar todas las pendientes.\n"
            f"Cancelar: seguir revisando.\n\n{self.destination_text(self.review)}\n"
            "Las imágenes aún no revisadas no se tocan.")
        if answer is None:
            return
        self.busy = True
        self.counter.config(text="Resolviendo pendientes…")
        def work():
            self.review.finish(answer)
            self.events.put(("finished", None))
        threading.Thread(target=work, daemon=True).start()

    def summary_screen(self, review):
        self.clear("summary")
        ttk.Label(self.body, text="Resumen", font=("Segoe UI", 20)).pack(anchor="w", pady=20)
        self.prefetch_label = ttk.Label(self.body, style="Muted.TLabel")
        self.prefetch_label.pack(anchor="w")
        self.update_prefetch_status()
        if self.batch_files is not None:
            ttk.Label(self.body, text=self.batch_description(), wraplength=840).pack(anchor="w")
            if self.resume_candidates:
                ttk.Button(self.body, text="Cargar lote guardado",
                           command=lambda: self.start_scan(True, True)).pack(anchor="w", pady=8)
            elif review and review.index < len(review.photos):
                ttk.Button(self.body, text="Continuar lote actual",
                           command=self.review_screen).pack(anchor="w", pady=8)
            elif self.has_next_batch():
                ttk.Button(self.body, text="Analizar siguiente lote →", style="Primary.TButton",
                           command=lambda: self.start_scan(next_batch=True)).pack(anchor="w", pady=8)
            if review:
                ttk.Button(self.body, text="Guardar progreso para salir…",
                           command=self.save_progress).pack(anchor="w", pady=8)
        if review:
            destination = "Movidas a la cuarentena de esta sesión"
            text = (f"{destination}: {review.deleted}\n"
                    f"Conservadas / salvadas: {review.saved} (rescatadas: {review.rescued})\n"
                    f"Sin revisar, intactas: {len(review.photos) - review.index}\n"
                    f"Traslados fallidos, sin reintento automático: {len(review.errors)}")
        else:
            text = "No hay imágenes para revisar."
        ttk.Label(self.body, text=text).pack(anchor="w", pady=10)
        ttk.Label(self.body, text=self.destination_text(review) + "\n"
                  "Recupera las imágenes abriendo esa carpeta en el Escritorio.\n"
                  "Los fallos se detallan abajo. Si no se confirmó el retiro, revisa también el origen.",
                  wraplength=800).pack(anchor="w")
        ttk.Button(self.body, text="Elegir otra carpeta", style="Primary.TButton",
                   command=self.folder_screen).pack(side="bottom", anchor="e")
        log = tk.Text(self.body, height=10, bg=CARD, fg=TEXT, wrap="word",
                      relief="flat", borderwidth=0, padx=14, pady=12,
                       insertbackground=TEXT, selectbackground="#28588d")
        self.summary_log = log
        log.pack(fill="both", expand=True, pady=12)
        errors = self.error_log + (review.errors if review else [])
        diagnostic = ("Resumen del análisis:\n" + self.scan_report.description() + "\n\n"
                      if self.scan_report is not None else "")
        log.insert("1.0", diagnostic + ("\n".join(errors) if errors else "Sin errores."))
        log.config(state="disabled")

    def batch_description(self, offset=None, count=None, total=None):
        offset = self.batch_offset if offset is None else offset
        loaded = len(self.batch_files or ())
        total = (loaded if self.enumeration_complete else -1) if total is None else total
        count = min(self.batch_size, max(0, loaded - offset)) if count is None else count
        skipped = (self.enumeration_state or {}).get("start_skipped", self.start_index - 1)
        end = f"de {total + skipped} detectadas" if total >= 0 else "· Total por determinar"
        return (f"Lote {offset // self.batch_size + 1} · Imágenes "
                f"{skipped + offset + 1 if count else 0} a {skipped + offset + count if count else 0} {end}"
                " · El total incluye imágenes que pueden no superar los filtros."
                + (f"\nInicio solicitado: {self.start_index} · Saltadas: {skipped} (sin analizar)."
                   if self.start_index > 1 else "")
                + ("\n" + self.listing_notice if self.listing_notice else ""))

    @staticmethod
    def diagnostic_text(report, errors):
        text = report.description() if report is not None else "No se completó el análisis."
        if errors:
            text += "\n\nMotivo y ruta exacta:\n" + "\n\n".join(errors[:10])
            if len(errors) > 10:
                text += f"\n\nOtros {len(errors) - 10} errores: consulta el detalle de la pantalla y el log."
        return text

    def enumeration_error_screen(self, report, errors):
        self.clear("listing_error")
        title = "Listado incompleto · No se evaluó la relación ni se inició el análisis"
        ttk.Label(self.body, text=title, wraplength=840,
                  font=("Segoe UI", 14, "bold")).pack(anchor="w", pady=12)
        ttk.Label(self.body, text=report.description(), wraplength=840).pack(anchor="w", pady=8)
        actions = ttk.Frame(self.body)
        actions.pack(fill="x", pady=8)
        ttk.Button(actions, text="Volver a filtros / Reintentar",
                   command=self.retry_listing).pack(side="left")
        if self.partial_files:
            ttk.Button(actions, text=f"Analizar listado parcial ({len(self.partial_files)} imágenes)",
                       command=self.use_partial_listing).pack(side="right")
        detail = tk.Text(self.body, wrap="word", height=12, bg=CARD, fg=TEXT)
        detail.pack(fill="both", expand=True)
        detail.insert("1.0", "\n\n".join(errors))
        detail.config(state="disabled")
        logging.getLogger(__name__).error("Listado incompleto:\n%s",
                                          self.diagnostic_text(report, errors))
        messagebox.showerror("Error de lectura · No es «Sin coincidencias»",
                             self.diagnostic_text(report, errors))

    def retry_listing(self):
        if self.scanning_next_batch:
            self.summary_screen(self.review)
            return
        values, unit, orientation = self.scan_settings
        self.filter_screen()
        for key, value in values.items():
            self.fields[key].set(value)
        self.unit.set(unit)
        self.orientation.set(orientation)

    def use_partial_listing(self):
        # Never treat a truncated snapshot as a complete directory implicitly.
        self.listing_notice = "LISTADO PARCIAL aceptado: total real de la carpeta desconocido."
        self.batch_files = tuple(self.partial_prefix) + tuple(self.partial_files)
        self.batch_offset = self.partial_offset
        self.enumeration_state = None
        self.enumeration_complete = True
        self.resume_candidates = self.batch_files[self.batch_offset:self.batch_offset + self.batch_size]
        if self.review is None:
            self.review = Review([], move_photo=self.move_remote_photo if self.mtp_folder else None)
        self.start_scan(next_batch=True, resume_current=True)

    def has_next_batch(self):
        return self.batch_files is not None and (
            self.batch_offset + self.batch_size < len(self.batch_files) or not self.enumeration_complete)

    def pause_review(self):
        if self.busy:
            return
        self.clear("paused")
        ttk.Label(self.body, text="Revisión pausada. Tus decisiones y pendientes se conservan.",
                  wraplength=800).pack(pady=24)
        ttk.Button(self.body, text="Continuar revisión", style="Primary.TButton",
                   command=self.review_screen).pack(pady=12)
        ttk.Label(self.body, text="Para cerrar y reanudar después, concluye el lote (resuelve las "
                  "pendientes) y guarda el progreso desde el resumen.", wraplength=800).pack(pady=12)
        ttk.Button(self.body, text="Volver y concluir", command=self.review_screen).pack()

    def save_progress(self):
        if self.busy or self.review.pending:
            return
        path = filedialog.asksaveasfilename(title="Guardar progreso de PhotoTinder",
                                           defaultextension=".json",
                                           filetypes=[("Progreso PhotoTinder", "*.json")])
        if not path:
            return
        r = self.review
        remaining = self.resume_candidates or [
            p.remote if self.mtp_folder else p.path for p in r.photos[r.index:]]
        try:
            checkpoint.save(
                path, files=self.batch_files, remaining=remaining, remote=bool(self.mtp_folder),
                filters=self.scan_filters, batch_size=self.batch_size, offset=self.batch_offset,
                start_index=self.start_index,
                root=str(self.root_folder), folder=self.mtp_folder, mode=self.device_mode,
                recursive=self.include_subfolders, saved=r.saved, rescued=r.rescued,
                deleted=r.deleted, errors=r.errors, error_log=self.error_log,
                listing_notice=self.listing_notice,
                enumeration_state=self.enumeration_state, enumeration_complete=self.enumeration_complete,
                destination=str(r.quarantine.destination) if r.quarantine.destination else None)
        except (OSError, ValueError, TypeError) as exc:
            messagebox.showerror("No se pudo guardar", str(exc))
            return
        messagebox.showinfo("Progreso guardado", "Ya puedes cerrar. Usa «Reanudar progreso guardado» "
                            "para continuar sin repetir las decisiones. Conserva este archivo JSON.")

    def restore_progress(self):
        path = filedialog.askopenfilename(title="Reanudar progreso de PhotoTinder",
                                         filetypes=[("Progreso PhotoTinder", "*.json")])
        if not path:
            return
        try:
            state = checkpoint.load(path)
            self.batch_files = state["files"]
            self.batch_size, self.batch_offset = state["batch_size"], state["offset"]
            self.start_index = state["start_index"]
            self.scan_filters = state["filters"]
            self.mtp_folder, self.device_mode = state["folder"], state["mode"]
            self.root_folder = state["root"] if state["remote"] else Path(state["root"])
            self.folder.set(state["root"])
            self.include_subfolders = state["recursive"]
            if state["remote"]:
                self.mtp_source = AdbSource() if self.device_mode == "ADB" else MtpSource()
            self.review = Review([], move_photo=self.move_remote_photo if state["remote"] else None)
            for name in ("saved", "rescued", "deleted", "errors"):
                setattr(self.review, name, state[name])
            self.review.quarantine = QuarantineSession(
                Path(state["destination"]) if state["destination"] else None)
            self.error_log = state["error_log"]
            self.listing_notice = state.get("listing_notice", "")
            self.enumeration_state = state.get("enumeration_state")
            self.enumeration_complete = state.get("enumeration_complete", True)
            self.scan_settings = ({"ratio": str(self.scan_filters.ratio or "Cualquiera")}, "", "")
            self.resume_candidates = state["remaining"]
            if self.resume_candidates:
                self.start_scan(next_batch=True, resume_current=True)
            else:
                self.summary_screen(self.review)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            messagebox.showerror("No se pudo reanudar", str(exc))
            self.folder_screen()

    def close(self):
        if self.busy:
            messagebox.showinfo("Operación en curso", "Espera a que termine el traslado a cuarentena.")
            return
        if self.screen in ("review", "paused"):
            if not messagebox.askokcancel("Salir sin confirmar", "Las pendientes se conservarán en su origen.\n"
                                         "Para reanudar tus decisiones, concluye y guarda el progreso "
                                         "desde el resumen antes de salir.\n"
                                         f"{self.destination_text(self.review)}\n¿Salir?"):
                return
        self.stop.set()
        self.destroy()

    @staticmethod
    def destination_text(review):
        destination = review.quarantine.destination if review else None
        return (f"Cuarentena: {destination}" if destination else
                "Destino: nueva carpeta Papelera_PhotoTinder_001, 002… en el Escritorio "
                "(se asigna con el primer traslado).")

    def destroy(self):
        self.stop.set()
        self.cancel_prefetch()
        # Cancel Tcl timers before destroying their registered Python callbacks.
        # This also prevents stale preview/poll callbacks after a window closes.
        for widget in self.winfo_children():
            if isinstance(widget, DevicePicker):
                widget.close()
        self.update_idletasks()
        for timer in self.tk.call("after", "info"):
            script = self.tk.call("after", "info", timer)[0]
            if isinstance(script, str):
                self.after_cancel(timer)
            else:
                # ttk's indeterminate bars schedule Tcl command lists, not
                # Python callback names; tkinter.after_cancel cannot delete them.
                self.tk.call("after", "cancel", timer)
        super().destroy()


if __name__ == "__main__":
    log_dir = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "PhotoTinder"
    log_dir.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.StreamHandler(),
                                  RotatingFileHandler(log_dir / "phototinder.log",
                                                      maxBytes=2_000_000, backupCount=2,
                                                      encoding="utf-8")])
    logging.info("Registro técnico: %s", log_dir / "phototinder.log")
    App().mainloop()
