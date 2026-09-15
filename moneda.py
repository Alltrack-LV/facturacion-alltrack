"""
Conversión de facturas en dólares a pesos argentinos, usando el tipo de
cambio de referencia oficial del BCRA (Comunicación A 3500) del día de
emisión de la factura.

Filosofía: igual que con cualquier otro dato dudoso de la extracción,
nunca se inventa una cotización. Si no se puede determinar con
confianza (falta la fecha de emisión, o falló la consulta al BCRA), la
factura se deja cargada en USD tal cual y se agrega una advertencia
para revisión manual, en vez de convertir con un valor supuesto.
"""
from __future__ import annotations

import logging

from cotizacion_bcra import CotizacionError, obtener_cotizacion_oficial_usd
from schema import DatosFactura

logger = logging.getLogger("factura_odoo.moneda")

_DECIMALES = 2


def convertir_a_pesos_si_corresponde(datos: DatosFactura) -> DatosFactura:
    """Si `datos.moneda` es USD, devuelve una COPIA de `datos` con todos
    los importes convertidos a ARS al tipo de cambio de referencia BCRA
    (Com. A 3500) de la fecha de emisión, y `moneda` puesto en "ARS". Si
    la moneda no es USD, devuelve `datos` sin cambios."""
    if not datos.moneda or datos.moneda.strip().upper() != "USD":
        return datos

    if not datos.fecha_emision:
        aviso = (
            "Factura en USD sin fecha de emisión legible: no se pudo determinar qué cotización "
            "del BCRA corresponde, así que no se convirtió a pesos automáticamente. Revisar y "
            "cargar el tipo de cambio a mano antes de confirmar."
        )
        logger.warning(aviso)
        return datos.model_copy(update={"advertencias": datos.advertencias + [aviso]})

    try:
        tasa, fecha_cotizacion = obtener_cotizacion_oficial_usd(datos.fecha_emision)
    except CotizacionError as e:
        aviso = (
            f"Factura en USD: no se pudo obtener la cotización oficial del BCRA (Com. A 3500) para "
            f"convertir a pesos ({e}). Se dejó cargada en USD; convertirla a mano antes de confirmar."
        )
        logger.warning(aviso)
        return datos.model_copy(update={"advertencias": datos.advertencias + [aviso]})

    def conv(valor: float) -> float:
        return round(valor * tasa, _DECIMALES)

    items_ars = [
        item.model_copy(update={"precio_unitario": conv(item.precio_unitario), "subtotal": conv(item.subtotal)})
        for item in datos.items
    ]
    iva_detalle_ars = {alicuota: conv(importe) for alicuota, importe in datos.iva_detalle.items()}

    aviso = (
        f"Factura original en USD {datos.importe_total:,.2f}. Convertida a ARS al tipo de cambio de "
        f"referencia BCRA (Comunicación A 3500) del {fecha_cotizacion}: ${tasa:,.4f} por USD 1. "
        f"Total convertido: ARS {conv(datos.importe_total):,.2f}."
    )
    logger.info(aviso)

    return datos.model_copy(
        update={
            "moneda": "ARS",
            "cotizacion": tasa,
            "items": items_ars,
            "importe_neto_gravado": (
                conv(datos.importe_neto_gravado) if datos.importe_neto_gravado is not None else None
            ),
            "importe_neto_no_gravado": conv(datos.importe_neto_no_gravado),
            "importe_exento": conv(datos.importe_exento),
            "iva_detalle": iva_detalle_ars,
            "percepciones": conv(datos.percepciones),
            "importe_total": conv(datos.importe_total),
            "advertencias": datos.advertencias + [aviso],
        }
    )
