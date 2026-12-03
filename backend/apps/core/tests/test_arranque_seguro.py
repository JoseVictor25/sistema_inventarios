"""Pruebas de integración del arranque seguro — FASE 2 T1-C4.

Verifica el orden de operaciones del arranque y las restricciones de creación
de directorios en el flujo de inicialización y launcher.

Principios verificados:
  - En modo instalado la carpeta de datos NO es creada por la aplicación.
  - DATA_DIR, BACKUP_DIR y LOG_DIR no se crean antes de superar seguridad.
  - El lock se adquiere solo después de configurar().
  - La recuperación aplica los mismos controles que el arranque normal.
  - El modo TEMP es independiente y no confundible con el modo instalado.
  - _verificar_ruta_datos_instalados diferencia carpeta ausente, error de
    permisos, archivo en lugar de directorio y reparse points.
  - En la primera ejecución la ACL del directorio se verifica antes de
    registrar al operador o escribir datos.
"""
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch, MagicMock

from django.test import SimpleTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))

from desktop import inicializacion
from desktop.seguridad import registrar_operador
from desktop.launcher import _verificar_ruta_datos_instalados


SID_TOKEN = 'S-1-5-21-111111111-222222222-333333333-1001'
SID_OTRO  = 'S-1-5-21-999999999-888888888-777777777-9999'


class OrdenValidacionArranqueTests(SimpleTestCase):
    """El orden de verificación debe ser: ruta → seguridad → lock → configurar."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='orden_arranque_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos'

    # 1. Ruta instalada ausente → error antes de cualquier escritura
    def test_ruta_instalada_ausente_lanza_error(self):
        """Si la carpeta de datos instalada no existe, el arranque debe fallar."""
        with patch.object(inicializacion, '_validar_ruta', return_value=self.directorio):
            # El directorio no fue creado; configurar debe rechazarlo
            with self.assertRaises((ValueError, PermissionError)):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=False,
                    modo='instalado',
                    sid_operador=None,
                )
        # La carpeta no debe haber sido creada
        self.assertFalse(self.directorio.exists(),
                         'configurar() no debe crear la carpeta de datos instalada.')

    # 2. verificar_directorio_seguro se llama ANTES de crear directorios auxiliares
    def test_verificacion_seguridad_ocurre_antes_de_mkdir(self):
        """El orden garantiza que la validación de seguridad precede a cualquier mkdir."""
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro',
                          side_effect=ValueError('Fallo simulado de seguridad')):

            with self.assertRaises(ValueError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=None,
                )

        # Si verificar_directorio_seguro lanzó antes de mkdir, no debe existir nada
        self.assertFalse(self.directorio.exists(),
                         'No debe crearse ningún directorio si la validación de seguridad falla.')

    # 3. verificar_directorio_seguro se llama exactamente una vez en modo instalado
    def test_verificacion_seguridad_se_llama_en_modo_instalado(self):
        self.directorio.mkdir(parents=True)
        (self.directorio / 'db.sqlite3').touch()
        (self.directorio / '.env').write_text('SECRET_KEY=' + 'A' * 60 + '\n',
                                              encoding='utf-8')
        registrar_operador(self.directorio, SID_TOKEN)

        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro',
                          side_effect=ValueError('Verificación simulada')) as verificar:
            with self.assertRaises(ValueError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=False,
                    modo='instalado',
                    sid_operador=None,
                )
            verificar.assert_called_once()

    # 4. En modo temporal NO se llama verificar_directorio_seguro
    def test_modo_temporal_no_activa_verificacion_de_seguridad(self):
        with patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro') as verificar, \
             patch.object(inicializacion, 'validar_operador') as validar:
            with self.assertRaises(ValueError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=False,
                    modo='temporal',
                )
            verificar.assert_not_called()
            validar.assert_not_called()


class AusenciaMkdirAnticipadoTests(SimpleTestCase):
    """Los directorios de datos no deben crearse antes de superar la seguridad."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='mkdir_anticip_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos_instalados'

    # 5. No se crea ProgramData automáticamente si la validación de seguridad falla
    def test_no_crea_datos_si_seguridad_falla(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro',
                          side_effect=PermissionError('ACL inseguras')):
            with self.assertRaises(PermissionError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=None,
                )
        self.assertFalse(self.directorio.exists())
        self.assertFalse((self.directorio / 'logs').exists())
        self.assertFalse((self.directorio / 'respaldos').exists())

    # 6. No se crean DATA_DIR, BACKUP_DIR ni LOG_DIR si la identidad es rechazada
    def test_no_crea_directorios_si_identidad_es_rechazada(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio):
            # Token es SID_TOKEN pero argumento es SID_OTRO → PermissionError
            with self.assertRaises(PermissionError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=SID_OTRO,
                )
        self.assertFalse((self.directorio / 'logs').exists())
        self.assertFalse((self.directorio / 'respaldos').exists())

    # 7. Fallos de permisos son propagados correctamente
    def test_fallo_de_permisos_se_propaga(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'obtener_y_verificar_sid_operador',
                          side_effect=RuntimeError('No se pudo leer el token')):
            with self.assertRaises(RuntimeError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                )


