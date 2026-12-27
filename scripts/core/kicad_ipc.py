"""kicad_ipc.py: exchange messages with a running KiCad through its API socket.

KiCad 10 answers protobuf messages over the request protocol of the nng library, on
a Unix socket or a Windows named pipe. The few messages AutoPCB sends need only the
standard library, so they also work in KiCad's own Python.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import os
import socket
import struct


class WireFormat:
    """Packs and unpacks the numbered fields of a protobuf message."""

    @staticmethod
    def _number(value: int) -> bytes:
        """A whole number of up to 64 bits, seven bits to a byte."""
        value &= (1 << 64) - 1
        packed = bytearray()
        while value > 127:
            packed.append(value & 127 | 128)
            value >>= 7
        packed.append(value)
        return bytes(packed)

    def pack(self, *fields: tuple[int, int | str | bytes]) -> bytes:
        """Pack fields in the given order.

        Inputs:
            fields: Pairs of a field number and a whole number, a text, or the bytes of
                a nested message.
        """
        packed = b""
        for number, value in fields:
            if isinstance(value, int):
                packed += self._number(number << 3) + self._number(value)
                continue
            content = value.encode() if isinstance(value, str) else value
            packed += self._number(number << 3 | 2) + self._number(len(content))
            packed += content
        return packed

    def unpack(self, message: bytes) -> dict[int, list[int | bytes]]:
        """Unpack a message into the values of each field number, in order.

        Outputs:
            Whole numbers and the bytes of texts, nested messages and fixed-size
            values. Raises ValueError for a message that breaks off.
        """
        fields: dict[int, list[int | bytes]] = {}
        position = 0

        def number() -> int:
            """The whole number at the current position, which moves behind it."""
            nonlocal position
            value = shift = 0
            while True:
                if position >= len(message):
                    raise ValueError("A message from KiCad breaks off")
                byte = message[position]
                position += 1
                value |= (byte & 127) << shift
                shift += 7
                if byte < 128:
                    return value

        while position < len(message):
            key = number()
            kind = key & 7
            if kind == 0:
                value: int | bytes = number()
            else:
                size = {1: 8, 5: 4}.get(kind) or number()
                value = message[position : position + size]
                position += size
                if position > len(message):
                    raise ValueError("A message from KiCad breaks off")
            fields.setdefault(key >> 3, []).append(value)
        return fields


class SocketStream:
    """The byte stream of a Unix socket."""

    def __init__(self, address: str, timeout_s: float) -> None:
        """Connect, and give up a read or write that stands still for ``timeout_s``."""
        self._socket = socket.socket(socket.AF_UNIX)
        self._socket.settimeout(timeout_s)
        try:
            self._socket.connect(address)
        except OSError:
            self._socket.close()
            raise

    def write(self, data: bytes) -> None:
        """Send all of the data."""
        self._socket.sendall(data)

    def read(self, size: int) -> bytes:
        """The next bytes, at most ``size``; none once KiCad has closed the stream."""
        return self._socket.recv(size)

    def close(self) -> None:
        """Close the connection."""
        self._socket.close()


class PipeStream:
    """The byte stream of a Windows named pipe."""

    def __init__(self, address: str, timeout_s: float) -> None:
        """Connect, and give up a read or write that stands still for ``timeout_s``."""
        import _winapi

        self._windows = _winapi
        self._timeout_ms = int(timeout_s * 1000)
        name = "\\\\.\\pipe\\" + address
        _winapi.WaitNamedPipe(name, self._timeout_ms)
        self._pipe = _winapi.CreateFile(
            name,
            _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
            0,
            _winapi.NULL,
            _winapi.OPEN_EXISTING,
            _winapi.FILE_FLAG_OVERLAPPED,
            _winapi.NULL,
        )

    def _finished(self, operation) -> int:
        """Wait for a read or write and return its number of bytes."""
        waited = self._windows.WaitForMultipleObjects(
            [operation.event], False, self._timeout_ms
        )
        if waited == self._windows.WAIT_TIMEOUT:
            operation.cancel()
            raise TimeoutError("KiCad does not answer")
        return operation.GetOverlappedResult(True)[0]

    def write(self, data: bytes) -> None:
        """Send all of the data."""
        while data:
            operation, _ = self._windows.WriteFile(self._pipe, data, overlapped=True)
            data = data[self._finished(operation) :]

    def read(self, size: int) -> bytes:
        """The next bytes, at most ``size``; none once KiCad has closed the stream."""
        try:
            operation, _ = self._windows.ReadFile(self._pipe, size, overlapped=True)
            count = self._finished(operation)
        except BrokenPipeError:
            return b""
        return bytes(operation.getbuffer())[:count]

    def close(self) -> None:
        """Close the connection."""
        self._windows.CloseHandle(self._pipe)


class IpcLink:
    """Sends requests to one KiCad, each over a connection of its own."""

    REQUESTER, ANSWERER = b"\0SP\0\0\x30\0\0", b"\0SP\0\0\x31\0\0"
    REQUEST_ID = struct.pack(">I", 1 << 31 | 1)
    CHUNK_BYTES = 1 << 20

    def __init__(self, address: str, timeout_s: float) -> None:
        """Name the socket or pipe of a running KiCad.

        Inputs:
            address: The path in KiCad's address, without ``ipc://``.
            timeout_s: Seconds a request may stand still.
        """
        self._address, self._timeout_s = address, timeout_s

    def _read(self, stream: SocketStream | PipeStream, size: int) -> bytes:
        """Exactly ``size`` bytes. Raises ConnectionError when the stream ends first."""
        data = bytearray()
        while len(data) < size:
            part = stream.read(min(self.CHUNK_BYTES, size - len(data)))
            if not part:
                raise ConnectionError("KiCad closed the connection")
            data += part
        return bytes(data)

    def __call__(self, request: bytes) -> bytes:
        """Send a request once and wait for its answer.

        Outputs:
            Raises OSError when nothing answers at the address, when KiCad stands still
            and when it closes the connection or does not speak the protocol.
        """
        connect = PipeStream if os.name == "nt" else SocketStream
        stream = connect(self._address, self._timeout_s)
        try:
            stream.write(self.REQUESTER)
            if self._read(stream, len(self.ANSWERER)) != self.ANSWERER:
                raise ConnectionError(f"No KiCad answers at {self._address}")
            message = self.REQUEST_ID + request
            stream.write(struct.pack(">BQ", 1, len(message)) + message)
            _, size = struct.unpack(">BQ", self._read(stream, 9))
            return self._read(stream, size)[len(self.REQUEST_ID) :]
        finally:
            stream.close()


wire_format = WireFormat()
