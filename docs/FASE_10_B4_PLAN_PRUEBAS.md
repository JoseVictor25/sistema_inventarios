# Fase 10 B4 — plan de validación Windows 11

## Estado y reglas de ejecución

Estado: **pendiente**. Este plan no acredita T1-B ni la entrega. El cierre requiere pruebas nativas en una VM Windows 11 x64 limpia, instalación real del instalador de laboratorio y evidencia conservada fuera del repositorio.

Entorno objetivo: Windows 11 x64, build 22000 o posterior, VM desechable con snapshot limpio y acceso a una cuenta estándar ficticia y una cuenta administradora de laboratorio. Mantener la VM aislada de datos del negocio. No ejecutar este instalador en el host de desarrollo. No ajustar ACL, UAC, cuentas, grupos ni políticas para conseguir un PASS. Cada caso se ejecuta con su resultado real; cualquier cambio de entorno queda documentado y obliga a restaurar el snapshot.

Crear una carpeta externa al repositorio, por ejemplo `C:\B4-EVIDENCIA\<ID-EJECUCION>`, y restringirla según la política de laboratorio. Guardar allí los logs, capturas, JSON de resultados, manifiestos y hashes originales. No guardar SID reales: usar cuentas ficticias y redactar identificadores de cuenta en la evidencia compartida. Capturar versión/build de Windows, arquitectura, snapshot, hora UTC, nombre/hash del artefacto y operador responsable antes de cada sesión.

### Registro de ejecución

| Caso | Estado (pendiente/aprobado/fallido/bloqueado) | Tipo de evidencia (estática/local/nativa/instalación real) | Fecha UTC | Archivos de evidencia externos | Observaciones |
|---|---|---|---|---|---|
| B4-01…B4-15 | Pendiente | — | — | — | No se han ejecutado en VM limpia |

### Trabajo local de preparación observado (no equivale a casos B4)

- Builder: `venv/Scripts/python.exe scripts/compilar_preparador_datos.py --modo laboratory --salida C:\Users\Jose\AppData\Local\Temp\T1B-helper-lab-1c55f2fd51554f2baaa4e5c3f2497fb5`; PyInstaller 6.22.3, Python 3.13.7, Windows 11 x64; compilación correcta sin `--clean`.
- Helper: `PreparadorDatos_LAB_NO_ENTREGAR.exe`, 7,567,023 bytes, SHA-256 `635d7a70b1de8b3262baF042f4a922fec33982bd66a8422e76e038b68a7c501f`; PE machine `0x8664`, PE32+ `0x20B`; ejecución `--version` devolvió `T1B-IPC-1`.
- Metadata: `PreparadorDatos_LAB_NO_ENTREGAR.build.json`, schema 1, mode `laboratory`, contract `T1B-IPC-1`, hash coincidente.
- No se generó paquete VM ni instalador: no había onedir actual completo con procedencia verificable. ISCC está presente, pero no se invocó sin ese insumo. No se ejecutó ningún caso B4 ni se inició Setup.

En todos los casos: si una precondición falla, detener ese caso y marcarlo bloqueado; no fabricar datos ni reparar el entorno. Un resultado local o estático no sustituye la API nativa de Windows ni Setup real. Guardar evidencia solo fuera del repositorio. En cada comando, registrar línea completa, código de salida, stdout/stderr y hash SHA-256 de cada artefacto observado.

## B4-01 — Identidad, versión y hashes del artefacto

**Precondiciones:** snapshot limpio; paquete VM generado por `scripts/compilar_instalador.py --solo-pruebas-vm`; marcador `SOLO_PRUEBAS_VM_NO_AUTORIZADO_PARA_PRODUCCION`; instalador con nombre `Instalador_Sistema_Inventarios_0.10.0_SOLO_PRUEBAS_VM_NO_ENTREGAR.exe`.

**Pasos:** (1) Registrar origen y SHA-256 del ZIP, manifiesto, instalador y helper. (2) Verificar el manifiesto con el script incluido en el paquete. (3) Confirmar que el helper se llama `PreparadorDatos_LAB_NO_ENTREGAR.exe`, que su metadata declara `laboratory` y `T1B-IPC-1`, y que el hash coincide. (4) Revisar nombre/versión y etiqueta del Setup sin ejecutarlo.

