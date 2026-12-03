---
description: Completa y valida de forma integral el cierre de seguridad
  y preparación de entrega del proyecto sistema_inventarios, respetando
  el estado heredado, los límites de autorización y la evidencia real de
  pruebas.
name: cierre-seguridad-inventarios
---

# Skill: cierre de seguridad y entrega de Sistema Inventarios

## Objetivo

Llevar el repositorio `sistema_inventarios` desde su estado actual hasta
un estado técnicamente verificable de cierre de las tareas de seguridad
y preparación de entrega que estén dentro del alcance autorizado.
Trabaja en una intervención integral, no mediante una sucesión de
pequeñas rondas. Al finalizar, produce un informe único y se detiene.

Esta Skill no certifica por sí misma la seguridad ni la aptitud de
entrega. Solo puede declararse aprobado aquello respaldado por código
inspeccionado y pruebas realmente ejecutadas en el entorno indicado.

## Contexto conocido al redactar esta Skill

-   Repositorio: `https://github.com/JoseVictor25/sistema_inventarios`
-   Rama esperada: `continuidad/t1-seguridad`
-   HEAD conocido al último informe:
    `e8bce2418e82239ec687e992a041ddbab7bb6557`
-   El último informe de T1-C5 indicó 88 pruebas aprobadas en una suite
    amplia y una prueba adicional aprobada (89 ejecuciones aprobadas en
    total), `git diff --check` sin errores y ningún cambio de rama/HEAD.
-   T1-C5 NO fue declarada aprobada: la implementación portátil no se
    probó en POSIX real. La rama portátil tiene operaciones basadas en
    rutas con carreras y debe permanecer deshabilitada en ejecutables
    congelados y cuando
    `DJANGO_SETTINGS_MODULE=config.settings.produccion`; solo puede
    usarse en desarrollo/pruebas.
-   Se informó que el estado Git antes y después de la última
    intervención era idéntico. Hay numerosos cambios modificados y
    archivos sin seguimiento preexistentes. No existe checkpoint inicial
    completo que permita atribuir cada línea del contenido heredado.
-   No se debe asumir que el código local coincide con este resumen. La
    inspección actual del repositorio es obligatoria.

## Reglas innegociables

1.  **Inspecciona antes de actuar.** Registra rama, HEAD,
    `git status --short`, diff rastreado, archivos sin seguimiento
    relevantes y estado de los archivos objetivo. No supongas que el
    repositorio está limpio.
2.  **Preserva todos los cambios preexistentes.** No restaures, limpies,
    reformatees, muevas, renombres ni elimines cambios o artefactos no
    creados inequívocamente por esta ejecución. No uses `git reset`,
    `git checkout --`, `git clean`, `git stash`, ni comandos
    destructivos equivalentes.
3.  No atribuyas al trabajo actual cambios que ya existían al iniciar.
    Si no hay checkpoint que permita separar cambios, decláralo
    expresamente.
4.  No hagas commit, push, merge, rebase, cherry-pick ni cambio de rama.
5.  No ejecutes instalador ni desinstalador. No compiles ni ejecutes un
    instalador de producción.
6.  No modifiques `%ProgramData%`, ACL reales, propietarios, SID de
    cuentas reales ni permisos del sistema. No ejecutes preparación real
    de datos.
7.  No cambies Windows, VirtualBox, políticas locales, UAC, cuentas,
    grupos ni configuración de la VM.
8.  No leas, imprimas, copies ni solicites secretos, `.env`,
    credenciales, tokens, claves privadas, bases de datos reales,
    `operador.json` real, SID privados ni datos personales. No incluyas
    esos valores en informes.
9.  No instales software ni dependencias globales sin autorización.
10. No amplíes el alcance hacia una modificación arquitectónica
    sustancial, cambio de política de seguridad o comportamiento de
    producción no previsto. Si es imprescindible, deja el bloqueo
    descrito y solicita autorización; no lo improvises.
11. No ocultes fallos con mocks, skips, relajación de aserciones,
    cambios de ACL, desactivación de validaciones o sustitución de
    pruebas nativas por simulaciones.
