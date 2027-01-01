import socket
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import URLError

from n_proxy.core.helper import happy_eyeballs_connection_helper
from n_proxy.core.helper.happy_eyeballs_connection_helper import (
    createHappyEyeballsConnection,
    interleaveAddressFamilyList,
    openHappyEyeballsUrl,
)
from test.local_server_helper import answerWithOk, runLocalServer


def buildAddressInfo(familyInt: int, hostStr: str) -> tuple:
    return (familyInt, socket.SOCK_STREAM, 6, "", (hostStr, 443))


IPV6_A = buildAddressInfo(socket.AF_INET6, "2001:db8::a")
IPV6_B = buildAddressInfo(socket.AF_INET6, "2001:db8::b")
IPV4_A = buildAddressInfo(socket.AF_INET, "192.0.2.1")
IPV4_B = buildAddressInfo(socket.AF_INET, "192.0.2.2")


class FakeSocketFactory:
    """Each address connects, fails, crashes, or times out, as scripted."""

    def __init__(self, behaviorByHostDict: dict[str, tuple[str, float]]) -> None:
        self.behaviorByHostDict = behaviorByHostDict
        self.socketList: list[FakeSocket] = []

    def __call__(self, familyInt: int, typeInt: int, protocolInt: int) -> "FakeSocket":
        fakeSocket = FakeSocket(self.behaviorByHostDict, familyInt)
        self.socketList.append(fakeSocket)
        return fakeSocket

    def getSocketFor(self, hostStr: str) -> "FakeSocket":
        return next(item for item in self.socketList if item.hostStr == hostStr)


class FakeSocket:
    def __init__(
        self,
        behaviorByHostDict: dict[str, tuple[str, float]],
        familyInt: int,
    ) -> None:
        self.behaviorByHostDict = behaviorByHostDict
        self.family = familyInt
        self.hostStr = ""
        self.threadNameStr = ""
        self.timeout: float | None = None
        self.closedEvent = threading.Event()

    def settimeout(self, timeout: float) -> None:
        self.timeout = timeout

    def connect(self, socketAddress: tuple[str, int]) -> None:
        self.hostStr = socketAddress[0]
        self.threadNameStr = threading.current_thread().name
        behaviorStr, delaySecondFloat = self.behaviorByHostDict[self.hostStr]
        time.sleep(delaySecondFloat)
        if behaviorStr == "fail":
            raise OSError(51, "Network is unreachable")
        if behaviorStr == "timeout":
            raise TimeoutError("timed out")
        if behaviorStr == "hang":
            # Like a real socket: give up when the timeout it was given ends.
            time.sleep(self.timeout)
            raise TimeoutError("timed out")
        if behaviorStr == "crash":
            raise OverflowError("port must be 0-65535")

    def close(self) -> None:
        self.closedEvent.set()


def connect(
    addressInfoList: list[tuple],
    behaviorByHostDict: dict[str, tuple[str, float]],
    attemptDelaySecondFloat: float = 0.1,
    winningFamilyByHostDict: dict[str, int] | None = None,
):
    socketFactory = FakeSocketFactory(behaviorByHostDict)
    startFloat = time.monotonic()
    connectedSocket = createHappyEyeballsConnection(
        ("example.test", 443),
        5,
        attemptDelaySecondFloat=attemptDelaySecondFloat,
        addressInfoResolver=lambda *args: addressInfoList,
        socketFactory=socketFactory,
        winningFamilyByHostDict=winningFamilyByHostDict,
    )
    return connectedSocket, time.monotonic() - startFloat, socketFactory


