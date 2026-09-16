"""
Extensiones de archivo soportadas para facturas de proveedor (PDF o
imagen escaneada/fotografiada) y su mimetype correspondiente.

Centralizado acá porque lo necesitan cuatro lugares distintos que antes
asumían "siempre PDF": el listado de pendientes (local y Drive), el envío
a Claude (extractor.py) y el adjunto en Odoo (odoo_client.py).
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional

MIMETYPE_POR_EXTENSION = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

EXTENSIONES_SOPORTADAS = tuple(MIMETYPE_POR_EXTENSION)


def mimetype_de(nombre_archivo: str) -> Optional[str]:
    return MIMETYPE_POR_EXTENSION.get(Path(nombre_archivo).suffix.lower())


def es_archivo_soportado(nombre_archivo: str) -> bool:
    return Path(nombre_archivo).suffix.lower() in MIMETYPE_POR_EXTENSION