12. Distingue siempre: prueba nativa realmente ejecutada, prueba
    simulada, prueba con mocks, prueba omitida y prueba pendiente.
13. Si no puedes ejecutar una prueba en el sistema operativo requerido,
    no la declares aprobada por inferencia.
14. No afirmes haber inspeccionado archivos, ejecutado pruebas o
    validado comportamientos que no hayas observado directamente.
15. Mantén el trabajo dentro de los archivos y tareas identificados en
    el diagnóstico inicial. Para modificar un archivo adicional, solo
    hazlo si es una dependencia directa indispensable para una
    corrección ya autorizada; documenta el motivo. Si implica ampliar
    política o arquitectura, detente.

## Archivos y áreas conocidas

Los siguientes archivos aparecieron en el estado reportado. Verifica su
estado real antes de editarlos:

-   `backend/apps/core/respaldos.py`
-   `desktop/acceso_seguro.py`
-   `backend/apps/core/tests/test_seguridad_respaldos_t1c5.py`
-   `backend/apps/core/tests/test_respaldos_fase9.py`
-   `backend/apps/core/tests/test_respaldos_qr.py`
-   `backend/apps/core/tests/test_arranque_seguro.py`
-   `backend/config/settings/base.py`
-   `desktop/inicializacion.py`
-   `desktop/launcher.py`
-   `desktop/seguridad.py`
-   `desktop/installer/setup.iss`
-   `scripts/compilar_instalador.py`
-   `scripts/tests/test_compilar_instalador.py`
-   `scripts/tests/test_identidad_operador.py`
-   pruebas de T1-A, T1-B, T1-C4 y pruebas relacionadas que existan en
    el repositorio.

No edites automáticamente todos estos archivos. Selecciona solo los
necesarios para corregir hallazgos demostrados.

## Fase 1: inventario y diagnóstico integral

1.  Confirma que estás en `continuidad/t1-seguridad`. Si estás en otra
    rama, no cambies de rama: detente y reporta.
2.  Registra HEAD y comprueba si coincide con el HEAD conocido. Si no
    coincide, no asumas que es un error: identifica el estado actual y
    continúa solo si el contexto es coherente y no hay riesgo de pisar
    trabajo.
3.  Captura `git status --short`, `git diff --stat`, `git diff --check`
    y el diff de los archivos objetivo. Identifica por separado archivos
    modificados y no rastreados.
4.  Inspecciona el código actual y las pruebas completas; no uses
    únicamente informes anteriores.
5.  Elabora una matriz de estado para T1-A, T1-B, T1-C2, T1-C3, T1-C4 y
    T1-C5 con:
    -   requisito;
    -   implementación observada;
    -   prueba que lo demuestra;
    -   entorno real de ejecución;
    -   resultado;
    -   brecha o riesgo pendiente.
6.  Para T1-C5, confirma expresamente que la selección portátil falla de
    forma cerrada en ejecutables congelados y con
    `DJANGO_SETTINGS_MODULE=config.settings.produccion`. Busca vías
    alternativas de activación, imports o fallbacks que permitan usar la
    implementación portátil en producción. No aceptes una simple
    comprobación aislada si existe otra ruta de selección.
7.  Audita las pruebas de C4, incluyendo resolución y comparación de
    SID, rechazo de operador administrador, validación de directorio,
    arranque normal y recuperación. Verifica el binding WinAPI de
    `OpenProcessToken`: debe resolverse desde `advapi32.dll`, con tipos
    y firmas correctos. Confirma que el flujo de recuperación aplica las
    mismas comprobaciones de ruta/seguridad que el arranque normal, no
    una variante más débil.
8.  Audita C2/C3: separación entre paquete de pruebas VM y producción,
    marcador, validación antes y después de compilar, comprobación de
    que el EXE esperado existe y que no se acepta salida vacía, múltiple
    o mal nombrada. Verifica el flujo completo de `/OPERATOR_SID` desde
    compilador hasta Setup y helper; no supongas que un test mock prueba
    la autorización criptográfica.
9.  Audita T1-B sin ejecutar preparación real: método de apertura por
    handles, rechazo de reparse/junction, verificación de destino,
    asignación de owner solo al directorio recién creado, DACL esperada,
    y fallos cerrados.
