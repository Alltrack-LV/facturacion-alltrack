#!/usr/bin/env python3
"""
Procesa facturas de proveedor en PDF o imagen (foto/escaneo: jpg, png,
webp, gif) y las carga a Odoo como facturas en borrador, usando IA
(Claude) para interpretar el contenido de cada factura sin importar el
formato del proveedor.

Uso:
    python procesar_facturas.py
    python procesar_facturas.py factura.pdf
    python procesar_facturas.py foto_factura.jpg
    python procesar_facturas.py carpeta_con_facturas/
    python procesar_facturas.py --continuo

Sin argumentos, el origen de las facturas es (en este orden):
    1. Google Drive, si GOOGLE_DRIVE_FOLDER_ID está configurado en el .env
       (se leen los PDFs/imágenes pendientes de las subcarpetas "a procesar/ML",
       "a procesar/TC" y "a procesar/OTRO" dentro de la carpeta raíz, se
       descarga cada uno a CARPETA_ENTRADA antes de procesarlo, y después
       se archiva DENTRO de Drive en procesadas/AAAA-MM o con_errores -sin
       distinguir origen-, igual que localmente).
    2. Si no, la carpeta local CARPETA_ENTRADA.
Si se pasa un archivo/carpeta puntual por línea de comandos, ese tiene
prioridad y Google Drive se ignora (modo manual/pruebas).

Con --continuo el script no termina después de una corrida: queda
corriendo, revisando el origen configurado cada INTERVALO_SEGUNDOS (o
--intervalo) hasta recibir SIGTERM/SIGINT. Pensado para ser el proceso
principal de un contenedor Docker con restart automático.

Cada archivo procesado se mueve automáticamente (localmente, y también
dentro de Drive si el origen fue Drive):
    - Si se cargó bien (o era un duplicado): a CARPETA_PROCESADAS/AAAA-MM/,
      usando el año y mes de la fecha de emisión de la factura.
    - Si la IA determina que el documento no es un comprobante fiscal
      (recibo, comprobante de transferencia, eCheque, orden de servicio,
      etc.): a CARPETA_NO_FACTURA/, sin subcarpetas, sin cargarse en Odoo.
    - Si falló: a CARPETA_ERRORES/, sin subcarpetas.

Requiere un archivo .env configurado (ver .env.example) con las
credenciales de Odoo y de Anthropic.

IMPORTANTE: las facturas se crean en Odoo y, salvo que
CONFIRMAR_FACTURA_AUTOMATICAMENTE=false, se confirman (action_post)
automáticamente. Si Odoo rechaza la confirmación (p. ej. falta un
impuesto), la factura queda en borrador con una advertencia para
revisar a mano.
"""
from __future__ import annotations

import argparse
import csv
import logging
import re
import signal
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from config import Config
from drive_client import ArchivoDrive, DriveClient, DriveError
from extractor import extraer_datos_factura
from formatos_factura import EXTENSIONES_SOPORTADAS
from moneda import determinar_cotizacion_si_corresponde
from odoo_client import OdooClient, OdooError
from schema import DatosFactura

DIR_SCRIPT = Path(__file__).parent
DIR_LOGS = DIR_SCRIPT / "logs"
ARCHIVO_HEARTBEAT = DIR_LOGS / "heartbeat"

# Dentro de la carpeta raíz de Drive, las facturas pendientes se leen de
# "a procesar/ML" y "a procesar/TC" (el origen distingue el tipo de
# factura; por ahora solo se usa para elegir la carpeta de lectura). Los
# destinos "procesadas"/"con_errores" siguen siendo únicos y planos (por
# AAAA-MM), sin distinguir origen.
CARPETA_DRIVE_A_PROCESAR = "a procesar"
SUBCARPETAS_ORIGEN_DRIVE = ("ML", "TC", "OTRO")

_RE_FECHA_ISO = re.compile(r"^\d{4}-\d{2}")
_RE_FECHA_ISO_COMPLETA = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_RE_CARACTERES_INVALIDOS_ARCHIVO = re.compile(r'[\\/:*?"<>]')


