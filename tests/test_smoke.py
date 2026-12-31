"""
Prueba de humo (smoke test) que corre el flujo completo de mapeo a Odoo
SIN necesitar credenciales reales: se reemplaza el servidor XML-RPC de
Odoo por un objeto falso en memoria, y los datos de la factura se arman a
mano (simulando lo que devolvería la extracción con Claude).

Correr con:
    python -m pytest tests/test_smoke.py -v
o directamente:
    python tests/test_smoke.py
"""
import base64
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import Config  # noqa: E402
from odoo_client import OdooClient  # noqa: E402
from schema import DatosFactura, ItemFactura  # noqa: E402


class FakeExecuteKw:
    """Simula models.execute_kw(db, uid, key, model, method, args, kwargs) de Odoo."""

    def __init__(self):
        self.partners = {}
        self.moves = {}
        self.attachments = {}
        self._next_id = 1000

    def _nuevo_id(self):
        self._next_id += 1
        return self._next_id

    def __call__(self, db, uid, key, model, method, args, kwargs=None):
        kwargs = kwargs or {}

        if model == "res.company":
            if method == "search_read":
                return []

        if model == "res.partner":
            if method == "search":
                return []  # nunca lo encontramos -> se crea
            if method == "create":
                pid = self._nuevo_id()
                self.partners[pid] = args[0]
                return pid

        if model == "account.tax":
            if method == "search":
                return [1]
            return []

        if model == "res.currency":
            if method == "search":
                return [1]

        if model == "account.move":
            if method == "search":
                return []  # sin duplicados
            if method == "create":
                mid = self._nuevo_id()
                self.moves[mid] = args[0]
                return mid
            if method == "read":
                # El fake no simula el motor de impuestos real de Odoo: para
                # que _ajustar_total_si_no_coincide no dispare en este smoke
                # test, asumimos el único impuesto que usa la factura de
                # prueba (21%) sobre el neto de las líneas cargadas.
                move = self.moves[args[0][0]]
                neto = sum(linea["price_unit"] * linea.get("quantity", 1) for _, _, linea in move["invoice_line_ids"])
                return [{"amount_total": round(neto * 1.21, 2)}]
            if method == "action_post":
                return True

        if model == "res.currency.rate":
            if method == "search":
                return []
            if method == "create":
                return self._nuevo_id()

        if model == "ir.attachment":
            if method == "create":
                aid = self._nuevo_id()
                self.attachments[aid] = args[0]
                return aid

        if model == "l10n_latam.document.type":
            return []

        if model in ("account.move", "res.partner") and method == "fields_get":
            return {}

        # fields_get genérico -> decimos que no existe el campo, así se
        # desactiva el bloque de localización AR en el smoke test
        if method == "fields_get":
            return {}

        raise AssertionError(f"Llamada no simulada: {model}.{method}({args}, {kwargs})")


class FakeCommon:
    def version(self):
        return {"server_version": "17.0-fake"}

    def authenticate(self, db, username, api_key, ctx):
        return 1


def _config_de_prueba() -> Config:
    return Config(
        odoo_url="http://fake-odoo.local",
        odoo_db="fake_db",
        odoo_username="fake_user",
        odoo_api_key="fake_key",
        odoo_default_expense_account_id=555,
        odoo_percepciones_account_id=None,
        odoo_iva_no_corresponde_tax_id=None,
        odoo_iva_no_gravado_tax_id=None,
        odoo_default_journal_id=None,
        odoo_enable_l10n_ar=True,
        anthropic_api_key="fake_anthropic_key",
        anthropic_model="claude-sonnet-4-5",
        crear_proveedor_si_no_existe=True,
        confirmar_factura_automaticamente=True,
        carpeta_entrada=Path(__file__).parent / "_fake_entrada",
        carpeta_procesadas=Path(__file__).parent / "_fake_procesadas",
        carpeta_errores=Path(__file__).parent / "_fake_errores",
        carpeta_no_factura=Path(__file__).parent / "_fake_no_factura",
        intervalo_segundos=60,
        google_drive_folder_id=None,
        google_drive_credentials_file=Path(__file__).parent / "_fake_google_drive.json",
    )


def _factura_de_prueba() -> DatosFactura:
    return DatosFactura(
        tipo_comprobante="Factura A",
        letra="A",
        punto_venta="0003",
        numero_comprobante="00012345",
        fecha_emision="2026-09-01",
        fecha_vencimiento_pago="2026-09-30",
        proveedor_razon_social="Insumos Pampeanos SRL",
        proveedor_cuit="30712345678",
        proveedor_domicilio="Av. San Martín 100, General Pico, La Pampa",
        proveedor_condicion_iva="Responsable Inscripto",
        condicion_venta="Cuenta corriente",
        moneda="ARS",
        items=[
            ItemFactura(descripcion="Cable UTP cat 6 x rollo", cantidad=2, precio_unitario=45000, subtotal=90000, alicuota_iva=21),
            ItemFactura(descripcion="Mano de obra instalación", cantidad=1, precio_unitario=15000, subtotal=15000, alicuota_iva=21),
        ],
        importe_neto_gravado=105000,
        iva_detalle={"21": 22050},
        importe_total=127050,
        cae="75312345678901",
        cae_vencimiento="2026-09-15",
        advertencias=[],
        confianza_extraccion="alta",
    )