class FlujosAlternativosTests(SimpleTestCase):
    """Verifica flujo normal, recuperación y modo TEMP."""

    def setUp(self):
        from django.conf import settings
        # recuperar_inicializacion_incompleta configura settings globales para
        # el proceso. La prueba debe restaurarlos antes de que el runner cierre
        # su base de datos temporal.
        for nombre in ('DATA_DIR', 'DB_PATH', 'BACKUP_DIR', 'LOG_DIR'):
            valor = getattr(settings, nombre)
            self.addCleanup(setattr, settings, nombre, valor)
        nombre_db = settings.DATABASES['default']['NAME']
        self.addCleanup(settings.DATABASES['default'].__setitem__, 'NAME', nombre_db)
        # ignore_cleanup_errors=True evita fallos en Windows cuando un handler de
        # logging mantiene abierto sistema.log durante la limpieza del directorio.
        self.temp = tempfile.TemporaryDirectory(
            prefix='flujos_alt_', ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos'

    # 8. validar_temporal rechaza la raíz exacta de TEMP
    def test_ruta_no_autorizada_es_rechazada_por_validar_ruta(self):
        """validar_temporal rechaza la raíz exacta de TEMP."""
        import tempfile as tf
        from desktop.rutas import validar_temporal
        raiz_temp = Path(tf.gettempdir()).resolve()
        with self.assertRaises(ValueError):
            validar_temporal(str(raiz_temp))

    # 9. Flujo normal (modo temporal) no invoca controles de identidad de Windows
    def test_flujo_temporal_no_activa_controles_identidad_windows(self):
        with patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'obtener_y_verificar_sid_operador') as verificar:
            with self.assertRaises(ValueError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=False,
                    modo='temporal',
                )
            verificar.assert_not_called()

    # 10. Flujo de recuperación en modo instalado ejecuta verificación de identidad
    def test_recuperacion_ejecuta_verificacion_identidad_en_modo_instalado(self):
        self.directorio.mkdir(parents=True)
        # Precrear auxiliares en el TEMP evita que NtCreateFile aplique la ACL
        # del SID de prueba (que no es la identidad real del proceso). El caso
        # verifica la ruta de recuperación y el cierre sin modificar ACL reales.
        (self.directorio / 'logs').mkdir()
        (self.directorio / 'respaldos').mkdir()
        (self.directorio / '.env').write_text('SECRET_KEY=' + 'A' * 60 + '\n',
                                              encoding='utf-8')
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'obtener_y_verificar_sid_operador',
                          return_value=SID_TOKEN) as verificar, \
             patch.object(inicializacion, 'validar_operador', return_value=False):
            try:
                inicializacion.recuperar_inicializacion_incompleta(
                    self.directorio, forzar=True, modo='instalado',
                    sid_operador=SID_TOKEN,
                )
            except Exception:
                pass  # Puede fallar después de la verificación (sin Django real)
            verificar.assert_called_once_with(parametro_sid=SID_TOKEN)
        # Cerrar handlers de logging abiertos por recuperar_inicializacion_incompleta
        # para permitir que TemporaryDirectory limpie en Windows
        import logging
        raiz_logger = logging.getLogger()
        for handler in list(raiz_logger.handlers):
            try:
                handler.close()
                raiz_logger.removeHandler(handler)
            except Exception:
                pass

    # 11. Modo TEMP permanece aislado: no llama a controles de ProgramData
    def test_modo_temp_no_invoca_validar_datos_instalados(self):
        with patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'validar_datos_instalados') as mock_instalados:
            with self.assertRaises(ValueError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=False,
                    modo='temporal',
                )
            mock_instalados.assert_not_called()


