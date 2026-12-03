"""Prueba nativa aislada de cadena TEMP y owner BA; no ejecuta N1.

Todas las creaciones y eliminaciones son relativas a handles verificados.
El único cambio de seguridad es sobre el directorio de prueba creado aquí.
"""
import ctypes
import os
from pathlib import Path
import struct
import sys
import tempfile
import uuid


if os.name != "nt" or struct.calcsize("P") != 8:
    raise SystemExit("Esta prueba requiere Windows x64.")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop.preparacion_owner_ba import (  # noqa: E402
    PreparacionOwnerError,
    SID_BA,
    SE_FILE_OBJECT,
    OWNER_SECURITY_INFORMATION,
    Win32SecurityApi,
)


def owner_is_ba(api, handle):
    owner = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    status = api.advapi32.GetSecurityInfo(
        handle,
        SE_FILE_OBJECT,
        OWNER_SECURITY_INFORMATION,
        ctypes.byref(owner),
        None,
        None,
        None,
        ctypes.byref(descriptor),
    )
    try:
        if status != 0:
            raise PreparacionOwnerError(
                f"GetSecurityInfo falló (WinError {status})."
            )
        if not descriptor.value or not owner.value:
            raise PreparacionOwnerError(
                "GetSecurityInfo no devolvió descriptor y SID owner válidos."
            )
        ba = api._sid_pointer(SID_BA)
        try:
            return bool(api.advapi32.EqualSid(owner, ba))
        finally:
            _local_free(api, ba, "SID BA")
    finally:
        # owner apunta dentro del descriptor; solo se libera el descriptor.
        if descriptor.value:
            _local_free(api, descriptor, "descriptor de seguridad")


def _local_free(api, pointer, label):
    # LocalFree devuelve NULL al liberar correctamente; en error devuelve
    # el handle que no pudo liberar.
    if api.kernel32.LocalFree(pointer):
        raise PreparacionOwnerError(f"LocalFree no pudo liberar {label}.")


def cleanup_created(api, entries):
    """entries contiene (handle, creado_por_esta_prueba, etiqueta)."""
    errors = []
    for handle, created, label in reversed(entries):
        if created:
            try:
                api.delete_directory_handle(handle)
            except BaseException as exc:
                errors.append(f"no se pudo eliminar {label} por handle: {exc}")
        try:
            api.close_handle(handle)
        except BaseException as exc:
            errors.append(f"no se pudo cerrar handle de {label}: {exc}")
    return errors


def main():
    api = Win32SecurityApi()
    temp_path = Path(tempfile.gettempdir())

    # La cadena completa queda abierta durante cada bloque; cualquier fallo
    # al abrirla ocurre antes de crear o modificar un objeto.
    with api.open_directory_chain(temp_path) as temp_handle:
        api.verify_handle_not_reparse(temp_handle)
    print(f"PASS: cadena TEMP abierta y verificada: {temp_path}")

    with api.effective_token() as token:
        if not api.ba_owner_assignable(token):
            raise PreparacionOwnerError(
                "El grupo BA del token no es asignable como owner; no se crea prueba."
            )

    entries = []
    try:
        with api.open_directory_chain(temp_path) as temp_handle:
            api.verify_handle_not_reparse(temp_handle)

            root_name = f"t1b-owner-test-{uuid.uuid4().hex}"
            root_handle, root_created = api.create_child_directory(
                temp_handle, root_name
            )
            entries.append((root_handle, root_created, "raíz de prueba"))
            if not root_created:
                raise PreparacionOwnerError(
                    "La API no confirmó que la raíz nueva fue creada; no se continúa."
                )
            api.verify_handle_not_reparse(root_handle)

            probe_handle, probe_created = api.create_child_directory(
                root_handle, "owner-probe"
            )
            entries.append((probe_handle, probe_created, "objeto owner-probe"))
            if not probe_created:
                raise PreparacionOwnerError(
                    "La API no confirmó que owner-probe fue creado; no se cambia owner."
                )
            api.verify_handle_not_reparse(probe_handle)

            # No se habilitan privilegios. El preflight exige BA asignable.
            with api.effective_token() as token:
                if not api.ba_owner_assignable(token):
                    raise PreparacionOwnerError(
                        "BA dejó de ser asignable; se omite SetSecurityInfo."
                    )
                api.set_owner_ba(probe_handle)

            api.verify_handle_not_reparse(probe_handle)
            if not owner_is_ba(api, probe_handle):
                raise PreparacionOwnerError(
                    "La lectura por handle no confirmó BUILTIN\\Administradores como owner."
                )
            print("PASS: owner BA asignado y leído en el objeto temporal aislado.")
    finally:
        errors = cleanup_created(api, entries)

    if errors:
        raise PreparacionOwnerError(
            "Residuo temporal reportado; no se intentó limpiar por ruta: "
            + " | ".join(errors)
        )
    print("PASS: objetos creados eliminados por handle y handles cerrados.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"FAIL: {exc}") from exc
