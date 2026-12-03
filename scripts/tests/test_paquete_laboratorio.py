"""Separacion del manifiesto de laboratorio respecto al gate de produccion."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from desktop import paquete_laboratorio as lab
from desktop import release_gate


def _pe64_fixture():
    data = bytearray(0x9A)
    data[:2] = b"MZ"
    data[0x3C:0x40] = (0x80).to_bytes(4, "little")
    data[0x80:0x84] = b"PE\0\0"
    data[0x84:0x86] = (0x8664).to_bytes(2, "little")
    data[0x94:0x96] = (0xF0).to_bytes(2, "little")
    data[0x98:0x9A] = (0x20B).to_bytes(2, "little")
    return bytes(data)


class ManifiestoLaboratorioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="t1b_lab_manifest_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "SistemaInventarios.exe").write_bytes(b"onedir fixture")
        self.helper = self.root / lab.LAB_HELPER
        self.helper.write_bytes(_pe64_fixture())
        self._write_metadata()

    def _write_metadata(self, **overrides):
        metadata = {"schema": 1, "contract": "T1B-IPC-1", "mode": "laboratory",
                    "filename": lab.LAB_HELPER,
                    "sha256": hashlib.sha256(self.helper.read_bytes()).hexdigest()}
        metadata.update(overrides)
        (self.root / lab.LAB_BUILD).write_bytes(
            (json.dumps(metadata, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))

    def test_manifest_fixes_lab_contract_hash_marker_and_no_production_auth(self):
        with patch.object(release_gate, "write_candidate_manifest",
                          side_effect=AssertionError("production manifest called")):
            digest = lab.write_laboratory_manifest(self.root)
        manifest = json.loads((self.root / lab.LAB_MANIFEST).read_text(encoding="utf-8"))
        marker = json.loads((self.root / lab.LAB_MARKER).read_text(encoding="utf-8"))
        self.assertEqual(manifest["package_type"], lab.LAB_LABEL)
        self.assertEqual(manifest["helper"], {
            "filename": lab.LAB_HELPER, "contract": "T1B-IPC-1",
            "mode": "laboratory", "sha256": hashlib.sha256(self.helper.read_bytes()).hexdigest()})
        self.assertEqual(marker["package_type"], lab.LAB_LABEL)
        self.assertEqual(marker["manifest_sha256"], digest)
        self.assertNotIn(release_gate.PREPARATION_HELPER_NAME,
                         {Path(row["path"]).name for row in manifest["files"]})
        self.assertFalse((self.root / release_gate.AUTHORIZATION_NAME).exists())

    def test_manifest_rejects_production_helper_or_metadata(self):
        (self.root / release_gate.PREPARATION_HELPER_NAME).write_bytes(_pe64_fixture())
        with self.assertRaisesRegex(ValueError, "produccion prohibido"):
            lab.build_laboratory_manifest(self.root)

    def test_manifest_rejects_mismatched_mode_contract_or_helper_hash(self):
        for field, value in (("mode", "production"), ("contract", "other"),
                             ("sha256", "0" * 64)):
            with self.subTest(field=field):
                self._write_metadata(**{field: value})
                with self.assertRaisesRegex(ValueError, "metadata"):
                    lab.build_laboratory_manifest(self.root)

    def test_manifest_rejects_release_authorization_in_laboratory_candidate(self):
        (self.root / release_gate.AUTHORIZATION_NAME).write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "autorizacion de produccion"):
            lab.write_laboratory_manifest(self.root)


if __name__ == "__main__":
    unittest.main()
