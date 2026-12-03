"""Identidad e integridad local para el portable académico no firmado.

Este manifiesto no es una firma ni una autorización de release. Solo permite
que el launcher habilite el flujo portable académico de este paquete.
"""
import hashlib
import json
import os
from pathlib import Path
import stat

from . import release_gate

MANIFEST = "portable-academico-manifest.json"
MARKER = "NO_FIRMADO_NO_RELEASE.json"
LABEL = "CANDIDATO_ACADEMICO_PORTABLE_NO_FIRMADO_NO_RELEASE"
README = "PORTABLE_ACADEMICO_NO_RELEASE.txt"
_ACTIVE_ROOT = None


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def _rows(root):
    rows, folded = [], set()
    for directory, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        base = Path(directory)
        kept = []
        for name in sorted(dirnames, key=str.casefold):
            path = base / name
            info = os.lstat(path)
            if release_gate._is_reparse_stat(info) or not stat.S_ISDIR(info.st_mode):
                raise ValueError(f"Directorio no seguro en paquete portable: {path.name}")
            if base == root and name.casefold() == "datos":
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames, key=str.casefold):
            path = base / name
            relative = path.relative_to(root).as_posix()
            if relative in (MANIFEST, MARKER):
                continue
            key = relative.casefold()
            if key in folded:
                raise ValueError(f"Colision de ruta en paquete portable: {relative}")
            folded.add(key)
            info = os.lstat(path)
            if (release_gate._is_reparse_stat(info) or not stat.S_ISREG(info.st_mode)
                    or getattr(info, "st_nlink", 0) != 1):
                raise ValueError(f"Archivo no regular o redirigido en paquete: {relative}")
            rows.append(release_gate._file_manifest_row(path, relative))
    rows.sort(key=lambda row: row["path"].casefold())
    if not any(row["path"].casefold() == "sistemainventarios.exe" for row in rows):
        raise ValueError("Falta SistemaInventarios.exe en el candidato portable.")
    if any(row["path"].casefold() in {
            release_gate.MANIFEST_NAME.casefold(),
            release_gate.AUTHORIZATION_NAME.casefold(),
            release_gate.PREPARATION_HELPER_NAME.casefold(),
            "preparadordatos_lab_no_entregar.exe"} for row in rows):
        raise ValueError("El candidato portable no puede incluir artefactos de release o T1-B.")
    return rows


def write_candidate(candidate):
    root = release_gate._validated_package_root(candidate)
    if any((root / name).exists() for name in (
            release_gate.MANIFEST_NAME, release_gate.AUTHORIZATION_NAME, MANIFEST, MARKER)):
        raise FileExistsError("El candidato ya contiene metadatos; no se sobrescriben.")
    readme = root / README
    with readme.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(
            "CANDIDATO ACADEMICO PORTABLE - NO FIRMADO - NO RELEASE\n"
            "No es un release aprobado ni certificado. Solo para evaluacion controlada.\n"
            "Requiere Windows 11 x64 build 22000 o posterior. Mantenga operador.json y\n"
            "la clave B2 de recuperacion separados. La base db.sqlite3 usa SQLCipher.\n"
            "La ausencia de firma no proporciona autenticidad frente a manipulaciones.\n"
        )
    (root / "datos").mkdir()
    manifest = {"schema": 1, "package_type": LABEL,
                "product_id": release_gate.PRODUCT_ID,
                "product_version": release_gate.PRODUCT_VERSION,
                "files": _rows(root)}
    raw = _canonical(manifest) + b"\n"
    (root / MANIFEST).write_bytes(raw)
    marker = {"schema": 1, "package_type": LABEL,
              "manifest_sha256": hashlib.sha256(raw).hexdigest()}
    (root / MARKER).write_bytes(_canonical(marker) + b"\n")
    return marker["manifest_sha256"]


def activar(root):
    """Validar íntegramente el paquete y habilitar el portable académico."""
    global _ACTIVE_ROOT
    root = release_gate._validated_package_root(root)
    manifest_path, marker_path = root / MANIFEST, root / MARKER
    manifest, raw_manifest = release_gate._load_json(manifest_path)
    marker, raw_marker = release_gate._load_json(marker_path)
    if (_canonical(manifest) + b"\n" != raw_manifest
            or _canonical(marker) + b"\n" != raw_marker
            or set(marker) != {"schema", "package_type", "manifest_sha256"}
            or marker["schema"] != 1 or marker["package_type"] != LABEL
            or hashlib.sha256(raw_manifest).hexdigest() != marker["manifest_sha256"]):
        raise ValueError("Identidad del candidato portable inválida o alterada.")
    expected = {"schema": 1, "package_type": LABEL,
                "product_id": release_gate.PRODUCT_ID,
                "product_version": release_gate.PRODUCT_VERSION,
                "files": _rows(root)}
    if manifest != expected:
        raise ValueError("El contenido del candidato portable cambió desde su preparación.")
    if (root / release_gate.AUTHORIZATION_NAME).exists():
        raise ValueError("El paquete académico no puede contener autorización de release.")
    data_dir = root / "datos"
    try:
        data_info = os.lstat(data_dir)
    except OSError as exc:
        raise ValueError("Falta el directorio mutable datos del paquete portable.") from exc
    if release_gate._is_reparse_stat(data_info) or not stat.S_ISDIR(data_info.st_mode):
        raise ValueError("El directorio mutable datos no es un directorio local real.")
    _ACTIVE_ROOT = root
    return root


def activo_para(root):
    if _ACTIVE_ROOT is None:
        return False
    try:
        return Path(root).resolve(strict=True) == _ACTIVE_ROOT
    except (OSError, RuntimeError):
        return False
