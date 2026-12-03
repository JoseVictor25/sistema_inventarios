"""Construcción onedir en TEMP, sin configuración del negocio."""
import os
import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))

from scripts.verificar_catalogo_fase3 import preparar_entorno


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--modo", choices=("production", "laboratory", "academic-portable"),
                        default="production")
    args = parser.parse_args(argv)
    if Path(sys.executable).resolve() != RAIZ / 'venv/Scripts/python.exe':
        raise RuntimeError('Usa exclusivamente el Python del venv.')
    temporal = Path(tempfile.mkdtemp(prefix='Inventarios_build_fase10_'))
    env = preparar_entorno(temporal)
    env.update(PYINSTALLER_CONFIG_DIR=str(temporal / 'cache_pyinstaller'), PYTHONDONTWRITEBYTECODE='1')
    modulo = temporal / 'settings_fase3.py'
    with modulo.open('a', encoding='utf-8') as archivo:
        archivo.write(f"\nSTATIC_ROOT = {str(temporal / 'staticfiles')!r}\n")
    subprocess.run([sys.executable, str(RAIZ / 'backend/manage.py'), 'collectstatic', '--noinput'], env=env, check=True)
    env['INVENTARIOS_STATIC_BUILD'] = str(temporal / 'staticfiles')
    subprocess.run([sys.executable, '-m', 'PyInstaller', str(RAIZ / 'desktop/sistema.spec'),
                    '--distpath', str(temporal / 'dist'), '--workpath', str(temporal / 'work'), '--noconfirm', '--clean'],
                   cwd=RAIZ, env=env, check=True)
    candidato = temporal / 'dist/SistemaInventarios'
    if args.modo == "laboratory":
        from scripts.compilar_preparador_datos import build as build_helper
        from desktop.paquete_laboratorio import write_laboratory_manifest
        build_helper("laboratory", candidato)
        huella = write_laboratory_manifest(candidato)
        print('PAQUETE SOLO PRUEBAS VM - NO ENTREGAR:', candidato)
        print('Manifiesto laboratorio SHA-256:', huella)
    elif args.modo == "academic-portable":
        from desktop.paquete_academico import write_candidate
        huella = write_candidate(candidato)
        print('CANDIDATO ACADEMICO PORTABLE NO FIRMADO / NO RELEASE:', candidato)
        print('Manifiesto local de integridad SHA-256:', huella)
    else:
        from desktop.release_gate import write_candidate_manifest
        huella = write_candidate_manifest(candidato)
        print('CANDIDATO NO DISTRIBUIBLE (sin autorización ni T1-B):', candidato)
        print('Manifiesto candidato SHA-256:', huella)
    return candidato


if __name__ == '__main__':
    main()
