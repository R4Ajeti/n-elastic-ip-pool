"""Open TCP connections and URLs by racing a host's addresses (RFC 8305).

``socket.create_connection``, which ``urllib`` uses, tries a host's addresses one
at a time and waits the whole timeout on each. On a network with broken IPv6,
every request then stalls on the IPv6 addresses before IPv4 is tried. Here the
next address starts after a short delay, or at once when the earlier attempts
have all failed; the first connection to succeed wins and the others are closed.
The timeout limits the whole race, however many addresses the host has.
URLs opened here also start with the address family that last won for the host, so
only the first connection of a process waits for a dead family.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, MutableMapping, Sequence
from functools import cache, partial
from http.client import HTTPConnection, HTTPSConnection
from typing import Any
from urllib.request import (
    HTTPHandler,
    HTTPSHandler,
    OpenerDirector,
    Request,
    build_opener,
)

from n_proxy.core.constant.elastic_ip_pool_constant import (
    HAPPY_EYEBALLS_ATTEMPT_DELAY_SECOND_FLOAT,
)

AddressInfo = tuple[Any, ...]


def interleaveAddressFamilyList(
    addressInfoList: Sequence[AddressInfo],
    preferredFamilyInt: int | None = None,
) -> list[AddressInfo]:
    """Alternate address families, starting with the preferred or the resolver's first."""
    if not addressInfoList:
        return []

    familyList = [addressInfo[0] for addressInfo in addressInfoList]
    firstFamilyInt = (
        preferredFamilyInt if preferredFamilyInt in familyList else familyList[0]
    )
    preferredList = [info for info in addressInfoList if info[0] == firstFamilyInt]
    otherList = [info for info in addressInfoList if info[0] != firstFamilyInt]
    interleavedList: list[AddressInfo] = []
    for indexInt in range(max(len(preferredList), len(otherList))):
        interleavedList.extend(preferredList[indexInt : indexInt + 1])
        interleavedList.extend(otherList[indexInt : indexInt + 1])

    return interleavedList


def connectAddress(
    addressInfo: AddressInfo,
    timeout: float | None,
    sourceAddress: tuple[str, int] | None,
    socketFactory: Callable[..., socket.socket],
) -> socket.socket:
    """Connect to one resolved address, closing the socket if that fails."""
    familyInt, typeInt, protocolInt, _, socketAddress = addressInfo
    newSocket = socketFactory(familyInt, typeInt, protocolInt)
    try:
        newSocket.settimeout(timeout)
        if sourceAddress:
            newSocket.bind(sourceAddress)
        newSocket.connect(socketAddress)
    except BaseException:
        newSocket.close()
        raise

    return newSocket


class _ConnectionRace:
    """Shared state of one race: the first connected socket, or every error."""

    def __init__(self) -> None:
        self.condition = threading.Condition()
        self.winnerSocket: socket.socket | None = None
        self.errorList: list[Exception] = []
        self.startedCountInt = 0
        self.finishedCountInt = 0
        self.abandonedBool = False

    def start(self, connect: Callable[[], socket.socket]) -> None:
        with self.condition:
            self.startedCountInt += 1
        threading.Thread(
            target=self.attempt,
            args=(connect,),
            name="happy-eyeballs-connect",
            daemon=True,
        ).start()

    def attempt(self, connect: Callable[[], socket.socket]) -> None:
        try:
            connectedSocket = connect()
        # Any error ends the attempt; a missed one would leave the caller waiting.
        except Exception as error:
            with self.condition:
                self.errorList.append(error)
                self.finishedCountInt += 1
                self.condition.notify_all()
            return

        with self.condition:
            self.finishedCountInt += 1
            wonBool = self.winnerSocket is None and not self.abandonedBool
            if wonBool:
                self.winnerSocket = connectedSocket
            self.condition.notify_all()
        if not wonBool:
            connectedSocket.close()

    def isSettled(self) -> bool:
        return (
            self.winnerSocket is not None
            or self.finishedCountInt >= self.startedCountInt
        )

    def waitBeforeNextAttempt(self, delaySecondFloat: float) -> bool:
        """Wait the delay, or less if every started attempt failed. True once one won."""
        with self.condition:
            self.condition.wait_for(self.isSettled, timeout=delaySecondFloat)
            return self.winnerSocket is not None

    def waitForResult(self) -> socket.socket:
        with self.condition:
            self.condition.wait_for(self.isSettled)
            if self.winnerSocket is None:
                raise self.errorList[0]
            return self.winnerSocket

    def abandon(self) -> None:
        with self.condition:
            self.abandonedBool = True
            winnerSocket, self.winnerSocket = self.winnerSocket, None
        if winnerSocket is not None:
            winnerSocket.close()


