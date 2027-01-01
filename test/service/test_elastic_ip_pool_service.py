import json
import threading
import time
import unittest
from contextvars import ContextVar
from unittest.mock import patch

from n_proxy.core.constant.elastic_ip_pool_constant import (
    KEY_VAL_DUMMY_PROXY_KEY_STR,
    KEY_VAL_MAX_VALUE_LENGTH_INT,
    MAX_PROXY_USAGE_COUNT_INT,
    PROXY_SOURCE_GEONODE_FREE_DISCOVERED_PROXY_STR,
    PROXY_SOURCE_PROXYSCRAPE_DISCOVERED_PROXY_STR,
    PROXY_SELECTION_MODE_RANDOM_STR,
)
from n_proxy.core.helper.string_hash_helper import hashStringValue
from n_proxy.core.proxy.elastic_ip_health_check_proxy import ElasticIpHealthCheckProxy
from n_proxy.core.proxy.geonode_free_proxy_list_proxy import (
    GeonodeFreeProxyListProxyError,
)
from n_proxy.core.proxy.key_val_store_proxy import KeyValStoreProxy, KeyValStoreProxyError
from n_proxy.core.proxy.proxy_scrape_proxy import ProxyScrapeProxyError
from n_proxy.core.repo.elastic_ip_pool_repo import ElasticIpPoolRepo
from n_proxy.core.service.elastic_ip_pool_service import ElasticIpPoolService


def buildTestResult(
    proxyStr: str,
    isWorkingBool: bool,
    timingMsInt: int | None = 100,
    errorStr: str | None = None,
) -> dict:
    return {
        "proxy": proxyStr,
        "isWorking": isWorkingBool,
        "timingMs": timingMsInt,
        "checkedAt": "2026-01-01T00:00:00Z",
        "error": errorStr,
        "statusCode": 200 if isWorkingBool else None,
    }


class FakeKeyValStoreProxy:
    def __init__(
        self,
        getResultDict: dict | None = None,
        storedBool: bool = True,
    ) -> None:
        self.getResultDict = getResultDict or {
            "key": "",
            "exists": False,
            "value": None,
            "status_code": 404,
        }
        self.storedBool = storedBool
        self.getKeyStr = ""
        self.getKeyList: list[str] = []
        self.setKeyStr = ""
        self.setValueStr = ""
        self.setValueCallCountInt = 0

    def getValue(self, keyStr: str) -> dict:
        self.getKeyStr = keyStr
        self.getKeyList.append(keyStr)
        return self.getResultDict

    def setValue(self, keyStr: str, valueStr: str) -> dict:
        self.setKeyStr = keyStr
        self.setValueStr = valueStr
        self.setValueCallCountInt += 1
        return {
            "key": keyStr,
            "stored": self.storedBool,
            "value": valueStr,
            "response_value": valueStr,
            "status_code": 200 if self.storedBool else 500,
        }


class FakeCacheKeyValStoreProxy(FakeKeyValStoreProxy):
    """Hold a saved proxy list and the translation counter under separate keys."""

    def __init__(
        self,
        savedProxyList: list[str],
        counterValueStr: str | None,
    ) -> None:
        super().__init__()
        self.savedValueStr = json.dumps(savedProxyList)
        self.counterValueStr = counterValueStr

    def getValue(self, keyStr: str) -> dict:
        super().getValue(keyStr)
        valueStr = (
            self.savedValueStr
            if keyStr == hashStringValue(KEY_VAL_DUMMY_PROXY_KEY_STR)
            else self.counterValueStr
        )
        return {"key": keyStr, "exists": valueStr is not None, "value": valueStr}


class FakeProxyScrapeProxy:
    def __init__(
        self,
        responseTextStr: str = "",
        statusCodeInt: int = 200,
        error: Exception | None = None,
    ) -> None:
        self.responseTextStr = responseTextStr
        self.statusCodeInt = statusCodeInt
        self.error = error
        self.fetchCallCountInt = 0

    def fetchProxyCandidateText(self) -> dict:
        self.fetchCallCountInt += 1
        if self.error:
            raise self.error

        return {
            "url": "https://proxy.example.test",
            "status_code": self.statusCodeInt,
            "proxy_candidate_text": self.responseTextStr,
        }


class FakeGeonodeFreeProxyListProxy:
    def __init__(
        self,
        responseTextStr: str = "",
        statusCodeInt: int = 200,
        error: Exception | None = None,
    ) -> None:
        self.responseTextStr = responseTextStr
        self.statusCodeInt = statusCodeInt
        self.error = error
        self.fetchCallCountInt = 0

    def fetchProxyCandidateText(self) -> dict:
        self.fetchCallCountInt += 1
        if self.error:
            raise self.error

        return {
            "url": "https://geonode.example.test",
            "status_code": self.statusCodeInt,
            "proxy_candidate_text": self.responseTextStr,
        }


class FakeElasticIpHealthCheckProxy:
    def __init__(self, resultListByProxy: dict[str, list[dict]]) -> None:
        self.resultListByProxy = {
            proxyStr: list(resultList)
            for proxyStr, resultList in resultListByProxy.items()
        }
        self.testCallList = []

    def testProxy(self, proxyStr: str) -> dict:
        self.testCallList.append(proxyStr)
        resultList = self.resultListByProxy.get(proxyStr, [])
        if not resultList:
            return buildTestResult(proxyStr, False, None, "missing_mock")

        return resultList.pop(0)


class FakeBarrierHealthCheckProxy:
    """Answer only once the expected number of checks runs at the same time."""

    def __init__(self, simultaneousCheckCountInt: int) -> None:
        self.barrier = threading.Barrier(simultaneousCheckCountInt)

    def testProxy(self, proxyStr: str) -> dict:
        self.barrier.wait(timeout=5)
        return buildTestResult(proxyStr, True, 100)


