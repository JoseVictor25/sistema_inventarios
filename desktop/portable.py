"""Portable Windows data root and B2 credential/key envelope.

The database key is randomly generated and wrapped independently by the
operator password and recovery key. Argon2id derives both wrapping keys;
AES-256-GCM authenticates the wraps. The verifier is the authenticated wrap,
so no password or recovery secret is persisted.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import sys
from pathlib import Path

from argon2.low_level import Type, hash_secret_raw
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from . import acceso_seguro

_VERSION = 1
_KDF = {"time_cost": 3, "memory_cost": 65536, "parallelism": 2, "hash_len": 32}
_AAD_PASSWORD = b"SistemaInventarios portable B2 password v1"
_AAD_RECOVERY = b"SistemaInventarios portable B2 recovery v1"
_SENSITIVE_MAGIC = b"SIPENC1"
_PORTABLE_ACTIVE = False
_PORTABLE_ROOT: Path | None = None
_DATABASE_KEY: bytes | None = None
_DATABASE_GUARD = None


def activar_modo(root, database_key=None) -> None:
    global _PORTABLE_ACTIVE, _PORTABLE_ROOT, _DATABASE_KEY
    validated_root = validar_ruta_portable(root)
    if database_key is not None:
        if not isinstance(database_key, bytes) or len(database_key) != 32:
            raise PortableError("La llave SQLCipher debe tener 256 bits.")
        _DATABASE_KEY = database_key
    else:
        _DATABASE_KEY = None
    _PORTABLE_ROOT = validated_root
    _PORTABLE_ACTIVE = True
    acceso_seguro.activar_modo_portable()


def desactivar_modo() -> None:
    global _PORTABLE_ACTIVE, _PORTABLE_ROOT, _DATABASE_KEY, _DATABASE_GUARD
    if _DATABASE_GUARD is not None:
        _DATABASE_GUARD.close()
        _DATABASE_GUARD = None
    _PORTABLE_ACTIVE = False
    _PORTABLE_ROOT = None
    _DATABASE_KEY = None
    acceso_seguro.desactivar_modo_portable()


def modo_portable_activo() -> bool:
    return _PORTABLE_ACTIVE


def directorio_portable() -> Path:
    if not _PORTABLE_ACTIVE or _PORTABLE_ROOT is None:
        raise PortableError("No hay un perfil portable activo.")
    return _PORTABLE_ROOT


def llave_base_datos() -> bytes:
    if not _PORTABLE_ACTIVE or _DATABASE_KEY is None:
        raise PortableError("El perfil portable está bloqueado.")
    return _DATABASE_KEY


def fijar_base_datos(handle) -> None:
    global _DATABASE_GUARD
    if _DATABASE_GUARD is not None:
        _DATABASE_GUARD.close()
    _DATABASE_GUARD = handle


def liberar_fijacion_base_datos() -> None:
    global _DATABASE_GUARD
    if _DATABASE_GUARD is not None:
        _DATABASE_GUARD.close()
        _DATABASE_GUARD = None


class PortableError(ValueError):
    """Portable profile or credentials are invalid."""


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _unb64(value: str) -> bytes:
    try:
        return base64.b64decode(value.encode("ascii"), altchars=b"-_", validate=True)
    except (ValueError, UnicodeError, AttributeError) as exc:
        raise PortableError("El perfil portable está dañado.") from exc


def _derive(secret: str, salt: bytes) -> bytes:
    if not isinstance(secret, str) or len(secret) < 12:
        raise PortableError("La contraseña debe tener al menos 12 caracteres.")
    return hash_secret_raw(secret.encode("utf-8"), salt, type=Type.ID, **_KDF)


def validar_ruta_portable(ruta, *, raiz_aplicacion=None, crear=False) -> Path:
    require_platform()
    original = Path(ruta)
    if not original.is_absolute() or not original.drive or str(original).startswith("\\\\"):
        raise PortableError("La ruta portable debe ser absoluta y local, no UNC.")
    if ".." in original.parts or len(str(original)) > 240:
        raise PortableError("La ruta portable es ambigua o supera el límite seguro de longitud.")
    import ctypes
    drive_type = ctypes.windll.kernel32.GetDriveTypeW(original.drive + "\\")
    if drive_type not in (2, 3):  # removable or fixed local volume
        raise PortableError("El perfil portable requiere una unidad local fija o extraíble.")
    # Reject reparse points before resolving: resolve() alone follows them.
    for parte in reversed((original, *original.parents)):
        try:
            info = parte.lstat()
        except FileNotFoundError:
            continue
        if (parte.is_symlink() or getattr(info, "st_reparse_tag", 0)
                or getattr(info, "st_file_attributes", 0) & 0x400
                or (hasattr(parte, "is_junction") and parte.is_junction())):
            raise PortableError("La ruta portable contiene un enlace o reparse point.")
    target = original.resolve(strict=False)
    if target == target.parent:
        raise PortableError("La raíz de una unidad no puede ser la carpeta de datos.")
    protected_data_roots = {
        Path(r"C:\ProgramData").resolve(),
        Path(os.environ.get("ProgramData", r"C:\ProgramData")).resolve(),
    }
    for program_data in protected_data_roots:
        if target == program_data or target.is_relative_to(program_data):
            raise PortableError("El modo portable no puede usar ProgramData.")
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        value = os.environ.get(variable)
        if value:
            program_files = Path(value).resolve()
            if target == program_files or target.is_relative_to(program_files):
                raise PortableError("El modo portable no puede almacenar datos dentro de Program Files.")
    resource_root = Path(__file__).resolve().parent.parent
    if target == resource_root or target.is_relative_to(resource_root):
        raise PortableError("Los datos portables no pueden escribirse dentro del código o recursos.")
    if raiz_aplicacion is not None:
        root = Path(raiz_aplicacion).resolve()
        if target != root / "datos":
            raise PortableError("El modo portable usa la subcarpeta datos junto al ejecutable.")
    if crear:
        target.mkdir(parents=True, exist_ok=True)
    return target


def require_platform() -> None:
    if os.name != "nt" or sys.maxsize <= 2**32:
        raise PortableError("El modo portable requiere Windows x64.")
    version = sys.getwindowsversion()
    if version.major < 10 or (version.major == 10 and version.build < 22000):
        raise PortableError("El modo portable requiere Windows 11 build 22000 o posterior.")


def _leer_registro(root: Path) -> dict:
    with acceso_seguro.fijar_directorio_portable(root) as pin:
        with pin.abrir_lectura("operador.json", permitir_escritura=False) as handle:
            raw = handle.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise PortableError("El perfil portable excede el tamaño permitido.")
    try:
        record = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PortableError("El perfil portable está dañado.") from exc
    if record.get("version") != _VERSION or record.get("kdf") != _KDF:
        raise PortableError("Versión de perfil portable no compatible.")
    return record


def _envolver(key: bytes, secret: str, aad: bytes) -> dict:
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    wrapping = _derive(secret, salt)
    encrypted = AESGCM(wrapping).encrypt(nonce, key, aad)
    return {"salt": _b64(salt), "nonce": _b64(nonce), "wrapped": _b64(encrypted)}


def _desenvolver(envelope: dict, secret: str, aad: bytes) -> bytes:
    try:
        wrapping = _derive(secret, _unb64(envelope["salt"]))
        key = AESGCM(wrapping).decrypt(
            _unb64(envelope["nonce"]), _unb64(envelope["wrapped"]), aad)
    except InvalidTag as exc:
        raise PortableError("Credenciales incorrectas.") from exc
    except (KeyError, TypeError) as exc:
        raise PortableError("El perfil portable está dañado.") from exc
    if len(key) != 32:
        raise PortableError("El perfil portable contiene una llave inválida.")
    return key


def _guardar_registro(root: Path, record: dict, *, reemplazar: bool) -> None:
    data = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    with acceso_seguro.fijar_directorio_portable(root) as pin:
        pin.escribir_atomico("operador.json", data, reemplazar=reemplazar)


def inicializar(root, password: str) -> tuple[bytes, str]:
    root = Path(root)
    validar_ruta_portable(root)
    if (root / "operador.json").exists():
        raise PortableError("El perfil portable ya está inicializado.")
    key = secrets.token_bytes(32)
    recovery = secrets.token_urlsafe(32)
    record = {
        "version": _VERSION,
        "kdf": _KDF,
        "password_wrap": _envolver(key, password, _AAD_PASSWORD),
        "recovery_wrap": _envolver(key, recovery, _AAD_RECOVERY),
    }
    _guardar_registro(root, record, reemplazar=False)
    return key, recovery


def autenticar(root, password: str) -> bytes:
    validar_ruta_portable(root)
    record = _leer_registro(Path(root))
    return _desenvolver(record["password_wrap"], password, _AAD_PASSWORD)


def recuperar(root, recovery: str, new_password: str) -> bytes:
    root = Path(root)
    validar_ruta_portable(root)
    record = _leer_registro(root)
    key = _desenvolver(record["recovery_wrap"], recovery, _AAD_RECOVERY)
    record["password_wrap"] = _envolver(key, new_password, _AAD_PASSWORD)
    _guardar_registro(root, record, reemplazar=True)
    return key


def django_secret(db_key: bytes) -> str:
    import hashlib
    import hmac
    return base64.urlsafe_b64encode(
        hmac.new(db_key, b"SistemaInventarios Django SECRET_KEY v1", hashlib.sha512).digest()
    ).decode("ascii")


def _sensitive_key(purpose: bytes) -> bytes:
    if not _PORTABLE_ACTIVE or _DATABASE_KEY is None:
        raise PortableError("El perfil portable está cerrado para acceder a archivos protegidos.")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                info=b"SistemaInventarios portable file v1:" + purpose).derive(_DATABASE_KEY)


def cifrar_archivo_sensible(data: bytes, *, purpose=b"qr") -> bytes:
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(_sensitive_key(purpose)).encrypt(nonce, data, purpose)
    return _SENSITIVE_MAGIC + nonce + encrypted


def descifrar_archivo_sensible(data: bytes, *, purpose=b"qr") -> bytes:
    if not isinstance(data, bytes) or not data.startswith(_SENSITIVE_MAGIC) or len(data) < 35:
        raise PortableError("El archivo protegido portable tiene un formato inválido.")
    nonce, encrypted = data[7:19], data[19:]
    try:
        return AESGCM(_sensitive_key(purpose)).decrypt(nonce, encrypted, purpose)
    except InvalidTag as exc:
        raise PortableError("No se pudo autenticar el archivo protegido portable.") from exc
