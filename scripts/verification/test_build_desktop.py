"""test_build_desktop.py: check what the desktop builder puts in its installers.

Copyright: GRANDE Robots and Aaron John Sabu
"""

import fnmatch
import importlib
import platform
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PACKAGING = Path(__file__).resolve().parents[2] / "packaging"


class PackagingModule:
    """Imports a module of the ``packaging`` folder, which is not a Python package."""

    def __call__(self, name: str):
        """Return the imported module."""
        with patch.object(sys, "path", [str(PACKAGING), *sys.path]):
            return importlib.import_module(name)


packaging_module = PackagingModule()


class AppIconTests(unittest.TestCase):
    """The icon files list PNG images with their sizes and lengths."""

    def write(self, suffix: str) -> bytes:
        """Return an icon file whose images are stand-ins that name their size."""
        icon = packaging_module("app_icon").AppIcon
        with (
            tempfile.TemporaryDirectory(prefix="autopcb-icon-") as folder,
            patch.object(icon, "png", side_effect=lambda _, size, **__: b"%05d" % size),
        ):
            return icon()(
                Path("unused.svg"), Path(folder) / f"icon{suffix}"
            ).read_bytes()

    def test_the_windows_icon_points_at_each_image(self):
        data = self.write(".ico")
        reserved, kind, count = struct.unpack_from("<3H", data)
        self.assertEqual((reserved, kind, count), (0, 1, 7))
        sizes = []
        for index in range(count):
            entry = struct.unpack_from("<4B2H2I", data, 6 + 16 * index)
            length, offset = entry[6:]
            size = int(data[offset : offset + length])
            self.assertEqual(entry[:2], (size % 256, size % 256))
            sizes.append(size)
        self.assertEqual(sizes, [16, 24, 32, 48, 64, 128, 256])

    def test_the_mac_icon_holds_each_image_with_its_length(self):
        data = self.write(".icns")
        self.assertEqual(struct.unpack_from(">4sI", data), (b"icns", len(data)))
        offset, images = 8, {}
        while offset < len(data):
            kind, length = struct.unpack_from(">4sI", data, offset)
            images[kind] = int(data[offset + 8 : offset + length])
            offset += length
        self.assertEqual(
            images, {b"ic07": 128, b"ic08": 256, b"ic09": 512, b"ic10": 1024}
        )


