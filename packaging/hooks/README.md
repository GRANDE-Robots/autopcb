# hooks

PyInstaller hooks that replace the ones PyInstaller ships.

## File Structure

| File | Relevance | Dependencies | Used by |
| --- | --- | --- | --- |
| [`hook-PySide6.QtGui.py`](hook-PySide6.QtGui.py) | Collects Qt GUI without plugins that AutoPCB does not use: the GPL-only virtual keyboard, the PDF image format and the platforms for screens without a desktop. | PyInstaller, PySide6 | `packaging/autopcb.spec` |