**Resultado esperado:** hashes reproducibles; payload completo y sin helper de producción, herramientas de tests o archivos de desarrollo; marcador y nombre NO ENTREGAR presentes; la variante nunca se identifica como release.

**Evidencia externa:** `B4-01-comandos.txt`, `B4-01-hashes.txt`, copias de manifiestos y marcador, listado de contenido, captura de propiedades del instalador.

## B4-02 — Preparación T1-B aislada en TEMP

**Precondiciones:** VM restaurada; usuario estándar ficticio interactivo; helper/Setup identificados por hash; destino de prueba TEMP vacío creado para este caso; evidencia externa disponible.

**Pasos:** (1) Ejecutar únicamente el arnés nativo T1-B incluido, que limita toda creación a una carpeta temporal única. (2) Registrar su salida y código. (3) Inspeccionar por API nativa el handle, tipo de objeto, destino y ausencia de reparse point. (4) No invocar preparación real de ProgramData en este caso.

**Resultado esperado:** creación relativa a handles verificados; rechazo ante ruta/junction/reparse no aceptable; owner solo se cambia sobre el objeto nuevo confirmado; verificación final usa el mismo handle; limpieza elimina solo objetos creados por el arnés y no sigue rutas sustituidas.

**Evidencia externa:** salida completa, código, ruta temporal aleatoria, log de APIs/resultados y estado final de limpieza.

## B4-03 — Owner BA y DACL exacta

**Precondiciones:** B4-02 aprobado; objeto nuevo aislado dentro del TEMP de la VM; cuenta administradora de laboratorio con token que permite asignación de owner sin habilitar privilegios manualmente.

**Pasos:** (1) Consultar owner, descriptor, protección y ACE por handle nativo. (2) Capturar SDDL redactada y desglose de ACE. (3) Comparar cada SID/máscara/flag contra el criterio; no corregir ACL durante la prueba.

**Resultado esperado:** owner `BUILTIN\Administradores` (BA), DACL protegida y exactamente tres ACE allow: SYSTEM Full Control, BA Full Control y operador Modify (`0x001301BF`); flags OI|CI en las tres; sin herencia activa ni ACE extra.

**Evidencia externa:** salida de API/SDDL redactada, matriz de ACE, identificador ficticio del operador y hash del log.

## B4-04 — Identidad del operador, rutas y objetos preexistentes

**Precondiciones:** VM con usuario estándar y admin de laboratorio; cada subprueba parte de snapshot o directorio TEMP nuevo; no usar SID por argumento ni datos reales.

**Pasos:** (1) Intentar destino con junction, symlink/reparse, UNC y padre/volumen no autorizado. (2) Preparar sustitución concurrente controlada de un componente temporal. (3) Crear un directorio preexistente incompatible y verificar que no se repara. (4) Iniciar Setup elevado desde el principio. (5) Probar cuenta estándar administrativa y cuenta estándar no administradora.

**Resultado esperado:** identidades administrativas, elevadas, rutas no permitidas, reparse points, sustituciones y objeto preexistente incompatible se rechazan de forma cerrada antes de escribir; no existe argumento/archivo/variable que seleccione SID; no se modifica ningún objeto preexistente.

**Evidencia externa:** comandos, resultado por subprueba, logs de rechazo y listado/hash/descriptor anterior y posterior del objeto temporal.

## B4-05 — Elevación UAC y recuperación del usuario original

**Precondiciones:** VM restaurada; sesión interactiva iniciada como cuenta estándar ficticia; credenciales de admin de laboratorio disponibles solo para el diálogo UAC; Setup VM identificado por hash.

**Pasos:** (a) Iniciar Setup normalmente desde cuenta estándar y responder UAC con otro administrador. (b) Repetir desde sesión estándar con sesión administrativa separada abierta. (c) Iniciar Setup con “Ejecutar como administrador”. (d) Repetir en modo silencioso desde usuario estándar. Registrar PID, sesión, imagen, tipo/elevación de token del cliente y servidor, sin volcar tokens ni SID reales.