class DiskImageTests(unittest.TestCase):
    """The macOS image is made again while its volume is still in use."""

    def attempts(self, failures: int) -> int:
        """Make an image whose first attempts fail and return the number of attempts."""
        module = packaging_module("build_desktop")
        busy = subprocess.CalledProcessError(1, "hdiutil")
        with (
            patch.object(
                module.InstallerBuilder, "run", side_effect=[busy] * failures + [None]
            ) as run,
            patch.object(module.time, "sleep") as sleep,
        ):
            module.InstallerBuilder.disk_image(Path("folder"), Path("image.dmg"))
        self.assertEqual(sleep.call_count, failures)
        return run.call_count

    def test_an_image_is_made_again_after_a_pause(self):
        self.assertEqual([self.attempts(n) for n in (0, 1, 3)], [1, 2, 4])

    def test_the_fourth_failure_ends_the_build(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.attempts(4)


class MacSigningTests(unittest.TestCase):
    """Each program and library of the app is signed, and the app after them."""

    def commands(self, signer: str) -> list[list[str]]:
        """Return the packaging commands of a small app, with paths below its Resources."""
        module = packaging_module("build_desktop")
        with (
            tempfile.TemporaryDirectory(prefix="autopcb-mac-") as folder,
            patch.object(module.InstallerBuilder, "run") as run,
            patch.dict(module.os.environ, {"AUTOPCB_CODESIGN_IDENTITY": signer}),
        ):
            bundle = Path(folder) / "dist" / "AutoPCB"
            for name, start in (
                ("AutoPCB", b"\xcf\xfa\xed\xfe"),
                ("_internal/Qt.framework/Versions/A/Qt", b"\xcf\xfa\xed\xfe"),
                ("_internal/Qt.framework/Versions/A/Resources/Info.plist", b"<?xml"),
                ("_internal/lib/one.so", b"\xcf\xfa\xed\xfe"),
                ("engine/run.py", b"import sys"),
            ):
                path = bundle / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(start)
            icon = Path(folder) / "icon.icns"
            icon.write_bytes(b"icns")
            module.InstallerBuilder.macos(bundle, Path(folder), "1.2.3", icon)
            app = Path(folder) / "dist" / "image" / "AutoPCB.app"
            inside = app / "Contents" / "Resources" / "AutoPCB"
            return [
                [
                    part.relative_to(inside).as_posix()
                    if isinstance(part, Path) and part.is_relative_to(inside)
                    else getattr(part, "suffix", part)
                    for part in call.args
                ]
                for call in run.call_args_list
            ]

    # In the builder's order: Windows sorts paths without regard to capitals.
    CODE = [
        path.as_posix()
        for path in sorted(
            Path(name)
            for name in ("AutoPCB", "_internal/Qt.framework", "_internal/lib/one.so")
        )
    ] + [".app"]

    def test_an_identity_signs_all_code_and_the_image_for_notarization(self):
        sign, verify, image, seal = self.commands("Developer ID")
        identity = ["codesign", "--force", "--sign", "Developer ID", "--timestamp"]
        self.assertEqual(sign, [*identity, "--options", "runtime", *self.CODE])
        self.assertEqual(verify, ["codesign", "--verify", "--strict", *self.CODE])
        self.assertEqual((image[0], image[-1]), ("hdiutil", ".dmg"))
        self.assertEqual(seal, [*identity, ".dmg"])

    def test_without_an_identity_the_code_gets_an_ad_hoc_signature(self):
        sign, _, image = self.commands("")
        self.assertEqual(sign, ["codesign", "--force", "--sign", "-", *self.CODE])
        self.assertEqual(image[0], "hdiutil")


class MacAppTests(unittest.TestCase):
    """The app names its version and the oldest macOS that it runs on."""

    def info(self, version: str) -> dict:
        """Return the ``Info.plist`` of an app of the given version."""
        module = packaging_module("build_desktop")
        with (
            tempfile.TemporaryDirectory(prefix="autopcb-plist-") as folder,
            patch.object(module.InstallerBuilder, "run"),
        ):
            bundle = Path(folder) / "dist" / "AutoPCB"
            bundle.mkdir(parents=True)
            icon = Path(folder) / "icon.icns"
            icon.write_bytes(b"icns")
            module.InstallerBuilder.macos(bundle, Path(folder), version, icon)
            app = Path(folder) / "dist" / "image" / "AutoPCB.app"
            return plistlib.loads((app / "Contents" / "Info.plist").read_bytes())

    def test_an_older_mac_learns_the_minimum_before_the_app_starts(self):
        self.assertEqual(self.info("1.2.3")["LSMinimumSystemVersion"], "14.4")

    def test_both_bundle_versions_are_the_release_number(self):
        for version in ("1.2.3", "1.2.3.dev4", "1.2.3rc1", "1.2.3.post1"):
            with self.subTest(version=version):
                info = self.info(version)
                self.assertEqual(info.get("CFBundleShortVersionString"), "1.2.3")
                self.assertEqual(info.get("CFBundleVersion"), "1.2.3")

    def test_the_guides_name_the_minimum_that_the_app_declares(self):
        minimum = self.info("1.2.3")["LSMinimumSystemVersion"]
        for guide in ("packaging/release-notes.md", "README.md"):
            text = (PACKAGING.parent / guide).read_text(encoding="utf-8")
            self.assertIn(f"macOS {minimum} or later", text, guide)


class WindowsInstallerTests(unittest.TestCase):
    """The installer and the installed programs say who made them and which version."""

    def script(self) -> str:
        """Return the Inno Setup script of version 1.2.3."""
        module = packaging_module("build_desktop")
        with (
            tempfile.TemporaryDirectory(prefix="autopcb-iss-") as folder,
            patch.object(module.InstallerBuilder, "run"),
        ):
            bundle = Path(folder) / "dist" / "AutoPCB"
            bundle.mkdir(parents=True)
            module.WindowsInstaller.build(
                bundle, Path(folder), "1.2.3.dev4", Path("ISCC"), Path("icon.ico")
            )
            return (bundle.parent / "AutoPCB.iss").read_text(encoding="utf-8-sig")

    def test_windows_knows_the_app_by_the_id_of_the_other_systems(self):
        lines = self.script().splitlines()
        self.assertIn("AppId=org.granderobots.autopcb", lines)
        self.assertIn("AppPublisher=GRANDE Robots", lines)
        self.assertIn("AppVersion=1.2.3.dev4", lines)
        self.assertIn("VersionInfoVersion=1.2.3", lines)

    def test_the_manual_check_looks_for_the_uninstall_entry_of_that_id(self):
        app_id = re.search(r"^AppId=(.+)$", self.script(), re.MULTILINE).group(1)
        check = (PACKAGING / "check_windows_release.ps1").read_text(encoding="utf-8")
        self.assertIn(rf"\CurrentVersion\Uninstall\{app_id}_is1'", check)

    def test_a_release_candidate_builds_with_numeric_file_versions(self):
        module = packaging_module("build_desktop")
        with tempfile.TemporaryDirectory(prefix="autopcb-version-") as folder:
            resource = module.WindowsVersionResource()(
                "1.2.3rc1", Path(folder) / "version.txt"
            ).read_text(encoding="utf-8")
        self.assertIn("filevers=(1, 2, 3, 0)", resource)
        self.assertIn("StringStruct('ProductVersion', '1.2.3rc1')", resource)

    def test_the_programs_carry_the_version_company_product_and_copyright(self):
        module = packaging_module("build_desktop")
        with tempfile.TemporaryDirectory(prefix="autopcb-version-") as folder:
            resource = module.WindowsVersionResource()(
                "1.2.3.dev4", Path(folder) / "version.txt"
            ).read_text(encoding="utf-8")
        self.assertIn("filevers=(1, 2, 3, 0)", resource)
        self.assertIn("prodvers=(1, 2, 3, 0)", resource)
        for name, value in (
            ("CompanyName", "GRANDE Robots"),
            ("ProductName", "AutoPCB"),
            ("FileVersion", "1.2.3.dev4"),
            ("ProductVersion", "1.2.3.dev4"),
            ("LegalCopyright", "Copyright (C) 2026 GRANDE Robots and Aaron John Sabu"),
        ):
            self.assertIn(f"StringStruct('{name}', '{value}')", resource)


class ThirdPartyLicensesTests(unittest.TestCase):
    """Every bundled file needs an owner, and every owner but AutoPCB a license text."""

    def setUp(self):
        """Install a stand-in distribution and prepare a build and a bundle folder."""
        temp = tempfile.TemporaryDirectory(prefix="autopcb-licenses-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.site, self.work, self.bundle = (
            self.root / name for name in ("site", "work", "bundle")
        )
        info = self.site / "demo-1.0.dist-info"
        for folder in (info / "licenses", self.work, self.bundle):
            folder.mkdir(parents=True)
        (self.site / "demo.py").write_text("", encoding="utf-8")
        self.text = info / "licenses" / "LICENSE"
        self.text.write_text("Demo terms", encoding="utf-8")
        (info / "METADATA").write_text(
            "Metadata-Version: 2.4\nName: demo\nVersion: 1.0\n"
            "License-Expression: MIT\n",
            encoding="utf-8",
        )
        (info / "RECORD").write_text(
            "demo.py,,\ndemo-1.0.dist-info/licenses/LICENSE,,\n", encoding="utf-8"
        )
        self.collect = packaging_module("third_party").ThirdPartyLicenses()

    def write(self, *sources: Path) -> Path:
        """Collect the licenses of a bundle made from AutoPCB and the given files."""
        files = [(path.name, str(path), "DATA") for path in sources]
        modules = [("run", str(PACKAGING.parent / "scripts/run.py"), "PYMODULE")]
        (self.work / "COLLECT-00.toc").write_text(repr((files,)), encoding="utf-8")
        (self.work / "PYZ-00.toc").write_text(
            repr(("base.pyz", modules)), encoding="utf-8"
        )
        with patch.object(sys, "path", [str(self.site), *sys.path]):
            return self.collect(self.work, self.bundle, "1.2.3")

    def test_a_bundled_distribution_brings_its_license(self):
        target = self.write(self.site / "demo.py")
        self.assertEqual((target / "demo" / "LICENSE").read_text(), "Demo terms")
        index = (target / "README.txt").read_text(encoding="utf-8")
        self.assertIn("demo 1.0: MIT", index)
        self.assertIn("GNU Lesser General Public License", index)
        self.assertTrue((target / "Python" / "python.txt").is_file())
        self.assertIn(
            "GNU GENERAL PUBLIC LICENSE",
            (target / "GPL-3.0.txt").read_text(encoding="utf-8"),
        )

    def test_the_index_names_the_source_code_of_each_version(self):
        lines = (self.write(self.site / "demo.py") / "README.txt").read_text().split()
        for address in (
            "https://github.com/GRANDE-Robots/autopcb/tree/v1.2.3",
            f"https://www.python.org/ftp/python/{platform.python_version()}/",
            "https://pypi.org/project/demo/1.0/#files",
        ):
            self.assertIn(address, lines)

    def test_a_copied_text_does_not_keep_a_mode_that_lets_everyone_write(self):
        self.text.chmod(0o666)
        target = self.write(self.site / "demo.py")
        own, copied = (
            (target / name).stat().st_mode for name in ("README.txt", "demo/LICENSE")
        )
        self.assertEqual(oct(copied), oct(own))

    def test_the_installers_are_built_with_the_python_whose_license_they_carry(self):
        root = PACKAGING.parent
        workflow = (root / ".github" / "workflows" / "installers.yml").read_text(
            encoding="utf-8"
        )
        built = re.search(r'INSTALLER_PYTHON: "(3\.\d+)"', workflow).group(1)
        self.assertEqual(
            set(re.findall(r"python-version: (.+)", workflow)),
            {"${{ env.INSTALLER_PYTHON }}"},
        )
        license = (PACKAGING / "licenses" / "python.txt").read_text(encoding="utf-8")
        self.assertTrue(license.startswith(f"License of Python {built} and"), built)
        for guide, mention in (
            ("README.md", r"installer needs Python (3\.\d+)"),
            ("packaging/README.md", r"needs Python (3\.\d+)"),
            ("packaging/licenses/README.md", r"license of Python (3\.\d+)"),
        ):
            text = (root / guide).read_text(encoding="utf-8")
            self.assertEqual(set(re.findall(mention, text)), {built}, guide)

    def test_the_release_notes_name_the_source_code_of_the_qt_that_is_bundled(self):
        project = (PACKAGING.parent / "pyproject.toml").read_text(encoding="utf-8")
        pinned = re.search(r"PySide6-Essentials==([\d.]+)\"", project).group(1)
        notes = (PACKAGING / "release-notes.md").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r"PySide6[ -](\d[\d.]*\d)", notes)), {pinned})
        for address in self.collect.addresses("PySide6_Essentials", pinned):
            self.assertIn(f"<{address.strip()}>", notes)

    def test_a_windows_bundle_brings_the_terms_of_the_microsoft_runtime(self):
        with patch.object(sys, "platform", "win32"):
            target = self.write(self.site / "demo.py")
        self.assertTrue((target / "Microsoft" / "microsoft.txt").is_file())

    def test_a_distribution_without_a_license_text_stops_the_build(self):
        (self.site / "demo-1.0.dist-info" / "RECORD").write_text(
            "demo.py,,\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "demo is bundled but has no license"):
            self.write(self.site / "demo.py")

    def test_a_file_of_unknown_origin_stops_the_build(self):
        stray = self.root / "libstray.so"
        stray.write_text("", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unknown origin: .*libstray.so"):
            self.write(stray)


class DebianPackageTests(unittest.TestCase):
    """The package names what it needs and installs a launcher, an entry and an icon."""

    @classmethod
    def setUpClass(cls):
        """Load the builder and build a package from a stand-in application bundle."""
        if not shutil.which("dpkg-shlibdeps"):
            raise unittest.SkipTest("dpkg-dev is not installed")
        module = packaging_module("build_desktop")
        cls.temp = tempfile.TemporaryDirectory(prefix="autopcb-deb-")
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        bundle = root / "dist" / "AutoPCB"
        bundle.mkdir(parents=True)
        shutil.copy2(shutil.which("dpkg-deb"), bundle / "AutoPCB")
        (bundle / "notes.txt").write_text("not a program", encoding="utf-8")
        output = root / "out"
        output.mkdir()
        cls.package = module.InstallerBuilder.linux(bundle, output, "1.2.3")

    def dpkg(self, option: str) -> str:
        """Return the text of one dpkg-deb listing of the built package."""
        return subprocess.run(
            ["dpkg-deb", option, str(self.package)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    def test_the_package_is_named_for_its_version_and_architecture(self):
        self.assertRegex(self.package.name, r"^autopcb_1\.2\.3_[a-z0-9]+\.deb$")

    def test_the_install_commands_name_the_package_that_is_built(self):
        name = self.package.name.replace("arm64", "amd64")
        root = PACKAGING.parent
        for guide in ("packaging/release-notes.md", "README.md"):
            text = (root / guide).read_text(encoding="utf-8")
            patterns = re.findall(r"apt install \./([^\s`]+\.deb)", text)
            self.assertTrue(patterns, guide)
            for pattern in patterns:
                self.assertTrue(fnmatch.fnmatch(name, pattern), (guide, pattern))

    def test_the_package_depends_on_kicad_10_and_the_libraries_it_uses(self):
        self.assertRegex(
            self.dpkg("--info"), r"Depends: kicad \(>= 10\.0\), .*libc6 \(>= "
        )

    def test_the_package_installs_the_launcher_entry_and_icon(self):
        listing = self.dpkg("--contents")
        for installed in (
            "./opt/autopcb/AutoPCB",
            "./usr/bin/autopcb -> /opt/autopcb/AutoPCB",
            "./usr/share/doc/autopcb/copyright -> /opt/autopcb/licenses/README.txt",
            "./usr/share/applications/autopcb.desktop",
            "./usr/share/icons/hicolor/scalable/apps/autopcb.svg",
        ):
            self.assertIn(installed, listing)

    def test_the_desktop_entry_launches_the_desktop_with_the_icon(self):
        entry = subprocess.run(
            ["dpkg-deb", "--fsys-tarfile", str(self.package)],
            capture_output=True,
            check=True,
        ).stdout
        temp = Path(self.temp.name) / "unpacked"
        temp.mkdir()
        subprocess.run(["tar", "-x", "-C", str(temp)], input=entry, check=True)
        text = (temp / "usr/share/applications/autopcb.desktop").read_text()
        self.assertIn("Exec=/usr/bin/autopcb desktop", text)
        self.assertIn("Icon=autopcb", text)


if __name__ == "__main__":
    unittest.main()