def configurar_logging(verbose: bool) -> None:
    DIR_LOGS.mkdir(exist_ok=True)
    nivel = logging.DEBUG if verbose else logging.INFO
    formato = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
    # TimedRotatingFileHandler en vez de un nombre de archivo fijo por
    # corrida: en modo --continuo el proceso puede quedar corriendo
    # semanas, así que el log tiene que rotar solo (a medianoche), no
    # calcularse una sola vez al arrancar.
    manejador_archivo = TimedRotatingFileHandler(
        DIR_LOGS / "procesamiento.log", when="midnight", backupCount=30, encoding="utf-8"
    )
    manejador_archivo.suffix = "%Y%m%d"
    logging.basicConfig(
        level=nivel,
        format=formato,
        handlers=[
            logging.StreamHandler(sys.stdout),
            manejador_archivo,
        ],
    )


def listar_facturas(ruta: Path) -> List[Path]:
    """PDFs e imágenes (ver EXTENSIONES_SOPORTADAS) directamente dentro de
    `ruta` si es una carpeta; si es un archivo puntual se devuelve tal
    cual, sin filtrar por extensión (se asume elegido a propósito)."""
    if ruta.is_file():
        return [ruta]
    if ruta.is_dir():
        return sorted(
            p for p in ruta.iterdir() if p.is_file() and p.suffix.lower() in EXTENSIONES_SOPORTADAS
        )
    raise FileNotFoundError(f"No existe el archivo o carpeta: {ruta}")


def mes_destino(datos: DatosFactura) -> str:
    """Subcarpeta AAAA-MM a partir de la fecha de emisión de la factura.
    Si no se pudo extraer una fecha válida, cae en 'sin_fecha'."""
    fecha = datos.fecha_emision
    if fecha and _RE_FECHA_ISO.match(fecha):
        return fecha[:7]
    return "sin_fecha"


def _sanear_para_nombre_archivo(texto: str, largo_maximo: int = 100) -> str:
    """Deja `texto` apto para ser parte de un nombre de archivo: saca
    separadores de path y caracteres reservados en Windows, colapsa
    espacios, y recorta a un largo razonable."""
    texto = _RE_CARACTERES_INVALIDOS_ARCHIVO.sub("-", texto)
    texto = texto.replace("|", "-")  # "|" es inválido en Windows; lo sacamos igual aunque ya no sea el separador
    texto = " ".join(texto.split())
    texto = texto.strip(" .")
    return texto[:largo_maximo].strip(" .") or "SIN-DATO"


def nombre_destino_archivo(datos: Optional[DatosFactura], nombre_original: str) -> str:
    """Nombre con el que se archiva el PDF/imagen ya procesado: 'AAAA-MM-DD
    - RAZON SOCIAL - CUIT' + la extensión original (.pdf, .jpg, etc.). Si
    no hay datos (ej. falló la extracción antes de poder leer nada), se
    conserva el nombre original.

    Se usa " - " como separador (no "|"): "|" es un carácter inválido para
    nombres de archivo en Windows, y estos archivos pueden terminar
    viéndose desde una PC Windows (Drive sincronizado, un recurso de red,
    etc.)."""
    if datos is None or not datos.proveedor_razon_social:
        return nombre_original

    fecha = datos.fecha_emision if (datos.fecha_emision and _RE_FECHA_ISO_COMPLETA.match(datos.fecha_emision)) else "SIN-FECHA"
    razon_social = _sanear_para_nombre_archivo(datos.proveedor_razon_social)
    cuit = _sanear_para_nombre_archivo(datos.proveedor_cuit) if datos.proveedor_cuit else "SIN-CUIT"
    extension = Path(nombre_original).suffix or ".pdf"

    return f"{fecha} - {razon_social} - {cuit}{extension}"


def mover_archivo(
    ruta_pdf: Path, carpeta_base: Path, subcarpeta: Optional[str] = None, nombre_destino: Optional[str] = None
) -> Path:
    """Mueve ruta_pdf a carpeta_base(/subcarpeta), creando las carpetas que
    hagan falta, y renombrándolo a `nombre_destino` (o conservando su
    nombre actual si no se pasa uno). Si ya existe un archivo con ese
    nombre en el destino, agrega un sufijo numérico para no pisarlo."""
    carpeta_destino = carpeta_base / subcarpeta if subcarpeta else carpeta_base
    carpeta_destino.mkdir(parents=True, exist_ok=True)

    nombre = nombre_destino or ruta_pdf.name
    destino = carpeta_destino / nombre
    contador = 2
    while destino.exists():
        destino = carpeta_destino / f"{Path(nombre).stem}_{contador}{Path(nombre).suffix}"
        contador += 1

    ruta_pdf.rename(destino)
    return destino