**Resultado esperado:** los casos (a), (b) y (d) continúan solo si `ExecAsOriginalUser` recupera y autentica la cuenta estándar real; el caso (c) aborta. No se lanza la aplicación bajo la cuenta administrativa. El cliente estándar no pertenece a BA ni tiene token filtrado/dividido.

**Evidencia externa:** grabación/capturas del flujo UAC, logs del helper/Setup, PIDs/sesiones e indicadores de elevación, códigos de salida.

## B4-06 — Protocolo helper, desafíos y abortos

**Precondiciones:** B4-01 aprobado; VM desechable; copia de trabajo de laboratorio; snapshot restaurable antes de cada manipulación. No cambiar política ni reemplazar binarios firmados/autorizados.

**Pasos:** probar por separado helper ausente, helper alterado, hash/metadata incorrectos, contrato distinto, fallo al iniciar servidor/cliente, timeout, desafío falso/vencido/reutilizado, proceso o imagen ajenos, sesión distinta, error de impersonación, consulta/token inválido, fallo de `RevertToSelf`, respuesta incompleta/malformada/código desconocido y destino sustituido. Para los casos de alteración, modificar solo una copia temporal del paquete y preservar el original.

**Resultado esperado:** cada fallo causa aborto antes de continuar Setup; no se ejecuta la aplicación ni se reporta éxito parcial. El SID no sale del servidor. Una falla de suplantación, consulta o reversión no deriva al token elevado del servidor.

**Evidencia externa:** caso y alteración exacta, hash antes/después, código/log, estado del destino y captura del aborto.

## B4-07 — Inicialización y primer Dueño

**Precondiciones:** B4-01 a B4-06 aprobados; instalación VM autorizada en snapshot desechable; cuenta estándar ficticia; evidencia T1-B previa; base nueva sin datos.

**Pasos:** instalar desde sesión estándar con elevación UAC válida; iniciar aplicación como operador; crear primer Dueño con datos ficticios; consumir token de un uso e intentar reutilizarlo; ejecutar actualización simulada sobre una base existente.

**Resultado esperado:** un único primer Dueño; token de un uso no reutilizable; actualización no inicializa ni sobrescribe base/configuración/registros existentes.

**Evidencia externa:** log de instalación, capturas, resultados de inicialización/reutilización y hashes de base/configuración antes/después.

## B4-08 — Productos, compras, ventas e inventario

**Precondiciones:** instalación B4-07 aprobada; fixture manual documentado con datos ficticios; operador estándar.

**Pasos:** crear producto y proveedor ficticios; registrar compra y venta; consultar existencias, lotes, movimientos y restricciones; provocar un error de validación/transacción no destructivo.

**Resultado esperado:** cantidades y relaciones coinciden con el fixture; operaciones relacionadas son atómicas; un error no informa éxito ni deja movimientos parciales.

**Evidencia externa:** fixture sin datos personales, capturas/reportes exportados, consultas de verificación y logs de error.

## B4-09 — Persistencia tras cerrar y reiniciar

**Precondiciones:** B4-08 aprobado con registros confirmados; hashes/base identificados; snapshot de instalación.

**Pasos:** cerrar la aplicación normalmente; reiniciar la VM; iniciar sesión como operador estándar y reabrir; consultar productos, compras, ventas y existencias; registrar ubicación de la DB abierta.

**Resultado esperado:** los datos confirmados sobreviven; no hay reinicialización; la DB no se crea bajo la carpeta de instalación ni TEMP.

**Evidencia externa:** hashes de la DB antes/después, ubicación observada, consultas/capturas y eventos de arranque.

## B4-10 — Respaldo y restauración

**Precondiciones:** B4-09 aprobado; base ficticia consistente; ubicación de respaldo aprobada y aislada; snapshot.

**Pasos:** crear respaldo; verificar SQLite, manifiesto y SHA-256; registrar segundo estado ficticio; cerrar aplicación y restaurar el respaldo; reabrir y comparar datos; registrar tratamiento de `-journal`, `-wal` y `-shm`.

