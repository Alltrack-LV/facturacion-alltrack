"""
Utilidades sobre archivos PDF.

Por ahora, un único caso de uso: recortar un PDF a sus primeras páginas,
para no adjuntar en Odoo las copias repetidas ("Original"/"Duplicado"/
"Triplicado", o el mismo comprobante escaneado más de una vez) de una
misma factura que Claude detectó al extraer los datos (ver
`ultima_pagina_copia_original` en schema.py).
"""
from __future__ import annotations

import logging
from io import BytesIO
from pathlib import Path
from typing import Optional

logger = logging.getLogger("factura_odoo.pdf_utils")


def recortar_a_primeras_paginas(ruta_pdf: Path, cantidad_paginas: int) -> Optional[bytes]:
    """Devuelve el contenido de `ruta_pdf` recortado a sus primeras
    `cantidad_paginas` páginas. Devuelve None (el llamador debe usar el
    archivo completo sin recortar) si no se pudo recortar por cualquier
    motivo: no es un PDF legible, ya tiene esa cantidad de páginas o menos
    (nada para recortar), etc. Nunca lanza: un archivo mal formado no debe
    frenar la carga de la factura, solo hace que se adjunte completo."""
    if cantidad_paginas < 1:
        return None

    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError:
        logger.warning("pypdf no está instalado; no se puede recortar %s, se adjunta completo.", ruta_pdf)
        return None

    try:
        lector = PdfReader(str(ruta_pdf))
        total_paginas = len(lector.pages)
        if cantidad_paginas >= total_paginas:
            return None

        escritor = PdfWriter()
        for pagina in lector.pages[:cantidad_paginas]:
            escritor.add_page(pagina)

        buffer = BytesIO()
        escritor.write(buffer)
        return buffer.getvalue()
    except Exception as e:  # noqa: BLE001 - un PDF corrupto no debe frenar la carga
        logger.warning("No se pudo recortar %s a %d página(s) (%s); se adjunta completo.", ruta_pdf, cantidad_paginas, e)
        return None
