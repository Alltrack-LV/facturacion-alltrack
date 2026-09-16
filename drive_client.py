"""
Cliente de Google Drive (API v3) para traer las facturas de la carpeta
compartida de la empresa.

Autenticación: cuenta de servicio (service account). La carpeta de origen
en Drive tiene que estar compartida con el email de esa cuenta de
servicio, con permiso de "Editor" — no solo lectura, porque además de
descargar los PDFs/imágenes este cliente los mueve a subcarpetas
"procesadas" / "con_errores" dentro de la misma carpeta de Drive una vez
procesados.

Las facturas pendientes (PDF o imagen: ver formatos_factura.py) se leen
de las subcarpetas "a procesar/ML", "a procesar/TC" y "a procesar/OTRO"
dentro de la carpeta raíz (ver CARPETA_DRIVE_A_PROCESAR y
SUBCARPETAS_ORIGEN_DRIVE en procesar_facturas.py), no de la raíz
directamente.
"""
from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload

from formatos_factura import MIMETYPE_POR_EXTENSION

logger = logging.getLogger("factura_odoo.drive_client")

_SCOPES = ["https://www.googleapis.com/auth/drive"]
_MIME_CARPETA = "application/vnd.google-apps.folder"


class DriveError(RuntimeError):
    pass


class ArchivoDrive(NamedTuple):
    id: str
    nombre: str


class DriveClient:
    def __init__(self, credentials_file: Path):
        if not credentials_file.exists():
            raise DriveError(
                f"No se encontró el archivo de credenciales de Google Drive: {credentials_file}. "
                "Revisá GOOGLE_DRIVE_CREDENTIALS_FILE en el .env."
            )
        try:
            credenciales = service_account.Credentials.from_service_account_file(
                str(credentials_file), scopes=_SCOPES
            )
        except (ValueError, OSError) as e:
            raise DriveError(f"El archivo de credenciales de Google Drive ({credentials_file}) es inválido: {e}") from e

        self._service = build("drive", "v3", credentials=credenciales, cache_discovery=False)
        self._cache_subcarpetas: Dict[Tuple[str, str], str] = {}
        logger.info("Conectado a Google Drive como %s", credenciales.service_account_email)

    def _files(self):
        return self._service.files()

    # ------------------------------------------------------------------ #
    # Listado / descarga
    # ------------------------------------------------------------------ #
    def listar_facturas(self, carpeta_id: str) -> List[ArchivoDrive]:
        """PDFs e imágenes (jpg/png/webp/gif) directamente dentro de
        `carpeta_id` (no busca en subcarpetas: las subcarpetas son las de
        'procesadas'/'con_errores' que arma este mismo cliente, no hay que
        barrerlas de vuelta)."""
        mimetypes = " or ".join(f"mimeType='{m}'" for m in sorted(set(MIMETYPE_POR_EXTENSION.values())))
        query = f"'{carpeta_id}' in parents and ({mimetypes}) and trashed=false"
        archivos: List[ArchivoDrive] = []
        page_token = None
        try:
            while True:
                respuesta = (
                    self._files()
                    .list(
                        q=query,
                        fields="nextPageToken, files(id, name)",
                        spaces="drive",
                        pageToken=page_token,
                        supportsAllDrives=True,
                        includeItemsFromAllDrives=True,
                    )
                    .execute()
                )
                archivos.extend(ArchivoDrive(f["id"], f["name"]) for f in respuesta.get("files", []))
                page_token = respuesta.get("nextPageToken")
                if not page_token:
                    break
        except HttpError as e:
            raise DriveError(f"Error listando archivos de Drive (carpeta {carpeta_id}): {e}") from e
        return sorted(archivos, key=lambda a: a.nombre)

    def descargar(self, archivo: ArchivoDrive, destino: Path) -> None:
        try:
            request = self._files().get_media(fileId=archivo.id, supportsAllDrives=True)
            buffer = io.BytesIO()
            downloader = MediaIoBaseDownload(buffer, request)
            terminado = False
            while not terminado:
                _, terminado = downloader.next_chunk()
            destino.write_bytes(buffer.getvalue())
        except (HttpError, OSError) as e:
            raise DriveError(f"Error descargando '{archivo.nombre}' (id={archivo.id}) de Drive: {e}") from e

    # ------------------------------------------------------------------ #
    # Subcarpetas de destino (procesadas/AAAA-MM, con_errores) + mover
    # ------------------------------------------------------------------ #
    def _obtener_o_crear_subcarpeta(self, nombre: str, carpeta_padre_id: str) -> str:
        clave = (carpeta_padre_id, nombre)
        if clave in self._cache_subcarpetas:
            return self._cache_subcarpetas[clave]

        query = (
            f"'{carpeta_padre_id}' in parents and name='{nombre}' "
            f"and mimeType='{_MIME_CARPETA}' and trashed=false"
        )
        try:
            respuesta = (
                self._files()
                .list(
                    q=query,
                    fields="files(id, name)",
                    spaces="drive",
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                )
                .execute()
            )
            encontrados = respuesta.get("files", [])
            if encontrados:
                carpeta_id = encontrados[0]["id"]
            else:
                nueva = (
                    self._files()
                    .create(
                        body={"name": nombre, "mimeType": _MIME_CARPETA, "parents": [carpeta_padre_id]},
                        fields="id",
                        supportsAllDrives=True,
                    )
                    .execute()
                )
                carpeta_id = nueva["id"]
                logger.info("Creada subcarpeta '%s' en Drive (id=%s)", nombre, carpeta_id)
        except HttpError as e:
            raise DriveError(f"Error creando/buscando la subcarpeta '{nombre}' en Drive: {e}") from e

        self._cache_subcarpetas[clave] = carpeta_id
        return carpeta_id

    def ruta_subcarpeta(self, carpeta_raiz_id: str, *segmentos: str) -> str:
        """Id de carpeta_raiz/segmentos[0]/segmentos[1]/..., creando en Drive
        lo que no exista todavía (con caché, para no recrear en cada
        archivo)."""
        carpeta_id = carpeta_raiz_id
        for segmento in segmentos:
            carpeta_id = self._obtener_o_crear_subcarpeta(segmento, carpeta_id)
        return carpeta_id

    def mover(
        self, archivo_id: str, carpeta_origen_id: str, carpeta_destino_id: str, nuevo_nombre: Optional[str] = None
    ) -> None:
        """Mueve el archivo de carpeta_origen_id a carpeta_destino_id y, si
        se pasa nuevo_nombre, lo renombra en la misma llamada (a diferencia
        del filesystem local, Drive permite nombres repetidos sin problema,
        así que no hace falta resolver colisiones acá)."""
        body = {"name": nuevo_nombre} if nuevo_nombre else {}
        try:
            self._files().update(
                fileId=archivo_id,
                addParents=carpeta_destino_id,
                removeParents=carpeta_origen_id,
                body=body,
                fields="id, parents, name",
                supportsAllDrives=True,
            ).execute()
        except HttpError as e:
            raise DriveError(f"Error moviendo el archivo id={archivo_id} en Drive: {e}") from e