**Resultado esperado:** respaldo corresponde a bytes estables y manifiesto; sidecars se manejan según política coherente; restauración recupera el estado esperado sin publicar copia inválida.

**Evidencia externa:** respaldo ficticio, manifiesto, hashes, resultados SQLite, listado de sidecars y comparación antes/después.

## B4-11 — Rollback ante errores

**Precondiciones:** B4-10 aprobado; snapshot; copia verificable de base y respaldo; fallos inyectables solo en directorio aislado.

**Pasos:** provocar separadamente errores de lectura, validación, publicación y QR; repetir validación de base original y respaldos; observar temporales que la operación intenta limpiar.

**Resultado esperado:** copia inválida no reemplaza original; error posterior a publicación revierte desde respaldo verificado; limpieza limitada a temporales propios cuya identidad coincide; ningún archivo sustituido se borra.

**Evidencia externa:** hashes/listado antes y después de cada fallo, log, objetos provisionales y código/estado de recuperación.

## B4-12 — Actualización y reinstalación

**Precondiciones:** instalación con datos ficticios B4-09; respaldo B4-10; instalador de laboratorio de versión posterior preparado por separado y etiquetado.

**Pasos:** actualizar sobre la misma ruta; revisar migraciones, datos, owner/DACL y hashes; reinstalar en snapshot clonado; abrir como operador.

**Resultado esperado:** datos conservados; no hay reinicialización ni aplicación arbitraria de ACL; migración usa ruta aprobada y errores se informan.

**Evidencia externa:** hashes/manifiestos de ambos instaladores, logs, consultas de datos y descriptors de seguridad antes/después.

## B4-13 — Desinstalación conservando ProgramData

**Precondiciones:** instalación de laboratorio con datos ficticios y respaldo verificados; snapshot desechable; hashes y contenido inventariado.

**Pasos:** ejecutar desinstalación desde Windows dentro de la VM; inspeccionar binarios, accesos directos, ProgramData, base, configuración, respaldos y logs.

**Resultado esperado:** se retiran binarios/accesos instalados; datos y respaldos permanecen byte por byte; no hay borrado recursivo de ProgramData.

**Evidencia externa:** log/capturas del desinstalador, hashes y listado antes/después, comprobación de rutas conservadas.

## B4-14 — Recuperación tras cierre inesperado

**Precondiciones:** base ficticia y respaldo B4-10 válidos; VM desechable; procedimiento de terminación controlada aprobado; snapshot.

**Pasos:** terminar abruptamente la aplicación durante operaciones seguras y documentadas; reabrir; comprobar lock activo, liberación al cerrar y recuperación/integridad de la DB; revisar último respaldo válido.

**Resultado esperado:** no hay dos procesos restaurando/escribiendo simultáneamente; datos confirmados y respaldo válido disponibles; errores visibles; sin corrupción silenciosa.

**Evidencia externa:** secuencia temporal, logs, códigos, hashes SQLite/backup y procesos/locks observados.

## B4-15 — Revisión de evidencia y decisión

**Precondiciones:** resultados B4-01…B4-14 registrados; carpeta externa completa; snapshot/identidad de VM documentados; revisor distinto del ejecutor disponible.

**Pasos:** revisar cada resultado, comandos, códigos, hashes, capturas y logs; validar que no hay secretos ni SID reales en el paquete de evidencia; comparar manifiestos; registrar bloqueos y firmar el acta según proceso interno.

**Resultado esperado:** cada caso queda aprobado, fallido, bloqueado o no ejecutado con evidencia trazable. B4 global solo puede aprobarse si todos los casos aplicables se ejecutaron en VM limpia, T1-B/Setup/ACL se validaron nativamente y persistencia, restauración y desinstalación concluyeron.

**Evidencia externa:** índice SHA-256 de evidencias, acta revisada y decisión fechada. No crear evidencia retrospectiva ni alterar resultados.

## Comandos para continuar en la VM

Ejecutar desde una copia controlada del repositorio y solo en la VM desechable. Sustituir `<PAQUETE_ONEDIR_VALIDADO>` por un onedir recién construido para el mismo código y `<CARPETA_EVIDENCIA_EXTERNA>` por una ruta fuera del repositorio. No apuntar a ProgramData real ni al host.

