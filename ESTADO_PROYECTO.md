# Estado del proyecto — fc_to_odoo

> **Migración de servidor (2026-12-18):** este proceso corre ahora en
> `alltrack@136.80.75.170`, en `/home/alltrack/administracion/proveedores/fc_to_odoo`
> (antes `35.255.9.85`, que se va a dar de baja; el repo también se movió de
> la cuenta `alltrack` a `Alltrack-LV`). Ver `C:\Proyectos\MIGRACION_SERVIDOR.md`
> para el detalle completo.

> Este archivo es para que Claude (u otra persona) pueda retomar el
> trabajo en este proyecto sin necesitar una explicación completa de
> nuevo, por ejemplo si se cambia de PC. Se mantiene actualizado a medida
> que se hacen cambios relevantes. Para instalación/uso paso a paso, ver
> `README.md`. Para un resumen de una línea, ver `leeme.txt`.

Última actualización: 2026-12-31.

## Qué es

Script en Python que automatiza la carga de facturas de proveedor a Odoo:
lee PDFs/imágenes de facturas, las interpreta con la API de Claude
(Anthropic), y crea la factura en Odoo, confirmándola automáticamente
(`CONFIRMAR_FACTURA_AUTOMATICAMENTE=true` por defecto — hay un control
posterior que la revisa ya confirmada; si Odoo rechaza la confirmación
queda en borrador con advertencia). Las facturas en USD se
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
- En producción corre vía **cron** (`crontab -l` del usuario `alltrack` en
  el servidor), cada 10 minutos: `venv/bin/python procesar_facturas.py`
  (modo normal, una pasada, no `--continuo`), con salida a
  `logs/cron.log`. El `Dockerfile`/`docker-compose.yml` del repo **no se
  usan actualmente** — el daemon de Docker está inactivo en el servidor
  (`systemctl is-active docker` → `inactive`). Si en algún momento se
  migra a Docker de verdad, falta además sacar la entrada de cron para no
  duplicar el procesamiento.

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
- `mapeo_tipo_costo.json` — mapeo proveedor (CUIT y/o razón social) → tipo
  y sub tipo de costo habitual, para precompletar esos campos en facturas
  de proveedores frecuentes (ver más abajo).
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

- **Se confirma la factura automáticamente** (`action_post`) después de
  crearla, salvo `CONFIRMAR_FACTURA_AUTOMATICAMENTE=false` en el `.env`.
  Decisión del dueño del proyecto (2026-12-31): hay un control posterior
  que revisa las facturas ya confirmadas. Si Odoo rechaza la confirmación
  (p. ej. línea sin impuesto), queda en borrador con advertencia — nunca
  se fuerza ni se oculta el error.
- Se completan los campos Studio `x_studio_ciclo_fiscal` y
  `x_studio_periodo_fiscal` en `account.move` a partir de la fecha de
  emisión (ejercicio arranca en septiembre), si esos campos existen en
  el Odoo de destino.
- Los ítems se cargan sin producto asociado, todos a la cuenta contable
  por defecto (`ODOO_DEFAULT_EXPENSE_ACCOUNT_ID`); no hay mapeo
  proveedor→cuenta todavía (ver "Próximos pasos" en el README).
- Duplicados se detectan por proveedor + número de comprobante + fecha de
  emisión (cae a solo proveedor+número si no hay fecha legible).
- Con la localización argentina, toda línea de factura necesita un
  impuesto del grupo IVA asignado (incluso al 0%) para poder confirmarse
  en Odoo. Nunca se deja una línea sin impuesto asignado, porque Odoo
  rechaza la factura al confirmarla:
  - **Facturas tipo C y facturas/comprobantes de proveedores del
    exterior**: no discriminan IVA, así que se les fuerza el impuesto
    "IVA No Corresponde" (`ODOO_IVA_NO_CORRESPONDE_TAX_ID`) en **todas**
    sus líneas, sin importar qué alícuota haya extraído la IA (podría
    venir mal leída, o ser el IVA/VAT de otro país — no se usa para
    buscar un impuesto local).
  - **Facturas locales (A/B)**: se busca el impuesto de compra que
    matchee la alícuota de cada línea; si Odoo no tiene uno configurado
    para esa alícuota (o no se detectaron ítems en la factura), esa
    línea también usa "IVA No Corresponde" como respaldo en vez de
    quedar sin impuesto.
  - Si `ODOO_IVA_NO_CORRESPONDE_TAX_ID` no está configurado, se advierte
    explícitamente (`advertencias`, y además cada línea afectada queda
    en `lineas_sin_impuesto_detectado`) en vez de fallar en silencio.
