"""Non-blocking folder browser shared by local folders, MTP and ADB."""
import bisect
import logging
import os
from pathlib import Path
import queue
import string
import threading
import time
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace
from theme import BG

log = logging.getLogger(__name__)


class LocalBridge:
    supports_progress = True
    supports_browse = True

    def browse(self, folder, cancel, entries, progress=None):
        batch = []
        last = time.monotonic()
        # Local picker intentionally displays folders only.
        paths = (Path(folder).iterdir() if folder is not None else
                 [Path(f"{letter}:/") for letter in string.ascii_uppercase
                  if Path(f"{letter}:/").exists()] if os.name == "nt" else [Path("/")])
        for path in paths:
            if cancel.is_set():
                raise InterruptedError("Lectura cancelada")
            if not path.is_symlink() and path.is_dir():
                batch.append(SimpleNamespace(id=str(path), name=path.name or str(path),
                                             folder=True, size=0))
            if batch and (len(batch) >= 100 or time.monotonic() - last >= 0.1):
                entries(batch)
                batch = []
                last = time.monotonic()
        if batch:
            entries(batch)

    def list(self, folder=None, cancel=None, progress=None):
        if folder is None:
            paths = ([Path(f"{letter}:/") for letter in string.ascii_uppercase
                      if Path(f"{letter}:/").exists()] if os.name == "nt" else [Path("/")])
        else:
            paths = Path(folder).iterdir()
        entries = []
        last_report = 0
        for count, path in enumerate(paths, 1):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("Lectura cancelada")
            if progress and time.monotonic() - last_report >= 0.25:
                progress(f"Leyendo carpetas · Elementos recorridos: {count}")
                last_report = time.monotonic()
            try:
                if not path.is_symlink() and path.is_dir():
                    entries.append(SimpleNamespace(id=str(path), name=path.name or str(path),
                                                   folder=True, size=0))
            except OSError:
                continue
        return entries


