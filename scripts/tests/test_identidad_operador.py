"""Pruebas de identidad real del operador — FASE 1 T1-C4.

Verifica que el SID efectivo del operador procede siempre del token real del
proceso (obtener_sid_actual) y que el argumento --operador-sid nunca puede
sustituir ni suplantar dicha identidad.

Todas las pruebas usan INVENTARIOS_OPERADOR_SID_SIMULADO para simular el
token del proceso sin llamar a la WinAPI real, garantizando que corren en
cualquier entorno.
"""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[2]
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from desktop.seguridad import (
    obtener_y_verificar_sid_operador,
    registrar_operador,
    leer_registro_operador,
    validar_operador,
)
from desktop import inicializacion


SID_TOKEN = 'S-1-5-21-111111111-222222222-333333333-1001'
SID_OTRO  = 'S-1-5-21-999999999-888888888-777777777-9999'


# ---------------------------------------------------------------------------
# Bloque 1: obtener_y_verificar_sid_operador
# ---------------------------------------------------------------------------
class VerificarSidContraTokenTests(unittest.TestCase):

    def _token(self, sid):
        return patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': sid})

    # 1. SID del argumento coincidente con el token → se devuelve el SID del token
    def test_argumento_coincidente_devuelve_sid_del_token(self):
        with self._token(SID_TOKEN):
            resultado = obtener_y_verificar_sid_operador(parametro_sid=SID_TOKEN)
        self.assertEqual(resultado, SID_TOKEN)

    # 2. SID del argumento diferente del token → PermissionError
    def test_argumento_diferente_lanza_permission_error(self):
        with self._token(SID_TOKEN):
            with self.assertRaises(PermissionError) as ctx:
                obtener_y_verificar_sid_operador(parametro_sid=SID_OTRO)
        mensaje = str(ctx.exception)
        self.assertIn(SID_OTRO, mensaje)
        self.assertIn(SID_TOKEN, mensaje)
        self.assertIn('no coincide', mensaje.lower())

    # 3. Sin argumento → devuelve el SID del token directamente
    def test_sin_argumento_devuelve_sid_del_token(self):
        with self._token(SID_TOKEN):
            resultado = obtener_y_verificar_sid_operador(parametro_sid=None)
        self.assertEqual(resultado, SID_TOKEN)

    # 4. SID inválido → ValueError antes de consultar el token
    def test_argumento_invalido_lanza_value_error(self):
        with self._token(SID_TOKEN):
            with self.assertRaises(ValueError) as ctx:
                obtener_y_verificar_sid_operador(parametro_sid='no-es-un-sid')
        self.assertIn('no es válido', str(ctx.exception).lower())

    # 5. Fallo al obtener el SID del token → RuntimeError se propaga
    def test_fallo_en_token_propaga_error(self):
        with patch('desktop.seguridad.obtener_sid_actual',
                   side_effect=RuntimeError('Error simulado en token')):
            with self.assertRaises(RuntimeError):
                obtener_y_verificar_sid_operador(parametro_sid=SID_TOKEN)

    # 6. Proceso elevado como Admin → PermissionError
    def test_proceso_elevado_como_admin_lanza_permission_error(self):
        env_sin_permiso = {k: v for k, v in os.environ.items()
                           if k != 'INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR'}
        env_sin_permiso['INVENTARIOS_OPERADOR_SID_SIMULADO'] = SID_TOKEN
        with patch.dict(os.environ, env_sin_permiso, clear=True):
            with patch('desktop.seguridad.es_administrador', return_value=True):
                with self.assertRaises(PermissionError) as ctx:
                    obtener_y_verificar_sid_operador(parametro_sid=None)
        self.assertIn('administrador', str(ctx.exception).lower())

    # 7. Proceso elevado con INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR → pasa
    def test_proceso_elevado_con_flag_de_entorno_pasa(self):
        with patch.dict(os.environ, {
            'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN,
            'INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR': '1',
        }):
            with patch('desktop.seguridad.es_administrador', return_value=True):
                resultado = obtener_y_verificar_sid_operador(parametro_sid=None)
        self.assertEqual(resultado, SID_TOKEN)