def escribir_fila_auditoria(archivo_csv: Path, fila: dict) -> None:
    existe = archivo_csv.exists()
    with open(archivo_csv, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(fila.keys()))
        if not existe:
            writer.writeheader()
        writer.writerow(fila)


@dataclass
class ResultadoProceso:
    resultado: str  # "cargada" | "duplicada" | "no_es_factura" | "error"
    # Subcarpeta AAAA-MM (o "sin_fecha") usada para archivar el PDF cuando
    # resultado != "error". None si dio error (se archiva sin subcarpeta).
    subcarpeta_procesadas: Optional[str] = None
    # Nombre final con el que quedó archivado (ver nombre_destino_archivo).
    nombre_archivo: str = ""
    # Ruta real donde quedó el PDF localmente (CARPETA_PROCESADAS o
    # CARPETA_ERRORES) si el movimiento local se pudo hacer. None si el
    # movimiento local falló (el archivo sigue en su ubicación original).
    ruta_local_final: Optional[Path] = None


def procesar_un_archivo(
    ruta_pdf: Path, config: Config, odoo: OdooClient, archivo_auditoria: Path, origen: Optional[str] = None
) -> ResultadoProceso:
    """`origen` es la subcarpeta de Drive de la que vino el archivo ("ML" /
    "TC" / "OTRO", ver SUBCARPETAS_ORIGEN_DRIVE), o None en modo local
    (carpeta/archivo pasado por línea de comandos, sin esa distinción).
    Se usa para completar el campo "Origen/Forma de Pago" en Odoo."""
    log = logging.getLogger("factura_odoo")
    fila_auditoria = {
        "archivo": ruta_pdf.name,
        "archivo_destino": "",
        "fecha_procesamiento": datetime.now().isoformat(timespec="seconds"),
        "origen": origen or "",
        "resultado": "",
        "invoice_id": "",
        "proveedor": "",
        "total": "",
        "advertencias": "",
        "error": "",
    }
    subcarpeta_procesadas: Optional[str] = None
    datos: Optional[DatosFactura] = None
    nombre_archivo_final = ruta_pdf.name
    ruta_local_final: Optional[Path] = None

    try:
        datos = extraer_datos_factura(ruta_pdf, api_key=config.anthropic_api_key, modelo=config.anthropic_model)
        log.info("Extraído: %s", datos.resumen())

        if not datos.es_comprobante_fiscal:
            log.warning(
                "%s: NO parece ser un comprobante fiscal (%s). No se carga en Odoo.",
                ruta_pdf.name,
                datos.motivo_no_fiscal or "sin motivo detallado",
            )
            fila_auditoria.update(
                {
                    "resultado": "no_es_factura",
                    "proveedor": datos.proveedor_razon_social,
                    "total": datos.importe_total,
                    "advertencias": datos.motivo_no_fiscal or "",
                }
            )
            nombre_archivo_final = nombre_destino_archivo(datos, ruta_pdf.name)
            fila_auditoria["archivo_destino"] = nombre_archivo_final
            try:
                ruta_local_final = mover_archivo(ruta_pdf, config.carpeta_no_factura, nombre_destino=nombre_archivo_final)
                log.info("%s: movido a %s", ruta_pdf.name, ruta_local_final)
            except OSError as e:
                log.warning("%s: no se pudo mover el archivo a %s (%s)", ruta_pdf.name, config.carpeta_no_factura, e)
        else:
            datos = determinar_cotizacion_si_corresponde(datos)

            resultado = odoo.crear_factura_borrador(datos, ruta_pdf, origen=origen)

            fila_auditoria.update(
                {
                    "resultado": "duplicada" if resultado.factura_duplicada else "cargada",
                    "invoice_id": resultado.invoice_id,
                    "proveedor": datos.proveedor_razon_social,
                    "total": datos.importe_total,
                    "advertencias": " | ".join(resultado.advertencias),
                }
            )

            if resultado.factura_duplicada:
                log.warning("%s: ya existía una factura equivalente (id=%s). No se creó una nueva.", ruta_pdf.name, resultado.invoice_id)
            else:
                log.info(
                    "%s: factura creada en Odoo (id=%s, proveedor %s%s)",
                    ruta_pdf.name,
                    resultado.invoice_id,
                    datos.proveedor_razon_social,
                    " - proveedor nuevo" if resultado.proveedor_creado else "",
                )
                if resultado.advertencias:
                    log.warning("%s: revisar -> %s", ruta_pdf.name, " | ".join(resultado.advertencias))
                if resultado.lineas_sin_impuesto_detectado:
                    log.warning(
                        "%s: no se encontró impuesto configurado en Odoo para estas líneas: %s",
                        ruta_pdf.name,
                        ", ".join(resultado.lineas_sin_impuesto_detectado),
                    )

            subcarpeta_procesadas = mes_destino(datos)
            nombre_archivo_final = nombre_destino_archivo(datos, ruta_pdf.name)
            fila_auditoria["archivo_destino"] = nombre_archivo_final
            try:
                ruta_local_final = mover_archivo(
                    ruta_pdf, config.carpeta_procesadas, subcarpeta_procesadas, nombre_archivo_final
                )
                log.info("%s: movido a %s", ruta_pdf.name, ruta_local_final)
            except OSError as e:
                log.warning("%s: no se pudo mover el archivo a %s (%s)", ruta_pdf.name, config.carpeta_procesadas, e)

    except Exception as e:  # noqa: BLE001 - queremos capturar todo para no cortar el lote
        log.exception("Error procesando %s", ruta_pdf.name)
        fila_auditoria.update({"resultado": "error", "error": str(e)})
        # Si la extracción llegó a completarse (el error fue después, ej. al
        # cargar en Odoo), igual tenemos "datos" y podemos armar el nombre
        # descriptivo. Si no, nombre_destino_archivo devuelve el nombre original.
        nombre_archivo_final = nombre_destino_archivo(datos, ruta_pdf.name)
        fila_auditoria["archivo_destino"] = nombre_archivo_final
        try:
            ruta_local_final = mover_archivo(ruta_pdf, config.carpeta_errores, nombre_destino=nombre_archivo_final)
            log.info("%s: movido a %s", ruta_pdf.name, ruta_local_final)
        except OSError as e2:
            log.warning("%s: no se pudo mover el archivo a %s (%s)", ruta_pdf.name, config.carpeta_errores, e2)
    finally:
        escribir_fila_auditoria(archivo_auditoria, fila_auditoria)

    return ResultadoProceso(
        resultado=fila_auditoria["resultado"],
        subcarpeta_procesadas=subcarpeta_procesadas,
        nombre_archivo=nombre_archivo_final,
        ruta_local_final=ruta_local_final,
    )


