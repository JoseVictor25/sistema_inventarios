"""La compilacion onedir de laboratorio usa solo el gate y helper de laboratorio."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import compilar_fase10 as builder


class CompilarFase10LaboratorioTests(unittest.TestCase):
    def test_onedir_excludes_django_test_package_from_distribution(self):
        spec = (builder.RAIZ / "desktop/sistema.spec").read_text(encoding="utf-8")
        self.assertIn("'django.test'", spec)
        self.assertIn("startswith('django/test/')", spec)

    def test_laboratory_mode_builds_lab_helper_and_never_calls_release_manifest(self):
        with tempfile.TemporaryDirectory(prefix="fase10_lab_build_test_") as tmp:
            temp_root = Path(tmp)
            candidate = temp_root / "dist" / "SistemaInventarios"
            candidate.mkdir(parents=True)
            helper_digest = "a" * 64
            with patch.object(builder.sys, "executable", str(builder.RAIZ / "venv/Scripts/python.exe")), \
                 patch.object(builder.tempfile, "mkdtemp", return_value=str(temp_root)), \
                 patch.object(builder, "preparar_entorno", return_value={}), \
                 patch.object(builder.subprocess, "run") as run, \
                 patch("scripts.compilar_preparador_datos.build") as build_helper, \
                 patch("desktop.paquete_laboratorio.write_laboratory_manifest",
                       return_value=helper_digest) as write_lab, \
                 patch("desktop.release_gate.write_candidate_manifest",
                       side_effect=AssertionError("production release gate called")):
                result = builder.main(["--modo", "laboratory"])
            self.assertEqual(result, candidate)
            self.assertEqual(run.call_count, 2)
            build_helper.assert_called_once_with("laboratory", candidate)
            write_lab.assert_called_once_with(candidate)

    def test_academic_portable_mode_never_calls_production_gate(self):
        with tempfile.TemporaryDirectory(prefix="fase10_academic_build_test_") as tmp:
            temp_root = Path(tmp)
            candidate = temp_root / "dist" / "SistemaInventarios"
            candidate.mkdir(parents=True)
            with patch.object(builder.sys, "executable", str(builder.RAIZ / "venv/Scripts/python.exe")), \
                 patch.object(builder.tempfile, "mkdtemp", return_value=str(temp_root)), \
                 patch.object(builder, "preparar_entorno", return_value={}), \
                 patch.object(builder.subprocess, "run") as run, \
                 patch("desktop.paquete_academico.write_candidate",
                       return_value="a" * 64) as write_academic, \
                 patch("desktop.release_gate.write_candidate_manifest",
                       side_effect=AssertionError("production gate called")):
                result = builder.main(["--modo", "academic-portable"])
            self.assertEqual(result, candidate)
            self.assertEqual(run.call_count, 2)
            write_academic.assert_called_once_with(candidate)

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(SystemExit):
            builder.main(["--modo", "lab"])


if __name__ == "__main__":
    unittest.main()
