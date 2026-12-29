"""test_about.py: check where AutoPCB says its license texts are.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from autopcb import about


class LicenseTextTests(unittest.TestCase):
    """The texts of a source checkout, an installed program and a Python package."""

    def setUp(self):
        """Prepare a folder that holds no source checkout."""
        temp = tempfile.TemporaryDirectory(prefix="autopcb-about-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()

    def test_a_source_checkout_has_the_gpl_and_the_other_texts(self):
        gpl, others = about.About.license_texts()
        self.assertIn("GNU GENERAL PUBLIC LICENSE", gpl.read_text(encoding="utf-8"))
        self.assertTrue((others / "LGPL-3.0.txt").is_file())

    def test_an_installed_program_has_them_beside_it(self):
        program = self.folder / "AutoPCB"
        with (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "executable", str(program)),
        ):
            self.assertEqual(about.About.license_texts(), [self.folder / "licenses"])

    def test_a_python_package_has_the_gpl(self):
        info = self.folder / "autopcb-1.0.dist-info"
        (info / "licenses").mkdir(parents=True)
        (info / "licenses" / "LICENSE").touch()
        (info / "RECORD").write_text(
            "autopcb/about.py,,\nautopcb-1.0.dist-info/licenses/LICENSE,,\n",
            encoding="utf-8",
        )
        installed = self.folder / "autopcb" / "about.py"
        with (
            mock.patch.object(about, "__file__", str(installed)),
            mock.patch.object(
                about.metadata,
                "distribution",
                return_value=about.metadata.PathDistribution(info),
            ),
        ):
            self.assertEqual(
                about.About.license_texts(), [info / "licenses" / "LICENSE"]
            )


if __name__ == "__main__":
    unittest.main()
