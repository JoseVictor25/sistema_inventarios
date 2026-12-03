"""Contrato T1-B y pruebas de APIs de solo lectura; no prepara ACL/ProgramData."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop import preparador_datos as helper
from desktop.preparacion_owner_ba import system_program_data_directory


class PreparadorDatosContratoTests(unittest.TestCase):
    def _reset_lab_diagnostic_writer(self):
        fd = helper._T1B_LAB_DIAGNOSTIC_FD
        if fd is not None:
            os.close(fd)
        helper._T1B_LAB_DIAGNOSTIC_FD = None
        helper._T1B_LAB_DIAGNOSTIC_PATH = None

    def test_lab_diagnostics_go_to_unique_temp_jsonl_without_console_output(self):
        self._reset_lab_diagnostic_writer()
        try:
            with tempfile.TemporaryDirectory() as temp_dir, \
                    patch.object(tempfile, "tempdir", temp_dir), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                helper._emit_ancestry_diagnostic(
                    True, "test_event", current_pid=os.getpid(), setup_pid=2744)
                path = Path(helper._T1B_LAB_DIAGNOSTIC_PATH)
                self.assertEqual(path.parent, Path(temp_dir))
                self.assertIn(str(os.getpid()), path.name)
                self.assertTrue(path.name.startswith("T1B_LAB_DIAGNOSTIC_"))
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), "")
                rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
                self.assertEqual(rows, [{"event": "test_event", "current_pid": os.getpid(),
                                         "setup_pid": 2744}])
                self.assertNotIn("nonce", path.read_text(encoding="utf-8").lower())
                self._reset_lab_diagnostic_writer()
        finally:
            self._reset_lab_diagnostic_writer()

    def test_create_challenge_keeps_console_protocol_clean_and_production_disables_diagnostics(self):
        self._reset_lab_diagnostic_writer()
        try:
            with tempfile.TemporaryDirectory() as temp_dir, \
                    patch.object(tempfile, "tempdir", temp_dir), \
                    patch.object(helper.sys, "frozen", True, create=True):
                def fake_create_session(setup_pid, *, diagnostic=False):
                    helper._emit_ancestry_diagnostic(diagnostic, "challenge_test", setup_pid=setup_pid)
                    return {"nonce": "ab" * 32, "deadline_ms": 12345, "setup_pid": setup_pid}

                with patch.object(helper, "crear_sesion", side_effect=fake_create_session):
                    for mode in ("laboratory", "production"):
                        self._reset_lab_diagnostic_writer()
                        stdout, stderr = io.StringIO(), io.StringIO()
                        if mode == "laboratory":
                            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                                result = helper.main(["--crear-desafio", "--setup-pid=2744"],
                                                     build_mode=mode)
                        else:
                            with patch.object(tempfile, "mkstemp") as mkstemp, \
                                    contextlib.redirect_stdout(stdout), \
                                    contextlib.redirect_stderr(stderr):
                                result = helper.main(["--crear-desafio", "--setup-pid=2744"],
                                                     build_mode=mode)
                                mkstemp.assert_not_called()
                        self.assertEqual(result, 0)
                        self.assertEqual(stdout.getvalue(), "T1B1|" + "ab" * 32 + "|12345|2744\n")
                        self.assertEqual(stderr.getvalue(), "")
                        if mode == "laboratory":
                            self.assertIsNotNone(helper._T1B_LAB_DIAGNOSTIC_PATH)
                        else:
                            self.assertIsNone(helper._T1B_LAB_DIAGNOSTIC_PATH)
        finally:
            self._reset_lab_diagnostic_writer()

    def test_setup_ancestry_accepts_direct_and_verified_onefile_bootloader(self):
        api = object.__new__(helper.NativeWindows)
        api.process_image = lambda pid: r"c:\temp\preparadordatos.exe"
        api.parent_pid = lambda pid: {20: 10, 30: 20}[pid]

        def process_session(pid, output):
            output._obj.value = 1
            return 1

        api.k = type("Kernel", (), {"ProcessIdToSessionId": staticmethod(process_session)})()
        with patch.object(helper.sys, "executable", r"C:\temp\PreparadorDatos.exe"):
            self.assertTrue(api.is_setup_process_or_onefile_child(20, 10))
            self.assertTrue(api.is_setup_process_or_onefile_child(30, 10))

    def test_setup_ancestry_rejects_unrelated_parent_or_mismatched_session(self):
        api = object.__new__(helper.NativeWindows)
        api.process_image = lambda pid: r"c:\temp\preparadordatos.exe"
        api.parent_pid = lambda pid: {30: 20, 20: 99}[pid]

        def process_session(pid, output):
            output._obj.value = 2 if pid == 30 else 1
            return 1

        api.k = type("Kernel", (), {"ProcessIdToSessionId": staticmethod(process_session)})()
        with patch.object(helper.sys, "executable", r"C:\temp\PreparadorDatos.exe"):
            # Session mismatch is rejected even when the process ancestry is direct.
            self.assertFalse(api.is_setup_process_or_onefile_child(30, 10))
            api.parent_pid = lambda pid: {30: 20, 20: 10}[pid]
            process_session_same = lambda pid, output: (setattr(output._obj, "value", 1) or 1)
            api.k = type("Kernel", (), {
                "ProcessIdToSessionId": staticmethod(process_session_same)})()
            api.process_image = lambda pid: r"c:\temp\other.exe"
            self.assertFalse(api.is_setup_process_or_onefile_child(30, 10))

    def test_broken_exception_text_does_not_escape_validation_or_change_rejection(self):
        class BrokenTextError(OSError):
            def __str__(self):
                raise RuntimeError("diagnostic formatting failed")

        api = self._ancestry_api({30: 20}, {30: 1, 10: 1})

        def failing_parent(pid, **kwargs):
            with helper._T1B_DIAGNOSTIC_FAILURE_BOUNDARY:
                helper._record_native_exception(True, "test_native_call", BrokenTextError(), pid=pid)
            raise helper.NativePipeError("original parent query failure")

        api.parent_pid = failing_parent
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertFalse(api.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_json_serialization_failure_preserves_acceptance_and_rejection(self):
        accepted = self._ancestry_api({20: 10}, {20: 1, 10: 1})
        rejected = self._ancestry_api({30: 20}, {30: 2, 10: 1})
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(helper.json, "dumps", side_effect=RuntimeError("json failure")), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertTrue(accepted.is_setup_process_or_onefile_child(20, 10, diagnostic=True))
            self.assertFalse(rejected.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")

    def test_temp_file_initialization_failure_preserves_acceptance_and_rejection(self):
        accepted = self._ancestry_api({20: 10}, {20: 1, 10: 1})
        rejected = self._ancestry_api({30: 20}, {30: 2, 10: 1})
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(helper.tempfile, "mkstemp", side_effect=OSError("TEMP unavailable")), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertTrue(accepted.is_setup_process_or_onefile_child(20, 10, diagnostic=True))
            self.assertFalse(rejected.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stderr.getvalue(), "")
        self.assertIsNone(helper._T1B_LAB_DIAGNOSTIC_FD)

    def test_temp_file_write_failure_preserves_acceptance_and_rejection(self):
        self._reset_lab_diagnostic_writer()
        try:
            with tempfile.TemporaryDirectory() as temp_dir, \
                    patch.object(tempfile, "tempdir", temp_dir), \
                    patch.object(helper.os, "write", side_effect=OSError("write failed")), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                accepted = self._ancestry_api({20: 10}, {20: 1, 10: 1})
                rejected = self._ancestry_api({30: 20}, {30: 2, 10: 1})
                self.assertTrue(accepted.is_setup_process_or_onefile_child(20, 10, diagnostic=True))
                self.assertFalse(rejected.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), "")
                self.assertIsNotNone(helper._T1B_LAB_DIAGNOSTIC_PATH)
                self._reset_lab_diagnostic_writer()
        finally:
            self._reset_lab_diagnostic_writer()

    def _ancestry_api(self, parents, sessions, image=r"c:\temp\preparadordatos.exe"):
        api = object.__new__(helper.NativeWindows)
        api.parent_pid = lambda pid, **kwargs: parents[pid]
        api.process_image = lambda pid, **kwargs: image

        def process_session(pid, output):
            output._obj.value = sessions[pid]
            return 1

        api.k = type("Kernel", (), {"ProcessIdToSessionId": staticmethod(process_session)})()
        return api

    def test_lab_diagnostics_cover_direct_and_onefile_acceptance_branches(self):
        records = []
        def record(enabled, event, **fields):
            if enabled:
                records.append((event, fields))

        with patch.object(helper, "_emit_ancestry_diagnostic", side_effect=record), \
                patch.object(helper.sys, "executable", r"C:\temp\PreparadorDatos.exe"):
            direct = self._ancestry_api({20: 10}, {20: 1, 10: 1})
            self.assertTrue(direct.is_setup_process_or_onefile_child(20, 10, diagnostic=True))
            self.assertIn(("comparison", {"check": "direct_setup_parent", "result": True,
                                         "parent_pid": 10, "setup_pid": 10}), records)

            records.clear()
            onefile = self._ancestry_api({30: 20, 20: 10}, {30: 1, 20: 1, 10: 1})
            self.assertTrue(onefile.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
            checks = [fields["check"] for event, fields in records if event == "comparison"]
            self.assertIn("intermediate_image", checks)
            self.assertIn("bootloader_parent_is_setup", checks)
            self.assertIn("same_nonzero_bootloader_session", checks)

    def test_lab_diagnostics_identify_and_reject_unrelated_parent(self):
        records = []
        with patch.object(helper, "_emit_ancestry_diagnostic",
                          side_effect=lambda enabled, event, **fields:
                          records.append((event, fields)) if enabled else None):
            api = self._ancestry_api({30: 20, 20: 99}, {30: 1, 20: 1, 10: 1})
            with patch.object(helper.sys, "executable", r"C:\temp\PreparadorDatos.exe"):
                self.assertFalse(api.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
        self.assertIn(("comparison", {"check": "bootloader_parent_is_setup", "result": False,
                                      "bootloader_pid": 20, "bootloader_parent_pid": 99,
                                      "setup_pid": 10}), records)

    def test_native_query_errors_are_logged_and_still_rejected(self):
        records = []
        with patch.object(helper, "_emit_ancestry_diagnostic",
                          side_effect=lambda enabled, event, **fields:
                          records.append((event, fields)) if enabled else None):
            api = object.__new__(helper.NativeWindows)
            api.k = type("Kernel", (), {
                "ProcessIdToSessionId": staticmethod(lambda pid, output: 0)})()
            self.assertFalse(api.is_setup_process_or_onefile_child(30, 10, diagnostic=True))
        errors = [fields for event, fields in records if event == "native_query_error"]
        self.assertEqual(errors[0]["stage"], "ProcessIdToSessionId")
        self.assertEqual(errors[0]["exception_type"], "NativePipeError")

    def test_pipe_name_requires_256_bit_lower_hex_challenge(self):
        challenge = "a5" * 32
        self.assertTrue(helper._pipe_path(challenge).endswith(challenge))
        for invalid in ("", "a" * 63, "A" * 64, "g" * 64, "a" * 66):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    helper._pipe_path(invalid)

    def test_client_contract_rejects_sid_and_path_cli_inputs(self):
        challenge = "ab" * 32
        base = ["--cliente", "--nonce=" + challenge, "--deadline-ms=123",
                "--setup-pid=123"]
        with self.assertRaises(SystemExit):
            helper._parser().parse_args(base + ["--operator-sid=S-1-5-21-1"])
        with self.assertRaises(SystemExit):
            helper._parser().parse_args(base + ["--path=C:/ProgramData/elsewhere"])

    def test_modes_are_mutually_exclusive_and_preparation_flag_is_explicit(self):
        with self.assertRaises(SystemExit):
            helper._parser().parse_args([])
        with self.assertRaises(SystemExit):
            helper._parser().parse_args(["--cliente", "--preparar-datos"])
        parsed = helper._parser().parse_args([
            "--preparar-datos", "--nonce=" + "01" * 32,
            "--deadline-ms=123", "--setup-pid=7"])
        self.assertTrue(parsed.preparar_datos)

    def test_source_mode_fails_closed_without_native_or_frozen_helper(self):
        rc = helper.main(["--cliente", "--nonce=" + "01" * 32,
                          "--deadline-ms=999999999999", "--setup-pid=7"])
        self.assertEqual(rc, 21)

    @unittest.skipUnless(os.name == "nt", "Known Folder nativo requiere Windows")
    def test_programdata_uses_native_known_folder_not_environment(self):
        real = system_program_data_directory()
        with patch.dict(os.environ, {"ProgramData": str(Path.cwd() / "redirected-data")}):
            observed = system_program_data_directory()
        self.assertEqual(observed, real)
        self.assertEqual(observed.name, "SistemaInventarios")
        self.assertFalse((Path.cwd() / "redirected-data").exists())


if __name__ == "__main__":
    unittest.main()
