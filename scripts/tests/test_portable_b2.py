"""B2 tests against disposable Windows directories; never use project data."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from desktop.portable import (
    PortableError, autenticar, inicializar, recuperar, validar_ruta_portable,
)
from desktop.bloqueo_instancia import BloqueoInstanciaActiva, bloqueo_instancia


class PortableB2Tests(unittest.TestCase):
    def setUp(self):
        from desktop.acceso_seguro import activar_modo_portable
        activar_modo_portable()
        self.temp = tempfile.TemporaryDirectory(prefix="si_portable_b2_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "datos"
        self.root.mkdir()
        self.password = "portable test password 2026"

    def test_initialize_authenticate_and_persist_key(self):
        key, recovery = inicializar(self.root, self.password)
        self.assertEqual(autenticar(self.root, self.password), key)
        with self.assertRaises(PortableError):
            autenticar(self.root, "incorrect password")
        moved = Path(self.temp.name) / "usb-copy" / "datos"
        moved.parent.mkdir()
        shutil.copytree(self.root, moved)
        self.assertEqual(autenticar(moved, self.password), key)
        self.assertEqual(recuperar(moved, recovery, "new portable password 2026"), key)
        self.assertEqual(autenticar(moved, "new portable password 2026"), key)
        with self.assertRaises(PortableError):
            autenticar(moved, self.password)

    def test_credential_file_has_no_plaintext_secret_or_database_key(self):
        key, recovery = inicializar(self.root, self.password)
        content = (self.root / "operador.json").read_bytes()
        self.assertNotIn(self.password.encode(), content)
        self.assertNotIn(recovery.encode(), content)
        self.assertNotIn(key.hex().encode(), content)
        record = json.loads(content)
        self.assertEqual(record["version"], 1)
        self.assertNotIn("password", record)
        self.assertNotIn("recovery", record)

    def test_recovery_key_is_independent_and_cannot_be_reused_as_password(self):
        key, recovery = inicializar(self.root, self.password)
        self.assertEqual(recuperar(self.root, recovery, "replacement password 2026"), key)
        with self.assertRaises(PortableError):
            autenticar(self.root, recovery)

    def test_concurrent_instance_lock_rejects_second_open(self):
        with bloqueo_instancia(self.root):
            with self.assertRaises(BloqueoInstanciaActiva):
                with bloqueo_instancia(self.root):
                    self.fail("A second process must not acquire the portable lock.")
            child = (
                "from pathlib import Path; import sys; "
                "from desktop.portable import activar_modo; "
                "from desktop.bloqueo_instancia import bloqueo_instancia, BloqueoInstanciaActiva; "
                "activar_modo(Path(sys.argv[1])); "
                "ctx=bloqueo_instancia(Path(sys.argv[1])); "
                "\ntry: ctx.__enter__()\n"
                "except BloqueoInstanciaActiva: print('LOCKED'); sys.exit(0)\n"
                "else: ctx.__exit__(None,None,None); sys.exit(3)"
            )
            result = subprocess.run(
                [sys.executable, "-c", child, str(self.root)],
                capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("LOCKED", result.stdout)

    def test_portable_path_rejects_programdata_and_reparse_points(self):
        with patch.dict(os.environ, {"ProgramData": self.temp.name}):
            with self.assertRaises(PortableError):
                validar_ruta_portable(Path(r"C:\ProgramData") / "SI-test")
        link = Path(self.temp.name) / "junction-like-link"
        os.symlink(self.root, link, target_is_directory=True)
        with self.assertRaises(PortableError):
            validar_ruta_portable(link / "child")
        junction = Path(self.temp.name) / "directory-junction"
        subprocess.run(
            ["cmd.exe", "/c", "mklink", "/J", str(junction), str(self.root)],
            check=True, capture_output=True)
        try:
            with self.assertRaises(PortableError):
                validar_ruta_portable(junction / "child")
        finally:
            os.rmdir(junction)

    def test_full_portable_initialization_creates_encrypted_application_database(self):
        import logging
        from desktop.inicializacion import configurar
        from desktop import portable
        from django.db import connections
        key, _ = inicializar(self.root, self.password)
        configurar(self.root, autorizar_nueva=True, modo="portable", portable_db_key=key)
        self.addCleanup(connections.close_all)
        self.addCleanup(portable.desactivar_modo)
        self.addCleanup(logging.shutdown)
        raw = (self.root / "db.sqlite3").read_bytes()[:16]
        self.assertNotEqual(raw, b"SQLite format 3\x00")
        self.assertEqual((self.root / ".env").read_text(encoding="utf-8"), "PORTABLE_MODE=1\n")
        import sqlcipher3
        conn = sqlcipher3.connect(str(self.root / "db.sqlite3"))
        conn.execute("PRAGMA key = \"x'%s'\"" % key.hex())
        self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertGreater(conn.execute("SELECT count(*) FROM django_migrations").fetchone()[0], 0)
        conn.close()

        from apps.core.primer_uso import habilitar, crear_dueno
        first_use_code = habilitar()
        owner = crear_dueno({
            "autorizacion": first_use_code,
            "username": "portable-owner-test",
            "password1": "Owner account test 2026!",
            "password2": "Owner account test 2026!",
        })
        self.assertTrue(owner.check_password("Owner account test 2026!"))
        self.assertIsNone(habilitar())

        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("CREATE TABLE portable_transfer_test (value TEXT NOT NULL)")
            cursor.execute("INSERT INTO portable_transfer_test VALUES ('before backup')")
        from apps.core.respaldos import crear_copia, verificar_copia
        from desktop.portable import cifrar_archivo_sensible, descifrar_archivo_sensible
        from io import BytesIO
        from PIL import Image
        png_io = BytesIO(); Image.new("RGB", (128, 128), "white").save(png_io, format="PNG")
        qr_plain = png_io.getvalue()
        qr_path = self.root / "qr_bancario.png"
        qr_path.write_bytes(cifrar_archivo_sensible(qr_plain, purpose=b"qr"))
        backup = crear_copia(self.root / "db.sqlite3", self.root / "respaldos", 5, qr=qr_path)
        backup_path = self.root / "respaldos" / backup["archivo"]
        self.assertNotEqual(backup_path.read_bytes()[:16], b"SQLite format 3\x00")
        verified = verificar_copia(backup_path)
        self.assertEqual(verified["sha256"], backup["sha256"])
        import json, base64
        manifest = json.loads(backup_path.with_suffix(".json").read_text(encoding="utf-8"))
        encrypted_qr = base64.b64decode(manifest["qr"]["contenido"])
        self.assertTrue(encrypted_qr.startswith(b"SIPENC1"))
        self.assertNotIn(qr_plain, encrypted_qr)
        self.assertEqual(descifrar_archivo_sensible(encrypted_qr, purpose=b"backup-qr"), qr_plain)
        connections.close_all()
        portable.liberar_fijacion_base_datos()
        conn = sqlcipher3.connect(str(self.root / "db.sqlite3"))
        conn.execute("PRAGMA key = \"x'%s'\"" % key.hex())
        conn.execute("UPDATE portable_transfer_test SET value='after backup'")
        conn.commit(); conn.close()
        from desktop.restauracion import restaurar
        restaurar(backup_path, self.root / "db.sqlite3", self.root / "respaldos", 5,
                  qr_actual=qr_path)
        connections.close_all()
        self.assertNotEqual((self.root / "db.sqlite3").read_bytes()[:16], b"SQLite format 3\x00")
        conn = sqlcipher3.connect(str(self.root / "db.sqlite3"))
        conn.execute("PRAGMA key = \"x'%s'\"" % key.hex())
        self.assertEqual(conn.execute("SELECT value FROM portable_transfer_test").fetchone()[0], "before backup")
        conn.close()
        self.assertEqual(descifrar_archivo_sensible(qr_path.read_bytes(), purpose=b"qr"), qr_plain)


if __name__ == "__main__":
    unittest.main()
