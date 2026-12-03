"""Broker T1-B aislado: Setup elevado autentica al usuario pre-UAC por named pipe.

El servidor solo acepta un cliente local, de la misma sesion y del mismo helper.
La identidad se obtiene del token de hilo despues de ImpersonateNamedPipeClient;
ningun SID llega por argumento, archivo o variable de entorno.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import tempfile
import threading
import time
import uuid

CONTRACT = "T1B-IPC-1"
PIPE_PREFIX = r"\\.\pipe\SistemaInventarios-T1B-"
PIPE_ACCESS_DUPLEX = 0x00000003
FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
FILE_FLAG_OVERLAPPED = 0x40000000
PIPE_TYPE_MESSAGE = 0x00000004
PIPE_READMODE_MESSAGE = 0x00000002
PIPE_WAIT = 0
PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
PIPE_UNLIMITED_INSTANCES = 255
ERROR_IO_PENDING = 997
ERROR_PIPE_CONNECTED = 535
ERROR_BROKEN_PIPE = 109
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
INFINITE = 0xFFFFFFFF
TOKEN_QUERY = 0x0008
TOKEN_USER_CLASS = 1
TOKEN_GROUPS_CLASS = 2
TOKEN_ELEVATION_TYPE_CLASS = 18
TOKEN_ELEVATION_CLASS = 20
TOKEN_SESSION_ID_CLASS = 12
TOKEN_TYPE_CLASS = 8
TOKEN_IMPERSONATION = 2
TOKEN_ELEVATION_TYPE_DEFAULT = 1
TOKEN_ELEVATION_TYPE_FULL = 2
TOKEN_ELEVATION_TYPE_LIMITED = 3
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SECURITY_IMPERSONATION = 2
SID_BA = "S-1-5-32-544"
SID_INTERACTIVE = "S-1-5-4"
SID_AUTHENTICATED_USERS = "S-1-5-11"
SID_RESERVED = {"S-1-5-18", "S-1-5-19", "S-1-5-20", SID_BA}
MAX_CHALLENGE_AGE_MS = 90_000
HANDSHAKE_MAGIC = b"SI-T1B-IPC1\x00"
_T1B_LAB_DIAGNOSTIC_LOCK = threading.Lock()
_T1B_LAB_DIAGNOSTIC_FD = None
_T1B_LAB_DIAGNOSTIC_PATH = None


class _DiagnosticFailureBoundary:
    """Swallow failures only while executing best-effort diagnostic work."""

    def __enter__(self):
        return self

    def __exit__(self, _exception_type, _exception, _traceback):
        return True


_T1B_DIAGNOSTIC_FAILURE_BOUNDARY = _DiagnosticFailureBoundary()


def _emit_ancestry_diagnostic(enabled, event, **fields):
    """Append non-secret diagnostics to a unique laboratory-only TEMP JSONL file."""
    global _T1B_LAB_DIAGNOSTIC_FD, _T1B_LAB_DIAGNOSTIC_PATH
    if not enabled:
        return
    try:
        record = (json.dumps({"event": event, **fields}, sort_keys=True,
                             separators=(",", ":")) + "\n").encode("utf-8")
        with _T1B_LAB_DIAGNOSTIC_LOCK:
            if _T1B_LAB_DIAGNOSTIC_FD is None:
                pid = os.getpid()
                prefix = f"T1B_LAB_DIAGNOSTIC_{pid}_{uuid.uuid4().hex}_"
                _T1B_LAB_DIAGNOSTIC_FD, _T1B_LAB_DIAGNOSTIC_PATH = tempfile.mkstemp(
                    prefix=prefix, suffix=".jsonl", dir=tempfile.gettempdir())
            remaining = memoryview(record)
            while remaining:
                written = os.write(_T1B_LAB_DIAGNOSTIC_FD, remaining)
                if written <= 0:
                    return
                remaining = remaining[written:]
    except BaseException:
        # Diagnostics are best-effort; they never affect authentication results.
        return


def _record_native_exception(enabled, stage, exc, **fields):
    try:
        _emit_ancestry_diagnostic(enabled, "native_query_exception", stage=stage,
                                  exception_type=type(exc).__name__,
                                  winerror=getattr(exc, "winerror", None),
                                  errno=getattr(exc, "errno", None), message=str(exc), **fields)
    except BaseException:
        # Exception formatting and field construction are diagnostic work too.
        return


class OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_size_t), ("InternalHigh", ctypes.c_size_t),
                ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE)]


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", wintypes.LPVOID), ("Attributes", wintypes.DWORD)]


class NativePipeError(RuntimeError):
    pass


class NativeWindows:
    def __init__(self):
        if os.name != "nt":
            raise NativePipeError("T1-B IPC solo esta disponible en Windows.")
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.a = ctypes.WinDLL("advapi32", use_last_error=True)
        self.n = ctypes.WinDLL("ntdll")
        self._prototypes()

    def _prototypes(self):
        H, D, B, P = ctypes.c_void_p, wintypes.DWORD, wintypes.BOOL, ctypes.POINTER
        self.k.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR, D, D, D, D, D, D, P(SECURITY_ATTRIBUTES)]
        self.k.CreateNamedPipeW.restype = H
        self.k.CreateFileW.argtypes = [wintypes.LPCWSTR, D, D, H, D, D, H]
        self.k.CreateFileW.restype = H
        self.k.ConnectNamedPipe.argtypes = [H, P(OVERLAPPED)]
        self.k.ConnectNamedPipe.restype = B
        self.k.DisconnectNamedPipe.argtypes = [H]
        self.k.DisconnectNamedPipe.restype = B
        self.k.CreateEventW.argtypes = [H, B, B, wintypes.LPCWSTR]
        self.k.CreateEventW.restype = H
        self.k.WaitForSingleObject.argtypes = [H, D]
        self.k.WaitForSingleObject.restype = D
        self.k.CancelIoEx.argtypes = [H, P(OVERLAPPED)]
        self.k.CancelIoEx.restype = B
        self.k.GetOverlappedResult.argtypes = [H, P(OVERLAPPED), P(D), B]
        self.k.GetOverlappedResult.restype = B
        self.k.ReadFile.argtypes = [H, H, D, P(D), P(OVERLAPPED)]
        self.k.ReadFile.restype = B
        self.k.WriteFile.argtypes = [H, H, D, P(D), P(OVERLAPPED)]
        self.k.WriteFile.restype = B
        self.k.FlushFileBuffers.argtypes = [H]
        self.k.FlushFileBuffers.restype = B
        self.k.WaitNamedPipeW.argtypes = [wintypes.LPCWSTR, D]
        self.k.WaitNamedPipeW.restype = B
        self.k.GetNamedPipeClientProcessId.argtypes = [H, P(D)]
        self.k.GetNamedPipeClientProcessId.restype = B
        self.k.GetNamedPipeServerProcessId.argtypes = [H, P(D)]
        self.k.GetNamedPipeServerProcessId.restype = B
        self.k.GetNamedPipeClientSessionId.argtypes = [H, P(D)]
        self.k.GetNamedPipeClientSessionId.restype = B
        self.k.GetNamedPipeServerSessionId.argtypes = [H, P(D)]
        self.k.GetNamedPipeServerSessionId.restype = B
        self.k.ProcessIdToSessionId.argtypes = [D, P(D)]
        self.k.ProcessIdToSessionId.restype = B
        self.k.OpenProcess.argtypes = [D, B, D]
        self.k.OpenProcess.restype = H
        self.k.OpenProcessToken.argtypes = [H, D, P(H)]
        self.k.OpenProcessToken.restype = B
        self.k.OpenThreadToken.argtypes = [H, D, B, P(H)]
        self.k.OpenThreadToken.restype = B
        self.k.GetCurrentThread.argtypes = []
        self.k.GetCurrentThread.restype = H
        self.k.GetCurrentProcessId.argtypes = []
        self.k.GetCurrentProcessId.restype = D
        self.k.CloseHandle.argtypes = [H]
        self.k.CloseHandle.restype = B
        self.k.QueryFullProcessImageNameW.argtypes = [H, D, wintypes.LPWSTR, P(D)]
        self.k.QueryFullProcessImageNameW.restype = B
        self.k.GetTickCount64.argtypes = []
        self.k.GetTickCount64.restype = ctypes.c_ulonglong
        self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR, D, P(H), P(D)]
        self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = B
        self.a.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, P(H)]
        self.a.ConvertStringSidToSidW.restype = B
        self.a.ConvertSidToStringSidW.argtypes = [H, P(wintypes.LPWSTR)]
        self.a.ConvertSidToStringSidW.restype = B
        self.a.GetTokenInformation.argtypes = [H, D, H, D, P(D)]
        self.a.GetTokenInformation.restype = B
        self.a.EqualSid.argtypes = [H, H]
        self.a.EqualSid.restype = B
        self.a.IsValidSid.argtypes = [H]
        self.a.IsValidSid.restype = B
        self.a.GetLengthSid.argtypes = [H]
        self.a.GetLengthSid.restype = D
        self.a.ImpersonateNamedPipeClient.argtypes = [H]
        self.a.ImpersonateNamedPipeClient.restype = B
        self.a.RevertToSelf.argtypes = []
        self.a.RevertToSelf.restype = B
        self.a.CheckTokenMembership.argtypes = [H, H, P(B)]
        self.a.CheckTokenMembership.restype = B
        self.k.LocalFree.argtypes = [H]
        self.k.LocalFree.restype = H
        self.n.NtQueryInformationProcess.argtypes = [H, wintypes.ULONG, H,
                                                    wintypes.ULONG, P(wintypes.ULONG)]
        self.n.NtQueryInformationProcess.restype = ctypes.c_long

    @staticmethod
    def _check(ok, message):
        if not ok:
            raise NativePipeError(f"{message} (WinError {ctypes.get_last_error()}).")

    def token_info(self, token, info_class):
        needed = wintypes.DWORD()
        ctypes.set_last_error(0)
        self.a.GetTokenInformation(token, info_class, None, 0, ctypes.byref(needed))
        if not needed.value or needed.value > 1024 * 1024:
            raise NativePipeError("No se pudo determinar el tamano de la informacion del token.")
        buf = ctypes.create_string_buffer(needed.value)
        returned = wintypes.DWORD()
        self._check(self.a.GetTokenInformation(token, info_class, buf, needed.value,
                                               ctypes.byref(returned)),
                    "GetTokenInformation fallo")
        if returned.value < 4 or returned.value > needed.value:
            raise NativePipeError("GetTokenInformation devolvio un tamano incoherente.")
        return buf, returned.value

    def token_sid(self, token):
        buf, size = self.token_info(token, TOKEN_USER_CLASS)
        if size < ctypes.sizeof(ctypes.c_void_p):
            raise NativePipeError("TOKEN_USER incompleto.")
        sid = ctypes.c_void_p.from_buffer(buf).value
        return self.sid_string(sid)

    def sid_string(self, sid):
        if not sid or not self.a.IsValidSid(sid):
            raise NativePipeError("El token contiene un SID invalido.")
        text = wintypes.LPWSTR()
        self._check(self.a.ConvertSidToStringSidW(sid, ctypes.byref(text)),
                    "ConvertSidToStringSidW fallo")
        try:
            return text.value
        finally:
            self.k.LocalFree(ctypes.cast(text, ctypes.c_void_p))

    def token_groups(self, token):
        buf, size = self.token_info(token, TOKEN_GROUPS_CLASS)
        count = wintypes.DWORD.from_buffer(buf).value
        base = ctypes.addressof(buf)
        offset = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4
        item_size = ctypes.sizeof(SID_AND_ATTRIBUTES)
        if count > 4096 or offset + count * item_size > size:
            raise NativePipeError("TOKEN_GROUPS contiene un numero o tamano invalido.")
        groups = []
        for index in range(count):
            item = SID_AND_ATTRIBUTES.from_address(base + offset + index * item_size)
            groups.append((self.sid_string(item.Sid), item.Attributes))
        return groups

    def validate_standard_token(self, token, session_id):
        elevation, _ = self.token_info(token, TOKEN_ELEVATION_CLASS)
        if wintypes.DWORD.from_buffer(elevation).value != 0:
            raise PermissionError("La identidad cliente esta elevada; se requiere el usuario original estandar.")
        elevation_type, _ = self.token_info(token, TOKEN_ELEVATION_TYPE_CLASS)
        if wintypes.DWORD.from_buffer(elevation_type).value != TOKEN_ELEVATION_TYPE_DEFAULT:
            raise PermissionError("Se rechazo una identidad administradora filtrada o dividida.")
        token_session, _ = self.token_info(token, TOKEN_SESSION_ID_CLASS)
        if wintypes.DWORD.from_buffer(token_session).value != session_id or session_id == 0:
            raise PermissionError("La identidad cliente no pertenece a la sesion interactiva de Setup.")
        sid = self.token_sid(token)
        if sid in SID_RESERVED:
            raise PermissionError("La identidad cliente no es una cuenta de operador valida.")
        groups = self.token_groups(token)
        group_sids = {entry[0] for entry in groups}
        if SID_BA in group_sids:
            raise PermissionError("No se permite una cuenta administradora como operador.")
        if SID_INTERACTIVE not in group_sids or SID_AUTHENTICATED_USERS not in group_sids:
            raise PermissionError("El token cliente no es una identidad interactiva autenticada.")
        return sid

    def is_elevated_ba(self, token):
        elevated, _ = self.token_info(token, TOKEN_ELEVATION_CLASS)
        if wintypes.DWORD.from_buffer(elevated).value != 1:
            raise PermissionError("El servidor T1-B debe ejecutarse elevado.")
        ba = ctypes.c_void_p()
        self._check(self.a.ConvertStringSidToSidW(SID_BA, ctypes.byref(ba)),
                    "No se pudo preparar SID de BA")
        try:
            member = wintypes.BOOL()
            self._check(self.a.CheckTokenMembership(token, ba, ctypes.byref(member)),
                        "CheckTokenMembership fallo")
            if not member.value:
                raise PermissionError("BA no esta habilitado en el token del servidor.")
        finally:
            self.k.LocalFree(ba)

    def parent_pid(self, pid, *, diagnostic=False):
        ctypes.set_last_error(0)
        try:
            process = self.k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        except Exception as exc:
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _record_native_exception(diagnostic, "OpenProcess", exc, pid=pid)
            raise
        if not process:
            error = ctypes.get_last_error()
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "native_query_error",
                                          stage="OpenProcess", pid=pid, winerror=error,
                                          exception_type="NativePipeError")
            raise NativePipeError("No se pudo fijar el proceso que inicia Setup.")
        class PBI(ctypes.Structure):
            _fields_ = [("Reserved1", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
                        ("Reserved2", ctypes.c_void_p * 2), ("UniqueProcessId", ctypes.c_void_p),
                        ("InheritedFromUniqueProcessId", ctypes.c_void_p)]
        try:
            pbi = PBI()
            returned = wintypes.ULONG()
            try:
                status = self.n.NtQueryInformationProcess(
                    process, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), ctypes.byref(returned))
            except Exception as exc:
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _record_native_exception(diagnostic, "NtQueryInformationProcess", exc,
                                             pid=pid)
                raise
            if status < 0 or returned.value != ctypes.sizeof(pbi):
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _emit_ancestry_diagnostic(
                        diagnostic, "native_query_error", stage="NtQueryInformationProcess",
                        pid=pid, ntstatus=int(status), returned_length=int(returned.value),
                        expected_length=ctypes.sizeof(pbi), exception_type="NativePipeError")
                raise NativePipeError("No se pudo consultar el proceso padre del helper.")
            parent = int(pbi.InheritedFromUniqueProcessId or 0)
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "parent_pid", pid=pid,
                                          parent_pid=parent)
            return parent
        finally:
            self.k.CloseHandle(process)

    def is_setup_process_or_onefile_child(self, pid, setup_pid, *, diagnostic=False):
        """Accept Setup -> helper directly or Setup -> PyInstaller bootloader -> child.

        PyInstaller onefile runs application code in a second process. The
        bootloader is still the direct child launched by Setup; the Python
        process must therefore prove both links and the bootloader image.
        """
        try:
            child_session, setup_session = wintypes.DWORD(), wintypes.DWORD()
            for queried_pid, output, label in (
                    (pid, child_session, "current_process"),
                    (setup_pid, setup_session, "setup")):
                ctypes.set_last_error(0)
                try:
                    ok = self.k.ProcessIdToSessionId(queried_pid, ctypes.byref(output))
                except Exception as exc:
                    with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                        _record_native_exception(diagnostic, "ProcessIdToSessionId", exc,
                                                 subject=label, pid=queried_pid)
                    raise
                if not ok:
                    error = ctypes.get_last_error()
                    with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                        _emit_ancestry_diagnostic(
                            diagnostic, "native_query_error", stage="ProcessIdToSessionId",
                            subject=label, pid=queried_pid, winerror=error,
                            exception_type="NativePipeError")
                    raise NativePipeError("No se pudo determinar la sesion del proceso.")
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _emit_ancestry_diagnostic(diagnostic, "session_query", subject=label,
                                              pid=queried_pid, success=True,
                                              session_id=int(output.value))
            same_session = child_session.value != 0 and child_session.value == setup_session.value
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "comparison",
                                          check="same_nonzero_session",
                                          result=bool(same_session),
                                          current_session=int(child_session.value),
                                          setup_session=int(setup_session.value))
            if not same_session:
                return False
            parent = (self.parent_pid(pid, diagnostic=True) if diagnostic
                      else self.parent_pid(pid))
            if parent == setup_pid:
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _emit_ancestry_diagnostic(diagnostic, "comparison",
                                              check="direct_setup_parent", result=True,
                                              parent_pid=parent, setup_pid=setup_pid)
                return True
            if parent <= 0 or parent == pid:
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _emit_ancestry_diagnostic(diagnostic, "comparison",
                                              check="valid_intermediate_pid", result=False,
                                              parent_pid=parent, current_pid=pid)
                return False
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "comparison",
                                          check="direct_setup_parent", result=False,
                                          parent_pid=parent, setup_pid=setup_pid)
            expected_image = os.path.normcase(os.path.realpath(sys.executable))
            actual_image = (self.process_image(parent, diagnostic=True) if diagnostic
                            else self.process_image(parent))
            same_image = actual_image == expected_image
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "comparison", check="intermediate_image",
                                          result=bool(same_image), intermediate_pid=parent,
                                          actual_image=actual_image, expected_image=expected_image)
            if not same_image:
                return False
            bootloader_parent = (self.parent_pid(parent, diagnostic=True) if diagnostic
                                 else self.parent_pid(parent))
            same_bootloader_parent = bootloader_parent == setup_pid
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(
                    diagnostic, "comparison", check="bootloader_parent_is_setup",
                    result=bool(same_bootloader_parent), bootloader_pid=parent,
                    bootloader_parent_pid=bootloader_parent, setup_pid=setup_pid)
            if not same_bootloader_parent:
                return False
            bootloader_session = wintypes.DWORD()
            ctypes.set_last_error(0)
            try:
                ok = self.k.ProcessIdToSessionId(parent, ctypes.byref(bootloader_session))
            except Exception as exc:
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _record_native_exception(diagnostic, "ProcessIdToSessionId", exc,
                                             subject="bootloader", pid=parent)
                raise
            if not ok:
                error = ctypes.get_last_error()
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _emit_ancestry_diagnostic(
                        diagnostic, "native_query_error", stage="ProcessIdToSessionId",
                        subject="bootloader", pid=parent, winerror=error,
                        exception_type="NativePipeError")
                raise NativePipeError("No se pudo determinar la sesion del bootloader")
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "session_query", subject="bootloader",
                                          pid=parent, success=True,
                                          session_id=int(bootloader_session.value))
            same_bootloader_session = (child_session.value != 0
                                       and child_session.value == bootloader_session.value)
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(
                    diagnostic, "comparison", check="same_nonzero_bootloader_session",
                    result=bool(same_bootloader_session),
                    current_session=int(child_session.value),
                    bootloader_session=int(bootloader_session.value))
            return same_bootloader_session
        except (NativePipeError, OSError) as exc:
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "validation_exception",
                                          exception_type=type(exc).__name__, message=str(exc))
            return False

    def process_image(self, pid, *, diagnostic=False):
        ctypes.set_last_error(0)
        try:
            process = self.k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        except Exception as exc:
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _record_native_exception(diagnostic, "OpenProcess", exc, pid=pid)
            raise
        if not process:
            error = ctypes.get_last_error()
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "native_query_error",
                                          stage="OpenProcess", pid=pid, winerror=error,
                                          exception_type="NativePipeError")
            raise NativePipeError("No se pudo abrir el proceso del otro extremo del pipe.")
        try:
            buf = ctypes.create_unicode_buffer(32768)
            length = wintypes.DWORD(len(buf))
            ctypes.set_last_error(0)
            try:
                ok = self.k.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(length))
            except Exception as exc:
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _record_native_exception(diagnostic, "QueryFullProcessImageNameW", exc,
                                             pid=pid)
                raise
            if not ok:
                error = ctypes.get_last_error()
                with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                    _emit_ancestry_diagnostic(
                        diagnostic, "native_query_error", stage="QueryFullProcessImageNameW",
                        pid=pid, winerror=error, exception_type="NativePipeError")
                raise NativePipeError("No se pudo verificar la imagen del otro extremo")
            image = os.path.normcase(os.path.realpath(buf.value))
            with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                _emit_ancestry_diagnostic(diagnostic, "process_image", pid=pid, image=image)
            return image
        finally:
            self.k.CloseHandle(process)

    def process_token(self, pid):
        process = self.k.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not process:
            raise NativePipeError("No se pudo abrir el proceso del otro extremo del pipe.")
        token = ctypes.c_void_p()
        try:
            self._check(self.k.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)),
                        "OpenProcessToken fallo")
            return process, token
        except Exception:
            self.k.CloseHandle(process)
            raise


def _overlapped_io(api, handle, write_data=None, read_size=0, timeout_ms=30_000):
    event = api.k.CreateEventW(None, True, False, None)
    if not event:
        raise NativePipeError("CreateEventW fallo.")
    ov = OVERLAPPED()
    ov.hEvent = event
    transferred = wintypes.DWORD()
    if write_data is not None:
        buf = ctypes.create_string_buffer(write_data)
        ok = api.k.WriteFile(handle, buf, len(write_data), ctypes.byref(transferred), ctypes.byref(ov))
    else:
        buf = ctypes.create_string_buffer(read_size)
        ok = api.k.ReadFile(handle, buf, read_size, ctypes.byref(transferred), ctypes.byref(ov))
    error = ctypes.get_last_error() if not ok else 0
    try:
        if not ok and error != ERROR_IO_PENDING:
            raise NativePipeError(f"Lectura/escritura del pipe fallo (WinError {error}).")
        if not ok:
            wait = api.k.WaitForSingleObject(event, timeout_ms)
            if wait == WAIT_TIMEOUT:
                api.k.CancelIoEx(handle, ctypes.byref(ov))
                api.k.WaitForSingleObject(event, INFINITE)
                raise TimeoutError("Tiempo de espera agotado en el canal T1-B.")
            if wait != WAIT_OBJECT_0:
                raise NativePipeError("WaitForSingleObject fallo en el canal T1-B.")
            api._check(api.k.GetOverlappedResult(handle, ctypes.byref(ov),
                                                  ctypes.byref(transferred), False),
                       "GetOverlappedResult fallo")
        if write_data is not None:
            if transferred.value != len(write_data):
                raise NativePipeError("Escritura parcial en el canal T1-B.")
            return b""
        return bytes(buf.raw[:transferred.value])
    finally:
        api.k.CloseHandle(event)


def crear_sesion(setup_pid, *, diagnostic=False):
    """Challenge criptografico y caducidad monotona; stdout no contiene identidad."""
    api = NativeWindows()
    current_pid = int(api.k.GetCurrentProcessId())
    with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
        _emit_ancestry_diagnostic(diagnostic, "challenge_process", current_pid=current_pid,
                                  setup_pid=int(setup_pid))
    same_process = setup_pid == current_pid
    with _T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
        _emit_ancestry_diagnostic(diagnostic, "comparison", check="current_pid_is_setup_pid",
                              result=bool(same_process), current_pid=current_pid,
                              setup_pid=int(setup_pid))
    if (not same_process
            and not api.is_setup_process_or_onefile_child(
                current_pid, setup_pid, diagnostic=diagnostic)):
        raise PermissionError("La solicitud de desafio no procede de la ejecucion Setup indicada.")
    nonce = secrets.token_hex(32)
    deadline = int(api.k.GetTickCount64()) + MAX_CHALLENGE_AGE_MS
    return {"schema": CONTRACT, "nonce": nonce, "deadline_ms": deadline,
            "setup_pid": setup_pid}


def _pipe_path(nonce):
    if len(nonce) != 64 or any(ch not in "0123456789abcdef" for ch in nonce):
        raise ValueError("Desafio T1-B malformado.")
    return PIPE_PREFIX + nonce


def _create_pipe(api, name):
    descriptor = ctypes.c_void_p()
    size = wintypes.DWORD()
    # Authenticated Users pueden conectar; el servidor rechaza remotos y autentica
    # el token cliente. La DACL propia del pipe no da acceso a invitados/anónimos.
    api._check(api.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        "D:P(A;;GA;;;AU)", 1, ctypes.byref(descriptor), ctypes.byref(size)),
        "No se pudo construir DACL del canal local")
    try:
        sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False)
        handle = api.k.CreateNamedPipeW(
            name, PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE | FILE_FLAG_OVERLAPPED,
            PIPE_TYPE_MESSAGE | PIPE_READMODE_MESSAGE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
            1, 4096, 4096, 0, ctypes.byref(sa))
        invalid = ctypes.c_void_p(-1).value
        if not handle or handle == invalid:
            raise NativePipeError(f"CreateNamedPipeW fallo (WinError {ctypes.get_last_error()}).")
        return handle
    finally:
        api.k.LocalFree(descriptor)


def _connect_server(api, pipe, timeout_ms=30_000):
    event = api.k.CreateEventW(None, True, False, None)
    if not event:
        raise NativePipeError("No se pudo crear evento de conexion.")
    ov = OVERLAPPED()
    ov.hEvent = event
    try:
        if api.k.ConnectNamedPipe(pipe, ctypes.byref(ov)):
            return
        error = ctypes.get_last_error()
        if error == ERROR_PIPE_CONNECTED:
            return
        if error != ERROR_IO_PENDING:
            raise NativePipeError(f"ConnectNamedPipe fallo (WinError {error}).")
        wait = api.k.WaitForSingleObject(event, timeout_ms)
        if wait == WAIT_TIMEOUT:
            api.k.CancelIoEx(pipe, ctypes.byref(ov))
            api.k.WaitForSingleObject(event, INFINITE)
            raise TimeoutError("El cliente original no se conecto al canal T1-B.")
        if wait != WAIT_OBJECT_0:
            raise NativePipeError("Fallo la espera de conexion T1-B.")
        transferred = wintypes.DWORD()
        api._check(api.k.GetOverlappedResult(pipe, ctypes.byref(ov),
                                              ctypes.byref(transferred), False),
                   "No se completo la conexion T1-B")
    finally:
        api.k.CloseHandle(event)


def _open_thread_token(api):
    token = ctypes.c_void_p()
    api._check(api.k.OpenThreadToken(api.k.GetCurrentThread(), TOKEN_QUERY, True,
                                     ctypes.byref(token)),
               "OpenThreadToken fallo despues de suplantar cliente")
    return token


def _authenticate_client(api, pipe, setup_pid):
    client_pid, client_session = wintypes.DWORD(), wintypes.DWORD()
    api._check(api.k.GetNamedPipeClientProcessId(pipe, ctypes.byref(client_pid)),
               "No se pudo obtener PID del cliente")
    api._check(api.k.GetNamedPipeClientSessionId(pipe, ctypes.byref(client_session)),
               "No se pudo obtener sesion del cliente")
    current_session = wintypes.DWORD()
    api._check(api.k.ProcessIdToSessionId(api.k.GetCurrentProcessId(), ctypes.byref(current_session)),
               "No se pudo determinar sesion del servidor")
    if client_session.value == 0 or client_session.value != current_session.value:
        raise PermissionError("Cliente fuera de la sesion interactiva de Setup.")
    if not api.is_setup_process_or_onefile_child(client_pid.value, setup_pid):
        raise PermissionError("El cliente no fue iniciado directamente por esta ejecucion de Setup.")
    if api.process_image(client_pid.value) != os.path.normcase(os.path.realpath(sys.executable)):
        raise PermissionError("El cliente no es la imagen PreparadorDatos verificada.")

    if not api.a.ImpersonateNamedPipeClient(pipe):
        raise PermissionError(f"ImpersonateNamedPipeClient fallo (WinError {ctypes.get_last_error()}).")
    token = None
    sid = None
    revert_error = None
    try:
        token = _open_thread_token(api)
        sid = api.validate_standard_token(token, client_session.value)
        # El SID solo se conserva en memoria dentro del servidor privilegiado.
        if sid in SID_RESERVED:
            raise PermissionError("SID reservado rechazado como operador.")
    finally:
        if token:
            api.k.CloseHandle(token)
        if not api.a.RevertToSelf():
            revert_error = ctypes.get_last_error()
    if revert_error is not None:
        raise PermissionError(f"RevertToSelf fallo (WinError {revert_error}); se aborta sin preparar datos.")
    return sid


def _validate_server_from_client(api, pipe, setup_pid):
    server_pid, server_session = wintypes.DWORD(), wintypes.DWORD()
    api._check(api.k.GetNamedPipeServerProcessId(pipe, ctypes.byref(server_pid)),
               "No se pudo obtener PID del servidor")
    api._check(api.k.GetNamedPipeServerSessionId(pipe, ctypes.byref(server_session)),
               "No se pudo obtener sesion del servidor")
    own_session = wintypes.DWORD()
    api._check(api.k.ProcessIdToSessionId(api.k.GetCurrentProcessId(), ctypes.byref(own_session)),
               "No se pudo determinar sesion cliente")
    if server_session.value != own_session.value or server_session.value == 0:
        raise PermissionError("El servidor pertenece a otra sesion.")
    if server_pid.value == api.k.GetCurrentProcessId() or setup_pid <= 0:
        raise PermissionError("El extremo servidor del canal no es valido.")
    # Un nonce expuesto como argumento no autentica por si solo el pipe. Fijar
    # tambien la relacion de procesos y la imagen exacta del helper evita
    # aceptar una instancia que haya ganado una carrera por el nombre del pipe.
    if not api.is_setup_process_or_onefile_child(server_pid.value, setup_pid):
        raise PermissionError("El servidor no fue iniciado directamente por esta ejecucion de Setup.")
    if api.process_image(server_pid.value) != os.path.normcase(os.path.realpath(sys.executable)):
        raise PermissionError("El servidor del canal no es el helper extraido por Setup.")
    return server_pid.value


def _server(args, build_mode):
    api = NativeWindows()
    if not api.is_setup_process_or_onefile_child(
            api.k.GetCurrentProcessId(), args.setup_pid):
        raise PermissionError("El servidor T1-B no fue iniciado por esta ejecucion de Setup.")
    now = int(api.k.GetTickCount64())
    if args.deadline_ms <= now or args.deadline_ms - now > MAX_CHALLENGE_AGE_MS:
        raise TimeoutError("El desafio T1-B ya vencio.")
    process, token = api.process_token(api.k.GetCurrentProcessId())
    try:
        api.is_elevated_ba(token)
    finally:
        api.k.CloseHandle(token)
        api.k.CloseHandle(process)

    pipe_name = _pipe_path(args.nonce)
    pipe = _create_pipe(api, pipe_name)
    try:
        _connect_server(api, pipe)
        request = _overlapped_io(api, pipe, read_size=128)
        expected = HANDSHAKE_MAGIC + bytes.fromhex(args.nonce) + struct.pack("<IQ", args.setup_pid,
                                                                               args.deadline_ms)
        if request != expected or int(api.k.GetTickCount64()) > args.deadline_ms:
            raise PermissionError("Desafio incorrecto, vencido o reutilizado.")
        try:
            sid = _authenticate_client(api, pipe, args.setup_pid)
        except Exception:
            response = {"schema": CONTRACT, "ok": False, "code": "authentication_error"}
        else:
            try:
                if build_mode == "laboratory":
                    from desktop.preparacion_owner_ba import (
                        _prepare_directory_b, system_program_data_directory)
                    result = _prepare_directory_b(system_program_data_directory(), sid,
                                                  laboratorio=True)
                elif build_mode == "production":
                    from desktop.preparacion_owner_ba import prepare_helper_data_directory
                    result = prepare_helper_data_directory(sid)
                else:
                    raise PermissionError("El helper no tiene un modo de compilacion autorizado.")
                if (result.get("owner_sid") != SID_BA
                        or result.get("dacl_exact_and_protected") is not True
                        or result.get("production_prepared") is not False):
                    raise RuntimeError("La verificacion final del objeto T1-B no fue satisfactoria.")
                response = {"schema": CONTRACT, "ok": True, "code": "prepared_verified",
                            "owner_ba": True, "dacl_exact_protected": True,
                            "fixed_destination": True, "same_handle_verified": True,
                            "challenge_sha256": hashlib.sha256(bytes.fromhex(args.nonce)).hexdigest(),
                            "setup_pid": args.setup_pid}
            except PermissionError:
                response = {"schema": CONTRACT, "ok": False, "code": "privilege_error"}
            except Exception:
                response = {"schema": CONTRACT, "ok": False, "code": "preparation_or_verification_error"}
    except PermissionError:
        response = {"schema": CONTRACT, "ok": False, "code": "authentication_error"}
    except TimeoutError:
        response = {"schema": CONTRACT, "ok": False, "code": "challenge_expired"}
    except NativePipeError:
        response = {"schema": CONTRACT, "ok": False, "code": "protocol_error"}
    except Exception:
        response = {"schema": CONTRACT, "ok": False, "code": "protocol_error"}
    try:
        payload = json.dumps(response, separators=(",", ":")).encode("ascii")
        _overlapped_io(api, pipe, write_data=payload)
        api.k.FlushFileBuffers(pipe)
        print(json.dumps(response, separators=(",", ":")), flush=True)
        return 0 if response["ok"] else 23
    finally:
        api.k.DisconnectNamedPipe(pipe)
        api.k.CloseHandle(pipe)


def _client(args):
    api = NativeWindows()
    # Fail fast when Setup was started explicitly elevated: Inno cannot recover
    # its pre-UAC user in that case; no SID fallback is permitted.
    process, token = api.process_token(api.k.GetCurrentProcessId())
    try:
        session = wintypes.DWORD()
        api._check(api.k.ProcessIdToSessionId(api.k.GetCurrentProcessId(), ctypes.byref(session)),
                   "No se pudo consultar sesion del usuario original")
        api.validate_standard_token(token, session.value)
    finally:
        api.k.CloseHandle(token)
        api.k.CloseHandle(process)

    if int(api.k.GetTickCount64()) > args.deadline_ms:
        raise TimeoutError("El desafio T1-B ya vencio antes de conectarse.")
    name = _pipe_path(args.nonce)
    deadline = time.monotonic() + 30
    handle = None
    while time.monotonic() < deadline:
        handle = api.k.CreateFileW(name, 0xC0000000, 0, None, 3,
                                   FILE_FLAG_OVERLAPPED, None)
        if handle and handle != ctypes.c_void_p(-1).value:
            break
        error = ctypes.get_last_error()
        if error not in (2, 231):
            raise NativePipeError(f"No se pudo abrir el canal T1-B (WinError {error}).")
        api.k.WaitNamedPipeW(name, 250)
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise TimeoutError("El servidor elevado T1-B no estuvo disponible.")
    try:
        server_pid = _validate_server_from_client(api, handle, args.setup_pid)
        request = HANDSHAKE_MAGIC + bytes.fromhex(args.nonce) + struct.pack("<IQ", args.setup_pid,
                                                                           args.deadline_ms)
        _overlapped_io(api, handle, write_data=request)
        raw = _overlapped_io(api, handle, read_size=4096)
        response = json.loads(raw.decode("ascii"))
        if isinstance(response, dict) and response.get("schema") == CONTRACT \
                and response.get("ok") is False:
            if set(response) != {"schema", "ok", "code"}:
                raise PermissionError("Respuesta de error T1-B malformada.")
            error_codes = {"authentication_error": 21, "privilege_error": 22,
                           "challenge_expired": 23, "protocol_error": 24,
                           "preparation_or_verification_error": 25}
            rc = error_codes.get(response["code"])
            if rc is None:
                raise PermissionError("Codigo de error T1-B desconocido.")
            print(json.dumps(response, separators=(",", ":")), flush=True)
            return rc
        required = {"schema", "ok", "code", "owner_ba", "dacl_exact_protected",
                    "fixed_destination", "same_handle_verified", "challenge_sha256", "setup_pid"}
        if (not isinstance(response, dict) or set(response) != required
                or response["schema"] != CONTRACT or response["ok"] is not True
                or response["code"] != "prepared_verified"
                or any(response[field] is not True for field in
                       required - {"schema", "ok", "code", "challenge_sha256", "setup_pid"})
                or response["challenge_sha256"] != hashlib.sha256(bytes.fromhex(args.nonce)).hexdigest()
                or response["setup_pid"] != args.setup_pid or server_pid <= 0):
            raise PermissionError("El servidor no devolvio verificacion completa de T1-B.")
        # Require server EOF after the one-use reply; a second message is rejected.
        try:
            extra = _overlapped_io(api, handle, read_size=1, timeout_ms=5000)
            if extra:
                raise PermissionError("Respuesta adicional no permitida en el canal T1-B.")
        except NativePipeError as exc:
            if "WinError 109" not in str(exc):
                raise
        print(json.dumps(response, separators=(",", ":")), flush=True)
        return 0
    finally:
        api.k.CloseHandle(handle)


def _parser():
    parser = argparse.ArgumentParser(add_help=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--crear-desafio", action="store_true")
    mode.add_argument("--cliente", action="store_true")
    mode.add_argument("--preparar-datos", action="store_true")
    parser.add_argument("--nonce", default="")
    parser.add_argument("--deadline-ms", type=int, default=0)
    parser.add_argument("--setup-pid", type=int, default=0)
    parser.add_argument("--version", action="version", version=CONTRACT)
    return parser


def main(argv=None, *, build_mode="development"):
    args = _parser().parse_args(argv)
    try:
        if args.setup_pid <= 0:
            raise ValueError("PID de Setup ausente o invalido.")
        if not getattr(sys, "frozen", False):
            raise PermissionError("El helper T1-B no se ejecuta desde codigo fuente.")
        if args.crear_desafio:
            result = crear_sesion(args.setup_pid, diagnostic=(build_mode == "laboratory"))
            print("T1B1|%s|%d|%d" %
                  (result["nonce"], result["deadline_ms"], result["setup_pid"]), flush=True)
            return 0
        if not args.nonce or args.deadline_ms <= 0:
            raise ValueError("Desafio incompleto.")
        if args.cliente:
            return _client(args)
        if args.preparar_datos:
            return _server(args, build_mode)
    except PermissionError as exc:
        code = "authentication_or_privilege_error"
        print(json.dumps({"schema": CONTRACT, "ok": False, "code": code,
                          "message": str(exc)}, separators=(",", ":")), flush=True)
        return 21
    except (NativePipeError, TimeoutError, ValueError, OSError) as exc:
        print(json.dumps({"schema": CONTRACT, "ok": False, "code": "protocol_error",
                          "message": str(exc)}, separators=(",", ":")), flush=True)
        return 23
    except Exception:
        print(json.dumps({"schema": CONTRACT, "ok": False, "code": "internal_error"},
                         separators=(",", ":")), flush=True)
        return 24
    return 24


if __name__ == "__main__":
    raise SystemExit(main())
