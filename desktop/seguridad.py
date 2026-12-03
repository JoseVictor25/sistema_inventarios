"""Control de identidad Windows, SID del operador y permisos ACL para B3.

Mecanismo por equipo con una sola identidad Windows autorizada para acceder a los datos.
SYSTEM y Administradores mantienen acceso administrativo; el operador autorizado
gestiona el negocio. Everyone, Users y Authenticated Users no tienen acceso a los datos.
"""
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

logger = logging.getLogger(__name__)

# SIDs bien conocidos en Windows
SID_SYSTEM = 'S-1-5-18'
SID_ADMINISTRADORES = 'S-1-5-32-544'
SID_USERS = 'S-1-5-32-545'
SID_AUTHENTICATED_USERS = 'S-1-5-11'
SID_EVERYONE = 'S-1-1-0'

# Constantes Win32 usadas por las consultas de identidad del token.
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1
TOKEN_ELEVATION_CLASS = 20
ERROR_INSUFFICIENT_BUFFER = 122
FILE_ATTRIBUTE_REPARSE_POINT = 0x0400


def obtener_sid_actual():
    """Obtiene de forma fiable el SID del usuario del proceso actual en Windows.

    Utiliza llamadas nativas de Advapi32 y Kernel32 mediante ctypes.
    En pruebas permite sobreescritura controlada mediante variable de entorno,
    deshabilitada siempre cuando sys.frozen es verdadero.
    """
    if not getattr(sys, 'frozen', False):
        simulado = os.environ.get('INVENTARIOS_OPERADOR_SID_SIMULADO')
        if simulado:
            return simulado

    if os.name != 'nt':
        return 'S-1-5-21-SIMULADO-0000000000-0000000000-1000'

    try:
        import ctypes
        from ctypes import wintypes

        # OpenProcessToken pertenece a Advapi32; Kernel32 solo aporta el
        # proceso actual, el cierre del handle y LocalFree. Se usan WinDLL con
        # use_last_error=True para que ctypes.get_last_error() sea fiable.
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)

        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)
        ]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        token = wintypes.HANDLE()
        ctypes.set_last_error(0)
        if not advapi32.OpenProcessToken(
                kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
            raise RuntimeError(
                f'Error al abrir token de proceso (WinError {ctypes.get_last_error()}).'
            )

        try:
            longitud = wintypes.DWORD(0)
            ctypes.set_last_error(0)
            # La primera consulta debe fallar con ERROR_INSUFFICIENT_BUFFER y
            # dejar en longitud el tamaño exacto del TOKEN_USER.
            advapi32.GetTokenInformation(
                token, TOKEN_USER_CLASS, None, 0, ctypes.byref(longitud))
            error = ctypes.get_last_error()
            if error != ERROR_INSUFFICIENT_BUFFER or longitud.value == 0:
                raise RuntimeError(
                    'Error al consultar el tamaño de TokenUser '
                    f'(WinError {error}, bytes {longitud.value}).'
                )

            buffer = ctypes.create_string_buffer(longitud.value)
            if not advapi32.GetTokenInformation(
                    token, TOKEN_USER_CLASS, buffer, longitud.value,
                    ctypes.byref(longitud)):
                raise RuntimeError(
                    'Error al obtener información de token '
                    f'(WinError {ctypes.get_last_error()}).'
                )

            p_sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            p_cadena = wintypes.LPWSTR()
            if not advapi32.ConvertSidToStringSidW(p_sid, ctypes.byref(p_cadena)):
                raise RuntimeError(
                    f'Error al convertir SID a texto (WinError {ctypes.get_last_error()}).'
                )

            try:
                sid_str = p_cadena.value
            finally:
                if p_cadena:
                    # LocalFree devuelve NULL al tener éxito y el handle si falla.
                    residuo = kernel32.LocalFree(ctypes.cast(p_cadena, ctypes.c_void_p))
                    if residuo:
                        logger.warning(
                            'LocalFree no liberó la cadena del SID (código %s).', residuo)

            if not sid_str:
                raise RuntimeError('La conversión del SID devolvió una cadena vacía.')
            return sid_str
        finally:
            if not kernel32.CloseHandle(token):
                logger.warning(
                    'CloseHandle falló al cerrar el token del proceso (WinError %s).',
                    ctypes.get_last_error(),
                )
    except Exception as exc:
        logger.error('No se pudo resolver el SID nativo: %s', exc)
        raise RuntimeError(f'Fallo al identificar la cuenta Windows del operador: {exc}') from exc


def es_administrador():
    """Comprueba si el token real del proceso actual en Windows posee elevación o membresía administrativa activa."""
    if os.name != 'nt':
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    shell32 = ctypes.WinDLL('shell32', use_last_error=True)

    # OpenProcessToken se exporta desde Advapi32, no desde Kernel32.
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    ]
    advapi32.OpenProcessToken.restype = wintypes.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
    ]
    advapi32.GetTokenInformation.restype = wintypes.BOOL
    shell32.IsUserAnAdmin.argtypes = []
    shell32.IsUserAnAdmin.restype = wintypes.BOOL

    token = wintypes.HANDLE()
    ctypes.set_last_error(0)
    if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        raise RuntimeError(
            'No se pudo abrir el token del proceso para verificar elevación: '
            f'WinError {ctypes.get_last_error()}'
        )

    try:
        elevado = wintypes.DWORD(0)
        retorno = wintypes.DWORD(0)
        if not advapi32.GetTokenInformation(
            token, TOKEN_ELEVATION_CLASS, ctypes.byref(elevado),
            ctypes.sizeof(elevado), ctypes.byref(retorno)
        ):
            raise RuntimeError(
                'No se pudo consultar TokenElevation del proceso: '
                f'WinError {ctypes.get_last_error()}'
            )
        if retorno.value != ctypes.sizeof(elevado):
            raise RuntimeError(
                'TokenElevation devolvió un tamaño inesperado: '
                f'{retorno.value} (esperado {ctypes.sizeof(elevado)}).'
            )
        if bool(elevado.value):
            return True
    finally:
        if not kernel32.CloseHandle(token):
            logger.warning(
                'CloseHandle falló al cerrar el token de elevación (WinError %s).',
                ctypes.get_last_error(),
            )

    return bool(shell32.IsUserAnAdmin())


