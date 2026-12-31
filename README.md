# Carga automática de facturas de proveedor a Odoo

Script que lee facturas de proveedor en PDF o imagen (foto/escaneo: jpg,
png, webp, gif — con cualquier diseño/formato, ya sean digitales o
escaneadas), interpreta su contenido con IA (Claude) y las carga en Odoo, vía la API
de Odoo.

El objetivo es ahorrar el tipeo manual de cada factura. Por defecto
(`CONFIRMAR_FACTURA_AUTOMATICAMENTE=true`), el script también confirma
(`action_post`) la factura en Odoo; si Odoo la rechaza al confirmarla
(p. ej. falta un impuesto en alguna línea), queda en borrador con una
advertencia para revisar a mano. Se puede desactivar la confirmación
automática con `CONFIRMAR_FACTURA_AUTOMATICAMENTE=false` para que todas
queden siempre en borrador.

## Qué hace, paso a paso

1. Toma los PDFs/imágenes de facturas de proveedor pendientes en **Google
   Drive** (carpeta compartida de la empresa, si `GOOGLE_DRIVE_FOLDER_ID`
   está configurado), o si no de la carpeta de entrada local configurada
   (`CARPETA_ENTRADA`) — o de un archivo/carpeta puntual si se le pasa por
   línea de comandos, para pruebas manuales.
2. Le manda el archivo completo a Claude (API de Anthropic), que lo lee —
   PDF, texto o imagen escaneada/fotografiada, no importa el formato del
   proveedor — y devuelve los datos estructurados: proveedor, CUIT, tipo
   de comprobante, fecha, items, IVA desglosado, CAE, totales, etc.
