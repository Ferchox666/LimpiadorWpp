"""Portable JSON progress snapshots; previews are never used as originals."""
from dataclasses import asdict
import json
import math
from pathlib import Path

from core import Filters
from mtp import Entry


def save(path, *, files, remaining, remote, filters, **state):
    def encode(item):
        return asdict(item) if remote else str(item)

    values = {key: None if isinstance(value, float) and math.isinf(value) else value
              for key, value in asdict(filters).items()}
    payload = dict(version=1, remote=remote, filters=values,
                   files=[encode(item) for item in files],
                   remaining=[encode(item) for item in remaining], **state)
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def load(path):
    state = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("Archivo de progreso no válido")
    if state["version"] != 1:
        raise ValueError("Versión de progreso no compatible")
    if (type(state["batch_size"]) is not int or state["batch_size"] < 1
            or type(state["offset"]) is not int or state["offset"] < 0):
        raise ValueError("Lote no válido")
    state.setdefault("start_index", 1)
    if type(state["start_index"]) is not int or state["start_index"] < 1:
        raise ValueError("Inicio de análisis no válido")
    decode = (lambda item: Entry(**item)) if state["remote"] else Path
    state["files"] = tuple(decode(item) for item in state["files"])
    state["remaining"] = tuple(decode(item) for item in state["remaining"])
    state["filters"] = Filters(**{key: math.inf if value is None and key in (
        "max_bytes", "max_width", "max_height") else value
                                 for key, value in state["filters"].items()})
    if state["offset"] > len(state["files"]):
        raise ValueError("Posición de lote no válida")
    if type(state["remote"]) is not bool or state["mode"] not in ("ADB", "MTP"):
        raise ValueError("Modo de origen no válido")
    if bool(state["folder"]) != state["remote"]:
        raise ValueError("Origen no válido")
    if len(state["remaining"]) > state["batch_size"]:
        raise ValueError("Demasiadas imágenes en el lote guardado")
    for key in ("saved", "rescued", "deleted"):
        if type(state[key]) is not int or state[key] < 0:
            raise ValueError("Contadores no válidos")
    cursor = state.get("enumeration_state")
    if type(state.get("enumeration_complete", True)) is not bool:
        raise ValueError("Estado de enumeración no válido")
    if cursor is not None:
        if not isinstance(cursor, dict) or not isinstance(cursor.get("folders"), list) or not isinstance(cursor.get("seen"), list):
            raise ValueError("Cursor de enumeración no válido")
        if any(not isinstance(frame, dict) or not isinstance(frame.get("id"), str)
               or not frame["id"] or "cursor" not in frame for frame in cursor["folders"]):
            raise ValueError("Carpeta pendiente no válida")
        if any(not isinstance(item, str) for item in cursor["seen"]):
            raise ValueError("Identificador de carpeta no válido")
        if (type(cursor.get("start_skipped", 0)) is not int
                or not 0 <= cursor.get("start_skipped", 0) <= state["start_index"] - 1):
            raise ValueError("Cantidad de imágenes saltadas no válida")
    return state
