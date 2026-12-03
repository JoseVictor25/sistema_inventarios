"""Restauración transaccional de una base instalada desde un respaldo verificado."""
import os
from contextlib import ExitStack, closing
import hashlib
from pathlib import Path
import shutil
import sqlite3
from uuid import uuid4

from apps.core.respaldos import (ErrorRespaldo, _metadatos_seguro,
    _qr_manifiesto, crear_copia, verificar_copia)
from . import acceso_seguro
from .bloqueo_instancia import BloqueoInstanciaActiva, bloqueo_instancia


def _copiar_fijado(pin_origen, nombre_origen, pin_destino, nombre_destino,
                   *, identidad_origen=None):
    """Copia entre handles y devuelve la identidad capturada del nuevo objeto."""
    identidad_destino = None
    try:
        with pin_origen.abrir_lectura(
                nombre_origen, permitir_escritura=False) as entrada:
            identidad_actual = acceso_seguro.identidad_handle(entrada.fileno())
            if identidad_origen is not None and identidad_actual != identidad_origen:
                raise ErrorRespaldo('El archivo fuente cambió antes de copiarlo.')
            with pin_destino.abrir_escritura(
                    nombre_destino, exclusivo=True) as salida:
                identidad_destino = acceso_seguro.identidad_handle(salida.fileno())
                shutil.copyfileobj(entrada, salida, 1024 * 1024)
                salida.flush()
                os.fsync(salida.fileno())
                identidad_final = acceso_seguro.identidad_handle(salida.fileno())
                if identidad_final != identidad_destino:
                    raise ErrorRespaldo('El archivo temporal cambió durante la copia.')
        return identidad_destino
    except Exception:
        if identidad_destino is not None:
            try:
                pin_destino.eliminar(
                    nombre_destino, identidad_esperada=identidad_destino)
            except (OSError, RuntimeError):
                pass
        raise


def _escribir_fijado(pin, nombre, contenido):
    identidad = None
    try:
        with pin.abrir_escritura(nombre, exclusivo=True) as salida:
            identidad = acceso_seguro.identidad_handle(salida.fileno())
            salida.write(contenido)
            salida.flush()
            os.fsync(salida.fileno())
            if acceso_seguro.identidad_handle(salida.fileno()) != identidad:
                raise ErrorRespaldo('El temporal cambió durante la escritura.')
        return identidad
    except Exception:
        if identidad is not None:
            try:
                pin.eliminar(nombre, identidad_esperada=identidad)
            except (OSError, RuntimeError):
                pass
        raise


def _verificar_temporal(pin, nombre, identidad, sha256):
    with pin.pin_lectura(nombre, permitir_escritura=False) as (_, identidad_actual):
        if identidad_actual != identidad:
            raise ErrorRespaldo('Cambió la identidad del temporal de restauración.')
        verificacion = verificar_copia(pin.ruta_de(nombre))
        if (verificacion.identidad != identidad
                or verificacion['sha256'] != sha256):
            raise ErrorRespaldo('El temporal no coincide con el respaldo verificado.')


def _borrar_sidecars(pin, nombre_base):
    for sufijo in ('-journal', '-wal', '-shm'):
        nombre = nombre_base + sufijo
        try:
            with pin.pin_lectura(nombre, permitir_escritura=False) as (_, identidad):
                pass
            pin.eliminar(nombre, identidad_esperada=identidad)
        except FileNotFoundError:
            continue


def _publicar_temporal(pin, temporal, destino, identidad):
    pin.renombrar(
        temporal, destino, reemplazar=True, identidad_esperada=identidad)


def restaurar_con_bloqueo(copia, directorio_datos, db=None, directorio_respaldos=None,
                           conservar=None, qr_actual=None, *, preparar=None,
                           bloqueo_ya_adquirido=False):
    """Camino CLI real: prepara y restaura dentro del cerrojo de instancia."""
    from .release_gate import require_installed_path_if_production
    require_installed_path_if_production(directorio_datos)
    try:
        from contextlib import nullcontext
        contexto = nullcontext() if bloqueo_ya_adquirido else bloqueo_instancia(Path(directorio_datos))
        with contexto:
            if preparar is not None:
                preparar()
                from django.conf import settings
                from django.db import connections
                connections.close_all()
                db = settings.DB_PATH
                directorio_respaldos = settings.BACKUP_DIR
                conservar = settings.BACKUP_CONSERVAR
                qr_actual = settings.DATA_DIR / 'qr_bancario.png'
            return restaurar(copia, db, directorio_respaldos, conservar, qr_actual)
    except BloqueoInstanciaActiva as error:
        raise ErrorRespaldo(f'No se puede restaurar mientras el programa está en ejecución: {error}') from error
    except OSError as error:
        raise ErrorRespaldo(f'No se pudo restaurar por un error del sistema: {error}') from error