3. **Si la factura está en dólares (USD)**, se carga en Odoo en dólares
   (no se convierte), y se deja asociada la cotización de referencia
   oficial del BCRA (Comunicación A 3500) de la fecha de emisión para
   que Odoo valúe bien en pesos (ver [Facturas en dólares](#facturas-en-dólares-usd)
   más abajo).
4. Busca el proveedor en Odoo por CUIT (o lo crea si no existe).
5. Busca los impuestos de compra correspondientes a cada alícuota de IVA.
6. Si ya existe una factura para el mismo proveedor + número de
   comprobante + fecha de emisión, no la duplica (ver [Duplicados](#cosas-para-tener-en-cuenta)
   más abajo).
7. Crea la factura (`account.move`, tipo "factura de proveedor") con
   todas las líneas, impuestos y una nota con el detalle de CAE /
   observaciones / advertencias de la extracción, y la confirma
   (salvo que falle la confirmación o esté desactivada, ver arriba).
8. Adjunta el PDF/imagen original de la factura a ese `account.move` en
   Odoo (se ve tanto en la lista de adjuntos como en el visor de la
   factura), para no tener que ir a buscarlo aparte a la hora de revisarla.
9. Mueve el archivo ya procesado, y lo renombra a `AAAA-MM-DD - RAZON
   SOCIAL - CUIT` + su extensión original (fecha de emisión, proveedor y
   CUIT tal como los leyó la IA):
   - Si se cargó bien (o era un duplicado): a
     `CARPETA_PROCESADAS/AAAA-MM/`, usando el año y mes de la **fecha de
     emisión** de la factura (o a `.../sin_fecha/` si no se pudo extraer
     una fecha válida).
   - Si falló: a `CARPETA_ERRORES/`, sin subcarpetas, para revisarlo a
     mano. Si la extracción no llegó a leer nada (ej. archivo corrupto),
     se conserva el nombre original en vez de inventar uno.
10. Deja un registro CSV de auditoría (`logs/auditoria_*.csv`) con el
    resultado de cada archivo procesado (nombre original y nombre final).

## Instalación

```bash
cd factura_odoo
python3 -m venv venv
source venv/bin/activate    # en Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Completá el archivo `.env` con:

- **Datos de Odoo**: URL del servidor, nombre de la base de datos, usuario
  y API key. La API key se genera en Odoo en *Ajustes → Usuarios y
  Compañías → Usuarios → (tu usuario) → Cuenta → Claves de API → Nueva
  clave de API*.
- **`ODOO_DEFAULT_EXPENSE_ACCOUNT_ID`**: el ID de la cuenta contable que se
  va a usar en cada línea de factura (como no armamos un maestro de
  productos, cada línea necesita una cuenta). Se puede ajustar después,
  factura por factura, en Odoo.
- **`ANTHROPIC_API_KEY`**: se genera en
  [console.anthropic.com](https://console.anthropic.com/settings/keys).
- **Carpetas** (`CARPETA_ENTRADA`, `CARPETA_PROCESADAS`, `CARPETA_ERRORES`):
  opcionales, con valores por defecto `entrada/`, `procesadas/` y
  `con_errores/` dentro del proyecto. Se crean solas si no existen. Podés
  apuntarlas a rutas absolutas (ej. una carpeta compartida en red) si
  querés.
- **Google Drive** (`GOOGLE_DRIVE_FOLDER_ID`, `GOOGLE_DRIVE_CREDENTIALS_FILE`):
  opcional — ver la sección [Carpeta de Google Drive](#carpeta-de-google-drive-como-fuente-de-facturas)
  más abajo para el paso a paso completo.

## Uso

Modo normal: procesa todo lo que esté pendiente en el origen configurado
— Google Drive si `GOOGLE_DRIVE_FOLDER_ID` está seteado, si no la carpeta
de entrada local (`CARPETA_ENTRADA`):

```bash
python procesar_facturas.py
```

También se puede apuntar a un archivo o carpeta LOCAL puntual (útil para
pruebas): en ese caso Google Drive se ignora, aunque esté configurado.

```bash
python procesar_facturas.py "/ruta/a/factura.pdf"
python procesar_facturas.py "/ruta/a/foto_factura.jpg"
python procesar_facturas.py "/ruta/a/carpeta_de_facturas/"
```

En todos los casos, cada archivo procesado se mueve automáticamente a
`CARPETA_PROCESADAS/AAAA-MM/` (según la fecha de emisión) o a
`CARPETA_ERRORES/` si falló — no hace falta ningún flag adicional. Si el
origen fue Google Drive, el mismo movimiento se replica DENTRO de Drive
(ver la sección de Drive más abajo).

Al terminar, revisá:

- La consola / el log en `logs/procesamiento.log` (rota solo cada
  medianoche; se guardan los últimos 30 días como
  `procesamiento.log.AAAAMMDD`).
- El CSV de auditoría `logs/auditoria_AAAAMMDD.csv` (uno por día), que
  lista archivo por archivo si se cargó, si era duplicada, o si dio
  error — y cualquier advertencia de la extracción.
- **En Odoo**, las facturas nuevas quedan en *Contabilidad → Proveedores →
  Facturas*, confirmadas (salvo las que Odoo rechazó al confirmarlas,
  que quedan en estado *Borrador* con una advertencia). Revisalas igual,
  sobre todo las que tengan advertencias en el CSV de auditoría.

## Carpeta de Google Drive como fuente de facturas

El proceso puede tomar las facturas directamente de una carpeta de
Google Drive compartida de la empresa, en vez de (o hasta que alguien
copie un archivo a) una carpeta local. Se conecta con una **cuenta de
servicio** de Google (no con el login de una persona), así que no
necesita que nadie inicie sesión ni hay tokens que renovar a mano.

### Configuración (una sola vez)

1. Andá a [console.cloud.google.com](https://console.cloud.google.com),
   creá (o elegí) un proyecto, y habilitá la **Google Drive API**
   (*APIs & Services → Library*, buscar "Google Drive API" → *Enable*).
2. Creá una **cuenta de servicio**: *IAM & Admin → Service Accounts →
   Create Service Account*. No hace falta asignarle ningún rol de IAM
   (el acceso se lo das después compartiendo la carpeta de Drive).
3. Dentro de esa cuenta de servicio, pestaña **Keys → Add Key → JSON**:
   se descarga un archivo `.json`. Guardalo en el servidor donde corre el
   proceso, por ejemplo en `credentials/google_drive.json` dentro del
   proyecto. **Es una credencial (como una contraseña): nunca la subas a
   un repositorio ni la compartas por chat/mail sin cifrar.**
4. Copiá el email de la cuenta de servicio (termina en
   `...iam.gserviceaccount.com`; está en la lista de cuentas de servicio
   y también dentro del JSON, campo `client_email`).
5. En Google Drive, creá (o abrí) la carpeta raíz donde la empresa va a
   dejar las facturas de proveedor (ej. "FACTURA PROVEEDORES"), click
   derecho → **Compartir**, y agregá ese email con permiso de **Editor**
   (no alcanza con "Lector": el proceso necesita mover los archivos a las
   subcarpetas "procesadas"/"con_errores" una vez que los procesa).
   Dentro de esa carpeta raíz, creá la subcarpeta **"a procesar"**, y
   dentro de "a procesar" las subcarpetas **"ML"**, **"TC"** y **"OTRO"**:
   ahí es donde hay que dejar los PDFs/imágenes pendientes (separados
   según su origen).
6. El **ID de la carpeta** es la parte final de su URL en el navegador:
   `https://drive.google.com/drive/folders/`**`ESTE_ES_EL_ID`** — usá el
   ID de la carpeta **raíz** (no el de "a procesar").
7. Completá en el `.env`:
   ```
   GOOGLE_DRIVE_CREDENTIALS_FILE=credentials/google_drive.json
   GOOGLE_DRIVE_FOLDER_ID=<el ID del paso 6>
   ```

### Cómo funciona una vez configurado

En cada ciclo (`--continuo`) o corrida, el proceso:

1. Lista los PDFs/imágenes que están dentro de **"a procesar/ML"**,
   **"a procesar/TC"** y **"a procesar/OTRO"** (no mira la raíz
   directamente, ni las subcarpetas "procesadas"/"con_errores", que usa
   como destino, no como origen).
2. Descarga cada uno a `CARPETA_ENTRADA` (carpeta de staging local; ya no
   hace falta que nadie copie archivos ahí a mano).
3. Lo procesa exactamente igual que en modo local (extracción con IA,
   carga a Odoo, adjunto del archivo, movimiento local a
   `CARPETA_PROCESADAS`/`CARPETA_ERRORES`).
4. Además, lo mueve y renombra DENTRO de Drive (mismo nombre
   `AAAA-MM-DD - RAZON SOCIAL - CUIT` + extensión original que usa
   localmente) a `procesadas/AAAA-MM/` o `con_errores/` (subcarpetas que
   crea solo la primera vez), para que no vuelva a aparecer como pendiente en el
   próximo ciclo. Cualquiera que mire la carpeta compartida en Drive va a
   ver el mismo ordenamiento y los mismos nombres que quedan localmente en
   el servidor.

Si el archivado dentro de Drive falla por algún motivo puntual (ej. un
corte de red), el archivo se vuelve a descargar en el próximo ciclo — no hay
riesgo de duplicar la factura en Odoo (la detección de duplicados de
proveedor + número + fecha ya cubre ese caso), solo se reintenta mover el
archivo en Drive.

## Facturas en dólares (USD)

Si Claude detecta que una factura está en dólares (`moneda: "USD"`), se
carga en Odoo **en dólares** (`currency_id` = USD, importes tal cual la
factura original) — no se convierte a pesos.

Para que Odoo valúe correctamente esa factura en pesos (asientos
contables, libro IVA), el script además consulta la cotización de
referencia y se la deja cargada a Odoo para esa fecha:

- **Cotización usada**: el tipo de cambio de referencia mayorista que
  publica el BCRA a diario, correspondiente a la Comunicación A 3500 (es
  la que se usa habitualmente para valuación contable/impositiva en
  Argentina). Se consulta en vivo contra la [API pública del
  BCRA](https://api.bcra.gob.ar) — no requiere API key ni configuración.
- **Fecha de la cotización**: la de la **fecha de emisión** de la
  factura (no la fecha en que se procesa). Es el criterio contable
  estándar.
- **Fines de semana / feriados**: el BCRA no publica cotización esos
  días, así que el script usa automáticamente la del último día hábil
  anterior disponible (busca hasta 10 días hacia atrás).
- **Cómo se aplica en Odoo**: si Odoo todavía no tiene una cotización
  cargada para USD en esa fecha exacta (`res.currency.rate`), el script
  crea una con el valor del BCRA. Si Odoo ya tiene una cargada para esa
  fecha (propia o traída de otro lado), **no se pisa** — se deja tal
  cual está en Odoo.
- **Trazabilidad**: se agrega una nota en la factura de Odoo (y en el
  CSV de auditoría) con el importe en USD, la fecha, el valor de la
  cotización usada y el equivalente aproximado en ARS.

**Si no se puede determinar la cotización con confianza** (no se pudo
leer la fecha de emisión, o el BCRA no responde / no tiene publicación
en los últimos 10 días), el script **no inventa un valor**: la factura
se carga igual en USD, pero sin dejar cargada una cotización en Odoo, y
agrega una advertencia para revisar/completar el tipo de cambio a mano
antes de confirmarla — mismo criterio que se usa para cualquier otro
dato dudoso de la extracción.

## Modo continuo (`--continuo`)

Para no tener que correr el script a mano cada vez, existe un modo que
queda corriendo indefinidamente, revisando el origen configurado (Drive o
`CARPETA_ENTRADA`) cada `INTERVALO_SEGUNDOS` (60 por defecto) y
procesando lo que vaya apareciendo:

```bash
python procesar_facturas.py --continuo
# o con un intervalo puntual, sin tocar el .env:
python procesar_facturas.py --continuo --intervalo 30
```

Se detiene de forma prolija (termina el ciclo en curso y sale con código
0) al recibir `SIGTERM` o `SIGINT` (`Ctrl+C`, o `docker stop`). Cada
ciclo actualiza `logs/heartbeat` con la hora actual — es lo que usa el
`HEALTHCHECK` del `Dockerfile` para saber si el proceso sigue vivo.

### Correrlo como contenedor Docker (uso pensado para producción)

El proyecto incluye `Dockerfile` y `docker-compose.yml`: el contenedor
corre `procesar_facturas.py --continuo` como proceso principal, y Docker
lo reinicia solo si se cae (`restart: unless-stopped`) — no hace falta
`cron` ni un servicio de sistema aparte.

```bash
cp .env.example .env   # completar credenciales, como en la instalación normal
docker compose up -d --build
docker compose logs -f            # ver el log en vivo
docker compose ps                 # ver el estado (incluye "healthy"/"unhealthy")
docker compose down                # detener (manda SIGTERM, apagado prolijo)
```

Las carpetas `entrada/`, `procesadas/`, `con_errores/`, `logs/` y
`credentials/` quedan mapeadas como volúmenes al mismo path relativo en
el host (ver `docker-compose.yml`), así que los archivos, los logs y la
credencial de Google Drive son visibles/editables desde afuera del
contenedor sin tener que entrar a él. Si estás usando Google Drive como
origen (recomendado en producción), el JSON de la cuenta de servicio va
en `./credentials/google_drive.json` en el host, antes de levantar el
contenedor.

## Cosas para tener en cuenta

- **Por defecto se confirma automáticamente cada factura cargada**
  (`CONFIRMAR_FACTURA_AUTOMATICAMENTE=true`), asumiendo que hay un
  control posterior que la revisa ya confirmada. La IA puede
  equivocarse (sobre todo en facturas de mala calidad de escaneo), así
  que si preferís una revisión humana previa a que impacte
  contablemente, poné `CONFIRMAR_FACTURA_AUTOMATICAMENTE=false` en el
  `.env` para que todas queden en borrador como antes.
- **Los "items" de cada factura se cargan sin producto asociado** (solo
  descripción, cantidad, precio e impuesto), usando la cuenta contable por
  defecto configurada en `.env`. Si querés que ciertos gastos vayan a
  cuentas distintas según el proveedor o el tipo de ítem, es una mejora
  natural para más adelante (por ejemplo, mapeando `proveedor → cuenta`).
- **Localización argentina (l10n_ar)**: si tu Odoo tiene el módulo de
  Argentina instalado, el script intenta completar el tipo de comprobante
  AFIP (Factura A/B/C, ND, NC) automáticamente. Si tu configuración de
  diarios/puntos de venta AFIP es particular, revisá ese campo en las
  primeras facturas cargadas antes de confiar en el mapeo.
- **Facturas por triplicado dentro de un mismo PDF**: si el PDF de una factura
  trae varias copias del mismo comprobante (el clásico "Original" /
  "Duplicado" / "Triplicado", o el mismo comprobante escaneado dos veces), se
  le indica a Claude que extraiga los datos una sola vez a partir de la
  primera copia, sin sumar ni duplicar ítems/importes por las copias
  repetidas. Además, el adjunto que queda en Odoo se recorta a solo esa
  primera copia (la "original") en vez de incluir las páginas repetidas; el
  archivo local archivado en `CARPETA_PROCESADAS/AAAA-MM/` (o su equivalente
  en Drive) sigue siendo el completo, con todas las copias, para no perder
  información.
- **Duplicados**: se detectan por proveedor + número de comprobante
  (`punto de venta-número`) + fecha de emisión, todo a la vez. Si volvés a
  correr el script sobre la misma factura (o el mismo proveedor manda el
  mismo archivo dos veces), no crea una segunda — la marca como
  "duplicada" en el CSV de auditoría y la mueve igual a
  `CARPETA_PROCESADAS/AAAA-MM/`. Si la factura extraída no trae fecha de
  emisión legible, el chequeo cae a solo proveedor + número (para no dejar
  de detectar el duplicado, aunque sea con menos precisión).
- **PDF/imagen adjunto en Odoo**: cada factura creada lleva adjunto el
  archivo original, tanto en la lista de adjuntos como en el visor de la
  factura (`message_main_attachment_id`, si tu versión de Odoo lo soporta).
  En una factura marcada como "duplicada" no se vuelve a adjuntar nada
  (se asume que la que ya está en Odoo lo tiene).
- **Costo**: cada factura implica una llamada a la API de Anthropic (se
  cobra por uso). Para volúmenes altos, conviene probar primero con un
  lote chico.
- **Campos dudosos**: si Claude no puede leer algo con confianza (un
  importe borroso, un CUIT ilegible, etc.), lo deja en blanco y agrega una
  advertencia — tanto en el CSV de auditoría como en la nota interna de la
  factura en Odoo — en vez de inventar un valor.
- **Movimiento y renombrado de archivos**: el script siempre mueve cada
  archivo que procesa (nunca queda en la carpeta de entrada), y lo
  renombra a `AAAA-MM-DD - RAZON SOCIAL - CUIT` conservando su extensión
  original (`.pdf`, `.jpg`, etc.). Si el proveedor o el CUIT no se
  pudieron leer, esa parte del nombre queda como `SIN-CUIT`; si no se leyó
  la fecha, como `SIN-FECHA`. Si dos facturas terminan con el mismo
  nombre final (ej. dos facturas del mismo proveedor el mismo día), no se
  pisan: se agrega un sufijo numérico al segundo archivo. El separador es
  " - " (no "|"): "|" es inválido en nombres de archivo de Windows.
- **Modo continuo**: si el proceso se cae a mitad de un archivo (ej. el
  contenedor se reinicia), ese archivo queda en `CARPETA_ENTRADA` tal cual
  estaba — no hay estado a medio escribir — y se vuelve a intentar solo en
  el próximo ciclo.
- **Google Drive**: el proceso solo mira PDFs/imágenes que estén dentro de
  `a procesar/ML`, `a procesar/TC` y `a procesar/OTRO` (no busca en la
  raíz ni en otras subcarpetas). El permiso compartido con la cuenta de
  servicio tiene que ser "Editor": con solo "Lector" puede leer los
  archivos pero no va a poder archivarlos en
  `procesadas/`/`con_errores/` dentro de Drive.
- **Formatos soportados**: PDF, JPG/JPEG, PNG, WEBP y GIF (ver
  `formatos_factura.py`). Cualquier otro tipo de archivo dentro de las
  carpetas de origen se ignora (no se lista como pendiente).
- **Cotización de facturas en USD**: solo se consulta cotización de
  referencia para facturas en dólares (`USD`); otras monedas extranjeras
  (EUR, etc.), si aparecieran, se siguen cargando tal cual, sin buscarles
  cotización automáticamente. Requiere que el servidor tenga salida a
  internet hacia `api.bcra.gob.ar` (puerto 443).

## Estructura del proyecto

```
factura_odoo/
├── procesar_facturas.py   # script principal (CLI / modo continuo)
├── extractor.py           # lectura de la factura con Claude -> JSON
├── odoo_client.py         # conexión y carga a Odoo (XML-RPC)
├── drive_client.py          # descarga/archivado en la carpeta de Google Drive
├── formatos_factura.py        # extensiones PDF/imagen soportadas y su mimetype
├── moneda.py                  # cotización BCRA de referencia para facturas en USD
├── cotizacion_bcra.py           # cliente de la API del BCRA (cotización oficial)
├── schema.py                     # esquema de datos de una factura (pydantic)
├── config.py                       # carga de configuración desde .env
├── requirements.txt
├── .env.example
├── Dockerfile
├── docker-compose.yml
├── entrada/                 # carpeta de entrada / staging (CARPETA_ENTRADA)
├── procesadas/               # facturas cargadas OK, en subcarpetas AAAA-MM
├── con_errores/              # facturas que no se pudieron procesar
├── credentials/               # JSON de la cuenta de servicio de Google Drive (no versionar)
└── tests/
    ├── test_smoke.py       # prueba de humo con datos simulados (Odoo)
    └── test_moneda.py      # prueba de humo de la cotización BCRA para facturas en USD
```

## Próximos pasos posibles (no incluidos todavía)

- Mapeo de productos/servicios recurrentes a cuentas contables
  específicas por proveedor.
- Lectura automática de una casilla de mail para disparar el
  procesamiento sin intervención manual (Google Drive ya está cubierto).
- Conciliación automática con órdenes de compra en Odoo, si empiezan a
  usarse.
