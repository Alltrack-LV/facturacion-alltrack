"""
Esquema de datos para la información extraída de una factura de proveedor.

Este esquema está pensado para facturas argentinas (AFIP), pero la mayoría
de los campos son genéricos y sirven para cualquier país. Los campos
específicos de AFIP (CAE, punto de venta, letra del comprobante) quedan en
None si no aplican.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


class ItemFactura(BaseModel):
    """Una línea / renglón de la factura."""

    descripcion: str = Field(..., description="Descripción del producto o servicio tal como figura en la factura")
    cantidad: float = Field(1, description="Cantidad facturada")
    unidad_medida: Optional[str] = Field(None, description="Unidad de medida (ej: 'unidades', 'kg', 'hs')")
    precio_unitario: float = Field(..., description="Precio unitario sin IVA")
    porcentaje_bonificacion: float = Field(0, description="% de descuento/bonificación aplicado a la línea, si hay")
    subtotal: float = Field(..., description="Importe neto de la línea (sin IVA), después de bonificaciones")
    alicuota_iva: float = Field(
        0,
        description="Alícuota de IVA de la línea en porcentaje (0, 2.5, 5, 10.5, 21, 27). Usar 0 si no está gravada.",
    )


class DatosFactura(BaseModel):
    """Datos completos extraídos de una factura de proveedor."""

    # --- Clasificación del documento ---
    es_comprobante_fiscal: bool = Field(
        True,
        description=(
            "True si el documento ES una factura/comprobante fiscal de compra emitido por el "
            "proveedor (factura, invoice, nota de crédito/débito, en cualquier idioma o país). "
            "False si es otro tipo de documento que NO respalda por sí solo una compra: recibo o "
            "comprobante de pago/transferencia, eCheque, resumen/extracto de cuenta, remito o nota "
            "de entrega, orden de compra/servicio, presupuesto/cotización, etc. Ante la duda, dejalo "
            "en True y explicá la duda en 'advertencias' (mejor una factura real revisada de más que "
            "una factura real descartada por error)."
        ),
    )
    motivo_no_fiscal: Optional[str] = Field(
        None,
        description=(
            "Si es_comprobante_fiscal es False, breve explicación de qué tipo de documento es "
            "en realidad (ej: 'Comprobante de transferencia bancaria', 'eCheque', 'Orden de "
            "servicio, no factura'). Null si es_comprobante_fiscal es True."
        ),
    )

    # --- Identificación del comprobante ---
    tipo_comprobante: str = Field(
        ..., description="Tipo de comprobante tal como figura en la factura, ej: 'Factura A', 'Factura B', 'Factura C', 'Nota de Crédito A'"
    )
    letra: Optional[str] = Field(None, description="Letra del comprobante (A, B, C, M, X) si es una factura AFIP")
    codigo_afip_comprobante: Optional[str] = Field(
        None,
        description=(
            "Código numérico de tipo de comprobante AFIP (2 dígitos, ej: '01' Factura A, "
            "'06' Factura B, '11' Factura C, '17' Liquidación de Servicios Públicos Clase A), "
            "SOLO si figura impreso en el documento (suele aparecer cerca del encabezado, a "
            "veces como 'Cód. NN' o 'COD.NN'). No lo inventes ni lo deduzcas del tipo de "
            "comprobante: dejalo en null si no está impreso explícitamente."
        ),
    )
    punto_venta: Optional[str] = Field(None, description="Punto de venta, ej: '0003'")
    numero_comprobante: Optional[str] = Field(None, description="Número de comprobante, ej: '00012345'")
    fecha_emision: Optional[str] = Field(None, description="Fecha de emisión en formato ISO YYYY-MM-DD")
    fecha_vencimiento_pago: Optional[str] = Field(None, description="Fecha de vencimiento de pago en formato ISO YYYY-MM-DD, si figura")

    # --- Proveedor (emisor) ---
    proveedor_razon_social: str = Field(..., description="Razón social o nombre del proveedor que emite la factura")
    proveedor_cuit: Optional[str] = Field(None, description="CUIT del proveedor, formato XX-XXXXXXXX-X si es posible")
    proveedor_domicilio: Optional[str] = Field(None, description="Domicilio comercial del proveedor")
    proveedor_condicion_iva: Optional[str] = Field(
        None, description="Condición frente al IVA del proveedor (ej: 'Responsable Inscripto', 'Monotributista')"
    )
    proveedor_email: Optional[str] = Field(None, description="Email del proveedor si figura")
    proveedor_telefono: Optional[str] = Field(None, description="Teléfono del proveedor si figura")

    # --- Condiciones comerciales ---
    condicion_venta: Optional[str] = Field(None, description="Condición de venta: 'Contado', 'Cuenta corriente', etc.")
    moneda: str = Field("ARS", description="Código de moneda: 'ARS', 'USD', etc.")
    cotizacion: Optional[float] = Field(1, description="Cotización de la moneda a ARS si la factura está en moneda extranjera")

    # --- Detalle ---
    items: List[ItemFactura] = Field(default_factory=list, description="Líneas / renglones de la factura")

    # --- Totales ---
    importe_neto_gravado: Optional[float] = Field(None, description="Suma de importes netos gravados por IVA")
    importe_neto_no_gravado: float = Field(0, description="Importe no gravado por IVA")
    importe_exento: float = Field(0, description="Importe exento de IVA")
    iva_detalle: Dict[str, float] = Field(
        default_factory=dict,
        description="Desglose de IVA por alícuota, ej: {'21': 1234.56, '10.5': 45.0}. Las claves son el % como string.",
    )
    percepciones: float = Field(
        0,
        description=(
            "Total de 'Otros Tributos' / percepciones que la factura suma APARTE de los ítems y del IVA "
            "(percepciones de IIBB, IVA o Ganancias, tasas municipales, impuestos internos, etc.). "
            "Si la factura tiene una línea de totales llamada 'Otros Tributos' o similar, su importe va acá. "
            "Es un componente real del importe_total, no un dato informativo."
        ),
    )
    importe_total: float = Field(..., description="Importe total de la factura")

    # --- Datos AFIP (si es un comprobante electrónico argentino) ---
    cae: Optional[str] = Field(None, description="CAE (Código de Autorización Electrónico)")
    cae_vencimiento: Optional[str] = Field(None, description="Fecha de vencimiento del CAE en formato ISO YYYY-MM-DD")

    # --- Metadatos de la extracción ---
    ultima_pagina_copia_original: Optional[int] = Field(
        None,
        description=(
            "Solo si el PDF contiene el mismo comprobante repetido en copias sucesivas "
            "(ej. 'Original'/'Duplicado'/'Triplicado', o escaneado más de una vez): número "
            "de página (1 = primera página del archivo) en la que termina la PRIMERA copia "
            "(la 'Original', usada para esta extracción). Null si el documento NO tiene "
            "copias repetidas (todas sus páginas son parte de un único comprobante, ej. un "
            "detalle de ítems que continúa en la página 2)."
        ),
    )
    observaciones: Optional[str] = Field(None, description="Cualquier observación relevante que figure en la factura")
    advertencias: List[str] = Field(
        default_factory=list,
        description="Lista de advertencias sobre campos dudosos, ilegibles o inferidos por el modelo, para revisión manual",
    )
    confianza_extraccion: str = Field(
        "media", description="Confianza general de la extracción: 'alta', 'media' o 'baja'"
    )

    @field_validator("proveedor_cuit")
    @classmethod
    def _normalizar_cuit(cls, v: Optional[str]) -> Optional[str]:
        if not v:
            return v
        digitos = "".join(ch for ch in v if ch.isdigit())
        if len(digitos) == 11:
            return f"{digitos[0:2]}-{digitos[2:10]}-{digitos[10]}"
        return v

    def resumen(self) -> str:
        return (
            f"{self.tipo_comprobante} {self.punto_venta or '?'}-{self.numero_comprobante or '?'} "
            f"| {self.proveedor_razon_social} (CUIT {self.proveedor_cuit or 'desconocido'}) "
            f"| Total: {self.moneda} {self.importe_total:,.2f}"
        )