def identificar_sid_operador(parametro_sid=None, permitir_admin=False):
    """Identifica el SID del operador de forma segura sin confundirlo con un Administrador elevado.

    Reglas:
    1. Si se proporciona parametro_sid (ej. vía /OPERATOR_SID o variable de entorno),
       se valida su formato S-1-... y se prioriza.
       ADVERTENCIA: esta función devuelve el parámetro tal como fue recibido y NO
       lo compara con el token del proceso. Para validar identidad efectiva en modo
       instalado, utilice obtener_y_verificar_sid_operador().
    2. Si el proceso actual está ELEVADO como Administrador y NO se proporcionó
       parametro_sid:
       - Si permitir_admin es False, lanza ValueError para evitar que el instalador
         asigne erróneamente el SID de la cuenta de TI/Admin como operador del negocio.
       - Si permitir_admin es True, acepta el SID actual.
    3. Si el proceso es de un usuario estándar (no elevado), se toma su SID nativo.
    """
    if parametro_sid:
        if not isinstance(parametro_sid, str) or not parametro_sid.startswith('S-1-'):
            raise ValueError(f'El SID de operador proporcionado no es válido: {parametro_sid}')
        return parametro_sid

    if not getattr(sys, 'frozen', False):
        simulado = os.environ.get('INVENTARIOS_OPERADOR_SID_SIMULADO')
        if simulado:
            return simulado

    sid_actual = obtener_sid_actual()

    # Si está elevado y no se indicó SID explícito
    if es_administrador() and not permitir_admin:
        permitir_entorno = (
            not getattr(sys, 'frozen', False)
            and bool(os.environ.get('INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR'))
        )
        if not permitir_entorno:
            raise ValueError(
                'El proceso se ejecuta con privilegios elevados de Administrador sin indicar '
                'un SID de operador explícito. Para evitar registrar una cuenta administrativa '
                'como operador del negocio, especifique --operador-sid o /OPERATOR_SID=.'
            )

    return sid_actual


