"""test_kicad_editor.py: check the connection to a running KiCad against recorded messages.

The recorded bytes come from KiCad's own Python library (kicad-python 0.9.3).

Copyright: GRANDE Robots and Aaron John Sabu
"""

import os
import socket
import struct
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from core.kicad_editor import EditorBusy, EditorError, KiCadApi, OpenBoard, OpenBoards
from core.kicad_ipc import IpcLink, wire_format
from core.paths import CACHE_ENV

DOCUMENT = bytes.fromhex("0803220b612e6b696361645f7063622a080a016112032f622f")
SAVED = bytes.fromhex(
    "0a030a0174120208011a6b0a3f747970652e676f6f676c65617069732e636f6d2f6b696170692e63"
    "6f6d6d6f6e2e636f6d6d616e64732e5361766564446f63756d656e74526573706f6e736512280a19"
    "0803220b612e6b696361645f7063622a080a016112032f622f120b286b696361645f70636229"
)
BUSY = bytes.fromhex("0a030a017412110807120d4b694361642069732062757379")
REQUESTS = {
    "GetItems": "0a0912074175746f50434212560a32747970652e676f6f676c65617069732e636f6d2f"
    "6b696170692e636f6d6d6f6e2e636f6d6d616e64732e4765744974656d7312200a1b0a190803220b"
    "612e6b696361645f7063622a080a016112032f622f120111",
    "SaveDocumentToString": "0a0912074175746f504342125d0a3e747970652e676f6f676c65617069"
    "732e636f6d2f6b696170692e636f6d6d6f6e2e636f6d6d616e64732e53617665446f63756d656e74"
    "546f537472696e67121b0a190803220b612e6b696361645f7063622a080a016112032f622f",
    "RevertDocument": "0a0912074175746f50434212570a38747970652e676f6f676c65617069732e63"
    "6f6d2f6b696170692e636f6d6d6f6e2e636f6d6d616e64732e526576657274446f63756d656e7412"
    "1b0a190803220b612e6b696361645f7063622a080a016112032f622f",
}


class RecordedLink:
    """Answers every request with the same bytes and keeps the requests."""

    def __init__(self, answer: bytes) -> None:
        """Answer with ``answer``."""
        self.answer, self.requests = answer, []

    def __call__(self, request: bytes) -> bytes:
        """Keep the request and return the answer."""
        self.requests.append(request)
        return self.answer


class PretendKiCad:
    """Serves one open board on a Unix socket as KiCad does, in small pieces."""

    TOKEN = b"this KiCad"

    def __init__(self, socket_path: Path, board: Path) -> None:
        """Listen at a path and report a board file as open."""
        socket_path.parent.mkdir(exist_ok=True)
        self.board = board
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(socket_path))
        self.listener.listen()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        """Greet each client and answer its requests until it leaves."""
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:
                return
            with client, client.makefile("rb") as stream:
                stream.read(8)
                client.sendall(b"\0SP\0\0\x31\0\0")
                while header := stream.read(9):
                    message = stream.read(struct.unpack(">BQ", header)[1])
                    answer = message[:4] + self._answer(message[4:])
                    data = struct.pack(">BQ", 1, len(answer)) + answer
                    for start in range(0, len(data), 7000):
                        client.sendall(data[start : start + 7000])

    def _answer(self, request: bytes) -> bytes:
        """The answer to one request: the open board, or its text."""
        pack = wire_format.pack
        request = wire_format.unpack(request)
        if wire_format.unpack(request[1][0]).get(1, [self.TOKEN]) != [self.TOKEN]:
            return pack((2, pack((1, 6), (2, "the token did not match"))))
        message = wire_format.unpack(request[2][0])
        project = pack((1, "p"), (2, f"{self.board.parent}/"))
        document = pack((1, 3), (4, self.board.name), (5, project))
        content = pack((1, document))
        if message[1][0].endswith(b".SaveDocumentToString"):
            content += pack((2, self.board.read_bytes()))
        return pack((2, pack((1, 1))), (3, pack((1, "any"), (2, content))))


