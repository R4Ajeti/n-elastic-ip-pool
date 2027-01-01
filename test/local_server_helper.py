import shutil
import socket
import ssl
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

OK_RESPONSE_BYTE = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
TUNNEL_READY_BYTE = b"HTTP/1.1 200 Connection established\r\n\r\n"


@contextmanager
def runLocalServer(handleConnection: Callable[[socket.socket], None]) -> Iterator[int]:
    """Handle each loopback connection in its own thread and yield the server's port."""
    listener = socket.create_server(("127.0.0.1", 0))

    def handle(connection: socket.socket) -> None:
        # A client that gives up closes its side, which ends the handler here.
        with connection, suppress(OSError):
            handleConnection(connection)

    def serve() -> None:
        with suppress(OSError):
            while True:
                connection, _ = listener.accept()
                threading.Thread(target=handle, args=(connection,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield listener.getsockname()[1]
    finally:
        with suppress(OSError):
            listener.shutdown(socket.SHUT_RDWR)
        listener.close()


def readHeadByte(connection: socket.socket) -> bytes:
    """Read one request head, without touching the bytes that follow it."""
    headByte = b""
    while not headByte.endswith(b"\r\n\r\n"):
        receivedByte = connection.recv(1)
        if not receivedByte:
            break
        headByte += receivedByte
    return headByte


def sendSlowly(connection: socket.socket, firstByte: bytes) -> None:
    """Send a valid start, then one more header byte at a time until the client leaves."""
    connection.sendall(firstByte)
    while True:
        time.sleep(0.02)
        connection.sendall(b"x")


def answerWithOk(connection: socket.socket) -> None:
    readHeadByte(connection)
    connection.sendall(OK_RESPONSE_BYTE)


def answerSlowly(connection: socket.socket) -> None:
    readHeadByte(connection)
    sendSlowly(connection, b"HTTP/1.1 200 OK\r\nX-Slow: ")


def tunnelToPort(targetPortInt: int) -> Callable[[socket.socket], None]:
    """Build a handler that acts as a CONNECT proxy for one loopback port."""

    def forward(sourceSocket: socket.socket, targetSocket: socket.socket) -> None:
        with suppress(OSError):
            while receivedByte := sourceSocket.recv(65536):
                targetSocket.sendall(receivedByte)
            targetSocket.shutdown(socket.SHUT_WR)

    def handle(connection: socket.socket) -> None:
        readHeadByte(connection)
        with socket.create_connection(("127.0.0.1", targetPortInt)) as targetSocket:
            connection.sendall(TUNNEL_READY_BYTE)
            uploadThread = threading.Thread(
                target=forward,
                args=(connection, targetSocket),
                daemon=True,
            )
            uploadThread.start()
            forward(targetSocket, connection)
            uploadThread.join()

    return handle


def buildTlsContextPair(directory: Path) -> tuple[ssl.SSLContext, ssl.SSLContext] | None:
    """Return server and client contexts for a new localhost certificate, if possible."""
    opensslPathStr = shutil.which("openssl")
    if not opensslPathStr:
        return None

    certificatePath = directory / "certificate.pem"
    keyPath = directory / "key.pem"
    resultProcess = subprocess.run(
        [
            opensslPathStr, "req", "-x509", "-nodes", "-days", "2",
            "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            "-keyout", str(keyPath), "-out", str(certificatePath),
        ],
        capture_output=True,
        check=False,
    )
    if resultProcess.returncode:
        return None

    serverContext = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    serverContext.load_cert_chain(certificatePath, keyPath)
    clientContext = ssl.create_default_context(cafile=str(certificatePath))
    return serverContext, clientContext
