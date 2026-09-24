"""
Prueba de humo para la determinación de cotización de facturas en USD.
No pega contra la API real del BCRA: reemplaza
obtener_cotizacion_oficial_usd por una versión falsa, así el test es
determinístico y no depende de la red.

Correr con:
    python -m pytest tests/test_moneda.py -v
o directamente:
    python tests/test_moneda.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import moneda  # noqa: E402
from cotizacion_bcra import CotizacionError  # noqa: E402
from schema import DatosFactura, ItemFactura  # noqa: E402


def _factura_usd(**overrides) -> DatosFactura:
    base = dict(
        tipo_comprobante="Factura E",
        proveedor_razon_social="Proveedor Exterior LLC",
        fecha_emision="2026-09-10",
        moneda="USD",
        items=[
            ItemFactura(descripcion="Servicio A", cantidad=1, precio_unitario=700, subtotal=700, alicuota_iva=0),
            ItemFactura(descripcion="Servicio B", cantidad=1, precio_unitario=300, subtotal=300, alicuota_iva=0),
        ],
        importe_neto_gravado=0,
        importe_total=1000,
    )
    base.update(overrides)
    return DatosFactura(**base)


def test_factura_usd_queda_en_usd_con_cotizacion_bcra(monkeypatch):
    monkeypatch.setattr(moneda, "obtener_cotizacion_oficial_usd", lambda fecha, **kw: (1500.0, fecha))

    datos = _factura_usd()
    resultado = moneda.determinar_cotizacion_si_corresponde(datos)

    # La factura se sigue cargando en USD: no se tocan moneda ni importes.
    assert resultado.moneda == "USD"
    assert resultado.importe_total == 1000
    assert resultado.items[0].precio_unitario == 700
    assert resultado.items[1].subtotal == 300
    # Pero queda asociada la cotización de referencia BCRA para esa fecha.
    assert resultado.cotizacion == 1500.0
    assert any("se carga en Odoo en USD" in a for a in resultado.advertencias)
    # No se debe mutar el original (DatosFactura.model_copy devuelve una copia)
    assert datos.cotizacion != 1500.0


def test_no_toca_facturas_que_no_son_usd():
    datos = _factura_usd(moneda="ARS")
    resultado = moneda.determinar_cotizacion_si_corresponde(datos)
    assert resultado is datos  # ni siquiera se copia: se devuelve tal cual


def test_usd_sin_fecha_emision_queda_sin_cotizacion_determinada():
    datos = _factura_usd(fecha_emision=None)
    resultado = moneda.determinar_cotizacion_si_corresponde(datos)
    assert resultado.moneda == "USD"
    assert resultado.importe_total == 1000
    assert resultado.cotizacion is None
    assert any("sin fecha de emisión" in a for a in resultado.advertencias)


def test_fallo_de_bcra_deja_factura_en_usd_sin_cotizacion_determinada(monkeypatch):
    def _falla(fecha, **kw):
        raise CotizacionError("simulado: BCRA no responde")

    monkeypatch.setattr(moneda, "obtener_cotizacion_oficial_usd", _falla)

    datos = _factura_usd()
    resultado = moneda.determinar_cotizacion_si_corresponde(datos)

    assert resultado.moneda == "USD"
    assert resultado.importe_total == 1000
    assert resultado.cotizacion is None
    assert any("no se pudo obtener la cotización oficial" in a for a in resultado.advertencias)


def _correr_manual():
    """Permite `python tests/test_moneda.py` sin pytest instalado."""

    class _FakeMonkeypatch:
        def __init__(self):
            self._originales = []

        def setattr(self, obj, nombre, valor):
            self._originales.append((obj, nombre, getattr(obj, nombre)))
            setattr(obj, nombre, valor)

        def deshacer(self):
            for obj, nombre, valor in reversed(self._originales):
                setattr(obj, nombre, valor)

    mp = _FakeMonkeypatch()
    try:
        test_factura_usd_queda_en_usd_con_cotizacion_bcra(mp)
        test_no_toca_facturas_que_no_son_usd()
        test_usd_sin_fecha_emision_queda_sin_cotizacion_determinada()
        test_fallo_de_bcra_deja_factura_en_usd_sin_cotizacion_determinada(mp)
    finally:
        mp.deshacer()
    print("OK: test_moneda.py, las 4 pruebas pasaron.")


if __name__ == "__main__":
    _correr_manual()
