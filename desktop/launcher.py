"""Launcher del sistema: soporta modo temporal (Bloque A) y modo instalado persistente (Bloque B3)."""
import argparse
from pathlib import Path
import sys
import threading
import logging
import getpass

MENSAJE_CUENTA_NO_AUTORIZADA = ('Esta cuenta de Windows no está autorizada para usar el sistema. '
                               'Inicia sesión con la cuenta con la que se instaló.')


def _mensaje_inicio(error):
    if isinstance(error, PermissionError):
        return MENSAJE_CUENTA_NO_AUTORIZADA
    return f'No se pudo iniciar el sistema: {error}'


_ARRANQUE_PORTABLE_ACADEMICO_POR_DEFECTO = False


def _seleccionar_portable_academico_por_defecto(args, raiz_ejecutable, *, frozen):
    """Select portable on double-click only when the academic marker exists.

    Explicit mode arguments keep their current behavior. The academic package
    identity is fully checked by paquete_academico.activar before startup.
    """
    if not frozen or any((args.portatil, args.datos_portatiles,
                          args.datos_temporales, args.datos_instalados,
                          args.instalado)):
        return False
    if not (Path(raiz_ejecutable) / 'NO_FIRMADO_NO_RELEASE.json').is_file():
        return False
    args.portatil = True
    return True


def _esperar_cierre_consola():
    try:
        input('Pulsa ENTER para cerrar esta ventana.')
    except (EOFError, OSError):
        pass


def _registrar_permiso_bloqueo(error, ruta):
    """Registra el fallo previo a configurar Django sin emitirlo a consola.

    Solo crea el directorio de logs si ya existe (no lo crea en modo instalado
    antes de que se hayan completado las verificaciones de seguridad).
    """
    from .acceso_seguro import HandlerRotativoSeguro

    logs_dir = Path(ruta) / 'logs'
    # No crear directorios en ProgramData antes de completar las validaciones.
    # Diferenciar FileNotFoundError (carpeta aún no creada) de otros errores de acceso.
    try:
        st_logs = logs_dir.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise PermissionError(
            f'No se puede acceder al directorio de logs: {logs_dir}. '
            f'Detalle: {exc}'
        ) from exc

    import stat as stat_module
    if (
        getattr(st_logs, 'st_reparse_tag', 0) != 0
        or (getattr(st_logs, 'st_file_attributes', 0) & 0x0400) != 0
        or logs_dir.is_symlink()
        or (hasattr(logs_dir, 'is_junction') and logs_dir.is_junction())
    ):
        raise ValueError(
            f'El directorio de logs es un enlace simbólico o reparse point: {logs_dir}.'
        )
    if not stat_module.S_ISDIR(st_logs.st_mode):
        raise ValueError(
            f'La ruta de logs existe pero no es un directorio: {logs_dir}.'
        )
    logger = logging.getLogger('desktop.launcher.bloqueo')
    logger.propagate = False
    logger.setLevel(logging.ERROR)
    handler = HandlerRotativoSeguro(logs_dir / 'sistema.log', maxBytes=1_000_000,
                                    backupCount=4, encoding='utf-8')
    handler.setFormatter(logging.Formatter(
        '{asctime} [{levelname}] {name}: {message}', style='{'))
    logger.addHandler(handler)
    try:
        logger.exception('No se pudo abrir el archivo de bloqueo de instancia',
                         exc_info=(type(error), error, error.__traceback__))
    finally:
        logger.removeHandler(handler)
        handler.close()

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _verificar_ruta_datos_instalados(ruta):
    """Verifica que la ruta de datos instalada sea una carpeta real, accesible y sin redirecciones.

    Inspecciona los componentes relevantes de la ruta de arriba hacia abajo con lstat()
    antes de cualquier resolución, sin sustituir nunca un lstat() fallido por stat().

    Diferencia explícitamente cuatro condiciones, cumpliendo las reglas T1:

    1. Reparse point (symlink, junction o FILE_ATTRIBUTE_REPARSE_POINT) en la ruta
       o en sus componentes padres: rechazado con ValueError.
    2. Ruta existente pero es un archivo (no directorio): rechazado con ValueError.
    3. Ruta o componente inexistente (FileNotFoundError): rechazado con PermissionError.
    4. Error de acceso en lstat() (OSError distinto de FileNotFoundError): rechazado
       con PermissionError para no enmascarar fallos de permisos.
    """
    import stat as stat_module

    ruta_original = Path(ruta)
    componentes = [
        parte for parte in reversed((ruta_original, *ruta_original.parents))
        if parte != parte.parent
    ]
    if not componentes:
        componentes = [ruta_original]

    st_final = None
    for parte in componentes:
        try:
            lst = parte.lstat()
        except FileNotFoundError as exc:
            raise PermissionError(
                f'La carpeta de datos instalada no existe: {ruta_original}. '
                'El instalador debe haber preparado esta carpeta previamente. '
                'Reinstala la aplicación o contacta al administrador del sistema.'
            ) from exc
        except OSError as exc:
            raise PermissionError(
                f'No se puede acceder a la carpeta de datos instalada ({parte}): '
                f'Verifica que esta cuenta tiene permisos de acceso. '
                f'Detalle: {exc}'
            ) from exc

        es_reparse = (
            getattr(lst, 'st_reparse_tag', 0) != 0
            or (getattr(lst, 'st_file_attributes', 0) & 0x0400) != 0
            or parte.is_symlink()
            or (hasattr(parte, 'is_junction') and parte.is_junction())
        )
        if es_reparse:
            raise ValueError(
                f'La ruta de datos instalada contiene un enlace simbólico, junction o reparse point: {parte}. '
                'No se permiten redirecciones en la ruta de datos.'
            )
        if not stat_module.S_ISDIR(lst.st_mode):
            raise ValueError(
                f'La ruta de datos instalada existe pero no es un directorio: {parte}. '
                'La instalación puede estar corrupta.'
            )
        st_final = lst

    if st_final is None:
        raise PermissionError(f'No se pudo inspeccionar la ruta de datos instalada: {ruta_original}.')