class VerificarRutaDatosInstaladosTests(SimpleTestCase):
    """_verificar_ruta_datos_instalados diferencia los cuatro casos T1.

    La función nunca llama ruta.exists() directamente; usa stat() para evitar
    que un PermissionError sea enmascarado silenciosamente como False.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='vrdi_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos'

    # 12. Carpeta real y accesible → no lanza nada
    def test_directorio_valido_no_lanza(self):
        self.directorio.mkdir()
        # No debe lanzar excepción
        _verificar_ruta_datos_instalados(self.directorio)

    # 13. Carpeta ausente → PermissionError con mensaje de instalador
    def test_carpeta_ausente_lanza_permission_error(self):
        # La carpeta no existe
        with self.assertRaises(PermissionError) as ctx:
            _verificar_ruta_datos_instalados(self.directorio)
        self.assertIn('no existe', str(ctx.exception).lower())

    # 14. Error de acceso en lstat() (OSError distinto de FileNotFoundError) → PermissionError
    def test_error_de_acceso_oserror_lanza_permission_error(self):
        # lstat() lanza OSError genérico (no debe sustituirse por stat())
        acceso_denegado = PermissionError('Acceso denegado simulado en lstat')
        with patch.object(Path, 'lstat', side_effect=acceso_denegado), \
             patch.object(Path, 'stat', side_effect=AssertionError('No debe llamarse stat() si lstat() falla')):
            with self.assertRaises(PermissionError) as ctx:
                _verificar_ruta_datos_instalados(self.directorio)
        self.assertIn('acceder', str(ctx.exception).lower())

    # 15. Ruta existe pero es un archivo (no directorio) → ValueError
    def test_ruta_es_archivo_lanza_value_error(self):
        # Crear un archivo donde se espera un directorio
        self.directorio.write_bytes(b'')
        with self.assertRaises(ValueError) as ctx:
            _verificar_ruta_datos_instalados(self.directorio)
        self.assertIn('directorio', str(ctx.exception).lower())

    # 16. Enlace simbólico → ValueError (is_symlink detecta antes que stat)
    def test_enlace_simbolico_lanza_value_error(self):
        destino_real = Path(self.temp.name) / 'real'
        destino_real.mkdir()
        enlace = Path(self.temp.name) / 'enlace'
        try:
            enlace.symlink_to(destino_real)
        except (OSError, NotImplementedError):
            self.skipTest('El sistema no permite crear enlaces simbólicos en este entorno')
        with self.assertRaises(ValueError) as ctx:
            _verificar_ruta_datos_instalados(enlace)
        self.assertIn('enlace', str(ctx.exception).lower())


class OrdenPrimeraEjecucionTests(SimpleTestCase):
    """Verifica que en la primera ejecución la ACL se comprueba ANTES de escribir datos.

    El contrato es:
      1. identidad (token real)
      2. ACL del directorio existente
      3. mkdir (exist_ok=True — el directorio ya existe)
      4. escritura de .env, db.sqlite3, operador.json
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='primera_ejec_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos'

    # 17. ACL se llama antes de cualquier escritura en primera ejecución
    def test_acl_verificada_antes_de_escribir_en_primera_ejecucion(self):
        """verificar_directorio_seguro se llama en primera ejecución aunque no haya operador.json."""
        self.directorio.mkdir(parents=True)
        # No crear .env ni db.sqlite3 → nueva=True

        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro',
                          side_effect=PermissionError('ACL inseguras simuladas')) as mock_acl:
            with self.assertRaises(PermissionError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=None,
                )
            # La ACL fue consultada
            mock_acl.assert_called_once()
            # En primera ejecución sid_esperado debe ser None (no hay operador.json)
            call_kwargs = mock_acl.call_args
            sid_arg = call_kwargs[1].get('sid_esperado') if call_kwargs[1] else (
                call_kwargs[0][1] if len(call_kwargs[0]) > 1 else None)
            self.assertIsNone(sid_arg,
                'En primera ejecución sid_esperado debe ser None; '
                'la comparación con operador.json no aplica aún.')

        # No debe haberse escrito nada
        self.assertFalse((self.directorio / 'operador.json').exists())
        self.assertFalse((self.directorio / '.env').exists())

    # 18. Si la ACL falla en primera ejecución, operador.json NO se crea
    def test_acl_insegura_impide_registro_de_operador_en_primera_ejecucion(self):
        self.directorio.mkdir(parents=True)

        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro',
                          side_effect=PermissionError('ACL inseguras')):
            with self.assertRaises(PermissionError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=None,
                )

        self.assertFalse((self.directorio / 'operador.json').exists(),
                         'operador.json no debe crearse si la ACL falla.')
        self.assertFalse((self.directorio / '.env').exists())

    # 19. verificar_directorio_seguro con OSError de acceso lanza PermissionError visible
    def test_oserror_en_verificar_directorio_seguro_no_es_silenciado(self):
        """lstat() en verificar_directorio_seguro relanza OSError como PermissionError."""
        self.directorio.mkdir(parents=True)
        from desktop import seguridad
        acceso_denegado = OSError(13, 'Acceso denegado')
        with patch.object(Path, 'lstat', side_effect=acceso_denegado):
            with self.assertRaises(PermissionError):
                seguridad.verificar_directorio_seguro(self.directorio)