def obtener_y_verificar_sid_operador(parametro_sid=None):
    """Obtiene el SID real del token del proceso y, si se proporcionó un parámetro, lo compara.

    Esta función es el único punto de entrada seguro para identificar al operador
    en modo instalado. Aplica las siguientes garantías:

    1. Siempre obtiene el SID real mediante la API Win32 (obtener_sid_actual()).
    2. Si se proporcionó parametro_sid (vía --operador-sid), valida su formato y
       lo compara contra el SID real del token; si no coinciden, lanza PermissionError.
    3. Rechaza cuentas administrativas elevadas salvo que esté explícitamente
       permitido mediante INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR.
    4. Siempre devuelve el SID del token (nunca el del parámetro) como identidad
       efectiva. El parámetro solo actúa como pista adicional de verificación.

    Returns:
        str: SID del token real del proceso (fuente fiable de identidad).

    Raises:
        ValueError: si parametro_sid tiene formato inválido.
        PermissionError: si parametro_sid no coincide con el SID del token, o si
            el proceso está elevado y no se permite admin como operador.
        RuntimeError: si no se puede obtener el SID real del token.
    """
    # Paso 1: validar formato del parámetro antes de consultar el token
    if parametro_sid is not None:
        if not isinstance(parametro_sid, str) or not parametro_sid.startswith('S-1-'):
            raise ValueError(f'El SID de operador proporcionado no es válido: {parametro_sid}')

    # Paso 2: obtener SID real del token (fuente fiable)
    sid_token = obtener_sid_actual()

    # Paso 3: si se proporcionó parámetro, comparar contra el token
    if parametro_sid is not None and sid_token != parametro_sid:
        raise PermissionError(
            f'El SID indicado por el acceso directo ({parametro_sid}) no coincide '
            f'con el SID real del proceso ({sid_token}). '
            'El argumento --operador-sid no puede suplantar la identidad del proceso activo. '
            'Inicia sesión con la cuenta correcta.'
        )

    # Paso 4: rechazar cuentas administrativas elevadas
    # En entorno congelado (sys.frozen), la variable de excepción no surte efecto.
    permitir_admin_entorno = (
        not getattr(sys, 'frozen', False)
        and bool(os.environ.get('INVENTARIOS_PERMITIR_ADMIN_COMO_OPERADOR'))
    )
    if es_administrador() and not permitir_admin_entorno:
        raise PermissionError(
            'El proceso se ejecuta con privilegios elevados de Administrador. '
            'La aplicación no debe ejecutarse como administrador elevado. '
            'Cierra esta sesión e inicia con la cuenta del operador del negocio.'
        )

    # Devolver el SID del token, no el parámetro
    return sid_token