10. Audita T1-A: canonicalización, firma, clave de confianza y gate de
    producción. Si faltan claves/identificadores/validaciones reales, no
    inventes ni generes una clave de producción; documenta el bloqueo.

## Fase 2: completar T1-C5 y seguridad de respaldos

Trabaja solo sobre defectos demostrados y dentro del alcance:

1.  Mantén la implementación portátil deshabilitada en producción y en
    binarios congelados mientras no exista una implementación POSIX
    segura probada. No presentes la simulación en Windows como evidencia
    POSIX.
2.  En producción, si no existe una implementación segura compatible con
    la plataforma, falla de forma explícita y segura. No hagas fallback
    silencioso a operaciones por ruta.
3.  Verifica el ciclo completo de respaldo SQLite:
    -   el origen debe permanecer fijado y protegido durante toda la
        operación SQLite;
    -   la identidad del origen, archivo de copia, manifiesto y objeto
        publicado debe corresponder al objeto realmente validado;
    -   no basta comparar identidad si otro proceso puede modificar el
        contenido in situ;
    -   la verificación de contenido/hash debe corresponder a bytes
        estables;
    -   los sidecars `-journal`, `-wal` y `-shm` deben detectarse y
        tratarse conforme a una política coherente; nunca validar el
        hash del archivo principal como si representara una base con
        sidecars sin explicar/garantizar consistencia;
    -   una copia no validada no debe publicarse ni entrar en retención.
4.  Comprueba que la publicación de copia y manifiesto no deja estados
    parciales peligrosos. La limpieza de provisionales debe estar
    limitada a los objetos creados por esta operación y verificados por
    identidad.
5.  Comprueba que la retención nunca elimina la base activa, objetos no
    reconocidos, archivos sustituidos ni archivos con identidad distinta
    a la validada.
6.  Comprueba recuperación y copia externa: no crear directorios de
    destino por defecto cuando la política lo prohíbe; si se autoriza
    crear, hacerlo de forma segura; mantener identidad del objeto
    durante lectura, validación y publicación; no borrar un objeto
    sustituido.
7.  Comprueba que el logger rotativo cierra handles/fijaciones en todos
    los caminos de éxito y error, incluidos fallos de apertura, rotación
    y cierre.
8.  Investiga cualquier `PermissionError` reproduciéndolo y localizando
    su causa. No lo tapes con permisos más amplios, mocks ni limpieza
    ignorada.
9.  Si una garantía depende de una API nativa de Windows o POSIX que no
    se puede validar en el entorno disponible, registra la limitación y
    no la declares aprobada.

## Fase 3: implementación POSIX

La falta de prueba POSIX real es un bloqueo explícito para aprobar una
implementación portátil que se pretenda usar en producción.

1.  Primero determina si la plataforma POSIX forma parte del objetivo de
    producción real. No lo supongas.
2.  Si el producto de entrega es exclusivamente Windows, conserva la
    rama portátil deshabilitada en producción y documenta POSIX como no
    soportado/no validado; no intentes implementar una alternativa POSIX
    solo por completar una lista.
3.  Si POSIX sí forma parte del objetivo de producción, no habilites esa
    rama ni afirmes que es segura sin autorización expresa del usuario
    para ampliar el alcance y sin entorno POSIX real disponible.
4.  No simules POSIX sobre Windows como sustituto. Una prueba ejecutada
    con `_DirectorioFijadoPortatil` forzado en Windows solo valida
    lógica de flujo, no semántica de filesystem POSIX.
5.  Si no hay entorno POSIX real, deja la validación pendiente, con
    pasos concretos y criterios para ejecutarla más adelante.

## Fase 4: ejecución de pruebas y evidencia

Ejecuta en el entorno disponible las pruebas relevantes, agrupadas en
una sola ejecución cuando sea razonable. Incluye como mínimo las suites
existentes relacionadas con:

