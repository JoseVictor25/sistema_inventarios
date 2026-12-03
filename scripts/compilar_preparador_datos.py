"""Construye PreparadorDatos en modo explícito, sin invocar Inno Setup."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PYTHON_VENV = (ROOT / "venv/Scripts/python.exe").resolve()
NAMES = {
    "production": "PreparadorDatos.exe",
    "laboratory": "PreparadorDatos_LAB_NO_ENTREGAR.exe",
}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _verify_pe_x64(path):
    with Path(path).open("rb") as stream:
        dos = stream.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            raise ValueError("PyInstaller no produjo un ejecutable PE valido.")
        pe_offset = int.from_bytes(dos[0x3C:0x40], "little")
        if pe_offset < 64 or pe_offset > 1024 * 1024:
            raise ValueError("Cabecera PE fuera de rango.")
        stream.seek(pe_offset)
        header = stream.read(26)
    if len(header) < 26 or header[:4] != b"PE\0\0":
        raise ValueError("Falta la firma PE del helper.")
    machine = int.from_bytes(header[4:6], "little")
    optional_magic = int.from_bytes(header[24:26], "little")
    if machine != 0x8664 or optional_magic != 0x20B:
        raise ValueError("El helper debe ser PE32+ x64.")


def build(mode, output_dir):
    if os.name != "nt":
        raise RuntimeError("El helper objetivo solo se construye en Windows x64.")
    if Path(sys.executable).resolve() != PYTHON_VENV:
        raise RuntimeError(f"Use el interprete controlado del proyecto: {PYTHON_VENV}")
    if mode not in NAMES:
        raise ValueError("Modo de compilacion desconocido.")
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / NAMES[mode]
    metadata_path = target.with_name(target.stem + ".build.json")
    if target.exists() or metadata_path.exists():
        raise FileExistsError(f"No se sobrescriben artefactos preexistentes: {target}")
    entry = ROOT / ("scripts/entry_preparador_datos_laboratorio.py" if mode == "laboratory"
                    else "scripts/entry_preparador_datos_produccion.py")
    with tempfile.TemporaryDirectory(prefix="t1b-pyinstaller-") as temp:
        temp_path = Path(temp)
        # Work/spec/dist son un directorio temporal exclusivo de esta ejecucion;
        # --clean borraria la cache compartida preexistente de PyInstaller.
        command = [str(PYTHON_VENV), "-m", "PyInstaller", "--noconfirm",
                   "--onefile", "--console", "--noupx", "--name", Path(NAMES[mode]).stem,
                   "--distpath", str(temp_path / "dist"), "--workpath", str(temp_path / "build"),
                   "--specpath", str(temp_path / "spec"), "--paths", str(ROOT), str(entry)]
        result = subprocess.run(command, cwd=ROOT, check=False)
        if result.returncode:
            raise RuntimeError(f"PyInstaller finalizo con codigo {result.returncode}.")
        built = temp_path / "dist" / NAMES[mode]
        if not built.is_file():
            raise FileNotFoundError("PyInstaller no genero el helper esperado.")
        _verify_pe_x64(built)
        # Copy exclusivo; nunca reemplazar artefacto preexistente.
        with built.open("rb") as source, target.open("xb") as destination:
            while block := source.read(1024 * 1024):
                destination.write(block)
            destination.flush()
            os.fsync(destination.fileno())
    metadata = {"schema": 1, "contract": "T1B-IPC-1", "mode": mode,
                "filename": target.name, "sha256": sha256(target)}
    with metadata_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(metadata, stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    print(f"modo={mode}")
    print(f"archivo={target}")
    print(f"sha256={sha256(target)}")
    print(f"build_metadata={metadata_path}")
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modo", choices=sorted(NAMES), required=True)
    parser.add_argument("--salida", type=Path, required=True)
    args = parser.parse_args(argv)
    build(args.modo, args.salida)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
