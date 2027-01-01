import io
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from n_proxy.core.constant.elastic_ip_pool_constant import PROXY_MAX_TIMING_MILLISECOND_INT
from n_proxy.core.proxy.elastic_ip_health_check_proxy import ElasticIpHealthCheckProxy
from test.local_server_helper import (
    answerSlowly,
    answerWithOk,
    buildTlsContextPair,
    readHeadByte,
    runLocalServer,
    tunnelToPort,
)


class FakeHttpResponse:
    def __init__(self, statusCodeInt: int = 200) -> None:
        self.statusCodeInt = statusCodeInt

    def __enter__(self) -> "FakeHttpResponse":
        return self

    def __exit__(self, excType, excValue, traceback) -> None:
        return None

    def read(self, sizeInt: int = -1) -> bytes:
        return b'{"ip":"198.51.100.10"}'

    def getcode(self) -> int:
        return self.statusCodeInt


class FakeOpener:
    def __init__(self, response=None, error=None) -> None:
        self.response = response
        self.error = error
        self.timeoutSecondInt = 0

    def open(self, request, timeout: int):
        self.timeoutSecondInt = timeout
        if self.error:
            raise self.error
        return self.response


class ElasticIpHealthCheckProxyTest(unittest.TestCase):
    def testTestProxyReturnsWorkingResult(self) -> None:
        fakeOpener = FakeOpener(FakeHttpResponse(200))

        with patch(
            "n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener",
            return_value=fakeOpener,
        ):
            resultDict = ElasticIpHealthCheckProxy(timeoutSecondInt=3).testProxy(
                "proxy-one.example.net:8080",
            )

        self.assertTrue(resultDict["isWorking"])
        self.assertEqual(resultDict["proxy"], "proxy-one.example.net:8080")
        self.assertEqual(resultDict["statusCode"], 200)
        self.assertIsNone(resultDict["error"])
        self.assertEqual(fakeOpener.timeoutSecondInt, 3)

    def testTestProxyHandlesTimeoutSafely(self) -> None:
        fakeOpener = FakeOpener(error=TimeoutError())

        with patch(
            "n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener",
            return_value=fakeOpener,
        ):
            resultDict = ElasticIpHealthCheckProxy().testProxy(
                "proxy-one.example.net:8080",
            )

        self.assertFalse(resultDict["isWorking"])
        self.assertEqual(resultDict["error"], "TimeoutError")
        self.assertIsNone(resultDict["statusCode"])
        self.assertEqual(
            fakeOpener.timeoutSecondInt,
            PROXY_MAX_TIMING_MILLISECOND_INT / 1000,
        )

    def testTestProxyUsesMillisecondTimeoutOverride(self) -> None:
        fakeOpener = FakeOpener(FakeHttpResponse(200))

        with patch(
            "n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener",
            return_value=fakeOpener,
        ):
            ElasticIpHealthCheckProxy(timeoutMillisecondInt=1500).testProxy(
                "proxy-one.example.net:8080",
            )

        self.assertEqual(fakeOpener.timeoutSecondInt, 1.5)

    def testTestProxyRejectsInvalidProxyFormatWithoutNetwork(self) -> None:
        with patch("n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener") as openerMock:
            resultDict = ElasticIpHealthCheckProxy().testProxy("not-a-proxy")

        self.assertFalse(resultDict["isWorking"])
        self.assertEqual(resultDict["error"], "invalid_proxy_format")
        openerMock.assert_not_called()


    def testHttpErrorReportsTheStatusAndClosesTheResponse(self) -> None:
        bodyFile = io.BytesIO(b"denied")
        fakeOpener = FakeOpener(
            error=HTTPError("https://target.example.test", 403, "Forbidden", None, bodyFile),
        )

        with patch(
            "n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener",
            return_value=fakeOpener,
        ):
            resultDict = ElasticIpHealthCheckProxy().testProxy("proxy-one.example.net:8080")

        self.assertFalse(resultDict["isWorking"])
        self.assertEqual(resultDict["error"], "http_status_403")
        self.assertEqual(resultDict["statusCode"], 403)
        self.assertTrue(bodyFile.closed)

    def testCertificatesAreLoadedOncePerInstance(self) -> None:
        healthCheckProxy = ElasticIpHealthCheckProxy()

        with (
            patch(
                "n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener",
                return_value=FakeOpener(FakeHttpResponse(200)),
            ),
            patch(
                "n_proxy.core.proxy.elastic_ip_health_check_proxy.ssl.create_default_context",
            ) as createContextMock,
        ):
            for _ in range(3):
                healthCheckProxy.testProxy("proxy-one.example.net:8080")

        createContextMock.assert_called_once_with()

    def testHttpTargetIsRequestedThroughTheCandidate(self) -> None:
        requestHeadList = []

        def recordAndAnswer(connection) -> None:
            requestHeadList.append(readHeadByte(connection))
            connection.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")

        with runLocalServer(recordAndAnswer) as proxyPortInt:
            resultDict = ElasticIpHealthCheckProxy(
                targetUrlStr="http://target.example.test/ip",
            ).testProxy(f"127.0.0.1:{proxyPortInt}")

        self.assertTrue(resultDict["isWorking"])
        self.assertEqual(resultDict["statusCode"], 204)
        self.assertEqual(len(requestHeadList), 1)
        self.assertTrue(
            requestHeadList[0].startswith(b"GET http://target.example.test/ip HTTP/1.1\r\n"),
        )

    def testHttpsTargetIsReachedThroughTheCandidateTunnel(self) -> None:
        with tempfile.TemporaryDirectory() as temporaryDirectoryStr:
            contextPair = buildTlsContextPair(Path(temporaryDirectoryStr))
        if contextPair is None:
            self.skipTest("openssl is needed to create a test certificate")
        serverContext, clientContext = contextPair

        def answerOverTls(connection) -> None:
            with serverContext.wrap_socket(connection, server_side=True) as tlsSocket:
                answerWithOk(tlsSocket)

        healthCheckProxy = ElasticIpHealthCheckProxy(targetUrlStr="https://localhost/ip")
        healthCheckProxy.sslContext = clientContext
        with (
            runLocalServer(answerOverTls) as targetPortInt,
            runLocalServer(tunnelToPort(targetPortInt)) as proxyPortInt,
        ):
            resultDict = healthCheckProxy.testProxy(f"127.0.0.1:{proxyPortInt}")

        self.assertTrue(resultDict["isWorking"], resultDict)
        self.assertEqual(resultDict["statusCode"], 200)

    def testNoProxySettingsNeverBypassTheCandidate(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as unusedServer:
            closedPortInt = unusedServer.getsockname()[1]

        with runLocalServer(answerWithOk) as targetPortInt:
            healthCheckProxy = ElasticIpHealthCheckProxy(
                targetUrlStr=f"http://127.0.0.1:{targetPortInt}/",
            )
            for noProxyStr in ("*", "127.0.0.1"):
                with (
                    self.subTest(noProxyStr=noProxyStr),
                    patch.dict("os.environ", {"no_proxy": noProxyStr, "NO_PROXY": noProxyStr}),
                ):
                    resultDict = healthCheckProxy.testProxy(f"127.0.0.1:{closedPortInt}")
                    self.assertFalse(resultDict["isWorking"])

    def testTimeoutLimitsTheWholeCheckOfASlowlyAnsweringProxy(self) -> None:
        healthCheckProxy = ElasticIpHealthCheckProxy(
            targetUrlStr="http://target.example.test/",
            timeoutMillisecondInt=200,
        )

        with runLocalServer(answerSlowly) as proxyPortInt:
            startFloat = time.monotonic()
            resultDict = healthCheckProxy.testProxy(f"127.0.0.1:{proxyPortInt}")
            elapsedFloat = time.monotonic() - startFloat

        self.assertFalse(resultDict["isWorking"])
        self.assertEqual(resultDict["error"], "TimeoutError")
        self.assertGreaterEqual(resultDict["timingMs"], 180)
        self.assertLess(elapsedFloat, 1.2)

    def testRedirectToAnotherSchemeNeverLeavesTheCandidate(self) -> None:
        directConnectionList = []

        def recordDirectConnection(connection) -> None:
            directConnectionList.append(connection.getpeername())

        with runLocalServer(recordDirectConnection) as otherPortInt:

            def redirectToFtp(connection) -> None:
                readHeadByte(connection)
                connection.sendall(
                    b"HTTP/1.1 302 Found\r\n"
                    + f"Location: ftp://127.0.0.1:{otherPortInt}/file\r\n".encode()
                    + b"Content-Length: 0\r\n\r\n",
                )

            with runLocalServer(redirectToFtp) as proxyPortInt:
                resultDict = ElasticIpHealthCheckProxy(
                    targetUrlStr="http://target.example.test/",
                ).testProxy(f"127.0.0.1:{proxyPortInt}")

        self.assertFalse(resultDict["isWorking"])
        self.assertEqual(resultDict["error"], "http_status_302")
        self.assertEqual(resultDict["statusCode"], 302)
        self.assertEqual(directConnectionList, [])

    def testHttpRedirectIsFollowedThroughTheCandidate(self) -> None:
        requestHeadList = []

        def redirectThenAnswer(connection) -> None:
            requestHeadList.append(readHeadByte(connection))
            if len(requestHeadList) == 1:
                connection.sendall(
                    b"HTTP/1.1 302 Found\r\n"
                    b"Location: http://other.example.test/next\r\n"
                    b"Content-Length: 0\r\n\r\n",
                )
            else:
                connection.sendall(b"HTTP/1.1 204 No Content\r\n\r\n")

        with runLocalServer(redirectThenAnswer) as proxyPortInt:
            resultDict = ElasticIpHealthCheckProxy(
                targetUrlStr="http://target.example.test/ip",
            ).testProxy(f"127.0.0.1:{proxyPortInt}")

        self.assertTrue(resultDict["isWorking"], resultDict)
        self.assertEqual(resultDict["statusCode"], 204)
        self.assertEqual(len(requestHeadList), 2)
        self.assertTrue(
            requestHeadList[1].startswith(b"GET http://other.example.test/next HTTP/1.1\r\n"),
        )

    def testTargetMustBeAnHttpUrlWithAHost(self) -> None:
        for targetUrlStr in (
            "",
            "api.ipify.org",
            "ftp://target.example.test/file",
            "file:///tmp/example.txt",
            "data:text/plain,ok",
            "http:///ip",
        ):
            with self.subTest(targetUrlStr=targetUrlStr), self.assertRaises(ValueError):
                ElasticIpHealthCheckProxy(targetUrlStr=targetUrlStr)

        # Spellings that ``urllib`` opens as the same http or https URL stay accepted.
        for targetUrlStr in (
            "HTTPS://target.example.test/ip",
            " https://target.example.test/ip ",
            "<URL:http://target.example.test/ip>",
        ):
            with self.subTest(targetUrlStr=targetUrlStr):
                self.assertEqual(
                    ElasticIpHealthCheckProxy(targetUrlStr=targetUrlStr).targetUrlStr,
                    targetUrlStr,
                )

    def testTimeoutTooLongForASocketIsCapped(self) -> None:
        healthCheckProxy = ElasticIpHealthCheckProxy(timeoutMillisecondInt=sys.maxsize)

        self.assertEqual(healthCheckProxy.timeoutSecondFloat, threading.TIMEOUT_MAX)
        with socket.socket() as probeSocket:
            probeSocket.settimeout(healthCheckProxy.timeoutSecondFloat)

    def testConnectionFailureIsNamedByItsCause(self) -> None:
        for error, errorNameStr in (
            (URLError(ConnectionRefusedError(61, "Connection refused")), "ConnectionRefusedError"),
            (URLError(TimeoutError("timed out")), "TimeoutError"),
            (URLError("no host given"), "URLError"),
            (ConnectionResetError(54, "Connection reset by peer"), "ConnectionResetError"),
        ):
            with (
                self.subTest(errorNameStr=errorNameStr),
                patch(
                    "n_proxy.core.proxy.elastic_ip_health_check_proxy.build_opener",
                    return_value=FakeOpener(error=error),
                ),
            ):
                resultDict = ElasticIpHealthCheckProxy().testProxy("proxy-one.example.net:8080")

                self.assertFalse(resultDict["isWorking"])
                self.assertEqual(resultDict["error"], errorNameStr)


if __name__ == "__main__":
    unittest.main()
