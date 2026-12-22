"""
Extracción de datos de una factura en PDF o imagen (foto/escaneo) usando
la API de Anthropic (Claude).

Claude puede leer PDFs e imágenes directamente (texto y también facturas
escaneadas/fotografiadas, gracias a su capacidad de visión), así que no
hace falta OCR ni parsers específicos por proveedor: se le manda el
archivo completo y un prompt con el esquema exacto que tiene que devolver.
"""
from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

from pydantic import ValidationError

from formatos_factura import mimetype_de
from schema import DatosFactura

logger = logging.getLogger("factura_odoo.extractor")

PROMPT_SISTEMA = """\
Sos un asistente contable experto en leer facturas de proveedores (en particular \
facturas argentinas con formato AFIP, pero también facturas de otros países o \
formatos libres). Tu tarea es leer el PDF o la imagen (foto o escaneo) adjunta e \
interpretar TODO su contenido con la mayor precisión posible.

Reglas importantes:
- Antes que nada, clasificá el documento en "es_comprobante_fiscal": ¿es una \
  factura/comprobante fiscal de compra (factura, "invoice", nota de crédito/débito), \
  sin importar el idioma o el país de origen? Muchos documentos que llegan a esta \
  bandeja NO son facturas aunque estén relacionados con un pago, por ejemplo: \
  comprobantes de transferencia bancaria, eCheques, resúmenes/extractos de cuenta, \
  remitos o notas de entrega, órdenes de compra/servicio, presupuestos o \
  cotizaciones. Esos casos van con "es_comprobante_fiscal": false y un motivo breve \
  en "motivo_no_fiscal". Una factura en inglés (o cualquier otro idioma) sigue \
  siendo "es_comprobante_fiscal": true, el idioma no cambia la clasificación. Una \
  factura o liquidación de un servicio (luz, gas, agua, telefonía, internet, \
  cuota de cooperativa, suscripción, honorarios, etc.) que cobra un cargo/consumo \
  a pagar TAMBIÉN es "es_comprobante_fiscal": true, aunque no tenga el formato \
  tradicional de factura AFIP A/B/C con CAE (ej. boletas de cooperativas de \
  servicios públicos): lo que importa es que sea el comprobante que respalda un \
  gasto real a pagar, no que tenga el formato AFIP estándar. Ante la duda, dejalo \
  en true (mejor que un humano revise de más a que se pierda una factura real): \
  usá false solo cuando estés razonablemente seguro de que el documento no es, en \
  sí mismo, un comprobante que respalda un gasto a pagar (por ejemplo porque es la \
  confirmación de un pago ya hecho, o un documento sin ningún importe a cobrar).
- Devolvé ÚNICAMENTE un objeto JSON válido, sin texto antes ni después, sin \
  markdown ni bloques de código.
- El JSON debe seguir EXACTAMENTE el esquema que te paso a continuación (mismos \
  nombres de campo). No agregues campos que no estén en el esquema.
- Si un dato no figura en la factura o no se puede leer con confianza, poné null \
  (o 0 para números, [] para listas, {{}} para objetos) según corresponda, y agregá \
  una entrada en "advertencias" explicando qué campo quedó incompleto y por qué.
- Los importes son números (no strings), usando punto como separador decimal, sin \
  separador de miles.
- Las fechas van en formato ISO YYYY-MM-DD.
- Si la factura tiene varias alícuotas de IVA, desglosalas en "iva_detalle" con la \
  alícuota como clave (ej: "21", "10.5") y el importe de IVA de esa alícuota como \
  valor.
- Sumá cada línea de "items" de forma consistente con los totales informados en la \
  factura; si hay una diferencia de redondeo o algo no cierra, decilo en \
  "advertencias" en vez de inventar un ajuste.
- Prestá especial atención a los renglones de totales al pie de la factura (neto \
  gravado, IVA, "Otros Tributos", percepciones, exento, no gravado). El campo \
  "percepciones" tiene que reflejar TODO importe que la factura sume aparte de los \
  ítems y el IVA para llegar al total (incluido cualquier renglón llamado "Otros \
  Tributos"), no solo percepciones impositivas en sentido estricto. Verificá que \
  items + IVA + percepciones + exento + no gravado = importe_total; si no cierra, \
  advertilo.
- Nunca inventes un CUIT, CAE o número de comprobante: si no se lee con claridad, \
  dejalo en null y advertí sobre eso.
- Los campos "proveedor_*" son SIEMPRE quien EMITE la factura (el vendedor/prestador \
  que cobra), nunca quien la RECIBE (el comprador). Ojo con las facturas de \
  vendedores individuales/monotributistas de MercadoLibre (formato "Contabilium"): \
  en ese diseño el bloque del COMPRADOR suele estar etiquetado literalmente "Razón \
  social: ALLTRACK S.A." seguido de su CUIT, mientras que el vendedor real aparece \
  arriba SIN esa etiqueta explícita (solo nombre, domicilio y CUIT), antes del \
  detalle de ítems y el CAE. Nunca pongas "ALLTRACK S.A." ni el CUIT 30716851210 (o \
  30-71685121-0) en proveedor_razon_social/proveedor_cuit: es nuestra propia \
  empresa, siempre la compradora en estas facturas, nunca el proveedor.
- Si el PDF contiene varias páginas o secciones con el mismo comprobante repetido \
  (por ejemplo el formato clásico argentino de "Original" / "Duplicado" / \
  "Triplicado", o directamente el mismo comprobante escaneado más de una vez), \
  NO generes una factura por cada copia ni sumes/dupliques ítems o importes por \
  tener varias copias: extraé los datos UNA sola vez, tomando como fuente la \
  primera copia que aparezca en el documento (la "Original" si está identificada \
  como tal, o si no la que figure primero). Ignorá por completo el resto de las \
  copias repetidas del mismo comprobante. En ese caso, completá \
  "ultima_pagina_copia_original" con el número de página (1 = primera página del \
  archivo) en la que termina esa primera copia; si el comprobante ocupa una sola \
  página por copia, va a ser simplemente 1. Si el documento NO tiene copias \
  repetidas (es un único comprobante, aunque ocupe varias páginas, ej. un detalle \
  de ítems largo), dejá "ultima_pagina_copia_original" en null.

Esquema JSON esperado (nombre_de_campo: tipo — descripción):
{schema_json}
"""


