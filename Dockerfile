FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py extractor.py odoo_client.py procesar_facturas.py schema.py ./

RUN mkdir -p entrada procesadas con_errores logs

# El heartbeat (logs/heartbeat) se reescribe en cada ciclo del modo
# --continuo. Si queda más viejo que esto, el contenedor se marca unhealthy
# (ej. el proceso se colgó). El margen es ancho a propósito porque acá
# adentro no sabemos qué INTERVALO_SEGUNDOS se configuró en tiempo de
# ejecución.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import pathlib,sys,time; p=pathlib.Path('logs/heartbeat'); sys.exit(0 if p.exists() and time.time()-p.stat().st_mtime < 600 else 1)"

CMD ["python", "procesar_facturas.py", "--continuo"]
