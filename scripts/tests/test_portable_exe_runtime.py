"""Integration smoke test for a freshly built academic portable on Windows."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class PortableExecutableRuntimeTests(unittest.TestCase):
    def test_encrypted_login_persistence_backup_restore_and_restart(self):
        if os.name != "nt":
            self.skipTest("Requires native Windows executable semantics.")
        candidate_value = os.environ.get("SI_ACADEMIC_CANDIDATE")
        if not candidate_value:
            self.fail("Set SI_ACADEMIC_CANDIDATE to the freshly built candidate.")
        source = Path(candidate_value).resolve(strict=True)
        executable = source / "SistemaInventarios.exe"
        self.assertTrue(executable.is_file())

        with tempfile.TemporaryDirectory(prefix="si_frozen_portable_runtime_") as temp:
            package = Path(temp) / "SistemaInventarios"
            shutil.copytree(source, package)
            exe = package / executable.name
            data = package / "datos"
            password = "temporary runtime password 2026"

            def run(args, lines):
                return subprocess.run(
                    [str(exe), "--portatil", "--navegador", "--puerto", "0", *args],
                    input="".join(line + "\n" for line in lines),
                    capture_output=True, text=True, timeout=180,
                    cwd=package,
                )

            first = run(["--diagnostico"], [password, password])
            self.assertEqual(first.returncode, 0, first.stdout + "\n" + first.stderr)
            self.assertIn("CLAVE DE RECUPERACIÓN B2", first.stdout)
            self.assertIn("Diagnóstico HTTP y cierre aprobados", first.stdout)
            self.assertNotEqual((data / "db.sqlite3").read_bytes()[:16],
                                b"SQLite format 3\x00")
            credentials = (data / "operador.json").read_bytes()
            self.assertNotIn(password.encode(), credentials)
            self.assertTrue(list((data / "respaldos").glob("*.sqlite3")))

            from desktop import acceso_seguro, portable
            acceso_seguro.activar_modo_portable()
            key = portable.autenticar(data, password)
            import sqlcipher3
            connection = sqlcipher3.connect(str(data / "db.sqlite3"))
            connection.execute("PRAGMA key = \"x'%s'\"" % key.hex())
            self.assertEqual(connection.execute("PRAGMA cipher_version").fetchone()[0] != "", True)
            connection.execute("CREATE TABLE runtime_portable_probe (value TEXT NOT NULL)")
            connection.execute("INSERT INTO runtime_portable_probe VALUES ('before-backup')")
            connection.commit()
            connection.close()

            second = run(["--diagnostico"], ["", password])
            self.assertEqual(second.returncode, 0, second.stdout + "\n" + second.stderr)
            self.assertIn("Diagnóstico HTTP y cierre aprobados", second.stdout)

            backup_run = run(["--respaldo"], ["", password])
            self.assertEqual(backup_run.returncode, 0,
                             backup_run.stdout + "\n" + backup_run.stderr)
            backups = sorted((data / "respaldos").glob("respaldo_*.sqlite3"),
                             key=lambda path: path.stat().st_mtime_ns)
            backup = backups[-1]
            self.assertNotEqual(backup.read_bytes()[:16], b"SQLite format 3\x00")

            connection = sqlcipher3.connect(str(data / "db.sqlite3"))
            connection.execute("PRAGMA key = \"x'%s'\"" % key.hex())
            connection.execute(
                "UPDATE runtime_portable_probe SET value='after-backup'")
            connection.commit()
            connection.close()

            restored = run(["--restaurar", str(backup)], ["", password])
            self.assertEqual(restored.returncode, 0,
                             restored.stdout + "\n" + restored.stderr)
            connection = sqlcipher3.connect(str(data / "db.sqlite3"))
            connection.execute("PRAGMA key = \"x'%s'\"" % key.hex())
            value = connection.execute(
                "SELECT value FROM runtime_portable_probe").fetchone()[0]
            connection.close()
            self.assertEqual(value, "before-backup")

            restart = run(["--diagnostico"], ["", password])
            self.assertEqual(restart.returncode, 0,
                             restart.stdout + "\n" + restart.stderr)
            self.assertIn("Diagnóstico HTTP y cierre aprobados", restart.stdout)
            wrong = run(["--diagnostico"], ["", "wrong temporary password 2026"])
            self.assertNotEqual(wrong.returncode, 0)
            self.assertIn("Credenciales incorrectas", wrong.stderr)
            portable.desactivar_modo()


if __name__ == "__main__":
    unittest.main()
