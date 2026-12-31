"""
Cliente Odoo (XML-RPC) para cargar facturas de proveedor a partir de los
datos extraídos de un PDF o imagen.

La factura se crea en estado "borrador" (draft) y, si
`CONFIRMAR_FACTURA_AUTOMATICAMENTE` está activo (por defecto sí), se
confirma (`action_post`) automáticamente a continuación. Si Odoo la
rechaza al confirmarla (impuesto faltante, etc.), queda en borrador con
una advertencia para revisar a mano.
"""
from __future__ import annotations

import base64
import difflib
import json
import logging
import xmlrpc.client
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from config import Config
from formatos_factura import mimetype_de
from pdf_utils import recortar_a_primeras_paginas
from schema import DatosFactura

logger = logging.getLogger("factura_odoo.odoo_client")

# Mapeo de tipo de comprobante + letra -> código AFIP (l10n_latam.document.type)
# Cubre los tipos más comunes. Si el comprobante no matchea, se crea la
# factura igual pero sin el campo de tipo de documento AFIP (queda para
# completar a mano en Odoo).
_CODIGOS_AFIP = {
    ("factura", "a"): "01",
    ("nota de debito", "a"): "02",
    ("nota de débito", "a"): "02",
    ("nota de credito", "a"): "03",
    ("nota de crédito", "a"): "03",
    ("factura", "b"): "06",
    ("nota de debito", "b"): "07",
    ("nota de débito", "b"): "07",
    ("nota de credito", "b"): "08",
    ("nota de crédito", "b"): "08",
    ("factura", "c"): "11",
    ("nota de debito", "c"): "12",
    ("nota de débito", "c"): "12",
    ("nota de credito", "c"): "13",
    ("nota de crédito", "c"): "13",
}

# Nombres de campo candidatos para el "Tipo de Responsabilidad" ARCA/AFIP en
# res.partner. Varían según versión de Odoo (ARCA es el nombre nuevo de
# AFIP), por eso probamos varios y además hay un fallback dinámico más abajo.
_CAMPOS_RESPONSABILIDAD_CANDIDATOS = [
    "l10n_ar_afip_responsibility_type_id",
    "l10n_ar_arca_responsibility_type_id",
    "l10n_ar_responsibility_type_id",
]

# Condición frente al IVA (texto que devuelve la IA al leer la factura) ->
# palabra clave para buscar el registro correspondiente en el modelo de
# tipo de responsabilidad ARCA/AFIP.
_CONDICION_IVA_A_BUSQUEDA = {
    "responsable inscripto": "Responsable Inscripto",
    "iva responsable inscripto": "Responsable Inscripto",
    "monotributista": "Monotributo",
    "monotributo": "Monotributo",
    "responsable monotributo": "Monotributo",
    "pequeño contribuyente": "Monotributo",
    "exento": "Exento",
    "sujeto exento": "Exento",
    "iva sujeto exento": "Exento",
    "consumidor final": "Consumidor Final",
    "no responsable": "No Responsable",
    "no categorizado": "No Categorizado",
    "proveedor del exterior": "Proveedor del Exterior",
    "cliente del exterior": "Cliente del Exterior",
}


# Subcarpeta de origen en Drive (ver SUBCARPETAS_ORIGEN_DRIVE en
# procesar_facturas.py) -> valor a guardar en el campo Studio
# "Origen/Forma de Pago" (x_studio_origenforma_de_pago, selection) de
# account.move. El campo usa como valor interno el mismo texto que la
# etiqueta (opciones actuales: ML / TC / OTRO), así que el mapeo es
# identidad -- pero se deja explícito (en vez de usar `origen` directo)
# para no acoplar el nombre de la subcarpeta de Drive al valor interno del
# campo de Odoo, que puede volver a cambiar.
_CAMPO_ORIGEN = "x_studio_origenforma_de_pago"
_ORIGEN_DRIVE_A_VALOR_ODOO = {
    "ML": "ML",
    "TC": "TC",
    "OTRO": "OTRO",
}


# Campos Studio (account.move) para el ejercicio/ciclo fiscal de la empresa
# (ej. "2026-2027") y el período fiscal del comprobante (ej. "2026-12"), que
# hasta ahora se completaban a mano en cada factura.
_CAMPO_CICLO_FISCAL = "x_studio_ciclo_fiscal"
_CAMPO_PERIODO_FISCAL = "x_studio_periodo_fiscal"


def _ciclo_y_periodo_fiscal(fecha_emision: str) -> tuple[str, str]:
    """Ciclo fiscal y período fiscal a partir de la fecha de emisión
    (YYYY-MM-DD). El ejercicio de la empresa arranca el 1° de septiembre:
    un comprobante de septiembre a diciembre pertenece al ciclo que
    arranca ese mismo año calendario (ej. set-2026 a ago-2027 =
    "2026-2027"); de enero a agosto, al ciclo que arrancó el año
    calendario anterior. El período fiscal es simplemente el año-mes
    calendario del comprobante ("YYYY-MM")."""
    anio, mes = int(fecha_emision[:4]), int(fecha_emision[5:7])
    inicio_ciclo = anio if mes >= 9 else anio - 1
    ciclo_fiscal = f"{inicio_ciclo}-{inicio_ciclo + 1}"
    periodo_fiscal = fecha_emision[:7]
    return ciclo_fiscal, periodo_fiscal


# Umbral de similitud (0-1, ver difflib.SequenceMatcher.ratio) para
# considerar que el nombre de un proveedor extraído de una factura sin
# CUIT es "el mismo" que uno ya cargado en Odoo, y así evitar crear un
# proveedor duplicado por una variación menor de razón social entre
# facturas (ej. "CORPICO - Cooperativa Regional de Electricidad de
# General Pico Limitada" vs "... Electricidad, Obras y Otros Servicios
# de General Pico Limitada").
_UMBRAL_SIMILITUD_NOMBRE_PROVEEDOR = 0.85


# Proveedores cuyo nombre varía demasiado entre facturas (abreviado, con/sin
# "Obras y Otros Servicios", mal leído por la IA, etc.) como para que el
# umbral de similitud de arriba los detecte siempre como el mismo proveedor
# (ej. "CORPICO" a secas vs la razón social completa da ~15% de similitud).
# Para estos casos se fuerza una única razón social canónica antes de
# buscar/crear el proveedor en Odoo, en vez de depender del matching
# genérico. Clave: substring (en minúsculas) que debe estar en el nombre
# extraído por la IA; valor: (razón social canónica, substring que si está
# presente excluye el match -- para no confundir con una empresa distinta
# que comparte parte del nombre).
_RAZON_SOCIAL_CANONICA_POR_ALIAS = {
    "corpico": (
        "COOPERATIVA REGIONAL DE ELECTRICIDAD. OBRAS Y OTROS SERVICIOS DE GENERAL PICO LIMITADA",
        "comunicaciones",
    ),
}


