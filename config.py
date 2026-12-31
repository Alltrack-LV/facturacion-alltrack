"""
Carga de configuración desde variables de entorno (.env).

Ver .env.example para la lista completa de variables con explicación de
cada una.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


def _cargar_dotenv_si_existe() -> None:
    """Carga un archivo .env en el directorio del script, si existe, sin
    requerir la librería python-dotenv como dependencia dura (pero la
    usamos si está instalada, que es lo recomendado)."""
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(Path(__file__).parent / ".env")
    except ImportError:
        ruta = Path(__file__).parent / ".env"
        if ruta.exists():
            for linea in ruta.read_text(encoding="utf-8").splitlines():
                linea = linea.strip()
                if not linea or linea.startswith("#") or "=" not in linea:
                    continue
                clave, _, valor = linea.partition("=")
                os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))


_cargar_dotenv_si_existe()


def _obligatoria(nombre: str) -> str:
    valor = os.environ.get(nombre)
    if not valor:
        raise RuntimeError(
            f"Falta la variable de entorno '{nombre}'. Copiá .env.example a .env y completala."
        )
    return valor


def _opcional_int(nombre: str) -> Optional[int]:
    valor = os.environ.get(nombre)
    if valor is None or valor.strip() == "":
        return None
    return int(valor)


def _opcional_bool(nombre: str, default: bool) -> bool:
    valor = os.environ.get(nombre)
    if valor is None or valor.strip() == "":
        return default
    return valor.strip().lower() in ("1", "true", "si", "sí", "yes")


def _opcional_int_con_default(nombre: str, default: int) -> int:
    valor = _opcional_int(nombre)
    return default if valor is None else valor


DIR_SCRIPT = Path(__file__).parent


def _ruta_config(nombre: str, default: str) -> Path:
    """Lee una carpeta desde el entorno. Si el valor es una ruta relativa,
    se resuelve relativa a la carpeta del script (no al directorio desde
    donde se invoca el script)."""
    valor = os.environ.get(nombre)
    if not valor or not valor.strip():
        valor = default
    ruta = Path(valor.strip())
    if not ruta.is_absolute():
        ruta = DIR_SCRIPT / ruta
    return ruta


@dataclass
class Config:
    # Odoo
    odoo_url: str
    odoo_db: str
    odoo_username: str
    odoo_api_key: str
    odoo_default_expense_account_id: Optional[int]
    odoo_percepciones_account_id: Optional[int]
    odoo_iva_no_corresponde_tax_id: Optional[int]
    odoo_iva_no_gravado_tax_id: Optional[int]
    odoo_default_journal_id: Optional[int]
    odoo_enable_l10n_ar: bool

    # Anthropic
    anthropic_api_key: str
    anthropic_model: str

    # Comportamiento
    crear_proveedor_si_no_existe: bool
    confirmar_factura_automaticamente: bool

    # Carpetas
    carpeta_entrada: Path
    carpeta_procesadas: Path
    carpeta_errores: Path
    carpeta_no_factura: Path

    # Modo continuo
    intervalo_segundos: int

    # Google Drive (fuente de las facturas)
    google_drive_folder_id: Optional[str]
    google_drive_credentials_file: Path

    @classmethod
    def desde_entorno(cls) -> "Config":
        return cls(
            odoo_url=_obligatoria("ODOO_URL").rstrip("/"),
            odoo_db=_obligatoria("ODOO_DB"),
            odoo_username=_obligatoria("ODOO_USERNAME"),
            odoo_api_key=_obligatoria("ODOO_API_KEY"),
            odoo_default_expense_account_id=_opcional_int("ODOO_DEFAULT_EXPENSE_ACCOUNT_ID"),
            odoo_percepciones_account_id=_opcional_int("ODOO_PERCEPCIONES_ACCOUNT_ID"),
            odoo_iva_no_corresponde_tax_id=_opcional_int("ODOO_IVA_NO_CORRESPONDE_TAX_ID"),
            odoo_iva_no_gravado_tax_id=_opcional_int("ODOO_IVA_NO_GRAVADO_TAX_ID"),
            odoo_default_journal_id=_opcional_int("ODOO_DEFAULT_JOURNAL_ID"),
            odoo_enable_l10n_ar=_opcional_bool("ODOO_ENABLE_L10N_AR", True),
            anthropic_api_key=_obligatoria("ANTHROPIC_API_KEY"),
            anthropic_model=os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5"),
            crear_proveedor_si_no_existe=_opcional_bool("CREAR_PROVEEDOR_SI_NO_EXISTE", True),
            confirmar_factura_automaticamente=_opcional_bool("CONFIRMAR_FACTURA_AUTOMATICAMENTE", True),
            carpeta_entrada=_ruta_config("CARPETA_ENTRADA", "entrada"),
            carpeta_procesadas=_ruta_config("CARPETA_PROCESADAS", "procesadas"),
            carpeta_errores=_ruta_config("CARPETA_ERRORES", "con_errores"),
            carpeta_no_factura=_ruta_config("CARPETA_NO_FACTURA", "no_es_factura"),
            intervalo_segundos=_opcional_int_con_default("INTERVALO_SEGUNDOS", 60),
            google_drive_folder_id=os.environ.get("GOOGLE_DRIVE_FOLDER_ID") or None,
            google_drive_credentials_file=_ruta_config(
                "GOOGLE_DRIVE_CREDENTIALS_FILE", "credentials/google_drive.json"
            ),
        )