def _crear_respaldo_automatico(settings):
    from apps.core.respaldos import crear_copia
    resultado = crear_copia(settings.DB_PATH, settings.BACKUP_DIR, settings.BACKUP_CONSERVAR,
        qr=settings.DATA_DIR / 'qr_bancario.png',
        directorio_externo=getattr(settings, 'BACKUP_DIR_EXTERNO', None))
    try:
        from apps.core.services import _guardar_advertencia_externa
        _guardar_advertencia_externa(resultado['advertencia'])
    except Exception:
        logging.getLogger(__name__).exception('No se pudo registrar el estado del destino externo')
    return resultado


def _respaldo_vencido(settings, horas=24, *, ahora=None):
    from apps.core.respaldos import listar_copias
    from datetime import datetime, timezone
    import logging
    try:
        ultimo = next((fila['fecha'] for fila in listar_copias(settings.BACKUP_DIR) if fila['verificado']), None)
        if not ultimo:
            return True
        ahora = ahora or datetime.now(timezone.utc)
        return (ahora - datetime.fromisoformat(ultimo)).total_seconds() > horas * 60 * 60
    except Exception:
        logging.getLogger(__name__).exception('No se pudo comprobar la antigüedad del último respaldo')
        return True


def _respaldo_cierre_vencido(settings, *, ahora=None):
    return _respaldo_vencido(settings, settings.BACKUP_HORAS_MIN_CIERRE, ahora=ahora)


