"""Pruebas de seguridad T1-C5 para el motor de respaldos y acceso_seguro."""
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

from django.test import SimpleTestCase

from apps.core import respaldos as r
from desktop import acceso_seguro as acc
from . import test_respaldos_fase9 as base


class SeguridadRespaldosT1C5Tests(SimpleTestCase):
    crear = base.RespaldosTests.crear

    def setUp(self):
        base.RespaldosTests.setUp(self)
        # Los temporales viven bajo el perfil del usuario, cuyo directorio
        # padre puede no permitir un handle NT directo. El modo portable fija
        # la ruta temporal exacta y conserva las comprobaciones de reparse.
        if acc._es_windows():
            portable = patch.object(acc, '_PORTABLE_ACTIVO', True)
            portable.start()
            self.addCleanup(portable.stop)

    # 1. Creación de respaldos y verificación SQLite
    def test_01_creacion_y_verificacion_sqlite(self):
        datos = self.crear()
        copia = self.destino / datos['archivo']
        verif = r.verificar_copia(copia)
        self.assertEqual(verif['sha256'], datos['sha256'])
        self.assertEqual(verif['tamano'], datos['tamano'])
        self.assertGreater(len(verif['migraciones']), 0)
        with acc.fijar_directorio(self.destino) as pin:
            with pin.pin_lectura(datos['archivo'], permitir_escritura=False) as (_, identidad):
                self.assertEqual(verif.identidad, identidad)

    @unittest.skipUnless(os.name == 'nt', 'La exclusión de escritura requiere share modes de Windows')
    def test_01b_handle_de_verificacion_impide_escritura_concurrente(self):
        datos = self.crear()
        copia = self.destino / datos['archivo']
        with acc.fijar_directorio(self.destino) as pin:
            with pin.pin_lectura(datos['archivo'], permitir_escritura=False):
                with self.assertRaises(OSError):
                    with copia.open('r+b'):
                        pass

    def test_01c_rechaza_sidecars_sqlite(self):
        datos = self.crear()
        copia = self.destino / datos['archivo']
        sidecar = Path(str(copia) + '-wal')
        sidecar.write_bytes(b'no administrar una vista WAL')
        try:
            with self.assertRaises(r.ErrorRespaldo):
                r.verificar_copia(copia)
        finally:
            sidecar.unlink()

    # 2. Listado de respaldos y manifiestos
    def test_02_listado_sin_exists_y_distingue_errores(self):
        ausente = self.raiz / 'no_existe'
        self.assertEqual(r.listar_copias(ausente), [])
        datos = self.crear()
        filas = r.listar_copias(self.destino)
        self.assertEqual(len(filas), 1)
        self.assertTrue(filas[0]['verificado'])
        self.assertEqual(filas[0]['tamano'], datos['tamano'])
        self.assertEqual(filas[0]['sha256'], datos['sha256'])
        # Error de permiso no debe convertirse en lista vacía
        with patch.object(r, '_fijar', side_effect=PermissionError('acceso denegado')):
            with self.assertRaises(r.ErrorRespaldo):
                r.listar_copias(self.destino)

    # 3. Retención y eliminación por identidad
    def test_03_retencion_elimina_por_identidad_y_rechaza_sustitucion(self):
        ahora = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        vieja = self.crear(conservar=10)
        copia_vieja = self.destino / vieja['archivo']
        meta_vieja = copia_vieja.with_suffix('.json')
        meta = json.loads(meta_vieja.read_text(encoding='utf-8'))
        meta['fecha'] = (ahora - timedelta(days=5)).isoformat()
        meta_vieja.write_text(json.dumps(meta), encoding='utf-8')
        # Crear copia reciente para que sobreviva y la vieja quede para retención
        self.crear(conservar=10)

        # Simular cambio de identidad justo antes de eliminar
        original_pin = acc.fijar_directorio

        class PinIdentidadCambiada:
            def __init__(self, inner):
                self._inner = inner

            def __enter__(self):
                self._pin = self._inner.__enter__()
                return self

            def __exit__(self, *args):
                return self._inner.__exit__(*args)

            def __getattr__(self, item):
                return getattr(self._pin, item)

            def eliminar(self, nombre, *, identidad_esperada=None):
                if nombre == vieja['archivo'] and identidad_esperada is not None:
                    raise RuntimeError('La identidad del archivo cambió antes de eliminarlo.')
                return self._pin.eliminar(nombre, identidad_esperada=identidad_esperada)

        with patch.object(r, '_fijar', side_effect=lambda d: PinIdentidadCambiada(original_pin(d))):
            with self.assertRaises(r.ErrorRespaldo):
                r._retener(self.destino, 1, self.origen, ahora=ahora)
        self.assertTrue(copia_vieja.exists())

    # 4. Copia externa y publicación exclusiva
    def test_04_copia_externa_no_crea_carpeta_automaticamente(self):
        externo_ausente = self.raiz / 'externo_inexistente'
        resultado = r.crear_copia(
            self.origen, self.destino, 2,
            directorio_externo=externo_ausente,
        )
        self.assertFalse(externo_ausente.exists())
        self.assertIn('no existe', resultado['advertencia'])

        # Con decisión explícita sí crea y publica verificando identidad
        resultado_ok = r.crear_copia(
            self.origen, self.destino, 2,
            directorio_externo=externo_ausente,
            crear_directorio_externo=True,
        )
        self.assertEqual(resultado_ok['advertencia'], '')
        self.assertTrue((externo_ausente / resultado_ok['archivo']).exists())

    # 5. Recuperación en TEMP y rechazo de destinos existentes
    def test_05_recuperacion_temp_exclusiva_y_limpieza_identidad(self):
        datos = self.crear()
        copia = self.destino / datos['archivo']
        dest_temp = self.raiz / 'rec_exclusiva'
        res = r.recuperar_temporal(copia, dest_temp)
        self.assertTrue(Path(res['base']).exists())
        # Segundo intento sobre el mismo destino debe fallar sin sobrescribir
        with self.assertRaises(FileExistsError):
            r.recuperar_temporal(copia, dest_temp)

        # Si falla tras copiar db.sqlite3, limpia solo sus archivos y remueve carpeta
        dest_fallo = self.raiz / 'rec_fallo'
        verif_orig = r.verificar_copia
        with patch.object(r, 'verificar_copia', side_effect=[verif_orig(copia), r.ErrorRespaldo('fallo inducido')]):
            with self.assertRaises(r.ErrorRespaldo):
                r.recuperar_temporal(copia, dest_fallo)
        self.assertFalse(dest_fallo.exists())

    # 6. Fallos de permisos y rutas inexistentes en modo instalado
    def test_06_modo_instalado_no_crea_directorio_y_distingue_permisos(self):
        ausente = self.raiz / 'instalado_ausente'
        with patch.object(r, '_es_modo_instalado', return_value=True):
            with self.assertRaises(r.ErrorRespaldo) as ctx:
                r.crear_copia(self.origen, ausente, 2)
            self.assertIn('no existe', str(ctx.exception))
            self.assertFalse(ausente.exists())

        with patch.object(r, '_es_modo_instalado', return_value=True), \
                patch.object(r, '_fijar', side_effect=PermissionError('denegado')):
            with self.assertRaises(r.ErrorRespaldo) as ctx_perm:
                r.crear_copia(self.origen, self.destino, 2)
            self.assertIn('permisos', str(ctx_perm.exception).lower())

    # 7. Rechazo de enlaces, junctions y reparse points en Windows
    @unittest.skipUnless(os.name == 'nt', 'Solo aplica en Windows')
    def test_07_rechazo_junction_windows(self):
        objetivo = self.raiz / 'objetivo_real'
        objetivo.mkdir()
        union = self.raiz / 'junction_respaldos'
        proc = subprocess.run(
            ['cmd', '/c', 'mklink', '/J', str(union), str(objetivo)],
            capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0 or not union.exists():
            self.skipTest('El entorno Windows no permitió crear junction con mklink /J.')
        identidad_union = os.lstat(union)
        try:
            with self.assertRaises((ValueError, OSError, RuntimeError)):
                with acc.fijar_directorio(union):
                    pass
            with self.assertRaises(r.ErrorRespaldo):
                r.listar_copias(union)
        finally:
            try:
                actual = os.lstat(union)
                if os.path.samestat(identidad_union, actual):
                    os.rmdir(union)
            except FileNotFoundError:
                pass

    # 8. Sustitución entre comprobación y uso (Windows real + simulación)
    def test_08_deteccion_sustitucion_en_verificacion(self):
        datos = self.crear()
        copia = self.destino / datos['archivo']
        # Simulación: identidad cambia entre apertura inicial y cierre de SQLite
        tipo_directorio = acc.DirectorioFijado if acc._es_windows() else acc._DirectorioFijadoPortatil
        with patch.object(
            tipo_directorio,
            'pin_lectura',
        ) as mock_pin:
            cm1 = unittest.mock.MagicMock()
            cm1.__enter__.return_value = (None, 'id-1')
            cm2 = unittest.mock.MagicMock()
            cm2.__enter__.return_value = (None, 'id-2')
            mock_pin.side_effect = [cm1, cm2]
            with self.assertRaises(r.ErrorRespaldo) as ctx:
                r.verificar_copia(copia)
            self.assertIn('identidad', str(ctx.exception).lower())

    @unittest.skipUnless(os.name == 'nt', 'Bloqueo sin FILE_SHARE_DELETE requiere Windows')
    def test_08b_pin_lectura_impide_borrado_en_windows(self):
        datos = self.crear()
        with acc.fijar_directorio(self.destino) as pin:
            with pin.pin_lectura(datos['archivo']) as (_, ident):
                self.assertIsNotNone(ident)
                with self.assertRaises(PermissionError):
                    (self.destino / datos['archivo']).unlink()

    # 9. Contrato de crear_exclusivo() en Windows y en sistemas portátiles
    def test_09_contrato_crear_exclusivo_windows_portable_y_fallback(self):
        self.destino.mkdir(exist_ok=True)
        # El setUp activa DirectorioPortableWindows para sus temporales.
        with acc.fijar_directorio(self.destino) as pin:
            self.assertIs(type(pin), acc.DirectorioPortableWindows)
            h = pin.crear_exclusivo('exclusivo_win.tmp', escribible=True)
            try:
                with self.assertRaises(FileExistsError):
                    pin.crear_exclusivo('exclusivo_win.tmp', escribible=False)
            finally:
                acc.cerrar_handle(h)

        # Contrato portátil (_DirectorioFijadoPortatil)
        sub_portatil = self.raiz / 'portatil_sub'
        with acc._DirectorioFijadoPortatil(sub_portatil, crear=True) as pin_p:
            self.assertTrue(pin_p.creado)
            sub2 = pin_p.abrir_subdirectorio('anidado', crear=True)
            try:
                self.assertTrue(sub2.creado)
                sub2_re = pin_p.abrir_subdirectorio('anidado', crear=True)
                try:
                    self.assertFalse(sub2_re.creado)
                    with self.assertRaises(FileExistsError):
                        pin_p.abrir_subdirectorio('anidado', crear=True, exclusivo=True)
                finally:
                    sub2_re.cerrar()
            finally:
                sub2.cerrar()

            fd = pin_p.crear_exclusivo('exclusivo_pos.tmp', escribible=True)
            try:
                self.assertIsInstance(fd, int)
                with self.assertRaises(FileExistsError):
                    pin_p.crear_exclusivo('exclusivo_pos.tmp', escribible=False)
            finally:
                # La implementación portable devuelve un descriptor CRT; el
                # helper público cerrar_handle() cierra handles Win32.
                os.close(fd)
            self.assertIn('exclusivo_pos.tmp', pin_p.listar())

    def test_09b_portatil_compara_identidad_antes_de_borrar_y_renombrar(self):
        carpeta = self.raiz / 'identidad_portatil'
        carpeta.mkdir()
        with acc._DirectorioFijadoPortatil(carpeta) as pin:
            pin.escribir_exclusivo('gestionado.tmp', b'original')
            with pin.pin_lectura('gestionado.tmp') as (_, identidad):
                pass
            (carpeta / 'gestionado.tmp').unlink()
            (carpeta / 'gestionado.tmp').write_bytes(b'ajeno')
            with self.assertRaises(acc.ErrorAccesoSeguro):
                pin.eliminar('gestionado.tmp', identidad_esperada=identidad)
            self.assertEqual((carpeta / 'gestionado.tmp').read_bytes(), b'ajeno')
            with self.assertRaises(FileExistsError):
                pin.renombrar('gestionado.tmp', 'gestionado.tmp', reemplazar=False)

    def test_09c_modo_instalado_no_resuelve_rutas(self):
        ruta = self.raiz / 'desarrollo'
        with patch.object(Path, 'resolve', side_effect=AssertionError('resolve no permitido')):
            self.assertFalse(r._es_modo_instalado(ruta))

    def test_09d_fijacion_portatil_rechazada_en_aplicacion_congelada(self):
        with patch.object(acc, '_es_windows', return_value=False), \
                patch.object(acc.sys, 'frozen', True, create=True):
            with self.assertRaises(acc.ErrorAccesoSeguro):
                acc.fijar_directorio(self.raiz)
        with patch.object(acc, '_es_windows', return_value=False), \
                patch.dict(os.environ, {'DJANGO_SETTINGS_MODULE': 'config.settings.produccion'}):
            with self.assertRaises(acc.ErrorAccesoSeguro):
                acc.fijar_directorio(self.raiz)

    # 10. Logging y rotación (backupCount > 0 y backupCount=0, Windows y portátil)
    def test_10_handler_rotativo_seguro_windows_y_portatil(self):
        log_dir = self.raiz / 'logs_win'
        log_dir.mkdir()
        log_file = log_dir / 'app.log'
        handler = acc.HandlerRotativoSeguro(
            log_file, maxBytes=40, backupCount=2, encoding='utf-8')
        try:
            logger = logging.getLogger('test.t1c5.win')
            logger.setLevel(logging.INFO)
            logger.addHandler(handler)
            for i in range(6):
                logger.info('Mensaje de prueba numero %d para rotacion segura', i)
            handler.flush()
            self.assertTrue((log_dir / 'app.log.1').exists())
        finally:
            logger.removeHandler(handler)
            handler.close()

        # backupCount=0 debe truncar sin crear .1
        log_file_0 = log_dir / 'cero.log'
        handler0 = acc.HandlerRotativoSeguro(
            log_file_0, maxBytes=30, backupCount=0, encoding='utf-8')
        try:
            logger0 = logging.getLogger('test.t1c5.win0')
            logger0.setLevel(logging.INFO)
            logger0.addHandler(handler0)
            for i in range(4):
                logger0.info('Mensaje truncado %d suficientemente largo', i)
            handler0.flush()
            self.assertFalse((log_dir / 'cero.log.1').exists())
            self.assertLessEqual(log_file_0.stat().st_size, 100)
        finally:
            logger0.removeHandler(handler0)
            handler0.close()

    def test_11_flujo_respaldo_rama_portatil_simulada(self):
        # Ejecuta el contrato portátil en Windows sin atribuirle garantías nativas.
        with patch.object(acc, '_es_windows', return_value=False):
            datos = self.crear()
            copia = self.destino / datos['archivo']
            verificado = r.verificar_copia(copia)
            self.assertEqual(verificado['sha256'], datos['sha256'])
            self.assertEqual(verificado['tamano'], datos['tamano'])
            restaurada = self.raiz / 'restaurada_portatil'
            resultado = r.recuperar_temporal(copia, restaurada)
            self.assertTrue(Path(resultado['base']).is_file())

        # Rama portátil simulada (_es_windows=False)
        log_dir_p = self.raiz / 'logs_portatil'
        log_dir_p.mkdir()
        log_file_p = log_dir_p / 'portatil.log'
        with patch.object(acc, '_es_windows', return_value=False):
            hp = acc.HandlerRotativoSeguro(
                log_file_p, maxBytes=35, backupCount=1, encoding='utf-8')
            try:
                lp = logging.getLogger('test.t1c5.portatil')
                lp.setLevel(logging.INFO)
                lp.addHandler(hp)
                for i in range(4):
                    lp.info('Mensaje portatil %d suficientemente largo', i)
                hp.flush()
                self.assertTrue((log_dir_p / 'portatil.log.1').exists())
            finally:
                lp.removeHandler(hp)
                hp.close()

    def test_10b_handler_cierra_directorio_si_falla_apertura(self):
        class DirectorioFallido:
            cerrado = False

            def __enter__(self):
                return self

            def abrir_escritura(self, *args, **kwargs):
                raise OSError('fallo de apertura inducido')

            def cerrar(self):
                self.cerrado = True

        directorio = DirectorioFallido()
        ruta = self.raiz / 'logs_fallo' / 'app.log'
        ruta.parent.mkdir()
        with patch.object(acc, '_es_windows', return_value=False), \
                patch.object(acc, 'fijar_directorio', return_value=directorio):
            with self.assertRaises(OSError):
                acc.HandlerRotativoSeguro(ruta, delay=False)
        self.assertTrue(directorio.cerrado)

    def test_12_directorio_fijado_cierra_una_vez_tambien_al_salir_con_error(self):
        handles = (101, 202)

        def abrir_falso(instancia, *, crear, sid_operador):
            instancia._handles = list(handles)
            instancia._handle = handles[-1]

        with patch.object(acc.DirectorioFijado, '_abrir', abrir_falso), \
                patch.object(acc, '_cerrar') as cerrar:
            directorio = acc.DirectorioFijado(Path('C:/temporal/ficticio'))
            with self.assertRaisesRegex(RuntimeError, 'fallo inducido'):
                with directorio:
                    raise RuntimeError('fallo inducido')
            directorio.cerrar()

        self.assertEqual([llamada.args[0] for llamada in cerrar.call_args_list], [202, 101])
        self.assertTrue(directorio._cerrado)
        self.assertEqual(directorio._handles, [])

    def test_12b_segunda_validacion_fallida_cierra_handle_hijo_una_vez(self):
        handle_hijo = object()
        padre = acc.DirectorioFijado.__new__(acc.DirectorioFijado)
        padre.ruta = Path('C:/temporal/padre')
        padre._handle = object()
        padre._cerrado = False

        with patch.object(acc, '_api', return_value=object()), \
                patch.object(acc, '_nt_abrir', return_value=(handle_hijo, 1)), \
                patch.object(acc, '_verificar_directorio'), \
                patch.object(acc, '_verificar_ruta_final',
                             side_effect=[None, RuntimeError('segunda validacion fallida')]) as validar, \
                patch.object(acc, '_cerrar') as cerrar:
            with self.assertRaisesRegex(RuntimeError, 'segunda validacion fallida'):
                padre.abrir_subdirectorio('hijo')

        self.assertEqual(validar.call_count, 2)
        cerrar.assert_called_once_with(handle_hijo)

    def test_12c_cierre_concurrente_intenta_todos_los_handles_una_vez(self):
        handles = (101, 202)

        def abrir_falso(instancia, *, crear, sid_operador):
            instancia._handles = list(handles)
            instancia._handle = handles[-1]

        iniciado = threading.Event()
        continuar = threading.Event()
        llamadas = []
        errores = []
        lock_llamadas = threading.Lock()

        def cerrar(handle):
            with lock_llamadas:
                llamadas.append(handle)
            if handle == 202:
                iniciado.set()
                if not continuar.wait(timeout=5):
                    raise TimeoutError('el test no liberó el cierre bloqueado')
                raise OSError('fallo de cierre inducido')

        with patch.object(acc.DirectorioFijado, '_abrir', abrir_falso), \
                patch.object(acc, '_cerrar', side_effect=cerrar):
            directorio = acc.DirectorioFijado(Path('C:/temporal/ficticio'))

            def cerrar_en_hilo():
                try:
                    directorio.cerrar()
                except Exception as exc:
                    errores.append(exc)

            primero = threading.Thread(target=cerrar_en_hilo)
            segundo = threading.Thread(target=cerrar_en_hilo)
            primero.start()
            self.assertTrue(iniciado.wait(timeout=5))
            segundo.start()
            segundo.join(timeout=5)
            continuar.set()
            primero.join(timeout=5)

        self.assertFalse(primero.is_alive())
        self.assertFalse(segundo.is_alive())
        self.assertEqual(llamadas, [202, 101])
        self.assertEqual(len(errores), 1)
        self.assertIsInstance(errores[0], OSError)
        self.assertTrue(directorio._cerrado)
        self.assertEqual(directorio._handles, [])

    @unittest.skipUnless(os.name == 'nt', 'La apertura nativa por componentes requiere Windows')
    def test_13_apertura_nativa_completa_cierra_todos_los_handles(self):
        ruta = self.raiz  # TemporaryDirectory está bajo %TEMP% del usuario actual.
        cerrar_real = acc._cerrar
        handles_esperados = []
        pin = None
        with patch.object(acc, '_PORTABLE_ACTIVO', False), \
                patch.object(acc, '_cerrar', wraps=cerrar_real) as cerrar:
            try:
                pin = acc.fijar_directorio(ruta)
                self.assertIs(type(pin), acc.DirectorioFijado)
                self.assertEqual(len(pin._handles), len(ruta.parts))
                handles_esperados = [self._valor_handle(h) for h in reversed(pin._handles)]
            finally:
                if pin is not None:
                    pin.cerrar()
                    pin.cerrar()

        self.assertEqual(
            [self._valor_handle(call.args[0]) for call in cerrar.call_args_list],
            handles_esperados,
        )

    @staticmethod
    def _valor_handle(handle):
        return getattr(handle, 'value', handle)

    @unittest.skipUnless(os.name == 'nt', 'El rollback nativo requiere Windows')
    def test_14_fallo_intermedio_nativo_libera_handles_en_orden_inverso(self):
        ruta = self.raiz
        self.assertGreaterEqual(len(ruta.parts), 4, 'se requiere una ruta temporal con varios componentes')
        abrir_real = acc._nt_abrir
        cerrar_real = acc._cerrar
        hijos_adquiridos = []

        def abrir_dos_componentes_y_fallar(padre, nombre, **kwargs):
            if len(hijos_adquiridos) == 2:
                raise PermissionError('fallo intermedio inducido por el test')
            resultado = abrir_real(padre, nombre, **kwargs)
            hijos_adquiridos.append(resultado[0])
            return resultado

        with patch.object(acc, '_PORTABLE_ACTIVO', False), \
                patch.object(acc, '_nt_abrir', side_effect=abrir_dos_componentes_y_fallar), \
                patch.object(acc, '_cerrar', wraps=cerrar_real) as cerrar:
            with self.assertRaisesRegex(PermissionError, 'fallo intermedio inducido'):
                acc.fijar_directorio(ruta)

        cerrados = [self._valor_handle(call.args[0]) for call in cerrar.call_args_list]
        hijos_en_orden_inverso = [self._valor_handle(h) for h in reversed(hijos_adquiridos)]
        self.assertEqual(len(hijos_adquiridos), 2)
        self.assertEqual(cerrados[:-1], hijos_en_orden_inverso)
        self.assertEqual(len(cerrados), len(hijos_adquiridos) + 1)  # raíz, última
        self.assertEqual(len(cerrados), len(set(cerrados)), 'cada handle debe intentarse cerrar una sola vez')