class KiCadMessageTests(unittest.TestCase):
    """Checks the messages of an open board byte for byte."""

    def test_requests_are_the_ones_of_kicads_own_library(self):
        link = RecordedLink(SAVED)
        board = OpenBoard(KiCadApi(link), DOCUMENT)
        board.verify_idle()
        self.assertEqual(board.text(), "(kicad_pcb)")
        board.reload()
        self.assertEqual(
            [request.hex() for request in link.requests], list(REQUESTS.values())
        )

    def test_the_file_is_the_project_folder_with_the_board_name(self):
        self.assertEqual(
            OpenBoard(KiCadApi(RecordedLink(SAVED)), DOCUMENT).path,
            Path("/b/a.kicad_pcb"),
        )

    def test_a_busy_kicad_is_told_from_one_that_refuses(self):
        with self.assertRaisesRegex(EditorBusy, "^KiCad is busy$"):
            OpenBoard(KiCadApi(RecordedLink(BUSY)), DOCUMENT).verify_idle()
        refused = BUSY.replace(b"\x08\x07", b"\x08\x03")
        with self.assertRaises(EditorError) as caught:
            OpenBoard(KiCadApi(RecordedLink(refused)), DOCUMENT).verify_idle()
        self.assertNotIsInstance(caught.exception, EditorBusy)

    def test_negative_and_large_numbers_survive_the_wire(self):
        packed = wire_format.pack((1, -120123456), (2, 1 << 40), (3, "µm"))
        fields = wire_format.unpack(packed)
        self.assertEqual(fields[1], [(1 << 64) - 120123456])
        self.assertEqual((fields[2], fields[3]), ([1 << 40], ["µm".encode()]))

    @unittest.skipIf(os.name == "nt", "Windows has no Unix sockets")
    def test_a_linked_temporary_folder_does_not_show_a_kicad_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            link = Path(folder) / "link"
            link.symlink_to("/tmp", target_is_directory=True)
            with (
                patch.dict(os.environ, {CACHE_ENV: str(link)}),
                patch.object(Path, "glob", lambda at, _: [at / "api.sock"]),
            ):
                self.assertEqual(len(list(OpenBoards()._addresses())), 1)

    def test_a_message_that_breaks_off_is_refused(self):
        for end in (1, len(SAVED) - 1):
            with self.subTest(end=end), self.assertRaises(ValueError):
                wire_format.unpack(SAVED[:end])


@unittest.skipIf(os.name == "nt", "Windows has no Unix sockets")
class KiCadSearchTests(unittest.TestCase):
    """Checks how open boards are found, with stand-ins for running KiCads."""

    def setUp(self):
        """Give each test its own temporary folder as the place of the sockets."""
        folder = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.board = self.folder / "a.kicad_pcb"
        self.board.write_text("(kicad_pcb " + "x" * 3_000_000 + ")", encoding="utf-8")
        self.boards = OpenBoards()
        search = patch.object(
            OpenBoards,
            "_addresses",
            lambda _: map(str, sorted(self.folder.glob("kicad/api*.sock"))),
        )
        search.start()
        self.addCleanup(search.stop)

    def kicad(self, name: str, board: Path) -> None:
        """Start a stand-in that has ``board`` open."""
        pretend = PretendKiCad(self.folder / "kicad" / name, board)
        self.addCleanup(pretend.listener.close)

    def test_the_open_board_is_found_by_its_file_and_read_whole(self):
        other = self.folder / "b.kicad_pcb"
        other.write_text("(kicad_pcb)", encoding="utf-8")
        link = self.folder / "linked.kicad_pcb"
        link.symlink_to(self.board)
        self.kicad("api.sock", other)
        self.kicad("api-12.sock", self.board)
        (found,) = self.boards(link)
        self.assertEqual(found.text(), self.board.read_text(encoding="utf-8"))

    def test_the_button_opens_the_board_of_its_own_kicad(self):
        self.kicad("api.sock", self.board)
        address = f"ipc://{self.folder / 'kicad' / 'api.sock'}"
        ours = {"KICAD_API_SOCKET": address, "KICAD_API_TOKEN": "this KiCad"}
        with patch.dict(os.environ, ours):
            self.assertEqual(self.boards.beside_button(), self.board)
            with patch.dict(os.environ, {"KICAD_API_TOKEN": "another KiCad"}):
                with self.assertRaisesRegex(EditorError, "started first answers"):
                    self.boards.beside_button()
            self.board.unlink()
            with self.assertRaisesRegex(EditorError, "^Save the board in KiCad first"):
                self.boards.beside_button()

    def test_a_socket_without_a_kicad_is_passed_over(self):
        socket_file = self.folder / "kicad" / "api.sock"
        socket_file.parent.mkdir()
        left = socket.socket(socket.AF_UNIX)
        left.bind(str(socket_file))
        left.close()
        self.assertEqual(self.boards(self.board), [])

    def test_a_kicad_that_stands_still_is_given_up(self):
        silent = socket.socket(socket.AF_UNIX)
        self.addCleanup(silent.close)
        path = self.folder / "silent.sock"
        silent.bind(str(path))
        silent.listen()
        with self.assertRaises(OSError):
            IpcLink(str(path), 0.2)(b"")