class FakeProxyUsageHistoryRepo:
    def __init__(
        self,
        usageCountByProxyDict: dict[str, int] | None = None,
        disabledProxySet: set[str] | None = None,
    ) -> None:
        self.usageCountByProxyDict = dict(usageCountByProxyDict or {})
        self.disabledProxySet = set(disabledProxySet or set())
        self.getProxyUsageCountCallList: list[str] = []
        self.isProxyDisabledCallList: list[str] = []
        self.recordProxyUsageCallList: list[tuple[str, dict | None]] = []
        self.markProxyDisabledCallList: list[str] = []

    def getProxyUsageCount(self, proxyStr: str) -> int:
        self.getProxyUsageCountCallList.append(proxyStr)
        return int(self.usageCountByProxyDict.get(proxyStr, 0))

    def isProxyDisabled(self, proxyStr: str) -> bool:
        self.isProxyDisabledCallList.append(proxyStr)
        return proxyStr in self.disabledProxySet

    def recordProxyUsage(
        self,
        proxyStr: str,
        usageRecordDict: dict | None = None,
    ) -> dict:
        self.recordProxyUsageCallList.append((proxyStr, usageRecordDict))
        currentUsageCountInt = int(self.usageCountByProxyDict.get(proxyStr, 0))
        self.usageCountByProxyDict[proxyStr] = currentUsageCountInt + 1
        return {
            "proxy": proxyStr,
            "usage_count": self.usageCountByProxyDict[proxyStr],
            "disabled": proxyStr in self.disabledProxySet,
        }

    def markProxyDisabled(self, proxyStr: str) -> dict:
        self.markProxyDisabledCallList.append(proxyStr)
        self.disabledProxySet.add(proxyStr)
        return {
            "proxy": proxyStr,
            "usage_count": self.getProxyUsageCount(proxyStr),
            "disabled": True,
        }


