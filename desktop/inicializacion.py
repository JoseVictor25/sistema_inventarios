"""Inicialización exclusiva y segura; nunca migra una instalación existente de forma implícita.

Bloque A: modo temporal experimental.
Bloque B3: persistencia segura, verificación de operador Windows y tolerancia a interrupciones.
"""
import os
from pathlib import Path
import secrets
import sqlite3
import sys

from .rutas import recursos, validar_temporal, validar_datos_instalados
from .acceso_seguro import cerrar_handle, fijar_directorio, tamano_handle
from .seguridad import (
    validar_operador,
    registrar_operador,
    obtener_sid_actual,
    identificar_sid_operador,
    obtener_y_verificar_sid_operador,
    verificar_directorio_seguro,
)


def _validar_ruta(ruta, modo=None):
    """Resuelve y valida la ruta según el modo solicitado o deducido."""
    if modo == 'temporal':
        return validar_temporal(ruta)
    if modo == 'instalado':
        from .release_gate import require_installed_path_if_production
        require_installed_path_if_production(ruta)
        return validar_datos_instalados(ruta)
    if modo == 'portable':
        from .rutas import validar_datos_portables
        return validar_datos_portables(ruta)
    try:
        return validar_temporal(ruta)
    except ValueError:
        from .release_gate import require_installed_path_if_production
        require_installed_path_if_production(ruta)
        return validar_datos_instalados(ruta)


def _verificar_directorio_auxiliar(ruta):
    """Comprueba por nombre que un directorio auxiliar sea real y no un reparse.

    Esta verificación reduce la ventana de exposición, pero NO elimina la
    carrera TOCTOU entre ``lstat()``/``mkdir()`` y la apertura posterior por
    nombre. Eliminarla de verdad exige crear y abrir el directorio de forma
    relativa a un handle retenido (mecanismo T1-B) y conservar ese handle
    durante todo el uso del directorio; eso es un cambio de arquitectura.
    """
    import stat as stat_module

    ruta = Path(ruta)
    try:
        st = ruta.lstat()
    except FileNotFoundError as exc:
        raise PermissionError(f'El directorio auxiliar no existe: {ruta}.') from exc
    except OSError as exc:
        raise PermissionError(
            f'No se puede inspeccionar el directorio auxiliar ({ruta}): {exc}'
        ) from exc

    if (
        getattr(st, 'st_reparse_tag', 0) != 0
        or (getattr(st, 'st_file_attributes', 0) & 0x0400) != 0
        or ruta.is_symlink()
        or (hasattr(ruta, 'is_junction') and ruta.is_junction())
    ):
        raise ValueError(
            f'El directorio auxiliar es un enlace simbólico, junction o reparse point: {ruta}.'
        )
    if not stat_module.S_ISDIR(st.st_mode):
        raise ValueError(f'La ruta auxiliar no es un directorio: {ruta}.')


def _verificar_archivo_instalacion(ruta):
    """Rechaza enlaces, reparse points y enlaces físicos en archivos instalados.

    Se aplica antes de leer ``.env`` o de crear/abrir ``db.sqlite3`` para que
    la recuperación no escriba a través de una ruta sustituida.
    """
    import stat as stat_module

    ruta = Path(ruta)
    try:
        st = ruta.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PermissionError(
            f'No se puede inspeccionar el archivo de instalación ({ruta}): {exc}'
        ) from exc

    if (
        getattr(st, 'st_reparse_tag', 0) != 0
        or (getattr(st, 'st_file_attributes', 0) & 0x0400) != 0
        or ruta.is_symlink()
    ):
        raise ValueError(f'El archivo de instalación es un enlace o reparse point: {ruta}.')
    if not stat_module.S_ISREG(st.st_mode):
        raise ValueError(f'La ruta de instalación no es un archivo regular: {ruta}.')
    if st.st_nlink > 1:
        raise ValueError(
            f'No se permiten enlaces físicos para datos o configuración: {ruta}.'
        )


