import ssl
import threading
import time
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import unwrap, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from n_proxy.core.constant.elastic_ip_pool_constant import (
    PROXY_MAX_TIMING_MILLISECOND_INT,
    PROXY_TEST_TARGET_URL_STR,
    PROXY_TEST_USER_AGENT_STR,
)
from n_proxy.core.helper.deadline_connection_helper import (
    DeadlineHTTPHandler,
    DeadlineHTTPSHandler,
)
from n_proxy.core.helper.proxy_address_format_helper import normalizeProxyAddress


def _isHttpUrl(urlStr: str) -> bool:
    """Whether a URL names a host over ``http`` or ``https``.

    Only these two go through the candidate and keep the check's time limit.
    """
    try:
        urlPartTuple = urlsplit(urlStr)
    except ValueError:
        return False

    return urlPartTuple.scheme in ("http", "https") and bool(urlPartTuple.hostname)


class _CandidateProxyHandler(ProxyHandler):
    """Send every request through the candidate proxy.

    The standard handler connects directly to hosts excluded by ``NO_PROXY`` or by
    the macOS proxy settings, which would report a dead candidate as working.
    """

    def proxy_open(self, req: Request, proxy: str, type: str) -> None:
        req.set_proxy(proxy, "http")


class _CandidateRedirectHandler(HTTPRedirectHandler):
    """Follow a redirect only while it stays on the candidate proxy.

    The standard handler also follows one to ``ftp``, which connects straight to
    that host: around the candidate and without the check's time limit.
    """

    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        if not _isHttpUrl(newurl):
            raise HTTPError(
                newurl,
                code,
                f"{msg} - Redirection to url '{newurl}' is not allowed",
                headers,
                fp,
            )

        return super().redirect_request(req, fp, code, msg, headers, newurl)


class ElasticIpHealthCheckProxy:
    """External connectivity check abstraction for candidate proxy resources."""

    def __init__(
        self,
        targetUrlStr: str = PROXY_TEST_TARGET_URL_STR,
        timeoutSecondInt: int | None = None,
        timeoutMillisecondInt: int = PROXY_MAX_TIMING_MILLISECOND_INT,
    ) -> None:
        # A target of another kind would be fetched without the candidate (file,
        # data) or fail every candidate (ftp, no scheme). ``unwrap`` reads the
        # target the way ``urllib`` will.
        if not _isHttpUrl(unwrap(str(targetUrlStr))):
            raise ValueError(
                "targetUrlStr must be an http or https URL with a host, "
                f"such as {PROXY_TEST_TARGET_URL_STR}",
            )

        self.targetUrlStr = targetUrlStr
        # A longer wait does not fit a socket timeout, and is no limit anyway.
        self.timeoutSecondFloat = min(
            float(timeoutSecondInt)
            if timeoutSecondInt is not None
            else max(1, timeoutMillisecondInt) / 1000,
            threading.TIMEOUT_MAX,
        )
        self.sslContext: ssl.SSLContext | None = None
        self.sslContextLock = threading.Lock()

    def checkHealth(self, proxyResourceDict: dict) -> dict:
        """Check a proxy resource dictionary using its proxy or ip_address value."""
        proxyStr = str(
            proxyResourceDict.get("proxy")
            or proxyResourceDict.get("ip_address")
            or "",
        )
        return self.testProxy(proxyStr)

    def testProxy(self, proxyStr: str) -> dict:
        """Test whether a candidate proxy can reach the configured target URL.

        The timeout limits the whole check, and one instance can run many checks at
        once in different threads.
        """
        checkedAtStr = self._getCheckedAtStr()
        normalizedProxyStr = normalizeProxyAddress(proxyStr)
        if not normalizedProxyStr:
            return self._buildResult(
                proxyStr=str(proxyStr),
                isWorkingBool=False,
                timingMsInt=None,
                checkedAtStr=checkedAtStr,
                errorStr="invalid_proxy_format",
                statusCodeInt=None,
            )

        request = Request(
            self.targetUrlStr,
            method="GET",
            headers={
                "Accept": "application/json, text/plain, */*",
                "User-Agent": PROXY_TEST_USER_AGENT_STR,
            },
        )
        sslContext = self._getSslContext()

        startFloat = time.perf_counter()
        deadlineFloat = time.monotonic() + self.timeoutSecondFloat
        opener = build_opener(
            _CandidateProxyHandler(
                {
                    "http": normalizedProxyStr,
                    "https": normalizedProxyStr,
                },
            ),
            _CandidateRedirectHandler(),
            DeadlineHTTPHandler(deadlineFloat),
            DeadlineHTTPSHandler(deadlineFloat, sslContext),
        )
        try:
            with opener.open(request, timeout=self.timeoutSecondFloat) as response:
                response.read(512)
                statusCodeInt = response.getcode()
        except HTTPError as error:
            error.close()
            return self._buildResult(
                proxyStr=normalizedProxyStr,
                isWorkingBool=False,
                timingMsInt=self._getTimingMsInt(startFloat),
                checkedAtStr=checkedAtStr,
                errorStr=f"http_status_{error.code}",
                statusCodeInt=error.code,
            )
        except (HTTPException, TimeoutError, URLError, OSError, ValueError) as error:
            return self._buildResult(
                proxyStr=normalizedProxyStr,
                isWorkingBool=False,
                timingMsInt=self._getTimingMsInt(startFloat),
                checkedAtStr=checkedAtStr,
                errorStr=self._getErrorNameStr(error),
                statusCodeInt=None,
            )

        if statusCodeInt < 200 or statusCodeInt >= 400:
            return self._buildResult(
                proxyStr=normalizedProxyStr,
                isWorkingBool=False,
                timingMsInt=self._getTimingMsInt(startFloat),
                checkedAtStr=checkedAtStr,
                errorStr="unexpected_status_code",
                statusCodeInt=statusCodeInt,
            )

        return self._buildResult(
            proxyStr=normalizedProxyStr,
            isWorkingBool=True,
            timingMsInt=self._getTimingMsInt(startFloat),
            checkedAtStr=checkedAtStr,
            errorStr=None,
            statusCodeInt=statusCodeInt,
        )

    def _buildResult(
        self,
        proxyStr: str,
        isWorkingBool: bool,
        timingMsInt: int | None,
        checkedAtStr: str,
        errorStr: str | None,
        statusCodeInt: int | None,
    ) -> dict:
        return {
            "proxy": proxyStr,
            "isWorking": isWorkingBool,
            "timingMs": timingMsInt,
            "checkedAt": checkedAtStr,
            "error": errorStr,
            "statusCode": statusCodeInt,
        }

    def _getErrorNameStr(self, error: Exception) -> str:
        """Name a failure by its cause.

        ``urllib`` wraps an ``OSError`` from connecting, the tunnel or TLS in a
        ``URLError``, whose name alone would hide a refusal, a reset or a timeout.
        """
        reason = getattr(error, "reason", None) if isinstance(error, URLError) else None
        causeError = reason if isinstance(reason, BaseException) else error
        return causeError.__class__.__name__

    def _getSslContext(self) -> ssl.SSLContext:
        """Load the trusted certificates once instead of for every check."""
        with self.sslContextLock:
            if self.sslContext is None:
                self.sslContext = ssl.create_default_context()
                self.sslContext.set_alpn_protocols(["http/1.1"])
            return self.sslContext

    def _getCheckedAtStr(self) -> str:
        return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    def _getTimingMsInt(self, startFloat: float) -> int:
        return max(0, int(round((time.perf_counter() - startFloat) * 1000)))
