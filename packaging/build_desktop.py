"""build_desktop.py: build the paired CLI/desktop bundle and a platform installer on the host OS.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import platform
import plistlib
import shutil
import struct
import subprocess
import sys
import tempfile
import time

from app_icon import AppIcon
from third_party import COPYRIGHT, PUBLISHER, ThirdPartyLicenses

ROOT = Path(__file__).resolve().parents[1]
ICON = ROOT / "scripts" / "autopcb" / "autopcb.svg"
# The same name as the Android app and on every desktop system.
APP_ID = "org.granderobots.autopcb"


class WindowsVersionResource:
    """Writes the version resource that Windows shows for the installed programs."""

    def __call__(self, version: str, path: Path) -> Path:
        """Write the resource of a version in the text form that PyInstaller reads.

        Inputs:
            version: Project version; its release numbers become the file version.
            path: The file to write.
        Outputs:
            ``path``. Raises ValueError when a release number is not a whole number.
        """
        release = InstallerBuilder.release(version).split(".")
        numbers = tuple(int(part) for part in release) + (0,) * (4 - len(release))
        strings = (
            ("CompanyName", PUBLISHER),
            ("FileDescription", "AutoPCB"),
            ("FileVersion", version),
            ("LegalCopyright", COPYRIGHT),
            ("ProductName", "AutoPCB"),
            ("ProductVersion", version),
        )
        table = ", ".join(f"StringStruct({n!r}, {v!r})" for n, v in strings)
        path.write_text(
            f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}),\n"
            f"    kids=[StringFileInfo([StringTable('040904B0', [{table}])]),\n"
            "          VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n",
            encoding="utf-8",
        )
        return path


class WindowsInstaller:
    """Builds the Windows installer with Inno Setup."""

    @staticmethod
    def compiler(requested: Path | None) -> Path:
        """Locate Inno Setup's compiler.

        Inputs:
            requested: A path to use as given, or None to search PATH and the standard install folders.
        Outputs:
            The compiler path. Raises ValueError when it does not exist or Inno Setup 6 is not installed.
        """
        if requested is not None:
            candidate = requested.expanduser().resolve()
            if not candidate.is_file():
                raise ValueError(f"Inno Setup compiler does not exist: {candidate}")
            return candidate
        if located := shutil.which("ISCC"):
            return Path(located).resolve()
        roots = [
            Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)")),
            Path(os.environ.get("ProgramFiles", "C:/Program Files")),
        ]
        if local := os.environ.get("LOCALAPPDATA"):
            roots.append(Path(local) / "Programs")
        for root in roots:
            candidate = root / "Inno Setup 6" / "ISCC.exe"
            if candidate.is_file():
                return candidate.resolve()
        raise ValueError("Install Inno Setup 6 or pass --iscc PATH to its compiler.")

    @staticmethod
    def check_payload(executable: Path, *, require_x64: bool) -> None:
        # Inspect the built file without launching it on the compiler host.
        """Check the built executable is a Windows program, and 64-bit when required, without running it.

        Raises RuntimeError when the file is missing or is not a valid x64 PE executable.
        """
        if not executable.is_file():
            raise RuntimeError(f"PyInstaller did not produce {executable}")
        with executable.open("rb") as binary:
            dos = binary.read(64)
            if len(dos) != 64 or dos[:2] != b"MZ":
                raise RuntimeError(f"Invalid Windows executable: {executable}")
            binary.seek(struct.unpack_from("<I", dos, 60)[0])
            pe = binary.read(6)
        if len(pe) != 6 or pe[:4] != b"PE\0\0":
            raise RuntimeError(f"Invalid Windows executable: {executable}")
        if require_x64 and pe[4:] != b"\x64\x86":
            raise RuntimeError(
                "Build the Windows installer with an x64 Python runtime."
            )

    @staticmethod
    def build(
        bundle: Path, output: Path, version: str, compiler: Path, icon: Path
    ) -> Path:
        """Write the Inno Setup script for a bundle and compile it.

        Inputs:
            bundle: The PyInstaller output folder.
            output: Folder that receives the installer.
            version: Project version.
            compiler: Path of Inno Setup's compiler.
            icon: The ``.ico`` file of the installer.
        Outputs:
            The installer path, ``AutoPCB-<version>-windows.exe`` in ``output``.
        """
        spec = bundle.parent / "AutoPCB.iss"
        spec.write_text(
            f"""[Setup]
