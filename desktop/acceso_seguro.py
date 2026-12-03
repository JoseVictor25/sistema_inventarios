"""Acceso a directorios y archivos por handle en Windows (cierre TOCTOU T1).

Motivación
----------
Comprobar una ruta con ``lstat()`` y después abrirla por nombre deja una
ventana en la que un tercero puede sustituir un directorio, junction o archivo.
Este módulo fija la cadena desde la raíz del volumen con ``NtCreateFile``
relativo a un handle retenido y, cuando corresponde, crea y abre los hijos
también de forma relativa. Un handle de directorio sin ``FILE_SHARE_DELETE``
impide renombrar o borrar ese directorio mientras esté abierto; un handle de
archivo con acceso de datos y sin ``FILE_SHARE_DELETE`` impide sustituirlo
mientras SQLite u otro consumidor lo abre por nombre.

Alcance y límites
-----------------
* ``sqlite3`` de la biblioteca estándar abre siempre por nombre. No acepta un
  handle. La mitigación es fijar el directorio y, cuando se conoce el archivo,
  mantener abierto un handle de datos sin ``FILE_SHARE_DELETE`` mientras SQLite
  lo usa. Los sidecars ``-wal``/``-shm`` los crea SQLite por nombre dentro del
  directorio fijado; no se puede impedir su creación por nombre sin sustituir
  el motor SQLite. Esta limitación queda documentada y probada.
* En sistemas que no son Windows se ofrece una implementación portátil basada
  en ``lstat`` para no romper pruebas ni desarrollo; no promete las garantías
  de handle de Windows.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import ctypes
from ctypes import wintypes
import io
import logging
import logging.handlers
import os
from pathlib import Path
import sys
import threading
import uuid

logger = logging.getLogger(__name__)

# --- Constantes NT/Win32 -----------------------------------------------------
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
SHARE_SIN_BORRADO = FILE_SHARE_READ | FILE_SHARE_WRITE
SHARE_SOLO_LECTURA = FILE_SHARE_READ

FILE_OPEN = 1
FILE_CREATE = 2
FILE_OPEN_IF = 3
FILE_OVERWRITE = 4
FILE_OVERWRITE_IF = 5

OBJ_CASE_INSENSITIVE = 0x00000040

FILE_DIRECTORY_FILE = 0x00000001
FILE_NON_DIRECTORY_FILE = 0x00000040
FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
FILE_OPEN_REPARSE_POINT = 0x00200000

FILE_READ_DATA = 0x00000001
FILE_WRITE_DATA = 0x00000002
FILE_APPEND_DATA = 0x00000004
FILE_READ_ATTRIBUTES = 0x00000080
FILE_WRITE_ATTRIBUTES = 0x00000100
DELETE = 0x00010000
READ_CONTROL = 0x00020000
SYNCHRONIZE = 0x00100000

FILE_LIST_DIRECTORY = 0x00000001
FILE_ADD_FILE = 0x00000002
FILE_ADD_SUBDIRECTORY = 0x00000004
FILE_TRAVERSE = 0x00000020

FILE_ATTRIBUTE_DIRECTORY = 0x00000010
FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
FILE_ATTRIBUTE_NORMAL = 0x00000080
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000

OPEN_EXISTING = 3
FILE_INFO_BY_HANDLE_CLASS_FILE_STANDARD_INFO = 1
FILE_INFO_BY_HANDLE_CLASS_FILE_ATTRIBUTE_TAG_INFO = 9
FILE_RENAME_INFORMATION_CLASS = 10
FILE_DISPOSITION_INFO_CLASS = 4

STATUS_OBJECT_NAME_COLLISION = 0xC0000035
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
STATUS_OBJECT_PATH_SYNTAX_BAD = 0xC000003B
STATUS_ACCESS_DENIED = 0xC0000022
STATUS_SHARING_VIOLATION = 0xC0000043
STATUS_DELETE_PENDING = 0xC0000056
STATUS_NOT_A_DIRECTORY = 0xC0000103
STATUS_FILE_IS_A_DIRECTORY = 0xC00000BA
STATUS_REPARSE_POINT_ENCOUNTERED = 0xC000050B

ERROR_FILE_NOT_FOUND = 2
ERROR_PATH_NOT_FOUND = 3
ERROR_ACCESS_DENIED = 5
ERROR_ALREADY_EXISTS = 183

# Accesos de uso interno.
ACCESO_LECTURA = FILE_READ_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE
ACCESO_ESCRITURA = (FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_WRITE_ATTRIBUTES
                    | FILE_READ_ATTRIBUTES | SYNCHRONIZE)
ACCESO_RENOMBRAR = DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE
ACCESO_ESCRITURA_RENOMBRAR = ACCESO_ESCRITURA | DELETE
ACCESO_DIRECTORIO = (FILE_LIST_DIRECTORY | FILE_ADD_FILE | FILE_ADD_SUBDIRECTORY
                     | FILE_TRAVERSE | FILE_READ_ATTRIBUTES | READ_CONTROL | SYNCHRONIZE)
ACCESO_DIRECTORIO_INTERMEDIO = (FILE_LIST_DIRECTORY | FILE_TRAVERSE
                                | FILE_READ_ATTRIBUTES | SYNCHRONIZE)

OPCIONES_DIRECTORIO = FILE_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT
OPCIONES_ARCHIVO = FILE_NON_DIRECTORY_FILE | FILE_SYNCHRONOUS_IO_NONALERT | FILE_OPEN_REPARSE_POINT


class ErrorAccesoSeguro(RuntimeError):
    """No se pudo fijar o usar un objeto de forma segura."""


_PORTABLE_ACTIVO = False


def activar_modo_portable():
    """Select portable handle semantics after an explicit validated launch."""
    global _PORTABLE_ACTIVO
    _PORTABLE_ACTIVO = True


def desactivar_modo_portable():
    global _PORTABLE_ACTIVO
    _PORTABLE_ACTIVO = False


def modo_portable_activo():
    return _PORTABLE_ACTIVO


class _UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort),
                ("Buffer", wintypes.LPWSTR)]


class _OBJECT_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Length", ctypes.c_ulong), ("RootDirectory", ctypes.c_void_p),
                ("ObjectName", ctypes.POINTER(_UNICODE_STRING)),
                ("Attributes", ctypes.c_ulong), ("SecurityDescriptor", ctypes.c_void_p),
                ("SecurityQualityOfService", ctypes.c_void_p)]


class _IO_STATUS_BLOCK(ctypes.Structure):
    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


class _FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
    _fields_ = [("FileAttributes", ctypes.c_uint32), ("ReparseTag", ctypes.c_uint32)]


class _FILE_STANDARD_INFO(ctypes.Structure):
    _fields_ = [("AllocationSize", ctypes.c_longlong), ("EndOfFile", ctypes.c_longlong),
                ("NumberOfLinks", ctypes.c_uint32), ("DeletePending", ctypes.c_ubyte),
                ("Directory", ctypes.c_ubyte)]


class _FILE_RENAME_INFORMATION(ctypes.Structure):
    _fields_ = [("ReplaceIfExists", ctypes.c_ubyte), ("RootDirectory", ctypes.c_void_p),
                ("FileNameLength", ctypes.c_uint32), ("FileName", ctypes.c_wchar * 1)]


class _FILE_DISPOSITION_INFO(ctypes.Structure):
    _fields_ = [("DeleteFile", ctypes.c_ubyte)]


class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [("dwFileAttributes", ctypes.c_uint32),
                ("ftCreationTime", wintypes.FILETIME),
                ("ftLastAccessTime", wintypes.FILETIME),
                ("ftLastWriteTime", wintypes.FILETIME),
                ("dwVolumeSerialNumber", ctypes.c_uint32),
                ("nFileSizeHigh", ctypes.c_uint32),
                ("nFileSizeLow", ctypes.c_uint32),
                ("nNumberOfLinks", ctypes.c_uint32),
                ("nFileIndexHigh", ctypes.c_uint32),
                ("nFileIndexLow", ctypes.c_uint32)]


class _ApiWindows:
    """Prototipos tipados; solo se instancia en Windows."""

    _instancia = None
    _candado = threading.Lock()

    @classmethod
    def obtener(cls):
        if cls._instancia is None:
            with cls._candado:
                if cls._instancia is None:
                    cls._instancia = cls()
        return cls._instancia

    def __init__(self):
        if os.name != "nt":
            raise OSError("El acceso por handle solo está disponible en Windows.")
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.ntdll = ctypes.WinDLL("ntdll")
        self._declarar()

    def _declarar(self):
        H = ctypes.c_void_p
        D = ctypes.c_uint32
        B = ctypes.c_int32
        P = ctypes.POINTER
        k = self.kernel32

        k.CloseHandle.argtypes, k.CloseHandle.restype = [H], B
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, D, D, ctypes.c_void_p, D, D, H]
        k.CreateFileW.restype = H
        k.GetFileInformationByHandleEx.argtypes = [H, D, H, D]
        k.GetFileInformationByHandleEx.restype = B
        k.GetFinalPathNameByHandleW.argtypes = [H, wintypes.LPWSTR, D, D]
        k.GetFinalPathNameByHandleW.restype = D
        k.GetFileInformationByHandle.argtypes = [H, P(_BY_HANDLE_FILE_INFORMATION)]
        k.GetFileInformationByHandle.restype = B
        k.SetFileInformationByHandle.argtypes = [H, D, H, D]
        k.SetFileInformationByHandle.restype = B
        k.WriteFile.argtypes = [H, ctypes.c_void_p, D, P(D), ctypes.c_void_p]
        k.WriteFile.restype = B
        k.FlushFileBuffers.argtypes, k.FlushFileBuffers.restype = [H], B
        k.LocalFree.argtypes, k.LocalFree.restype = [H], H
        k.GetCurrentProcess.argtypes, k.GetCurrentProcess.restype = [], H

        self.ntdll.NtCreateFile.argtypes = [
            P(ctypes.c_void_p), ctypes.c_ulong, P(_OBJECT_ATTRIBUTES),
            P(_IO_STATUS_BLOCK), ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.c_ulong, ctypes.c_ulong, ctypes.c_void_p, ctypes.c_ulong]
        self.ntdll.NtCreateFile.restype = ctypes.c_long
        self.ntdll.NtSetInformationFile.argtypes = [
            H, P(_IO_STATUS_BLOCK), ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
        self.ntdll.NtSetInformationFile.restype = ctypes.c_long
        self.ntdll.NtQueryDirectoryFile.argtypes = [
            H, H, ctypes.c_void_p, ctypes.c_void_p,
            P(_IO_STATUS_BLOCK), ctypes.c_void_p, ctypes.c_ulong,
            ctypes.c_ulong, ctypes.c_ubyte, ctypes.c_void_p, ctypes.c_ubyte]
        self.ntdll.NtQueryDirectoryFile.restype = ctypes.c_long


def _api():
    return _ApiWindows.obtener()


def _es_windows():
    return os.name == "nt"


def _status_unsigned(status):
    return status & 0xFFFFFFFF


def _error_desde_status(status, contexto):
    codigo = _status_unsigned(status)
    if codigo in (STATUS_OBJECT_NAME_NOT_FOUND, STATUS_OBJECT_PATH_NOT_FOUND,
                  STATUS_OBJECT_PATH_SYNTAX_BAD):
        return FileNotFoundError(f"{contexto}: el objeto no existe.")
    if codigo == STATUS_OBJECT_NAME_COLLISION:
        return FileExistsError(f"{contexto}: el objeto ya existe.")
    if codigo in (STATUS_ACCESS_DENIED, STATUS_DELETE_PENDING):
        return PermissionError(f"{contexto}: acceso denegado.")
    if codigo == STATUS_SHARING_VIOLATION:
        return PermissionError(f"{contexto}: el objeto está en uso por otro proceso.")
    if codigo in (STATUS_NOT_A_DIRECTORY, STATUS_FILE_IS_A_DIRECTORY):
        return NotADirectoryError(f"{contexto}: tipo de objeto inesperado.")
    if codigo == STATUS_REPARSE_POINT_ENCOUNTERED:
        return ValueError(f"{contexto}: se encontró un reparse point.")
    return OSError(f"{contexto}: NTSTATUS 0x{codigo:08x}.")


def _nombre_simple(nombre):
    if (not isinstance(nombre, str) or not nombre or nombre in {".", ".."}
            or any(ch in nombre for ch in "\\/:")):
        raise ErrorAccesoSeguro(f"Nombre de hijo no válido: {nombre!r}.")
    return nombre


def _nt_abrir(padre, nombre, *, acceso, crear=False, disposicion=None,
              opciones=OPCIONES_ARCHIVO, compartir=SHARE_SIN_BORRADO,
              descriptor=None):
    """Abre/crea un hijo directo relativo a ``padre``; devuelve (handle, info)."""
    _nombre_simple(nombre)
    api = _api()
    buf = ctypes.create_unicode_buffer(nombre)
    us = _UNICODE_STRING(len(nombre) * 2, len(nombre) * 2,
                         ctypes.cast(buf, wintypes.LPWSTR))
    oa = _OBJECT_ATTRIBUTES(ctypes.sizeof(_OBJECT_ATTRIBUTES), padre,
                            ctypes.pointer(us), OBJ_CASE_INSENSITIVE, descriptor, None)
    iosb = _IO_STATUS_BLOCK()
    salida = ctypes.c_void_p()
    disp = disposicion if disposicion is not None else (FILE_CREATE if crear else FILE_OPEN)
    status = api.ntdll.NtCreateFile(
        ctypes.byref(salida), acceso, ctypes.byref(oa), ctypes.byref(iosb), None,
        FILE_ATTRIBUTE_NORMAL, compartir, disp, opciones, None, 0)
    if status < 0:
        raise _error_desde_status(status, f"NtCreateFile({nombre!r})")
    return salida, iosb.Information


def _cerrar(handle):
    if handle is None:
        return
    if isinstance(handle, int):
        if _es_windows():
            if not _api().kernel32.CloseHandle(ctypes.c_void_p(handle)):
                codigo = ctypes.get_last_error()
                raise ErrorAccesoSeguro(f"CloseHandle falló (WinError {codigo}).")
            return
        try:
            os.close(handle)
        except OSError:
            pass
        return
    valor = getattr(handle, "value", handle)
    if not valor:
        return
    if not _api().kernel32.CloseHandle(ctypes.c_void_p(valor)):
        codigo = ctypes.get_last_error()
        # El handle ya no es utilizable; se informa sin ocultar el fallo.
        raise ErrorAccesoSeguro(f"CloseHandle falló (WinError {codigo}).")


def cerrar_handle(handle):
    """Cierra un handle nativo; expuesto para limpieza explícita de llamadores."""
    _cerrar(handle)


def tamano_handle(handle):
    """Tamaño actual del objeto abierto, sin resolver la ruta por nombre."""
    return _estandar(handle).EndOfFile


def identidad_handle(handle):
    """Devuelve identidad de handle; la variante portátil usa dev/inode de fstat."""
    if _es_windows():
        if isinstance(handle, int):
            import msvcrt
            handle = ctypes.c_void_p(msvcrt.get_osfhandle(handle))
        return IdentidadArchivo.desde_handle(handle)
    st = os.fstat(handle if isinstance(handle, int) else handle.fileno())
    return IdentidadArchivo(int(st.st_dev), int(st.st_ino) >> 32, int(st.st_ino) & 0xffffffff)


def identidad_directorio(directorio):
    """Identidad del directorio fijado (nativa en Windows, informativa en portátil)."""
    return directorio.identidad


def _atributos(handle):
    info = _FILE_ATTRIBUTE_TAG_INFO()
    if not _api().kernel32.GetFileInformationByHandleEx(
            handle, FILE_INFO_BY_HANDLE_CLASS_FILE_ATTRIBUTE_TAG_INFO,
            ctypes.byref(info), ctypes.sizeof(info)):
        raise ErrorAccesoSeguro(
            f"No se pudieron consultar atributos del handle (WinError {ctypes.get_last_error()}).")
    return info.FileAttributes, info.ReparseTag


def _estandar(handle):
    info = _FILE_STANDARD_INFO()
    if not _api().kernel32.GetFileInformationByHandleEx(
            handle, FILE_INFO_BY_HANDLE_CLASS_FILE_STANDARD_INFO,
            ctypes.byref(info), ctypes.sizeof(info)):
        raise ErrorAccesoSeguro(
            f"No se pudo consultar FILE_STANDARD_INFO (WinError {ctypes.get_last_error()}).")
    return info


def _identidad(handle):
    info = _BY_HANDLE_FILE_INFORMATION()
    if not _api().kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise ErrorAccesoSeguro(
            f"No se pudo consultar la identidad del archivo (WinError {ctypes.get_last_error()}).")
    return (info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow)


def _verificar_no_reparse(handle):
    atributos, _ = _atributos(handle)
    if atributos & FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("El objeto abierto es un enlace, junction o reparse point.")


def _verificar_directorio(handle):
    _verificar_no_reparse(handle)
    if not _estandar(handle).Directory:
        raise ValueError("El objeto abierto no es un directorio.")


def _verificar_archivo_regular(handle, *, permitir_enlaces=False):
    _verificar_no_reparse(handle)
    info = _estandar(handle)
    if info.Directory:
        raise ValueError("El objeto abierto es un directorio, no un archivo.")
    if not permitir_enlaces and info.NumberOfLinks != 1:
        raise ValueError("El archivo tiene enlaces físicos; no se permite para datos del sistema.")


def _ruta_final(handle):
    buffer = ctypes.create_unicode_buffer(32768)
    largo = _api().kernel32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
    if not largo or largo >= len(buffer):
        raise ErrorAccesoSeguro(
            f"No se pudo consultar la ruta final del handle (WinError {ctypes.get_last_error()}).")
    ruta = buffer.value
    if ruta.startswith("\\\\?\\"):
        ruta = ruta[4:]
    return os.path.abspath(os.path.normpath(ruta))


def _verificar_ruta_final(handle, esperada):
    actual = os.path.normcase(_ruta_final(handle))
    objetivo = os.path.normcase(os.path.abspath(os.path.normpath(str(esperada))))
    if actual != objetivo:
        raise ErrorAccesoSeguro("La ruta final del handle no coincide con el destino solicitado.")


def _envolver(handle, modo):
    """Transfiere la propiedad del handle a un objeto de archivo de Python."""
    import msvcrt
    if modo == "rb":
        flags = os.O_RDONLY | os.O_BINARY
    elif modo == "ab":
        flags = os.O_WRONLY | os.O_APPEND | os.O_BINARY
    elif modo == "wb":
        flags = os.O_WRONLY | os.O_BINARY
    elif modo == "r+b":
        flags = os.O_RDWR | os.O_BINARY
    else:
        raise ValueError(f"Modo de archivo no soportado: {modo}")
    valor = handle.value
    if not valor:
        raise ErrorAccesoSeguro("Handle inválido para envolver.")
    descriptor = msvcrt.open_osfhandle(valor, flags)
    # open_osfhandle toma la propiedad: no cerrar el handle original.
    handle.value = None
    return os.fdopen(descriptor, modo, closefd=True)


def _escribir_handle(handle, datos):
    if not datos:
        return
    offset = 0
    while offset < len(datos):
        bloque = datos[offset:]
        buf = ctypes.create_string_buffer(bloque, len(bloque))
        escritos = ctypes.c_uint32()
        if not _api().kernel32.WriteFile(
                handle, ctypes.cast(buf, ctypes.c_void_p), len(bloque),
                ctypes.byref(escritos), None):
            raise ErrorAccesoSeguro(
                f"WriteFile falló (WinError {ctypes.get_last_error()}).")
        if escritos.value == 0:
            raise ErrorAccesoSeguro("WriteFile no escribió datos.")
        offset += escritos.value


def _fsync_handle(handle):
    if not _api().kernel32.FlushFileBuffers(handle):
        raise ErrorAccesoSeguro(
            f"FlushFileBuffers falló (WinError {ctypes.get_last_error()}).")


def _renombrar_handle(handle, padre, nombre_nuevo, *, reemplazar=False):
    _nombre_simple(nombre_nuevo)
    nombre = nombre_nuevo.encode("utf-16-le")
    offset = _FILE_RENAME_INFORMATION.FileName.offset
    tamano = offset + len(nombre)
    buffer = ctypes.create_string_buffer(tamano)
    ctypes.c_ubyte.from_buffer(buffer, 0).value = 1 if reemplazar else 0
    # Resolver el nombre relativo al directorio que sigue fijado por handle.
    valor_padre = getattr(padre, "value", padre)
    ctypes.c_void_p.from_buffer(
        buffer, _FILE_RENAME_INFORMATION.RootDirectory.offset).value = valor_padre
    ctypes.c_uint32.from_buffer(
        buffer, _FILE_RENAME_INFORMATION.FileNameLength.offset).value = len(nombre)
    buffer[offset:offset + len(nombre)] = nombre
    iosb = _IO_STATUS_BLOCK()
    status = _api().ntdll.NtSetInformationFile(
        handle, ctypes.byref(iosb), ctypes.cast(buffer, ctypes.c_void_p),
        tamano, FILE_RENAME_INFORMATION_CLASS)
    if status < 0:
        raise _error_desde_status(status, f"Renombrar a {nombre_nuevo!r}")


def _eliminar_handle(handle):
    info = _FILE_DISPOSITION_INFO(1)
    if not _api().kernel32.SetFileInformationByHandle(
            handle, FILE_DISPOSITION_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)):
        codigo = ctypes.get_last_error()
        if codigo in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
            raise FileNotFoundError("El objeto ya no existe.")
        raise ErrorAccesoSeguro(f"No se pudo eliminar por handle (WinError {codigo}).")


@dataclass(frozen=True)
class IdentidadArchivo:
    volumen: int
    indice_alto: int
    indice_bajo: int

    @classmethod
    def desde_handle(cls, handle):
        return cls(*_identidad(handle))


class DirectorioFijado:
    """Directorio abierto desde la raíz del volumen y retenido por handle.

    Mientras el objeto esté abierto, el directorio no puede renombrarse ni
    borrarse (no se comparte ``FILE_SHARE_DELETE``). Los hijos se crean y abren
    relativos a este handle, sin volver a resolver el nombre absoluto.
    """

    def __init__(self, ruta, *, crear=False, sid_operador=None):
        self.ruta = Path(ruta)
        self._handles = []
        self._handle = None
        self._cerrado = False
        self._cierre_lock = threading.Lock()
        self._creado = False
        self._abrir(crear=crear, sid_operador=sid_operador)

    # -- Construcción ---------------------------------------------------------
    def _abrir(self, *, crear, sid_operador):
        target = self.ruta
        if not target.is_absolute() or not target.drive or str(target).startswith("\\\\"):
            raise ErrorAccesoSeguro("La ruta segura debe ser absoluta en un volumen local con letra.")
        if target == target.parent:
            raise ErrorAccesoSeguro("No se admite la raíz de una unidad como destino.")
        api = _api()
        raiz_texto = "\\\\?\\" + target.drive + "\\"
        raiz = api.kernel32.CreateFileW(
            raiz_texto, FILE_READ_ATTRIBUTES | FILE_TRAVERSE | FILE_LIST_DIRECTORY,
            SHARE_SIN_BORRADO, None, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_OPEN_REPARSE_POINT, None)
        invalido = ctypes.c_void_p(-1).value
        if not raiz or raiz == invalido:
            codigo = ctypes.get_last_error()
            if codigo in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
                raise FileNotFoundError(f"No se pudo fijar la raíz del volumen: {codigo}.")
            raise PermissionError(f"No se pudo fijar la raíz del volumen (WinError {codigo}).")
        handles = [raiz]
        actual = raiz
        identidad_directorio_creado = None
        try:
            _verificar_directorio(actual)
            partes = target.parts[1:]
            for indice, componente in enumerate(partes):
                if componente in {"", ".", ".."}:
                    raise ErrorAccesoSeguro("La ruta contiene un componente ambiguo.")
                final = indice == len(partes) - 1
                if final:
                    acceso = ACCESO_DIRECTORIO
                    if crear:
                        if sid_operador:
                            with _descriptor_seguro(sid_operador) as descriptor:
                                hijo, info = _nt_abrir(
                                    actual, componente, acceso=acceso, disposicion=FILE_OPEN_IF,
                                    opciones=OPCIONES_DIRECTORIO, compartir=SHARE_SIN_BORRADO,
                                    descriptor=descriptor)
                        else:
                            hijo, info = _nt_abrir(
                                actual, componente, acceso=acceso, disposicion=FILE_OPEN_IF,
                                opciones=OPCIONES_DIRECTORIO, compartir=SHARE_SIN_BORRADO)
                        self._creado = info == 2  # FILE_CREATED
                    else:
                        hijo, _ = _nt_abrir(
                            actual, componente, acceso=acceso, disposicion=FILE_OPEN,
                            opciones=OPCIONES_DIRECTORIO, compartir=SHARE_SIN_BORRADO)
                else:
                    hijo, _ = _nt_abrir(
                        actual, componente, acceso=ACCESO_DIRECTORIO_INTERMEDIO,
                        disposicion=FILE_OPEN, opciones=OPCIONES_DIRECTORIO,
                        compartir=SHARE_SIN_BORRADO)
                handles.append(hijo)
                if final and self._creado:
                    identidad_directorio_creado = IdentidadArchivo.desde_handle(hijo)
                _verificar_directorio(hijo)
                actual = hijo
            _verificar_ruta_final(actual, target)
            self._handles = handles
            self._handle = actual
        except Exception:
            if self._creado and identidad_directorio_creado is not None and len(handles) >= 2:
                hijo = None
                try:
                    hijo, _ = _nt_abrir(
                        handles[-2], target.name, acceso=ACCESO_RENOMBRAR,
                        disposicion=FILE_OPEN, opciones=OPCIONES_DIRECTORIO,
                        compartir=SHARE_SIN_BORRADO)
                    _verificar_directorio(hijo)
                    if IdentidadArchivo.desde_handle(hijo) == identidad_directorio_creado:
                        _eliminar_handle(hijo)
                except Exception:
                    logger.warning(
                        "No se pudo retirar el directorio recién creado; identidad no verificable",
                        exc_info=True)
                finally:
                    if hijo is not None:
                        try:
                            _cerrar(hijo)
                        except Exception:
                            logger.warning("No se pudo cerrar el handle de limpieza", exc_info=True)
            for handle in reversed(handles):
                try:
                    _cerrar(handle)
                except Exception:
                    logger.warning("No se pudo cerrar un handle durante la limpieza", exc_info=True)
            raise


    @classmethod
    def _desde_handle(cls, ruta, handle, *, padre=None):
        objeto = None
        transferido = False
        try:
            objeto = cls.__new__(cls)
            objeto._cierre_lock = threading.Lock()
            objeto.ruta = Path(ruta)
            objeto._cerrado = False
            objeto._creado = False
            objeto._padre = padre
            objeto._handles = [handle]
            transferido = True
            objeto._handle = handle
            _verificar_directorio(handle)
            _verificar_ruta_final(handle, objeto.ruta)
        except BaseException:
            # Hasta guardar el handle en _handles, el factory conserva su
            # propiedad; desde ahí la libera el objeto. En ambos casos el
            # llamador recibe una excepción y no debe intentar cerrarlo.
            try:
                if transferido:
                    objeto.cerrar()
                else:
                    _cerrar(handle)
            except Exception:
                logger.warning("No se pudo cerrar el handle de subdirectorio no validado", exc_info=True)
            raise
        return objeto

    # -- Ciclo de vida --------------------------------------------------------
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.cerrar()
        return False

    def cerrar(self):
        # Extraer la propiedad bajo lock y cerrar fuera de él: los cierres
        # nativos no mantienen el lock ni bloquean otros accesos al objeto.
        with self._cierre_lock:
            if self._cerrado:
                return
            self._cerrado = True
            handles, self._handles = self._handles, []
            self._handle = None
        error = None
        for handle in reversed(handles):
            try:
                _cerrar(handle)
            except Exception as exc:  # conservar el primer fallo sin ocultar cierres
                if error is None:
                    error = exc
        if error is not None:
            raise error

    @property
    def handle(self):
        if self._cerrado or self._handle is None:
            raise ErrorAccesoSeguro("El directorio fijado ya está cerrado.")
        return self._handle

    @property
    def creado(self):
        return self._creado

    @property
    def identidad(self):
        return IdentidadArchivo.desde_handle(self.handle)

    # -- Hijos ----------------------------------------------------------------
    def ruta_de(self, nombre):
        _nombre_simple(nombre)
        return self.ruta / nombre

    def abrir_subdirectorio(self, nombre, *, crear=False, exclusivo=False, sid_operador=None):
        _nombre_simple(nombre)
        api = _api()
        disposicion = FILE_CREATE if exclusivo else (FILE_OPEN_IF if crear else FILE_OPEN)
        if (crear or exclusivo) and sid_operador:
            with _descriptor_seguro(sid_operador) as descriptor:
                hijo, info = _nt_abrir(
                    self.handle, nombre, acceso=ACCESO_DIRECTORIO,
                    disposicion=disposicion, opciones=OPCIONES_DIRECTORIO,
                    compartir=SHARE_SIN_BORRADO, descriptor=descriptor)
        else:
            hijo, info = _nt_abrir(
                self.handle, nombre, acceso=ACCESO_DIRECTORIO,
                disposicion=disposicion,
                opciones=OPCIONES_DIRECTORIO, compartir=SHARE_SIN_BORRADO)
        try:
            _verificar_directorio(hijo)
            _verificar_ruta_final(hijo, self.ruta_de(nombre))
        except Exception:
            if info == 2:
                try:
                    _eliminar_handle(hijo)
                except Exception:
                    logger.warning("No se pudo eliminar el subdirectorio recién creado", exc_info=True)
            _cerrar(hijo)
            raise
        objeto = self._desde_handle(self.ruta_de(nombre), hijo, padre=self)
        objeto._creado = info == 2
        return objeto

    def eliminar_subdirectorio(self, nombre, *, identidad_esperada=None):
        _nombre_simple(nombre)
        handle, _ = _nt_abrir(self.handle, nombre, acceso=ACCESO_RENOMBRAR,
                              disposicion=FILE_OPEN, opciones=OPCIONES_DIRECTORIO,
                              compartir=SHARE_SIN_BORRADO)
        try:
            _verificar_directorio(handle)
            if identidad_esperada is not None and IdentidadArchivo.desde_handle(handle) != identidad_esperada:
                raise ErrorAccesoSeguro("La identidad del directorio cambió antes de eliminarlo.")
            _eliminar_handle(handle)
        finally:
            _cerrar(handle)

    def _abrir_handle(self, nombre, *, acceso, crear=False, disposicion=None,
                      opciones=OPCIONES_ARCHIVO, compartir=SHARE_SIN_BORRADO):
        _nombre_simple(nombre)
        handle, _ = _nt_abrir(
            self.handle, nombre, acceso=acceso, crear=crear, disposicion=disposicion,
            opciones=opciones, compartir=compartir)
        try:
            _verificar_archivo_regular(handle)
        except Exception:
            _cerrar(handle)
            raise
        return handle

    def abrir_lectura(self, nombre, *, permitir_escritura=True):
        """Abre un archivo para lectura y lo mantiene fijado (bloquea reemplazo)."""
        compartir = SHARE_SIN_BORRADO if permitir_escritura else SHARE_SOLO_LECTURA
        handle = self._abrir_handle(
            nombre, acceso=ACCESO_LECTURA, disposicion=FILE_OPEN, compartir=compartir)
        try:
            return _envolver(handle, "rb")
        except Exception:
            _cerrar(handle)
            raise

    def abrir_escritura(self, nombre, *, crear=False, agregar=False, renombrable=True,
                        exclusivo=False, lectura=False):
        """Abre/crea un archivo para escritura.

        ``renombrable=False`` omite ``DELETE`` para que varios procesos puedan
        abrir el mismo archivo de control y coordinarse con un bloqueo de
        rango; el archivo sigue sin poder sustituirse mientras esté abierto.
        """
        acceso = ACCESO_ESCRITURA_RENOMBRAR if renombrable else ACCESO_ESCRITURA
        if lectura:
            acceso |= FILE_READ_DATA
        handle = self._abrir_handle(
            nombre, acceso=acceso,
            disposicion=FILE_CREATE if exclusivo else (FILE_OPEN_IF if crear else FILE_OPEN))
        try:
            return _envolver(handle, "ab" if agregar else ("r+b" if lectura else "wb"))
        except Exception:
            _cerrar(handle)
            raise

    def crear_exclusivo(self, nombre, *, escribible=False):
        """Crea un archivo nuevo de forma exclusiva y devuelve su handle.

        Con ``escribible=False`` el handle solo permite lectura de datos y
        atributos; SQLite puede abrir el archivo por nombre mientras el handle
        impide renombrarlo o borrarlo. Con ``escribible=True`` el handle
        permite escribir y renombrar el propio archivo.
        """
        acceso = ACCESO_ESCRITURA_RENOMBRAR if escribible else ACCESO_LECTURA
        return self._abrir_handle(nombre, acceso=acceso, disposicion=FILE_CREATE)

    def escribir_exclusivo(self, nombre, datos):
        """Crea un archivo nuevo, escribe ``datos`` y devuelve su identidad.

        El handle se cierra al terminar; la identidad permite verificar después
        que el archivo publicado es el mismo objeto que se escribió.
        """
        handle = self.crear_exclusivo(nombre, escribible=True)
        identidad = IdentidadArchivo.desde_handle(handle)
        try:
            _escribir_handle(handle, datos)
            _fsync_handle(handle)
            return IdentidadArchivo.desde_handle(handle)
        except Exception:
            try:
                if IdentidadArchivo.desde_handle(handle) == identidad:
                    _eliminar_handle(handle)
            except Exception:
                logger.warning("No se pudo limpiar el archivo exclusivo tras un error", exc_info=True)
            raise
        finally:
            _cerrar(handle)

    def escribir_desde(self, nombre, entrada, *, tamano_bloque=1024 * 1024):
        """Crea un archivo nuevo y copia el contenido de ``entrada`` por handle."""
        handle = self.crear_exclusivo(nombre, escribible=True)
        identidad = IdentidadArchivo.desde_handle(handle)
        try:
            while True:
                bloque = entrada.read(tamano_bloque)
                if not bloque:
                    break
                _escribir_handle(handle, bloque)
            _fsync_handle(handle)
            identidad = IdentidadArchivo.desde_handle(handle)
        except Exception:
            try:
                if IdentidadArchivo.desde_handle(handle) == identidad:
                    _eliminar_handle(handle)
            except Exception:
                logger.warning("No se pudo limpiar el archivo exclusivo tras un error", exc_info=True)
            raise
        finally:
            _cerrar(handle)
        return identidad

    @contextmanager
    def pin_lectura(self, nombre, *, permitir_escritura=True):
        """Mantiene abierto un handle de datos y su política de compartición."""
        compartir = SHARE_SIN_BORRADO if permitir_escritura else SHARE_SOLO_LECTURA
        handle = self._abrir_handle(
            nombre, acceso=ACCESO_LECTURA, disposicion=FILE_OPEN, compartir=compartir)
        identidad = IdentidadArchivo.desde_handle(handle)
        try:
            yield handle, identidad
        finally:
            _cerrar(handle)

    def existe(self, nombre):
        _nombre_simple(nombre)
        try:
            handle, _ = _nt_abrir(self.handle, nombre,
                                  acceso=FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                                  disposicion=FILE_OPEN, opciones=OPCIONES_ARCHIVO,
                                  compartir=SHARE_SIN_BORRADO)
        except FileNotFoundError:
            return False
        except NotADirectoryError:
            # Un directorio con el mismo nombre también "existe".
            return True
        _cerrar(handle)
        return True

    def eliminar(self, nombre, *, identidad_esperada=None):
        _nombre_simple(nombre)
        try:
            handle = self._abrir_handle(nombre, acceso=ACCESO_RENOMBRAR, disposicion=FILE_OPEN)
        except FileNotFoundError:
            return False
        try:
            if identidad_esperada is not None:
                actual = IdentidadArchivo.desde_handle(handle)
                if actual != identidad_esperada:
                    raise ErrorAccesoSeguro(
                        "El archivo cambió de identidad antes de eliminarlo; se abortó la operación.")
            _eliminar_handle(handle)
        finally:
            _cerrar(handle)
        return True

    def renombrar(self, origen, destino, *, reemplazar=False, identidad_esperada=None):
        _nombre_simple(origen)
        _nombre_simple(destino)
        handle = self._abrir_handle(origen, acceso=ACCESO_RENOMBRAR, disposicion=FILE_OPEN)
        try:
            if identidad_esperada is not None:
                actual = IdentidadArchivo.desde_handle(handle)
                if actual != identidad_esperada:
                    raise ErrorAccesoSeguro(
                        "El archivo cambió de identidad antes de renombrarlo; se abortó la operación.")
            identidad_antes = IdentidadArchivo.desde_handle(handle)
            _renombrar_handle(handle, self.handle, destino, reemplazar=reemplazar)
            _verificar_ruta_final(handle, self.ruta_de(destino))
            if IdentidadArchivo.desde_handle(handle) != identidad_antes:
                raise ErrorAccesoSeguro("La identidad cambió al publicar el archivo.")
        finally:
            _cerrar(handle)

    def escribir_atomico(self, nombre, datos, *, reemplazar=False):
        """Escribe ``datos`` en un provisional exclusivo y lo publica por handle."""
        provisional = f".{nombre}.{uuid.uuid4().hex}.tmp"
        handle = self.crear_exclusivo(provisional, escribible=True)
        try:
            _escribir_handle(handle, datos)
            _fsync_handle(handle)
            _renombrar_handle(handle, self.handle, nombre, reemplazar=reemplazar)
            _verificar_ruta_final(handle, self.ruta_de(nombre))
        except Exception:
            try:
                _eliminar_handle(handle)
            except Exception:
                pass
            raise
        finally:
            _cerrar(handle)
        return self.ruta_de(nombre)

    def listar(self):
        """Nombres del directorio enumerados directamente por su handle fijado."""
        iosb = _IO_STATUS_BLOCK()
        tamano = 65536
        buf = ctypes.create_string_buffer(tamano)
        nombres = []
        reiniciar = 1
        STATUS_NO_MORE_FILES = 0x80000006
        while True:
            status = _api().ntdll.NtQueryDirectoryFile(
                self.handle, None, None, None, ctypes.byref(iosb),
                ctypes.cast(buf, ctypes.c_void_p), tamano, 1, 0, None, reiniciar)
            reiniciar = 0
            u_status = status & 0xFFFFFFFF
            if u_status == STATUS_NO_MORE_FILES:
                break
            if status < 0:
                raise _error_desde_status(status, "NtQueryDirectoryFile")
            if iosb.Information == 0:
                break
            offset = 0
            while True:
                next_offset = ctypes.c_uint32.from_buffer(buf, offset).value
                fn_len = ctypes.c_uint32.from_buffer(buf, offset + 60).value
                fn_bytes = bytes(buf[offset + 64 : offset + 64 + fn_len])
                nombre = fn_bytes.decode("utf-16-le")
                if nombre not in (".", ".."):
                    nombres.append(nombre)
                if next_offset == 0:
                    break
                offset += next_offset
        return sorted(nombres)


@contextmanager
def _descriptor_seguro(sid_operador):
    """Construye la DACL T1 reutilizando el núcleo T1-B."""
    from .preparacion_owner_ba import Win32SecurityApi
    api = Win32SecurityApi()
    with api._descriptor(sid_operador) as descriptor:
        yield descriptor


class DirectorioPortableWindows(DirectorioFijado):
    """Pin a portable profile rooted in a normal user's protected folders.

    Windows can deny opening a user's profile directory handle while allowing
    access to descendants. This mode opens and pins the exact profile root,
    validates the full path before and after opening, rejects every reparse
    component, and performs child operations relative to the retained root
    handle. The database file itself is separately held during SQLite access.
    """

    def _abrir(self, *, crear, sid_operador):
        target = self.ruta
        if not target.is_absolute() or not target.drive or str(target).startswith("\\\\"):
            raise ErrorAccesoSeguro("La ruta portable debe ser absoluta en un volumen local.")
        if target == target.parent:
            raise ErrorAccesoSeguro("No se admite la raíz de una unidad como perfil portable.")
        for parte in reversed((target, *target.parents)):
            try:
                info = parte.lstat()
            except FileNotFoundError:
                continue
            if (parte.is_symlink() or getattr(info, "st_reparse_tag", 0)
                    or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
                    or (hasattr(parte, "is_junction") and parte.is_junction())):
                raise ValueError("La ruta portable contiene un reparse point.")
        if crear and not target.exists():
            target.mkdir()
            self._creado = True
        api = _api()
        invalido = ctypes.c_void_p(-1).value
        handle = api.kernel32.CreateFileW(
            "\\\\?\\" + str(target), ACCESO_DIRECTORIO, SHARE_SIN_BORRADO,
            None, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_OPEN_REPARSE_POINT, None)
        if not handle or handle == invalido:
            codigo = ctypes.get_last_error()
            if codigo in (ERROR_FILE_NOT_FOUND, ERROR_PATH_NOT_FOUND):
                raise FileNotFoundError(f"No existe el perfil portable (WinError {codigo}).")
            raise PermissionError(f"No se pudo fijar el perfil portable (WinError {codigo}).")
        try:
            _verificar_directorio(handle)
            _verificar_ruta_final(handle, target)
            for parte in reversed((target, *target.parents)):
                info = parte.lstat()
                if (parte.is_symlink() or getattr(info, "st_reparse_tag", 0)
                        or getattr(info, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
                        or (hasattr(parte, "is_junction") and parte.is_junction())):
                    raise ValueError("La ruta portable cambió y contiene un reparse point.")
            self._handle = handle
            self._handles = [handle]
        except Exception:
            _cerrar(handle)
            raise



class _DirectorioFijadoPortatil:
    """Implementación de respaldo para sistemas no Windows (sin garantías de handle)."""

    def __init__(self, ruta, *, crear=False, exclusivo=False, sid_operador=None):
        self.ruta = Path(ruta)
        self._creado = False
        self._identidad_creado = None
        if exclusivo:
            os.mkdir(self.ruta)
            self._creado = True
            self._identidad_creado = self._identidad_de_stat(os.lstat(self.ruta))
        elif crear:
            try:
                os.mkdir(self.ruta)
                self._creado = True
                self._identidad_creado = self._identidad_de_stat(os.lstat(self.ruta))
            except FileExistsError:
                self._creado = False
        try:
            self._verificar()
        except Exception:
            if self._creado:
                try:
                    st = os.lstat(self.ruta)
                    if self._identidad_de_stat(st) == self._identidad_creado:
                        self.ruta.rmdir()
                except OSError:
                    pass
            raise
        self._cerrado = False

    @staticmethod
    def _identidad_de_stat(st):
        return IdentidadArchivo(int(st.st_dev), int(st.st_ino) >> 32, int(st.st_ino) & 0xffffffff)


    def _verificar(self):
        import stat as stat_module
        st = self.ruta.lstat()
        if (getattr(st, "st_reparse_tag", 0) != 0
                or (getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                or self.ruta.is_symlink()):
            raise ValueError("El directorio es un enlace o reparse point.")
        if not stat_module.S_ISDIR(st.st_mode):
            raise ValueError("La ruta no es un directorio.")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.cerrar()
        return False

    def cerrar(self):
        self._cerrado = True

    @property
    def creado(self):
        return self._creado

    @property
    def identidad(self):
        st = os.lstat(self.ruta)
        return IdentidadArchivo(int(st.st_dev), int(st.st_ino) >> 32, int(st.st_ino) & 0xffffffff)

    def ruta_de(self, nombre):
        _nombre_simple(nombre)
        return self.ruta / nombre

    def abrir_subdirectorio(self, nombre, *, crear=False, exclusivo=False, sid_operador=None):
        return _DirectorioFijadoPortatil(
            self.ruta_de(nombre), crear=crear, exclusivo=exclusivo)

    def eliminar_subdirectorio(self, nombre, *, identidad_esperada=None):
        ruta = self.ruta_de(nombre)
        st = os.lstat(ruta)
        actual = IdentidadArchivo(int(st.st_dev), int(st.st_ino) >> 32, int(st.st_ino) & 0xffffffff)
        if identidad_esperada is not None and actual != identidad_esperada:
            raise ErrorAccesoSeguro("La identidad del directorio cambió antes de eliminarlo.")
        ruta.rmdir()

    def abrir_lectura(self, nombre, *, permitir_escritura=True):
        _nombre_simple(nombre)
        # La rama portátil no puede impedir escrituras concurrentes con share
        # modes; el parámetro conserva el contrato, pero no aporta esa garantía.
        descriptor = os.open(self.ruta_de(nombre), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            st = os.fstat(descriptor)
            import stat as stat_module
            if not stat_module.S_ISREG(st.st_mode):
                raise ValueError("El objeto no es un archivo regular.")
            if getattr(st, 'st_nlink', 1) != 1:
                raise ValueError("No se admiten archivos con enlaces físicos.")
            return os.fdopen(descriptor, "rb")
        except Exception:
            os.close(descriptor)
            raise

    def abrir_escritura(self, nombre, *, crear=False, agregar=False, renombrable=True, exclusivo=False):
        _nombre_simple(nombre)
        archivo = self.ruta_de(nombre)
        flags = os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        if exclusivo:
            flags |= os.O_CREAT | os.O_EXCL
        elif crear:
            flags |= os.O_CREAT
        if agregar:
            flags |= os.O_APPEND
        descriptor = os.open(archivo, flags, 0o600)
        st = os.fstat(descriptor)
        import stat as stat_module
        if not stat_module.S_ISREG(st.st_mode):
            os.close(descriptor)
            raise ValueError("El objeto no es un archivo regular.")
        if getattr(st, 'st_nlink', 1) != 1:
            os.close(descriptor)
            raise ValueError("No se admiten archivos con enlaces físicos.")
        return os.fdopen(descriptor, "ab" if agregar else "wb")

    def crear_exclusivo(self, nombre, *, escribible=False):
        """Crea un archivo nuevo de forma exclusiva y devuelve su descriptor."""
        archivo = self.ruta_de(nombre)
        flags = os.O_CREAT | os.O_EXCL | (os.O_RDWR if escribible else os.O_RDONLY)
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        descriptor = os.open(archivo, flags, 0o600)
        return descriptor

    def escribir_exclusivo(self, nombre, datos):
        archivo = self.ruta_de(nombre)
        identidad = None
        try:
            with archivo.open('xb') as salida:
                identidad = identidad_handle(salida.fileno())
                salida.write(datos)
                salida.flush()
                os.fsync(salida.fileno())
                return identidad_handle(salida.fileno())
        except Exception:
            if identidad is not None:
                try:
                    self.eliminar(nombre, identidad_esperada=identidad)
                except Exception:
                    logger.warning("No se pudo limpiar el archivo exclusivo tras un error", exc_info=True)
            raise

    def escribir_desde(self, nombre, entrada, *, tamano_bloque=1024 * 1024):
        import shutil
        identidad = None
        try:
            archivo = self.ruta_de(nombre)
            with archivo.open('xb') as salida:
                identidad = identidad_handle(salida.fileno())
                shutil.copyfileobj(entrada, salida, tamano_bloque)
                salida.flush()
                os.fsync(salida.fileno())
                return identidad_handle(salida.fileno())
        except Exception:
            if identidad is not None:
                try:
                    self.eliminar(nombre, identidad_esperada=identidad)
                except Exception:
                    logger.warning("No se pudo limpiar el archivo exclusivo tras un error", exc_info=True)
            raise

    @contextmanager
    def pin_lectura(self, nombre, *, permitir_escritura=True):
        with self.abrir_lectura(nombre, permitir_escritura=permitir_escritura) as f:
            yield f.fileno(), identidad_handle(f.fileno())

    def existe(self, nombre):
        try:
            os.lstat(self.ruta_de(nombre))
            return True
        except FileNotFoundError:
            return False

    def eliminar(self, nombre, *, identidad_esperada=None):
        ruta = self.ruta_de(nombre)
        try:
            st = os.lstat(ruta)
            actual = IdentidadArchivo(int(st.st_dev), int(st.st_ino) >> 32, int(st.st_ino) & 0xffffffff)
            if identidad_esperada is not None and actual != identidad_esperada:
                raise ErrorAccesoSeguro("La identidad cambió antes de eliminar el archivo.")
            ruta.unlink()
            return True
        except FileNotFoundError:
            return False

    def renombrar(self, origen, destino, *, reemplazar=False, identidad_esperada=None):
        origen_ruta = self.ruta_de(origen)
        destino_ruta = self.ruta_de(destino)
        st = os.lstat(origen_ruta)
        actual = self._identidad_de_stat(st)
        if identidad_esperada is not None and actual != identidad_esperada:
            raise ErrorAccesoSeguro("La identidad cambió antes de renombrar el archivo.")
        if reemplazar:
            os.replace(origen_ruta, destino_ruta)
        else:
            os.link(origen_ruta, destino_ruta, follow_symlinks=False)
            try:
                os.unlink(origen_ruta)
            except Exception:
                try:
                    destino_st = os.lstat(destino_ruta)
                    if self._identidad_de_stat(destino_st) == actual:
                        os.unlink(destino_ruta)
                except OSError:
                    pass
                raise
        st_final = os.lstat(destino_ruta)
        if self._identidad_de_stat(st_final) != actual:
            try:
                st_final = os.lstat(destino_ruta)
                if self._identidad_de_stat(st_final) == actual:
                    os.unlink(destino_ruta)
            except OSError:
                logger.warning("Quedó un nombre publicado con identidad desconocida: %s", destino)
            raise ErrorAccesoSeguro("La identidad cambió al publicar el archivo.")

    def escribir_atomico(self, nombre, datos, *, reemplazar=False):
        destino = self.ruta_de(nombre)
        provisional = self.ruta / f".{nombre}.{uuid.uuid4().hex}.tmp"
        with provisional.open("xb") as archivo:
            archivo.write(datos)
            archivo.flush()
            os.fsync(archivo.fileno())
        if reemplazar:
            os.replace(provisional, destino)
        else:
            os.link(provisional, destino, follow_symlinks=False)
            provisional.unlink()
        return destino

    def listar(self):
        # Portátil: enumeración por ruta; esta implementación no ofrece el
        # anclaje de NtQueryDirectoryFile disponible en Windows.
        with os.scandir(self.ruta) as entradas:
            return [entrada.name for entrada in entradas]


def fijar_directorio(ruta, *, crear=False, sid_operador=None):
    """Devuelve un context manager que fija ``ruta`` por handle."""
    if _es_windows():
        if _PORTABLE_ACTIVO:
            return DirectorioPortableWindows(ruta, crear=crear, sid_operador=sid_operador)
        return DirectorioFijado(ruta, crear=crear, sid_operador=sid_operador)
    if (getattr(sys, "frozen", False)
            or os.environ.get("DJANGO_SETTINGS_MODULE") == "config.settings.produccion"):
        raise ErrorAccesoSeguro(
            "La implementación portátil no está habilitada en producción; "
            "se requieren las garantías nativas de Windows.")
    return _DirectorioFijadoPortatil(ruta, crear=crear, sid_operador=sid_operador)


def fijar_directorio_portable(ruta, *, crear=False):
    """Explicit portable-only pin used before the application session starts."""
    if not _es_windows():
        raise ErrorAccesoSeguro("Los perfiles portables solo se admiten en Windows.")
    return DirectorioPortableWindows(ruta, crear=crear)


# --- Helpers de ruta completa -------------------------------------------------
def _padre_y_nombre(ruta):
    ruta = Path(ruta)
    if not ruta.is_absolute() or ruta == ruta.parent:
        raise ErrorAccesoSeguro("Se requiere una ruta absoluta con nombre de archivo.")
    return ruta.parent, ruta.name


def abrir_archivo_seguro(ruta, modo="rb"):
    """Abre un archivo fijando su directorio padre y verificando el handle."""
    padre, nombre = _padre_y_nombre(ruta)
    with fijar_directorio(padre) as directorio:
        if modo == "rb":
            return directorio.abrir_lectura(nombre)
        if modo in ("wb", "ab"):
            return directorio.abrir_escritura(nombre, crear=True, agregar=(modo == "ab"))
        raise ValueError(f"Modo no soportado: {modo}")


def crear_archivo_exclusivo_seguro(ruta, *, escribible=False):
    padre, nombre = _padre_y_nombre(ruta)
    with fijar_directorio(padre) as directorio:
        return directorio.crear_exclusivo(nombre, escribible=escribible)


def escribir_atomico_seguro(ruta, datos, *, reemplazar=False):
    padre, nombre = _padre_y_nombre(ruta)
    with fijar_directorio(padre) as directorio:
        return directorio.escribir_atomico(nombre, datos, reemplazar=reemplazar)


def eliminar_seguro(ruta):
    padre, nombre = _padre_y_nombre(ruta)
    with fijar_directorio(padre) as directorio:
        return directorio.eliminar(nombre)


def renombrar_seguro(origen, destino, *, reemplazar=False):
    origen = Path(origen)
    destino = Path(destino)
    if os.path.normcase(str(origen.parent)) != os.path.normcase(str(destino.parent)):
        raise ErrorAccesoSeguro("El renombrado seguro exige el mismo directorio padre.")
    with fijar_directorio(origen.parent) as directorio:
        directorio.renombrar(origen.name, destino.name, reemplazar=reemplazar)


def existe_seguro(ruta):
    padre, nombre = _padre_y_nombre(ruta)
    try:
        with fijar_directorio(padre) as directorio:
            return directorio.existe(nombre)
    except FileNotFoundError:
        return False


# --- Logging seguro -----------------------------------------------------------
class HandlerRotativoSeguro(logging.handlers.RotatingFileHandler):
    """``RotatingFileHandler`` que fija el directorio y rota por handle.

    El archivo activo se abre con acceso de escritura y ``DELETE`` sin compartir
    borrado. El handle se conserva mientras el stream está abierto, de modo que
    el archivo no puede sustituirse. La rotación usa ``NtSetInformationFile``
    relativo al handle del directorio fijado.
    """

    def __init__(self, filename, mode="a", maxBytes=0, backupCount=0,
                 encoding=None, delay=False, errors=None):
        self._directorio = None
        self._handle_valor = None
        self._cerrado = False
        try:
            super().__init__(filename, mode, maxBytes, backupCount, encoding, delay, errors)
        except BaseException:
            stream = getattr(self, 'stream', None)
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    logger.warning("No se pudo cerrar el stream tras fallar el constructor", exc_info=True)
            self._handle_valor = None
            directorio, self._directorio = self._directorio, None
            if directorio is not None:
                try:
                    directorio.cerrar()
                except Exception:
                    logger.warning("No se pudo cerrar el directorio tras fallar el constructor", exc_info=True)
            raise

    def _fijar_padre(self):
        if self._directorio is not None:
            return
        # fijar_directorio() adquiere el handle durante la construcción; el
        # administrador de contexto solo ofrece liberación determinista.
        self._directorio = fijar_directorio(Path(self.baseFilename).parent)

    def _abrir_stream(self):
        nombre = Path(self.baseFilename).name
        if not _es_windows():
            self._fijar_padre()
            stream = self._directorio.abrir_escritura(nombre, crear=True, agregar=True)
            try:
                return io.TextIOWrapper(
                    stream, encoding=self.encoding or "utf-8",
                    errors=self.errors or "strict", write_through=False)
            except BaseException:
                stream.close()
                raise
        self._fijar_padre()
        handle = self._directorio._abrir_handle(
            nombre, acceso=ACCESO_ESCRITURA_RENOMBRAR,
            disposicion=FILE_OPEN_IF, compartir=SHARE_SIN_BORRADO)
        crudo = None
        try:
            crudo = _envolver(handle, "ab")
            salida = io.TextIOWrapper(
                crudo, encoding=self.encoding or "utf-8",
                errors=self.errors or "strict", write_through=False)
            self._handle_valor = handle.value
            return salida
        except BaseException:
            if crudo is not None:
                try:
                    crudo.close()
                except Exception:
                    logger.warning("No se pudo cerrar el stream tras fallar su apertura", exc_info=True)
            else:
                _cerrar(handle)
            raise

    def _open(self):
        try:
            return self._abrir_stream()
        except BaseException:
            self._cerrar_directorio_fijado()
            raise

    def _cerrar_directorio_fijado(self):
        directorio, self._directorio = self._directorio, None
        if directorio is not None:
            try:
                directorio.cerrar()
            except Exception:
                logger.warning("No se pudo cerrar el directorio fijado del log", exc_info=True)

    def emit(self, record):
        if self.stream is None:
            self.stream = self._open()
        return super().emit(record)

    def close(self):
        if self._cerrado:
            return
        self._cerrado = True
        try:
            super().close()
        finally:
            self._handle_valor = None
            self._cerrar_directorio_fijado()

    def doRollover(self):
        try:
            self._hacer_rollover()
        except BaseException:
            if self.stream is not None:
                try:
                    self.stream.close()
                except Exception:
                    logger.warning("No se pudo cerrar el log tras fallar la rotación", exc_info=True)
                self.stream = None
            self._handle_valor = None
            self._cerrar_directorio_fijado()
            raise

    def _hacer_rollover(self):
        if self.stream:
            self.stream.flush()
            try:
                os.fsync(self.stream.fileno())
            except (OSError, ValueError):
                pass
        self._fijar_padre()
        nombre = Path(self.baseFilename).name
        # Si backupCount == 0, no se conservan copias históricas y el archivo se trunca.
        if self.backupCount <= 0:
            if self.stream:
                try:
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
            self._handle_valor = None
            if _es_windows():
                handle = self._directorio._abrir_handle(
                    nombre, acceso=ACCESO_ESCRITURA_RENOMBRAR,
                    disposicion=FILE_OVERWRITE, compartir=SHARE_SIN_BORRADO)
                self._handle_valor = handle.value
                crudo = _envolver(handle, "wb")
                self.stream = io.TextIOWrapper(
                    crudo, encoding=self.encoding or "utf-8",
                    errors=self.errors or "strict", write_through=False)
            else:
                stream = self._directorio.abrir_escritura(nombre, crear=True, agregar=False)
                self.stream = io.TextIOWrapper(
                    stream, encoding=self.encoding or "utf-8",
                    errors=self.errors or "strict", write_through=False)
            return

        # Rotar históricos de mayor a menor, siempre relativo al directorio fijado.
        for indice in range(self.backupCount - 1, 0, -1):
            origen = f"{nombre}.{indice}"
            destino = f"{nombre}.{indice + 1}"
            if self._directorio.existe(origen):
                self._directorio.renombrar(origen, destino, reemplazar=True)
        # El archivo activo se renombra con su propio handle (tiene DELETE en Windows),
        # sin cerrarlo ni volver a resolver el nombre.
        # En sistemas portátiles se cierra el stream antes de renombrar para permitir
        # la sustitución en plataformas o sistemas de archivos con bloqueos estrictos.
        if _es_windows() and self._handle_valor:
            _renombrar_handle(
                ctypes.c_void_p(self._handle_valor), self._directorio.handle,
                f"{nombre}.1", reemplazar=True)
            if self.stream:
                try:
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
        else:
            if self.stream:
                try:
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
            self._directorio.renombrar(nombre, f"{nombre}.1", reemplazar=True)
        self._handle_valor = None
        self.stream = self._abrir_stream()