-   `apps.core.tests.test_seguridad_respaldos_t1c5`
-   `apps.core.tests.test_respaldos_fase9`
-   `apps.core.tests.test_respaldos_qr`
-   `apps.core.tests.test_arranque_seguro`
-   `apps.core.tests.test_seguridad_desktop`
-   pruebas de identidad, inicialización, recuperación, release gate,
    preparación owner BA y compilación de instalador.

Adapta nombres solo si el inventario actual demuestra que difieren. No
inventes módulos de prueba.

Registra: - comando exacto; - directorio y sistema operativo; - número
de pruebas aprobadas, fallidas, omitidas y errores; - pruebas nativas,
simuladas y con mocks por separado; - cualquier advertencia, excepción o
limpieza fallida.

Ejecuta también `git diff --check`. No declares suite completa si solo
se ejecutó una selección.

No ejecutes ISCC, instalador, desinstalador, preparación real de
`%ProgramData%`, ni pruebas que alteren ACL/owner reales. La validación
de instalador debe ser estática o mediante tests
unitarios/preprocesamiento seguro ya existente.

## Fase 5: revisión de cambios

Antes de terminar:

1.  Revisa el diff completo de cada archivo modificado por esta
    ejecución.
2.  Verifica que no se alteraron archivos fuera del alcance, salvo
    dependencias directas documentadas.
3.  Verifica que no se relajaron validaciones ni se convirtieron fallos
    en skips.
4.  Verifica que no se añadieron secretos, datos reales o artefactos
    sensibles.
5.  Verifica que no se borraron ni modificaron cambios preexistentes.
6.  Comprueba nuevamente rama, HEAD y `git status --short`; no debe
    haber operaciones Git de publicación.
7.  Si un test falla, investiga y corrige dentro del alcance autorizado;
    repite la suite pertinente y la regresión agrupada. No te detengas
    tras cada hallazgo menor. Si corregir exige ampliar arquitectura o
    política, detente y explica por qué.

## Criterios para declarar estado

No uses un único "aprobado" global si hay plataformas o fases no
validadas. Clasifica cada fase como:

-   **Aprobada en el entorno probado:** código inspeccionado y pruebas
    pertinentes ejecutadas realmente en ese entorno.
-   **Parcial:** parte de la evidencia existe, pero hay brechas
    identificadas.
-   **Pendiente:** no ejecutada o sin evidencia suficiente.
-   **Bloqueada:** requiere autorización, entorno o decisión externa.

T1-C5 no puede declararse aprobada para POSIX hasta que haya pruebas
nativas en un sistema POSIX real. Si producción es exclusivamente
Windows y la rama portátil permanece deshabilitada en producción,
informa por separado la validación Windows y la limitación POSIX.

No declares "listo para entregar" si faltan pruebas requeridas del
producto objetivo, gate de producción, configuración de firma/confianza,
compilación validada del instalador o validación de instalación en el
entorno autorizado.

## Informe final obligatorio

Entrega un único informe en español con estas secciones:

1.  **Resumen ejecutivo:** estado real; sin lenguaje triunfalista.
2.  **Rama y estado inicial/final:** rama, HEAD, `git status`, cambios
    preexistentes y limitaciones para atribuirlos.
3.  **Matriz T1-A/B/C2/C3/C4/C5:** estado, evidencia y brechas.
4.  **Cambios realizados:** archivo, problema, solución y motivo.
5.  **Pruebas:** comandos exactos, entorno, resultados y clasificación
    nativa/simulada/mock/omitida.
6.  **Seguridad de respaldos y recuperación:** origen, copia,
    manifiesto, publicación, retención, sidecars, recuperación, copia
    externa y logger.
7.  **Plataformas:** Windows nativo, VM, POSIX real, simulaciones; no
    mezclar evidencias.
8.  **Riesgos residuales y bloqueos:** qué falta, por qué y qué
    autorización/entorno requiere.
9.  **Diff y alcance:** resumen por archivo y confirmación de que se
    preservaron cambios preexistentes.
10. **Declaración final:** indicar claramente qué está aprobado,
    parcial, pendiente o bloqueado. No afirmar que se completó algo no
    probado.

Al terminar el informe, detente. No hagas commit, push, merge ni
ejecutes pasos posteriores.