class DevicePicker(tk.Toplevel):
    def __init__(self, parent, source, mode, on_choose):
        super().__init__(parent)
        self.source, self.mode, self.on_choose = source, mode, on_choose
        self.title(f"{mode} · Elegir carpeta")
        self.configure(background=BG)
        self.geometry("880x600")
        self.minsize(650, 440)
        self.transient(parent)
        self.grab_set()
        self.current = (None, "Unidades" if mode == "Local" else "Dispositivos")
        self.history = []
        self.entries = []
        self.rendering = False
        self.cancelled_render = False
        self.loading = False
        self.streaming = False
        self.valid = False
        self.token = 0
        self.cancel_event = threading.Event()
        self.responses = queue.Queue(maxsize=16)
        self.worker_slot = threading.Lock()
        self.timers = set()
        self.protocol("WM_DELETE_WINDOW", self.close)
        body = ttk.Frame(self, padding=18, style="Round.TFrame")
        body.pack(fill="both", expand=True, padx=10, pady=10)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(5, weight=1)
        # Reserve actions before the expandable listing, even at minimum size.
        actions = ttk.Frame(body)
        actions.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        ttk.Button(actions, text="Cerrar", command=self.close).pack(side="left")
        self.select = ttk.Button(actions, text="Elegir carpeta abierta",
                                 style="Choose.TButton", command=self.choose)
        self.select.pack(side="right")
        self.select_marked = ttk.Button(actions, text="Elegir carpeta seleccionada",
                                        command=self.choose_marked)
        self.select_marked.pack(side="right", padx=6)
        ttk.Label(body, text=f"{mode} · Explora tus carpetas",
                  font=("Segoe UI", 18, "bold")).grid(row=1, column=0, sticky="w")
        ttk.Label(body, text=("Desbloquea el teléfono y activa Transferencia de archivos (MTP)."
                  if mode == "MTP" else
                  "Activa Depuración USB y acepta la autorización RSA en el teléfono."
                  if mode == "ADB" else "Abre una unidad y navega hasta la carpeta de imágenes."),
                  wraplength=580).grid(row=2, column=0, sticky="w", pady=8)
        self.path = ttk.Label(body, text=self.current[1], wraplength=800)
        self.path.grid(row=4, column=0, sticky="ew", pady=8)
        toolbar = ttk.Frame(body)
        toolbar.grid(row=3, column=0, sticky="ew", pady=6)
        self.up = ttk.Button(toolbar, text="← Subir nivel", command=self.back)
        self.up.pack(side="left")
        self.refresh = ttk.Button(toolbar, text="Actualizar", command=self.refresh_current)
        self.refresh.pack(side="left", padx=8)
        self.cancel_button = ttk.Button(toolbar, text="Cancelar carga", command=self.cancel)
        self.cancel_button.pack(side="right")
        frame = ttk.Frame(body)
        frame.grid(row=5, column=0, sticky="nsew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(frame, columns=("type", "size"), selectmode="browse",
                                 style="Device.Treeview", height=4)
        self.tree.heading("#0", text="Nombre · Doble clic para abrir carpetas")
        self.tree.heading("type", text="Tipo")
        self.tree.heading("size", text="Tamaño")
        self.tree.column("#0", width=440)
        self.tree.column("type", width=100, stretch=False)
        self.tree.column("size", width=100, stretch=False)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self.tree.bind("<Double-Button-1>", self.enter)
        self.tree.bind("<Return>", self.enter)
        self.tree.bind("<<TreeviewSelect>>", lambda _: self.controls())
        self.bar = ttk.Progressbar(body, mode="indeterminate")
        self.bar.grid(row=6, column=0, sticky="ew", pady=(10, 4))
        self.status = ttk.Label(body, text="", wraplength=800)
        self.status.grid(row=7, column=0, sticky="ew", pady=8)
        body.bind("<Configure>", lambda event: [
            label.configure(wraplength=max(200, event.width - 36))
            for label in (self.path, self.status)])
        self.load(self.current, [])
        self.schedule(60, self.poll)

    def schedule(self, delay, callback):
        def run():
            self.timers.discard(timer)
            callback()
        timer = self.after(delay, run)
        self.timers.add(timer)

    def controls(self):
        self.up.config(state="normal" if self.history else "disabled")
        self.refresh.config(state="disabled" if self.loading else "normal")
        self.cancel_button.config(state="normal" if self.loading else "disabled")
        selectable = self.current[0] and (self.mode != "MTP" or len(self.history) >= 2)
        self.select.config(state="normal" if selectable and self.valid else "disabled")
        selected = self.tree.selection()
        marked = (bool(selected) and int(selected[0]) < len(self.entries)
                  and self.entries[int(selected[0])].folder
                  and (self.mode != "MTP" or len(self.history) >= 1))
        self.select_marked.config(
            state="normal" if marked and self.valid else "disabled")

    def load(self, target, history):
        if self.loading:
            self.cancel()
        self.token += 1
        token = self.token
        self.snapshot = (self.current, list(self.history), self.entries)
        self.cancel_event = threading.Event()
        cancel = self.cancel_event
        self.loading = True
        self.rendering = False
        self.streaming = False
        self.cancelled_render = False
        self.valid = False
        self.controls()
        self.path.config(text="Abriendo: " + target[1])
        self.status.config(text="Leyendo el dispositivo… Puedes cancelar. "
                           + ("Límite por comando ADB: 300 s." if self.mode == "ADB" else ""))
        self.bar.start(12)

        def publish(value):
            while not cancel.is_set():
                try:
                    self.responses.put(value, timeout=0.05)
                    return
                except queue.Full:
                    pass

        def work():
            acquired = False
            try:
                while not cancel.is_set():
                    if self.worker_slot.acquire(timeout=0.05):
                        acquired = True
                        break
                if cancel.is_set():
                    return
                options = {}
                if getattr(self.source.bridge, "supports_progress", False) is True:
                    options["progress"] = lambda text: publish(
                        (token, None, None, text, "progress"))
                if getattr(self.source.bridge, "supports_browse", False) is True:
                    def received(items):
                        for offset in range(0, len(items), 100):
                            publish((token, target, history, items[offset:offset + 100], "entries"))
                    self.source.bridge.browse(target[0], cancel, received, **options)
                    publish((token, target, history, [], "done"))
                    return
                entries = self.source.bridge.list(target[0], cancel=cancel, **options)
                entries.sort(key=lambda e: (not e.folder, e.name.casefold()))
                publish((token, target, history, entries, None))
            except InterruptedError:
                publish((token, target, history, [], "Lectura cancelada."))
            except Exception as exc:
                log.exception("%s: navegación fallida en %r", self.mode, target)
                publish((token, target, history, [], exc))
            finally:
                if acquired:
                    self.worker_slot.release()
        threading.Thread(target=work, daemon=True).start()

    def refresh_current(self):
        self.load(self.current, list(self.history))

    def enter(self, _event=None):
        selected = self.tree.selection()
        if not self.valid or not selected:
            return
        entry = self.entries[int(selected[0])]
        if entry.folder:
            self.load((entry.id, self.current[1] + " / " + entry.name),
                      self.history + [self.current])

    def back(self):
        if self.history:
            self.load(self.history[-1], self.history[:-1])

    def cancel(self):
        last_progress = self.status.cget("text")
        self.cancel_event.set()
        self.token += 1  # stale results never replace the current folder
        if self.streaming:
            self.loading = False
            self.bar.stop()
            self.status.config(text="Carga cancelada. Listado parcial; puedes abrir o elegir las carpetas "
                               "visibles, o pulsar Actualizar.")
            self.controls()
            return
        if self.rendering:
            self.current, self.history, self.entries = self.snapshot
            self.cancelled_render = True
            self.tree.delete(*self.tree.get_children())
            self.path.config(text=self.current[1])
            self.render_batch(self.token, 0)
            return
        self.loading = False
        self.valid = False
        self.bar.stop()
        self.path.config(text=self.current[1])
        self.status.config(text="Carga cancelada. El listado anterior se conserva; pulsa Actualizar.\n"
                           "Último progreso: " + last_progress)
        self.controls()

    def poll(self):
        if not self.winfo_exists():
            return
        try:
            for _ in range(6):
                token, target, history, entries, error = self.responses.get_nowait()
                if token != self.token:
                    continue
                if error == "progress":
                    self.status.config(text=entries.description() if hasattr(entries, "description") else entries)
                    continue
                if error in ("entries", "done"):
                    if not self.streaming:
                        self.streaming = True
                        self.current, self.history, self.entries = target, history, []
                        self.tree.delete(*self.tree.get_children())
                        self.folder_rows = []
                        self.path.config(text=target[1])
                    self.valid = True
                    for entry in entries:
                        index = len(self.entries)
                        self.entries.append(entry)
                        position = "end"
                        if entry.folder:
                            # Stable iids keep single-click selection intact as
                            # more folders arrive ahead of the file rows.
                            key = (entry.name.casefold(), index)
                            position = bisect.bisect_right(self.folder_rows, key)
                            self.folder_rows.insert(position, key)
                        self.insert_entry(index, position)
                    if error == "done":
                        self.loading = False
                        self.bar.stop()
                    folders = len(self.folder_rows)
                    notice = getattr(self.source.bridge, "notice", "")
                    self.status.config(text=f"{folders} carpetas · {len(self.entries) - folders} archivos."
                                       + (" Cargando… Puedes abrir o elegir una carpeta sin esperar."
                                          if self.loading else "")
                                       + ("\n" + notice
                                          if not self.loading and target[0] is None
                                          and isinstance(notice, str) and notice else ""))
                    self.controls()
                    continue
                if error:
                    self.loading = False
                    self.bar.stop()
                    self.path.config(text=self.current[1])
                    instructions = (
                        "Desbloquéalo, activa Transferencia de archivos y acepta el permiso USB."
                        if self.mode == "MTP" else
                         "Comprueba Platform-Tools en PATH, Depuración USB y autorización RSA."
                         if self.mode == "ADB" else "Comprueba la unidad y los permisos de la carpeta.")
                    self.status.config(text=f"No se pudo abrir {target[1]}. {instructions}\n"
                                        f"{str(error)[:350]}\n"
                                        + ("Listado parcial conservado. " if self.streaming else
                                           "Listado anterior conservado. ") +
                                       "Pulsa Actualizar o sube de nivel. Detalle completo en consola/log.")
                    self.controls()
                else:
                    self.rendering = True
                    self.current, self.history, self.entries = target, history, entries
                    self.tree.delete(*self.tree.get_children())
                    self.path.config(text=target[1])
                    self.render_batch(token, 0)
        except queue.Empty:
            pass
        self.schedule(60, self.poll)

    def insert_entry(self, index, position="end"):
        entry = self.entries[index]
        kind = "Carpeta" if entry.folder else "Archivo"
        self.tree.insert("", position, iid=str(index),
                         text=("▸ " if entry.folder else "· ") + entry.name,
                         values=(kind, "—" if entry.folder else f"{entry.size / 1024:.1f} KB"))

    def render_batch(self, token, offset):
        if not self.winfo_exists() or token != self.token:
            return
        end = min(offset + 150, len(self.entries))
        for i in range(offset, end):
            self.insert_entry(i)
        if end < len(self.entries):
            self.status.config(text=f"Mostrando elementos: {end} de {len(self.entries)}…")
            self.schedule(1, lambda: self.render_batch(token, end))
            return
        self.loading = False
        self.rendering = False
        self.valid = not self.cancelled_render
        self.bar.stop()
        folders = sum(e.folder for e in self.entries)
        text = f"{folders} carpetas · {len(self.entries) - folders} archivos."
        if self.cancelled_render:
            text = "Carga cancelada; listado anterior restaurado. Pulsa Actualizar. " + text
        if not self.entries:
            text += (" No hay subcarpetas. Puedes elegir esta carpeta."
                     if self.mode == "Local" and self.current[0] else
                     " No hay dispositivos accesibles. Revisa el USB y pulsa Actualizar."
                     if self.current[0] is None else
                     " Carpeta vacía o sin elementos expuestos por el teléfono. "
                     "Si esperabas fotos, desbloquéalo y pulsa Actualizar.")
        self.status.config(text=text)
        notice = getattr(self.source.bridge, "notice", "")
        if isinstance(notice, str) and notice and self.current[0] is None:
            self.status.config(text=text + "\n" + notice)
        self.controls()

    def choose(self):
        if str(self.select.cget("state")) == "normal":
            self.on_choose(*self.current)
            self.close()

    def choose_marked(self):
        self.controls()
        if str(self.select_marked.cget("state")) == "normal":
            entry = self.entries[int(self.tree.selection()[0])]
            self.on_choose(entry.id, self.current[1] + " / " + entry.name)
            self.close()

    def close(self):
        self.destroy()

    def destroy(self):
        self.cancel_event.set()
        self.token += 1
        self.bar.stop()
        for timer in self.timers:
            self.after_cancel(timer)
        self.timers.clear()
        super().destroy()
