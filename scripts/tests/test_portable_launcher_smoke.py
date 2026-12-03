"""End-to-end portable launcher check on a disposable data directory."""
import contextlib
import getpass
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop import launcher


class PortableLauncherSmokeTests(unittest.TestCase):
    def test_first_launch_authenticates_migrates_starts_and_closes(self):
        password = "portable launcher test 2026"
        with tempfile.TemporaryDirectory(prefix="si_portable_launcher_") as temp:
            data = Path(temp) / "datos"
            output = io.StringIO()
            with patch("sys.argv", ["SistemaInventarios.exe", "--portatil",
                                     "--datos-portatiles", str(data),
                                     "--diagnostico", "--puerto", "0"]), \
                 patch.object(getpass, "getpass", side_effect=[password, password]), \
                 contextlib.redirect_stdout(output):
                result = launcher.main()
            self.assertEqual(result, 0)
            self.assertTrue((data / "operador.json").is_file())
            self.assertEqual((data / ".env").read_text(encoding="utf-8"), "PORTABLE_MODE=1\n")
            self.assertNotEqual((data / "db.sqlite3").read_bytes()[:16], b"SQLite format 3\x00")
            self.assertTrue(list((data / "respaldos").glob("*.sqlite3")))
            self.assertIn("CLAVE DE RECUPERACIÓN B2", output.getvalue())
            self.assertIn("Diagnóstico HTTP y cierre aprobados", output.getvalue())


if __name__ == "__main__":
    unittest.main()
