"""``urllib`` handlers that limit a whole exchange, not each of its receives.

``urllib`` applies its timeout to every socket operation separately, so a server
that sends one byte at a time keeps a request open far beyond it. With these
handlers every operation gets only the time left until one deadline, which
redirects share. Resolving a host name is the exception: the operating system
offers no limit for it.
"""

from __future__ import annotations

import io
import socket
import ssl
import time
from functools import partial
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from typing import Any
from urllib.request import HTTPHandler, HTTPSHandler, Request

from n_proxy.core.helper.happy_eyeballs_connection_helper import (
    createHappyEyeballsConnection,
)


def getRemainingSecondFloat(deadlineFloat: float) -> float:
    """Return the time left until a ``time.monotonic()`` value, or raise ``TimeoutError``."""
    remainingSecondFloat = deadlineFloat - time.monotonic()
    if remainingSecondFloat <= 0:
        raise TimeoutError("timed out")

    return remainingSecondFloat


class _DeadlineSocketReader(io.RawIOBase):
    """Read a socket file, giving each receive only the time that is left."""

    def __init__(
        self,
        socketFile: io.RawIOBase,
        connectedSocket: socket.socket,
        deadlineFloat: float,
    ) -> None:
        super().__init__()
        self.socketFile = socketFile
        self.connectedSocket = connectedSocket
        self.deadlineFloat = deadlineFloat

    def readable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int | None:
        self.applyRemainingTime()
        receivedCountInt = self.socketFile.readinto(buffer)
        # A TLS handshake may come next, and it uses the timeout that is set here.
        self.applyRemainingTime()
        return receivedCountInt

    def applyRemainingTime(self) -> None:
        self.connectedSocket.settimeout(getRemainingSecondFloat(self.deadlineFloat))

    def close(self) -> None:
        if not self.closed:
            self.socketFile.close()
        super().close()


class _DeadlineHTTPResponse(HTTPResponse):
    def __init__(
        self,
        sock: socket.socket,
        *args: Any,
        deadlineFloat: float,
        **kwargs: Any,
    ) -> None:
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(
            _DeadlineSocketReader(self.fp.detach(), sock, deadlineFloat),
        )


class _DeadlineConnectionMixin:
    timeout: float | None
    response_class: Any

    def __init__(self, *args: Any, deadlineFloat: float, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.timeout = getRemainingSecondFloat(deadlineFloat)
        self.response_class = partial(
            _DeadlineHTTPResponse,
            deadlineFloat=deadlineFloat,
        )
        self._create_connection = createHappyEyeballsConnection


class _DeadlineHTTPConnection(_DeadlineConnectionMixin, HTTPConnection):
    pass


class _DeadlineHTTPSConnection(_DeadlineConnectionMixin, HTTPSConnection):
    pass


class DeadlineHTTPHandler(HTTPHandler):
    """Open ``http`` URLs that must finish by ``deadlineFloat`` (``time.monotonic()``)."""

    def __init__(self, deadlineFloat: float) -> None:
        super().__init__()
        self.deadlineFloat = deadlineFloat

    def http_open(self, req: Request) -> Any:
        return self.do_open(
            partial(_DeadlineHTTPConnection, deadlineFloat=self.deadlineFloat),
            req,
        )


class DeadlineHTTPSHandler(HTTPSHandler):
    """Open ``https`` URLs that must finish by ``deadlineFloat`` (``time.monotonic()``)."""

    def __init__(self, deadlineFloat: float, sslContext: ssl.SSLContext) -> None:
        super().__init__(context=sslContext)
        self.deadlineFloat = deadlineFloat
        self.sslContext = sslContext

    def https_open(self, req: Request) -> Any:
        return self.do_open(
            partial(_DeadlineHTTPSConnection, deadlineFloat=self.deadlineFloat),
            req,
            context=self.sslContext,
        )
