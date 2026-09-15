#!/bin/bash
# Correr UNA VEZ como usuario alltrack en 35.255.9.85
# Ejemplo: bash setup_servidor.sh

set -e

REPO_URL="$1"  # pasá la URL del repo como argumento
APP_DIR="/home/alltrack/facturacion"

if [ -z "$REPO_URL" ]; then
  echo "Uso: bash setup_servidor.sh <url-repo-github>"
  exit 1
fi

# Clonar repo
git clone "$REPO_URL" "$APP_DIR"
cd "$APP_DIR"

# Dependencias
python3 -m pip install --user -r requirements.txt

# Agregar clave pública de deploy a authorized_keys (ya deberías haberlo hecho)
echo "Acordate de agregar la clave pública al servidor:"
echo "  ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIIdBrIVgurDbI/mJOMHy1N1mCT87G5wTdXZ7DnbAMDIx deploy@facturacion"

# Cron: ejecutar procesar_facturas.py cada 10 minutos
CRON_JOB="*/10 * * * * cd $APP_DIR && python3 procesar_facturas.py >> $APP_DIR/logs/cron.log 2>&1"
( crontab -l 2>/dev/null | grep -v "procesar_facturas"; echo "$CRON_JOB" ) | crontab -

echo ""
echo "=== Setup completo ==="
echo "Cron instalado: $CRON_JOB"
echo ""
echo "Pasos manuales pendientes:"
echo "1. Copiar credentials/google_drive.json al servidor en $APP_DIR/credentials/"
echo "2. Crear $APP_DIR/.env con las variables de entorno"
echo "3. Verificar cron: crontab -l"