def createHappyEyeballsConnection(
    address: tuple[str, int],
    timeout: float | None,
    source_address: tuple[str, int] | None = None,
    *,
    attemptDelaySecondFloat: float = HAPPY_EYEBALLS_ATTEMPT_DELAY_SECOND_FLOAT,
    addressInfoResolver: Callable[..., Sequence[AddressInfo]] = socket.getaddrinfo,
    socketFactory: Callable[..., socket.socket] = socket.socket,
    winningFamilyByHostDict: MutableMapping[str, int] | None = None,
) -> socket.socket:
    """Connect like ``socket.create_connection``, but race the host's addresses.

    ``timeout`` bounds the whole race: an address that starts later gets only the
    time that is left, and none starts once it is spent. It stays set on the returned
    socket; ``None`` waits without a limit. Raises the first error when all attempts fail.
    With ``winningFamilyByHostDict``, the race starts with the family recorded for
    the host and records the one that wins. A host with a single address, such as a
    literal IP, is connected without any extra thread.
    """
    hostStr, portInt = address
    if winningFamilyByHostDict is None:
        winningFamilyByHostDict = {}
    addressInfoList = interleaveAddressFamilyList(
        addressInfoResolver(hostStr, portInt, 0, socket.SOCK_STREAM),
        winningFamilyByHostDict.get(hostStr),
    )
    if not addressInfoList:
        raise OSError(f"getaddrinfo returned no addresses for {hostStr}")

    if len(addressInfoList) == 1:
        return connectAddress(
            addressInfoList[0], timeout, source_address, socketFactory,
        )

    deadlineFloat = None if timeout is None else time.monotonic() + timeout
    race = _ConnectionRace()
    deliveredBool = False
    try:
        for indexInt, addressInfo in enumerate(addressInfoList):
            attemptTimeout = timeout
            if indexInt:
                if race.waitBeforeNextAttempt(attemptDelaySecondFloat):
                    break
                if deadlineFloat is not None:
                    attemptTimeout = deadlineFloat - time.monotonic()
                    if attemptTimeout <= 0:
                        break
            race.start(
                partial(
                    connectAddress,
                    addressInfo,
                    attemptTimeout,
                    source_address,
                    socketFactory,
                ),
            )
        connectedSocket = race.waitForResult()
        # A later address connected with less; the caller gets the timeout it asked for.
        connectedSocket.settimeout(timeout)
        winningFamilyByHostDict[hostStr] = connectedSocket.family
        deliveredBool = True
        return connectedSocket
    finally:
        if not deliveredBool:
            race.abandon()


# RFC 8305 section 4: prefer addresses that were used before. Shared by the process.
_winningFamilyByHostDict: dict[str, int] = {}
_createRememberedConnection = partial(
    createHappyEyeballsConnection,
    winningFamilyByHostDict=_winningFamilyByHostDict,
)


class _HappyEyeballsHTTPConnection(HTTPConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _createRememberedConnection


class _HappyEyeballsHTTPSConnection(HTTPSConnection):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._create_connection = _createRememberedConnection


class _HappyEyeballsHTTPHandler(HTTPHandler):
    def http_open(self, req: Request) -> Any:
        return self.do_open(_HappyEyeballsHTTPConnection, req)


class _HappyEyeballsHTTPSHandler(HTTPSHandler):
    def do_open(self, http_class: Any, req: Request, **http_conn_args: Any) -> Any:
        # ``https_open`` calls this with the handler's TLS context.
        return super().do_open(_HappyEyeballsHTTPSConnection, req, **http_conn_args)


@cache
def buildHappyEyeballsUrlOpener() -> OpenerDirector:
    """A ``urllib`` opener like ``urlopen``'s default, with racing HTTP(S) connections."""
    return build_opener(_HappyEyeballsHTTPHandler(), _HappyEyeballsHTTPSHandler())


def openHappyEyeballsUrl(requestObject: Request | str, timeout: float) -> Any:
    """``urllib.request.urlopen`` with racing connections; returns the same response object."""
    return buildHappyEyeballsUrlOpener().open(requestObject, timeout=timeout)