class ElasticIpPoolServiceTest(unittest.TestCase):
    def testGetReturnsOnlyFreshlyValidatedCachedProxy(self) -> None:
        savedProxyList = [
            "failed.example.net:8080",
            "working.example.net:8080",
            "slow.example.net:8080",
            "disabled.example.net:8080",
            "overused.example.net:8080",
        ]
        keyValStoreProxy = FakeKeyValStoreProxy(
            {"exists": True, "value": json.dumps(savedProxyList)},
        )
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                savedProxyList[0]: [buildTestResult(savedProxyList[0], False, None)],
                savedProxyList[1]: [buildTestResult(savedProxyList[1], True, 50)],
                savedProxyList[2]: [buildTestResult(savedProxyList[2], True, 101)],
            },
        )
        proxyScrapeProxy = FakeProxyScrapeProxy()
        geonodeProxy = FakeGeonodeFreeProxyListProxy()
        usageHistoryRepo = FakeProxyUsageHistoryRepo(
            usageCountByProxyDict={savedProxyList[4]: MAX_PROXY_USAGE_COUNT_INT},
            disabledProxySet={savedProxyList[3]},
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=proxyScrapeProxy,
            geonodeFreeProxyListProxy=geonodeProxy,
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyMaxTimingMillisecondInt=100,
        )

        self.assertEqual(service.get(), savedProxyList[1])
        self.assertCountEqual(healthCheckProxy.testCallList, savedProxyList[:3])
        self.assertEqual(service.rankedProxyList, [savedProxyList[1]])
        self.assertEqual(
            service.rankedProxyDictList,
            [{
                "proxy": savedProxyList[1],
                "averageTimingMs": 50,
                "successCount": 1,
                "lastCheckedAt": "2026-01-01T00:00:00Z",
            }],
        )
        self.assertEqual(proxyScrapeProxy.fetchCallCountInt, 0)
        self.assertEqual(geonodeProxy.fetchCallCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)

    def testLookupClearsPreviousWorkingListWhenNoProxyIsUsable(self) -> None:
        for methodNameStr in ("check", "get", "search", "searchProviderProxyCandidateList"):
            for failureModeStr in ("failed", "empty", "invalid", "cache_error"):
                with self.subTest(method=methodNameStr, failure=failureModeStr):
                    proxyStr = "previous.example.net:8080"
                    keyValStoreProxy = FakeKeyValStoreProxy(
                        {"exists": True, "value": json.dumps([proxyStr])},
                    )
                    service = ElasticIpPoolService(
                        elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                            {proxyStr: [buildTestResult(proxyStr, True, 50)]},
                        ),
                        keyValStoreProxy=keyValStoreProxy,
                        proxyScrapeProxy=FakeProxyScrapeProxy(),
                        geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
                        proxyUsageHistoryRepo=FakeProxyUsageHistoryRepo(),
                    )
                    self.assertEqual(service.check(), proxyStr)
                    self.assertEqual(service.rankedProxyList, [proxyStr])

                    if failureModeStr == "empty":
                        keyValStoreProxy.getResultDict = {"exists": False}
                    elif failureModeStr == "invalid":
                        keyValStoreProxy.getResultDict = {
                            "exists": True, "value": "{broken-json",
                        }

                    with patch.object(
                        keyValStoreProxy,
                        "getValue",
                        side_effect=(
                            KeyValStoreProxyError("cache unavailable")
                            if failureModeStr == "cache_error" else None
                        ),
                        return_value=keyValStoreProxy.getResultDict,
                    ):
                        method = getattr(service, methodNameStr)
                        resultStr = (
                            method(PROXY_SOURCE_PROXYSCRAPE_DISCOVERED_PROXY_STR, "")
                            if methodNameStr == "searchProviderProxyCandidateList"
                            else method()
                        )

                    self.assertIsNone(resultStr)
                    self.assertEqual(service.rankedProxyList, [])
                    self.assertEqual(service.rankedProxyDictList, [])

    def testGetReturnsSavedWorkingProxyFromKeyVal(self) -> None:
        expectedKeyStr = hashStringValue(KEY_VAL_DUMMY_PROXY_KEY_STR)
        savedValueStr = json.dumps(
            [
                {
                    "proxy": "proxy-slow.example.net:8080",
                    "averageTimingMs": 300,
                    "successCount": 3,
                    "lastCheckedAt": "2026-01-01T00:00:00Z",
                },
                {
                    "proxy": "proxy-fast.example.net:8080",
                    "averageTimingMs": 120,
                    "successCount": 3,
                    "lastCheckedAt": "2026-01-01T00:00:00Z",
                },
            ],
        )
        keyValStoreProxy = FakeKeyValStoreProxy(
            {
                "key": expectedKeyStr,
                "exists": True,
                "value": savedValueStr,
                "status_code": 200,
            },
        )
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxy-slow.example.net:8080": [
                    buildTestResult("proxy-slow.example.net:8080", True, 300),
                ],
                "proxy-fast.example.net:8080": [
                    buildTestResult("proxy-fast.example.net:8080", True, 80),
                ],
            },
        )
        proxyScrapeProxy = FakeProxyScrapeProxy("proxy-new.example.net:8080\n")
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=proxyScrapeProxy,
        )

        resultStr = service.get()

        self.assertEqual(resultStr, "proxy-fast.example.net:8080")
        self.assertEqual(keyValStoreProxy.getKeyList[0], expectedKeyStr)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(proxyScrapeProxy.fetchCallCountInt, 0)

    def testGetIgnoresSavedProxyThatFailsValidation(self) -> None:
        savedValueStr = json.dumps(
            [
                {
                    "proxy": "proxy-old.example.net:8080",
                    "averageTimingMs": 100,
                    "successCount": 3,
                    "lastCheckedAt": "2026-01-01T00:00:00Z",
                },
            ],
        )
        keyValStoreProxy = FakeKeyValStoreProxy(
            {"key": "stored-key", "exists": True, "value": savedValueStr},
        )
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxy-old.example.net:8080": [
                    buildTestResult("proxy-old.example.net:8080", False, None, "timeout"),
                ],
                "proxy-new.example.net:8080": [
                    buildTestResult("proxy-new.example.net:8080", True, 140),
                    buildTestResult("proxy-new.example.net:8080", True, 130),
                    buildTestResult("proxy-new.example.net:8080", True, 120),
                ],
            },
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-new.example.net:8080\n"),
            keyValStoreProxyStr="custom-key-source",
            saveWorkingProxyBool=True,
        )

        resultStr = service.get()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 2)

    def testGetCallsSearchWhenKeyValHasNoSavedProxy(self) -> None:
        proxyScrapeProxy = FakeProxyScrapeProxy("proxy-new.example.net:8080\n")
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 90),
                        buildTestResult("proxy-new.example.net:8080", True, 95),
                        buildTestResult("proxy-new.example.net:8080", True, 85),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=proxyScrapeProxy,
        )

        resultStr = service.get()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")
        self.assertEqual(proxyScrapeProxy.fetchCallCountInt, 1)

    def testSearchFetchesProxiesFromProxyScrape(self) -> None:
        proxyScrapeProxy = FakeProxyScrapeProxy("proxy-new.example.net:8080\n")
        geonodeFreeProxyListProxy = FakeGeonodeFreeProxyListProxy(
            "geonode-new.example.net:8080\n",
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 90),
                        buildTestResult("proxy-new.example.net:8080", True, 90),
                        buildTestResult("proxy-new.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=proxyScrapeProxy,
            geonodeFreeProxyListProxy=geonodeFreeProxyListProxy,
        )

        service.search()

        self.assertEqual(proxyScrapeProxy.fetchCallCountInt, 1)
        self.assertEqual(geonodeFreeProxyListProxy.fetchCallCountInt, 0)

    def testParseProxyCandidateListRemovesDuplicates(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
        )

        resultList = service.parseProxyCandidateList(
            "proxy-one.example.net:8080\nproxy-one.example.net:8080\n",
        )

        self.assertEqual(resultList, ["proxy-one.example.net:8080"])

    def testParseProxyCandidateListIgnoresMalformedRows(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
        )

        resultList = service.parseProxyCandidateList(
            "not-a-proxy\nproxy-one.example.net:8080\nproxy-two.example.net:99999\n",
        )

        self.assertEqual(resultList, ["proxy-one.example.net:8080"])

    def testValidateProxyCandidateListTestsEveryProxyOnceBeforeRetesting(self) -> None:
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxy-one.example.net:8080": [
                    buildTestResult("proxy-one.example.net:8080", True, 100),
                    buildTestResult("proxy-one.example.net:8080", True, 100),
                    buildTestResult("proxy-one.example.net:8080", True, 100),
                ],
                "proxy-two.example.net:8080": [
                    buildTestResult("proxy-two.example.net:8080", True, 100),
                    buildTestResult("proxy-two.example.net:8080", True, 100),
                    buildTestResult("proxy-two.example.net:8080", True, 100),
                ],
            },
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
        )

        service.validateProxyCandidateList(
            ["proxy-one.example.net:8080", "proxy-two.example.net:8080"],
        )

        self.assertCountEqual(
            healthCheckProxy.testCallList[:2],
            ["proxy-one.example.net:8080", "proxy-two.example.net:8080"],
        )
        self.assertEqual(len(healthCheckProxy.testCallList), 6)

    def testSearchSavesOnlyProxiesWithThreeSuccessfulChecks(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-one.example.net:8080": [
                        buildTestResult("proxy-one.example.net:8080", True, 100),
                        buildTestResult("proxy-one.example.net:8080", True, 100),
                        buildTestResult("proxy-one.example.net:8080", False, None, "timeout"),
                    ],
                    "proxy-two.example.net:8080": [
                        buildTestResult("proxy-two.example.net:8080", True, 120),
                        buildTestResult("proxy-two.example.net:8080", True, 110),
                        buildTestResult("proxy-two.example.net:8080", True, 100),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "proxy-one.example.net:8080\nproxy-two.example.net:8080\n",
            ),
            keyValStoreProxyStr="custom-key-source",
            saveWorkingProxyBool=True,
        )

        resultStr = service.search()
        savedList = json.loads(keyValStoreProxy.setValueStr)

        self.assertEqual(resultStr, "proxy-two.example.net:8080")
        self.assertEqual(len(savedList), 1)
        self.assertEqual(savedList[0], "proxy-two.example.net:8080")

    def testSearchSavesWorkingProxyListByDefault(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-new.example.net:8080\n"),
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 2)
        self.assertEqual(
            json.loads(keyValStoreProxy.setValueStr),
            ["proxy-new.example.net:8080"],
        )

    def testRankWorkingProxyListSortsAverageTimingAscending(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
        )

        resultList = service.rankWorkingProxyList(
            [
                {"proxy": "proxy-slow.example.net:8080", "averageTimingMs": 300},
                {"proxy": "proxy-fast.example.net:8080", "averageTimingMs": 100},
            ],
        )

        self.assertEqual(resultList[0]["proxy"], "proxy-fast.example.net:8080")

    def testSearchReturnsFastestProxy(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-slow.example.net:8080": [
                        buildTestResult("proxy-slow.example.net:8080", True, 300),
                        buildTestResult("proxy-slow.example.net:8080", True, 300),
                        buildTestResult("proxy-slow.example.net:8080", True, 300),
                    ],
                    "proxy-fast.example.net:8080": [
                        buildTestResult("proxy-fast.example.net:8080", True, 100),
                        buildTestResult("proxy-fast.example.net:8080", True, 100),
                        buildTestResult("proxy-fast.example.net:8080", True, 100),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "proxy-slow.example.net:8080\nproxy-fast.example.net:8080\n",
            ),
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "proxy-fast.example.net:8080")

    def testSearchRejectsProxySlowerThanMaxTiming(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-slow.example.net:8080": [
                        buildTestResult("proxy-slow.example.net:8080", True, 5001),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-slow.example.net:8080\n"),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        resultStr = service.search()

        self.assertIsNone(resultStr)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)

    def testSearchHandlesEmptyProxyScrapeResponse(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(""),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        resultStr = service.search()

        self.assertIsNone(resultStr)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueStr, "")

    def testSearchHandlesProxyScrapeApiFailure(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(error=ProxyScrapeProxyError("down")),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        self.assertIsNone(service.search())
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueStr, "")

    def testSearchFallsBackToGeonodeWhenProxyScrapeFetchFails(self) -> None:
        geonodeFreeProxyListProxy = FakeGeonodeFreeProxyListProxy(
            "geonode-one.example.net:8080\n",
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "geonode-one.example.net:8080": [
                        buildTestResult("geonode-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(error=ProxyScrapeProxyError("down")),
            geonodeFreeProxyListProxy=geonodeFreeProxyListProxy,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "geonode-one.example.net:8080")
        self.assertEqual(geonodeFreeProxyListProxy.fetchCallCountInt, 1)

    def testSearchFallsBackToGeonodeWhenProxyScrapeCandidateDataIsMalformed(
        self,
    ) -> None:
        geonodeFreeProxyListProxy = FakeGeonodeFreeProxyListProxy(
            "geonode-one.example.net:8080\n",
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "geonode-one.example.net:8080": [
                        buildTestResult("geonode-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy("not-a-proxy\nalso-bad\n"),
            geonodeFreeProxyListProxy=geonodeFreeProxyListProxy,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "geonode-one.example.net:8080")
        self.assertEqual(geonodeFreeProxyListProxy.fetchCallCountInt, 1)

    def testSearchFallsBackToGeonodeWhenProxyScrapeCandidatesFailValidation(
        self,
    ) -> None:
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxyscrape-bad.example.net:8080": [
                    buildTestResult(
                        "proxyscrape-bad.example.net:8080",
                        False,
                        None,
                        "timeout",
                    ),
                ],
                "geonode-one.example.net:8080": [
                    buildTestResult("geonode-one.example.net:8080", True, 90),
                ],
            },
        )
        geonodeFreeProxyListProxy = FakeGeonodeFreeProxyListProxy(
            "geonode-one.example.net:8080\n",
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy("proxyscrape-bad.example.net:8080\n"),
            geonodeFreeProxyListProxy=geonodeFreeProxyListProxy,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "geonode-one.example.net:8080")
        self.assertEqual(geonodeFreeProxyListProxy.fetchCallCountInt, 1)
        self.assertEqual(
            healthCheckProxy.testCallList,
            ["proxyscrape-bad.example.net:8080", "geonode-one.example.net:8080"],
        )

    def testSearchReturnsFastestValidatedGeonodeProxyWhenFallbackSucceeds(
        self,
    ) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "geonode-slow.example.net:8080": [
                        buildTestResult("geonode-slow.example.net:8080", True, 300),
                    ],
                    "geonode-fast.example.net:8080": [
                        buildTestResult("geonode-fast.example.net:8080", True, 80),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(""),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(
                "geonode-slow.example.net:8080\n"
                "geonode-fast.example.net:8080\n",
            ),
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "geonode-fast.example.net:8080")
        self.assertEqual(
            service.rankedProxyList,
            ["geonode-fast.example.net:8080", "geonode-slow.example.net:8080"],
        )

    def testSearchReturnsNoneWhenBothDiscoveryProvidersFail(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(error=ProxyScrapeProxyError("down")),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(
                error=GeonodeFreeProxyListProxyError("down"),
            ),
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertIsNone(resultStr)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)

    def testSearchSavesWorkingGeonodeProxyWhenSaveConfigurationAllowsIt(
        self,
    ) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "geonode-one.example.net:8080": [
                        buildTestResult("geonode-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(""),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(
                "geonode-one.example.net:8080\n",
            ),
            keyValStoreProxyStr="custom-key-source",
            saveWorkingProxyBool=True,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()
        savedList = json.loads(keyValStoreProxy.setValueStr)

        self.assertEqual(resultStr, "geonode-one.example.net:8080")
        self.assertEqual(savedList, ["geonode-one.example.net:8080"])

    def testSearchDoesNotSaveWorkingGeonodeProxyWhenSaveDisabled(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "geonode-one.example.net:8080": [
                        buildTestResult("geonode-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(""),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(
                "geonode-one.example.net:8080\n",
            ),
            saveWorkingProxyBool=False,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "geonode-one.example.net:8080")
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueStr, "")

    def testSearchRecordsSuccessfulGeonodeFallbackUsageThroughRepo(self) -> None:
        usageHistoryRepo = FakeProxyUsageHistoryRepo()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "geonode-one.example.net:8080": [
                        buildTestResult("geonode-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(""),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(
                "geonode-one.example.net:8080\n",
            ),
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "geonode-one.example.net:8080")
        self.assertEqual(
            usageHistoryRepo.recordProxyUsageCallList[0][0],
            "geonode-one.example.net:8080",
        )
        self.assertEqual(
            usageHistoryRepo.recordProxyUsageCallList[0][1]["source"],
            PROXY_SOURCE_GEONODE_FREE_DISCOVERED_PROXY_STR,
        )

    def testGetHandlesCorruptedKeyValData(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(
                {"key": "stored-key", "exists": True, "value": "{broken-json"},
            ),
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-new.example.net:8080\n"),
        )

        resultStr = service.get()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")

    def testSearchReturnsWorkingProxyWhenKeyValSaveFails(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy(storedBool=False)
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                        buildTestResult("proxy-new.example.net:8080", True, 100),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-new.example.net:8080\n"),
            keyValStoreProxyStr="custom-key-source",
            saveWorkingProxyBool=True,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 2)

    def testBuildSavedProxyValueStrStopsBeforeKeyValValueLimit(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
        )

        valueStr = service.buildSavedProxyValueStr(
            [
                {"proxy": "192.0.2.10:1081"},
                {"proxy": "198.51.100.20:9090"},
                {"proxy": "203.0.113.30:1080"},
                {"proxy": "192.0.2.40:443"},
                {"proxy": "198.51.100.50:443"},
                {"proxy": "203.0.113.60:82"},
            ],
        )
        savedProxyList = json.loads(valueStr)

        self.assertLessEqual(len(valueStr), KEY_VAL_MAX_VALUE_LENGTH_INT)
        self.assertEqual(
            savedProxyList,
            [
                "192.0.2.10:1081",
                "198.51.100.20:9090",
                "203.0.113.30:1080",
                "192.0.2.40:443",
                "198.51.100.50:443",
            ],
        )

    def testSearchLimitsRankedAndSavedProxyCount(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-one.example.net:8080": [
                        buildTestResult("proxy-one.example.net:8080", True, 300),
                    ],
                    "proxy-two.example.net:8080": [
                        buildTestResult("proxy-two.example.net:8080", True, 100),
                    ],
                    "proxy-three.example.net:8080": [
                        buildTestResult("proxy-three.example.net:8080", True, 200),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "proxy-one.example.net:8080\n"
                "proxy-two.example.net:8080\n"
                "proxy-three.example.net:8080\n",
            ),
            proxyValidationSuccessCountInt=1,
            proxyResultCountInt=2,
            keyValStoreProxyStr="custom-key-source",
            saveWorkingProxyBool=True,
        )

        resultStr = service.search()
        savedProxyList = json.loads(keyValStoreProxy.setValueStr)

        self.assertEqual(resultStr, "proxy-two.example.net:8080")
        self.assertEqual(
            service.rankedProxyList,
            ["proxy-two.example.net:8080", "proxy-three.example.net:8080"],
        )
        self.assertEqual(
            savedProxyList,
            ["proxy-two.example.net:8080", "proxy-three.example.net:8080"],
        )

    def testGetCanSkipSavedProxyCache(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy(
            {
                "key": "stored-key",
                "exists": True,
                "value": '["saved-fast.example.net:8080"]',
            },
        )
        proxyScrapeProxy = FakeProxyScrapeProxy("proxy-new.example.net:8080\n")
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=proxyScrapeProxy,
            proxyValidationSuccessCountInt=1,
            useSavedProxyBool=False,
        )

        resultStr = service.get()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")
        self.assertNotIn(service.getKeyValProxyKey(), keyValStoreProxy.getKeyList)
        self.assertEqual(proxyScrapeProxy.fetchCallCountInt, 1)

    def testSearchCanSkipSavingWorkingProxyList(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult("proxy-new.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-new.example.net:8080\n"),
            proxyValidationSuccessCountInt=1,
            saveWorkingProxyBool=False,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "proxy-new.example.net:8080")
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueStr, "")

    def testCandidateShuffleAndLimitAreDeterministicWithSeed(self) -> None:
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxy-one.example.net:8080": [
                    buildTestResult("proxy-one.example.net:8080", True, 100),
                ],
                "proxy-two.example.net:8080": [
                    buildTestResult("proxy-two.example.net:8080", True, 100),
                ],
                "proxy-three.example.net:8080": [
                    buildTestResult("proxy-three.example.net:8080", True, 100),
                ],
            },
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "proxy-one.example.net:8080\n"
                "proxy-two.example.net:8080\n"
                "proxy-three.example.net:8080\n",
            ),
            proxyValidationSuccessCountInt=1,
            proxyShuffleCandidateBool=True,
            proxyRandomSeedInt=7,
            proxyCandidateLimitInt=2,
            proxyValidationWorkerCountInt=1,
        )

        service.search()

        self.assertEqual(
            healthCheckProxy.testCallList,
            ["proxy-three.example.net:8080", "proxy-one.example.net:8080"],
        )

    def testRandomSelectionModeUsesSeededWorkingProxyOrder(self) -> None:
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy({}),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            proxySelectionModeStr=PROXY_SELECTION_MODE_RANDOM_STR,
            proxyRandomSeedInt=42,
        )

        resultList = service.rankWorkingProxyList(
            [
                {"proxy": "proxy-one.example.net:8080", "averageTimingMs": 100},
                {"proxy": "proxy-two.example.net:8080", "averageTimingMs": 200},
                {"proxy": "proxy-three.example.net:8080", "averageTimingMs": 300},
            ],
        )

        self.assertEqual(
            [proxyDict["proxy"] for proxyDict in resultList],
            [
                "proxy-two.example.net:8080",
                "proxy-one.example.net:8080",
                "proxy-three.example.net:8080",
            ],
        )

    def testSearchHandlesTimeoutDuringProxyTesting(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-new.example.net:8080": [
                        buildTestResult(
                            "proxy-new.example.net:8080",
                            False,
                            None,
                            "TimeoutError",
                        ),
                    ],
                },
            ),
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-new.example.net:8080\n"),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        resultStr = service.search()

        self.assertIsNone(resultStr)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueStr, "")

    def testUpdateRequiresExplicitProxyListValue(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(keyValStoreProxy=keyValStoreProxy)

        with self.assertRaises(ValueError):
            service.update(None)

        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)

    def testUpdateRequiresNonEmptySaveTarget(self) -> None:
        service = ElasticIpPoolService(keyValStoreProxyStr="")

        with self.assertRaises(ValueError):
            service.update('["proxy-one.example.net:8080"]')

    def testDefaultKeyValSourceIsAValidSaveTarget(self) -> None:
        service = ElasticIpPoolService()

        self.assertTrue(service.hasWorkingProxySaveTarget())

    def testUpdateUsesCustomKeyValStoreProxySourceString(self) -> None:
        expectedKeyStr = hashStringValue("custom-key-source")
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = ElasticIpPoolService(
            keyValStoreProxy=keyValStoreProxy,
            keyValStoreProxyStr="custom-key-source",
        )

        resultStr = service.update('["proxy-one.example.net:8080"]')

        self.assertEqual(resultStr, '["proxy-one.example.net:8080"]')
        self.assertEqual(keyValStoreProxy.setKeyStr, expectedKeyStr)
        self.assertEqual(
            keyValStoreProxy.setValueStr,
            '["proxy-one.example.net:8080"]',
        )

    def testSearchRecordsSuccessfulProxyUsageThroughRepo(self) -> None:
        usageHistoryRepo = FakeProxyUsageHistoryRepo()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-one.example.net:8080": [
                        buildTestResult("proxy-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-one.example.net:8080\n"),
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyValidationSuccessCountInt=1,
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "proxy-one.example.net:8080")
        self.assertEqual(
            usageHistoryRepo.recordProxyUsageCallList[0][0],
            "proxy-one.example.net:8080",
        )
        self.assertEqual(
            usageHistoryRepo.recordProxyUsageCallList[0][1]["source"],
            PROXY_SOURCE_PROXYSCRAPE_DISCOVERED_PROXY_STR,
        )

    def testSearchChecksUsageHistoryOnceBeforeValidation(self) -> None:
        usageHistoryRepo = FakeProxyUsageHistoryRepo()
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(
                {
                    "proxy-one.example.net:8080": [
                        buildTestResult("proxy-one.example.net:8080", True, 90),
                    ],
                },
            ),
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy("proxy-one.example.net:8080\n"),
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyValidationSuccessCountInt=1,
        )

        service.search()

        self.assertEqual(
            usageHistoryRepo.isProxyDisabledCallList,
            ["proxy-one.example.net:8080"],
        )
        self.assertEqual(
            usageHistoryRepo.getProxyUsageCountCallList,
            ["proxy-one.example.net:8080"],
        )

    def testSearchSkipsAndDisablesProxyAtHistoricUsageLimit(self) -> None:
        usageHistoryRepo = FakeProxyUsageHistoryRepo(
            usageCountByProxyDict={
                "proxy-one.example.net:8080": MAX_PROXY_USAGE_COUNT_INT,
            },
        )
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxy-two.example.net:8080": [
                    buildTestResult("proxy-two.example.net:8080", True, 100),
                ],
            },
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "proxy-one.example.net:8080\nproxy-two.example.net:8080\n",
            ),
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyValidationSuccessCountInt=1,
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        resultStr = service.search()

        self.assertEqual(resultStr, "proxy-two.example.net:8080")
        self.assertEqual(healthCheckProxy.testCallList, ["proxy-two.example.net:8080"])
        self.assertIn(
            "proxy-one.example.net:8080",
            usageHistoryRepo.markProxyDisabledCallList,
        )

    def testSearchReturnsNoneWhenAllCandidatesFailedDisabledOrOverused(self) -> None:
        usageHistoryRepo = FakeProxyUsageHistoryRepo(
            usageCountByProxyDict={
                "proxy-two.example.net:8080": MAX_PROXY_USAGE_COUNT_INT,
            },
            disabledProxySet={"proxy-one.example.net:8080"},
        )
        healthCheckProxy = FakeElasticIpHealthCheckProxy(
            {
                "proxy-three.example.net:8080": [
                    buildTestResult(
                        "proxy-three.example.net:8080",
                        False,
                        None,
                        "timeout",
                    ),
                ],
            },
        )
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=FakeKeyValStoreProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "proxy-one.example.net:8080\n"
                "proxy-two.example.net:8080\n"
                "proxy-three.example.net:8080\n",
            ),
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyValidationSuccessCountInt=1,
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        resultStr = service.search()

        self.assertIsNone(resultStr)
        self.assertEqual(healthCheckProxy.testCallList, ["proxy-three.example.net:8080"])
        self.assertEqual(usageHistoryRepo.recordProxyUsageCallList, [])

    def testResultsKeepTheGivenOrderWhicheverCheckEndsFirst(self) -> None:
        proxyList = [f"proxy-{indexInt}.example.net:8080" for indexInt in range(4)]
        lastProxyCheckedEvent = threading.Event()

        class LastFirstHealthCheckProxy:
            def testProxy(self, proxyStr: str) -> dict:
                if proxyStr == proxyList[-1]:
                    lastProxyCheckedEvent.set()
                lastProxyCheckedEvent.wait(timeout=5)
                return buildTestResult(proxyStr, True, 100)

        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=LastFirstHealthCheckProxy(),
        )

        resultList = service.testProxyList(proxyList)

        self.assertEqual([resultDict["proxy"] for resultDict in resultList], proxyList)

    def testCandidatesAreCheckedSideBySideInEveryPass(self) -> None:
        proxyList = [f"proxy-{indexInt}.example.net:8080" for indexInt in range(4)]
        # Every answer waits for four running checks, so one after another would time out.
        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=FakeBarrierHealthCheckProxy(4),
            proxyValidationSuccessCountInt=2,
        )

        workingProxyList = service.validateProxyCandidateList(proxyList)

        self.assertEqual([proxyDict["proxy"] for proxyDict in workingProxyList], proxyList)
        self.assertEqual({proxyDict["successCount"] for proxyDict in workingProxyList}, {2})

    def testCachedProxiesAreCheckedSideBySide(self) -> None:
        savedProxyList = ["proxy-one.example.net:8080", "proxy-two.example.net:8080"]
        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=FakeBarrierHealthCheckProxy(2),
            keyValStoreProxy=FakeCacheKeyValStoreProxy(savedProxyList, "0"),
        )

        self.assertEqual(service.check(), savedProxyList[0])
        self.assertEqual(service.rankedProxyList, savedProxyList)

    def testWorkerCountLimitsSimultaneousChecks(self) -> None:
        lock = threading.Lock()
        runningCountList = [0]

        class CountingHealthCheckProxy:
            def testProxy(self, proxyStr: str) -> dict:
                with lock:
                    runningCountList.append(runningCountList[-1] + 1)
                time.sleep(0.01)
                with lock:
                    runningCountList.append(runningCountList[-1] - 1)
                return buildTestResult(proxyStr, True, 100)

        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=CountingHealthCheckProxy(),
            proxyValidationWorkerCountInt=3,
        )

        service.testProxyList([f"proxy-{indexInt}.example.net:8080" for indexInt in range(9)])

        self.assertEqual(max(runningCountList), 3)

    def testOneWorkerChecksInOrderInTheCallingThread(self) -> None:
        threadList = []

        class RecordingHealthCheckProxy(FakeElasticIpHealthCheckProxy):
            def testProxy(self, proxyStr: str) -> dict:
                threadList.append(threading.current_thread())
                return super().testProxy(proxyStr)

        proxyList = [f"proxy-{indexInt}.example.net:8080" for indexInt in range(3)]
        for workerCountInt in (1, 0, -4, None):
            with self.subTest(workerCountInt=workerCountInt):
                threadList.clear()
                service = self.buildOfflineService(
                    elasticIpHealthCheckProxy=RecordingHealthCheckProxy({}),
                    proxyValidationWorkerCountInt=workerCountInt,
                )
                service.testProxyList(proxyList)
                self.assertEqual(service.elasticIpHealthCheckProxy.testCallList, proxyList)
                self.assertEqual(set(threadList), {threading.current_thread()})

    def testWorkersSeeTheCallersContext(self) -> None:
        # The log library keeps its running timers in context variables.
        contextVariable: ContextVar[str] = ContextVar("contextVariable", default="lost")

        class ContextHealthCheckProxy:
            def testProxy(self, proxyStr: str) -> dict:
                return {"proxy": proxyStr, "context": contextVariable.get()}

        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=ContextHealthCheckProxy(),
        )
        token = contextVariable.set("kept")
        try:
            resultList = service.testProxyList(["a.example.net:80", "b.example.net:80"])
        finally:
            contextVariable.reset(token)

        self.assertEqual([resultDict["context"] for resultDict in resultList], ["kept"] * 2)

    def testWorkerErrorReachesTheCaller(self) -> None:
        class BrokenHealthCheckProxy:
            def testProxy(self, proxyStr: str) -> dict:
                raise RuntimeError(f"broken check for {proxyStr}")

        service = self.buildOfflineService(elasticIpHealthCheckProxy=BrokenHealthCheckProxy())

        with self.assertRaisesRegex(RuntimeError, "broken check for a.example.net:80"):
            service.testProxyList(["a.example.net:80", "b.example.net:80"])

    def testMalformedCachedAndProviderAddressesAreSkipped(self) -> None:
        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=FakeBarrierHealthCheckProxy(1),
            keyValStoreProxy=FakeCacheKeyValStoreProxy(["http://[broken"], "0"),
            proxyScrapeProxy=FakeProxyScrapeProxy(
                "http://[broken\n1.2.3.4:\u00b2\n999.1.1.1:80\nproxy-one.example.net:8080\n",
            ),
        )

        self.assertEqual(service.get(), "proxy-one.example.net:8080")
        self.assertEqual(service.rankedProxyList, ["proxy-one.example.net:8080"])

    def testCandidateLimitStopsHistoryReads(self) -> None:
        proxyList = [f"proxy-{indexInt}.example.net:8080" for indexInt in range(10)]
        usageHistoryRepo = FakeProxyUsageHistoryRepo(disabledProxySet={proxyList[0]})
        service = self.buildOfflineService(
            proxyUsageHistoryRepo=usageHistoryRepo,
            proxyCandidateLimitInt=2,
        )

        self.assertEqual(service.prepareProxyCandidateList(proxyList), proxyList[1:3])
        self.assertEqual(usageHistoryRepo.isProxyDisabledCallList, proxyList[:3])

    def testCacheHitReadsAnExistingCounterOnlyOnce(self) -> None:
        keyValStoreProxy = FakeCacheKeyValStoreProxy(["proxy-one.example.net:8080"], "12")
        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=FakeBarrierHealthCheckProxy(1),
            keyValStoreProxy=keyValStoreProxy,
        )

        self.assertEqual(service.check(), "proxy-one.example.net:8080")
        self.assertEqual(
            keyValStoreProxy.getKeyList,
            [service.getKeyValProxyKey(), service.getKeyValProxyTranslationCountKey()],
        )
        self.assertEqual(service.selectedProxyTranslationCountStateDict["count"], 12)
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)

    def testCounterCreatedDuringTheChecksIsNotOverwritten(self) -> None:
        keyValStoreProxy = FakeCacheKeyValStoreProxy(["proxy-one.example.net:8080"], None)

        class CounterCreatingHealthCheckProxy:
            def testProxy(self, proxyStr: str) -> dict:
                keyValStoreProxy.counterValueStr = "7"
                return buildTestResult(proxyStr, True, 100)

        service = self.buildOfflineService(
            elasticIpHealthCheckProxy=CounterCreatingHealthCheckProxy(),
            keyValStoreProxy=keyValStoreProxy,
        )

        self.assertEqual(service.check(), "proxy-one.example.net:8080")
        self.assertEqual(keyValStoreProxy.setValueCallCountInt, 0)
        self.assertEqual(service.selectedProxyTranslationCountStateDict["count"], 7)

    def buildOfflineService(self, **optionDict) -> ElasticIpPoolService:
        defaultDict = {
            "elasticIpHealthCheckProxy": FakeElasticIpHealthCheckProxy({}),
            "keyValStoreProxy": FakeKeyValStoreProxy(),
            "proxyScrapeProxy": FakeProxyScrapeProxy(),
            "geonodeFreeProxyListProxy": FakeGeonodeFreeProxyListProxy(),
            "proxyUsageHistoryRepo": FakeProxyUsageHistoryRepo(),
            "proxyValidationSuccessCountInt": 1,
            "envFilePathStr": "missing.env",
        }
        return ElasticIpPoolService(**{**defaultDict, **optionDict})

    @unittest.skip("Placeholder until Elastic IP pool selection rules are implemented.")
    def testGetAvailableResourceReturnsOnlyUsableResource(self) -> None:
        service = ElasticIpPoolService(
            ElasticIpPoolRepo(),
            ElasticIpHealthCheckProxy(),
            KeyValStoreProxy(),
        )

        resourceDict = service.getAvailableResource()

        self.assertIsNotNone(resourceDict)


class ElasticIpPoolServiceDefaultHealthCheckTest(unittest.TestCase):
    def testDefaultHealthCheckUsesTheServiceTimingLimit(self) -> None:
        service = ElasticIpPoolService(
            keyValStoreProxy=object(),
            proxyUsageHistoryRepo=object(),
            proxyMaxTimingMillisecondInt=500,
            envFilePathStr="missing.env",
        )

        self.assertEqual(service.elasticIpHealthCheckProxy.timeoutSecondFloat, 0.5)

    def testInjectedHealthCheckKeepsItsOwnTimeout(self) -> None:
        healthCheckProxy = ElasticIpHealthCheckProxy(timeoutMillisecondInt=1250)
        service = ElasticIpPoolService(
            elasticIpHealthCheckProxy=healthCheckProxy,
            keyValStoreProxy=object(),
            proxyUsageHistoryRepo=object(),
            proxyMaxTimingMillisecondInt=500,
            envFilePathStr="missing.env",
        )

        self.assertIs(service.elasticIpHealthCheckProxy, healthCheckProxy)
        self.assertEqual(healthCheckProxy.timeoutSecondFloat, 1.25)


if __name__ == "__main__":
    unittest.main()
