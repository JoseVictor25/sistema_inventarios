import importlib.util
import json
import hashlib
import os
from contextlib import ExitStack
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

RAIZ = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('compilar_instalador', RAIZ / 'scripts/compilar_instalador.py')
modulo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(modulo)


def _pe64_header_fixture():
    """Header-only fixture for parser tests; never represents a runnable helper."""
    data = bytearray(0x9A)
    data[:2] = b'MZ'
    data[0x3C:0x40] = (0x80).to_bytes(4, 'little')
    data[0x80:0x84] = b'PE\0\0'
    data[0x84:0x86] = (0x8664).to_bytes(2, 'little')
    data[0x94:0x96] = (0xF0).to_bytes(2, 'little')
    data[0x98:0x9A] = (0x20B).to_bytes(2, 'little')
    return bytes(data)


class InstaladorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='Inventarios_B3_test_')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.paquete = self.root / 'paquete'
        (self.paquete / '_internal').mkdir(parents=True)
        (self.paquete / 'SistemaInventarios.exe').write_bytes(b'fixture-no-ejecutable')
        helper = self.paquete / 'PreparadorDatos.exe'
        helper.write_bytes(_pe64_header_fixture())
        (self.paquete / 'PreparadorDatos.build.json').write_text(json.dumps({
            'schema': 1, 'contract': 'T1B-IPC-1', 'mode': 'production',
            'filename': helper.name, 'sha256': hashlib.sha256(helper.read_bytes()).hexdigest(),
        }, sort_keys=True, separators=(',', ':')) + '\n', encoding='utf-8')
        (self.paquete / '_internal/app.css').write_text('body {}')
        self.paquete_vm = self.root / 'paquete_vm'
        (self.paquete_vm / '_internal').mkdir(parents=True)
        (self.paquete_vm / 'SistemaInventarios.exe').write_bytes(b'fixture-no-ejecutable')
        helper_vm = self.paquete_vm / 'PreparadorDatos_LAB_NO_ENTREGAR.exe'
        helper_vm.write_bytes(_pe64_header_fixture())
        (self.paquete_vm / 'PreparadorDatos_LAB_NO_ENTREGAR.build.json').write_text(json.dumps({
            'schema': 1, 'contract': 'T1B-IPC-1', 'mode': 'laboratory',
            'filename': helper_vm.name, 'sha256': hashlib.sha256(helper_vm.read_bytes()).hexdigest(),
        }, sort_keys=True, separators=(',', ':')) + '\n', encoding='utf-8')
        (self.paquete_vm / '_internal/app.css').write_text('body {}')

    def test_paquete_completo_copiado_con_hashes(self):
        salida = self.root / 'salida'
        with patch('desktop.release_gate.verify_release_authorization'):
            contenido = modulo.preparar(self.paquete, salida)
        self.assertEqual(len(contenido), 4)
        for fila in contenido:
            self.assertEqual(modulo.sha(salida / 'payload' / fila['archivo']), fila['sha256'])
        include = (salida / 'archivos.iss').read_text(encoding='utf-8-sig')
        self.assertNotIn('*', include)
        helper_hash = modulo.sha(salida / 'payload' / 'PreparadorDatos.exe')
        self.assertIn(f'#define PreparationHelperSHA256 "{helper_hash}"', include)

    @unittest.skipUnless(os.name == 'nt', 'el bloqueo de escritura requiere sharing nativo de Windows')
    def test_payload_fijado_para_iscc_rechaza_escritura_concurrente(self):
        salida = self.root / 'payload_guardado'
        manifiesto = modulo._copiar_paquete_inspeccionado(self.paquete, salida)
        archivo = salida / 'payload' / 'SistemaInventarios.exe'
        original = archivo.read_bytes()
        with ExitStack() as pines:
            modulo._fijar_payload_solo_lectura(pines, salida / 'payload')
            with self.assertRaises(PermissionError):
                archivo.write_bytes(b'cambio concurrente')
        self.assertEqual(archivo.read_bytes(), original)
        self.assertTrue(manifiesto)

    def test_rechaza_archivos_protegidos_y_datos(self):
        for nombre in ['.env', '.env.local', 'db.sqlite3', 'db.sqlite3-wal', 'sistema.log',
                       'respaldo.bak', 'REPORTE_MIGRACIONES_FASE1.md', 'SOLUCION_ERROR_TERMINAL.md']:
            with self.subTest(nombre=nombre):
                f = self.paquete / nombre
                f.write_text('ficticio')
                with self.assertRaises(ValueError):
                    modulo.inspeccionar(self.paquete)
                f.unlink()

    def test_rechaza_directorios_privados(self):
        d = self.paquete / 'respaldos'
        d.mkdir()
        (d / 'copia.txt').write_text('ficticio')
        with self.assertRaises(ValueError):
            modulo.inspeccionar(self.paquete)

    def test_rechaza_herramientas_n1_y_arneses_de_desarrollo(self):
        for relativa in ('n1_preparacion_owner_ba.py',
                         'prueba_nativa_t1b_vm.py',
                         'scripts/validacion_local.py',
                         '_internal/tests/test_helper.py'):
            with self.subTest(relativa=relativa):
                ruta = self.paquete / relativa
                ruta.parent.mkdir(parents=True, exist_ok=True)
                ruta.write_text('fixture de desarrollo', encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'desarrollo/N1'):
                    modulo.inspeccionar(self.paquete)
                ruta.unlink()

    def test_rechaza_paquete_incompleto(self):
        (self.paquete / 'SistemaInventarios.exe').unlink()
        with self.assertRaises(ValueError):
            modulo.inspeccionar(self.paquete)

    def test_rechaza_paquete_sin_helper_t1b(self):
        (self.paquete / 'PreparadorDatos.exe').unlink()
        with self.assertRaisesRegex(ValueError, 'PreparadorDatos.exe'):
            modulo.inspeccionar(self.paquete)

    def test_rechaza_inyeccion_en_lista_inno(self):
        (self.paquete / 'archivo;ajeno.txt').write_text('ficticio')
        with self.assertRaises(ValueError):
            modulo.inspeccionar(self.paquete)

    def test_instalador_predeterminado_sigue_bloqueado_y_conserva_nombre(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        codigo = texto.split('function InitializeSetup(): Boolean;')[1]
        self.assertIn('Instalacion bloqueada:', codigo)
        self.assertIn('Result := False;', codigo)
        self.assertNotIn('Result := True;', codigo)
        self.assertIn('#ifdef AUTORIZACION_PRODUCCION', codigo)
        self.assertIn('compilacion sin autorizacion', codigo)
        self.assertNotIn('icacls', texto.lower())
        self.assertNotIn('\n[Dirs]', texto)
        # Metadatos de version y seguridad
        self.assertIn('OutputBaseFilename=Instalador_Sistema_Inventarios_0.10.0_B3_BLOQUEADO', texto)
        self.assertIn('AppVerName={#ProductName} {#ProductVersion} - PRELIMINAR B3 PERSISTENTE', texto)
        self.assertIn('E3488284-3044-4D29-AB90-33D28FD02467', texto)
        self.assertIn('"0.10.0"', texto)
        self.assertIn('PrivilegesRequired=admin', texto)
        self.assertIn('Result := PrepararDatosT1B();', codigo)
        self.assertIn('Instalacion bloqueada:', codigo)
        self.assertIn('ExecAsOriginalUser(HelperPath', texto)

    def test_initialize_setup_call_graph_no_expande_app(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        codigo = texto.split('[Code]', 1)[1]
        inicios = list(re.finditer(r'(?im)^\s*(?:function|procedure)\s+(\w+)\b', codigo))
        rutinas = {
            match.group(1).lower(): codigo[match.end():inicios[i + 1].start() if i + 1 < len(inicios) else len(codigo)]
            for i, match in enumerate(inicios)
        }
        pendientes = ['initializesetup']
        visitadas = set()
        while pendientes:
            nombre = pendientes.pop()
            if nombre in visitadas or nombre not in rutinas:
                continue
            visitadas.add(nombre)
            cuerpo = rutinas[nombre]
            self.assertNotIn('{app}', cuerpo.lower(), f'{nombre} expande {{app}} antes de elegir destino')
            llamadas = re.findall(r'\b([A-Za-z_]\w*)\s*\(', cuerpo)
            pendientes.extend(llamada.lower() for llamada in llamadas if llamada.lower() in rutinas)

    def test_variante_vm_solo_se_define_con_opcion_explicita_y_es_distintiva(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        script = (RAIZ / 'scripts/compilar_instalador.py').read_text(encoding='utf-8')
        salida_vm = self.root / 'salida_vm_distintiva'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, salida_vm)
        normal = modulo.comando_compilacion(Path('C:/ISCC.exe'), self.root, False)
        vm = modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, True)
        self.assertNotIn('/DSOLO_PRUEBAS_VM', normal)
        self.assertIn('/DSOLO_PRUEBAS_VM', vm)
        self.assertIn("parser.add_argument('--solo-pruebas-vm'", script)
        self.assertIn('#ifdef SOLO_PRUEBAS_VM', texto)
        self.assertIn('OutputBaseFilename=Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR', texto)
        self.assertIn('AppVerName=SOLO PRUEBAS VM - NO ENTREGAR AL CLIENTE', texto)
        self.assertIn('PrepararDatosT1B()', texto.split('function InitializeSetup(): Boolean;')[1])
        self.assertIn("HELPER_VM = 'PreparadorDatos_LAB_NO_ENTREGAR.exe'", script)
        self.assertNotIn('SOLO_PRUEBAS_VM', normal[-1])
        self.assertNotIn(str(RAIZ), str(self.root))

    def test_contrato_windows_11_seguridad_y_accesos_directos(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        self.assertIn('MinVersion=10.0.22000', texto)
        self.assertNotIn('\n[Dirs]', texto)
        self.assertNotIn('icacls', texto.lower())
        self.assertNotIn('CurStepChanged', texto)
        self.assertNotIn('\n[Run]', texto)
        self.assertNotIn('\n[UninstallRun]', texto)
        self.assertNotIn('\n[UninstallDelete]', texto)
        iconos = texto.split('[Icons]')[1].split('; POL')[0]
        self.assertIn('Filename: "{app}\\SistemaInventarios.exe"; WorkingDir: "{app}"', iconos)
        self.assertNotIn('OPERATOR_SID', iconos)
        self.assertNotIn('--inicializar', iconos)
        self.assertIn('Windows 11 de 64 bits', texto)

    def test_inspeccion_rechaza_mismos_archivos_en_ambas_variantes(self):
        for variante in ('predeterminada bloqueada', 'solo pruebas VM'):
            for nombre in ['.env', '.env.local', 'db.sqlite3', 'db.sqlite3-wal', 'sistema.log',
                           'respaldo.bak', 'REPORTE_MIGRACIONES_FASE1.md']:
                with self.subTest(variante=variante, nombre=nombre):
                    archivo = (self.paquete_vm if variante == 'solo pruebas VM' else self.paquete) / nombre
                    archivo.write_text('ficticio')
                    with self.assertRaises(ValueError):
                        modulo.inspeccionar(self.paquete_vm if variante == 'solo pruebas VM' else self.paquete,
                                            solo_pruebas_vm=(variante == 'solo pruebas VM'))
                    archivo.unlink()

    def test_directorio_temporal_de_salida_fuera_del_repositorio(self):
        temporal = Path(tempfile.gettempdir()).resolve()
        self.assertFalse(temporal == RAIZ or temporal.is_relative_to(RAIZ))

    def test_accesos_directos_no_inyectan_sid_y_launcher_admite_primer_inicio(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        launcher = (RAIZ / 'desktop/launcher.py').read_text(encoding='utf-8')
        iconos = texto.split('[Icons]')[1].split('; POL')[0]
        self.assertNotIn('OPERATOR_SID', iconos)
        self.assertIn("autorizar_nueva=(args.inicializar or (getattr(sys, 'frozen', False) and modo == 'instalado'))", launcher)
        self.assertIn('autentic', texto.split('function InitializeSetup(): Boolean;')[1])

    def test_paquete_sin_autorizacion_solo_se_inspecciona_no_se_prepara_para_inno(self):
        from desktop.release_gate import ReleaseGateError
        with self.assertRaises(ReleaseGateError):
            modulo.preparar(self.paquete, self.root / 'salida_no_autorizada')

    def test_descubrimiento_iscc_encuentra_compilador(self):
        iscc = modulo.buscar_iscc()
        if Path('E:/Inno Setup 7/ISCC.exe').is_file():
            self.assertIsNotNone(iscc)
            self.assertTrue(iscc.is_file())

    def test_t1c2_1_comando_produccion_solo_se_emite_con_macro_explicita(self):
        comando = modulo.comando_compilacion(Path('C:/ISCC.exe'), self.root, solo_pruebas_vm=False)
        self.assertFalse(any('/DSOLO_PRUEBAS_VM' in c for c in comando))
        self.assertIn('/DAUTORIZACION_PRODUCCION', comando)

    def test_t1c2_2_comando_con_opcion_vm_incluye_macro_exacta(self):
        salida_vm = self.root / 'salida_vm_macro'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, salida_vm)
        comando = modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, solo_pruebas_vm=True)
        self.assertIn('/DSOLO_PRUEBAS_VM', comando)
        self.assertEqual(comando.count('/DSOLO_PRUEBAS_VM'), 1)

    def test_t1c2_3_variante_vm_genera_nombre_distintivo_no_entregar(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        self.assertIn('OutputBaseFilename=Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR', texto)
        self.assertIn('AppVerName=SOLO PRUEBAS VM - NO ENTREGAR AL CLIENTE', texto)

    def test_t1c2_4_compilacion_estandar_sigue_bloqueada_sin_autorizacion(self):
        from desktop.release_gate import ReleaseGateError
        with self.assertRaises(ReleaseGateError):
            modulo.preparar(self.paquete, self.root / 'salida_bloqueada')

    def test_t1c2_5a_setup_integra_helper_y_gatea_produccion(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        codigo = texto.split('function InitializeSetup(): Boolean;')[1]
        self.assertIn('Result := False;', codigo)
        self.assertIn('#ifdef AUTORIZACION_PRODUCCION', codigo)
        self.assertIn('#ifdef SOLO_PRUEBAS_VM', codigo)
        self.assertIn('PrepararDatosT1B()', codigo)
        self.assertIn('ExecAsOriginalUser(HelperPath', texto)
        self.assertIn('--preparar-datos', texto)
        self.assertIn('--cliente', texto)
        self.assertNotIn('\n[Dirs]', texto)
        self.assertNotIn('icacls', texto.lower())
        self.assertNotIn('takeown', texto.lower())

    def test_t1c2_5b_setup_rechaza_sin_macro_de_autorizacion_o_laboratorio(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        codigo = texto.split('function InitializeSetup(): Boolean;')[1]
        self.assertIn('Result := False;', codigo)
        self.assertIn('compilacion sin autorizacion de produccion ni variante de laboratorio', codigo)
        self.assertIn('PreparationHelperName', texto)
        self.assertIn('ExtractTemporaryFile', texto)

    def test_t1c2_6a_sid_no_se_acepta_por_argumento_y_se_usa_token_ipc(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        self.assertNotIn('OPERATOR_SID', texto)
        self.assertNotIn('--operator-sid', texto)
        self.assertIn('ExecAsOriginalUser(HelperPath', texto)
        self.assertIn('ImpersonateNamedPipeClient', (RAIZ / 'desktop/preparador_datos.py').read_text(encoding='utf-8'))
    def test_t1c2_6b_sid_no_activa_instalacion_bloqueada(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        codigo = texto.split('function InitializeSetup(): Boolean;')[1]
        self.assertNotIn('ValidarFormatoSid', codigo)
        self.assertNotIn('OPERATOR_SID', codigo)
        self.assertIn('Result := False;', codigo)
        self.assertNotIn('Result := True;', codigo)

    def test_t1c2_6c_setup_no_contiene_aplicacion_acl_legacy(self):
        texto = (RAIZ / 'desktop/installer/setup.iss').read_text(encoding='utf-8')
        self.assertNotIn('icacls', texto.lower())
        self.assertNotIn('AplicarAclDirectorioDatos', texto)
        self.assertNotIn('CurStepChanged', texto)
        self.assertNotIn('\n[Dirs]', texto)

    def test_t1c2_7_macro_vm_no_puede_activarse_por_accidente_en_compilacion_estandar(self):
        comando_default = modulo.comando_compilacion(Path('C:/ISCC.exe'), self.root)
        self.assertNotIn('/DSOLO_PRUEBAS_VM', comando_default)
        comando_false = modulo.comando_compilacion(Path('C:/ISCC.exe'), self.root, solo_pruebas_vm=False)
        self.assertNotIn('/DSOLO_PRUEBAS_VM', comando_false)

    def test_t1c2_8_controles_existentes_no_se_relajan(self):
        self.assertTrue(hasattr(modulo, 'PROTEGIDOS'))
        self.assertTrue(hasattr(modulo, 'PRIVADOS'))
        for item in ['.env', 'db.sqlite3', 'reporte_migraciones_fase1.md', 'solucion_error_terminal.md']:
            archivo = self.paquete / item
            archivo.write_text('bloqueado')
            with self.assertRaises(ValueError):
                modulo.inspeccionar(self.paquete)
            archivo.unlink()

    def test_t1c3_1_produccion_sigue_bloqueada_sin_autorizacion_y_no_invoca_iscc(self):
        import sys
        from desktop.release_gate import ReleaseGateError
        salida_tmp = self.root / 'salida_main_produccion_bloqueada'
        salida_tmp.mkdir()
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')
        with patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run') as mock_run:
            with self.assertRaises(ReleaseGateError):
                modulo.main()
            mock_run.assert_not_called()

    def test_t1c3_2_produccion_conserva_comprobaciones_previas_y_posteriores(self):
        import sys
        salida_tmp = self.root / 'salida_main_prod_ok'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def simular_iscc(cmd, stdout=None, stderr=None):
            self.assertNotIn('/DSOLO_PRUEBAS_VM', cmd)
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_0.10.0_B3_BLOQUEADO.exe').write_bytes(b'dummy-exe')
            return type('Res', (), {'returncode': 0})()

        with patch('desktop.release_gate.verify_release_authorization') as mock_auth, \
             patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete), '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=simular_iscc):
            rc = modulo.main()
        self.assertEqual(rc, 0)
        # preparar(): antes + despues (2), main(): antes + despues de ISCC (2) => 4 llamadas
        self.assertEqual(mock_auth.call_count, 4)
        self.assertFalse((salida_tmp / modulo.MARCADOR_VM_NOMBRE).exists())

    def test_t1c3_3_ruta_vm_prepara_y_compila_sin_autorizacion_produccion_con_iscc_mock(self):
        import json
        import sys
        salida_tmp = self.root / 'salida_main_vm_ok'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')
        comandos_vistos = []

        def simular_iscc(cmd, stdout=None, stderr=None):
            comandos_vistos.append(list(cmd))
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR.exe').write_bytes(b'dummy-vm-exe')
            return type('Res', (), {'returncode': 0})()

        with patch('desktop.release_gate.verify_release_authorization') as mock_auth, \
             patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete_vm), '--solo-pruebas-vm', '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=simular_iscc):
            rc = modulo.main()
        self.assertEqual(rc, 0)
        mock_auth.assert_not_called()
        self.assertEqual(len(comandos_vistos), 1)
        self.assertIn('/DSOLO_PRUEBAS_VM', comandos_vistos[0])
        marcador = json.loads((salida_tmp / modulo.MARCADOR_VM_NOMBRE).read_text(encoding='utf-8'))
        self.assertEqual(marcador['tipo'], modulo.MARCADOR_VM_TIPO)
        self.assertIs(marcador['es_autorizacion_produccion'], False)
        self.assertEqual(marcador['advertencia'], modulo.ETIQUETA_VM)

    def test_t1c3_4_ruta_vm_conserva_validaciones_privados_protegidos_y_hashes(self):
        for nombre in ['.env', 'db.sqlite3', 'reporte_migraciones_fase1.md', 'archivo;ajeno.txt']:
            archivo = self.paquete_vm / nombre
            archivo.write_text('bloqueado', encoding='utf-8')
            with self.assertRaises(ValueError):
                modulo.preparar_solo_pruebas_vm(self.paquete_vm, self.root / 'salida_vm_rechazada')
            archivo.unlink()

        salida_vm = self.root / 'salida_vm_integridad'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, salida_vm)
        # Alterar el payload tras copiarlo debe fallar validacion de marcador/integridad
        (salida_vm / 'payload/_internal/app.css').write_text('body { color: red; }', encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.validar_marcador_vm(salida_vm)

    def test_t1c3_5_marcador_ausente_invalido_alterado_o_cruzado_impide_compilar(self):
        import json
        # 1. Ausente
        sin_marcador = self.root / 'sin_marcador'
        sin_marcador.mkdir()
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), sin_marcador, solo_pruebas_vm=True)

        # Preparar base valida
        salida_vm = self.root / 'vm_base'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, salida_vm)
        marcador_path = salida_vm / modulo.MARCADOR_VM_NOMBRE
        original = marcador_path.read_text(encoding='utf-8')

        # 2. Corrupto (no JSON)
        marcador_path.write_text('{corrupto', encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, solo_pruebas_vm=True)

        # 3. Marcador pretende ser autorizacion de produccion
        datos = json.loads(original)
        datos['es_autorizacion_produccion'] = True
        marcador_path.write_text(json.dumps(datos), encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, solo_pruebas_vm=True)

        # 4. Tipo alterado o campo extra
        datos = json.loads(original)
        datos['tipo'] = 'PRODUCCION'
        marcador_path.write_text(json.dumps(datos), encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, solo_pruebas_vm=True)

        # 5. Vinculado a otra salida (marcador copiado a otro directorio preparado)
        otra_vm = self.root / 'otra_vm'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, otra_vm)
        (otra_vm / modulo.MARCADOR_VM_NOMBRE).write_text(original, encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), otra_vm, solo_pruebas_vm=True)

        # 6. Manifiesto contenido.json o archivos.iss alterado
        marcador_path.write_text(original, encoding='utf-8')
        (salida_vm / 'contenido.json').write_text('[]', encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, solo_pruebas_vm=True)

    def test_t1c3_6_ruta_normal_rechaza_marcador_vm(self):
        salida_vm = self.root / 'vm_para_rechazo_normal'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, salida_vm)
        with self.assertRaises(ValueError):
            modulo.comando_compilacion(Path('C:/ISCC.exe'), salida_vm, solo_pruebas_vm=False)
        with self.assertRaises(ValueError):
            modulo.preparar(self.paquete, salida_vm)

    def test_t1c3_7_ruta_vm_rechaza_paquete_autorizado_y_nombre_incorrecto_de_exe(self):
        import sys
        # Paquete con release-authorization.json no puede prepararse por ruta VM
        (self.paquete_vm / 'release-authorization.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            modulo.preparar_solo_pruebas_vm(self.paquete_vm, self.root / 'vm_con_auth')
        (self.paquete_vm / 'release-authorization.json').unlink()

        # main() VM rechaza EXE resultante sin sufijo SOLO_PRUEBAS_VM_NO_ENTREGAR
        salida_tmp = self.root / 'salida_vm_exe_invalido'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def simular_iscc_mal_nombrado(cmd, stdout=None, stderr=None):
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_0.10.0_B3_BLOQUEADO.exe').write_bytes(b'mal-nombre')
            return type('Res', (), {'returncode': 0})()

        with patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete_vm), '--solo-pruebas-vm', '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=simular_iscc_mal_nombrado):
            with self.assertRaises(ValueError):
                modulo.main()

    # -----------------------------------------------------------------------
    # T1-C3-R: pruebas correctivas de artefacto EXE post-ISCC
    # -----------------------------------------------------------------------

    def test_t1c3r_1_iscc_devuelve_0_sin_exe_es_error(self):
        """ISCC con código 0 pero sin EXE debe causar error, no silencio."""
        import sys
        salida_tmp = self.root / 'salida_sin_exe'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def iscc_sin_exe(cmd, stdout=None, stderr=None):
            # Crea el directorio de salida pero no deposita ningún EXE
            (salida_tmp / 'salida').mkdir(parents=True, exist_ok=True)
            return type('Res', (), {'returncode': 0})()

        with patch('desktop.release_gate.verify_release_authorization'), \
             patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete), '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=iscc_sin_exe):
            with self.assertRaises(ValueError, msg='Sin EXE el proceso debe fallar aunque ISCC devuelva 0'):
                modulo.main()

    def test_t1c3r_1b_iscc_vm_devuelve_0_sin_exe_es_error(self):
        """Variante VM: ISCC con código 0 pero sin EXE también debe fallar."""
        import sys
        salida_tmp = self.root / 'salida_vm_sin_exe'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def iscc_sin_exe(cmd, stdout=None, stderr=None):
            (salida_tmp / 'salida').mkdir(parents=True, exist_ok=True)
            return type('Res', (), {'returncode': 0})()

        with patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete_vm), '--solo-pruebas-vm', '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=iscc_sin_exe):
            with self.assertRaises(ValueError, msg='Sin EXE la variante VM debe fallar aunque ISCC devuelva 0'):
                modulo.main()

    def test_t1c3r_2_vm_genera_artefacto_distintivo_esperado(self):
        """La ruta VM con ISCC simulado correcto reporta el EXE SOLO_PRUEBAS_VM_NO_ENTREGAR."""
        import sys
        salida_tmp = self.root / 'salida_vm_artefacto_ok'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')
        nombres_reportados = []

        def iscc_ok(cmd, stdout=None, stderr=None):
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR.exe').write_bytes(b'vm-exe')
            return type('Res', (), {'returncode': 0})()

        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete_vm), '--solo-pruebas-vm', '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=iscc_ok), \
             redirect_stdout(buf):
            rc = modulo.main()
        self.assertEqual(rc, 0)
        salida_texto = buf.getvalue()
        self.assertIn('SOLO PRUEBAS VM - NO ENTREGAR AL CLIENTE', salida_texto)
        self.assertIn('SOLO_PRUEBAS_VM_NO_ENTREGAR', salida_texto)

    def test_t1c3r_3_produccion_rechaza_artefacto_vm(self):
        """La ruta estándar de producción falla si ISCC genera un EXE con nombre VM."""
        import sys
        salida_tmp = self.root / 'salida_prod_artefacto_vm'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def iscc_genera_nombre_vm(cmd, stdout=None, stderr=None):
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR.exe').write_bytes(b'vm-en-prod')
            return type('Res', (), {'returncode': 0})()

        with patch('desktop.release_gate.verify_release_authorization'), \
             patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete), '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=iscc_genera_nombre_vm):
            with self.assertRaises(ValueError, msg='La ruta estándar no debe aceptar artefactos con nombre VM'):
                modulo.main()

    def test_t1c3r_3b_produccion_rechaza_nombre_exe_no_previsto(self):
        """La ruta estándar exige el nombre exacto definido por Setup."""
        import sys
        salida_tmp = self.root / 'salida_prod_nombre_inesperado'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def iscc_nombre_inesperado(cmd, stdout=None, stderr=None):
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_renombrado.exe').write_bytes(b'exe')
            return type('Res', (), {'returncode': 0})()

        with patch('desktop.release_gate.verify_release_authorization'), \
             patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete), '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=iscc_nombre_inesperado):
            with self.assertRaisesRegex(ValueError, 'nombre del instalador generado'):
                modulo.main()

    def test_t1c3r_4_autorizacion_produccion_sigue_vigente(self):
        """verify_release_authorization() sigue siendo llamada 4 veces en la ruta de producción."""
        import sys
        salida_tmp = self.root / 'salida_auth_vigente'
        salida_tmp.mkdir()
        iscc_ficticio = self.root / 'ISCC.exe'
        iscc_ficticio.write_text('dummy', encoding='utf-8')
        python_venv = str(RAIZ / 'venv/Scripts/python.exe')

        def iscc_ok(cmd, stdout=None, stderr=None):
            out_dir = salida_tmp / 'salida'
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / 'Instalador_Sistema_Inventarios_0.10.0_B3_BLOQUEADO.exe').write_bytes(b'prod-exe')
            return type('Res', (), {'returncode': 0})()

        with patch('desktop.release_gate.verify_release_authorization') as mock_auth, \
             patch.object(sys, 'executable', python_venv), \
             patch.object(sys, 'argv', ['compilar_instalador.py', '--paquete', str(self.paquete), '--iscc', str(iscc_ficticio)]), \
             patch('tempfile.mkdtemp', return_value=str(salida_tmp)), \
             patch('subprocess.run', side_effect=iscc_ok):
            rc = modulo.main()
        self.assertEqual(rc, 0)
        # 2 en preparar() + 1 pre-ISCC + 1 post-ISCC = 4 llamadas obligatorias
        self.assertEqual(mock_auth.call_count, 4,
            msg='verify_release_authorization debe llamarse exactamente 4 veces en la ruta de producción')

    def test_t1c3r_5_marcador_es_control_de_integridad_no_criptografico(self):
        """El marcador VM no introduce secretos: su contenido puede leerse en texto claro.
        Es un control de separación e integridad estructural, no una firma criptográfica."""
        import json
        salida_vm = self.root / 'salida_vm_marcador_legible'
        modulo.preparar_solo_pruebas_vm(self.paquete_vm, salida_vm)
        marcador_path = salida_vm / modulo.MARCADOR_VM_NOMBRE
        # El marcador es JSON legible sin cifrado ni firma binaria
        datos = json.loads(marcador_path.read_text(encoding='utf-8'))
        self.assertEqual(datos['tipo'], modulo.MARCADOR_VM_TIPO)
        self.assertIs(datos['es_autorizacion_produccion'], False)
        self.assertEqual(datos['advertencia'], modulo.ETIQUETA_VM)
        # No contiene claves privadas, tokens ni secretos
        texto_marcador = marcador_path.read_text(encoding='utf-8')
        for termino in ('private_key', 'secret', 'token', 'password', 'signature'):
            self.assertNotIn(termino, texto_marcador.lower(),
                msg=f'El marcador no debe contener el campo sensible: {termino!r}')


if __name__ == '__main__':
    unittest.main()
