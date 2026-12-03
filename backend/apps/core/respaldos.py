"""Motor de respaldos SQLite. No importa Django ni modifica la base fuente.

El llamador web autoriza al actor. La consola es una herramienta del operador
local. El bloqueo de archivo coordina procesos, incluso creación y retención.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import base64
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
import tempfile
from uuid import uuid4

logger = logging.getLogger(__name__)
_CONTEXTO_PUBLICACION = ContextVar('t1c5_publicacion', default=None)
PATRON = re.compile(r'^respaldo_\d{8}_\d{6}_[0-9a-f]{32}\.sqlite3$')
PATRON_PARTE = re.compile(r'^(respaldo_\d{8}_\d{6}_[0-9a-f]{32}\.sqlite3)\.partial(?:-(?:wal|shm))?$')
TABLAS = {'django_migrations', 'usuarios_usuario', 'usuarios_rol', 'usuarios_permiso',
          'catalogo_producto', 'inventario_lote', 'ventas_venta', 'compras_compra', 'caja_caja', 'auditoria_logauditoria'}


def _errores_sqlite():
    try:
        import sqlcipher3
        return (sqlite3.Error, sqlcipher3.Error)
    except ImportError:
        return (sqlite3.Error,)


def _portable_state():
    from desktop import portable
    if not portable.modo_portable_activo():
        return None
    return portable.llave_base_datos()


class ErrorRespaldo(Exception):
    """Error operativo que puede mostrarse sin revelar datos ni credenciales."""


class _Verificacion(dict):
    """Resultado público de verificación con identidad disponible internamente."""

    def __init__(self, *args, identidad, **kwargs):
        super().__init__(*args, **kwargs)
        self.identidad = identidad


def _acceso():
    """Importa el módulo de handles de forma diferida (web y escritorio)."""
    from desktop import acceso_seguro
    return acceso_seguro


def _fijar(directorio):
    """Fija un directorio por handle; en Windows impide sustituirlo mientras dure."""
    return _acceso().fijar_directorio(Path(directorio))


def _borrar_auxiliares(ruta):
    """Limpia solo auxiliares cuya identidad fue registrada por la operación."""
    logger.warning('Se omitió la limpieza de auxiliares sin identidad registrada para %s', Path(ruta).name)


def _borrar_auxiliares_con_identidad(ruta, identidades):
    ruta = Path(ruta)
    try:
        with _fijar(ruta.parent) as pin:
            for nombre in (ruta.name + '-wal', ruta.name + '-shm',
                           ruta.name + '.partial-wal', ruta.name + '.partial-shm'):
                try:
                    identidad = identidades.get(nombre)
                    if identidad is None:
                        continue
                    pin.eliminar(nombre, identidad_esperada=identidad)
                except FileNotFoundError:
                    pass
    except (OSError, ErrorRespaldo, RuntimeError):
        logger.warning('No se pudieron retirar auxiliares de %s', ruta.name)


def _limpiar_huerfanos(directorio, pin=None):
    directorio = Path(directorio)
    if pin is None:
        with _fijar(directorio) as pin:
            return _limpiar_huerfanos(directorio, pin=pin)
    for nombre in pin.listar():
        base = None
        if PATRON.fullmatch(nombre):
            base = nombre
        else:
            for sufijo in ('-wal', '-shm'):
                if nombre.endswith(sufijo) and PATRON.fullmatch(nombre[:-len(sufijo)]):
                    base = nombre[:-len(sufijo)]
                    break
            if base is None:
                coincidencia = PATRON_PARTE.fullmatch(nombre)
                if coincidencia:
                    base = coincidencia.group(1)
        if base is not None and not pin.existe(base):
            try:
                with pin.pin_lectura(nombre) as (_, identidad):
                    pass
                pin.eliminar(nombre, identidad_esperada=identidad)
            except FileNotFoundError:
                pass


def _validar_qr(datos):
    from PIL import Image
    try:
        if len(datos) > 32 * 1024 * 1024:
            raise ValueError()
        with Image.open(BytesIO(datos)) as imagen:
            if (imagen.format != 'PNG' or not all(128 <= n <= 4096 for n in imagen.size)
                    or imagen.width * imagen.height > 8_000_000):
                raise ValueError()
            imagen.verify()
    except Exception:
        raise ErrorRespaldo('La imagen QR del respaldo no es válida.') from None
    return datos


def _qr_manifiesto(meta):
    qr = meta.get('qr')
    if qr is None:  # Compatibilidad con respaldos anteriores.
        return None
    try:
        datos = base64.b64decode(qr['contenido'], validate=True)
        if qr.get('cifrado') == 'AES-256-GCM':
            from desktop.portable import descifrar_archivo_sensible
            datos = descifrar_archivo_sensible(datos, purpose=b'backup-qr')
        if qr['tamano'] != len(datos) or qr['sha256'] != hashlib.sha256(datos).hexdigest():
            raise ValueError()
        return _validar_qr(datos)
    except (KeyError, TypeError, ValueError):
        raise ErrorRespaldo('La integridad del QR no coincide con el manifiesto.') from None


def hash_archivo(ruta):
    digest = hashlib.sha256()
    with Path(ruta).open('rb') as archivo:
        for bloque in iter(lambda: archivo.read(1024 * 1024), b''):
            digest.update(bloque)
    return digest.hexdigest()


def verificar_copia(ruta):
    """Verifica contenido SQLite sin ejecutar migraciones.

    Pasos:
      1. Fijar el directorio y abrir un handle que impide escrituras y borrados.
      2. Verificar integridad, FK y tablas con SQLite (abre por nombre).
      3. Calcular tamaño y hash desde el handle abierto.
    Lanza: ErrorRespaldo si no es una copia íntegra del sistema.

    Limitación documentada: SQLite (paso 2) abre el archivo por nombre
    internamente y no puede recibir un handle ya abierto. Durante la ventana
    entre que se pasa la ruta a sqlite3.connect y que SQLite abre el archivo,
    un atacante con suficientes privilegios podría intercalar un reemplazo.
    El handle permanece abierto durante SQLite y no comparte escritura ni
    borrado, de modo que la misma ruta no puede cambiar de objeto o contenido
    en Windows mientras se valida. Se rechazan sidecars que harían que SQLite
    validara una vista distinta de los bytes del archivo principal. La rama
    portátil no puede bloquear escritores concurrentes; por eso no se habilita
    en ejecutables congelados y solo se considera adecuada para desarrollo.
    """
    ruta = Path(ruta)
    try:
        with _fijar(ruta.parent) as pin:
            _rechazar_auxiliares_sqlite(pin, ruta.name)
            with pin.pin_lectura(ruta.name, permitir_escritura=False) as (handle, identidad_inicial):
                conexion = _conexion_sqlite(pin.ruta_de(ruta.name).as_uri() + '?mode=ro', uri=True)
                try:
                    if conexion.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                        raise ErrorRespaldo('La copia no superó la verificación de integridad.')
                    if conexion.execute('PRAGMA foreign_key_check').fetchone():
                        raise ErrorRespaldo('La copia contiene relaciones inconsistentes.')
                    tablas = {r[0] for r in conexion.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not TABLAS <= tablas:
                        raise ErrorRespaldo('La copia no contiene las tablas esenciales del sistema.')
                    migraciones = list(conexion.execute('SELECT app, name FROM django_migrations ORDER BY app, name'))
                finally:
                    conexion.close()
                _rechazar_auxiliares_sqlite(pin, ruta.name)
                with pin.pin_lectura(ruta.name, permitir_escritura=False) as (_, identidad_final):
                    pass
                if identidad_inicial != identidad_final:
                    raise ErrorRespaldo('La identidad del respaldo cambió durante la verificación.')
                with pin.abrir_lectura(ruta.name, permitir_escritura=False) as archivo:
                    if _acceso().identidad_handle(archivo.fileno()) != identidad_inicial:
                        raise ErrorRespaldo('La identidad del respaldo cambió antes de calcular el hash.')
                    tamano = os.fstat(archivo.fileno()).st_size
                    digest = hashlib.sha256()
                    for bloque in iter(lambda: archivo.read(1024 * 1024), b''):
                        digest.update(bloque)
                    sha256 = digest.hexdigest()
        return _Verificacion(
            tamano=tamano, sha256=sha256, migraciones=migraciones,
            identidad=identidad_inicial)
    except _errores_sqlite():
        logger.exception('Fallo al verificar copia SQLite')
        raise ErrorRespaldo('No se pudo leer o verificar la copia SQLite.') from None
    except ErrorRespaldo:
        raise
    except OSError:
        logger.exception('Fallo de E/S al verificar copia SQLite')
        raise ErrorRespaldo('No se pudo leer o verificar la copia SQLite.') from None
    except (RuntimeError, ValueError):
        raise ErrorRespaldo('El archivo SQLite no es seguro para verificar.') from None


def _conexion_sqlite(database, **kwargs):
    """Open SQLite or SQLCipher consistently with the active profile."""
    key = _portable_state()
    if key is None:
        return sqlite3.connect(database, **kwargs)
    import sqlcipher3
    conexion = sqlcipher3.connect(database, **kwargs)
    try:
        conexion.execute("PRAGMA key = \"x'%s'\"" % key.hex())
        conexion.execute('PRAGMA cipher_compatibility = 4')
        conexion.execute('SELECT count(*) FROM sqlite_master').fetchone()
        return conexion
    except Exception:
        conexion.close()
        raise


def _rechazar_auxiliares_sqlite(pin, nombre):
    """Rechaza sidecars, que forman otra vista distinta del hash del archivo."""
    for sufijo in ('-wal', '-shm', '-journal'):
        if pin.existe(nombre + sufijo):
            raise ErrorRespaldo('La copia SQLite tiene archivos auxiliares; no se validó.')


@contextmanager
def _bloqueo(directorio):
    """Bloquea entre procesos y fija el directorio por handle.

    El archivo de control se abre de forma relativa al directorio fijado y el
    handle del directorio se conserva durante toda la operación, de modo que ni
    el directorio ni el archivo de bloqueo pueden sustituirse por nombre.
    """
    directorio = Path(directorio)
    with _fijar(directorio) as pin:
        try:
            manejador = pin.abrir_escritura(
                '.respaldos.lock', crear=True, agregar=True, renombrable=False)
        except (OSError, RuntimeError) as exc:
            raise ErrorRespaldo('El archivo de control no es seguro.') from exc
        tomado = False
        try:
            if manejador.seek(0, 2) == 0:
                manejador.write(b'0')
                manejador.flush()
            manejador.seek(0)
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(manejador.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(manejador.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                tomado = True
            except OSError:
                raise ErrorRespaldo(
                    'Hay otra operación de respaldo en curso. Intenta nuevamente al finalizar.'
                ) from None
            yield pin
        finally:
            if tomado:
                manejador.seek(0)
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(manejador.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(manejador.fileno(), fcntl.LOCK_UN)
            manejador.close()


def _publicar(provisional, final):
    """Publica de forma exclusiva, relativa al directorio fijado en Windows.

    En Windows el renombrado se hace por handle (``NtSetInformationFile``), de
    modo que el directorio no puede sustituirse entre la comprobación y el
    movimiento. En POSIX se conserva ``link`` exclusivo.
    """
    provisional, final = Path(provisional), Path(final)
    contexto = _CONTEXTO_PUBLICACION.get()
    if contexto is not None and contexto[0] == provisional.parent:
        pin, identidad = contexto[1], contexto[2]
        pin.renombrar(provisional.name, final.name, reemplazar=False,
                      identidad_esperada=identidad)
        return
    # Compatibilidad para llamadores legacy: fija el padre y captura identidad
    # antes de publicar. Los flujos internos siempre suministran la identidad
    # capturada al crear su provisional mediante _publicar_con_identidad.
    with _fijar(provisional.parent) as pin:
        with pin.pin_lectura(provisional.name) as (_, identidad):
            pin.renombrar(provisional.name, final.name, reemplazar=False,
                          identidad_esperada=identidad)


@contextmanager
def _publicar_con_identidad(pin, nombre, identidad):
    token = _CONTEXTO_PUBLICACION.set((pin.ruta, pin, identidad))
    try:
        yield
    finally:
        _CONTEXTO_PUBLICACION.reset(token)


def _metadatos_seguro(pin, nombre):
    """Lee copia y manifiesto relativos al directorio fijado.

    La copia permanece abierta sin ``FILE_SHARE_DELETE`` mientras se calcula su
    hash, de modo que no puede sustituirse entre la lectura y la verificación.
    """
    if not PATRON.fullmatch(nombre):
        return None
    try:
        _rechazar_auxiliares_sqlite(pin, nombre)
        with pin.abrir_lectura(nombre, permitir_escritura=False) as archivo:
            identidad_archivo = _acceso().identidad_handle(archivo.fileno())
            tamano = os.fstat(archivo.fileno()).st_size
            digest = hashlib.sha256()
            for bloque in iter(lambda: archivo.read(1024 * 1024), b''):
                digest.update(bloque)
            sha256 = digest.hexdigest()
        nombre_meta = nombre[:-len('.sqlite3')] + '.json'
        with pin.abrir_lectura(nombre_meta, permitir_escritura=False) as manifiesto:
            identidad_manifiesto = _acceso().identidad_handle(manifiesto.fileno())
            if os.fstat(manifiesto.fileno()).st_size > 48 * 1024 * 1024:
                return None
            datos = json.load(manifiesto)
        if (not isinstance(datos, dict)
                or datos.get('motor') != 'inventarios-backup-v1'
                or datos.get('archivo') != nombre):
            return None
        if datos.get('tamano') != tamano or datos.get('sha256') != sha256:
            return None
        _qr_manifiesto(datos)
        fecha = datetime.fromisoformat(datos['fecha'])
        if fecha.tzinfo is None:
            return None
        datos['_identidad_archivo'] = identidad_archivo
        datos['_identidad_manifiesto'] = identidad_manifiesto
        return datos
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError, ErrorRespaldo):
        return None


def _metadatos(ruta):
    """Compatibilidad para consumidores que reciben una ruta de respaldo.

    La lectura sigue pasando por el directorio fijado y el validador de
    manifiestos; no se reintroduce la lectura directa por nombre.
    """
    ruta = Path(ruta)
    try:
        with _fijar(ruta.parent) as pin:
            return _metadatos_seguro(pin, ruta.name)
    except (FileNotFoundError, OSError, RuntimeError, ValueError):
        return None


def listar_copias(directorio):
    """Lista metadatos seguros; no adopta ni elimina archivos desconocidos.

    Pasos: 1. Fijar directorio por handle. 2. Comprobar manifiestos y hash
    por handle (el tamaño proviene del mismo handle que calcula el hash, no
    de una llamada posterior a stat por ruta). 3. Ordenar.
    Lanza: ErrorRespaldo si no se puede acceder al directorio.

    Nota de seguridad: no se llama a Path.exists() antes de fijar el directorio;
    la ausencia del directorio se detecta al intentar abrirlo como handle.
    """
    directorio = Path(directorio)
    try:
        with _fijar(directorio) as pin:
            filas = []
            for nombre in pin.listar():
                if not nombre.endswith('.sqlite3'):
                    continue
                # _metadatos_seguro abre el archivo por handle y devuelve tamano
                # y sha256 calculados desde ese mismo handle abierto; nunca usa
                # stat() por ruta como sustituto.
                datos = _metadatos_seguro(pin, nombre)
                if datos is None:
                    # Archivo sin manifiesto válido: incluir con tamaño desde handle.
                    try:
                        with pin.abrir_lectura(nombre) as fh:
                            tamano = os.fstat(fh.fileno()).st_size
                    except FileNotFoundError:
                        continue
                    filas.append(dict(nombre=nombre, tamano=tamano,
                        fecha=None, sha256=None, verificado=False))
                else:
                    filas.append(dict(nombre=nombre, tamano=datos['tamano'],
                        fecha=datos['fecha'],
                        sha256=datos['sha256'],
                        verificado=True))
            return sorted(filas, key=lambda r: (r['fecha'] or '', r['nombre']), reverse=True)
    except FileNotFoundError:
        # El directorio no existe aún: lista vacía no es un error.
        return []
    except (ValueError, RuntimeError):
        raise ErrorRespaldo('La carpeta de respaldos no es válida o no es segura.') from None
    except OSError:
        raise ErrorRespaldo('No se pudo consultar la carpeta de respaldos.') from None


def _retener(directorio, conservar, origen, *, ahora=None, pin=None):
    """Retiene hasta ocho copias recientes y cobertura diaria en UTC.

    `conservar` es el número de días naturales de cobertura total. Se incluyen
    primero todas las copias de las últimas 24 horas (máximo ocho); después,
    una copia por día anterior hasta alcanzar esa cobertura. La eliminación es
    relativa al directorio fijado y verifica la identidad del archivo.
    """
    directorio = Path(os.path.abspath(directorio))
    ahora = ahora or datetime.now(timezone.utc)
    if ahora.tzinfo is None:
        raise ErrorRespaldo('La fecha de retención debe incluir zona horaria.')
    if pin is None:
        with _fijar(directorio) as pin_nuevo:
            return _retener(directorio, conservar, origen, ahora=ahora, pin=pin_nuevo)
    origen_absoluto = Path(os.path.abspath(origen)) if origen is not None else None
    identidad_origen = None
    if origen_absoluto is not None:
        try:
            with _fijar(origen_absoluto.parent) as pin_origen:
                with pin_origen.pin_lectura(origen_absoluto.name) as (_, identidad_origen):
                    pass
        except FileNotFoundError:
            raise ErrorRespaldo('La base de origen no está disponible para proteger la retención.') from None
        except (OSError, RuntimeError, ValueError):
            raise ErrorRespaldo('No se pudo comprobar la identidad de la base de origen.') from None
    limite = ahora.astimezone(timezone.utc).timestamp() - 24 * 60 * 60
    candidatos = []
    for nombre in pin.listar():
        if not nombre.startswith('respaldo_') or not nombre.endswith('.sqlite3'):
            continue
        # Aceptar también `origen` si es el respaldo recién publicado en un
        # destino externo; nunca excluir la copia más nueva de la retención.
        datos = _metadatos_seguro(pin, nombre)
        if datos:
            try:
                verificacion = verificar_copia(pin.ruta_de(nombre))
            except ErrorRespaldo:
                continue
            if verificacion.identidad != datos['_identidad_archivo']:
                # Cambió entre lectura de manifiesto y validación SQLite.
                continue
            fecha = datetime.fromisoformat(datos['fecha']).astimezone(timezone.utc)
            identidad = datos['_identidad_archivo']
            identidad_meta = datos['_identidad_manifiesto']
            candidatos.append((fecha, nombre, identidad, identidad_meta))
    candidatos.sort(reverse=True)
    conservar_nombres = set()
    recientes = [fila for fila in candidatos if fila[0].timestamp() >= limite]
    conservar_nombres.update(fila[1] for fila in recientes[:8])
    dias = {fila[0].date() for fila in recientes[:8]}
    for fila in candidatos:
        fecha, nombre, _, _ = fila
        if fecha.timestamp() >= limite:
            continue
        dia = fecha.date()
        if dia not in dias and len(dias) < conservar:
            conservar_nombres.add(nombre)
            dias.add(dia)
    # Por ejemplo, con BACKUP_CONSERVAR=1 y más de ocho copias en la última
    # jornada, la copia globalmente más nueva debe sobrevivir siempre.
    if candidatos:
        conservar_nombres.add(candidatos[0][1])
    for _, nombre, identidad, identidad_meta in candidatos:
        if nombre in conservar_nombres:
            continue
        ruta_candidata = Path(os.path.abspath(pin.ruta_de(nombre)))
        if (origen_absoluto is not None and
                (os.path.normcase(str(ruta_candidata)) == os.path.normcase(str(origen_absoluto))
                 or identidad == identidad_origen)):
            continue
        # Solo archivos gestionados, verificados y dentro del directorio resuelto.
        try:
            pin.eliminar(nombre, identidad_esperada=identidad)
        except RuntimeError:
            raise ErrorRespaldo(
                'Se rechazó una ruta insegura durante la retención.') from None
        nombre_meta = nombre[:-len('.sqlite3')] + '.json'
        try:
            pin.eliminar(nombre_meta, identidad_esperada=identidad_meta)
        except FileNotFoundError:
            pass
        for sufijo in ('-wal', '-shm', '.partial-wal', '.partial-shm'):
            auxiliar = nombre + sufijo
            try:
                with pin.pin_lectura(auxiliar) as (_, identidad_aux):
                    pass
                pin.eliminar(auxiliar, identidad_esperada=identidad_aux)
            except FileNotFoundError:
                pass
        logger.info('Retención: eliminado respaldo gestionado %s', nombre)


def _es_modo_instalado(directorio):
    """Determina si la operación corresponde al modo instalado persistente."""
    from desktop.rutas import PROGRAM_DATA_DIR
    try:
        candidato = Path(os.path.abspath(os.path.normpath(str(directorio))))
        esperado = Path(os.path.abspath(os.path.normpath(str(PROGRAM_DATA_DIR))))
        en_program_data = candidato == esperado or candidato.is_relative_to(esperado)
        # Solo comparación léxica normalizada: resolver symlinks no es prueba
        # de pertenencia. La apertura posterior rechaza reparse points.
        en_program_data = os.path.normcase(str(candidato)) == os.path.normcase(str(esperado)) or \
            os.path.normcase(str(candidato)).startswith(os.path.normcase(str(esperado)) + os.sep)
    except (OSError, RuntimeError):
        return True
    if en_program_data:
        return True
    if os.environ.get('DJANGO_SETTINGS_MODULE') == 'config.settings.produccion':
        return True
    if getattr(sys, 'frozen', False):
        raiz_temp = Path(os.path.abspath(tempfile.gettempdir()))
        try:
            candidato = Path(os.path.abspath(directorio))
            en_temp = candidato == raiz_temp or candidato.is_relative_to(raiz_temp)
        except (OSError, RuntimeError):
            en_temp = False
        if not en_temp:
            return True
    return False


def _preparar_directorio_respaldos(directorio):
    """Verifica el directorio de respaldos; solo lo crea en modos temporales o desarrollo."""
    directorio = Path(directorio)
    if _es_modo_instalado(directorio):
        try:
            with _fijar(directorio):
                return
        except FileNotFoundError:
            raise ErrorRespaldo(
                'La carpeta de respaldos no existe en el modo instalado.'
            ) from None
        except PermissionError:
            raise ErrorRespaldo(
                'Sin permisos para acceder a la carpeta de respaldos.'
            ) from None
        except (OSError, RuntimeError, ValueError):
            raise ErrorRespaldo(
                'La carpeta de respaldos no es válida o no es segura.'
            ) from None
    try:
        # No seguir symlinks ni crear cadenas de padres por ruta. El padre
        # debe existir y quedar fijado antes de crear/verificar el destino.
        with _fijar(directorio.parent) as padre:
            try:
                with padre.abrir_subdirectorio(directorio.name, crear=True, exclusivo=True):
                    pass
            except FileExistsError:
                with padre.abrir_subdirectorio(directorio.name):
                    pass
    except PermissionError:
        raise ErrorRespaldo(
            'Sin permisos para crear o acceder a la carpeta de respaldos.'
        ) from None
    except FileNotFoundError:
        raise ErrorRespaldo('La carpeta padre de respaldos no existe.') from None
    except (OSError, RuntimeError, ValueError):
        raise ErrorRespaldo('La carpeta de respaldos no es válida o no es segura.') from None


def _copiar_externo(archivo, directorio, conservar, *, crear_destino=False):
    """Copia un respaldo verificado y su manifiesto a un segundo destino.

    El directorio externo debe existir previamente; no se crea automáticamente
    salvo que ``crear_destino=True`` sea indicado explícitamente por el llamador.
    El hash de los provisionales se calcula por handle y se verifica la identidad
    de los archivos publicados.
    """
    directorio = Path(directorio)
    nombre = Path(archivo['archivo']).name
    origen = Path(archivo['_directorio']) / nombre
    destino = directorio / nombre
    meta_nombre = nombre[:-len('.sqlite3')] + '.json'
    parcial_nombre = nombre + '.partial'
    meta_parcial_nombre = nombre + '.json.partial'
    try:
        if crear_destino:
            with _acceso().fijar_directorio(directorio, crear=True):
                pass
        # Fijar destino antes de operar; FileNotFoundError o PermissionError se propagan.
        with _fijar(origen.parent) as pin_origen, _bloqueo(directorio) as pin:
            _limpiar_huerfanos(directorio, pin=pin)
            if pin.existe(nombre) or pin.existe(meta_nombre):
                raise ErrorRespaldo('El respaldo ya existe en el destino externo.')
            provisionales = {}
            try:
                with pin_origen.abrir_lectura(nombre, permitir_escritura=False) as entrada, \
                        pin.abrir_escritura(parcial_nombre, exclusivo=True) as salida:
                    identidad_origen = _acceso().identidad_handle(entrada.fileno())
                    if identidad_origen != archivo.get('_identidad_archivo'):
                        raise ErrorRespaldo('La identidad del respaldo fuente cambió antes de copiarlo.')
                    provisionales[parcial_nombre] = _acceso().identidad_handle(salida.fileno())
                    shutil.copyfileobj(entrada, salida)
                    salida.flush()
                    os.fsync(salida.fileno())
                with pin_origen.abrir_lectura(meta_nombre, permitir_escritura=False) as entrada, \
                        pin.abrir_escritura(meta_parcial_nombre, exclusivo=True) as salida:
                    identidad_meta_origen = _acceso().identidad_handle(entrada.fileno())
                    if identidad_meta_origen != archivo.get('_identidad_manifiesto'):
                        raise ErrorRespaldo('La identidad del manifiesto fuente cambió antes de copiarlo.')
                    provisionales[meta_parcial_nombre] = _acceso().identidad_handle(salida.fileno())
                    shutil.copyfileobj(entrada, salida)
                    salida.flush()
                    os.fsync(salida.fileno())
                with pin.pin_lectura(parcial_nombre, permitir_escritura=False) as (_, identidad_prov):
                    pass
                with pin.pin_lectura(meta_parcial_nombre, permitir_escritura=False) as (_, identidad_meta_prov):
                    pass
                if identidad_prov != provisionales[parcial_nombre] or \
                        identidad_meta_prov != provisionales[meta_parcial_nombre]:
                    raise ErrorRespaldo('Cambió la identidad de un archivo provisional externo.')
                # Hash del provisional por handle, no por ruta.
                with pin.abrir_lectura(parcial_nombre, permitir_escritura=False) as fh:
                    digest = hashlib.sha256()
                    for bloque in iter(lambda: fh.read(1024 * 1024), b''):
                        digest.update(bloque)
                    if digest.hexdigest() != archivo['sha256']:
                        raise ErrorRespaldo('La copia externa no coincide con el respaldo verificado.')
                with _publicar_con_identidad(pin, parcial_nombre, identidad_prov):
                    _publicar(pin.ruta_de(parcial_nombre), destino)
                with _publicar_con_identidad(pin, meta_parcial_nombre, identidad_meta_prov):
                    _publicar(pin.ruta_de(meta_parcial_nombre), directorio / meta_nombre)
                with pin.pin_lectura(nombre) as (_, identidad_final):
                    if identidad_prov is not None and identidad_final != identidad_prov:
                        raise ErrorRespaldo('El respaldo externo cambió de identidad durante la publicación.')
                with pin.pin_lectura(meta_nombre) as (_, identidad_meta_final):
                    if identidad_meta_prov is not None and identidad_meta_final != identidad_meta_prov:
                        raise ErrorRespaldo('El manifiesto externo cambió de identidad durante la publicación.')
                meta_final = _metadatos_seguro(pin, nombre)
                if (meta_final is None
                        or meta_final['_identidad_archivo'] != identidad_prov
                        or meta_final['_identidad_manifiesto'] != identidad_meta_prov):
                    raise ErrorRespaldo('No se pudo verificar el respaldo en el destino externo.')
                validacion_final = verificar_copia(destino)
                if validacion_final.identidad != identidad_prov:
                    raise ErrorRespaldo('Cambió la identidad del respaldo externo al verificarlo.')
                _retener(directorio, conservar, destino, pin=pin)
            finally:
                for sobrante in (parcial_nombre, meta_parcial_nombre):
                    try:
                        if sobrante in provisionales:
                            pin.eliminar(sobrante, identidad_esperada=provisionales[sobrante])
                    except (OSError, RuntimeError):
                        logger.warning('No se pudo retirar un provisional externo')
        logger.info('Respaldo copiado al destino externo: %s', destino)
        return ''
    except FileNotFoundError:
        logger.exception('No se pudo copiar el respaldo al destino externo')
        return 'No se pudo copiar el respaldo al destino externo; la carpeta destino no existe.'
    except PermissionError:
        logger.exception('Sin permisos en el destino externo')
        return 'No se pudo copiar el respaldo al destino externo; sin permisos de acceso.'
    except (OSError, ErrorRespaldo):
        logger.exception('No se pudo copiar el respaldo al destino externo')
        return 'No se pudo copiar el respaldo al destino externo; verifica que la carpeta o unidad esté disponible.'


def crear_copia(origen, directorio, conservar, *, limite_segundos=120, qr=None,
                directorio_externo=None, crear_directorio_externo=False):
    """Publica una copia consistente y luego aplica retención segura.

    Pasos: 1. Validar rutas/configuración. 2. Bloquear entre procesos.
        3. Copiar con API SQLite. 4. Verificar/publicar. 5. Retener y registrar.
    Lanza: ErrorRespaldo; nunca migra ni escribe en la base fuente.
    """
    from desktop.release_gate import require_installed_path_if_production
    require_installed_path_if_production(Path(origen).parent)
    require_installed_path_if_production(directorio)
    # Paso 1: validar antes de abrir conexiones o verificar el directorio destino.
    origen = Path(os.path.abspath(origen))
    directorio = Path(os.path.abspath(directorio))
    if not isinstance(conservar, int) or isinstance(conservar, bool) or conservar < 1:
        raise ErrorRespaldo('La base fuente debe existir y la retención debe ser un entero positivo.')
    if directorio == origen or directorio == origen.parent:
        raise ErrorRespaldo('Usa una carpeta de respaldos distinta de la carpeta de la base activa.')
    if limite_segundos <= 0:
        raise ErrorRespaldo('El tiempo máximo de respaldo debe ser positivo.')
    propios = {}
    try:
        _preparar_directorio_respaldos(directorio)
        # Paso 2: el mismo bloqueo cubre publicación y retención.
        with _bloqueo(directorio) as pin:
            _limpiar_huerfanos(directorio, pin=pin)
            fecha = datetime.now(timezone.utc)
            nombre = f'respaldo_{fecha:%Y%m%d_%H%M%S}_{uuid4().hex}.sqlite3'
            final = directorio / nombre
            meta_nombre = nombre[:-len('.sqlite3')] + '.json'
            if pin.existe(nombre) or pin.existe(meta_nombre):
                raise ErrorRespaldo('El nombre ya existe; no se sobrescribió ningún respaldo.')
            provisional_nombre = nombre + '.partial'
            provisional = directorio / provisional_nombre
            meta_provisional_nombre = nombre + '.json.partial'
            meta_provisional = directorio / meta_provisional_nombre
            # Paso 3: copia independiente; no utilizar la conexión ORM transaccional.
            # El directorio y la base fuente se fijan por handle: SQLite sigue
            # abriendo por nombre, pero el nombre no puede redirigirse mientras
            # los handles sin FILE_SHARE_DELETE estén abiertos.
            inicio = time.monotonic()
            def progreso(estado, restantes, total):
                if time.monotonic() - inicio > limite_segundos:
                    raise ErrorRespaldo('La copia excedió el tiempo permitido; los respaldos anteriores se conservan.')
            with _fijar(origen.parent) as pin_origen:
                with pin_origen.pin_lectura(origen.name, permitir_escritura=True) as (handle_origen, identidad_origen):
                    handle_prov = pin.crear_exclusivo(provisional_nombre, escribible=False)
                    identidad_prov = _acceso().identidad_handle(handle_prov)
                    propios[provisional_nombre] = identidad_prov
                    try:
                        fuente = _conexion_sqlite(
                            pin_origen.ruta_de(origen.name).as_uri() + '?mode=ro', uri=True)
                        try:
                            destino = _conexion_sqlite(pin.ruta_de(provisional_nombre))
                            try:
                                fuente.backup(destino, pages=256, progress=progreso, sleep=.05)
                                modo = destino.execute('PRAGMA journal_mode=DELETE').fetchone()[0]
                                if modo.lower() != 'delete':
                                    raise ErrorRespaldo('No se pudo preparar la copia SQLite para publicación.')
                            finally:
                                destino.close()
                        finally:
                            fuente.close()
                        if _acceso().identidad_handle(handle_origen) != identidad_origen:
                            raise ErrorRespaldo('La identidad de la base fuente cambió durante SQLite backup.')
                    finally:
                        _acceso().cerrar_handle(handle_prov)
            # Paso 4: solo la copia íntegra obtiene nombre final y manifiesto.
            datos = verificar_copia(provisional)
            if getattr(datos, 'identidad', None) != identidad_prov:
                raise ErrorRespaldo('La copia cambió entre creación y verificación SQLite.')
            datos.update(motor='inventarios-backup-v1', archivo=nombre, fecha=fecha.isoformat())
            if qr is not None:
                ruta_qr = Path(qr).absolute()
                if any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction())
                       for p in (ruta_qr, *ruta_qr.parents)):
                    raise ErrorRespaldo('Ruta de QR insegura.')
                try:
                    with _acceso().abrir_archivo_seguro(ruta_qr, 'rb') as imagen:
                        if os.fstat(imagen.fileno()).st_nlink > 1:
                            raise ErrorRespaldo('Archivo de QR inseguro.')
                        contenido = imagen.read(32 * 1024 * 1024 + 1)
                        if _portable_state() is not None:
                            from desktop.portable import descifrar_archivo_sensible
                            contenido = descifrar_archivo_sensible(contenido, purpose=b'qr')
                        contenido = _validar_qr(contenido)
                except FileNotFoundError:
                    contenido = None
                except (RuntimeError, ValueError):
                    raise ErrorRespaldo('Archivo de QR inseguro.') from None
                if contenido is not None:
                    payload_qr = dict(tamano=len(contenido),
                        sha256=hashlib.sha256(contenido).hexdigest(),
                        contenido=base64.b64encode(contenido).decode('ascii'))
                    if _portable_state() is not None:
                        from desktop.portable import cifrar_archivo_sensible
                        encrypted = cifrar_archivo_sensible(contenido, purpose=b'backup-qr')
                        payload_qr.update(
                            cifrado='AES-256-GCM',
                            contenido=base64.b64encode(encrypted).decode('ascii'))
                    datos['qr'] = payload_qr
            datos_json = json.dumps(datos, ensure_ascii=False, indent=2).encode('utf-8')
            identidad_meta_prov = pin.escribir_exclusivo(meta_provisional_nombre, datos_json)
            propios[meta_provisional_nombre] = identidad_meta_prov
            with _publicar_con_identidad(pin, provisional_nombre, identidad_prov):
                _publicar(provisional, final)
            with _publicar_con_identidad(pin, meta_provisional_nombre, identidad_meta_prov):
                _publicar(meta_provisional, final.with_suffix('.json'))
            # Verificación posterior: el archivo publicado debe ser el mismo
            # objeto creado y conservar el hash verificado.
            with pin.pin_lectura(nombre, permitir_escritura=False) as (_, identidad_final):
                if identidad_prov is not None and identidad_final != identidad_prov:
                    raise ErrorRespaldo('El respaldo cambió de identidad durante la publicación.')
                with pin.abrir_lectura(nombre, permitir_escritura=False) as archivo_final:
                    digest = hashlib.sha256()
                    for bloque in iter(lambda: archivo_final.read(1024 * 1024), b''):
                        digest.update(bloque)
                    if digest.hexdigest() != datos['sha256']:
                        raise ErrorRespaldo('El respaldo cambió durante la publicación.')
            with pin.pin_lectura(meta_nombre, permitir_escritura=False) as (_, identidad_meta_final):
                if identidad_meta_final != identidad_meta_prov:
                    raise ErrorRespaldo('El manifiesto cambió de identidad durante la publicación.')
            meta_final = _metadatos_seguro(pin, nombre)
            if (meta_final is None
                    or meta_final['_identidad_archivo'] != identidad_prov
                    or meta_final['_identidad_manifiesto'] != identidad_meta_prov):
                raise ErrorRespaldo('No se pudo verificar el respaldo publicado.')
            # Paso 5: no borrar copias anteriores si la nueva no fue publicada.
            advertencia = ''
            try:
                _retener(directorio, conservar, origen, pin=pin)
            except (OSError, ErrorRespaldo):
                logger.exception('Respaldo creado; retención incompleta')
                advertencia = 'Respaldo creado y verificado; no se pudo completar la retención.'
            logger.info('Respaldo verificado: %s, bytes=%s, sha256=%s', nombre, datos['tamano'], datos['sha256'])
            resultado = dict({k: v for k, v in datos.items() if k != 'qr'},
                             qr_incluido='qr' in datos, advertencia=advertencia)
            if directorio_externo:
                aviso = _copiar_externo(
                    dict(resultado, _directorio=directorio,
                         _identidad_archivo=identidad_prov,
                         _identidad_manifiesto=identidad_meta_prov),
                    directorio_externo,
                    conservar,
                    crear_destino=crear_directorio_externo,
                )
                resultado['advertencia'] = ' '.join(x for x in (advertencia, aviso) if x)
            return resultado
    except ErrorRespaldo as error:
        logger.warning('Respaldo no completado: %s', error)
        raise
    except (OSError,) + _errores_sqlite():
        logger.exception('No se pudo completar el respaldo SQLite')
        raise ErrorRespaldo('No se pudo completar el respaldo. Revisa espacio disponible y permisos; las copias anteriores se conservan.') from None
    finally:
        for nombre_propio, identidad_propia in propios.items():
            try:
                with _fijar(directorio) as pin_limpieza:
                    pin_limpieza.eliminar(nombre_propio, identidad_esperada=identidad_propia)
            except (OSError, RuntimeError):
                logger.warning('No se pudo retirar un archivo provisional de respaldo')


def recuperar_temporal(copia, destino):
    """Recupera DB y QR únicamente en una carpeta TEMP nueva; jamás sobrescribe.

    Fija el directorio padre en TEMP antes de crear ``destino`` de forma
    exclusiva (sin ventana entre comprobación y creación). Al fallar, elimina
    únicamente los archivos creados por esta operación verificando su identidad.
    """
    copia = Path(copia).absolute()
    destino = Path(destino).absolute()
    raiz = Path(os.path.abspath(tempfile.gettempdir()))
    if not destino.name or destino.name in ('.', '..'):
        raise ErrorRespaldo('La recuperación requiere una carpeta temporal nueva.')
    if not destino.parent.is_relative_to(raiz):
        raise ErrorRespaldo('La recuperación requiere una carpeta temporal nueva.')
    with _fijar(copia.parent) as pin_copia:
        meta = _metadatos_seguro(pin_copia, copia.name)
        if meta is None:
            raise ErrorRespaldo('Respaldo o manifiesto no verificado.')
        validacion_origen = verificar_copia(copia)
        if (validacion_origen.identidad != meta['_identidad_archivo']):
            raise ErrorRespaldo('El respaldo cambió entre lectura del manifiesto y verificación SQLite.')
        with pin_copia.pin_lectura(
                copia.with_suffix('.json').name, permitir_escritura=False) as (_, identidad_meta_actual):
            if identidad_meta_actual != meta['_identidad_manifiesto']:
                raise ErrorRespaldo('El manifiesto cambió durante la verificación de recuperación.')
        qr = _qr_manifiesto(meta)
        with _fijar(destino.parent) as pin_padre:
            if not Path(os.path.abspath(pin_padre.ruta)).is_relative_to(raiz):
                raise ErrorRespaldo('La recuperación requiere una carpeta temporal nueva.')
            creados = []
            identidad_destino = None
            directorio_creado = False
            try:
                with pin_padre.abrir_subdirectorio(destino.name, crear=True, exclusivo=True) as pin_destino:
                    directorio_creado = pin_destino.creado
                    identidad_destino = _acceso().identidad_directorio(pin_destino)
                    try:
                        db = pin_destino.ruta_de('db.sqlite3')
                        with pin_copia.abrir_lectura(copia.name, permitir_escritura=False) as entrada:
                            if _acceso().identidad_handle(entrada.fileno()) != meta['_identidad_archivo']:
                                raise ErrorRespaldo('El respaldo cambió antes de la recuperación.')
                            identidad_db = pin_destino.escribir_desde('db.sqlite3', entrada)
                        creados.append(('db.sqlite3', identidad_db))
                        validacion_db = verificar_copia(db)
                        if (validacion_db['sha256'] != meta['sha256']
                                or validacion_db.identidad != identidad_db):
                            raise ErrorRespaldo('El respaldo cambió durante la recuperación.')
                        if qr is not None:
                            identidad_qr = pin_destino.escribir_exclusivo('qr_bancario.png', qr)
                            creados.append(('qr_bancario.png', identidad_qr))
                            with pin_destino.abrir_lectura('qr_bancario.png', permitir_escritura=False) as qr_fh:
                                if (_acceso().identidad_handle(qr_fh.fileno()) != identidad_qr
                                        or hashlib.sha256(qr_fh.read()).digest() != hashlib.sha256(qr).digest()):
                                    raise ErrorRespaldo('El QR recuperado cambió durante la escritura.')
                        return dict(base=str(db), qr_restaurado=qr is not None)
                    except Exception:
                        for nombre_creado, identidad_creada in creados:
                            try:
                                pin_destino.eliminar(nombre_creado, identidad_esperada=identidad_creada)
                            except (OSError, RuntimeError):
                                logger.warning(
                                    'Quedó un archivo recuperado; no se pudo verificar su identidad para limpiar: %s',
                                    nombre_creado)
                        raise
            except FileExistsError:
                raise
            except Exception:
                try:
                    if identidad_destino is not None:
                        pin_padre.eliminar_subdirectorio(
                            destino.name, identidad_esperada=identidad_destino)
                    elif directorio_creado:
                        logger.warning(
                            'Quedó el directorio temporal de recuperación; no se pudo determinar su identidad.')
                except (OSError, RuntimeError, ValueError):
                    logger.warning(
                        'Quedó el directorio temporal de recuperación; no se pudo verificar su identidad para limpiar.')
                raise
