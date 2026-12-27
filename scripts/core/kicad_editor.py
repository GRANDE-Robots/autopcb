"""kicad_editor.py: find a board that is open in KiCad's PCB editor, read it and reload it.

A running KiCad answers only when its API is on (Preferences > Plugins).

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import fnmatch
import os
import sys
import tempfile
from pathlib import Path
from typing import Iterator

from core.kicad_ipc import IpcLink, wire_format
from core.paths import CACHE_ENV


class EditorError(RuntimeError):
    """KiCad refused a request."""


class EditorBusy(EditorError):
    """KiCad cannot take a request now, for example while the user draws a track."""


class KiCadApi:
    """Sends commands to one running KiCad."""

    COMMANDS = "type.googleapis.com/kiapi.common.commands."
    OK, NOT_READY, BUSY = 1, 4, 7

    def __init__(self, link: IpcLink) -> None:
        """Use the socket or pipe of a running KiCad."""
        self._link = link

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
        answer = unpack(self._link(pack((1, pack((2, "AutoPCB"))), (2, message))))
        status = unpack(answer.get(2, [b""])[0])
        code = status.get(1, [0])[0]
        if code != self.OK:
            reason = status.get(2, [b"KiCad refused the request"])[0].decode()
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

    TIMEOUT_S, PCB = 60, 3

    def _addresses(self) -> Iterator[str]:
        """The sockets where a KiCad of this computer may answer."""
        if os.name == "nt":
            yield from fnmatch.filter(os.listdir("\\\\.\\pipe\\"), "*/kicad/api*.sock")
            return
        folders = {"/tmp"}
        if sys.platform != "darwin":
            folders.add(os.environ.get(CACHE_ENV, tempfile.gettempdir()))
        for folder in sorted(folders):
            yield from map(str, Path(folder, "kicad").glob("api*.sock"))

    def __call__(self, board: Path) -> list[OpenBoard]:
        """The open boards whose file is ``board``, one for each PCB editor."""
        found = []
        for address in self._addresses():
            try:
                api = KiCadApi(IpcLink(address, self.TIMEOUT_S))
                answer = api("GetOpenDocuments", wire_format.pack((1, self.PCB)))
            except (OSError, EditorError):
                continue
            opened = (OpenBoard(api, document) for document in answer.get(1, ()))
            found += [
                item
                for item in opened
                if item.path.is_file() and os.path.samefile(item.path, board)
            ]
        return found


open_boards = OpenBoards()
