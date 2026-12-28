"""kicad_editor.py: find a board that is open in KiCad's PCB editor, read it and reload it.

A running KiCad answers only when its API is on (Preferences > Plugins).

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import sys
import tempfile
from pathlib import Path
from typing import Iterator

from core.kicad_ipc import IpcLink, wire_format
from core.paths import CACHE_ENV


ONE_KICAD = (
    "On Windows only the KiCad that was started first answers. Close every KiCad and "
    "open the board in a single one."
)


class EditorError(RuntimeError):
    """KiCad refused a request."""


class EditorBusy(EditorError):
    """KiCad cannot take a request now, for example while the user draws a track."""


class KiCadApi:
    """Sends commands to one running KiCad."""

    COMMANDS = "type.googleapis.com/kiapi.common.commands."
    OK, NOT_READY, OTHER_KICAD, BUSY = 1, 4, 6, 7

    def __init__(self, link: IpcLink, token: str = "") -> None:
        """Use the socket or pipe of a running KiCad.

        Inputs:
            link: Connection to that KiCad.
            token: Name that this KiCad gave itself, so that another one refuses, or
                nothing to talk to any.
        """
        self._link, self._token = link, token

    def __call__(self, command: str, content: bytes) -> dict[int, list[int | bytes]]:
        """Run a command and return the fields of its answer.

        Inputs:
            command: Name of a message in KiCad's ``editor_commands.proto``.
            content: The packed fields of that message.
        Outputs:
            Raises EditorBusy or EditorError with KiCad's reason, and OSError when KiCad
            does not answer.
        """
        pack, unpack = wire_format.pack, wire_format.unpack
        message = pack((1, self.COMMANDS + command), (2, content))
        header = pack(*([(1, self._token)] if self._token else ()), (2, "AutoPCB"))
        answer = unpack(self._link(pack((1, header), (2, message))))
        status = unpack(answer.get(2, [b""])[0])
        code = status.get(1, [0])[0]
        if code != self.OK:
            reason = status.get(2, [b"KiCad refused the request"])[0].decode()
            if code == self.OTHER_KICAD:
                reason = f"Another KiCad answered. {ONE_KICAD}"
            busy = code in (self.NOT_READY, self.BUSY)
            raise (EditorBusy if busy else EditorError)(reason)
        return unpack(unpack(answer.get(3, [b""])[0]).get(2, [b""])[0])


class OpenBoard:
    """A board that a running KiCad has open in its PCB editor."""

    PCB_GROUP = 17

    def __init__(self, api: KiCadApi, document: bytes) -> None:
        """Address the board by the document KiCad reported for it."""
        self._api, self._document = api, document

    @property
    def path(self) -> Path:
        """The board's file as KiCad reports it: the project folder and the file name."""
        document = wire_format.unpack(self._document)
        project = wire_format.unpack(document.get(5, [b""])[0])
        folder, name = project.get(2, [b""])[0], document.get(4, [b""])[0]
        return Path(folder.decode()) / name.decode()

    def verify_idle(self) -> None:
        """Raise EditorBusy while the user is in the middle of an operation."""
        header = wire_format.pack((1, self._document))
        self._api(
            "GetItems", wire_format.pack((1, header), (2, bytes((self.PCB_GROUP,))))
        )

    def text(self) -> str:
        """The board as KiCad would save it now, with the edits that are not saved."""
        answer = self._api(
            "SaveDocumentToString", wire_format.pack((1, self._document))
        )
        return answer.get(2, [b""])[0].decode()

    def reload(self) -> None:
        """Let KiCad load the board's file again. Edits that are not saved are lost."""
        self._api("RevertDocument", wire_format.pack((1, self._document)))


class OpenBoards:
    """Finds the PCB editors that have a board file open."""

    PCB = 3

    def __init__(self, timeout_s: float = 60) -> None:
        """Wait for each answer of a KiCad for up to ``timeout_s``."""
        self._timeout_s = timeout_s

    def _addresses(self) -> Iterator[str]:
        """The sockets where a KiCad of this computer may answer."""
        if os.name == "nt":
            yield from fnmatch.filter(os.listdir("\\\\.\\pipe\\"), "*/kicad/api*.sock")
            return
        folders = {"/tmp"}
        if sys.platform != "darwin":
            folders.add(os.environ.get(CACHE_ENV, tempfile.gettempdir()))
        for folder in sorted(set(map(os.path.realpath, folders))):
            yield from map(str, Path(folder, "kicad").glob("api*.sock"))

    def _saved(self, api: KiCadApi) -> list[OpenBoard]:
        """The boards that a KiCad has open and that exist as a file."""
        answer = api("GetOpenDocuments", wire_format.pack((1, self.PCB)))
        opened = (OpenBoard(api, document) for document in answer.get(1, ()))
        return [item for item in opened if item.path.is_file()]

    def __call__(self, board: Path) -> list[OpenBoard]:
        """The open boards whose file is ``board``, one for each PCB editor."""
        found = []
        for address in self._addresses():
            with contextlib.suppress(OSError, EditorError):
                api = KiCadApi(IpcLink(address, self._timeout_s))
                found += [
                    item
                    for item in self._saved(api)
                    if os.path.samefile(item.path, board)
                ]
        return found

    def beside_button(self) -> Path:
        """The board in the KiCad whose toolbar button started this program.

        Outputs:
            The board file. Raises EditorError or OSError with what the user can do.
        """
        address = os.environ.get("KICAD_API_SOCKET", "").removeprefix("ipc://")
        api = KiCadApi(
            IpcLink(address, self._timeout_s), os.environ.get("KICAD_API_TOKEN", "")
        )
        found = self._saved(api)
        if not found:
            raise EditorError(
                "Save the board in KiCad first, then use the button again."
            )
        return found[0].path


open_boards = OpenBoards()