class HappyEyeballsConnectionHelperTest(unittest.TestCase):
    def testInterleaveAlternatesFamiliesFromTheResolversFirst(self) -> None:
        self.assertEqual(
            interleaveAddressFamilyList([IPV6_A, IPV6_B, IPV4_A, IPV4_B]),
            [IPV6_A, IPV4_A, IPV6_B, IPV4_B],
        )
        self.assertEqual(
            interleaveAddressFamilyList([IPV4_A, IPV4_B, IPV6_A]),
            [IPV4_A, IPV6_A, IPV4_B],
        )
        self.assertEqual(interleaveAddressFamilyList([]), [])

    def testInterleaveStartsWithThePreferredFamilyWhenTheHostHasIt(self) -> None:
        self.assertEqual(
            interleaveAddressFamilyList(
                [IPV6_A, IPV6_B, IPV4_A, IPV4_B],
                socket.AF_INET,
            ),
            [IPV4_A, IPV6_A, IPV4_B, IPV6_B],
        )
        self.assertEqual(
            interleaveAddressFamilyList([IPV6_A], socket.AF_INET),
            [IPV6_A],
        )

    def testHangingAddressDoesNotDelayTheNextOne(self) -> None:
        connectedSocket, elapsedFloat, socketFactory = connect(
            [IPV6_A, IPV4_A],
            {"2001:db8::a": ("timeout", 0.6), "192.0.2.1": ("ok", 0)},
            attemptDelaySecondFloat=0.05,
        )

        self.assertEqual(connectedSocket.hostStr, "192.0.2.1")
        self.assertEqual(connectedSocket.timeout, 5)
        self.assertLess(elapsedFloat, 0.5)
        self.assertTrue(socketFactory.getSocketFor("2001:db8::a").closedEvent.wait(2))
        self.assertFalse(connectedSocket.closedEvent.is_set())

    def testFailedAddressStartsTheNextOneWithoutWaiting(self) -> None:
        connectedSocket, elapsedFloat, _ = connect(
            [IPV6_A, IPV4_A],
            {"2001:db8::a": ("fail", 0), "192.0.2.1": ("ok", 0)},
            attemptDelaySecondFloat=5,
        )

        self.assertEqual(connectedSocket.hostStr, "192.0.2.1")
        self.assertLess(elapsedFloat, 1)

    def testNextConnectionStartsWithTheFamilyThatWon(self) -> None:
        winningFamilyByHostDict: dict[str, int] = {}
        behaviorByHostDict = {"2001:db8::a": ("timeout", 1.0), "192.0.2.1": ("ok", 0)}
        connect([IPV6_A, IPV4_A], behaviorByHostDict, 0.02, winningFamilyByHostDict)
        self.assertEqual(winningFamilyByHostDict, {"example.test": socket.AF_INET})

        # With a 5 second delay, only skipping the dead family makes this one quick.
        connectedSocket, elapsedFloat, socketFactory = connect(
            [IPV6_A, IPV4_A],
            behaviorByHostDict,
            5,
            winningFamilyByHostDict,
        )

        self.assertEqual(connectedSocket.hostStr, "192.0.2.1")
        self.assertLess(elapsedFloat, 1)
        self.assertEqual(len(socketFactory.socketList), 1)

    def testRecordedFamilyIsReplacedWhenItStopsWorking(self) -> None:
        winningFamilyByHostDict = {"example.test": socket.AF_INET}

        connectedSocket, _, _ = connect(
            [IPV6_A, IPV4_A],
            {"2001:db8::a": ("ok", 0), "192.0.2.1": ("fail", 0)},
            winningFamilyByHostDict=winningFamilyByHostDict,
        )

        self.assertEqual(connectedSocket.hostStr, "2001:db8::a")
        self.assertEqual(winningFamilyByHostDict, {"example.test": socket.AF_INET6})

    def testLateSuccessAfterAWinnerIsClosed(self) -> None:
        connectedSocket, _, socketFactory = connect(
            [IPV6_A, IPV4_A],
            {"2001:db8::a": ("ok", 0.2), "192.0.2.1": ("ok", 0)},
            attemptDelaySecondFloat=0.02,
        )

        self.assertEqual(connectedSocket.hostStr, "192.0.2.1")
        self.assertTrue(socketFactory.getSocketFor("2001:db8::a").closedEvent.wait(2))

    def testSingleAddressConnectsInTheCallingThread(self) -> None:
        connectedSocket, _, _ = connect([IPV4_A], {"192.0.2.1": ("ok", 0)})

        self.assertEqual(connectedSocket.timeout, 5)
        self.assertEqual(connectedSocket.threadNameStr, threading.current_thread().name)

    def testFailuresRaiseAnOsErrorAndCloseTheSocket(self) -> None:
        for addressInfoList in ([IPV4_A], [IPV6_A, IPV4_A]):
            with self.subTest(addressCountInt=len(addressInfoList)):
                socketFactory = FakeSocketFactory(
                    {"2001:db8::a": ("timeout", 0), "192.0.2.1": ("fail", 0)},
                )
                with self.assertRaises(OSError):
                    createHappyEyeballsConnection(
                        ("example.test", 443),
                        5,
                        addressInfoResolver=lambda *args: addressInfoList,
                        socketFactory=socketFactory,
                    )
                self.assertEqual(len(socketFactory.socketList), len(addressInfoList))
                for fakeSocket in socketFactory.socketList:
                    self.assertTrue(fakeSocket.closedEvent.is_set())

    def testUnexpectedErrorStartsTheNextAddressWithoutWaiting(self) -> None:
        connectedSocket, elapsedFloat, socketFactory = connect(
            [IPV6_A, IPV4_A],
            {"2001:db8::a": ("crash", 0), "192.0.2.1": ("ok", 0)},
            attemptDelaySecondFloat=5,
        )

        self.assertEqual(connectedSocket.hostStr, "192.0.2.1")
        self.assertLess(elapsedFloat, 1)
        self.assertTrue(socketFactory.getSocketFor("2001:db8::a").closedEvent.is_set())

    def testUnexpectedErrorsFromEveryAddressReachTheCaller(self) -> None:
        errorList: list[Exception] = []

        def connectAndKeepError() -> None:
            try:
                connect(
                    [IPV6_A, IPV4_A],
                    {"2001:db8::a": ("crash", 0), "192.0.2.1": ("crash", 0)},
                )
            except OverflowError as error:
                errorList.append(error)

        # In a thread, so a race that never ends fails the test instead of hanging it.
        callerThread = threading.Thread(target=connectAndKeepError, daemon=True)
        callerThread.start()
        callerThread.join(5)

        self.assertEqual(len(errorList), 1)

    def testNoAddressRaisesAnOsError(self) -> None:
        with self.assertRaises(OSError):
            connect([], {})

    def testTimeoutBoundsTheWholeRaceNotEachAddress(self) -> None:
        addressInfoList = [
            buildAddressInfo(socket.AF_INET, f"192.0.2.{indexInt}")
            for indexInt in range(1, 11)
        ]
        socketFactory = FakeSocketFactory(
            {addressInfo[4][0]: ("hang", 0) for addressInfo in addressInfoList},
        )

        startFloat = time.monotonic()
        with self.assertRaises(TimeoutError):
            createHappyEyeballsConnection(
                ("example.test", 443),
                0.2,
                attemptDelaySecondFloat=0.05,
                addressInfoResolver=lambda *args: addressInfoList,
                socketFactory=socketFactory,
            )
        elapsedFloat = time.monotonic() - startFloat

        # Ten attempts of 0.2 seconds each, started 0.05 apart, would take 0.65.
        self.assertLess(elapsedFloat, 0.5)
        timeoutList = [fakeSocket.timeout for fakeSocket in socketFactory.socketList]
        self.assertLessEqual(len(timeoutList), 4)
        self.assertEqual(timeoutList[0], 0.2)
        for indexInt, timeoutFloat in enumerate(timeoutList):
            self.assertGreater(timeoutFloat, 0)
            self.assertLessEqual(timeoutFloat, 0.2 - indexInt * 0.05)

    def testNoTimeoutLeavesEveryAttemptUnlimited(self) -> None:
        socketFactory = FakeSocketFactory(
            {"2001:db8::a": ("fail", 0), "192.0.2.1": ("ok", 0)},
        )

        connectedSocket = createHappyEyeballsConnection(
            ("example.test", 443),
            None,
            addressInfoResolver=lambda *args: [IPV6_A, IPV4_A],
            socketFactory=socketFactory,
        )

        self.assertEqual(connectedSocket.hostStr, "192.0.2.1")
        self.assertEqual(
            [fakeSocket.timeout for fakeSocket in socketFactory.socketList],
            [None, None],
        )

    def testUrlsAreOpenedWithRacingConnections(self) -> None:
        with (
            runLocalServer(answerWithOk) as portInt,
            patch.dict("os.environ", {"no_proxy": "127.0.0.1"}),
            patch.object(
                happy_eyeballs_connection_helper,
                "_createRememberedConnection",
                wraps=happy_eyeballs_connection_helper._createRememberedConnection,
            ) as connectMock,
        ):
            with openHappyEyeballsUrl(f"http://127.0.0.1:{portInt}/", timeout=5) as response:
                self.assertEqual(response.read(), b"ok")

        connectMock.assert_called_once()
        self.assertEqual(connectMock.call_args.args[:2], (("127.0.0.1", portInt), 5))

    def testHttpsUrlsAreOpenedWithRacingConnections(self) -> None:
        with (
            patch.dict("os.environ", {"no_proxy": "example.test"}),
            patch.object(
                happy_eyeballs_connection_helper,
                "_createRememberedConnection",
                side_effect=ConnectionRefusedError,
            ) as connectMock,
            self.assertRaises(URLError),
        ):
            openHappyEyeballsUrl("https://example.test/", timeout=5)

        connectMock.assert_called_once_with(("example.test", 443), 5, None)


if __name__ == "__main__":
    unittest.main()