def verificar_directorio_seguro(directorio_datos, sid_esperado=None, permitir_ausente=False):
    """Comprueba que el directorio de datos no contenga configuraciones inseguras.

    Verifica antes de resolver la ruta:
    - Que ni la ruta ni sus componentes padres sean enlaces simbólicos, junctions
      ni reparse points (FILE_ATTRIBUTE_REPARSE_POINT).
    - Que exista como directorio real (en modo instalado una carpeta ausente
      provoca PermissionError; solo se permite si permitir_ausente=True).
    - Que no conceda permisos a Everyone, Users o Authenticated Users.
    - Si existe operador.json, que coincida con sid_esperado (si se proporciona).

    Lanza PermissionError o ValueError si detecta condiciones inseguras.
    """
    import stat as stat_module

    ruta_original = Path(directorio_datos)
    componentes = [
        parte for parte in reversed((ruta_original, *ruta_original.parents))
        if parte != parte.parent
    ]
    if not componentes:
        componentes = [ruta_original]

    for parte in componentes:
        try:
            lst = parte.lstat()
        except FileNotFoundError as exc:
            if permitir_ausente and parte == ruta_original:
                return True
            raise PermissionError(
                f'El directorio de datos no existe: {ruta_original}.'
            ) from exc
        except OSError as exc:
            raise PermissionError(
                f'No se puede inspeccionar el directorio de datos ({parte}): {exc}'
            ) from exc

        es_reparse = (
            getattr(lst, 'st_reparse_tag', 0) != 0
            or (getattr(lst, 'st_file_attributes', 0) & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            or parte.is_symlink()
            or (hasattr(parte, 'is_junction') and parte.is_junction())
        )
        if es_reparse:
            raise ValueError('Directorio inseguro: no se permiten enlaces simbólicos ni redirecciones.')
        if not stat_module.S_ISDIR(lst.st_mode):
            raise ValueError(f'La ruta de datos no es un directorio: {parte}.')

    d = ruta_original.resolve()

    # Inspección de ACLs en Windows
    if os.name == 'nt':
        inspeccion = inspeccionar_permisos_icacls(d)
        if not inspeccion.get('seguro') or inspeccion.get('tiene_inseguros'):
            raise PermissionError(
                f'El directorio de datos {d} tiene permisos inseguros asignados a '
                'Everyone, Users o Authenticated Users. '
                'Se requiere que un Administrador configure permisos exclusivos antes de operar.'
            )

    # Registro de operador preexistente
    if sid_esperado:
        registro = leer_registro_operador(d)
        if registro and registro.get('sid') != sid_esperado:
            raise PermissionError(
                f'El directorio pertenece al operador {registro.get("sid")}, '
                f'no coincide con el esperado {sid_esperado}.'
            )

    return True


def obtener_cuenta_actual():
    """Identificador legible (Dominio\\Usuario) de la cuenta actual."""
    dominio = os.environ.get('USERDOMAIN', '')
    usuario = os.environ.get('USERNAME', '')
    if dominio and usuario:
        return f'{dominio}\\{usuario}'
    return usuario or 'Desconocido'


def leer_registro_operador(directorio_datos):
    """Lee el registro de operador autorizado en operador.json si existe."""
    archivo = Path(directorio_datos) / 'operador.json'
    if not archivo.is_file():
        return None
    try:
        with archivo.open('r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as exc:
        raise ValueError(f'Archivo de operador dañado o ilegible: {exc}') from exc


def registrar_operador(directorio_datos, sid, cuenta=None, version='0.10.0', *,
                       directorio_fijado=None):
    """Registra de manera atómica el operador autorizado de esta instalación.

    ``directorio_fijado`` permite escribir ``operador.json`` mediante un handle
    retenido (T1), sin volver a resolver el nombre absoluto del directorio.
    Lanza ValueError si el SID es inválido o si ya existe otro operador registrado.
    """
    from .release_gate import require_installed_path_if_production
    require_installed_path_if_production(directorio_datos)
    if not sid or not isinstance(sid, str) or not sid.startswith('S-1-'):
        raise ValueError('SID de operador inválido.')

    archivo = Path(directorio_datos) / 'operador.json'
    existente = None
    if directorio_fijado is not None:
        if directorio_fijado.existe('operador.json'):
            try:
                with directorio_fijado.abrir_lectura('operador.json') as f:
                    existente = json.load(f)
            except Exception as exc:
                raise ValueError(f'Archivo de operador dañado o ilegible: {exc}') from exc
    elif archivo.is_file():
        existente = leer_registro_operador(directorio_datos)

    if existente and existente.get('sid') != sid:
        raise ValueError(
            f"La instalación ya tiene asignado el operador {existente.get('sid')}. "
            'Para transferir el acceso use el procedimiento controlado migrar_operador.'
        )

    datos = {
        'sid': sid,
        'cuenta': cuenta or obtener_cuenta_actual(),
        'version': version,
        'fecha_registro': datetime.now(timezone.utc).isoformat(),
        'historial_migraciones': []
    }
    if directorio_fijado is not None:
        contenido = json.dumps(datos, indent=2).encode('utf-8')
        directorio_fijado.escribir_atomico('operador.json', contenido, reemplazar=False)
        return datos

    provisional = archivo.with_suffix('.tmp')
    with provisional.open('w', encoding='utf-8') as f:
        json.dump(datos, f, indent=2)
    os.replace(provisional, archivo)
    return datos


def validar_operador(directorio_datos, sid_actual=None):
    """Comprueba que el proceso actual coincida con el operador autorizado.

    Lanza:
        PermissionError: si el SID del proceso no coincide con el operador registrado.
    Devuelve:
        True si coincide.
        False si la instalación aún no tiene operador registrado (ej. primer arranque antes de inicializar).
    """
    registro = leer_registro_operador(directorio_datos)
    if not registro:
        return False

    sid_esperado = registro.get('sid')
    sid_real = sid_actual or obtener_sid_actual()

    if sid_real != sid_esperado:
        raise PermissionError(
            f'Operador Windows no autorizado. Esta instalación pertenece al operador con SID '
            f"'{sid_esperado}' ({registro.get('cuenta', 'desconocido')}), "
            f"pero el proceso se ejecuta como '{sid_real}'."
        )
    return True


def migrar_operador(directorio_datos, nuevo_sid, nuevo_cuenta=None, autorizacion_admin=False):
    """Procedimiento controlado para cambiar la cuenta autorizada de una instalación.

    Exige confirmación de administrador para evitar apropiación indebida de datos.
    Registra una auditoría inmutable en logs/migracion_operador.log.
    """
    from .release_gate import require_installed_path_if_production
    require_installed_path_if_production(directorio_datos)
    if not autorizacion_admin:
        raise PermissionError('La migración de operador exige autorización administrativa explícita.')

    if not nuevo_sid or not isinstance(nuevo_sid, str) or not nuevo_sid.startswith('S-1-'):
        raise ValueError('El nuevo SID de operador no es válido.')

    registro_previo = leer_registro_operador(directorio_datos)
    if not registro_previo:
        raise ValueError('No existe una instalación previa para migrar.')

    sid_anterior = registro_previo.get('sid')
    if sid_anterior == nuevo_sid:
        return registro_previo

    historial = registro_previo.get('historial_migraciones', [])
    evento = {
        'fecha': datetime.now(timezone.utc).isoformat(),
        'sid_anterior': sid_anterior,
        'cuenta_anterior': registro_previo.get('cuenta'),
        'sid_nuevo': nuevo_sid,
        'cuenta_nueva': nuevo_cuenta or 'No especificada',
    }
    historial.append(evento)

    nuevo_registro = {
        'sid': nuevo_sid,
        'cuenta': nuevo_cuenta or obtener_cuenta_actual(),
        'version': registro_previo.get('version', '0.10.0'),
        'fecha_registro': registro_previo.get('fecha_registro'),
        'fecha_actualizacion': datetime.now(timezone.utc).isoformat(),
        'historial_migraciones': historial,
    }

    # Registrar en bitácora de seguridad
    logs_dir = Path(directorio_datos) / 'logs'
    logs_dir.mkdir(parents=True, exist_ok=True)
    bitacora = logs_dir / 'migracion_operador.log'
    with bitacora.open('a', encoding='utf-8') as f:
        f.write(
            f"[{evento['fecha']}] CAMBIO CONTROLADO DE OPERADOR: "
            f"{sid_anterior} -> {nuevo_sid} (cuenta: {nuevo_registro['cuenta']})\n"
        )

    # Actualizar operador.json atómicamente
    archivo = Path(directorio_datos) / 'operador.json'
    provisional = archivo.with_suffix('.tmp')
    with provisional.open('w', encoding='utf-8') as f:
        json.dump(nuevo_registro, f, indent=2)
    os.replace(provisional, archivo)
    return nuevo_registro


def observar_propietario(directorio_datos):
    """Observa el SID owner; no certifica que la forma de asignarlo sea válida."""
    if os.name != 'nt':
        raise OSError('La observación del propietario solo está disponible en Windows.')
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    owner = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    advapi32.GetNamedSecurityInfoW.argtypes = [
        wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
    status = advapi32.GetNamedSecurityInfoW(
        str(directorio_datos), 1, 0x00000001,
        ctypes.byref(owner), None, None, None, ctypes.byref(descriptor))
    if status != 0:
        raise OSError(status, 'No se pudo consultar el propietario del directorio.')
    try:
        owner_text = wintypes.LPWSTR()
        advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL
        if not advapi32.ConvertSidToStringSidW(owner, ctypes.byref(owner_text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return owner_text.value
        finally:
            kernel32.LocalFree.argtypes = [ctypes.c_void_p]
            kernel32.LocalFree.restype = ctypes.c_void_p
            kernel32.LocalFree(ctypes.cast(owner_text, ctypes.c_void_p))
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        kernel32.LocalFree(descriptor)


def generar_comandos_icacls(directorio_datos, sid_operador):
    """Genera la secuencia exacta de argumentos icacls para asegurar el directorio de datos.

    Reglas:
    1. Deshabilitar herencia y remover permisos heredados (/inheritance:r).
    2. Conceder control total al sistema operativo (SYSTEM: S-1-5-18).
    3. Conceder control total a los Administradores locales (Administrators: S-1-5-32-544).
    4. Conceder control total/modificación al operador autorizado con propagación de herencia ((OI)(CI)F).
    5. Remover accesos para Users (S-1-5-32-545), Authenticated Users (S-1-5-11) y Everyone (S-1-1-0).
    """
    d = str(Path(directorio_datos).resolve())
    return [
        ['icacls', d, '/inheritance:r'],
        ['icacls', d, '/grant:r', f'*{SID_SYSTEM}:(OI)(CI)F', f'*{SID_ADMINISTRADORES}:(OI)(CI)F'],
        ['icacls', d, '/grant:r', f'*{sid_operador}:(OI)(CI)F'],
        ['icacls', d, '/remove:g', f'*{SID_USERS}', f'*{SID_AUTHENTICATED_USERS}', f'*{SID_EVERYONE}'],
    ]


def aplicar_permisos_seguros(directorio_datos, sid_operador, *, solo_nuevo=False):
    """Ejecuta los comandos icacls sobre el directorio de datos especificado.

    Arquitectura de permisos (B3):
    ─────────────────────────────
    El instalador (elevado como Admin) NO aplica las ACLs porque en ese
    contexto el SID activo sería el del Administrador, no el del operador
    del negocio. Las ACLs se aplican en el PRIMER ARRANQUE de la aplicación,
    que se ejecuta bajo la cuenta del operador final.

    Cuándo llamar esta función:
        - Primer arranque (nueva instalación): siempre.
        - Arranques posteriores: NO (solo_nuevo=True lo garantiza).
        - Migración de operador: sí, tras registrar_operador() con nuevo SID.

    Garantías de seguridad:
        - No se aplica sobre rutas dentro de Program Files.
        - No se aplica sobre la raíz de ProgramData.
        - Si la carpeta no existe, no se crea aquí; debe crearla el instalador.
        - Si las ACLs ya están aplicadas y el SID coincide, no se reaplican
          innecesariamente (solo_nuevo=True).

    ADVERTENCIA: Esta función modifica los permisos NTFS reales del directorio.
    Solo debe ejecutarse sobre la carpeta de datos de la instalación autorizada,
    jamás en entornos de prueba que usen rutas de ProgramData reales.
    """
    if os.name != 'nt':
        return True

    from .release_gate import require_installed_path_if_production
    require_installed_path_if_production(directorio_datos)

    directorio_datos = Path(directorio_datos).resolve()

    # Solo aplicar en primer arranque si se indica
    if solo_nuevo:
        # Verificar si ya existe operador.json con el mismo SID (ya inicializado antes)
        registro = leer_registro_operador(directorio_datos)
        if registro and registro.get('acl_aplicadas') and registro.get('sid') == sid_operador:
            logger.debug('ACLs ya aplicadas para SID %s, no se reaplican.', sid_operador)
            return True

    comandos = generar_comandos_icacls(directorio_datos, sid_operador)
    exito = True
    for cmd in comandos:
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            logger.error(
                'icacls (%s) retornó código %s: %s', cmd[2] if len(cmd) > 2 else '', 
                 res.returncode, 
                 res.stderr or res.stdout
            )
            exito = False

    # Registrar en operador.json que las ACLs fueron aplicadas
    if exito:
        try:
            archivo = directorio_datos / 'operador.json'
            if archivo.is_file():
                registro = leer_registro_operador(directorio_datos)
                if registro:
                    registro['acl_aplicadas'] = True
                    registro['acl_fecha'] = datetime.now(timezone.utc).isoformat()
                    provisional = archivo.with_suffix('.tmp')
                    with provisional.open('w', encoding='utf-8') as f:
                        json.dump(registro, f, indent=2)
                    os.replace(provisional, archivo)
        except Exception as exc:
            logger.warning('No se pudo registrar aplicación de ACLs: %s', exc)

    return exito


def inspeccionar_permisos_icacls(directorio_datos):
    """Inspecciona los permisos configurados con icacls y verifica que Everyone y Users no tengan acceso."""
    if os.name != 'nt':
        return {'seguro': True, 'salida': 'No aplicable en SO no-Windows'}
    d = str(Path(directorio_datos).resolve())
    res = subprocess.run(['icacls', d], capture_output=True, text=True)
    salida = res.stdout
    # Verificar que no figuren Everyone o Users con permisos concedidos
    inseguros = ['Everyone', 'Todos', 'BUILTIN\\Users', 'BUILTIN\\Usuarios', 'NT AUTHORITY\\Authenticated Users', 'Usuarios autentificados']
    tiene_inseguros = any(f'{ins}:' in salida for ins in inseguros)
    return {
        'seguro': not tiene_inseguros and res.returncode == 0,
        'salida': salida,
        'tiene_inseguros': tiene_inseguros
    }