def configurar(ruta, autorizar_nueva=False, solo_respaldo=False, modo=None, sid_operador=None,
               portable_db_key=None, mantener_guardia=True):
    """Configura el entorno de ejecución, valida seguridad y prepara Django.

    Garantías:
    - Nunca sobreescribe secretos existentes ni regenera SECRET_KEY sobre datos existentes.
    - Rechaza instalaciones incompletas o corruptas.
    - Verifica el SID del operador autorizado en modo instalado.
    - En instalaciones nuevas autorizadas crea SQLite, .env con clave criptográfica y aplica esquema.
    - Si ya existe esquema con migraciones pendientes, bloquea el inicio funcional (exige actualización sobre copia).
    """
    if modo == 'portable':
        from . import portable
        portable.activar_modo(ruta, portable_db_key)
    destino = _validar_ruta(ruta, modo=modo)
    base, entorno = destino / 'db.sqlite3', destino / '.env'
    logs_dir = destino / 'logs'
    respaldos_dir = destino / 'respaldos'

    if modo == 'portable':
        for archivo_protegido in (base, entorno, destino / 'operador.json'):
            _verificar_archivo_instalacion(archivo_protegido)
    nueva = not base.exists() and not entorno.exists()
    if nueva and not autorizar_nueva:
        raise ValueError('Instalación nueva: requiere --inicializar.')
    if not nueva and (not base.is_file() or not entorno.is_file()):
        raise ValueError('Instalación incompleta: conserva los archivos y revisa la configuración.')
    if base.is_symlink() or entorno.is_symlink():
        raise ValueError('Archivos de instalación inseguros.')
    if any(p.exists() and p.stat().st_nlink > 1 for p in (base, entorno)):
        raise ValueError('No se permiten enlaces físicos para datos o configuración.')

    # Validación o registro del operador Windows autorizado en modo instalado
    if modo in ('temporal', 'portable'):
       es_instalado = False
    elif modo == 'instalado':
        es_instalado = True
    else:
        try:
            validar_temporal(destino)
            es_instalado = False
        except ValueError:
            es_instalado = True

    if es_instalado:
        # FASE 1: obtener el SID real del token del proceso. Este es el único
        # identificador fiable de la identidad del operador. El argumento
        # sid_operador (--operador-sid del acceso directo) solo es una pista
        # de verificación; nunca se acepta como sustituto de la identidad real.
        sid_efectivo = obtener_y_verificar_sid_operador(parametro_sid=sid_operador)

        # ORDEN DE COMPROBACIONES (garantía T1):
        #   1. identidad (token) → sid_efectivo  [ya realizado arriba]
        #   2. ACL del directorio → verificar_directorio_seguro()
        #   3. operador registrado → validar_operador() (solo instalaciones previas)
        #   4. lock de instancia  → adquirido en launcher ANTES de llamar a configurar()
        #   5. mkdir y escritura  → solo tras superar 1-3
        #
        # En primera instalación (nueva=True):
        #   - El directorio existe porque el instalador lo creó; launcher.py ya lo
        #     verificó con _verificar_ruta_datos_instalados() antes de llegar aquí.
        #   - sid_esperado=None indica que no hay operador.json que comparar; la
        #     verificación de ACL del directorio sí se realiza (el directorio existe).
        #   - registrar_operador() escribe operador.json DESPUÉS de verificar ACL.
        verificar_directorio_seguro(destino, sid_esperado=sid_efectivo if not nueva else None)
        if not nueva:
            # Siempre validar contra el token real (sid_actual=None fuerza obtener_sid_actual)
            validar_operador(destino, sid_actual=None)

    # No crear la carpeta de datos en modo instalado: solo en modo temporal.
    # FASE 1: en modo instalado se fija el directorio por handle y se crean los
    # auxiliares de forma relativa. La comprobación lstat() previa se conserva
    # como detección temprana, pero la garantía la aporta el handle retenido.
    pin_destino = None
    try:
        if es_instalado:
            import stat as stat_module
            try:
                st_destino = destino.lstat()
            except FileNotFoundError as exc:
                raise PermissionError(
                    f'La carpeta de datos instalada no existe o desapareció antes de escribir: {destino}.'
                ) from exc
            except OSError as exc:
                raise PermissionError(
                    f'No se puede acceder a la carpeta de datos instalada: {destino}. Detalle: {exc}'
                ) from exc
            if (
                getattr(st_destino, 'st_reparse_tag', 0) != 0
                or (getattr(st_destino, 'st_file_attributes', 0) & 0x0400) != 0
                or destino.is_symlink()
                or (hasattr(destino, 'is_junction') and destino.is_junction())
                or not stat_module.S_ISDIR(st_destino.st_mode)
            ):
                raise ValueError(f'La carpeta de datos instalada no es un directorio seguro: {destino}.')

            pin_destino = fijar_directorio(destino)
            for nombre_auxiliar in ('logs', 'respaldos'):
                hijo = pin_destino.abrir_subdirectorio(
                    nombre_auxiliar, crear=True, sid_operador=sid_efectivo)
                hijo.cerrar()
            # Detección posterior redundante: el handle ya rechazó reparse points.
            _verificar_directorio_auxiliar(logs_dir)
            _verificar_directorio_auxiliar(respaldos_dir)
        elif modo == 'portable':
            if not isinstance(portable_db_key, bytes) or len(portable_db_key) != 32:
                raise ValueError('El perfil portable debe autenticarse antes de abrir la base.')
            from .portable import django_secret
            clave_nueva = django_secret(portable_db_key)
            if nueva:
                pin_destino = fijar_directorio(destino)
                for nombre_auxiliar in ('logs', 'respaldos'):
                    hijo = pin_destino.abrir_subdirectorio(nombre_auxiliar, crear=True)
                    hijo.cerrar()
                pin_destino.escribir_atomico('.env', b'PORTABLE_MODE=1\n', reemplazar=False)
                handle_base = pin_destino.crear_exclusivo('db.sqlite3')
                cerrar_handle(handle_base)
                pin_destino.cerrar()
                pin_destino = None
            else:
                from dotenv import dotenv_values
                import io
                with fijar_directorio(destino) as pin_env:
                    with pin_env.abrir_lectura('.env', permitir_escritura=False) as archivo_env:
                        texto_env = archivo_env.read(64 * 1024 + 1).decode('utf-8')
                valores_portable = dotenv_values(stream=io.StringIO(texto_env))
                if valores_portable.get('PORTABLE_MODE') != '1':
                    raise ValueError('La carpeta no contiene un perfil portable válido.')
                with fijar_directorio(destino) as pin_aux:
                    for nombre_auxiliar in ('logs', 'respaldos'):
                        hijo = pin_aux.abrir_subdirectorio(nombre_auxiliar, crear=True)
                        hijo.cerrar()
        else:
            destino.mkdir(parents=True, exist_ok=True)
            logs_dir.mkdir(parents=True, exist_ok=True)
            respaldos_dir.mkdir(parents=True, exist_ok=True)
            _verificar_directorio_auxiliar(logs_dir)
            _verificar_directorio_auxiliar(respaldos_dir)

        if nueva and modo != 'portable':
            clave_nueva = secrets.token_urlsafe(64)
            if es_instalado and pin_destino is not None:
                # Escritura atómica por handle: provisional exclusivo y rename
                # relativo al directorio fijado.
                pin_destino.escribir_atomico(
                    '.env', ('SECRET_KEY=' + clave_nueva + '\n').encode('utf-8'),
                    reemplazar=False)
                handle_base = pin_destino.crear_exclusivo('db.sqlite3')
                cerrar_handle(handle_base)
                # Registrar operador inicial usando el mismo handle retenido.
                registrar_operador(
                    destino, sid_efectivo, directorio_fijado=pin_destino)
            else:
                # Escritura atómica de .env mediante archivo provisional
                entorno_tmp = entorno.with_suffix('.tmp')
                with entorno_tmp.open('w', encoding='utf-8') as archivo:
                    archivo.write('SECRET_KEY=' + clave_nueva + '\n')
                    archivo.flush()
                    os.fsync(archivo.fileno())
                os.replace(entorno_tmp, entorno)

                # Crear base vacía atómicamente
                with base.open('xb'):
                    pass

                # Registrar operador inicial si aplica. Se usa sid_efectivo
                # (token real), nunca el argumento del acceso directo.
                if es_instalado:
                    registrar_operador(destino, sid_efectivo)
    finally:
        if pin_destino is not None:
            pin_destino.cerrar()

    from dotenv import dotenv_values
    valores = dotenv_values(entorno)
    clave = clave_nueva if modo == 'portable' and 'clave_nueva' in locals() else valores.get('SECRET_KEY')
    if modo == 'portable' and (not isinstance(portable_db_key, bytes) or len(portable_db_key) != 32):
        raise ValueError('El perfil portable debe autenticarse antes de configurar Django.')
    if modo == 'portable' and mantener_guardia:
        from . import portable
        with fijar_directorio(destino) as pin_db:
            portable.fijar_base_datos(pin_db.abrir_lectura('db.sqlite3', permitir_escritura=True))
    if not clave or len(clave) < 50:
        raise ValueError('La configuración necesita una SECRET_KEY válida; no se regeneró.')

    os.environ.update(
        ENV_FILE=str(entorno),
        SECRET_KEY=clave,
        DATA_DIR=str(destino),
        DB_PATH=str(base),
        BACKUP_DIR=str(respaldos_dir),
        LOG_DIR=str(logs_dir),
        DJANGO_SETTINGS_MODULE='config.settings.escritorio',
        DEBUG='False',
        ALLOWED_HOSTS='127.0.0.1,localhost',
        DESKTOP_RESOURCES=str(recursos())
    )
    sys.path.insert(0, str(recursos() / 'backend'))

    import django
    from django.conf import settings
    if settings.configured:
        settings.SECRET_KEY = clave
        settings.DATA_DIR = Path(destino)
        settings.DB_PATH = Path(base)
        settings.BACKUP_DIR = respaldos_dir
        settings.LOG_DIR = logs_dir
        settings.DATABASES['default']['NAME'] = Path(base)
        if modo == 'portable':
            settings.DATABASES['default']['ENGINE'] = 'desktop.sqlcipher_backend'
            settings.DATABASES['default']['OPTIONS'] = {
                'timeout': 5, 'transaction_mode': 'IMMEDIATE',
                'init_command': 'PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;',
                'cipher_key': portable_db_key,
            }
        if hasattr(settings, 'LOGGING') and 'handlers' in settings.LOGGING:
            if 'archivo' in settings.LOGGING['handlers']:
                settings.LOGGING['handlers']['archivo']['filename'] = logs_dir / 'sistema.log'

    django.setup()
    from django.core.management import call_command
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    if nueva:
        call_command('migrate', interactive=False, verbosity=0)
        call_command('cargar_datos_iniciales', verbosity=0)
    else:
        # Una consulta de esquema no autoriza a ejecutar migraciones directas.
        ejecutor = MigrationExecutor(connection)
        if ejecutor.migration_plan(ejecutor.loader.graph.leaf_nodes()) and not solo_respaldo:
            raise ValueError('Hay migraciones pendientes. Se requiere actualización autorizada sobre copia; no se migró esta base.')

    return destino