- Campos dudosos: la IA los deja en blanco + advertencia, nunca inventa
  un valor (mismo criterio para USD→ARS si no se puede determinar la
  cotización con confianza).
- Fuente de facturas: Google Drive tiene prioridad si
  `GOOGLE_DRIVE_FOLDER_ID` está seteado; si no, carpeta local
  `CARPETA_ENTRADA`. Un path por línea de comandos siempre gana (ignora
  Drive) y es para pruebas puntuales.
- **Tipo de costo / sub tipo de costo**: estos son los campos Studio
  `x_studio_costo_tipo` ("Tipo de Costo") y `x_studio_sub_tipo_costo_1`
  ("Sub Tipo Costo") de `account.move` (relacionados a los modelos custom
  `x_costo_categoria` y `x_costo_sub_categoria`, cuyo campo de descripción
  es `x_name`, no `name`). **Ojo**: en Odoo existe además otro par de
  campos con el mismo rótulo pero casi sin uso (`x_studio_tipo_de_costo` /
  `x_studio_sub_tipo_costo`, 4 y 0 facturas con valor respectivamente al
  momento de implementar esto) — probablemente un duplicado viejo de
  Studio; el script usa el par activo. `mapeo_tipo_costo.json` trae el
  mapeo de 140 proveedores: los primeros ~47 ("frecuentes") salieron de
  todo el historial de Odoo (umbral ≥3 facturas y ≥70% de consistencia);
  se amplió después a 140 barriendo TODAS las facturas de proveedor con
  fecha 2026-06-01 a 2026-10-01 — para los proveedores nuevos de ese
  rango se tomó la clasificación que ya tenían cargada a mano en Odoo
  cuando existía, y se consultó al usuario los pocos casos sin
  clasificación previa o ambiguos (ver detalle de esa conversación en el
  historial de chat; no quedó un script separado para repetirlo).
  `odoo_client.py` lo usa en `cargar_factura` para precompletar esos
  campos en facturas nuevas de esos proveedores (match por CUIT, o por
  similitud de razón social si la factura no trae CUIT — mismo criterio
  que para no duplicar proveedores). Si el proveedor no está en el
  archivo, o los campos no existen en esta instancia de Odoo, no hace
  nada (queda para completar a mano, como hasta ahora). Un match
  incorrecto se corrige en la revisión posterior en Odoo (ver
  confirmación automática más arriba). **Proveedores que se dejaron
  afuera a propósito** porque facturan rubros distintos según la
  factura, no uno fijo (asignarles un tipo fijo mal-clasificaría la
  mitad de sus facturas): Cooperativa Eléctrica de Gral. Pico (factura
  luz, internet Y publicidad), Telefónica Móviles (líneas + Google
  Cloud), M2M Data Global (compra de equipos vs. conectividad mensual),
  Google Argentina, Hologram, Larocca Juan Martín, Gabriel Matías Herbas
  Espinoza, El Jatib Darío Abel, Ledesma Delvalle Ignacio. **Cuidado al
  editar el archivo**: varios proveedores de la construcción del galpón
  (AISPLAC, Z Electricidad, Materiales Centro, Casa Pick, Sanitarios
  Gatón, Mexze Group, etc.) quedaron con "Proyectos / Galpón" porque fue
  el único proyecto que tuvieron hasta ahora — si en el futuro facturan
  para otro proyecto, van a necesitar revisión manual (el script no
  tiene forma de saber a qué proyecto corresponde cada factura nueva).

## Incidentes

