"""Isolated SQLCipher/Django compatibility and encrypted backup checks."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import django
import sqlcipher3


class DjangoSQLCipherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from django.conf import settings
        from django.core.management import call_command
        cls.temp = tempfile.TemporaryDirectory(prefix="si_sqlcipher_django_")
        cls.root = Path(cls.temp.name)
        cls.key = bytes(range(32))
        settings.configure(
            SECRET_KEY="test-only-secret-key-do-not-use",
            USE_TZ=True,
            INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes"],
            DATABASES={"default": {
                "ENGINE": "desktop.sqlcipher_backend",
                "NAME": str(cls.root / "portable.sqlite3"),
                "OPTIONS": {"cipher_key": cls.key, "timeout": 5,
                             "transaction_mode": "IMMEDIATE",
                             "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;"},
            }},
            DEFAULT_AUTO_FIELD="django.db.models.AutoField",
        )
        django.setup()
        call_command("migrate", interactive=False, verbosity=0)

    @classmethod
    def tearDownClass(cls):
        from django.db import connections
        connections.close_all()
        cls.temp.cleanup()

    def test_django_migrations_queries_and_encrypted_header(self):
        from django.db import connections
        connection = connections["default"]
        self.assertGreater(connection.cursor().execute(
            "SELECT count(*) FROM django_migrations").fetchone()[0], 0)
        self.assertEqual(connection.connection.execute("PRAGMA cipher_version").fetchone()[0], "4.20.0 community")
        raw = (self.root / "portable.sqlite3").read_bytes()[:16]
        self.assertNotEqual(raw, b"SQLite format 3\x00")
        wrong = sqlcipher3.connect(str(self.root / "portable.sqlite3"))
        with self.assertRaises(sqlcipher3.DatabaseError):
            wrong.execute("SELECT count(*) FROM sqlite_master").fetchone()
        wrong.close()

    def test_database_survives_move_to_another_path(self):
        from django.db import connections
        connections.close_all()
        moved_dir = self.root / "moved"; moved_dir.mkdir()
        moved = moved_dir / "portable.sqlite3"
        shutil.copy2(self.root / "portable.sqlite3", moved)
        conn = sqlcipher3.connect(str(moved))
        conn.execute("PRAGMA key = \"x'%s'\"" % self.key.hex())
        self.assertGreater(conn.execute("SELECT count(*) FROM django_migrations").fetchone()[0], 0)
        conn.close()

    def test_sqlcipher_backup_api_keeps_backup_encrypted(self):
        from apps.core.respaldos import _conexion_sqlite
        from apps.core.respaldos import ErrorRespaldo, verificar_copia
        from desktop import portable
        source = self.root / "portable.sqlite3"
        backup = self.root / "portable-backup.sqlite3"
        portable.activar_modo(self.root, self.key)
        self.addCleanup(portable.desactivar_modo)
        with _conexion_sqlite(str(source)) as src, _conexion_sqlite(str(backup)) as dst:
            src.backup(dst)
        self.assertNotEqual(backup.read_bytes()[:16], b"SQLite format 3\x00")
        with _conexion_sqlite(str(backup)) as copied:
            self.assertGreater(copied.execute(
                "SELECT count(*) FROM django_migrations").fetchone()[0], 0)
        portable.activar_modo(self.root, bytes(reversed(range(32))))
        with self.assertRaises(ErrorRespaldo):
            verificar_copia(backup)

    def test_pyinstaller_contract_names_native_and_python_crypto_resources(self):
        root = Path(__file__).resolve().parents[2]
        spec = (root / "desktop" / "sistema.spec").read_text(encoding="utf-8")
        requirements = (root / "backend" / "requirements.txt").read_text(encoding="utf-8")
        readme = (root / "LEEME.txt").read_text(encoding="utf-8")
        self.assertIn("sqlcipher3==0.6.5", requirements)
        self.assertIn("cryptography>=46,<47", requirements)
        self.assertIn("argon2-cffi>=25,<26", requirements)
        self.assertIn("collect_dynamic_libs('sqlcipher3')", spec)
        self.assertIn("sqlcipher3._sqlite3", spec)
        self.assertIn("argon2.low_level", spec)
        self.assertIn("_argon2_cffi_bindings", spec)
        self.assertIn("LEEME.txt", spec)
        self.assertIn("--portatil", readme)


if __name__ == "__main__":
    unittest.main()