```powershell
$ErrorActionPreference = 'Stop'
$Evidence = '<CARPETA_EVIDENCIA_EXTERNA>'
New-Item -ItemType Directory -Path $Evidence -ErrorAction Stop | Out-Null
$HelperOut = Join-Path $env:TEMP ('T1B-helper-lab-' + [guid]::NewGuid().ToString('N'))
& .\venv\Scripts\python.exe .\scripts\compilar_fase10.py *> (Join-Path $Evidence 'build-onedir.txt')
$AppBuildExit = $LASTEXITCODE
"exit_code=$AppBuildExit" | Add-Content (Join-Path $Evidence 'build-onedir.txt')
if ($AppBuildExit -ne 0) { throw "La compilacion onedir fallo: $AppBuildExit" }
# Asignar aquí el candidato exacto que imprimió compilar_fase10.py.
$Package = '<RUTA_TEMP_IMPRESA\dist\SistemaInventarios>'
& .\venv\Scripts\python.exe .\scripts\compilar_preparador_datos.py --modo laboratory --salida $HelperOut *> (Join-Path $Evidence 'build-helper.txt')
$HelperBuildExit = $LASTEXITCODE
"exit_code=$HelperBuildExit" | Add-Content (Join-Path $Evidence 'build-helper.txt')
if ($HelperBuildExit -ne 0) { throw "La compilacion del helper fallo: $HelperBuildExit" }
$Helper = Join-Path $HelperOut 'PreparadorDatos_LAB_NO_ENTREGAR.exe'
$Build = Join-Path $HelperOut 'PreparadorDatos_LAB_NO_ENTREGAR.build.json'
Copy-Item -LiteralPath $Helper -Destination (Join-Path $Package 'PreparadorDatos_LAB_NO_ENTREGAR.exe')
Copy-Item -LiteralPath $Build -Destination (Join-Path $Package 'PreparadorDatos_LAB_NO_ENTREGAR.build.json')
Get-FileHash -Algorithm SHA256 -LiteralPath $Helper | Out-File (Join-Path $Evidence 'helper-sha256.txt')
& .\venv\Scripts\python.exe .\scripts\compilar_instalador.py --paquete $Package --solo-pruebas-vm --iscc 'E:\Inno Setup 7\ISCC.exe' *> (Join-Path $Evidence 'compilacion-consola.txt')
$BuildExit = $LASTEXITCODE
"exit_code=$BuildExit" | Add-Content (Join-Path $Evidence 'compilacion-consola.txt')
if ($BuildExit -ne 0) { throw "La compilacion VM fallo: $BuildExit" }
```

El compilador imprime la ruta TEMP real de la salida. Copiar a la carpeta externa el `marcador_solo_pruebas_vm.json`, `contenido.json`, `archivos.iss`, `compilacion.txt`, metadata, manifiesto e instalador; registrar hashes. Inspeccionar el contenido antes de transferir a la VM. **No ejecutar el instalador en el host.** Ya dentro de la VM, restaurar snapshot, verificar hashes y etiqueta, y seguir B4-01…B4-15 en orden. Setup de laboratorio prepara ProgramData: ejecutarlo únicamente dentro de la VM autorizada y después de registrar snapshot/consentimiento operativo del laboratorio.

## Bloqueos conocidos

- La clave pública confiable, key ID y validaciones provisionadas de producción siguen ausentes; el gate de producción permanece cerrado.
- La integración T1-B, Inno Setup, impersonación, relaciones de proceso/UAC, owner y DACL requieren evidencia nativa en VM Windows 11 limpia.
- El helper de laboratorio compilado localmente no acredita protocolo nativo ni instalación.
- La compilación ISCC requiere un onedir completo y actual; si no está disponible, compilarlo de forma reproducible para el mismo código antes de preparar el paquete VM. No combinar binarios históricos sin procedencia verificada.
- POSIX no es el objetivo declarado y permanece no soportado/no validado para producción.

Decisión B4: **pendiente**. Fecha/revisor: ____________________. Bloqueos/evidencia: ____________________.