AppId={APP_ID}
AppName=AutoPCB
AppVersion={version}
AppPublisher={PUBLISHER}
AppCopyright={COPYRIGHT}
VersionInfoVersion={InstallerBuilder.release(version)}
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
DefaultDirName={{localappdata}}\\Programs\\AutoPCB
PrivilegesRequired=lowest
OutputDir={output}
OutputBaseFilename=AutoPCB-{version}-windows
SetupIconFile={icon}
UninstallDisplayIcon={{app}}\\AutoPCB.exe
Compression=lzma
SolidCompression=yes
[Files]
Source: "{bundle}\\*"; DestDir: "{{app}}"; Flags: recursesubdirs createallsubdirs ignoreversion
[Icons]
Name: "{{userprograms}}\\AutoPCB"; Filename: "{{app}}\\AutoPCBw.exe"; Parameters: "desktop"; WorkingDir: "{{app}}"
""",
            encoding="utf-8-sig",
        )
        InstallerBuilder.run(compiler, spec)
        return output / f"AutoPCB-{version}-windows.exe"


class InstallerBuilder:
    """Runs the packaging tools and builds the macOS disk image and the Debian package."""

    # The bundled Qt libraries are built for this macOS and later.
    MACOS_MINIMUM = "14.4"

    @staticmethod
    def release(version: str) -> str:
        """Return the release numbers of a project version, without its ``.dev`` part."""
        return version.partition(".dev")[0]

    @staticmethod
    def run(*arguments: str | Path) -> None:
        """Run one packaging command in the project root; raises CalledProcessError on failure."""
        subprocess.run([str(arg) for arg in arguments], cwd=ROOT, check=True)

    @staticmethod
    def binaries(folder: Path, magic: bytes) -> list[Path]:
        """Return the files in a folder, links left out, that begin with ``magic``."""
        found = []
        for path in sorted(folder.rglob("*")):
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as handle:
                    if handle.read(len(magic)) == magic:
                        found.append(path)
        return found

    @staticmethod
    def macos(bundle: Path, output: Path, version: str, icon: Path) -> Path:
        """Build a macOS disk image holding the app bundle.

        Inputs:
            bundle: The PyInstaller output folder.
            output: Folder that receives the image.
            version: Project version.
            icon: The ``.icns`` file of the app.
        Outputs:
            The ``AutoPCB-<version>-macos-<architecture>.dmg`` path. The image and the code
            in it are signed for notarization with the identity that
            ``AUTOPCB_CODESIGN_IDENTITY`` names. Without one the code gets an ad-hoc
            signature, which Apple silicon needs to run it but which names nobody.
        """
        image = bundle.parent / "image"
        contents = image / "AutoPCB.app" / "Contents"
        mac = contents / "MacOS"
        mac.mkdir(parents=True)
        engine = contents / "Resources" / "AutoPCB"
        shutil.copytree(bundle, engine, symlinks=True)
        start = mac / "launch"
        start.write_text(
            '#!/bin/sh\nexec "$(dirname "$0")/../Resources/AutoPCB/AutoPCB" desktop "$@"\n',
            encoding="utf-8",
        )
        start.chmod(0o755)
        shutil.copy2(icon, contents / "Resources" / "AutoPCB.icns")
        release = InstallerBuilder.release(version)
        with (contents / "Info.plist").open("wb") as handle:
            plistlib.dump(
                {
                    "CFBundleName": "AutoPCB",
                    "CFBundleIdentifier": APP_ID,
                    "CFBundleExecutable": "launch",
                    "CFBundleIconFile": "AutoPCB",
                    "CFBundlePackageType": "APPL",
                    "CFBundleShortVersionString": release,
                    "CFBundleVersion": release,
                    "LSMinimumSystemVersion": InstallerBuilder.MACOS_MINIMUM,
                    "NSHighResolutionCapable": True,
                },
                handle,
            )
        # Inside out, because --deep does not sign programs and libraries under Resources.
        code = {
            path.parents[2] if path.parents[2].suffix == ".framework" else path
            for path in InstallerBuilder.binaries(engine, b"\xcf\xfa\xed\xfe")
        }
        code = [*sorted(code), contents.parent]
        signer = os.environ.get("AUTOPCB_CODESIGN_IDENTITY")
        sign = ["codesign", "--force", "--sign", signer or "-"]
        hardened = []
        if signer:
            sign.append("--timestamp")
            hardened = ["--options", "runtime"]
        InstallerBuilder.run(*sign, *hardened, *code)
        InstallerBuilder.run("codesign", "--verify", "--strict", *code)
        target = output / f"AutoPCB-{version}-macos-{platform.machine()}.dmg"
        InstallerBuilder.disk_image(image, target)
        if signer:
            InstallerBuilder.run(*sign, target)
        return target

    @staticmethod
    def disk_image(folder: Path, target: Path) -> None:
        """Write a folder to a macOS disk image.

        ``hdiutil`` fills a mounted image and fails when a system service still reads that
        volume as it is detached, so a failed image is made again after a pause. Raises
        CalledProcessError when the last of four attempts fails.
        """
        for pause_s in (5, 15, 45, None):
            try:
                InstallerBuilder.run(
                    "hdiutil",
                    "create",
                    "-ov",
                    "-volname",
                    "AutoPCB",
                    "-srcfolder",
                    folder,
                    "-fs",
                    "HFS+",
                    target,
                )
                return
            except subprocess.CalledProcessError:
                if pause_s is None:
                    raise
                time.sleep(pause_s)

    @staticmethod
    def libraries(bundle: Path) -> str:
        """Return the Debian packages, as a ``Depends`` list, whose libraries a bundle needs.

        ``dpkg-shlibdeps`` works them out from every program and library in the bundle. It
        fails, and raises CalledProcessError, when this computer lacks one of them.
        """
        binaries = InstallerBuilder.binaries(bundle, b"\x7fELF")
        project = bundle.parent / "shlibdeps"
        (project / "debian").mkdir(parents=True)
        (project / "debian" / "control").write_text(
            "Source: autopcb\n\nPackage: autopcb\nArchitecture: any\n", encoding="utf-8"
        )
        bundled = sorted({f"-l{path.parent}" for path in binaries})
        listed = subprocess.check_output(
            ["dpkg-shlibdeps", "-O", "--ignore-missing-info", *bundled, *binaries],
            cwd=project,
            text=True,
        )
        return listed.strip().removeprefix("shlibs:Depends=")

    @staticmethod
    def linux(bundle: Path, output: Path, version: str) -> Path:
        """Build a Debian package that installs the bundle under ``/opt/autopcb``.

        Inputs:
            bundle: The PyInstaller output folder.
            output: Folder that receives the package.
            version: Project version.
        Outputs:
            The ``autopcb_<version>_<architecture>.deb`` path. It depends on KiCad 10 and on the
            system libraries the bundle needs, and installs a ``/usr/bin/autopcb`` link, a
            desktop entry and its icon.
        """
        package = bundle.parent / "package"
        control = package / "DEBIAN"
        control.mkdir(parents=True)
        arch = subprocess.check_output(
            ["dpkg", "--print-architecture"], text=True
        ).strip()
        (control / "control").write_text(
            f"Package: autopcb\nVersion: {version}\nSection: electronics\nPriority: optional\n"
            f"Architecture: {arch}\nMaintainer: AutoPCB\n"
            f"Depends: kicad (>= 10.0), {InstallerBuilder.libraries(bundle)}\n"
            "Description: Local KiCad project design and verification application\n",
            encoding="utf-8",
        )
        engine = package / "opt" / "autopcb"
        shutil.copytree(bundle, engine, symlinks=True)
        binaries = package / "usr" / "bin"
        binaries.mkdir(parents=True)
        (binaries / "autopcb").symlink_to("/opt/autopcb/AutoPCB")
        documents = package / "usr" / "share" / "doc" / "autopcb"
        documents.mkdir(parents=True)
        (documents / "copyright").symlink_to("/opt/autopcb/licenses/README.txt")
        shortcuts = package / "usr" / "share" / "applications"
        shortcuts.mkdir(parents=True)
        (shortcuts / "autopcb.desktop").write_text(
            "[Desktop Entry]\nType=Application\nName=AutoPCB\nExec=/usr/bin/autopcb desktop\n"
            "Icon=autopcb\nCategories=Development;Electronics;\nTerminal=false\n",
            encoding="utf-8",
        )
        icons = package / "usr" / "share" / "icons" / "hicolor" / "scalable" / "apps"
        icons.mkdir(parents=True)
        shutil.copy2(ICON, icons / "autopcb.svg")
        result = output / f"autopcb_{version}_{arch}.deb"
        InstallerBuilder.run(
            "dpkg-deb", "--root-owner-group", "--build", package, result
        )
        return result


class DesktopBuildCommand:
    """Command-line entry: build the desktop bundle and, unless ``--bundle-only``, its installer."""

    def __call__(self) -> int:
        """Build the bundle with PyInstaller and, unless ``--bundle-only``, the platform installer.

        Reads ``--output``, a new directory, ``--bundle-only`` and, on Windows, ``--iscc``.
        Prints the artifact path and returns 0. Raises RuntimeError when the installer
        command produces no artifact and FileExistsError if the output appears during the build.
        """
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument(
            "--output", type=Path, required=True, help="new output directory"
        )
        parser.add_argument(
            "--bundle-only",
            action="store_true",
            help="stop after the bundle, without an installer",
        )
        parser.add_argument(
            "--iscc", type=Path, help="path to Inno Setup's Windows compiler"
        )
        args = parser.parse_args()
        on_windows = sys.platform == "win32"
        if args.iscc is not None and (not on_windows or args.bundle_only):
            parser.error("--iscc applies only to a Windows installer build")
        output = args.output.resolve()
        if output.exists():
            parser.error("--output must be a new directory")
        output.parent.mkdir(parents=True, exist_ok=True)
        if on_windows and not args.bundle_only:
            try:
                compiler = WindowsInstaller.compiler(args.iscc)
            except ValueError as error:
                parser.error(str(error))
        import tomllib

        version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["version"]
        with tempfile.TemporaryDirectory(
            prefix="autopcb-package-", dir=output.parent
        ) as temporary:
            scratch = Path(temporary)
            icon = ICON
            if suffix := {"win32": ".ico", "darwin": ".icns"}.get(sys.platform):
                icon = AppIcon()(icon, scratch / f"AutoPCB{suffix}")
            resources = [icon]
            if on_windows:
                resources.append(
                    WindowsVersionResource()(version, scratch / "version.txt")
                )
            InstallerBuilder.run(
                sys.executable,
                "-m",
                "PyInstaller",
                "--noconfirm",
                "--distpath",
                scratch / "dist",
                "--workpath",
                scratch / "work",
                ROOT / "packaging" / "autopcb.spec",
                "--",
                *resources,
            )
            bundle = scratch / "dist" / "AutoPCB"
            executable = bundle / ("AutoPCB.exe" if on_windows else "AutoPCB")
            if on_windows:
                for program in (executable, bundle / "AutoPCBw.exe"):
                    WindowsInstaller.check_payload(
                        program, require_x64=not args.bundle_only
                    )
            else:
                InstallerBuilder.run(executable, "--help")
            ThirdPartyLicenses()(scratch / "work" / "autopcb", bundle, version)
            stage = scratch / "ready"
            stage.mkdir()
            if args.bundle_only:
                shutil.move(bundle, stage / bundle.name)
                artifact = stage / bundle.name
            elif on_windows:
                artifact = WindowsInstaller.build(
                    bundle, stage, version, compiler, icon
                )
            elif sys.platform == "darwin":
                artifact = InstallerBuilder.macos(bundle, stage, version, icon)
            elif sys.platform == "linux":
                artifact = InstallerBuilder.linux(bundle, stage, version)
            else:
                parser.error(f"Unknown installer platform: {sys.platform}")
            if not artifact.exists():
                raise RuntimeError("Installer command returned without an artifact")
            if output.exists():
                raise FileExistsError(f"Output appeared during the build: {output}")
            stage.rename(output)
        print(output / artifact.name)
        return 0


main = DesktopBuildCommand()

if __name__ == "__main__":
    raise SystemExit(main())