- **2026-10-01 ~21:40 a 2026-10-05 ~11:20**: el proceso dejó de poder
  autenticarse en Odoo (`No se pudo autenticar en Odoo` cada 10 min en
  `logs/cron.log` del servidor), por lo que ninguna factura se cargó en
  todo ese lapso (de ninguna subcarpeta de Drive — ML, TC u OTRO; se
  detectó porque se acumularon archivos sin procesar en
  "a procesar/OTRO"). Causa: cambió el mail del usuario administrador de
  Odoo a `leandro.velasco@alltrack.com.ar`, y `ODOO_USERNAME` en el `.env`
  seguía apuntando al mail viejo (`info@alltrack.com.ar`). Se corrigió
  `ODOO_USERNAME` en el `.env` local y en el del servidor (con backup del
  `.env` anterior en el servidor), y se probó con una corrida manual que
  autenticó y procesó correctamente lo pendiente.

## Historial reciente (commits más recientes primero)

- `a5d491e` Evitar cargar a Alltrack como su propio proveedor por
  confusión de CUIT: la IA a veces toma el bloque del COMPRADOR (Alltrack)
  como si fuera el proveedor real, en formatos donde ese bloque dice
  literalmente "Razón social: ALLTRACK S.A." cerca de su CUIT
  (30-71685121-0) — pasa con facturas C de monotributistas de
  MercadoLibre (formato "Contabilium") y con algunos layouts de PDF que
  interlazan ambos CUITs. Se aclaró en el prompt de extracción
  (`extractor.py`) y se agregó un corte duro en
  `odoo_client.buscar_o_crear_proveedor` que compara el CUIT extraído
  contra el CUIT de la propia compañía en Odoo (`res.company.vat`) y
  tira `OdooError` si coinciden, en vez de terminar creando una factura
  de proveedor con Alltrack como proveedor. Detectado el 2026-12-01 al
  revisar un lote grande de facturas cayendo a error en Drive
  (`con_errores`): varios casos (Bustamante Victor Daniel, Tienda
  Ferretera SRL vía ML, West Fun S.A., e incluso una factura de VENTA de
  Alltrack a un cliente que se coló en la bandeja de entrada) coincidían
  con este patrón. Pendiente: reprocesar a mano las facturas que ya
  habían caído a error por este motivo antes del fix.
- *(sin commitear)* Ampliar la asignación de "IVA No Corresponde": ahora
  se fuerza en **todas** las líneas de facturas de proveedores del
  exterior/tipo C (antes solo en las de alícuota 0), y además se usa
  como respaldo en facturas locales cuando una línea no matchea ningún
  impuesto de compra configurado en Odoo (antes esas líneas quedaban sin
  impuesto, con solo una advertencia). Ver detalle en "Decisiones de
  diseño" arriba. Se agregaron 2 casos nuevos al smoke test
  (`tests/test_smoke.py`).
- `bd49f80` Precompletar "Tipo de Costo" / "Sub Tipo Costo" en facturas de
  proveedores frecuentes, a partir de `mapeo_tipo_costo.json` (140
  proveedores), y asignar "IVA No Corresponde" (vía
  `ODOO_IVA_NO_CORRESPONDE_TAX_ID`) en facturas tipo C/exterior para que
  no queden sin impuesto. Ver detalle en "Decisiones de diseño" arriba.
- `ace42a2` Cargar facturas en USD en dólares en Odoo, sin convertir a
  ARS: se les deja asociada la cotización BCRA de la fecha de emisión
  (`res.currency.rate`) para que Odoo valúe bien en pesos. De paso, se
  corrigieron dos bugs preexistentes en el smoke test
  (`tests/test_smoke.py`) que databan del commit `9be1995`.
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
  específicas por proveedor (el tipo/sub tipo de costo ya se resuelve
  automáticamente, ver arriba; la cuenta contable sigue siendo siempre la
  misma por defecto, `ODOO_DEFAULT_EXPENSE_ACCOUNT_ID`).
- Revisar/ampliar `mapeo_tipo_costo.json` con los proveedores frecuentes
  que quedaron afuera por tener historial inconsistente (ver advertencia
  de "Tipo de costo / sub tipo de costo" arriba): Cooperativa Eléctrica de
  Gral. Pico, M2M Data Global, Telefónica Móviles, Hologram, Google
  Argentina, entre otros — ahí el tipo de costo depende del contexto de
  cada factura, no solo del proveedor.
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
