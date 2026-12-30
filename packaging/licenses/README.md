# licenses

License texts that the desktop bundle needs and that no installed Python package carries. `third_party.py` copies them next to the texts it finds in the packages.

When the bundle moves to another version of Qt, Python, `cffi` or `cryptography`, copy their texts and `microsoft.txt` again from the sources named at their top. The version of Qt is that of `PySide6-Essentials` in the extra `desktop-build` of `pyproject.toml`; the license paragraph of the release notes names it too.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`cryptography.txt`](cryptography.txt) | The licenses of the Rust libraries in `cryptography` that do not offer the Apache License, for both versions that the installers contain. | None | `packaging/third_party.py` |
| [`LGPL-3.0.txt`](LGPL-3.0.txt) | GNU Lesser General Public License, version 3, the license of Qt, PySide6 and Shiboken in AutoPCB. It builds on the GNU General Public License. | `LICENSE` in the root | `packaging/third_party.py` |
| [`libffi.txt`](libffi.txt) | The license of `libffi`, which `cffi` contains on Windows and Linux without its text. | None | `packaging/third_party.py` |
| [`microsoft.txt`](microsoft.txt) | The terms of the Microsoft Visual C++ runtime, which only the Windows bundle contains. | None | `packaging/third_party.py` |
| [`python.txt`](python.txt) | The license of Python 3.14 and of the software inside it. | None | `packaging/third_party.py` |
| [`qt.txt`](qt.txt) | Copyright notices and licenses of the third-party code in Qt 6.12, for the modules that AutoPCB ships. | None | `packaging/third_party.py` |
