"""Manifiesto separado para paquetes de laboratorio T1-B no distribuibles."""
import hashlib
import json
import os
from pathlib import Path
import stat

from . import release_gate

LAB_HELPER = "PreparadorDatos_LAB_NO_ENTREGAR.exe"
LAB_BUILD = "PreparadorDatos_LAB_NO_ENTREGAR.build.json"
LAB_MANIFEST = "laboratory-manifest.json"
LAB_MARKER = "laboratory-package.json"
LAB_LABEL = "SOLO_PRUEBAS_VM_NO_ENTREGAR"
PRODUCTION_FILES = {
    release_gate.PREPARATION_HELPER_NAME.casefold(),
    release_gate.PREPARATION_HELPER_BUILD_NAME.casefold(),
    release_gate.MANIFEST_NAME.casefold(),
    release_gate.AUTHORIZATION_NAME.casefold(),
}


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("ascii")


def _hash_regular_file(path, relative):
    before = os.lstat(path)
    if (release_gate._is_reparse_stat(before) or not stat.S_ISREG(before.st_mode)
            or getattr(before, "st_nlink", 0) != 1):
        raise ValueError(f"Archivo no regular, reparse o hardlink en paquete de laboratorio: {relative}")
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                or not stat.S_ISREG(opened.st_mode) or getattr(opened, "st_nlink", 0) != 1):
            raise ValueError(f"El archivo cambio durante la apertura: {relative}")
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = os.lstat(path)
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_nlink)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_nlink)
            or release_gate._is_reparse_stat(after)):
        raise ValueError(f"El archivo cambio durante el hash: {relative}")
    return {"path": relative, "size": opened.st_size, "sha256": digest.hexdigest()}


def _walk(root):
    rows, folded = [], set()

    def visit(directory):
        try:
            entries = sorted(os.scandir(directory), key=lambda item: item.name.casefold())
        except OSError as exc:
            raise ValueError(f"No se pudo recorrer paquete laboratorio: {directory}") from exc
        for entry in entries:
            path = Path(entry.path)
            info = os.lstat(path)
            if release_gate._is_reparse_stat(info):
                raise ValueError(f"No se admiten reparse points en laboratorio: {path.name}")
            if stat.S_ISDIR(info.st_mode):
                visit(path)
                continue
            relative = path.relative_to(root).as_posix()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError(f"Objeto no regular en paquete laboratorio: {relative}")
            if path.name.casefold() in PRODUCTION_FILES:
                raise ValueError(f"Artefacto de produccion prohibido en paquete laboratorio: {relative}")
            key = relative.casefold()
            if key in folded:
                raise ValueError(f"Colision de rutas en paquete laboratorio: {relative}")
            folded.add(key)
            if relative not in {LAB_MANIFEST, LAB_MARKER}:
                rows.append(_hash_regular_file(path, relative))

    visit(root)
    return sorted(rows, key=lambda item: item["path"].casefold())


def build_laboratory_manifest(candidate):
    """Validate an explicitly laboratory-only onedir candidate and its helper."""
    root = release_gate._validated_package_root(candidate)
    rows = _walk(root)
    helper = root / LAB_HELPER
    metadata_path = root / LAB_BUILD
    release_gate.validate_preparation_helper_executable(helper)
    metadata, raw = release_gate._load_json(metadata_path)
    helper_hash = release_gate._sha256(helper)
    expected = {"schema": 1, "contract": "T1B-IPC-1", "mode": "laboratory",
                "filename": LAB_HELPER, "sha256": helper_hash}
    if metadata != expected or _canonical_json(metadata) + b"\n" != raw:
        raise ValueError("La metadata no fija helper, modo laboratorio, contrato y hash exactos.")
    if not any(row["path"].casefold() == "sistemainventarios.exe" for row in rows):
        raise ValueError("Falta SistemaInventarios.exe en el candidato onedir de laboratorio.")
    names = {row["path"].casefold() for row in rows}
    if LAB_HELPER.casefold() not in names or LAB_BUILD.casefold() not in names:
        raise ValueError("El helper y su metadata de laboratorio deben estar en la raiz del paquete.")
    manifest = {
        "schema_version": 1,
        "package_type": LAB_LABEL,
        "product_id": release_gate.PRODUCT_ID,
        "product_version": release_gate.PRODUCT_VERSION,
        "helper": {"filename": LAB_HELPER, "contract": "T1B-IPC-1",
                   "mode": "laboratory", "sha256": helper_hash},
        "files": rows,
    }
    return manifest


def write_laboratory_manifest(candidate):
    """Write lab metadata without invoking or satisfying the production gate."""
    root = release_gate._validated_package_root(candidate)
    if (root / release_gate.AUTHORIZATION_NAME).exists():
        raise ValueError("El candidato de laboratorio no puede contener autorizacion de produccion.")
    manifest = build_laboratory_manifest(root)
    (root / LAB_MANIFEST).write_bytes(_canonical_json(manifest) + b"\n")
    marker = {"schema": 1, "package_type": LAB_LABEL,
              "manifest_sha256": hashlib.sha256((root / LAB_MANIFEST).read_bytes()).hexdigest()}
    (root / LAB_MARKER).write_bytes(_canonical_json(marker) + b"\n")
    return marker["manifest_sha256"]
