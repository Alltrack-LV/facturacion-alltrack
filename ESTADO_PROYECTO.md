# Estado del proyecto — fc_to_odoo

> Este archivo es para que Claude (u otra persona) pueda retomar el
> trabajo en este proyecto sin necesitar una explicación completa de
> nuevo, por ejemplo si se cambia de PC. Se mantiene actualizado a medida
> que se hacen cambios relevantes. Para instalación/uso paso a paso, ver
> `README.md`. Para un resumen de una línea, ver `leeme.txt`.

Última actualización: 2026-09-24.

## Qué es

Script en Python que automatiza la carga de facturas de proveedor a Odoo:
lee PDFs/imágenes de facturas, las interpreta con la API de Claude
(Anthropic), y crea la factura en Odoo **en borrador** (nunca confirma
solo — siempre hay revisión humana después). Las facturas en USD se
cargan en Odoo en USD (no se convierten a ARS); se les asocia la
cotización de referencia del BCRA de la fecha de emisión para que Odoo
valúe bien en pesos. Detalle funcional completo en `README.md`.

## Dueño / contacto

Leandro Velasco (leandro.velasco@alltrack.com.ar) — Alltrack.

## Repositorio y deploy

- Repo: `https://github.com/alltrack/facturacion-alltrack.git`, branch
  `master`.
- Working dir local (esta PC): `C:\Proyectos\administracion\proveedores\fc_to_odoo`
- **Deploy**: automático vía GitHub Actions (`.github/workflows/deploy.yml`)
  en cada push a `master` — hace SSH al servidor
  (`alltrack@35.255.9.85`), `git pull` en
  `/home/alltrack/administracion/proveedores/fc_to_odoo` y
  `pip install -r requirements.txt`. **No hace falta desplegar a mano.**
- En producción corre dentro de un contenedor Docker
  (`docker compose up -d --build`, `Dockerfile` + `docker-compose.yml`),
  como `procesar_facturas.py --continuo`, con `restart: unless-stopped` y
  healthcheck basado en `logs/heartbeat`.

## Stack

- Python 3.14 (venv en `venv/`), sin framework — script standalone.
- Dependencias clave (`requirements.txt`): `anthropic` (extracción de
  datos de la factura vía IA), `pydantic` (schema/validación),
  `google-api-python-client` + `google-auth` (Google Drive, cuenta de
  servicio), `requests` (API pública del BCRA), `pypdf`.
- Integraciones externas: API de Odoo (XML-RPC), API de Anthropic
  (Claude), API pública del BCRA (`api.bcra.gob.ar`), Google Drive API.

## Arquitectura / archivos principales

- `procesar_facturas.py` — entry point CLI, orquesta todo el flujo
  (modo normal / `--continuo` / archivo o carpeta puntual).
- `extractor.py` — le manda el PDF/imagen a Claude y devuelve el JSON
  estructurado de la factura.
- `schema.py` — modelo pydantic de una factura extraída.
- `odoo_client.py` — todo lo de Odoo: conexión XML-RPC, búsqueda/alta de
  proveedor por CUIT, búsqueda de impuestos, detección de duplicados,
  creación del `account.move` en borrador, adjunto del PDF/imagen
  original.
- `moneda.py` + `cotizacion_bcra.py` — cotización de referencia (Com. A
  3500) del BCRA para facturas en USD (con fallback a días hábiles
  anteriores); la factura se carga en Odoo en USD, y `odoo_client.py` usa
  esa cotización para cargarle a Odoo el tipo de cambio de esa fecha
  (`res.currency.rate`) si Odoo todavía no tiene uno.
- `drive_client.py` — descarga desde `a procesar/ML|TC|OTRO` en Google
  Drive y archivado posterior en `procesadas/`/`con_errores/` dentro de
  Drive.
- `formatos_factura.py` — extensiones soportadas (pdf, jpg, jpeg, png,
  webp, gif) y su mimetype.
- `config.py` — carga de `.env`.
- `pdf_utils.py` — utilidades de manipulación de PDF (recorte de páginas,
  usado para quedarse solo con la copia "original" en facturas por
  triplicado).
- `tests/` — `test_smoke.py` (Odoo simulado) y `test_moneda.py`
  (conversión USD→ARS).

Carpetas de trabajo (locales, no versionadas): `entrada/`, `procesadas/`
(subcarpetas `AAAA-MM`), `con_errores/`, `logs/`, `credentials/`
(JSON de la cuenta de servicio de Google Drive — nunca commitear).

## Decisiones de diseño a tener en cuenta

- **Nunca se confirma una factura automáticamente** — es intencional,
  para que la IA no pueda equivocarse "en producción" sin revisión.
- Los ítems se cargan sin producto asociado, todos a la cuenta contable
  por defecto (`ODOO_DEFAULT_EXPENSE_ACCOUNT_ID`); no hay mapeo
  proveedor→cuenta todavía (ver "Próximos pasos" en el README).
- Duplicados se detectan por proveedor + número de comprobante + fecha de
  emisión (cae a solo proveedor+número si no hay fecha legible).
- Campos dudosos: la IA los deja en blanco + advertencia, nunca inventa
  un valor (mismo criterio para USD→ARS si no se puede determinar la
  cotización con confianza).
- Fuente de facturas: Google Drive tiene prioridad si
  `GOOGLE_DRIVE_FOLDER_ID` está seteado; si no, carpeta local
  `CARPETA_ENTRADA`. Un path por línea de comandos siempre gana (ignora
  Drive) y es para pruebas puntuales.

## Historial reciente (commits más recientes primero)

- *(sin commitear)* Las facturas en USD ya no se convierten a ARS: se
  cargan en Odoo en USD, y se les deja asociada la cotización BCRA de
  la fecha de emisión (`res.currency.rate`) para que Odoo valúe bien en
  pesos. De paso, se corrigieron dos bugs preexistentes en el smoke test
  (`tests/test_smoke.py`) que databan del commit `9be1995` y dejaban los
  tests rotos.
- `9be1995` Rechazar comprobantes no fiscales y corregir carga de
  facturas complejas.
- `baf0c92` Evitar duplicar items y adjuntar solo la copia original en
  facturas por triplicado.
- `a96e290` Actualizar ruta de deploy tras reorganizar carpetas en el
  servidor.
- `d8a84ef` Soportar imágenes (jpg/png/webp/gif) además de PDF.
- `321d5c0` Leer facturas desde `a procesar/ML|TC|OTRO` y setear origen
  en Odoo.

Para el detalle completo, `git log`.

## Próximos pasos posibles (pendiente, no iniciado)

- Mapeo de productos/servicios recurrentes a cuentas contables
  específicas por proveedor.
- Lectura automática de una casilla de mail para disparar el
  procesamiento (Drive ya cubre el caso principal).
- Conciliación automática con órdenes de compra en Odoo.

## Notas para retomar en otra PC

- Clonar el repo, crear `venv`, `pip install -r requirements.txt`,
  copiar `.env.example` a `.env` y completar credenciales (Odoo,
  Anthropic, Google Drive — ver README para el paso a paso de cada una).
- El JSON de la cuenta de servicio de Google Drive y el `.env` **no**
  están en el repo (contienen credenciales) — hay que llevarlos aparte
  (ej. gestor de contraseñas) si se cambia de máquina.
- Si es la PC de desarrollo (no el servidor de producción), no hace
  falta Docker: alcanza con correr `python procesar_facturas.py`
  directamente.