def _normalizar_razon_social(nombre: str) -> str:
    nombre_norm = nombre.strip().lower()
    for alias, (canonica, excluye) in _RAZON_SOCIAL_CANONICA_POR_ALIAS.items():
        if alias in nombre_norm and excluye not in nombre_norm:
            return canonica
    return nombre


# Archivo con el mapeo proveedor (CUIT y/o razón social) -> tipo y sub tipo
# de costo habitual (ver mapeo_tipo_costo.json en la raíz del proyecto).
# Se usa para precompletar esos campos en facturas de proveedores
# frecuentes y evitar reclasificar a mano cada vez. Como la factura
# siempre queda en borrador, un match incorrecto se corrige en la
# revisión humana antes de confirmar, igual que cualquier otro dato
# extraído por la IA.
_RUTA_MAPEO_TIPO_COSTO = Path(__file__).parent / "mapeo_tipo_costo.json"
_CAMPO_TIPO_COSTO = "x_studio_costo_tipo"
_CAMPO_SUB_TIPO_COSTO = "x_studio_sub_tipo_costo_1"
_MODELO_TIPO_COSTO = "x_costo_categoria"
_MODELO_SUB_TIPO_COSTO = "x_costo_sub_categoria"


def _formatear_numero_documento(punto_venta, numero_comprobante) -> str:
    """Formato PPPPP-NNNNNNNN (punto de venta a 5 dígitos, número a 8),
    que es lo que espera el campo l10n_latam_document_number de Odoo (solo
    dígitos en cada parte: la letra del comprobante va aparte, en el campo
    'letra'/tipo de documento, no acá). Si la extracción coló algún
    caracter no numérico en punto_venta o numero_comprobante (ej. la IA
    concatenó la letra al número, tipo 'A00391752'), se descarta antes de
    formatear -- Odoo rechaza el valor completo si no es puramente
    numérico, y una letra de más no debería tumbar la carga de la
    factura."""
    solo_digitos_punto_venta = "".join(ch for ch in str(punto_venta) if ch.isdigit()) or "0"
    solo_digitos_numero = "".join(ch for ch in str(numero_comprobante) if ch.isdigit()) or "0"
    return f"{solo_digitos_punto_venta.zfill(5)}-{solo_digitos_numero.zfill(8)}"


class OdooError(RuntimeError):
    pass


@dataclass
class ResultadoCarga:
    invoice_id: int
    partner_id: int
    proveedor_creado: bool
    factura_duplicada: bool
    advertencias: List[str] = field(default_factory=list)
    lineas_sin_impuesto_detectado: List[str] = field(default_factory=list)