def recuperar_inicializacion_incompleta(ruta, forzar=False, modo=None, sid_operador=None):
    """Permite recuperar de forma segura una inicialización que fue interrumpida antes de crear datos.

    Condiciones:
    - Solo procede si db.sqlite3 está vacía (0 bytes) o ausente, con .env existente válido.
    - Si db.sqlite3 contiene tablas o datos, rechaza cualquier sobreescritura.
    - En modo instalado, antes de leer archivos o de crear/escribir cualquier
      ruta verifica, en este orden:
        1. identidad real del token del proceso;
        2. existencia y tipo de la carpeta de datos;
        3. ausencia de enlaces, junctions y reparse points en toda la cadena;
        4. ACL del directorio de datos;
        5. coincidencia con el operador registrado, cuando operador.json exista;
        6. que operador.json, .env y db.sqlite3 no sean enlaces, reparse points
           ni enlaces físicos.
      Las comprobaciones 2-5 se delegan en verificar_directorio_seguro().
    """
    destino = _validar_ruta(ruta, modo=modo)
    base, entorno = destino / 'db.sqlite3', destino / '.env'

    # Determinar si la ruta es instalada para aplicar controles de identidad
    if modo == 'temporal':
        es_instalado_recuperacion = False
    elif modo == 'instalado':
        es_instalado_recuperacion = True
    else:
        try:
            validar_temporal(destino)
            es_instalado_recuperacion = False
        except ValueError:
            es_instalado_recuperacion = True

    # FASE 1: verificar identidad real del operador en modo instalado antes de continuar.
    # La recuperación no tiene controles más débiles que el arranque normal.
    if es_instalado_recuperacion:
        # 1. Identidad real del token. El argumento sid_operador es solo una
        # pista; obtener_y_verificar_sid_operador devuelve el SID del token.
        sid_efectivo_recuperacion = obtener_y_verificar_sid_operador(parametro_sid=sid_operador)

        # 2-5. Existencia y tipo de carpeta, ausencia de reparse points en la
        # cadena completa, ACL y operador registrado (si operador.json existe).
        # Se ejecuta antes de leer .env o de crear/escribir db.sqlite3, logs o
        # respaldos, y no relaja ninguna validación del arranque normal.
        _verificar_archivo_instalacion(destino / 'operador.json')
        verificar_directorio_seguro(destino, sid_esperado=sid_efectivo_recuperacion)

        # Verificación explícita adicional del operador registrado.
        from .seguridad import leer_registro_operador
        registro_existente = leer_registro_operador(destino)
        if registro_existente:
            validar_operador(destino, sid_actual=None)

        # 6. Los archivos de instalación tampoco pueden ser enlaces ni
        # reparse points antes de leerlos o de crear la base.
        _verificar_archivo_instalacion(entorno)
        _verificar_archivo_instalacion(base)

    logs_dir = destino / 'logs'
    respaldos_dir = destino / 'respaldos'
    pin_recuperacion = None
    try:
        if es_instalado_recuperacion:
            # FASE 1: fijar el directorio antes de leer .env o tocar la base.
            pin_recuperacion = fijar_directorio(destino)
            if not pin_recuperacion.existe('.env'):
                raise ValueError(
                    'No se puede recuperar automáticamente sin un archivo .env previo. '
                    'Restaure desde respaldo.')
            with pin_recuperacion.abrir_lectura('.env') as archivo_env:
                contenido_env = archivo_env.read()
        else:
            if not entorno.is_file():
                raise ValueError(
                    'No se puede recuperar automáticamente sin un archivo .env previo. '
                    'Restaure desde respaldo.')
            contenido_env = entorno.read_bytes()

        import io
        from dotenv import dotenv_values
        try:
            valores = dotenv_values(stream=io.StringIO(contenido_env.decode('utf-8')))
        except UnicodeDecodeError as exc:
            raise ValueError(f'El archivo .env está dañado: {exc}') from exc
        if not valores.get('SECRET_KEY') or len(valores.get('SECRET_KEY', '')) < 50:
            raise ValueError(
                'El archivo .env está dañado. Restaure la clave previa para no invalidar contraseñas.')

        if es_instalado_recuperacion:
            if pin_recuperacion.existe('db.sqlite3'):
                # El pin de datos impide renombrar/sustituir la base mientras
                # SQLite la abre por nombre (limitación conocida de sqlite3).
                with pin_recuperacion.pin_lectura('db.sqlite3') as (handle_db, _):
                    if tamano_handle(handle_db) > 0:
                        try:
                            con = sqlite3.connect(
                                base.resolve().as_uri() + '?mode=ro', uri=True)
                            tablas = con.execute(
                                "SELECT count(*) FROM sqlite_master WHERE type='table'"
                            ).fetchone()[0]
                            con.close()
                            if tablas > 0:
                                raise ValueError(
                                    f'La base contiene {tablas} tablas. No se puede reinicializar; '
                                    'los datos están protegidos.')
                        except sqlite3.Error as err:
                            raise ValueError(f'Error al verificar la base de datos: {err}')
        elif base.is_file() and base.stat().st_size > 0:
            try:
                con = sqlite3.connect(base.resolve().as_uri() + '?mode=ro', uri=True)
                tablas = con.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
                con.close()
                if tablas > 0:
                    raise ValueError(
                        f'La base contiene {tablas} tablas. No se puede reinicializar; '
                        'los datos están protegidos.')
            except sqlite3.Error as err:
                raise ValueError(f'Error al verificar la base de datos: {err}')

        if not forzar:
            raise ValueError('Recuperación requiere confirmación explícita (forzar=True).')

        if es_instalado_recuperacion:
            if not pin_recuperacion.existe('db.sqlite3'):
                handle_base = pin_recuperacion.crear_exclusivo('db.sqlite3')
                cerrar_handle(handle_base)
            for nombre_auxiliar in ('logs', 'respaldos'):
                hijo = pin_recuperacion.abrir_subdirectorio(
                    nombre_auxiliar, crear=True,
                    sid_operador=sid_efectivo_recuperacion)
                hijo.cerrar()
            _verificar_directorio_auxiliar(logs_dir)
            _verificar_directorio_auxiliar(respaldos_dir)
        else:
            if not base.is_file():
                with base.open('xb'):
                    pass
            logs_dir.mkdir(parents=True, exist_ok=True)
            respaldos_dir.mkdir(parents=True, exist_ok=True)
            _verificar_directorio_auxiliar(logs_dir)
            _verificar_directorio_auxiliar(respaldos_dir)
    finally:
        if pin_recuperacion is not None:
            pin_recuperacion.cerrar()

    # Inicializar Django con la configuración existente y correr migraciones pendientes sobre la base vacía
    clave = valores.get('SECRET_KEY')
    os.environ.update(
        ENV_FILE=str(entorno),
        SECRET_KEY=clave,
        DATA_DIR=str(destino),
        DB_PATH=str(base),
        BACKUP_DIR=str(respaldos_dir),
        LOG_DIR=str(logs_dir),
        DJANGO_SETTINGS_MODULE='config.settings.escritorio',
        DEBUG='False',
        ALLOWED_HOSTS='127.0.0.1,localhost',
        DESKTOP_RESOURCES=str(recursos())
    )
    sys.path.insert(0, str(recursos() / 'backend'))
    import django
    from django.conf import settings
    if settings.configured:
        settings.DATA_DIR = Path(destino)
        settings.DB_PATH = Path(base)
        settings.BACKUP_DIR = respaldos_dir
        settings.LOG_DIR = logs_dir
        settings.DATABASES['default']['NAME'] = Path(base)
        if hasattr(settings, 'LOGGING') and 'handlers' in settings.LOGGING:
            if 'archivo' in settings.LOGGING['handlers']:
                settings.LOGGING['handlers']['archivo']['filename'] = logs_dir / 'sistema.log'

    django.setup()
    from django.core.management import call_command
    call_command('migrate', interactive=False, verbosity=0)
    call_command('cargar_datos_iniciales', verbosity=0)
    return destino