def main():
    global _ARRANQUE_PORTABLE_ACADEMICO_POR_DEFECTO
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--datos-temporales', help='Ruta absoluta dentro de TEMP para modo experimental/pruebas.')
    parser.add_argument('--portatil', action='store_true', help='Ejecuta el perfil portable Windows junto al ejecutable.')
    parser.add_argument('--datos-portatiles', help='Ruta absoluta del perfil portable (pruebas/traslado).')
    parser.add_argument('--datos-instalados', help='Ruta absoluta en ProgramData para modo instalado persistente.')
    parser.add_argument('--instalado', action='store_true', help='Ejecuta en modo instalado permanente (usa ProgramData).')
    parser.add_argument('--inicializar', action='store_true', help='Autoriza crear una instalación nueva.')
    parser.add_argument('--respaldo', action='store_true', help='Crea copia de seguridad y finaliza sin abrir interfaz.')
    parser.add_argument('--restaurar', metavar='RUTA_DEL_RESPALDO', help='Restaura una copia verificada (solo instalación cerrada).')
    parser.add_argument('--navegador', action='store_true', help='Usa navegador predeterminado en lugar de WebView2.')
    parser.add_argument('--puerto', type=int, default=8000, help='Puerto local HTTP preferido.')
    parser.add_argument('--diagnostico', action='store_true', help='Prueba HTTP y cierre sin abrir interfaz.')
    parser.add_argument('--operador-sid', help='SID específico del operador para validación de acceso.')
    args = parser.parse_args()

    congelado = getattr(sys, 'frozen', False)
    raiz_ejecutable = Path(sys.executable).resolve().parent if congelado else None
    _ARRANQUE_PORTABLE_ACADEMICO_POR_DEFECTO = _seleccionar_portable_academico_por_defecto(
        args, raiz_ejecutable, frozen=congelado)

    from desktop.rutas import validar_temporal, validar_datos_instalados, validar_datos_portables, recursos
    from desktop.bloqueo_instancia import bloqueo_instancia
    modo = None
    ruta = None
    portable_package_pin = None
    raiz_portable = None

    if args.portatil or args.datos_portatiles:
        modo = 'portable'
        raiz_portable = Path(sys.executable).resolve().parent if getattr(sys, 'frozen', False) else None
        ruta_portable = args.datos_portatiles or (raiz_portable / 'datos' if raiz_portable else None)
        if ruta_portable is None:
            parser.error('En desarrollo, --portatil requiere --datos-portatiles con una ruta temporal de prueba.')
        ruta = validar_datos_portables(ruta_portable, raiz_aplicacion=raiz_portable)
    elif args.datos_temporales:
        modo = 'temporal'
        ruta = validar_temporal(args.datos_temporales)
    elif args.datos_instalados or args.instalado or getattr(sys, 'frozen', False):
        modo = 'instalado'
        ruta = validar_datos_instalados(args.datos_instalados)
    else:
        parser.error('Indica --portatil, --datos-temporales (pruebas) o --instalado.')

    if args.restaurar and (modo not in ('instalado', 'portable') or args.respaldo or args.inicializar):
        parser.error('--restaurar requiere --instalado o --portatil y no se combina con --respaldo ni --inicializar.')

    if modo == 'instalado':
        from desktop.release_gate import require_frozen_production
        require_frozen_production(Path(sys.executable).resolve().parent)
    elif modo == 'portable' and getattr(sys, 'frozen', False):
        # A frozen academic portable is explicitly unsigned and cannot enter
        # installed mode. Its package identity is integrity-checked separately;
        # it is never represented as a production authorization.
        from desktop.paquete_academico import activar
        activar(Path(sys.executable).resolve().parent)

    if modo == 'portable':
        from desktop import portable
        from desktop.acceso_seguro import fijar_directorio_portable
        portable.activar_modo(ruta)
        if raiz_portable is not None:
            portable_package_pin = fijar_directorio_portable(raiz_portable)
        if not ruta.exists():
            if not ruta.parent.is_dir():
                parser.error('La carpeta contenedora del perfil portable debe existir.')
            if portable_package_pin is not None:
                pin = portable_package_pin
                child = pin.abrir_subdirectorio(ruta.name, crear=True)
                child.cerrar()
            else:
                with fijar_directorio_portable(ruta.parent) as pin:
                    child = pin.abrir_subdirectorio(ruta.name, crear=True)
                    child.cerrar()

    # En modo temporal la carpeta puede no existir aún; configurar() la crea
    # después de superar las validaciones de ruta e integridad.
    # En modo instalado la carpeta DEBE haber sido creada por el instalador;
    # la aplicación no la crea por iniciativa propia.
    if modo not in ('instalado', 'portable'):
        ruta.mkdir(parents=True, exist_ok=True)
    elif modo == 'instalado':
        _verificar_ruta_datos_instalados(ruta)
    sys.path.insert(0, str(recursos() / 'backend'))

    from desktop.inicializacion import configurar
    from django.db import connections
    servidor = None
    respaldo_inicio = None
    inicio_normal = False
    portable_db_key = None
    portable_lock = None
    from contextlib import nullcontext

    try:
        if modo == 'portable':
            bloqueo_portable = bloqueo_instancia(ruta)
            bloqueo_portable.__enter__()
            portable_lock = bloqueo_portable
            from desktop import portable
            existe_perfil = False
            with __import__('desktop.acceso_seguro', fromlist=['fijar_directorio']).fijar_directorio(ruta) as pin:
                existe_perfil = pin.existe('operador.json')
            if not existe_perfil:
                if any((ruta / nombre).exists() for nombre in ('db.sqlite3', '.env')):
                    raise RuntimeError('Perfil portable incompleto; no se sobrescribieron sus archivos.')
                password = getpass.getpass('Crea la contraseña portable (mínimo 12 caracteres): ')
                confirm = getpass.getpass('Repite la contraseña: ')
                if password != confirm:
                    raise RuntimeError('Las contraseñas no coinciden.')
                portable_db_key, recovery_key = portable.inicializar(ruta, password)
                print('CLAVE DE RECUPERACIÓN B2 (se muestra una sola vez; guárdala fuera de esta carpeta):', flush=True)
                print(recovery_key, flush=True)
            else:
                choice = input('Pulsa R para recuperar o ENTER para autenticar: ').strip()
                if choice.casefold() == 'r':
                    recovery_key = getpass.getpass('Clave de recuperación B2: ')
                    password = getpass.getpass('Nueva contraseña (mínimo 12 caracteres): ')
                    confirm = getpass.getpass('Repite la nueva contraseña: ')
                    if password != confirm:
                        raise RuntimeError('Las contraseñas no coinciden.')
                    portable_db_key = portable.recuperar(ruta, recovery_key, password)
                else:
                    password = getpass.getpass('Contraseña portable: ')
                    portable_db_key = portable.autenticar(ruta, password)

        if args.restaurar:
            from desktop.restauracion import restaurar_con_bloqueo
            resultado = restaurar_con_bloqueo(args.restaurar, ruta, preparar=lambda: configurar(
                ruta, solo_respaldo=True, modo=modo, sid_operador=args.operador_sid,
                portable_db_key=portable_db_key, mantener_guardia=False),
                bloqueo_ya_adquirido=(modo == 'portable'))
            print('Restauración completada. Base reemplazada; respaldo de seguridad:', resultado['respaldo_seguridad'])
            return 0

        # El bloqueo de instancia cubre el servidor HTTP: mantenimiento y el
        # instalador pueden detectar una instancia activa mediante este cerrojo.
        with (nullcontext() if portable_lock is not None else bloqueo_instancia(ruta)):
            if not args.respaldo and not args.restaurar:
                print('No cierres esta ventana mientras uses el sistema. Para salir, cierra la ventana del programa.', flush=True)
            configurar(
                ruta,
                # El acceso directo instalado no lleva argumentos. Autorizar la
                # creacion inicial solo en el paquete congelado evita exigir
                # --inicializar al operador; la configuracion() rechaza una
                # instalacion incompleta o con archivos existentes parciales.
                solo_respaldo=args.respaldo or bool(args.restaurar),
                modo=modo,
                sid_operador=args.operador_sid,
                portable_db_key=portable_db_key,
                autorizar_nueva=(args.inicializar or (getattr(sys, 'frozen', False) and modo == 'instalado')
                    or modo == 'portable') and not args.respaldo
            )
            if args.respaldo:
                from django.conf import settings
                resultado = _crear_respaldo_automatico(settings)
                print('Respaldo verificado:', resultado['archivo'], resultado['sha256'])
                return 0

            from apps.core.primer_uso import habilitar
            from apps.core.frontend import recursos_faltantes
            from django.conf import settings

            if not getattr(sys, 'frozen', False):
                # En desarrollo nunca se escribe backend/staticfiles: se recolecta
                # en la carpeta de esta instalación.
                settings.STATIC_ROOT = ruta / 'staticfiles'
                from django.core.management import call_command
                call_command('collectstatic', interactive=False, verbosity=0)

            faltantes = recursos_faltantes(settings.STATIC_ROOT)
            if faltantes:
                raise RuntimeError(
                    'Faltan recursos estáticos obligatorios en el paquete: '
                    + ', '.join(faltantes)
                )

            token = habilitar()
            from django.core.wsgi import get_wsgi_application
            from desktop.servidor import Servidor

            servidor = Servidor(get_wsgi_application(), args.puerto)
            servidor.iniciar()
            inicio_normal = True
            if _respaldo_vencido(settings):
                def respaldo_en_segundo_plano():
                    try:
                        resultado = _crear_respaldo_automatico(settings)
                        logging.getLogger(__name__).info('Respaldo automático de inicio completado: %s', resultado['archivo'])
                        if resultado['advertencia']:
                            logging.getLogger(__name__).warning('%s', resultado['advertencia'])
                    except Exception:
                        logging.getLogger(__name__).exception('Falló el respaldo automático de inicio')
                respaldo_inicio = threading.Thread(target=respaldo_en_segundo_plano,
                    name='respaldo-inicio', daemon=True)
                respaldo_inicio.start()

            if args.diagnostico:
                from urllib.request import urlopen
                from apps.core.frontend import RECURSOS_FRONTEND
                for recurso in RECURSOS_FRONTEND:
                    with urlopen(servidor.url + '/static/' + recurso, timeout=10) as respuesta:
                        if respuesta.status != 200:
                            raise RuntimeError('Falta un recurso local.')
                servidor.cerrar()
                servidor = None
                print('Diagnóstico HTTP y cierre aprobados.')
                return 0

            url = servidor.url + ('/configuracion-inicial/' if token else '/')
            if token:
                print('Código local de un solo uso:', token, flush=True)

            if not args.navegador:
                try:
                    import webview
                    webview.settings['ALLOW_DOWNLOADS'] = True
                    webview.create_window('Sistema de inventarios', url)
                    webview.start(gui='edgechromium', private_mode=True)
                    servidor.cerrar()
                    servidor = None
                    return 0
                except Exception:
                    print('WebView2 no está disponible o no pudo abrirse. Se abrirá el navegador predeterminado.')

            import webbrowser
            webbrowser.open(url)
            input('Servidor local activo. Pulsa ENTER aquí para cerrarlo: ')
            servidor.cerrar()
            servidor = None
            return 0
    except Exception as error:
        from desktop.bloqueo_instancia import ErrorPermisoBloqueo
        if isinstance(error, ErrorPermisoBloqueo):
            try:
                _registrar_permiso_bloqueo(error, ruta)
            except Exception:
                # No exponer detalles técnicos; conservar el aviso amigable.
                pass
            print(MENSAJE_CUENTA_NO_AUTORIZADA, file=sys.stderr)
            if _ARRANQUE_PORTABLE_ACADEMICO_POR_DEFECTO:
                _esperar_cierre_consola()
            return 1
        logging.getLogger(__name__).exception('Fallo técnico durante el arranque')
        if args.restaurar:
            print(str(error), file=sys.stderr)
        elif isinstance(error, PermissionError):
            print(MENSAJE_CUENTA_NO_AUTORIZADA, file=sys.stderr)
        else:
            print(_mensaje_inicio(error), file=sys.stderr)
        if _ARRANQUE_PORTABLE_ACADEMICO_POR_DEFECTO:
            _esperar_cierre_consola()
        return 1
    finally:
        if servidor:
            servidor.cerrar()
        from django.conf import settings
        if settings.configured:
            connections.close_all()
            if inicio_normal:
                try:
                    if respaldo_inicio and respaldo_inicio.is_alive():
                        respaldo_inicio.join()
                    if _respaldo_cierre_vencido(settings):
                        resultado = _crear_respaldo_automatico(settings)
                        logging.getLogger(__name__).info('Respaldo automático de cierre completado: %s', resultado['archivo'])
                        if resultado['advertencia']:
                            logging.getLogger(__name__).warning('%s', resultado['advertencia'])
                except Exception:
                    logging.getLogger(__name__).exception('Falló el respaldo automático de cierre')
        if modo == 'portable':
            from desktop import portable
            portable.liberar_fijacion_base_datos()
            portable.desactivar_modo()
        if portable_lock is not None:
            portable_lock.__exit__(None, None, None)
        if portable_package_pin is not None:
            portable_package_pin.cerrar()
        logging.shutdown()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as error:
        if _ARRANQUE_PORTABLE_ACADEMICO_POR_DEFECTO:
            print(_mensaje_inicio(error), file=sys.stderr)
            _esperar_cierre_consola()
            sys.exit(1)
        raise