class CorreccionFinalHallazgosT1C4Tests(SimpleTestCase):
    """Pruebas obligatorias para los hallazgos finales de T1-C4."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='t1c4_final_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos'

    # A. La carpeta instalada no se recrea si desaparece entre launcher y configurar()
    def test_carpeta_instalada_desaparecida_no_se_recrea_en_configurar(self):
        self.directorio.mkdir()
        _verificar_ruta_datos_instalados(self.directorio)
        self.directorio.rmdir()
        self.assertFalse(self.directorio.exists())

        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch.object(inicializacion, 'verificar_directorio_seguro', return_value=True):
            with self.assertRaises(PermissionError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=None,
                )

        self.assertFalse(self.directorio.exists(),
                         'configurar() no debe recrear la carpeta instalada si desaparece.')

    # B. Enlaces y junctions en ruta original o componente padre se rechazan antes de resolve()
    def test_launcher_rechaza_reparse_en_componente_padre(self):
        padre = self.directorio.parent / 'padre_reparse'
        objetivo = padre / 'datos'
        objetivo.mkdir(parents=True)

        lstat_real = Path.lstat
        def lstat_con_reparse_en_padre(p):
            res = lstat_real(p)
            if p == padre:
                fake = MagicMock(wraps=res)
                fake.st_mode = res.st_mode
                fake.st_reparse_tag = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT (junction)
                fake.st_file_attributes = 0x0400
                return fake
            return res

        with patch.object(Path, 'lstat', autospec=True, side_effect=lstat_con_reparse_en_padre):
            with self.assertRaises(ValueError) as ctx:
                _verificar_ruta_datos_instalados(objetivo)
        self.assertIn('reparse', str(ctx.exception).lower())

    def test_seguridad_rechaza_reparse_en_ruta_sin_borrar_evidencia_con_resolve(self):
        from desktop import seguridad
        self.directorio.mkdir(parents=True)

        lstat_real = Path.lstat
        def lstat_con_reparse(p):
            res = lstat_real(p)
            if p == self.directorio:
                fake = MagicMock(wraps=res)
                fake.st_mode = res.st_mode
                fake.st_reparse_tag = 0xA000000C  # IO_REPARSE_TAG_SYMLINK
                fake.st_file_attributes = 0x0400
                return fake
            return res

        with patch.object(Path, 'lstat', autospec=True, side_effect=lstat_con_reparse), \
             patch.object(Path, 'resolve', side_effect=AssertionError('No debe resolver antes de comprobar lstat')):
            with self.assertRaises(ValueError):
                seguridad.verificar_directorio_seguro(self.directorio)

    # C. Una carpeta instalada ausente no se considera segura
    def test_carpeta_instalada_ausente_no_se_considera_segura(self):
        from desktop import seguridad
        ausente = Path(self.temp.name) / 'no_existe'
        with self.assertRaises(PermissionError):
            seguridad.verificar_directorio_seguro(ausente)
        # En modo explícito permitir_ausente=True (temporal), sí retorna True
        self.assertTrue(seguridad.verificar_directorio_seguro(ausente, permitir_ausente=True))

    # D. Un error de acceso a logs/ no se confunde con ausencia
    def test_error_acceso_logs_no_se_confunde_con_ausencia(self):
        from desktop.launcher import _registrar_permiso_bloqueo
        self.directorio.mkdir()
        logs_dir = self.directorio / 'logs'

        # Ausencia (FileNotFoundError) → retorna None sin crear logs/
        _registrar_permiso_bloqueo(PermissionError('lock'), self.directorio)
        self.assertFalse(logs_dir.exists())

        # Error de acceso real (PermissionError en lstat) → se propaga PermissionError
        with patch.object(Path, 'lstat', side_effect=PermissionError('Acceso denegado a logs')):
            with self.assertRaises(PermissionError):
                _registrar_permiso_bloqueo(PermissionError('lock'), self.directorio)


class RecuperacionControlesT1C4Tests(SimpleTestCase):
    """La recuperación instalada valida todo antes de leer o escribir."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(
            prefix='recuperacion_t1c4_', ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name) / 'datos'
        self.directorio.mkdir()
        (self.directorio / '.env').write_text(
            'SECRET_KEY=' + ('A' * 60) + '\n', encoding='utf-8')

    def _recuperar(self, **kwargs):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio):
            return inicializacion.recuperar_inicializacion_incompleta(
                self.directorio, forzar=True, modo='instalado', **kwargs)

    def test_verifica_directorio_y_acl_antes_de_cualquier_escritura(self):
        with patch.object(
                inicializacion,
                'verificar_directorio_seguro',
                side_effect=PermissionError('ACL insegura')) as verificar:
            with self.assertRaises(PermissionError):
                self._recuperar()

        verificar.assert_called_once()
        self.assertEqual(verificar.call_args.kwargs.get('sid_esperado'), SID_TOKEN)
        self.assertFalse((self.directorio / 'db.sqlite3').exists())
        self.assertFalse((self.directorio / 'logs').exists())
        self.assertFalse((self.directorio / 'respaldos').exists())

    def test_rechaza_operador_registrado_distinto_antes_de_escribir(self):
        registrar_operador(self.directorio, SID_OTRO)
        with patch.object(inicializacion, 'verificar_directorio_seguro', return_value=True):
            with self.assertRaises(PermissionError):
                self._recuperar()

        self.assertFalse((self.directorio / 'db.sqlite3').exists())
        self.assertFalse((self.directorio / 'logs').exists())
        self.assertFalse((self.directorio / 'respaldos').exists())

    def test_rechaza_operador_json_reparse_antes_de_verificar(self):
        registrar_operador(self.directorio, SID_TOKEN)
        operador = self.directorio / 'operador.json'
        lstat_real = Path.lstat

        def lstat_con_reparse(p):
            res = lstat_real(p)
            if Path(p) == operador:
                fake = MagicMock(wraps=res)
                fake.st_mode = res.st_mode
                fake.st_reparse_tag = 0xA000000C  # IO_REPARSE_TAG_SYMLINK
                fake.st_file_attributes = 0x0400
                return fake
            return res

        with patch.object(inicializacion, 'verificar_directorio_seguro', return_value=True) as verificar, \
             patch.object(Path, 'lstat', autospec=True, side_effect=lstat_con_reparse):
            with self.assertRaises(ValueError):
                self._recuperar()

        verificar.assert_not_called()
        self.assertFalse((self.directorio / 'db.sqlite3').exists())

    def test_rechaza_env_reparse_antes_de_crear_la_base(self):
        lstat_real = Path.lstat

        def lstat_con_reparse(p):
            res = lstat_real(p)
            if Path(p) == self.directorio / '.env':
                fake = MagicMock(wraps=res)
                fake.st_mode = res.st_mode
                fake.st_reparse_tag = 0xA000000C  # IO_REPARSE_TAG_SYMLINK
                fake.st_file_attributes = 0x0400
                return fake
            return res

        with patch.object(inicializacion, 'verificar_directorio_seguro', return_value=True), \
             patch.object(Path, 'lstat', autospec=True, side_effect=lstat_con_reparse):
            with self.assertRaises(ValueError):
                self._recuperar()

        self.assertFalse((self.directorio / 'db.sqlite3').exists())

    def test_directorio_auxiliar_rechaza_reparse(self):
        logs_dir = self.directorio / 'logs'
        logs_dir.mkdir()
        lstat_real = Path.lstat

        def lstat_con_reparse(p):
            res = lstat_real(p)
            if Path(p) == logs_dir:
                fake = MagicMock(wraps=res)
                fake.st_mode = res.st_mode
                fake.st_reparse_tag = 0xA0000003  # IO_REPARSE_TAG_MOUNT_POINT
                fake.st_file_attributes = 0x0400
                return fake
            return res

        with patch.object(Path, 'lstat', autospec=True, side_effect=lstat_con_reparse):
            with self.assertRaises(ValueError):
                inicializacion._verificar_directorio_auxiliar(logs_dir)

    def test_directorio_auxiliar_rechaza_archivo(self):
        archivo = self.directorio / 'respaldos'
        archivo.write_text('no es un directorio', encoding='utf-8')
        with self.assertRaises(ValueError):
            inicializacion._verificar_directorio_auxiliar(archivo)