def _archivo_a_base64(ruta_archivo: Path) -> str:
    with open(ruta_archivo, "rb") as f:
        return base64.standard_b64encode(f.read()).decode("utf-8")


def _esquema_para_prompt() -> str:
    """Arma una descripción legible del esquema a partir del modelo pydantic."""
    campos = DatosFactura.model_fields
    lineas = []
    for nombre, info in campos.items():
        tipo = info.annotation
        descripcion = info.description or ""
        lineas.append(f"  - {nombre} ({tipo}): {descripcion}")
    # Además el detalle del sub-esquema de items
    lineas.append("  - items[] cada item tiene:")
    for nombre, info in ItemFacturaFields().items():
        lineas.append(f"      - {nombre}: {info}")
    return "\n".join(lineas)


def ItemFacturaFields():
    from schema import ItemFactura

    return {
        nombre: (info.description or "") for nombre, info in ItemFactura.model_fields.items()
    }


def extraer_datos_factura(
    ruta_pdf: Path,
    api_key: str,
    modelo: str = "claude-sonnet-4-5",
    max_reintentos: int = 2,
) -> DatosFactura:
    """
    Envía el PDF o imagen de la factura a Claude y devuelve los datos
    parseados y validados como DatosFactura. Lanza ValueError si, después
    de los reintentos, la respuesta no se puede validar contra el esquema.
    """
    import anthropic  # import local para que el resto del módulo no dependa de tenerlo instalado

    cliente = anthropic.Anthropic(api_key=api_key)
    archivo_b64 = _archivo_a_base64(ruta_pdf)
    media_type = mimetype_de(ruta_pdf.name)
    if not media_type:
        raise ValueError(f"Extensión de archivo no soportada: {ruta_pdf.name}")
    # Claude distingue el bloque de contenido según sea un PDF ("document")
    # o una foto/escaneo ("image"); el resto del prompt es igual para
    # ambos casos.
    tipo_bloque = "document" if media_type == "application/pdf" else "image"
    prompt = PROMPT_SISTEMA.format(schema_json=_esquema_para_prompt())

    ultimo_error = None
    mensajes = [
        {
            "role": "user",
            "content": [
                {
                    "type": tipo_bloque,
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": archivo_b64,
                    },
                },
                {
                    "type": "text",
                    "text": "Extraé los datos de esta factura siguiendo el esquema indicado. Respondé solo con el JSON.",
                },
            ],
        }
    ]

    for intento in range(1, max_reintentos + 2):
        logger.info("Consultando a Claude (%s) para %s [intento %d]", modelo, ruta_pdf.name, intento)
        respuesta = cliente.messages.create(
            model=modelo,
            max_tokens=8192,
            system=prompt,
            messages=mensajes,
        )
        texto = "".join(bloque.text for bloque in respuesta.content if bloque.type == "text").strip()
        texto = _limpiar_json(texto)

        try:
            datos_dict = json.loads(texto)
        except json.JSONDecodeError as e:
            ultimo_error = f"La respuesta no es JSON válido: {e}\n---\n{texto[:2000]}"
            logger.warning("Intento %d falló al parsear JSON: %s", intento, e)
            mensajes.append({"role": "assistant", "content": texto})
            mensajes.append(
                {
                    "role": "user",
                    "content": (
                        "Tu respuesta anterior no era JSON válido. Respondé de nuevo, "
                        "ÚNICAMENTE con el objeto JSON, sin texto adicional ni markdown."
                    ),
                }
            )
            continue

        try:
            return DatosFactura.model_validate(datos_dict)
        except ValidationError as e:
            ultimo_error = f"El JSON no cumple el esquema: {e}"
            logger.warning("Intento %d falló la validación del esquema: %s", intento, e)
            mensajes.append({"role": "assistant", "content": texto})
            mensajes.append(
                {
                    "role": "user",
                    "content": (
                        "El JSON no cumple exactamente el esquema pedido. Corregí estos "
                        f"errores y respondé de nuevo solo con el JSON corregido:\n{e}"
                    ),
                }
            )
            continue

    raise ValueError(f"No se pudo extraer un JSON válido de {ruta_pdf.name} tras {max_reintentos + 1} intentos. Último error: {ultimo_error}")


def _limpiar_json(texto: str) -> str:
    """Quita fences de markdown (```json ... ```) si Claude los agrega igual."""
    texto = texto.strip()
    if texto.startswith("```"):
        lineas = texto.splitlines()
        if lineas[0].startswith("```"):
            lineas = lineas[1:]
        if lineas and lineas[-1].strip().startswith("```"):
            lineas = lineas[:-1]
        texto = "\n".join(lineas).strip()
    return texto