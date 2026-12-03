import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from desktop.launcher import _seleccionar_portable_academico_por_defecto


def _args(**values):
    defaults = {
        "portatil": False,
        "datos_portatiles": None,
        "datos_temporales": None,
        "datos_instalados": None,
        "instalado": False,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


class PortableDoubleClickSelectionTests(unittest.TestCase):
    def test_frozen_academic_marker_selects_portable_without_arguments(self):
        with tempfile.TemporaryDirectory(prefix="si_double_click_academic_") as temp:
            root = Path(temp)
            (root / "NO_FIRMADO_NO_RELEASE.json").write_text("{}", encoding="utf-8")
            args = _args()

            selected = _seleccionar_portable_academico_por_defecto(
                args, root, frozen=True)

        self.assertTrue(selected)
        self.assertTrue(args.portatil)

    def test_frozen_package_without_academic_marker_stays_installed(self):
        with tempfile.TemporaryDirectory(prefix="si_double_click_production_") as temp:
            args = _args()
            selected = _seleccionar_portable_academico_por_defecto(
                args, Path(temp), frozen=True)

        self.assertFalse(selected)
        self.assertFalse(args.portatil)

    def test_explicit_mode_is_never_overridden_by_marker(self):
        with tempfile.TemporaryDirectory(prefix="si_double_click_explicit_") as temp:
            root = Path(temp)
            (root / "NO_FIRMADO_NO_RELEASE.json").write_text("{}", encoding="utf-8")
            args = _args(instalado=True)

            selected = _seleccionar_portable_academico_por_defecto(
                args, root, frozen=True)

        self.assertFalse(selected)
        self.assertFalse(args.portatil)

    def test_development_mode_never_defaults_to_academic_portable(self):
        with tempfile.TemporaryDirectory(prefix="si_double_click_dev_") as temp:
            root = Path(temp)
            (root / "NO_FIRMADO_NO_RELEASE.json").write_text("{}", encoding="utf-8")
            args = _args()

            selected = _seleccionar_portable_academico_por_defecto(
                args, root, frozen=False)

        self.assertFalse(selected)
        self.assertFalse(args.portatil)


if __name__ == "__main__":
    unittest.main()
