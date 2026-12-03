"""Inspecciona onedir y compila instaladores en una salida TEMP nueva."""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

RAIZ = Path(__file__).resolve().parent.parent
if str(RAIZ) not in sys.path:
    sys.path.insert(0, str(RAIZ))
PRIVADOS = {'reporte_migraciones_fase1.md', 'solucion_error_terminal.md'}
SEGMENTOS_DESARROLLO_PROHIBIDOS = {'scripts', 'tests', 'test'}
PROTEGIDOS = ['backend/datos/db.sqlite3', 'backend/.env',
              'backend/REPORTE_MIGRACIONES_FASE1.md', 'backend/SOLUCION_ERROR_TERMINAL.md']
MARCADOR_VM_NOMBRE = 'marcador_solo_pruebas_vm.json'
MARCADOR_VM_TIPO = 'SOLO_PRUEBAS_VM_NO_AUTORIZADO_PARA_PRODUCCION'
ETIQUETA_VM = 'SOLO PRUEBAS VM - NO ENTREGAR AL CLIENTE'
HELPER_PRODUCCION = 'PreparadorDatos.exe'
HELPER_VM = 'PreparadorDatos_LAB_NO_ENTREGAR.exe'


def validar_metadata_helper(paquete, helper_name, mode):
    helper = Path(paquete) / helper_name
    metadata_path = helper.with_name(helper.stem + '.build.json')
    try:
        metadata = json.loads(metadata_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise ValueError(f'Falta metadata verificable para {helper_name}.') from exc
    expected = {'schema': 1, 'contract': 'T1B-IPC-1', 'mode': mode,
                'filename': helper_name, 'sha256': sha(helper)}
    if metadata != expected:
        raise ValueError(f'Mode/hash/contrato del helper no coincide: {helper_name}.')
    return metadata_path


def sha(ruta):
    with ruta.open('rb') as archivo:
        return hashlib.file_digest(archivo, 'sha256').hexdigest()


def inspeccionar(paquete, solo_pruebas_vm=False):
    paquete = Path(paquete).absolute()
    helper_esperado = HELPER_VM if solo_pruebas_vm else HELPER_PRODUCCION
    helper_alternativo = HELPER_PRODUCCION if solo_pruebas_vm else HELPER_VM
    for padre in (paquete, *paquete.parents):
        if padre.is_symlink() or padre.is_junction():
            raise ValueError('No se admiten enlaces de directorio.')
    if (not (paquete / 'SistemaInventarios.exe').is_file()
            or not (paquete / helper_esperado).is_file()
            or (paquete / helper_alternativo).exists()
            or not (paquete / '_internal').is_dir()):
        raise ValueError(f'Se requiere onedir completo con SistemaInventarios.exe, {helper_esperado} y _internal, sin helper de otra variante.')
    from desktop.release_gate import validate_preparation_helper_executable
    validate_preparation_helper_executable(paquete / helper_esperado)
    validar_metadata_helper(paquete, helper_esperado,
                            'laboratory' if solo_pruebas_vm else 'production')
    archivos = []
    for ruta in sorted(paquete.rglob('*')):
        if ruta.is_symlink() or ruta.is_junction():
            raise ValueError('Enlace rechazado: ' + ruta.name)
        if not ruta.is_file():
            continue
        relativa = ruta.relative_to(paquete)
        partes = [p.lower() for p in relativa.parts]
        nombre = ruta.name.lower()
        if nombre in {HELPER_PRODUCCION.lower(), HELPER_VM.lower()} and ruta.name != helper_esperado:
            raise ValueError('Helper T1-B de variante incorrecta: ' + ruta.name)
        if (any(parte in SEGMENTOS_DESARROLLO_PROHIBIDOS for parte in partes[:-1])
                or nombre.startswith(('test_', 'n1_'))
                or nombre == 'prueba_nativa_t1b_vm.py'):
            raise ValueError('Herramienta de desarrollo/N1 no distribuible: ' + str(relativa))
        if (ruta.stat().st_nlink > 1 or any(c in str(relativa) for c in '\r\n";')
                or nombre in PRIVADOS or nombre.startswith('.env')
                or any(p in {'.git', 'datos', 'respaldos', 'backups', 'logs', 'venv'} for p in partes)
                or any(x in nombre for x in ('.sqlite', '.db', '.log', '.backup', '.bak'))):
            raise ValueError('Archivo no distribuible: ' + str(relativa))
        archivos.append((ruta, relativa, sha(ruta)))
    return archivos


def buscar_iscc():
    candidatos = [
        shutil.which('ISCC.exe'),
        'E:/Inno Setup 7/ISCC.exe',
        'C:/Program Files/Inno Setup 7/ISCC.exe',
        'C:/Program Files (x86)/Inno Setup 7/ISCC.exe',
    ]
    for variable in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        base = os.environ.get(variable)
        if base:
            candidatos += [
                str(Path(base) / 'Inno Setup 7/ISCC.exe'),
                str(Path(base) / 'Inno Setup 6/ISCC.exe'),
                str(Path(base) / 'Programs/Inno Setup 7/ISCC.exe'),
                str(Path(base) / 'Programs/Inno Setup 6/ISCC.exe'),
            ]
    return next((Path(p) for p in candidatos if p and Path(p).is_file()), None)


def _copiar_paquete_inspeccionado(paquete, salida, solo_pruebas_vm=False):
    """Inspecciona el candidato, excluye privados/enlaces y copia con verificación SHA-256."""
    archivos = inspeccionar(paquete, solo_pruebas_vm=solo_pruebas_vm)
    entradas, manifiesto = [], []
    for origen, relativa, huella in archivos:
        destino = salida / 'payload' / relativa
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(origen, destino)
        if sha(destino) != huella:
            raise ValueError('El paquete cambió durante la copia.')
        subdir = str(relativa.parent)
        carpeta = '{app}' + ('\\' + subdir if subdir != '.' else '')
        entradas.append(f'Source: "{destino}"; DestDir: "{carpeta}"; Flags: ignoreversion')
        manifiesto.append(dict(archivo=str(relativa), sha256=huella, bytes=destino.stat().st_size))
    helper = HELPER_VM if solo_pruebas_vm else HELPER_PRODUCCION
    helper_source = (salida / 'payload' / helper).resolve()
    helper_build = helper_source.with_name(helper_source.stem + '.build.json')
    helper_digest = sha(helper_source)
    include = [f'#define PreparationHelper "{helper_source}"',
               f'#define PreparationHelperName "{helper}"',
               f'#define PreparationHelperSHA256 "{helper_digest}"',
               f'#define PreparationHelperBuild "{helper_build}"',
               f'#define PreparationHelperBuildName "{helper_build.name}"', *entradas]
    for filename, macro in (("release-manifest.json", "PreparationReleaseManifest"),
                            ("release-authorization.json", "PreparationReleaseAuthorization")):
        metadata = salida / 'payload' / filename
        if metadata.is_file():
            include.insert(2, f'#define {macro} "{metadata.resolve()}"')
    (salida / 'archivos.iss').write_text('\n'.join(include), encoding='utf-8-sig')
    (salida / 'contenido.json').write_text(json.dumps(manifiesto, indent=2), encoding='utf-8')
    return manifiesto


def _verificar_integridad_copia(salida, manifiesto, solo_pruebas_vm=False):
    """Comprueba que payload/ y contenido.json coincidan exactamente en archivos, tamaños y hashes."""
    payload = (Path(salida) / 'payload').resolve()
    archivos_actuales = inspeccionar(payload, solo_pruebas_vm=solo_pruebas_vm)
    esperados = [(item['archivo'], item['sha256'], item['bytes']) for item in manifiesto]
    observados = [(str(rel), huella, ruta.stat().st_size) for ruta, rel, huella in archivos_actuales]
    if observados != esperados:
        raise ValueError('La copia temporal del payload no coincide con el manifiesto preparado.')


def _fijar_payload_solo_lectura(pila, payload):
    """Pin Windows directory/file handles until ISCC has consumed the payload.

    The file sharing mode allows compiler reads while denying new writes and
    deletes. The portable access implementation is not an equivalent lock.
    """
    if os.name != 'nt':
        raise RuntimeError('La compilacion del instalador requiere handles nativos de Windows.')
    from desktop.acceso_seguro import fijar_directorio

    payload = Path(payload).resolve(strict=True)
    pines_directorio = {}
    for ruta in sorted(payload.rglob('*'), key=lambda item: (len(item.parts), str(item).casefold())):
        if ruta.is_dir():
            pin = pila.enter_context(fijar_directorio(ruta))
            pines_directorio[ruta] = pin
        elif ruta.is_file():
            pin_padre = pines_directorio.get(ruta.parent)
            if pin_padre is None:
                pin_padre = pila.enter_context(fijar_directorio(ruta.parent))
                pines_directorio[ruta.parent] = pin_padre
            pila.enter_context(pin_padre.pin_lectura(ruta.name, permitir_escritura=False))


def preparar(paquete, salida):
    """Ruta estándar de producción: exige autorización criptográfica antes y después de copiar."""
    from desktop.release_gate import verify_release_authorization
    salida = Path(salida)
    if (salida / MARCADOR_VM_NOMBRE).exists():
        raise ValueError('La ruta normal de producción rechaza un directorio marcado para pruebas VM.')
    verify_release_authorization(paquete)
    manifiesto = _copiar_paquete_inspeccionado(paquete, salida)
    verify_release_authorization(salida / 'payload')
    return manifiesto


def preparar_solo_pruebas_vm(paquete, salida):
    """Ruta aislada exclusiva para pruebas VM.

    Conserva las mismas comprobaciones higiénicas e integridad de hashes que la
    ruta de producción, pero no exige ni llama a verify_release_authorization().
    El marcador generado sirve de control de integridad y separación accidental
    entre variantes: vincula la salida preparada con su manifiesto para evitar
    mezclas involuntarias.  No es un mecanismo criptográfico ni demuestra
    identidad; la separación entre variantes se mantiene por rutas de código
    mutuamente excluyentes."""
    salida = Path(salida).resolve()
    manifiesto = _copiar_paquete_inspeccionado(paquete, salida, solo_pruebas_vm=True)
    if (salida / 'payload' / 'release-authorization.json').exists():
        raise ValueError('Un paquete con autorización de producción debe compilarse por la ruta estándar, no por la ruta VM.')
    _verificar_integridad_copia(salida, manifiesto, solo_pruebas_vm=True)
    contenido_path = salida / 'contenido.json'
    archivos_iss_path = salida / 'archivos.iss'
    marcador = {
        'tipo': MARCADOR_VM_TIPO,
        'es_autorizacion_produccion': False,
        'advertencia': ETIQUETA_VM,
        'salida_dir': str(salida),
        'payload_dir': str((salida / 'payload').resolve()),
        'contenido_sha256': sha(contenido_path),
        'archivos_iss_sha256': sha(archivos_iss_path),
        'payload_archivos': len(manifiesto),
    }
    (salida / MARCADOR_VM_NOMBRE).write_text(json.dumps(marcador, indent=2), encoding='utf-8')
    return manifiesto


def validar_marcador_vm(salida):
    """Verifica el control de integridad de la preparación VM.

    Comprueba que el marcador existe, tiene el esquema exacto esperado, está
    vinculado a esta carpeta de salida concreta, y que el contenido del payload
    sigue coincidiendo con el manifiesto registrado al preparar.  Es un control
    de separación accidental entre variantes, no un mecanismo criptográfico."""
    salida_resuelta = Path(salida).resolve()
    marcador_path = salida_resuelta / MARCADOR_VM_NOMBRE
    contenido_path = salida_resuelta / 'contenido.json'
    archivos_iss_path = salida_resuelta / 'archivos.iss'
    payload_dir = (salida_resuelta / 'payload').resolve()

    if not marcador_path.is_file():
        raise ValueError('Falta el marcador de pruebas VM requerido para compilar esta variante.')
    if not contenido_path.is_file() or not archivos_iss_path.is_file() or not payload_dir.is_dir():
        raise ValueError('Faltan artefactos preparados (contenido.json, archivos.iss o payload) para la compilación VM.')

    try:
        datos = json.loads(marcador_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise ValueError('El marcador de pruebas VM está corrupto o no es JSON válido.') from exc

    claves_esperadas = {
        'tipo', 'es_autorizacion_produccion', 'advertencia',
        'salida_dir', 'payload_dir', 'contenido_sha256',
        'archivos_iss_sha256', 'payload_archivos',
    }
    if not isinstance(datos, dict) or set(datos.keys()) != claves_esperadas:
        raise ValueError('El marcador de pruebas VM tiene un esquema inválido o alterado.')
    if datos['tipo'] != MARCADOR_VM_TIPO:
        raise ValueError('Tipo de marcador VM inválido.')
    if datos['es_autorizacion_produccion'] is not False:
        raise ValueError('El marcador VM nunca puede presentarse como autorización de producción.')
    if datos['advertencia'] != ETIQUETA_VM:
        raise ValueError('La advertencia del marcador VM fue alterada.')
    if datos['salida_dir'] != str(salida_resuelta) or datos['payload_dir'] != str(payload_dir):
        raise ValueError('El marcador VM corresponde a otra carpeta de salida.')
    if datos['contenido_sha256'] != sha(contenido_path):
        raise ValueError('El manifiesto contenido.json fue alterado o no coincide con el marcador VM.')
    if datos['archivos_iss_sha256'] != sha(archivos_iss_path):
        raise ValueError('El archivo archivos.iss fue alterado o no coincide con el marcador VM.')

    try:
        manifiesto = json.loads(contenido_path.read_text(encoding='utf-8'))
    except Exception as exc:
        raise ValueError('No se pudo leer contenido.json para verificar el marcador VM.') from exc
    if not isinstance(manifiesto, list) or datos['payload_archivos'] != len(manifiesto):
        raise ValueError('El conteo de archivos de contenido.json no coincide con el marcador VM.')

    _verificar_integridad_copia(salida_resuelta, manifiesto, solo_pruebas_vm=True)
    return datos


def comando_compilacion(iscc, salida, solo_pruebas_vm=False):
    salida_resuelta = Path(salida).resolve()
    if solo_pruebas_vm:
        validar_marcador_vm(salida_resuelta)
    elif (salida_resuelta / MARCADOR_VM_NOMBRE).exists():
        raise ValueError('La ruta normal de producción rechaza un marcador de pruebas VM.')
    comando = [str(Path(iscc).resolve()), '/DVerifiedFiles=' + str(salida_resuelta / 'archivos.iss'),
               '/DBuildOutput=' + str(salida_resuelta / 'salida')]
    if solo_pruebas_vm:
        comando.append('/DSOLO_PRUEBAS_VM')
    else:
        comando.append('/DAUTORIZACION_PRODUCCION')
    comando.append(str(RAIZ / 'desktop/installer/setup.iss'))
    return comando


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--paquete', required=True, type=Path)
    parser.add_argument('--solo-verificar', action='store_true')
    parser.add_argument('--solo-pruebas-vm', action='store_true',
                        help='Prepara una variante NO ENTREGABLE para validar empaquetado; Setup actual bloquea su instalacion.')
    parser.add_argument('--iscc', type=Path, help='Compilador Inno Setup previamente instalado por el operador.')
    args = parser.parse_args()
    # Control estático de seguridad: en distribución estándar --solo-pruebas-vm está bloqueado
    # para entrega a clientes y solo se compila bajo macro aislada para VM.
    if Path(sys.executable).resolve() != RAIZ / 'venv/Scripts/python.exe':
        parser.error('Utiliza venv/Scripts/python.exe.')
    if os.name != 'nt' and not args.solo_verificar:
        parser.error('La compilacion requiere Windows y handles nativos para fijar el payload durante ISCC.')
    antes = {p: sha(RAIZ / p) for p in PROTEGIDOS}
    salida = Path(tempfile.mkdtemp(prefix='Inventarios_instalador_SOLO_PRUEBAS_VM_' if args.solo_pruebas_vm else 'Inventarios_instalador_B3_')).resolve()
    print('Evidencias y salida:', salida, flush=True)
    try:
        if args.solo_verificar:
            contenido = inspeccionar(args.paquete)
            try:
                from desktop.release_gate import verify_release_authorization
                verify_release_authorization(args.paquete)
                print('Artefacto autorizado y distribuible; el ejecutable no se inició.')
            except Exception as exc:
                print('CANDIDATO NO DISTRIBUIBLE:', exc)
            print('Archivos inspeccionados estáticamente:', len(contenido))
            return 0
        if args.solo_pruebas_vm:
            contenido = preparar_solo_pruebas_vm(args.paquete, salida)
            print('Archivos inspeccionados para SOLO PRUEBAS VM:', len(contenido))
        else:
            contenido = preparar(args.paquete, salida)
            print('Archivos autorizados inspeccionados:', len(contenido))
        iscc = args.iscc or buscar_iscc()
        if not iscc or not iscc.is_file():
            print('ISCC.exe no encontrado. Consulta desktop/installer/README.md. No se instaló software.')
            return 2
        comando = comando_compilacion(iscc, salida, args.solo_pruebas_vm)
        if args.solo_pruebas_vm:
            validar_marcador_vm(salida)
        else:
            if (salida / MARCADOR_VM_NOMBRE).exists():
                raise ValueError('La ruta normal de producción rechaza un marcador de pruebas VM.')
            from desktop.release_gate import verify_release_authorization
            verify_release_authorization(salida / 'payload')
        with ExitStack() as pines_payload:
            _fijar_payload_solo_lectura(pines_payload, salida / 'payload')
            with (salida / 'compilacion.txt').open('w', encoding='utf-8') as log:
                resultado = subprocess.run(comando, stdout=log, stderr=subprocess.STDOUT)
            if resultado.returncode:
                print('Error en compilación de Inno Setup (código %s). Revise %s' % (resultado.returncode, salida / 'compilacion.txt'))
                return resultado.returncode
            if args.solo_pruebas_vm:
                validar_marcador_vm(salida)
            else:
                if (salida / MARCADOR_VM_NOMBRE).exists():
                    raise ValueError('La ruta normal de producción rechaza un marcador de pruebas VM.')
                verify_release_authorization(salida / 'payload')
        # --- Validar artefacto EXE generado ---
        exes = list((salida / 'salida').glob('*.exe'))
        if not exes:
            raise ValueError(
                'ISCC finalizó con código 0 pero no generó ningún EXE en la carpeta de salida.'
            )
        if len(exes) > 1:
            raise ValueError(
                'Se encontraron %d EXE en la carpeta de salida; se esperaba exactamente uno.' % len(exes)
            )
        exe = exes[0]
        nombre_exe_esperado = (
            'Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR.exe'
            if args.solo_pruebas_vm else
            'Instalador_Sistema_Inventarios_0.10.0_B3_BLOQUEADO.exe'
        )
        if exe.name != nombre_exe_esperado:
            raise ValueError(
                'El nombre del instalador generado no coincide con la variante esperada: '
                + nombre_exe_esperado
            )
        etiqueta = ETIQUETA_VM if args.solo_pruebas_vm else 'BLOQUEADO B3'
        print('Instalador ' + etiqueta + ', no ejecutado:', exe, 'SHA-256:', sha(exe))
        return 0
    finally:
        if antes != {p: sha(RAIZ / p) for p in PROTEGIDOS}:
            raise RuntimeError('Cambió un archivo protegido.')
        print('Archivos protegidos intactos.')


if __name__ == '__main__':
    sys.exit(main())