def test_flujo_completo():
    config = _config_de_prueba()
    cliente = OdooClient(config)

    fake_execute = FakeExecuteKw()
    cliente._common = FakeCommon()
    cliente._models = type("FakeModels", (), {"execute_kw": staticmethod(fake_execute)})()

    uid = cliente.conectar()
    assert uid == 1

    datos = _factura_de_prueba()

    with tempfile.TemporaryDirectory() as tmp:
        ruta_pdf = Path(tmp) / "factura_test.pdf"
        contenido_pdf = b"%PDF-1.4 contenido de prueba, no es un PDF real"
        ruta_pdf.write_bytes(contenido_pdf)

        resultado = cliente.crear_factura_borrador(datos, ruta_pdf)

        assert resultado.factura_duplicada is False
        assert resultado.proveedor_creado is True
        assert resultado.invoice_id in fake_execute.moves

        move = fake_execute.moves[resultado.invoice_id]
        assert move["move_type"] == "in_invoice"
        assert move["ref"] == "00003-00012345"
        assert move["invoice_date"] == "2026-09-01"
        assert len(move["invoice_line_ids"]) == 2
        for _, _, linea in move["invoice_line_ids"]:
            assert linea["account_id"] == 555

        # El PDF original tiene que quedar adjuntado a la factura creada.
        assert len(fake_execute.attachments) == 1
        adjunto = next(iter(fake_execute.attachments.values()))
        assert adjunto["res_model"] == "account.move"
        assert adjunto["res_id"] == resultado.invoice_id
        assert adjunto["name"] == "factura_test.pdf"
        assert base64.b64decode(adjunto["datas"]) == contenido_pdf

        # Segunda pasada con la misma factura -> debe detectar duplicado por
        # proveedor + número de comprobante + fecha de emisión, y NO debe
        # generar un adjunto nuevo.
        original_search = fake_execute.__call__

        def _search_con_duplicado(db, uid, key, model, method, args, kwargs=None):
            if model == "account.move" and method == "search":
                assert ("invoice_date", "=", datos.fecha_emision) in args[0]
                return [resultado.invoice_id]
            return original_search(db, uid, key, model, method, args, kwargs)

        cliente._models = type("FakeModels", (), {"execute_kw": staticmethod(_search_con_duplicado)})()
        resultado2 = cliente.crear_factura_borrador(datos, ruta_pdf)
        assert resultado2.factura_duplicada is True
        assert resultado2.invoice_id == resultado.invoice_id
        assert len(fake_execute.attachments) == 1  # sigue siendo uno solo

        print("OK: smoke test completo, factura de prueba mapeada correctamente:")
        print(f"  -> {datos.resumen()}")
        print(f"  -> invoice_id simulado: {resultado.invoice_id}, ref: {move['ref']}")


def test_factura_exterior_fuerza_iva_no_corresponde():
    """Proveedor del exterior: TODAS las líneas deben llevar 'IVA No
    Corresponde' aunque la IA haya extraído una alícuota no nula (ej. VAT
    de otro país), sin importar si esa alícuota matchearía algún impuesto
    de compra en Odoo."""
    config = _config_de_prueba()
    config.odoo_iva_no_corresponde_tax_id = 999
    cliente = OdooClient(config)

    fake_execute = FakeExecuteKw()
    cliente._common = FakeCommon()
    cliente._models = type("FakeModels", (), {"execute_kw": staticmethod(fake_execute)})()
    cliente.conectar()

    datos = _factura_de_prueba()
    datos.tipo_comprobante = "Invoice (proveedor del exterior)"
    datos.letra = None
    datos.moneda = "USD"
    datos.cotizacion = 1000
    for item in datos.items:
        item.alicuota_iva = 21  # llega con alícuota no nula, no debe usarse

    with tempfile.TemporaryDirectory() as tmp:
        ruta_pdf = Path(tmp) / "factura_exterior.pdf"
        ruta_pdf.write_bytes(b"%PDF-1.4 contenido de prueba")

        resultado = cliente.crear_factura_borrador(datos, ruta_pdf)
        move = fake_execute.moves[resultado.invoice_id]
        for _, _, linea in move["invoice_line_ids"]:
            assert linea["tax_ids"] == [(6, 0, [999])]
        assert resultado.lineas_sin_impuesto_detectado == []

    print("OK: factura del exterior fuerza 'IVA No Corresponde' en todas las líneas.")


def test_factura_local_sin_impuesto_matcheado_usa_iva_no_corresponde():
    """Factura local (A/B) con una alícuota que no matchea ningún impuesto
    de compra activo en Odoo: en vez de quedar sin impuesto, debe usar
    'IVA No Corresponde' como respaldo."""
    config = _config_de_prueba()
    config.odoo_iva_no_corresponde_tax_id = 999
    cliente = OdooClient(config)

    fake_execute = FakeExecuteKw()
    original_call = fake_execute.__call__

    def _sin_impuesto_matcheado(db, uid, key, model, method, args, kwargs=None):
        if model == "account.tax" and method == "search":
            return []
        return original_call(db, uid, key, model, method, args, kwargs)

    cliente._common = FakeCommon()
    cliente._models = type("FakeModels", (), {"execute_kw": staticmethod(_sin_impuesto_matcheado)})()
    cliente.conectar()

    datos = _factura_de_prueba()

    with tempfile.TemporaryDirectory() as tmp:
        ruta_pdf = Path(tmp) / "factura_local.pdf"
        ruta_pdf.write_bytes(b"%PDF-1.4 contenido de prueba")

        resultado = cliente.crear_factura_borrador(datos, ruta_pdf)
        move = fake_execute.moves[resultado.invoice_id]
        for _, _, linea in move["invoice_line_ids"]:
            assert linea["tax_ids"] == [(6, 0, [999])]
        assert resultado.lineas_sin_impuesto_detectado == []

    print("OK: factura local sin impuesto matcheado usa 'IVA No Corresponde' como respaldo.")


if __name__ == "__main__":
    test_flujo_completo()
    test_factura_exterior_fuerza_iva_no_corresponde()
    test_factura_local_sin_impuesto_matcheado_usa_iva_no_corresponde()