# ---------------------------------------------------------------------------
# Bloque 2: primera ejecución — no debe registrar SID arbitrario
# ---------------------------------------------------------------------------
class PrimeraEjecucionIdentidadTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='primera_ejec_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name)

    # 5b. obtener_y_verificar_sid_operador sin argumento devuelve el SID del token
    #     (garantía de que el registro de primera ejecución usaría el token)
    def test_primera_ejecucion_registra_sid_del_token(self):
        """obtener_y_verificar_sid_operador devuelve el SID del token, no el argumento."""
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            sid = obtener_y_verificar_sid_operador(parametro_sid=None)
        self.assertEqual(sid, SID_TOKEN,
                         'Sin argumento, el SID devuelto debe ser el del token real.')

    # 6. Primera ejecución con SID falso → PermissionError; no se escribe operador.json
    def test_primera_ejecucion_con_sid_falso_es_rechazada(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            with self.assertRaises(PermissionError):
                inicializacion.configurar(
                    self.directorio,
                    autorizar_nueva=True,
                    modo='instalado',
                    sid_operador=SID_OTRO,  # SID diferente al token
                )

        operador_json = self.directorio / 'operador.json'
        self.assertFalse(operador_json.exists(),
                         'No debe escribirse operador.json cuando el SID es rechazado.')


# ---------------------------------------------------------------------------
# Bloque 3: ejecuciones posteriores
# ---------------------------------------------------------------------------
class EjecucionesPosterioresIdentidadTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='ejec_posterior_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name)
        # Crear instalación previa con SID_TOKEN registrado
        registrar_operador(self.directorio, SID_TOKEN, cuenta='TESTDOM\\operador')
        (self.directorio / '.env').write_text('SECRET_KEY=' + 'A' * 60 + '\n', encoding='utf-8')
        (self.directorio / 'db.sqlite3').touch()

    # 7. Ejecución posterior con SID del token coincidente → arranque normal
    def test_ejecucion_posterior_sid_coincidente_pasa(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            resultado = validar_operador(self.directorio, sid_actual=None)
        self.assertTrue(resultado)

    # 8. Ejecución posterior con SID diferente del token → PermissionError
    def test_ejecucion_posterior_sid_diferente_lanza_error(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_OTRO}), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            with self.assertRaises(PermissionError) as ctx:
                validar_operador(self.directorio, sid_actual=None)
        self.assertIn('no autorizado', str(ctx.exception))

    # 9. Cuenta administradora rechazada en modo instalado
    def test_cuenta_administradora_rechazada(self):
        env_sin_permiso = {k: v for k, v in os.environ.items()
                           if k != 'INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR'}
        env_sin_permiso['INVENTARIOS_OPERADOR_SID_SIMULADO'] = SID_TOKEN
        with patch.dict(os.environ, env_sin_permiso, clear=True):
            with patch('desktop.seguridad.es_administrador', return_value=True):
                with self.assertRaises(PermissionError):
                    obtener_y_verificar_sid_operador(parametro_sid=None)

    # 10. El argumento coincidente con el token pasa en ejecución posterior
    def test_argumento_coincidente_con_token_pasa_en_ejecucion_posterior(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            # La función debe devolver el SID del token, no el argumento
            resultado = obtener_y_verificar_sid_operador(parametro_sid=SID_TOKEN)
        self.assertEqual(resultado, SID_TOKEN)

    # 10b. Argumento diferente del token en ejecución posterior → PermissionError
    def test_argumento_diferente_del_token_en_ejecucion_posterior_es_rechazado(self):
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_TOKEN}), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            with self.assertRaises(PermissionError):
                obtener_y_verificar_sid_operador(parametro_sid=SID_OTRO)


# ---------------------------------------------------------------------------
# Bloque 4: recuperación — mismos controles que el arranque normal
# ---------------------------------------------------------------------------
class RecuperacionIdentidadTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='recuperacion_id_')
        self.addCleanup(self.temp.cleanup)
        self.directorio = Path(self.temp.name)

    # La recuperación no debe poder ejecutarse con SID diferente al token
    def test_recuperacion_rechaza_sid_diferente_al_token(self):
        # Registrar operador
        registrar_operador(self.directorio, SID_TOKEN)
        (self.directorio / '.env').write_text('SECRET_KEY=' + 'A' * 60 + '\n', encoding='utf-8')

        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_OTRO}), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            with self.assertRaises(PermissionError):
                inicializacion.recuperar_inicializacion_incompleta(
                    self.directorio, forzar=True, modo='instalado',
                    sid_operador=SID_TOKEN,  # argumento dice SID correcto pero token es SID_OTRO
                )

    def test_recuperacion_argumento_coincide_registro_pero_no_token_es_rechazado(self):
        """Un SID falso en el argumento no da acceso aunque coincida con el registro."""
        registrar_operador(self.directorio, SID_TOKEN)
        (self.directorio / '.env').write_text('SECRET_KEY=' + 'A' * 60 + '\n', encoding='utf-8')

        # El token es SID_OTRO (diferente del registrado y del argumento)
        # El argumento es SID_TOKEN (el registrado, pero no el token real)
        with patch.dict(os.environ, {'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_OTRO}), \
             patch.object(inicializacion, '_validar_ruta', return_value=self.directorio), \
             patch('desktop.seguridad.es_administrador', return_value=False):
            with self.assertRaises(PermissionError):
                inicializacion.recuperar_inicializacion_incompleta(
                    self.directorio, forzar=True, modo='instalado',
                    sid_operador=SID_TOKEN,
                )


class ModoCongeladoHooksTests(unittest.TestCase):
    """En modo congelado (sys.frozen=True) los hooks de entorno quedan deshabilitados."""

    def test_excepcion_admin_por_entorno_no_funciona_en_modo_congelado(self):
        from desktop import seguridad
        with patch.object(sys, 'frozen', True, create=True), \
             patch.dict(os.environ, {
                 'INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR': '1',
                 'INVENTARIOS_OPERADOR_SID_SIMULADO': SID_OTRO,
             }), \
             patch('desktop.seguridad.es_administrador', return_value=True):
            # INVENTARIOS_OPERADOR_SID_SIMULADO no debe surtir efecto: debe consultarse el token real
            sid_real = seguridad.obtener_sid_actual()
            self.assertNotEqual(sid_real, SID_OTRO)
            # INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR no debe permitir admin elevado
            with self.assertRaises(PermissionError):
                obtener_y_verificar_sid_operador(parametro_sid=None)

    def test_es_administrador_consulta_token_real_windows(self):
        from desktop.seguridad import es_administrador
        resultado = es_administrador()
        self.assertIsInstance(resultado, bool)


if __name__ == '__main__':
    unittest.main()
