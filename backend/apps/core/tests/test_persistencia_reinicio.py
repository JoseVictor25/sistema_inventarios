"""Persistencia confirmada en SQLite tras cerrar y reabrir conexiones.

Todos los registros se crean en la base temporal administrada por Django.
"""
from django.db import connections
from django.test import TransactionTestCase

from apps.compras.models import Compra
from apps.inventario.models import Lote, MovimientoInventario
from apps.reportes.tests.datos import crear_datos
from apps.ventas.models import Venta


class PersistenciaReinicioTests(TransactionTestCase):
    reset_sequences = True

    def test_compra_venta_y_existencias_persisten_tras_reabrir_sqlite(self):
        datos = crear_datos()
        producto_id = datos["producto"].pk
        compra_id = datos["compra"].pk
        ventas_ids = [datos["venta"].pk, datos["venta2"].pk]

        # Cierra el handle SQLite real del test runner; las consultas siguientes
        # deben establecer una conexión nueva al mismo archivo de pruebas.
        connections.close_all()

        producto = datos["producto"].__class__.objects.get(pk=producto_id)
        compra = Compra.objects.get(pk=compra_id)
        ventas = list(Venta.objects.filter(pk__in=ventas_ids).order_by("pk"))
        lotes = list(Lote.objects.filter(producto_id=producto_id).order_by("pk"))
        movimientos = list(
            MovimientoInventario.objects.filter(lote__producto_id=producto_id)
        )

        self.assertEqual(compra.total, datos["compra"].total)
        self.assertEqual(len(ventas), 2)
        self.assertEqual([venta.total for venta in ventas], [datos["venta"].total, datos["venta2"].total])
        self.assertEqual(sum(lote.cantidad_actual for lote in lotes), 8)
        self.assertEqual(producto.stock_actual, 8)
        self.assertEqual(sum(mov.cantidad for mov in movimientos), 8)
        self.assertEqual(sum(lote.cantidad_inicial for lote in lotes), 15)