class OdooClient:
    def __init__(self, config: Config):
        self.cfg = config
        self._common = xmlrpc.client.ServerProxy(f"{config.odoo_url}/xmlrpc/2/common")
        self._models = xmlrpc.client.ServerProxy(f"{config.odoo_url}/xmlrpc/2/object")
        self._uid: Optional[int] = None
        self._tax_cache: Dict[str, Optional[int]] = {}
        self._currency_cache: Dict[str, Optional[int]] = {}
        self._campo_responsabilidad_cache = None  # None = no resuelto; False = no existe; tuple = (campo, modelo)
        self._responsabilidad_id_cache: Dict[tuple, Optional[int]] = {}
        self._proveedores_cache: Optional[List[tuple[int, str]]] = None
        self._mapeo_tipo_costo: Optional[List[dict]] = None
        self._tipo_costo_id_cache: Dict[tuple, Optional[int]] = {}
        self._cuit_propio_cache: Optional[str] = None  # "" = no se pudo resolver

    # ------------------------------------------------------------------ #
    # Conexión
    # ------------------------------------------------------------------ #
    def conectar(self) -> int:
        version = self._common.version()
        logger.info("Conectando a Odoo %s en %s", version.get("server_version"), self.cfg.odoo_url)
        uid = self._common.authenticate(self.cfg.odoo_db, self.cfg.odoo_username, self.cfg.odoo_api_key, {})
        if not uid:
            raise OdooError(
                "No se pudo autenticar en Odoo. Revisá ODOO_URL, ODOO_DB, ODOO_USERNAME y ODOO_API_KEY."
            )
        self._uid = uid
        logger.info("Autenticado en Odoo como uid=%s", uid)
        return uid

    def _execute(self, modelo: str, metodo: str, *args, **kwargs):
        if self._uid is None:
            self.conectar()
        try:
            return self._models.execute_kw(
                self.cfg.odoo_db, self._uid, self.cfg.odoo_api_key, modelo, metodo, list(args), kwargs
            )
        except xmlrpc.client.Fault as e:
            raise OdooError(f"Error de Odoo en {modelo}.{metodo}: {e.faultString}") from e

    def _modelo_existe(self, nombre_modelo: str) -> bool:
        try:
            return bool(self._execute("ir.model", "search", [("model", "=", nombre_modelo)], limit=1))
        except OdooError:
            return False

    def _campo_existe(self, modelo: str, campo: str) -> bool:
        try:
            campos = self._execute(modelo, "fields_get", [], attributes=["string"])
            return campo in campos
        except OdooError:
            return False

    # ------------------------------------------------------------------ #
    # Tipo de responsabilidad ARCA/AFIP (condición frente al IVA)
    # ------------------------------------------------------------------ #
    def _resolver_campo_responsabilidad(self):
        """Devuelve (nombre_campo, modelo_relacionado) del campo de "Tipo de
        Responsabilidad" ARCA/AFIP en res.partner, o None si no existe en
        este Odoo. Se resuelve una sola vez y se cachea."""
        if self._campo_responsabilidad_cache is not None:
            return self._campo_responsabilidad_cache or None

        try:
            campos = self._execute("res.partner", "fields_get", [], attributes=["string", "relation", "type"])
        except OdooError:
            self._campo_responsabilidad_cache = False
            return None

        for nombre in _CAMPOS_RESPONSABILIDAD_CANDIDATOS:
            info = campos.get(nombre)
            if info and info.get("relation"):
                self._campo_responsabilidad_cache = (nombre, info["relation"])
                return self._campo_responsabilidad_cache

        # Fallback: cualquier many2one cuya etiqueta mencione "responsab..."
        # junto con "arca" o "afip" (cubre renombres futuros del campo).
        for nombre, info in campos.items():
            if info.get("type") != "many2one":
                continue
            etiqueta = (info.get("string") or "").lower()
            if "responsab" in etiqueta and ("arca" in etiqueta or "afip" in etiqueta):
                self._campo_responsabilidad_cache = (nombre, info["relation"])
                return self._campo_responsabilidad_cache

        self._campo_responsabilidad_cache = False
        return None

    def _resolver_responsabilidad_id(self, condicion_iva: Optional[str]) -> Optional[int]:
        if not condicion_iva:
            return None
        campo = self._resolver_campo_responsabilidad()
        if not campo:
            return None
        _, modelo_relacionado = campo

        clave = condicion_iva.strip().lower()
        busqueda = _CONDICION_IVA_A_BUSQUEDA.get(clave)
        if not busqueda:
            # Intento genérico: probar el texto tal cual vino, sacando "IVA".
            busqueda = condicion_iva.replace("IVA", "").replace("iva", "").strip() or condicion_iva

        cache_key = (modelo_relacionado, busqueda.lower())
        if cache_key in self._responsabilidad_id_cache:
            return self._responsabilidad_id_cache[cache_key]

        resultados = self._execute(modelo_relacionado, "search", [("name", "ilike", busqueda)], limit=1)
        resultado_id = resultados[0] if resultados else None
        if resultado_id is None:
            logger.warning(
                "No se encontró un 'Tipo de Responsabilidad' que matchee '%s' (condición IVA: '%s') en %s",
                busqueda, condicion_iva, modelo_relacionado,
            )
        self._responsabilidad_id_cache[cache_key] = resultado_id
        return resultado_id

    def _completar_responsabilidad_si_falta(self, partner_id: int, datos: DatosFactura) -> None:
        """Para un proveedor YA EXISTENTE: si no tiene cargado el tipo de
        responsabilidad ARCA/AFIP, lo completa a partir de la condición de
        IVA leída en la factura. Nunca pisa un valor que ya esté cargado."""
        campo = self._resolver_campo_responsabilidad()
        if not campo:
            return
        nombre_campo, _ = campo
        try:
            registros = self._execute("res.partner", "read", [partner_id], fields=[nombre_campo])
        except OdooError:
            return
        if not registros or registros[0].get(nombre_campo):
            return  # ya tiene un valor cargado, no lo tocamos

        responsabilidad_id = self._resolver_responsabilidad_id(datos.proveedor_condicion_iva)
        if not responsabilidad_id:
            return
        try:
            self._execute("res.partner", "write", [partner_id], {nombre_campo: responsabilidad_id})
            logger.info("Completado '%s' del proveedor id=%s a partir de la factura", nombre_campo, partner_id)
        except OdooError as e:
            logger.warning("No se pudo completar '%s' del proveedor id=%s: %s", nombre_campo, partner_id, e)

    # ------------------------------------------------------------------ #
    # Proveedor
    # ------------------------------------------------------------------ #
    def _proveedores_existentes(self) -> List[tuple[int, str]]:
        """Cachea (id, name) de todos los proveedores (supplier_rank > 0)
        para el matching por similitud de nombre cuando no hay CUIT."""
        if self._proveedores_cache is None:
            resultados = self._execute(
                "res.partner", "search_read", [("supplier_rank", ">", 0)], fields=["name"]
            )
            self._proveedores_cache = [(r["id"], r["name"]) for r in resultados]
        return self._proveedores_cache

    def _buscar_proveedor_por_nombre_similar(self, nombre: str) -> Optional[int]:
        mejor_id: Optional[int] = None
        mejor_ratio = 0.0
        nombre_norm = nombre.strip().lower()
        for partner_id, nombre_existente in self._proveedores_existentes():
            ratio = difflib.SequenceMatcher(None, nombre_norm, nombre_existente.strip().lower()).ratio()
            if ratio > mejor_ratio:
                mejor_ratio = ratio
                mejor_id = partner_id
        if mejor_id is not None and mejor_ratio >= _UMBRAL_SIMILITUD_NOMBRE_PROVEEDOR:
            logger.info(
                "Proveedor '%s' matcheado por similitud de nombre (%.0f%%) con partner id=%s, sin CUIT en la factura",
                nombre,
                mejor_ratio * 100,
                mejor_id,
            )
            return mejor_id
        return None

    def _cuit_propia_empresa(self) -> Optional[str]:
        """CUIT (solo dígitos) de la compañía Odoo a la que nos conectamos.
        Se usa para detectar el caso en que la IA confundió el emisor
        (proveedor real) con el receptor de la factura (nosotros mismos),
        algo que pasa con cierto formato de facturas de vendedores
        individuales/monotributistas de MercadoLibre (ver
        buscar_o_crear_proveedor). Se resuelve una sola vez y se cachea."""
        if self._cuit_propio_cache is not None:
            return self._cuit_propio_cache or None
        try:
            compania = self._execute("res.company", "search_read", [], fields=["vat"], limit=1)
        except OdooError:
            self._cuit_propio_cache = ""
            return None
        vat = compania[0]["vat"] if compania and compania[0].get("vat") else ""
        self._cuit_propio_cache = "".join(ch for ch in vat if ch.isdigit())
        return self._cuit_propio_cache or None

    def buscar_o_crear_proveedor(self, datos: DatosFactura) -> tuple[int, bool]:
        """Devuelve (partner_id, fue_creado). Prioridad de matching: CUIT
        (fuente más confiable) y, si la factura no trae CUIT, similitud de
        nombre contra los proveedores ya cargados (para no duplicar
        proveedores por variaciones menores de razón social entre
        facturas del mismo proveedor)."""
        razon_social = _normalizar_razon_social(datos.proveedor_razon_social)

        if datos.proveedor_cuit:
            digitos_extraido = "".join(ch for ch in datos.proveedor_cuit if ch.isdigit())
            cuit_propio = self._cuit_propia_empresa()
            if cuit_propio and digitos_extraido == cuit_propio:
                raise OdooError(
                    f"El proveedor extraído ('{razon_social}', CUIT {datos.proveedor_cuit}) tiene el mismo "
                    "CUIT que nuestra propia empresa: la IA confundió el emisor (proveedor real) de la "
                    "factura con el receptor/comprador (nosotros). Esto pasa con algunos formatos de "
                    "vendedores de MercadoLibre donde el bloque del comprador dice literalmente 'Razón "
                    "social: ...' y la IA lo toma por error como si fuera el proveedor. Revisar el PDF "
                    "original y cargar la factura a mano."
                )

        partner_id = None
        if datos.proveedor_cuit:
            resultados = self._execute(
                "res.partner",
                "search",
                [("vat", "in", [datos.proveedor_cuit, datos.proveedor_cuit.replace("-", "")])],
                limit=1,
            )
            if resultados:
                partner_id = resultados[0]

        if partner_id is None and not datos.proveedor_cuit:
            partner_id = self._buscar_proveedor_por_nombre_similar(razon_social)

        if partner_id is not None:
            self._completar_responsabilidad_si_falta(partner_id, datos)
            return partner_id, False

        if not self.cfg.crear_proveedor_si_no_existe:
            raise OdooError(
                f"No se encontró el proveedor '{razon_social}' "
                f"(CUIT {datos.proveedor_cuit}) en Odoo y CREAR_PROVEEDOR_SI_NO_EXISTE está en false."
            )

        valores = {
            "name": razon_social,
            "supplier_rank": 1,
            "company_type": "company",
        }
        if datos.proveedor_cuit:
            valores["vat"] = datos.proveedor_cuit
        if datos.proveedor_domicilio:
            valores["street"] = datos.proveedor_domicilio
        if datos.proveedor_email:
            valores["email"] = datos.proveedor_email
        if datos.proveedor_telefono:
            valores["phone"] = datos.proveedor_telefono

        campo_responsabilidad = self._resolver_campo_responsabilidad()
        if campo_responsabilidad:
            responsabilidad_id = self._resolver_responsabilidad_id(datos.proveedor_condicion_iva)
            if responsabilidad_id:
                valores[campo_responsabilidad[0]] = responsabilidad_id

        partner_id = self._execute("res.partner", "create", valores)
        logger.info("Proveedor creado: %s (id=%s)", razon_social, partner_id)
        if self._proveedores_cache is not None:
            self._proveedores_cache.append((partner_id, razon_social))
        return partner_id, True

    # ------------------------------------------------------------------ #
    # Tipo de costo / sub tipo de costo
    # ------------------------------------------------------------------ #
    def _mapeo_tipo_costo_cargado(self) -> List[dict]:
        if self._mapeo_tipo_costo is None:
            if _RUTA_MAPEO_TIPO_COSTO.exists():
                with open(_RUTA_MAPEO_TIPO_COSTO, encoding="utf-8") as f:
                    self._mapeo_tipo_costo = json.load(f)
            else:
                self._mapeo_tipo_costo = []
        return self._mapeo_tipo_costo

    def _buscar_entrada_tipo_costo(self, datos: DatosFactura) -> Optional[dict]:
        """Busca en mapeo_tipo_costo.json la entrada del proveedor de esta
        factura: por CUIT (prioridad, mismo criterio que
        buscar_o_crear_proveedor) y, si no matchea, por similitud de razón
        social (mismo umbral que se usa para no duplicar proveedores)."""
        entradas = self._mapeo_tipo_costo_cargado()
        if not entradas:
            return None

        if datos.proveedor_cuit:
            cuit_sin_guiones = datos.proveedor_cuit.replace("-", "")
            for entrada in entradas:
                cuit_entrada = entrada.get("cuit")
                if cuit_entrada and cuit_entrada.replace("-", "") == cuit_sin_guiones:
                    return entrada

        nombre_norm = datos.proveedor_razon_social.strip().lower()
        mejor_entrada = None
        mejor_ratio = 0.0
        for entrada in entradas:
            ratio = difflib.SequenceMatcher(None, nombre_norm, entrada["razon_social"].strip().lower()).ratio()
            if ratio > mejor_ratio:
                mejor_ratio = ratio
                mejor_entrada = entrada
        if mejor_entrada is not None and mejor_ratio >= _UMBRAL_SIMILITUD_NOMBRE_PROVEEDOR:
            return mejor_entrada
        return None

    def _resolver_id_por_nombre(self, modelo: str, nombre: str) -> Optional[int]:
        """x_costo_categoria y x_costo_sub_categoria son modelos custom de
        Odoo Studio: su campo de descripción no es 'name' sino 'x_name'."""
        clave = (modelo, nombre)
        if clave in self._tipo_costo_id_cache:
            return self._tipo_costo_id_cache[clave]
        resultados = self._execute(modelo, "search", [("x_name", "=", nombre)], limit=1)
        resultado_id = resultados[0] if resultados else None
        if resultado_id is None:
            logger.warning(
                "No se encontró '%s' en %s para completar tipo/sub tipo de costo; revisar mapeo_tipo_costo.json.",
                nombre, modelo,
            )
        self._tipo_costo_id_cache[clave] = resultado_id
        return resultado_id

    def _valores_tipo_costo(self, datos: DatosFactura) -> dict:
        """Si el proveedor de la factura está en mapeo_tipo_costo.json,
        devuelve los valores para precompletar 'Tipo de Costo' y 'Sub Tipo
        Costo' (campos Studio de account.move). Si el proveedor no está
        mapeado, o esos campos no existen en esta instancia de Odoo, no
        hace nada: queda para completar a mano como hasta ahora."""
        entrada = self._buscar_entrada_tipo_costo(datos)
        if entrada is None:
            return {}
        if not self._campo_existe("account.move", _CAMPO_TIPO_COSTO) or not self._campo_existe(
            "account.move", _CAMPO_SUB_TIPO_COSTO
        ):
            return {}

        valores: dict = {}
        if entrada.get("tipo_costo"):
            tipo_id = self._resolver_id_por_nombre(_MODELO_TIPO_COSTO, entrada["tipo_costo"])
            if tipo_id:
                valores[_CAMPO_TIPO_COSTO] = tipo_id
        if entrada.get("sub_tipo_costo"):
            sub_id = self._resolver_id_por_nombre(_MODELO_SUB_TIPO_COSTO, entrada["sub_tipo_costo"])
            if sub_id:
                valores[_CAMPO_SUB_TIPO_COSTO] = sub_id
        return valores

    # ------------------------------------------------------------------ #
    # Impuestos / moneda
    # ------------------------------------------------------------------ #
    def buscar_impuesto_compra(self, alicuota: float) -> Optional[int]:
        clave = f"{alicuota:g}"
        if clave in self._tax_cache:
            return self._tax_cache[clave]

        if alicuota == 0:
            self._tax_cache[clave] = None
            return None

        resultados = self._execute(
            "account.tax",
            "search",
            [
                ("type_tax_use", "=", "purchase"),
                ("amount_type", "=", "percent"),
                ("amount", "=", alicuota),
                ("active", "=", True),
            ],
            limit=1,
        )
        tax_id = resultados[0] if resultados else None
        if tax_id is None:
            logger.warning("No se encontró impuesto de compra al %s%% en Odoo", alicuota)
        self._tax_cache[clave] = tax_id
        return tax_id

    @staticmethod
    def _factura_sin_iva_discriminado(datos: DatosFactura) -> bool:
        """Facturas C y facturas/comprobantes del exterior no discriminan
        IVA (alícuota 0 en todos sus ítems). La localización argentina
        igual exige que cada línea tenga asignado un impuesto del grupo
        IVA, y para estos casos tiene que ser específicamente "IVA No
        Corresponde" (no "Exento" ni "No Gravado": Odoo rechaza la factura
        si el impuesto no corresponde al tipo de comprobante).

        Las facturas del exterior no siempre dicen "exterior" en el tipo de
        comprobante que lee la IA (ej. Anthropic/Hologram: "Invoice/Receipt",
        en inglés) -- por eso también se las detecta por estar en una moneda
        distinta de ARS, que es una señal mucho más confiable de que no es
        un comprobante con formato AFIP argentino."""
        letra = (datos.letra or "").strip().lower()
        tipo = (datos.tipo_comprobante or "").strip().lower()
        moneda = (datos.moneda or "ARS").strip().upper()
        return letra == "c" or "exterior" in tipo or moneda != "ARS"

    def _tax_id_fallback(self, sin_iva_discriminado: bool) -> tuple[Optional[int], str, str]:
        """Impuesto a usar como reemplazo cuando una línea no tiene (o no
        debe tener) una alícuota real de IVA asignada. Devuelve (id, nombre
        del impuesto, variable de entorno correspondiente) para poder
        armar mensajes de advertencia consistentes.

        Facturas tipo C y del exterior: tiene que ser específicamente "IVA
        No Corresponde" (ver _factura_sin_iva_discriminado). El resto de
        los casos (facturas locales con algún ítem sin alícuota
        discriminada, percepciones, ajustes de total): "IVA No Gravado"."""
        if sin_iva_discriminado:
            return (
                self.cfg.odoo_iva_no_corresponde_tax_id,
                "IVA No Corresponde",
                "ODOO_IVA_NO_CORRESPONDE_TAX_ID",
            )
        return (
            self.cfg.odoo_iva_no_gravado_tax_id,
            "IVA No Gravado",
            "ODOO_IVA_NO_GRAVADO_TAX_ID",
        )

    def buscar_moneda(self, codigo: str) -> Optional[int]:
        codigo = (codigo or "ARS").upper()
        if codigo in self._currency_cache:
            return self._currency_cache[codigo]
        resultados = self._execute("res.currency", "search", [("name", "=", codigo)], limit=1)
        moneda_id = resultados[0] if resultados else None
        self._currency_cache[codigo] = moneda_id
        return moneda_id

    def _asegurar_cotizacion_bcra(
        self, moneda_id: int, fecha: str, tasa_bcra: float, advertencias: List[str]
    ) -> None:
        """Si Odoo no tiene ya una cotización cargada para `moneda_id` en
        `fecha`, crea una a partir de la cotización de referencia BCRA
        (Com. A 3500), para que la valuación en pesos que hace Odoo (
        asientos contables, libro IVA) coincida con la fuente oficial. Si
        ya existe una cotización para esa fecha, no se pisa (podría ser
        la que Odoo trajo de su propio proveedor de cotizaciones, o una
        cargada a mano) -- se deja tal cual está en Odoo."""
        try:
            existentes = self._execute(
                "res.currency.rate",
                "search",
                [("currency_id", "=", moneda_id), ("name", "=", fecha)],
                limit=1,
            )
            if existentes:
                return
            self._execute(
                "res.currency.rate",
                "create",
                {"currency_id": moneda_id, "name": fecha, "rate": 1 / tasa_bcra},
            )
            logger.info(
                "Cargada cotización BCRA en Odoo para moneda id=%s, fecha %s: $%.4f por unidad.",
                moneda_id, fecha, tasa_bcra,
            )
        except OdooError as e:
            advertencias.append(
                f"No se pudo cargar en Odoo la cotización BCRA (${tasa_bcra:,.4f}) del {fecha}: {e}. "
                f"Odoo va a usar el tipo de cambio que tenga configurado para esa fecha (o 1:1 si no "
                f"tiene ninguno); revisar antes de confirmar."
            )
            logger.warning("No se pudo cargar cotización BCRA en Odoo (moneda id=%s, fecha %s): %s", moneda_id, fecha, e)

    # ------------------------------------------------------------------ #
    # Duplicados
    # ------------------------------------------------------------------ #
    def buscar_factura_existente(
        self, partner_id: int, referencia: Optional[str], fecha_emision: Optional[str] = None
    ) -> Optional[int]:
        """Busca una factura de proveedor ya cargada para el mismo proveedor
        + número de comprobante (+ fecha de emisión, si se pudo extraer),
        para no duplicarla. Si no hay fecha, el chequeo cae a
        proveedor + número (más laxo, pero evita duplicar igual)."""
        if not referencia:
            return None
        dominio = [
            ("move_type", "=", "in_invoice"),
            ("partner_id", "=", partner_id),
            ("ref", "=", referencia),
        ]
        if fecha_emision:
            dominio.append(("invoice_date", "=", fecha_emision))
        resultados = self._execute("account.move", "search", dominio, limit=1)
        return resultados[0] if resultados else None

    # ------------------------------------------------------------------ #
    # Adjunto del PDF/imagen original
    # ------------------------------------------------------------------ #
    def adjuntar_archivo(
        self, invoice_id: int, ruta_pdf: Path, nombre_archivo: str, datos: Optional[DatosFactura] = None
    ) -> None:
        """Adjunta el PDF/imagen original de la factura al account.move
        creado, y lo marca como adjunto principal (para que Odoo lo
        muestre en el visor de la factura, no solo en la lista de
        adjuntos).

        Si `datos.ultima_pagina_copia_original` viene seteado (el PDF tenía
        el mismo comprobante repetido en copias sucesivas -Original/
        Duplicado/Triplicado-, ver schema.py), se adjunta solo hasta esa
        página en vez del archivo completo. El archivo local archivado
        sigue siendo el completo; el recorte es únicamente para lo que
        queda adjunto en Odoo."""
        try:
            contenido = ruta_pdf.read_bytes()
        except OSError as e:
            logger.warning("No se pudo leer %s para adjuntarlo en Odoo: %s", ruta_pdf, e)
            return

        if (
            datos is not None
            and datos.ultima_pagina_copia_original
            and mimetype_de(nombre_archivo) == "application/pdf"
        ):
            recortado = recortar_a_primeras_paginas(ruta_pdf, datos.ultima_pagina_copia_original)
            if recortado is not None:
                contenido = recortado
                logger.info(
                    "%s: contenía copias repetidas del comprobante; se adjunta en Odoo solo hasta la página %d (original).",
                    nombre_archivo,
                    datos.ultima_pagina_copia_original,
                )

        try:
            attachment_id = self._execute(
                "ir.attachment",
                "create",
                {
                    "name": nombre_archivo,
                    "res_model": "account.move",
                    "res_id": invoice_id,
                    "type": "binary",
                    "datas": base64.b64encode(contenido).decode("ascii"),
                    "mimetype": mimetype_de(nombre_archivo) or "application/octet-stream",
                },
            )
        except OdooError as e:
            logger.warning("No se pudo adjuntar el archivo de la factura id=%s en Odoo: %s", invoice_id, e)
            return

        if self._campo_existe("account.move", "message_main_attachment_id"):
            try:
                self._execute("account.move", "write", [invoice_id], {"message_main_attachment_id": attachment_id})
            except OdooError:
                pass  # no es crítico: el archivo ya quedó adjunto de todos modos

        logger.info("Archivo adjuntado a la factura id=%s (attachment id=%s)", invoice_id, attachment_id)

    # ------------------------------------------------------------------ #
    # Localización argentina (best-effort)
    # ------------------------------------------------------------------ #
    def _valores_l10n_ar(self, datos: DatosFactura) -> dict:
        if not self.cfg.odoo_enable_l10n_ar:
            return {}
        if not self._campo_existe("account.move", "l10n_latam_document_type_id"):
            return {}

        valores: dict = {}

        codigo = datos.codigo_afip_comprobante.strip() if datos.codigo_afip_comprobante else None

        if not codigo:
            clave = (datos.tipo_comprobante.strip().lower().replace("nota de crédito", "nota de credito"), (datos.letra or "").strip().lower())
            # normalizar variantes tipo "Factura A" -> ("factura", "a")
            tipo_base = clave[0].split(" ")[0] if "nota" not in clave[0] else " ".join(clave[0].split(" ")[:3])
            codigo = _CODIGOS_AFIP.get((tipo_base, clave[1])) or _CODIGOS_AFIP.get(clave)

        if codigo:
            try:
                # Odoo puede guardar el código con o sin cero a la izquierda
                # ("01" vs "1"); probamos ambas variantes.
                variantes_codigo = {codigo, codigo.lstrip("0") or "0"}
                doc_type = self._execute(
                    "l10n_latam.document.type", "search", [("code", "in", list(variantes_codigo))], limit=1
                )
                if doc_type:
                    valores["l10n_latam_document_type_id"] = doc_type[0]
                else:
                    logger.warning(
                        "No se encontró l10n_latam.document.type con código %s (comprobante: %s). "
                        "El campo 'Tipo de Documento' va a quedar vacío; completalo a mano.",
                        variantes_codigo,
                        datos.tipo_comprobante,
                    )
            except OdooError as e:
                logger.warning("No se pudo resolver el 'Tipo de Documento' de localización AR: %s", e)

        # Sin código AFIP (facturas/recibos del exterior, que no tienen el
        # formato de comprobante argentino): Odoo asigna solo el tipo de
        # documento "Invoices and Receipts from Abroad" por defecto según el
        # país del proveedor, pero no completa el número -- si no lo
        # hacemos nosotros, queda en blanco y hay que tipearlo a mano en
        # cada una de estas facturas (son muchas: Hologram, Anthropic, etc.
        # facturan por consumo, una factura chica por vez).
        if self._campo_existe("account.move", "l10n_latam_document_number"):
            if datos.punto_venta and datos.numero_comprobante:
                valores["l10n_latam_document_number"] = _formatear_numero_documento(
                    datos.punto_venta, datos.numero_comprobante
                )
            elif datos.numero_comprobante:
                # Sin punto de venta no corresponde el padding PPPPP-NNNNNNNN
                # (formato AFIP argentino): se guarda el número tal cual lo
                # extrajo la IA, como texto libre.
                valores["l10n_latam_document_number"] = str(datos.numero_comprobante).strip()

        return valores

    # ------------------------------------------------------------------ #
    # Ajuste de total (para comprobantes complejos donde la suma de ítems +
    # impuestos que calcula Odoo no cierra exactamente con el importe_total
    # real de la factura, ej. liquidaciones de servicios públicos con
    # muchas categorías/tributos). Que el total en Odoo coincida siempre
    # con el de la factura original es prioritario: un total desfasado
    # arrastra error a toda la gestión contable posterior.
    # ------------------------------------------------------------------ #
    def _ajustar_total_si_no_coincide(
        self, invoice_id: int, datos: DatosFactura, advertencias: List[str], narracion_partes: List[str]
    ) -> None:
        try:
            registro = self._execute("account.move", "read", [invoice_id], fields=["amount_total"])
        except OdooError as e:
            logger.warning("No se pudo leer el total cargado de la factura id=%s para verificarlo: %s", invoice_id, e)
            return

        total_odoo = registro[0]["amount_total"]
        diferencia = round(datos.importe_total - total_odoo, 2)
        if abs(diferencia) <= 1:
            return

        cuenta = self.cfg.odoo_percepciones_account_id or self.cfg.odoo_default_expense_account_id
        linea_ajuste = {
            "name": "Otros conceptos / ajuste (auto, para que el total coincida con la factura original)",
            "quantity": 1,
            "price_unit": diferencia,
        }
        if cuenta:
            linea_ajuste["account_id"] = cuenta
        tax_id_ajuste, _, _ = self._tax_id_fallback(self._factura_sin_iva_discriminado(datos))
        if tax_id_ajuste:
            linea_ajuste["tax_ids"] = [(6, 0, [tax_id_ajuste])]

        nota = (
            f"El total calculado a partir de los ítems (${total_odoo:,.2f}) no coincidía con el importe_total "
            f"de la factura original (${datos.importe_total:,.2f}); se agregó automáticamente una línea "
            f"'Otros conceptos / ajuste' por ${diferencia:,.2f} para que el total de Odoo coincida exactamente "
            f"con el de la factura. Revisá esa línea (y a qué cuenta/impuesto corresponde en realidad) antes de "
            f"confirmar."
        )
        try:
            self._execute(
                "account.move",
                "write",
                [invoice_id],
                {
                    "invoice_line_ids": [(0, 0, linea_ajuste)],
                    "narration": "\n".join(narracion_partes + [nota]),
                },
            )
        except OdooError as e:
            advertencias.append(
                f"El total calculado (${total_odoo:,.2f}) no coincide con el de la factura (${datos.importe_total:,.2f}) "
                f"y no se pudo agregar una línea de ajuste automática: {e}. Corregilo a mano antes de confirmar."
            )
            logger.warning("No se pudo agregar línea de ajuste a la factura id=%s: %s", invoice_id, e)
            return

        advertencias.append(nota)
        logger.info(
            "Factura id=%s: se agregó línea de ajuste de $%.2f para que el total coincida con la factura original.",
            invoice_id,
            diferencia,
        )

    def _confirmar_factura(self, invoice_id: int, advertencias: List[str]) -> None:
        """Confirma (action_post) la factura recién creada. Si Odoo la
        rechaza (p. ej. una línea sin impuesto, o un tipo de cambio
        faltante), la deja en borrador y agrega una advertencia en vez de
        propagar el error."""
        try:
            self._execute("account.move", "action_post", [invoice_id])
            logger.info("Factura id=%s confirmada automáticamente.", invoice_id)
        except OdooError as e:
            advertencias.append(
                f"No se pudo confirmar la factura automáticamente, quedó en borrador: {e}"
            )
            logger.warning("No se pudo confirmar la factura id=%s: %s", invoice_id, e)

    # ------------------------------------------------------------------ #
    # Creación de la factura
    # ------------------------------------------------------------------ #
    def crear_factura_borrador(
        self, datos: DatosFactura, ruta_pdf: Path, origen: Optional[str] = None
    ) -> ResultadoCarga:
        nombre_archivo = ruta_pdf.name
        advertencias = list(datos.advertencias)
        lineas_sin_impuesto: List[str] = []

        partner_id, proveedor_creado = self.buscar_o_crear_proveedor(datos)

        referencia = None
        if datos.punto_venta and datos.numero_comprobante:
            referencia = _formatear_numero_documento(datos.punto_venta, datos.numero_comprobante)
        elif datos.numero_comprobante:
            referencia = str(datos.numero_comprobante)

        existente = self.buscar_factura_existente(partner_id, referencia, datos.fecha_emision)
        if existente:
            detalle_fecha = f" y fecha '{datos.fecha_emision}'" if datos.fecha_emision else ""
            return ResultadoCarga(
                invoice_id=existente,
                partner_id=partner_id,
                proveedor_creado=proveedor_creado,
                factura_duplicada=True,
                advertencias=advertencias + [f"Ya existía una factura con referencia '{referencia}'{detalle_fecha} para este proveedor (id={existente}); no se creó una nueva."],
            )

        moneda_id = self.buscar_moneda(datos.moneda)

        if moneda_id is None and datos.moneda.strip().upper() != "ARS":
            advertencias.append(
                f"La factura está en {datos.moneda}, pero esa moneda no está activa en Odoo (Contabilidad → "
                f"Configuración → Monedas). Se va a crear con la moneda por defecto de la compañía y los "
                f"importes (expresados en {datos.moneda}) van a quedar mal escalados: activá la moneda antes "
                f"de confirmar, o corregí los importes a mano."
            )
            logger.warning(
                "Moneda '%s' no encontrada/activa en Odoo; la factura se va a crear con la moneda por defecto.",
                datos.moneda,
            )
        elif (
            moneda_id
            and datos.moneda.strip().upper() == "USD"
            and datos.cotizacion
            and datos.fecha_emision
        ):
            self._asegurar_cotizacion_bcra(moneda_id, datos.fecha_emision, datos.cotizacion, advertencias)

        sin_iva_discriminado = self._factura_sin_iva_discriminado(datos)

        lineas = []
        for item in datos.items:
            if sin_iva_discriminado:
                # Factura tipo C o de proveedor del exterior: nunca
                # discriminan IVA, así que se fuerza el impuesto de
                # reemplazo en todas sus líneas sin importar qué alícuota
                # haya extraído la IA (podría venir mal leída o ser el
                # IVA/VAT de otro país).
                tax_id, _, _ = self._tax_id_fallback(sin_iva_discriminado)
            else:
                tax_id = self.buscar_impuesto_compra(item.alicuota_iva)
                if tax_id is None:
                    # No hay en Odoo un impuesto de compra configurado para
                    # esa alícuota: en vez de dejar la línea sin impuesto (la
                    # localización argentina rechaza la factura al
                    # confirmarla), se usa el impuesto de reemplazo para que
                    # quede confirmable.
                    tax_id, _, _ = self._tax_id_fallback(sin_iva_discriminado)
            if tax_id is None:
                lineas_sin_impuesto.append(item.descripcion)

            linea = {
                "name": item.descripcion,
                "quantity": item.cantidad or 1,
                "price_unit": item.precio_unitario,
            }
            if self.cfg.odoo_default_expense_account_id:
                linea["account_id"] = self.cfg.odoo_default_expense_account_id
            if tax_id:
                linea["tax_ids"] = [(6, 0, [tax_id])]
            lineas.append((0, 0, linea))

        if not lineas:
            # Sin renglones detectados: se carga una sola línea con el total,
            # para no perder la factura, y se advierte para revisión manual.
            advertencias.append(
                "No se pudieron identificar renglones/items en la factura; se cargó una única línea con el importe total. Revisar manualmente."
            )
            linea = {
                "name": f"Factura {referencia or ''} - {datos.proveedor_razon_social}".strip(" -"),
                "quantity": 1,
                "price_unit": datos.importe_neto_gravado or datos.importe_total,
            }
            if self.cfg.odoo_default_expense_account_id:
                linea["account_id"] = self.cfg.odoo_default_expense_account_id
            # Sin ítems detectados no hay alícuota que buscar: se usa
            # directamente el impuesto de reemplazo (mismo criterio que una
            # línea normal sin impuesto encontrado, más abajo).
            tax_id_sin_items, _, _ = self._tax_id_fallback(sin_iva_discriminado)
            if tax_id_sin_items:
                linea["tax_ids"] = [(6, 0, [tax_id_sin_items])]
            else:
                lineas_sin_impuesto.append(linea["name"])
            lineas.append((0, 0, linea))

        tax_id_fallback, nombre_fallback, variable_fallback = self._tax_id_fallback(sin_iva_discriminado)
        if lineas_sin_impuesto and not tax_id_fallback:
            motivo = (
                "Es una factura tipo C o del exterior (no discrimina IVA)"
                if sin_iva_discriminado
                else "No se encontró en Odoo un impuesto de compra que matchee la alícuota de algunas líneas"
            )
            advertencias.append(
                f"{motivo}, pero no está configurado {variable_fallback} en el .env: los ítems "
                "quedaron sin impuesto asignado y la localización argentina va a rechazar la factura al "
                f"confirmarla. Asigná el impuesto '{nombre_fallback}' a mano en esta factura y configurá esa "
                "variable para que no vuelva a pasar."
            )

        # "Otros tributos" / percepciones: en las facturas argentinas es un
        # importe aparte de los ítems y del IVA (IIBB, tasas municipales,
        # impuestos internos, etc.). Si no se carga como línea, el total de
        # la factura en Odoo queda por debajo del importe real del comprobante.
        #
        # OJO: la localización argentina exige que toda línea tenga asignado
        # un impuesto del grupo "IVA" (incluso si es al 0%), y además valida
        # que sea el tipo correcto según el comprobante. Por decisión del
        # negocio, esta línea usa el mismo impuesto de reemplazo que los
        # ítems sin IVA discriminado (_tax_id_fallback): no se discrimina
        # IVA sobre percepciones/tributos de terceros, así que no corresponde
        # asignarle ninguna alícuota real.
        if datos.percepciones:
            cuenta_percepciones = (
                self.cfg.odoo_percepciones_account_id or self.cfg.odoo_default_expense_account_id
            )
            linea_percepciones = {
                "name": "Otros tributos / percepciones (según factura)",
                "quantity": 1,
                "price_unit": datos.percepciones,
            }
            if cuenta_percepciones:
                linea_percepciones["account_id"] = cuenta_percepciones
            tax_id_percepciones, _, variable_percepciones = self._tax_id_fallback(sin_iva_discriminado)
            if tax_id_percepciones:
                linea_percepciones["tax_ids"] = [(6, 0, [tax_id_percepciones])]
            else:
                advertencias.append(
                    "La línea 'Otros tributos / percepciones' quedó sin impuesto asignado. "
                    "En Odoo con localización argentina, toda línea necesita un impuesto del grupo IVA "
                    "(incluso al 0%) para poder confirmarse. Asignalo a mano en esta factura y configurá "
                    f"{variable_percepciones} en el .env para que no vuelva a pasar."
                )
            lineas.append((0, 0, linea_percepciones))

        # Verificación de que el total cargado va a coincidir con el de la
        # factura original. Si no cierra, se advierte en vez de cargarla
        # "a ciegas" con una diferencia silenciosa.
        total_calculado = (
            sum(item.subtotal for item in datos.items)
            + sum(datos.iva_detalle.values())
            + datos.percepciones
            + datos.importe_exento
            + datos.importe_neto_no_gravado
        )
        if abs(total_calculado - datos.importe_total) > 1:
            advertencias.append(
                f"El total calculado a partir de ítems + IVA + percepciones (${total_calculado:,.2f}) "
                f"no coincide con el importe total de la factura (${datos.importe_total:,.2f}). Revisar manualmente."
            )

        narracion_partes = [f"Cargada automáticamente desde: {nombre_archivo}", datos.resumen()]
        if datos.cae:
            narracion_partes.append(f"CAE: {datos.cae} (vto. {datos.cae_vencimiento or 'sin datos'})")
        if datos.observaciones:
            narracion_partes.append(f"Observaciones de la factura: {datos.observaciones}")
        if advertencias:
            narracion_partes.append("Advertencias de la extracción: " + " | ".join(advertencias))

        valores_factura = {
            "move_type": "in_invoice",
            "partner_id": partner_id,
            "invoice_date": datos.fecha_emision or None,
            "invoice_date_due": datos.fecha_vencimiento_pago or datos.fecha_emision or None,
            "ref": referencia,
            "invoice_line_ids": lineas,
            "narration": "\n".join(narracion_partes),
        }
        if moneda_id:
            valores_factura["currency_id"] = moneda_id
        if self.cfg.odoo_default_journal_id:
            valores_factura["journal_id"] = self.cfg.odoo_default_journal_id

        valor_origen = _ORIGEN_DRIVE_A_VALOR_ODOO.get(origen) if origen else None
        if valor_origen:
            if self._campo_existe("account.move", _CAMPO_ORIGEN):
                valores_factura[_CAMPO_ORIGEN] = valor_origen
            else:
                logger.warning(
                    "No existe el campo '%s' en account.move; no se pudo guardar el origen '%s'.",
                    _CAMPO_ORIGEN, origen,
                )

        if (
            datos.fecha_emision
            and self._campo_existe("account.move", _CAMPO_CICLO_FISCAL)
            and self._campo_existe("account.move", _CAMPO_PERIODO_FISCAL)
        ):
            ciclo_fiscal, periodo_fiscal = _ciclo_y_periodo_fiscal(datos.fecha_emision)
            valores_factura[_CAMPO_CICLO_FISCAL] = ciclo_fiscal
            valores_factura[_CAMPO_PERIODO_FISCAL] = periodo_fiscal

        valores_factura.update(self._valores_l10n_ar(datos))
        valores_factura.update(self._valores_tipo_costo(datos))

        invoice_id = self._execute("account.move", "create", valores_factura)
        logger.info("Factura creada en borrador: id=%s (%s)", invoice_id, referencia or nombre_archivo)

        self._ajustar_total_si_no_coincide(invoice_id, datos, advertencias, narracion_partes)

        self.adjuntar_archivo(invoice_id, ruta_pdf, nombre_archivo, datos)

        if self.cfg.confirmar_factura_automaticamente:
            self._confirmar_factura(invoice_id, advertencias)

        return ResultadoCarga(
            invoice_id=invoice_id,
            partner_id=partner_id,
            proveedor_creado=proveedor_creado,
            factura_duplicada=False,
            advertencias=advertencias,
            lineas_sin_impuesto_detectado=lineas_sin_impuesto,
        )