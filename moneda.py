"""
Cotización de referencia para facturas en dólares, usando el tipo de
cambio oficial del BCRA (Comunicación A 3500) del día de emisión de la
factura.

La factura en USD se carga en Odoo en USD (no se convierten los
importes) — ver odoo_client.py, que usa `datos.cotizacion` para dejar
cargada en Odoo la cotización de esa fecha y que la valuación en pesos
que hace Odoo internamente (asientos contables, libro IVA) coincida con
la referencia oficial.

Filosofía: igual que con cualquier otro dato dudoso de la extracción,
nunca se inventa una cotización. Si no se puede determinar con
confianza (falta la fecha de emisión, o falló la consulta al BCRA), se
deja `cotizacion` sin determinar y se agrega una advertencia para
revisión manual, en vez de asumir un valor supuesto.
"""
from __future__ import annotations

import logging

from cotizacion_bcra import CotizacionError, obtener_cotizacion_oficial_usd
from schema import DatosFactura

logger = logging.getLogger("factura_odoo.moneda")


def determinar_cotizacion_si_corresponde(datos: DatosFactura) -> DatosFactura:
    """Si `datos.moneda` es USD, devuelve una COPIA de `datos` con
    `cotizacion` puesta en el tipo de cambio de referencia BCRA (Com. A
    3500) de la fecha de emisión, y una advertencia informativa con el
    equivalente aproximado en ARS. No modifica `moneda` ni ningún
    importe: la factura se sigue cargando en Odoo en USD. Si la moneda
    no es USD, devuelve `datos` sin cambios."""
    if not datos.moneda or datos.moneda.strip().upper() != "USD":
        return datos

    if not datos.fecha_emision:
        aviso = (
            "Factura en USD sin fecha de emisión legible: no se pudo determinar la cotización de "
            "referencia del BCRA para dejarla asociada a esta factura en Odoo. Se carga en USD; "
            "revisar que Odoo tenga un tipo de cambio cargado para la fecha correcta antes de confirmar."
        )
        logger.warning(aviso)
        return datos.model_copy(update={"cotizacion": None, "advertencias": datos.advertencias + [aviso]})

    try:
        tasa, fecha_cotizacion = obtener_cotizacion_oficial_usd(datos.fecha_emision)
    except CotizacionError as e:
        aviso = (
            f"Factura en USD: no se pudo obtener la cotización oficial del BCRA (Com. A 3500) para "
            f"asociarla a esta factura en Odoo ({e}). Se carga en USD; revisar que Odoo tenga un tipo "
            f"de cambio cargado para la fecha correcta antes de confirmar."
        )
        logger.warning(aviso)
        return datos.model_copy(update={"cotizacion": None, "advertencias": datos.advertencias + [aviso]})

    equivalente_ars = round(datos.importe_total * tasa, 2)
    aviso = (
        f"Factura en USD {datos.importe_total:,.2f}, se carga en Odoo en USD. Cotización de referencia "
        f"BCRA (Comunicación A 3500) del {fecha_cotizacion}: ${tasa:,.4f} por USD 1. Equivalente "
        f"aproximado: ARS {equivalente_ars:,.2f}."
    )
    logger.info(aviso)

    return datos.model_copy(
        update={
            "cotizacion": tasa,
            "advertencias": datos.advertencias + [aviso],
        }
    )
