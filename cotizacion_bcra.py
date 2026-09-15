"""
Cliente de la API pública del BCRA (Banco Central de la República
Argentina) para obtener el tipo de cambio de referencia mayorista
($ por USD) — la serie histórica correspondiente a la Comunicación
A 3500, que es la cotización "oficial" de uso contable/impositivo
habitual en Argentina para convertir importes en dólares.

API: https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/5
(idVariable=5 = "Tipo de cambio mayorista de referencia"). No requiere
API key. Verificado contra la API en vivo: devuelve series diarias, sin
publicación los fines de semana/feriados (por eso se consulta un rango
de fechas y se toma la más reciente disponible, no un día puntual).
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Tuple

import requests

logger = logging.getLogger("factura_odoo.cotizacion_bcra")

_URL_SERIE_A3500 = "https://api.bcra.gob.ar/estadisticas/v4.0/monetarias/5"
_HEADERS = {"User-Agent": "Mozilla/5.0 (factura-odoo automation)"}
_TIMEOUT_SEGUNDOS = 15


class CotizacionError(RuntimeError):
    pass


def obtener_cotizacion_oficial_usd(fecha_iso: str, dias_atras_max: int = 10) -> Tuple[float, str]:
    """Tipo de cambio de referencia BCRA (Comunicación A 3500, $ por USD)
    para `fecha_iso` (formato 'AAAA-MM-DD'). Si esa fecha no tiene
    publicación (fin de semana, feriado), devuelve la del último día
    hábil anterior disponible dentro de `dias_atras_max` días.

    Devuelve (valor, fecha_efectiva_iso) — fecha_efectiva_iso puede ser
    anterior a fecha_iso si se usó el fallback de "último día hábil".
    Lanza CotizacionError si la fecha es inválida, la API no responde, o
    no hay ninguna cotización publicada en todo el rango consultado."""
    try:
        fecha_hasta = date.fromisoformat(fecha_iso)
    except ValueError as e:
        raise CotizacionError(f"Fecha inválida para buscar cotización: '{fecha_iso}'") from e

    fecha_desde = fecha_hasta - timedelta(days=dias_atras_max)
    parametros = {"desde": fecha_desde.isoformat(), "hasta": fecha_hasta.isoformat()}

    try:
        respuesta = requests.get(_URL_SERIE_A3500, params=parametros, headers=_HEADERS, timeout=_TIMEOUT_SEGUNDOS)
        respuesta.raise_for_status()
        cuerpo = respuesta.json()
    except (requests.RequestException, ValueError) as e:
        raise CotizacionError(f"No se pudo consultar la API del BCRA: {e}") from e

    if cuerpo.get("status") != 200:
        raise CotizacionError(f"La API del BCRA devolvió un error: {cuerpo.get('errorMessages') or cuerpo}")

    resultados = cuerpo.get("results") or []
    detalle = resultados[0].get("detalle", []) if resultados else []
    if not detalle:
        raise CotizacionError(
            f"El BCRA no publicó cotización de referencia (Com. A 3500) entre "
            f"{fecha_desde.isoformat()} y {fecha_hasta.isoformat()}."
        )

    mas_reciente = max(detalle, key=lambda d: d["fecha"])
    return float(mas_reciente["valor"]), mas_reciente["fecha"]