def procesar_lote(ruta: Path, config: Config, odoo: OdooClient, archivo_auditoria: Path) -> int:
    """Procesa todos los PDFs/imágenes disponibles en `ruta` en este
    momento (una pasada). Devuelve la cantidad de archivos encontrados y
    procesados."""
    log = logging.getLogger("factura_odoo")
    archivos = listar_facturas(ruta)
    for ruta_archivo in archivos:
        log.info("--- Procesando %s ---", ruta_archivo.name)
        procesar_un_archivo(ruta_archivo, config, odoo, archivo_auditoria)
    return len(archivos)


def _nombre_local_disponible(carpeta_local: Path, nombre: str) -> Path:
    """Ruta local dentro de carpeta_local para `nombre`, evitando pisar un
    archivo que ya esté ahí (ej. de un ciclo anterior que falló al
    archivarlo en Drive y volvió a descargarse)."""
    destino = carpeta_local / nombre
    contador = 2
    while destino.exists():
        destino = carpeta_local / f"{Path(nombre).stem}_{contador}{Path(nombre).suffix}"
        contador += 1
    return destino


def procesar_lote_drive(
    drive: DriveClient,
    carpeta_drive_id: str,
    carpeta_entrada: Path,
    config: Config,
    odoo: OdooClient,
    archivo_auditoria: Path,
) -> int:
    """Descarga a `carpeta_entrada` los PDFs/imágenes pendientes en Drive (los que
    están dentro de "a procesar/ML", "a procesar/TC" y "a procesar/OTRO",
    dentro de la carpeta raíz), los procesa igual que en modo local, y
    además los archiva DENTRO de Drive (procesadas/AAAA-MM o con_errores,
    espejo de lo local) para que no vuelvan a aparecer como pendientes en
    el próximo ciclo. Devuelve la cantidad de archivos encontrados y
    procesados."""
    log = logging.getLogger("factura_odoo")
    carpeta_a_procesar_id = drive.ruta_subcarpeta(carpeta_drive_id, CARPETA_DRIVE_A_PROCESAR)

    pendientes: List[Tuple[ArchivoDrive, str, str]] = []
    for subcarpeta in SUBCARPETAS_ORIGEN_DRIVE:
        carpeta_origen_id = drive.ruta_subcarpeta(carpeta_a_procesar_id, subcarpeta)
        try:
            archivos = drive.listar_facturas(carpeta_origen_id)
        except DriveError as e:
            log.error("No se pudo listar la carpeta de Drive '%s/%s': %s", CARPETA_DRIVE_A_PROCESAR, subcarpeta, e)
            continue
        pendientes.extend((archivo, carpeta_origen_id, subcarpeta) for archivo in archivos)

    for archivo, carpeta_origen_id, origen in pendientes:
        carpeta_entrada.mkdir(parents=True, exist_ok=True)
        ruta_local = _nombre_local_disponible(carpeta_entrada, archivo.nombre)
        try:
            drive.descargar(archivo, ruta_local)
        except DriveError as e:
            log.warning("No se pudo descargar '%s' de Drive: %s", archivo.nombre, e)
            continue

        log.info("--- Descargado de Drive, procesando: %s ---", archivo.nombre)
        resultado = procesar_un_archivo(ruta_local, config, odoo, archivo_auditoria, origen=origen)

        try:
            if resultado.resultado == "error":
                carpeta_destino_id = drive.ruta_subcarpeta(carpeta_drive_id, "con_errores")
            elif resultado.resultado == "no_es_factura":
                carpeta_destino_id = drive.ruta_subcarpeta(carpeta_drive_id, "no_es_factura")
            else:
                carpeta_destino_id = drive.ruta_subcarpeta(
                    carpeta_drive_id, "procesadas", resultado.subcarpeta_procesadas or "sin_fecha"
                )
            drive.mover(archivo.id, carpeta_origen_id, carpeta_destino_id, nuevo_nombre=resultado.nombre_archivo)
        except DriveError as e:
            log.warning(
                "'%s' se procesó (%s) pero no se pudo archivar dentro de Drive: %s. "
                "Va a volver a descargarse en el próximo ciclo (no se duplica en Odoo, "
                "solo se reintenta el archivado en Drive). No se borra la copia local por las dudas.",
                archivo.nombre,
                resultado.resultado,
                e,
            )
            continue

        # Ya quedó archivado en Drive (fuente de verdad): no hace falta
        # conservar una segunda copia en el disco local/del contenedor.
        ruta_local_a_borrar = resultado.ruta_local_final or ruta_local
        try:
            if ruta_local_a_borrar.exists():
                ruta_local_a_borrar.unlink()
                log.info("%s: copia local eliminada (ya quedó archivada en Drive).", archivo.nombre)
        except OSError as e:
            log.warning("No se pudo borrar la copia local %s: %s", ruta_local_a_borrar, e)

    return len(pendientes)


