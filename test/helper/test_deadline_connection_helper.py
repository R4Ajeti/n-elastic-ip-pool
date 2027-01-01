import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

from n_proxy.core.helper.deadline_connection_helper import (
    DeadlineHTTPHandler,
    DeadlineHTTPSHandler,
    getRemainingSecondFloat,
)
from test.local_server_helper import (
    TUNNEL_READY_BYTE,
    answerSlowly,
    answerWithOk,
    buildTlsContextPair,
    readHeadByte,
    runLocalServer,
    sendSlowly,
    tunnelToPort,
)


def openWithDeadline(
    urlStr: str,
    limitSecondFloat: float,
    proxyPortInt: int | None = None,
    sslContext=None,
) -> bytes:
    """Read a URL whose single operations may take 5 seconds, but not the whole exchange."""
    deadlineFloat = time.monotonic() + limitSecondFloat
    proxyByTypeDict = (
        {"https": f"http://127.0.0.1:{proxyPortInt}"} if proxyPortInt else {}
    )
    opener = build_opener(
        ProxyHandler(proxyByTypeDict),
        DeadlineHTTPHandler(deadlineFloat),
        DeadlineHTTPSHandler(deadlineFloat, sslContext),
    )
    with opener.open(urlStr, timeout=5) as response:
        return response.read()


class DeadlineConnectionHelperTest(unittest.TestCase):
    def assertStopsAfter(
        self,
        limitSecondFloat: float,
        urlStr: str,
        proxyPortInt: int | None = None,
        toleranceSecondFloat: float = 1,
    ) -> None:
        startFloat = time.monotonic()
        with self.assertRaises((TimeoutError, URLError)) as errorContext:
            openWithDeadline(urlStr, limitSecondFloat, proxyPortInt)
        elapsedFloat = time.monotonic() - startFloat

        error = errorContext.exception
        self.assertIsInstance(getattr(error, "reason", error), TimeoutError)
        self.assertGreaterEqual(elapsedFloat, limitSecondFloat * 0.9)
        self.assertLess(elapsedFloat, limitSecondFloat + toleranceSecondFloat)

    def testRemainingTimeEndsWithATimeoutError(self) -> None:
        self.assertGreater(getRemainingSecondFloat(time.monotonic() + 5), 4)
        with self.assertRaises(TimeoutError):
            getRemainingSecondFloat(time.monotonic())

    def testAnswerWithinTheLimitIsReadInFull(self) -> None:
        with runLocalServer(answerWithOk) as portInt:
            self.assertEqual(openWithDeadline(f"http://127.0.0.1:{portInt}/", 5), b"ok")

    def testConnectingGetsOnlyTheTimeThatIsLeft(self) -> None:
        with patch(
            "n_proxy.core.helper.deadline_connection_helper.createHappyEyeballsConnection",
            side_effect=TimeoutError("timed out"),
        ) as connectMock:
            with self.assertRaises(URLError):
                openWithDeadline("http://target.example.test/", 0.5)
            self.assertLessEqual(connectMock.call_args.args[1], 0.5)

            connectMock.reset_mock()
            with self.assertRaises(TimeoutError):
                openWithDeadline("http://target.example.test/", 0)
            connectMock.assert_not_called()

    def testSilentServerStopsAtTheLimit(self) -> None:
        with runLocalServer(lambda connection: time.sleep(2)) as portInt:
            self.assertStopsAfter(0.2, f"http://127.0.0.1:{portInt}/")

    def testSlowHeaderBytesStopAtTheLimit(self) -> None:
        with runLocalServer(answerSlowly) as portInt:
            self.assertStopsAfter(0.2, f"http://127.0.0.1:{portInt}/")

    def testSlowBodyBytesStopAtTheLimit(self) -> None:
        def answerWithSlowBody(connection) -> None:
            readHeadByte(connection)
            sendSlowly(connection, b"HTTP/1.1 200 OK\r\n\r\n")

        with runLocalServer(answerWithSlowBody) as portInt:
            self.assertStopsAfter(0.2, f"http://127.0.0.1:{portInt}/")

    def testRedirectsShareTheLimit(self) -> None:
        def redirectLater(connection) -> None:
            pathByte = readHeadByte(connection).split()[1]
            time.sleep(0.12)
            connection.sendall(
                b"HTTP/1.1 302 Found\r\nLocation: " + pathByte + b"x\r\n"
                b"Content-Length: 0\r\n\r\n",
            )

        with runLocalServer(redirectLater) as portInt:
            self.assertStopsAfter(0.2, f"http://127.0.0.1:{portInt}/")

    def testSlowTunnelAnswerStopsAtTheLimit(self) -> None:
        with runLocalServer(answerSlowly) as portInt:
            self.assertStopsAfter(0.2, "https://localhost/", portInt)

    def testTlsHandshakeGetsOnlyTheTimeTheTunnelLeft(self) -> None:
        def answerLateAndStall(connection) -> None:
            readHeadByte(connection)
            time.sleep(0.5)
            connection.sendall(TUNNEL_READY_BYTE)
            time.sleep(2)

        # A handshake with the full limit for itself would end after 1.1 seconds.
        with runLocalServer(answerLateAndStall) as portInt:
            self.assertStopsAfter(0.6, "https://localhost/", portInt, 0.3)


class DeadlineTlsConnectionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporaryDirectory = tempfile.TemporaryDirectory()
        self.addCleanup(temporaryDirectory.cleanup)
        contextPair = buildTlsContextPair(Path(temporaryDirectory.name))
        if contextPair is None:
            self.skipTest("openssl is needed to create a test certificate")
        self.serverContext, self.clientContext = contextPair

    def openThroughTunnel(
        self,
        answer,
        limitSecondFloat: float,
        handshakeDelaySecondFloat: float = 0,
    ) -> bytes:
        def answerOverTls(connection) -> None:
            time.sleep(handshakeDelaySecondFloat)
            with self.serverContext.wrap_socket(connection, server_side=True) as tlsSocket:
                answer(tlsSocket)

        with (
            runLocalServer(answerOverTls) as targetPortInt,
            runLocalServer(tunnelToPort(targetPortInt)) as proxyPortInt,
        ):
            return openWithDeadline(
                "https://localhost/",
                limitSecondFloat,
                proxyPortInt,
                self.clientContext,
            )

    def testAnswerThroughATunnelIsReadInFull(self) -> None:
        self.assertEqual(self.openThroughTunnel(answerWithOk, 5), b"ok")

    def testSlowBytesThroughATunnelStopAtTheLimit(self) -> None:
        startFloat = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.openThroughTunnel(answerSlowly, 0.3)
        self.assertLess(time.monotonic() - startFloat, 1.3)

    def testAnswerGetsOnlyTheTimeTheHandshakeLeft(self) -> None:
        startFloat = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.openThroughTunnel(lambda tlsSocket: time.sleep(2), 0.6, 0.5)
        # An answer with the full limit for itself would end after 1.1 seconds.
        self.assertLess(time.monotonic() - startFloat, 0.9)


if __name__ == "__main__":
    unittest.main()
