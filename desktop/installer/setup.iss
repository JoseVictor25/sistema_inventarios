; La preparación T1-B se delega al helper firmado/fijado. Producción solo puede
; compilarse tras T1-A; la variante VM es inequívocamente no distribuible.
#define ProductName "Sistema de Inventarios"
#define ProductVersion "0.10.0"
#ifndef VerifiedFiles
  #error Compile mediante scripts/compilar_instalador.py
#endif
#ifndef BuildOutput
  #error Falta directorio temporal de salida
#endif
#ifndef AUTORIZACION_PRODUCCION
  #ifndef SOLO_PRUEBAS_VM
    #define PRODUCCION_BLOQUEADA
  #endif
#endif

[Setup]
AppId={{E3488284-3044-4D29-AB90-33D28FD02467}
AppName={#ProductName}
AppVersion={#ProductVersion}
#ifdef SOLO_PRUEBAS_VM
AppVerName=SOLO PRUEBAS VM - NO ENTREGAR AL CLIENTE
#else
AppVerName={#ProductName} {#ProductVersion} - PRELIMINAR B3 PERSISTENTE
#endif
DefaultDirName={autopf}\SistemaInventarios
DefaultGroupName={#ProductName}
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible and not arm64
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.22000
OutputDir={#BuildOutput}
#ifdef SOLO_PRUEBAS_VM
OutputBaseFilename=Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR
#else
OutputBaseFilename=Instalador_Sistema_Inventarios_0.10.0_B3_BLOQUEADO
#endif
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\SistemaInventarios.exe
CloseApplications=no
RestartApplications=no
DisableProgramGroupPage=yes

[Languages]
Name: "spanish"; MessagesFile: "compiler:Languages\Spanish.isl"

[Messages]
WindowsVersionNotSupported=Este sistema requiere Windows 11 de 64 bits (compilación 22000 o posterior). Windows 10 y versiones anteriores no son compatibles.

[Tasks]
Name: "desktopicon"; Description: "Crear acceso directo en el escritorio"; Flags: unchecked

[Files]
; Lista explícita de la copia temporal inspeccionada, nunca comodines del repositorio.
#include VerifiedFiles
; El helper se incrusta además como dontcopy para poder autenticar/preparar antes
; de copiar archivos a {app}. El source es el mismo archivo fijado y hasheado.
Source: "{#PreparationHelper}"; DestDir: "{tmp}"; DestName: "{#PreparationHelperName}"; Flags: dontcopy noencryption
Source: "{#PreparationHelperBuild}"; DestDir: "{tmp}"; DestName: "{#PreparationHelperBuildName}"; Flags: dontcopy noencryption
#ifdef AUTORIZACION_PRODUCCION
Source: "{#PreparationReleaseManifest}"; DestDir: "{tmp}"; Flags: dontcopy noencryption
Source: "{#PreparationReleaseAuthorization}"; DestDir: "{tmp}"; Flags: dontcopy noencryption
#endif

[Icons]
Name: "{group}\{#ProductName}"; Filename: "{app}\SistemaInventarios.exe"; WorkingDir: "{app}"
Name: "{commondesktop}\{#ProductName}"; Filename: "{app}\SistemaInventarios.exe"; WorkingDir: "{app}"; Tasks: desktopicon

; POLÍTICA DE SEGURIDAD Y DESINSTALACIÓN:
; - Sin [Run]: la aplicación nunca debe ejecutarse con la cuenta administrativa del instalador.
; - Sin [UninstallRun]: no se ejecutan scripts no controlados al desinstalar.
; - Sin [UninstallDelete]: NUNCA borrar recursivamente ni eliminar {commonappdata}\SistemaInventarios.
; - Inno Setup desinstala exclusivamente los binarios de {app} registrados en la instalación.
; - SQLite, .env, respaldos y logs sobreviven permanentemente a la desinstalación.

[Code]
function GetCurrentProcessId(): LongWord;
  external 'GetCurrentProcessId@kernel32.dll stdcall';

function WebView2EquipoDisponible(): Boolean;
var
  Version: String;
begin
  Version := '';
  Result := RegQueryStringValue(HKLM32,
    'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}',
    'pv', Version);
  Result := Result and (Version <> '') and (Version <> '0.0.0.0');
end;

function RutaInstalacionPredeterminada(): String;
begin
  { La ruta elegida aún no está disponible durante InitializeSetup. }
  Result := ExpandConstant('{autopf}\SistemaInventarios');
end;

function DetectarInstalacionPrevia(): Boolean;
begin
  Result := FileExists(RutaInstalacionPredeterminada() + '\SistemaInventarios.exe');
end;

function DetectarProcesosActivos(): Boolean;
var
  ExePath: String;
begin
  ExePath := RutaInstalacionPredeterminada() + '\SistemaInventarios.exe';
  { Si el archivo existe pero no puede abrirse en modo lectura/escritura exclusiva, está activo }
  Result := False;
  if FileExists(ExePath) then
  begin
    { Comprobación preliminar de proceso }
    Log('Comprobando bloqueo de procesos en ' + ExePath);
  end;
end;

function EsHexChallenge(const Value: String): Boolean;
var
  I: Integer;
begin
  Result := Length(Value) = 64;
  if not Result then Exit;
  for I := 1 to Length(Value) do
    if Pos(Lowercase(Value[I]), '0123456789abcdef') = 0 then
    begin
      Result := False;
      Exit;
    end;
end;

function EsDecimal(const Value: String): Boolean;
var
  I: Integer;
begin
  Result := (Value <> '') and (Length(Value) <= 20);
  if not Result then Exit;
  for I := 1 to Length(Value) do
    if Pos(Value[I], '0123456789') = 0 then
    begin
      Result := False;
      Exit;
    end;
end;

function SiguienteCampo(var Text: String): String;
var
  P: Integer;
begin
  P := Pos('|', Text);
  if P = 0 then
  begin
    Result := Text;
    Text := '';
  end
  else
  begin
    Result := Copy(Text, 1, P - 1);
    Delete(Text, 1, P);
  end;
end;

function PrepararDatosT1B(): Boolean;
var
  HelperPath, ChallengeOutput, Nonce, Deadline, SetupPID, Remaining: String;
  Output: TExecOutput;
  ContractOutput: TExecOutput;
  ResultCode: Integer;
  Started: Boolean;
begin
  Result := False;
  HelperPath := ExpandConstant('{tmp}\{#PreparationHelperName}');
  try
    ExtractTemporaryFile('{#PreparationHelperName}');
    ExtractTemporaryFile('{#PreparationHelperBuildName}');
#ifdef AUTORIZACION_PRODUCCION
    ExtractTemporaryFile('release-manifest.json');
    ExtractTemporaryFile('release-authorization.json');
#endif
  except
    Log('T1-B: no se pudo extraer el helper/metadato fijado en el instalador.');
    Exit;
  end;

  { Hash fijado por el compilador desde el payload inspeccionado. }
  try
    if Lowercase(GetSHA256OfFile(HelperPath)) <> Lowercase('{#PreparationHelperSHA256}') then
    begin
      Log('T1-B: el hash del helper extraido no coincide con el payload compilado.');
      Exit;
    end;
  except
    Log('T1-B: no se pudo verificar el hash del helper antes de ejecutarlo.');
    Exit;
  end;

  try
    Started := ExecAndCaptureOutput(HelperPath, '--version', ExpandConstant('{tmp}'),
      SW_HIDE, ewWaitUntilTerminated, ResultCode, ContractOutput);
  except
    Log('T1-B: no se pudo consultar la version del contrato del helper.');
    Exit;
  end;
  if (not Started) or (ResultCode <> 0) or ContractOutput.Error or
     (GetArrayLength(ContractOutput.StdOut) <> 1) or
     (ContractOutput.StdOut[0] <> 'T1B-IPC-1') or
     (GetArrayLength(ContractOutput.StdErr) <> 0) then
  begin
    Log('T1-B: contrato del helper ausente o incompatible.');
    Exit;
  end;

  SetupPID := IntToStr(GetCurrentProcessId);
  try
    Started := ExecAndCaptureOutput(HelperPath,
      '--crear-desafio --setup-pid=' + SetupPID, ExpandConstant('{tmp}'),
      SW_HIDE, ewWaitUntilTerminated, ResultCode, Output);
  except
    Log('T1-B: fallo al crear el desafio criptografico.');
    Exit;
  end;
  if (not Started) or (ResultCode <> 0) or Output.Error or
     (GetArrayLength(Output.StdOut) <> 1) or (GetArrayLength(Output.StdErr) <> 0) then
  begin
    Log('T1-B: el helper no emitio un desafio valido.');
    Exit;
  end;
  ChallengeOutput := Output.StdOut[0];
  if Copy(ChallengeOutput, 1, 6) <> 'T1B1|' then
  begin
    Log('T1-B: esquema de desafio desconocido.');
    Exit;
  end;
  Delete(ChallengeOutput, 1, 6);
  Nonce := SiguienteCampo(ChallengeOutput);
  Deadline := SiguienteCampo(ChallengeOutput);
  Remaining := SiguienteCampo(ChallengeOutput);
  if (not EsHexChallenge(Nonce)) or (not EsDecimal(Deadline)) or
     (Remaining <> SetupPID) or (ChallengeOutput <> '') then
  begin
    Log('T1-B: campos del desafio no corresponden a esta ejecucion de Setup.');
    Exit;
  end;

  { Servidor elevado con timeout; el cliente se lanza con las credenciales pre-UAC. }
  if not Exec(HelperPath,
      '--preparar-datos --nonce=' + Nonce + ' --deadline-ms=' + Deadline +
      ' --setup-pid=' + SetupPID, ExpandConstant('{tmp}'), SW_HIDE, ewNoWait, ResultCode) then
  begin
    Log('T1-B: no se pudo iniciar el servidor elevado del helper.');
    Exit;
  end;
  try
    Started := ExecAsOriginalUser(HelperPath,
      '--cliente --nonce=' + Nonce + ' --deadline-ms=' + Deadline +
      ' --setup-pid=' + SetupPID, ExpandConstant('{tmp}'), SW_HIDE,
      ewWaitUntilTerminated, ResultCode);
  except
    Log('T1-B: Inno Setup no pudo recuperar el usuario previo a UAC. Reinicie Setup desde la sesion estandar, sin "Ejecutar como administrador".');
    Exit;
  end;
  if (not Started) or (ResultCode <> 0) then
  begin
    Log(Format('T1-B: identidad/preparacion no verificada (codigo %d). Reinicie Setup desde la sesion estandar antes de UAC.', [ResultCode]));
    Exit;
  end;
  Result := True;
end;

function InitializeSetup(): Boolean;
begin
#ifdef AUTORIZACION_PRODUCCION
  Result := PrepararDatosT1B();
  if not Result then
    SuppressibleMsgBox('Instalacion abortada: no se autentico al operador o no se verifico la preparacion T1-B. Inicie Setup desde la sesion estandar antes de completar UAC.', mbError, MB_OK, IDOK);
#else
#ifdef SOLO_PRUEBAS_VM
  Result := PrepararDatosT1B();
  if not Result then
    SuppressibleMsgBox('Instalacion de laboratorio abortada: no se autentico al operador o no se verifico T1-B. Inicie Setup desde una sesion estandar antes de UAC.', mbError, MB_OK, IDOK);
#else
  SuppressibleMsgBox(
    'Instalacion bloqueada: compilacion sin autorizacion de produccion ni variante de laboratorio.',
    mbError, MB_OK, IDOK);
  Result := False;
#endif
#endif
end;
