# licenses

License texts that the desktop bundle needs and that no installed Python package carries. `third_party.py` copies them next to the texts it finds in the packages.

When the bundle moves to another Qt or Python version, copy `qt.txt` and `python.txt` again from the pages named at their top.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`GPL-3.0.txt`](GPL-3.0.txt) | GNU General Public License, version 3, which the Lesser license builds on. | None | `packaging/third_party.py` |
| [`LGPL-3.0.txt`](LGPL-3.0.txt) | GNU Lesser General Public License, version 3, the license of Qt, PySide6 and Shiboken in AutoPCB. | `GPL-3.0.txt` | `packaging/third_party.py` |
| [`python.txt`](python.txt) | The license of Python 3.12 and of the software inside it. | None | `packaging/third_party.py` |
| [`qt.txt`](qt.txt) | Copyright notices and licenses of the third-party code in Qt 6.12, for the modules that AutoPCB ships. | None | `packaging/third_party.py` |