def _archivo_auditoria_de_hoy() -> Path:
    return DIR_LOGS / f"auditoria_{datetime.now():%Y%m%d}.csv"


def _instalar_manejador_apagado(evento_detener: threading.Event, log: logging.Logger) -> None:
    def _manejador(signum, _frame):
        nombre = signal.Signals(signum).name
        log.info("Señal %s recibida: se va a detener después del ciclo en curso.", nombre)
        evento_detener.set()

    signal.signal(signal.SIGTERM, _manejador)
    signal.signal(signal.SIGINT, _manejador)


def ejecutar_continuo(ejecutar_ciclo: Callable[[], int], descripcion_origen: str, intervalo: int) -> int:
    """Loop infinito: llama a `ejecutar_ciclo()` cada `intervalo` segundos,
    hasta recibir SIGTERM/SIGINT (ej. `docker stop`). `ejecutar_ciclo` es
    agnóstico del origen (carpeta local o Google Drive) y devuelve la
    cantidad de archivos procesados en esa pasada."""
    log = logging.getLogger("factura_odoo")
    detener = threading.Event()
    _instalar_manejador_apagado(detener, log)

    log.info(
        "Modo continuo activado. Origen: %s. Intervalo: %ss. (Ctrl+C o SIGTERM para detener)",
        descripcion_origen,
        intervalo,
    )

    while not detener.is_set():
        try:
            DIR_LOGS.mkdir(exist_ok=True)
            ARCHIVO_HEARTBEAT.write_text(datetime.now().isoformat(timespec="seconds"), encoding="utf-8")

            cantidad = ejecutar_ciclo()
            if cantidad:
                log.info("Ciclo terminado: %d factura(s) procesada(s).", cantidad)
            else:
                log.debug("Ciclo terminado: no había facturas nuevas en %s.", descripcion_origen)
        except Exception:  # noqa: BLE001 - un error inesperado en el ciclo no debe tumbar el proceso
            log.exception("Error inesperado en el ciclo de procesamiento. Se reintenta en %ss.", intervalo)

        detener.wait(intervalo)

    log.info("Modo continuo detenido de forma prolija.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Carga facturas de proveedor a Odoo usando IA para interpretarlas.")
    parser.add_argument(
        "ruta",
        type=Path,
        nargs="?",
        default=None,
        help=(
            "Archivo (PDF o imagen) o carpeta LOCAL con facturas. Si se pasa, tiene prioridad y se "
            "ignora Google Drive aunque esté configurado. Si se omite, se usa Google Drive "
            "(GOOGLE_DRIVE_FOLDER_ID) si está configurado, o si no CARPETA_ENTRADA del .env."
        ),
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Logging detallado (debug)")
    parser.add_argument(
        "--continuo",
        action="store_true",
        help=(
            "No procesa una vez y termina: queda corriendo, revisando el origen configurado "
            "cada --intervalo segundos hasta recibir SIGTERM/SIGINT."
        ),
    )
    parser.add_argument(
        "--intervalo",
        type=int,
        default=None,
        help="Segundos entre revisiones en modo --continuo (default: INTERVALO_SEGUNDOS del .env, o 60).",
    )
    args = parser.parse_args()

    configurar_logging(args.verbose)
    log = logging.getLogger("factura_odoo")

    try:
        config = Config.desde_entorno()
    except RuntimeError as e:
        log.error(str(e))
        return 1

    usando_origen_default = args.ruta is None
    ruta = args.ruta or config.carpeta_entrada
    if usando_origen_default:
        ruta.mkdir(parents=True, exist_ok=True)

    drive: Optional[DriveClient] = None
    if usando_origen_default and config.google_drive_folder_id:
        try:
            drive = DriveClient(config.google_drive_credentials_file)
        except DriveError as e:
            log.error(str(e))
            return 1

    odoo = OdooClient(config)
    try:
        odoo.conectar()
    except OdooError as e:
        log.error(str(e))
        return 1

    if drive is not None:
        descripcion_origen = f"Google Drive (carpeta id={config.google_drive_folder_id})"

        def ejecutar_ciclo() -> int:
            return procesar_lote_drive(
                drive, config.google_drive_folder_id, ruta, config, odoo, _archivo_auditoria_de_hoy()
            )
    else:
        descripcion_origen = str(ruta)

        def ejecutar_ciclo() -> int:
            return procesar_lote(ruta, config, odoo, _archivo_auditoria_de_hoy())

    if args.continuo:
        intervalo = args.intervalo if args.intervalo is not None else config.intervalo_segundos
        return ejecutar_continuo(ejecutar_ciclo, descripcion_origen, intervalo)

    log.info("Procesando facturas desde: %s", descripcion_origen)
    try:
        cantidad = ejecutar_ciclo()
    except FileNotFoundError as e:
        log.error(str(e))
        return 1

    if not cantidad:
        log.warning("No se encontraron facturas para procesar en %s", descripcion_origen)
        return 0

    log.info("Listo. Detalle de auditoría en: %s", _archivo_auditoria_de_hoy())
    log.info("Recordá: revisá las facturas con advertencias (las que no pudieron confirmarse quedaron en borrador).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