def restaurar(copia, db, directorio_respaldos, conservar, qr_actual=None):
    """Restaura bajo handles fijados; requiere el bloqueo de instancia del llamador."""
    from .release_gate import require_installed_path_if_production

    db = Path(os.path.abspath(db))
    copia = Path(os.path.abspath(copia))
    require_installed_path_if_production(db.parent)
    manifiesto_indicado = copia.suffix.lower() == '.json'
    if manifiesto_indicado:
        copia = copia.with_suffix('.sqlite3')

    nombre_temporal = f'.db_restore_{uuid4().hex}.sqlite3'
    nombre_qr_temporal = f'.qr_restore_{uuid4().hex}.tmp'
    identidad_temporal = None
    identidad_qr_temporal = None
    identidad_qr_publicada = None
    db_publicada = False
    qr_publicada = False
    qr_previo = None
    identidad_qr_previa = None
    copia_seguridad = None
    seguridad = None

    def verificar_respaldo(pin, nombre):
        meta_seguridad = _metadatos_seguro(pin, nombre)
        if meta_seguridad is None:
            raise ErrorRespaldo('El respaldo de seguridad no conserva un manifiesto válido.')
        resultado = verificar_copia(pin.ruta_de(nombre))
        if (resultado.identidad != meta_seguridad['_identidad_archivo']
                or resultado['sha256'] != meta_seguridad['sha256']):
            raise ErrorRespaldo('El respaldo de seguridad cambió durante su validación.')
        return meta_seguridad

    def restaurar_desde_seguridad(pin_datos, ruta_seguridad):
        with acceso_seguro.fijar_directorio(ruta_seguridad.parent) as pin_seguridad:
            nombre_seguridad = ruta_seguridad.name
            meta_seguridad = verificar_respaldo(pin_seguridad, nombre_seguridad)
            with pin_seguridad.abrir_lectura(
                    nombre_seguridad, permitir_escritura=False) as guardia:
                identidad_seguridad = acceso_seguro.identidad_handle(guardia.fileno())
                if identidad_seguridad != meta_seguridad['_identidad_archivo']:
                    raise ErrorRespaldo('Cambió la identidad del respaldo de seguridad.')
                nombre_rollback = f'.db_rollback_{uuid4().hex}.sqlite3'
                identidad_rollback = _copiar_fijado(
                    pin_seguridad, nombre_seguridad, pin_datos, nombre_rollback,
                    identidad_origen=identidad_seguridad)
                try:
                    _verificar_temporal(
                        pin_datos, nombre_rollback, identidad_rollback,
                        meta_seguridad['sha256'])
                    _borrar_sidecars(pin_datos, db.name)
                    _publicar_temporal(
                        pin_datos, nombre_rollback, db.name, identidad_rollback)
                    _borrar_sidecars(pin_datos, db.name)
                finally:
                    try:
                        pin_datos.eliminar(
                            nombre_rollback, identidad_esperada=identidad_rollback)
                    except (OSError, RuntimeError):
                        pass

    try:
        with ExitStack() as pila:
            pin_copia = pila.enter_context(
                acceso_seguro.fijar_directorio(copia.parent))
            pin_datos = pila.enter_context(
                acceso_seguro.fijar_directorio(db.parent))
            if not pin_datos.existe(db.name):
                raise ErrorRespaldo('La base activa no existe; la restauración no la creará automáticamente.')
            nombre_copia = copia.name
            if not pin_copia.existe(nombre_copia):
                if manifiesto_indicado:
                    raise ErrorRespaldo('Indica el archivo .sqlite3 del respaldo; el .json es su manifiesto y se lee solo.')
                raise ErrorRespaldo('El respaldo o su manifiesto no son válidos.')

            if qr_actual:
                qr_actual = Path(os.path.abspath(qr_actual))
                pin_qr = (pin_datos if qr_actual.parent == db.parent else
                          pila.enter_context(acceso_seguro.fijar_directorio(qr_actual.parent)))
            else:
                pin_qr = None

            meta = _metadatos_seguro(pin_copia, nombre_copia)
            if meta is None:
                if manifiesto_indicado:
                    raise ErrorRespaldo('Indica el archivo .sqlite3 del respaldo; el .json es su manifiesto y se lee solo.')
                raise ErrorRespaldo('El respaldo o su manifiesto no son válidos.')

            nombre_manifiesto = nombre_copia[:-len('.sqlite3')] + '.json'
            guardia_copia = pila.enter_context(pin_copia.abrir_lectura(
                nombre_copia, permitir_escritura=False))
            identidad_copia = acceso_seguro.identidad_handle(guardia_copia.fileno())
            if identidad_copia != meta['_identidad_archivo']:
                raise ErrorRespaldo('El respaldo cambió antes de validarlo.')
            guardia_meta = pila.enter_context(pin_copia.abrir_lectura(
                nombre_manifiesto, permitir_escritura=False))
            identidad_meta = acceso_seguro.identidad_handle(guardia_meta.fileno())
            if identidad_meta != meta['_identidad_manifiesto']:
                raise ErrorRespaldo('El manifiesto cambió antes de validarlo.')
            verificacion = verificar_copia(pin_copia.ruta_de(nombre_copia))
            if (verificacion.identidad != identidad_copia
                    or verificacion['sha256'] != meta['sha256']):
                raise ErrorRespaldo('El respaldo cambió durante su validación SQLite.')
            qr_bytes = _qr_manifiesto(meta)

            # SQLite debe cerrar el WAL antes de sustituir la base. Una base
            # ocupada o un checkpoint parcial aborta sin reemplazo.
            with pin_datos.pin_lectura(db.name) as (_, identidad_antes_checkpoint):
                pass
            from apps.core.respaldos import _conexion_sqlite
            with closing(_conexion_sqlite(str(db))) as conexion:
                checkpoint = conexion.execute(
                    'PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                if checkpoint and checkpoint[0] != 0:
                    raise ErrorRespaldo('No se pudo completar el checkpoint WAL de la base activa.')

            # Este handle impide escrituras y sustituciones mientras se crea
            # el rollback y se valida el nuevo contenido.
            with pin_datos.pin_lectura(
                    db.name, permitir_escritura=False) as (_, identidad_db):
                if identidad_db != identidad_antes_checkpoint:
                    raise ErrorRespaldo('La identidad de la base activa cambió antes del respaldo de seguridad.')
                copia_seguridad = crear_copia(
                    db, directorio_respaldos, conservar, qr=qr_actual)
                seguridad = Path(os.path.abspath(directorio_respaldos)) / copia_seguridad['archivo']

                if pin_qr is not None and pin_qr.existe(qr_actual.name):
                    with pin_qr.abrir_lectura(
                            qr_actual.name, permitir_escritura=False) as archivo_qr:
                        identidad_qr_previa = acceso_seguro.identidad_handle(
                            archivo_qr.fileno())
                        qr_previo = archivo_qr.read()

                identidad_temporal = _copiar_fijado(
                    pin_copia, nombre_copia, pin_datos, nombre_temporal,
                    identidad_origen=identidad_copia)
                _verificar_temporal(
                    pin_datos, nombre_temporal, identidad_temporal,
                    meta['sha256'])

                if qr_bytes is not None and pin_qr is not None:
                    qr_guardado = qr_bytes
                    from desktop import portable
                    if portable.modo_portable_activo():
                        from desktop.portable import cifrar_archivo_sensible
                        qr_guardado = cifrar_archivo_sensible(qr_bytes, purpose=b'qr')
                    identidad_qr_temporal = _escribir_fijado(
                        pin_qr, nombre_qr_temporal, qr_guardado)
                    with pin_qr.abrir_lectura(
                            nombre_qr_temporal, permitir_escritura=False) as archivo_qr:
                        if (acceso_seguro.identidad_handle(archivo_qr.fileno())
                                != identidad_qr_temporal
                                or hashlib.sha256(archivo_qr.read()).digest()
                                != hashlib.sha256(qr_guardado).digest()):
                            raise ErrorRespaldo('El QR temporal cambió durante su validación.')

            # El handle de la base activa ya está cerrado; el directorio sigue
            # fijado y la publicación valida la identidad del provisional.
            try:
                _publicar_temporal(
                    pin_datos, nombre_temporal, db.name, identidad_temporal)
                db_publicada = True
            except Exception:
                try:
                    with pin_datos.pin_lectura(
                            db.name, permitir_escritura=False) as (_, identidad_final):
                        db_publicada = identidad_final == identidad_temporal
                except OSError:
                    db_publicada = False
                raise
            _borrar_sidecars(pin_datos, db.name)
            verificacion_final = verificar_copia(db)
            if verificacion_final['sha256'] != meta['sha256']:
                raise ErrorRespaldo('La base publicada no coincide con el respaldo validado.')

            if qr_bytes is not None and pin_qr is not None:
                if identidad_qr_previa is None and pin_qr.existe(qr_actual.name):
                    raise ErrorRespaldo('El QR de destino apareció durante la restauración.')
                if identidad_qr_previa is not None:
                    with pin_qr.pin_lectura(
                            qr_actual.name, permitir_escritura=False) as (_, identidad_actual):
                        if identidad_actual != identidad_qr_previa:
                            raise ErrorRespaldo('El QR de destino cambió durante la restauración.')
                try:
                    qr_publicada = True
                    _publicar_temporal(
                        pin_qr, nombre_qr_temporal, qr_actual.name,
                        identidad_qr_temporal)
                    identidad_qr_publicada = identidad_qr_temporal
                except Exception:
                    try:
                        with pin_qr.pin_lectura(
                                qr_actual.name, permitir_escritura=False) as (_, identidad_final):
                            identidad_qr_publicada = identidad_qr_temporal
                            qr_publicada = identidad_final == identidad_qr_temporal
                    except OSError:
                        qr_publicada = False
                    raise

            return {
                'base': str(db),
                'respaldo_seguridad': copia_seguridad['archivo'],
                'qr_restaurado': qr_bytes is not None and pin_qr is not None,
            }
    except Exception as error:
        if db_publicada and seguridad is not None:
            try:
                with ExitStack() as pila_rollback:
                    pin_datos = pila_rollback.enter_context(
                        acceso_seguro.fijar_directorio(db.parent))
                    restaurar_desde_seguridad(pin_datos, seguridad)
                    if qr_publicada and qr_actual is not None:
                        pin_qr_rollback = (
                            pin_datos if qr_actual.parent == db.parent else
                            pila_rollback.enter_context(
                                acceso_seguro.fijar_directorio(qr_actual.parent)))
                        try:
                            with pin_qr_rollback.pin_lectura(
                                    qr_actual.name, permitir_escritura=False) as (_, identidad_actual):
                                if identidad_actual != identidad_qr_publicada:
                                    raise ErrorRespaldo('El QR publicado cambió; se conserva el objeto encontrado.')
                        except FileNotFoundError:
                            raise ErrorRespaldo('El QR publicado desapareció antes del rollback.')
                        if qr_previo is None:
                            pin_qr_rollback.eliminar(
                                qr_actual.name,
                                identidad_esperada=identidad_qr_publicada)
                        else:
                            nombre_qr_rollback = f'.qr_rollback_{uuid4().hex}.tmp'
                            identidad_qr_rollback = _escribir_fijado(
                                pin_qr_rollback, nombre_qr_rollback, qr_previo)
                            try:
                                _publicar_temporal(
                                    pin_qr_rollback, nombre_qr_rollback, qr_actual.name,
                                    identidad_qr_rollback)
                            finally:
                                try:
                                    pin_qr_rollback.eliminar(
                                        nombre_qr_rollback,
                                        identidad_esperada=identidad_qr_rollback)
                                except (OSError, RuntimeError):
                                    pass
            except Exception as rollback_error:
                raise ErrorRespaldo(
                    f'Falló la restauración y la recuperación automática: {rollback_error}'
                ) from error
            if isinstance(error, ErrorRespaldo):
                raise
            raise ErrorRespaldo(
                f'No se pudo completar la restauración; se recuperó la base anterior: {error}'
            ) from error
        if isinstance(error, ErrorRespaldo):
            raise
        raise ErrorRespaldo(f'No se pudo completar la restauración: {error}') from error
    finally:
        for directorio, nombre, identidad in (
                (db.parent, nombre_temporal, identidad_temporal),
                (qr_actual.parent if qr_actual else None,
                 nombre_qr_temporal, identidad_qr_temporal)):
            if directorio is None or identidad is None:
                continue
            try:
                with acceso_seguro.fijar_directorio(directorio) as pin_limpieza:
                    pin_limpieza.eliminar(nombre, identidad_esperada=identidad)
            except (OSError, RuntimeError):
                # No borrar por nombre si la identidad no puede verificarse.
                pass
