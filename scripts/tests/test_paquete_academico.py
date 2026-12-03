import tempfile
import unittest
from pathlib import Path

from desktop.paquete_academico import activar, write_candidate, MANIFEST, MARKER


class AcademicPortablePackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="si_academic_portable_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "candidate"
        self.root.mkdir()
        (self.root / "SistemaInventarios.exe").write_bytes(b"isolated executable fixture")
        (self.root / "runtime.dat").write_bytes(b"resource fixture")

    def test_candidate_is_explicitly_unsigned_and_integrity_checked(self):
        digest = write_candidate(self.root)
        self.assertTrue(digest)
        self.assertTrue((self.root / "datos").is_dir())
        self.assertIn("NO FIRMADO", (self.root / "PORTABLE_ACADEMICO_NO_RELEASE.txt").read_text())
        self.assertTrue((self.root / MANIFEST).is_file())
        self.assertTrue((self.root / MARKER).is_file())
        self.assertEqual(activar(self.root), self.root.resolve())

    def test_mutable_portable_data_does_not_change_package_identity(self):
        write_candidate(self.root)
        (self.root / "datos" / "db.sqlite3").write_bytes(b"encrypted database fixture")
        (self.root / "datos" / "operador.json").write_text("credential envelope", encoding="ascii")
        self.assertEqual(activar(self.root), self.root.resolve())

    def test_modified_payload_is_rejected(self):
        write_candidate(self.root)
        (self.root / "runtime.dat").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "cambió"):
            activar(self.root)

    def test_release_authorization_artifact_is_rejected(self):
        write_candidate(self.root)
        (self.root / "release-authorization.json").write_text("{}", encoding="ascii")
        with self.assertRaises(ValueError):
            activar(self.root)


if __name__ == "__main__":
    unittest.main()
