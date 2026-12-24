"""hook-PySide6.QtGui.py: choose the Qt plugins that the AutoPCB bundle ships.

PyInstaller runs it in place of its own hook of the same name, before it follows the
plugins to the libraries they need. Left out are the virtual keyboard, which Qt offers
only under the GPL or a commercial license, the PDF image reader, and the plugins for
devices without a desktop.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from PyInstaller.utils.hooks.qt import add_qt6_dependencies

UNUSED = (
    "virtualkeyboard",
    "qpdf",
    "egldeviceintegrations",
    "generic",
    "eglfs",
    "linuxfb",
    "minimal",
    "vkkhrdisplay",
    "vnc",
)

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
binaries = [
    (source, folder)
    for source, folder in binaries
    if not any(name in str(source).lower() for name in UNUSED)
]
