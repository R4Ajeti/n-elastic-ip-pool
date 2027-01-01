import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from n_proxy.core.constant.elastic_ip_pool_constant import (
    DEBUGGING_ENV_NAME_STR,
    LOGGER_LEVEL_ENV_NAME_STR,
)
from n_proxy.core.helper.string_hash_helper import hashStringValue
from n_proxy.core.service.verbose_elastic_ip_pool_service import VerboseElasticIpPoolService
from test.log_capture_helper import capturePackageLogs


class FakeKeyValStoreProxy:
    def __init__(self, storedBool: bool = True) -> None:
        self.valueStr = ""
        self.getKeyStr = ""
        self.getKeyList: list[str] = []
        self.setKeyStr = ""
        self.setValueStr = ""
        self.storedBool = storedBool

    def getValue(self, keyStr: str) -> dict:
        self.getKeyStr = keyStr
        self.getKeyList.append(keyStr)
        return {
            "key": keyStr,
            "exists": bool(self.valueStr),
            "value": self.valueStr or None,
            "status_code": 200,
        }

    def setValue(self, keyStr: str, valueStr: str) -> dict:
        self.setKeyStr = keyStr
        self.setValueStr = valueStr
        self.valueStr = valueStr
        return {
            "key": keyStr,
            "stored": self.storedBool,
            "value": valueStr,
            "response_value": valueStr,
            "status_code": 200 if self.storedBool else 500,
        }

    def buildGetUrl(self, keyStr: str) -> str:
        return f"https://example.com/get/{keyStr}"

    def buildSetUrl(self, keyStr: str, valueStr: str) -> str:
        return f"https://example.com/set/{keyStr}/{valueStr}"


class FakeProxyScrapeProxy:
    def __init__(self) -> None:
        self.fetchCountInt = 0

    def buildFetchUrl(self) -> str:
        return "https://proxy.example.test/?request=getproxies"

    def fetchProxyCandidateText(self) -> dict:
        self.fetchCountInt += 1
        return {
            "url": "https://proxy.example.test",
            "status_code": 200,
            "proxy_candidate_text": "proxy-one.example.net:8080\n",
        }


class FakeGeonodeFreeProxyListProxy:
    def buildFetchUrl(self) -> str:
        return "https://geonode.example.test/api/proxy-list?limit=500"

    def fetchProxyCandidateText(self) -> dict:
        return {
            "url": "https://geonode.example.test",
            "status_code": 200,
            "proxy_candidate_text": "",
        }


class FakeElasticIpHealthCheckProxy:
    def testProxy(self, proxyStr: str) -> dict:
        return {
            "proxy": proxyStr,
            "isWorking": False,
            "timingMs": None,
            "checkedAt": "2026-01-01T00:00:00Z",
            "error": "not_used",
            "statusCode": None,
        }


class FakeWorkingElasticIpHealthCheckProxy:
    def testProxy(self, proxyStr: str) -> dict:
        return {
            "proxy": proxyStr,
            "isWorking": True,
            "timingMs": 50,
            "checkedAt": "2026-01-01T00:00:00Z",
            "error": None,
            "statusCode": 200,
        }


class VerboseElasticIpPoolServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        environmentPatch = patch.dict("os.environ", {"LOGGER": "INFO", "DEBUGGING": ""})
        environmentPatch.start()
        self.addCleanup(environmentPatch.stop)

    def testFailedRunReportsTotalTimeOnceAndPreservesError(self) -> None:
        service = VerboseElasticIpPoolService(loggerLevelStr="INFO")
        with patch.object(
            service, "get", side_effect=RuntimeError("offline failure")
        ), capturePackageLogs() as printMock:
            with self.assertRaisesRegex(RuntimeError, "offline failure"):
                service.run()
        outputStr = "\n".join(call.args[0] for call in printMock.call_args_list)
        self.assertEqual(outputStr.count("Total run time:"), 1)
        self.assertRegex(outputStr.splitlines()[-1], r"Total run time: \d+\.\d{2} seconds operation=run$")

    def testInfoShowsWorkingCachedListWithoutIndividualTimings(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        keyValStoreProxy.valueStr = '["working.example.net:8080","failed.example.net:8080"]'
        healthCheckProxy = FakeWorkingElasticIpHealthCheckProxy()
        workingResultDict = healthCheckProxy.testProxy("working.example.net:8080")
        failedResultDict = FakeElasticIpHealthCheckProxy().testProxy("failed.example.net:8080")
        service = VerboseElasticIpPoolService(
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=healthCheckProxy,
            loggerLevelStr="INFO",
        )
        with patch.object(healthCheckProxy, "testProxy", side_effect=[workingResultDict, failedResultDict]), capturePackageLogs() as printMock:
            service.run()
        outputStr = "\n".join(" ".join(str(value) for value in call.args) for call in printMock.call_args_list)
        self.assertIn('[cache] working proxy list: ["working.example.net:8080"]', outputStr)
        self.assertNotIn('[run] working proxy list:', outputStr)
        self.assertNotIn('[run] selected proxy:', outputStr)
        self.assertNotIn('[run] validated proxy:', outputStr)
        workingOutputStr = "\n".join(
            lineStr for lineStr in outputStr.splitlines()
            if "[proxy-cache]" not in lineStr
        )
        self.assertNotIn('failed.example.net:8080', workingOutputStr)
        self.assertIn('state=stored-value', outputStr)
        self.assertNotIn('[validation] testing proxy:', outputStr)

    def testWarningAndErrorSuppressInfoAndDebug(self) -> None:
        for levelStr in ("WARNING", "ERROR", "CRITICAL", "30", "40", "50"):
            with self.subTest(level=levelStr):
                with patch.dict("os.environ", {"LOGGER": levelStr, "DEBUGGING": ""}):
                    service = VerboseElasticIpPoolService()
                with capturePackageLogs() as printMock:
                    service.logInfo("summary")
                    service.logDebug("details")
                printMock.assert_not_called()

    def testEveryLogLineHasPackagePrefixAndLevel(self) -> None:
        service = VerboseElasticIpPoolService(loggerLevelStr="DEBUG")
        with capturePackageLogs() as printMock:
            service.logInfo("[test] info")
            service.logDebug("[test] debug\nsecond line")
        lineList = [" ".join(str(value) for value in call.args)
                    for call in printMock.call_args_list]
        self.assertEqual(lineList, [
            "INFO | n-proxy | [test] info",
            "DEBUG | n-proxy | [test] debug",
            "DEBUG | n-proxy | second line",
        ])

    def testProxyListLogNeverIncludesCredentialsOrQuerySecrets(self) -> None:
        service = VerboseElasticIpPoolService()
        valueStr = service.redactProxyListValue([
            "http://sample-user:sample-password@proxy.example.net:8080/private?token=sample",
        ])
        self.assertEqual(valueStr, '["proxy.example.net:8080"]')

    def testRunDefaultsToInfoAndDoesNotSaveWhenNoneWork(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = VerboseElasticIpPoolService(
            keyValStoreProxyStr="custom-key-source",
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )
        expectedKeyStr = hashStringValue("custom-key-source")

        with capturePackageLogs() as printMock:
            resultStr = service.run()

        self.assertIsNone(resultStr)
        self.assertEqual(keyValStoreProxy.setKeyStr, "")
        self.assertEqual(keyValStoreProxy.getKeyList[0], expectedKeyStr)
        self.assertEqual(keyValStoreProxy.setValueStr, "")
        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertIn("[proxyscrape] returned proxy rows: 1", printedTextStr)
        self.assertIn("[candidate] valid proxy count: 1", printedTextStr)
        self.assertNotIn("[candidate] 1/1: proxy-one.example.net:8080", printedTextStr)
        self.assertNotIn("[validation] testing proxy: proxy-one.example.net:8080", printedTextStr)
        self.assertNotIn("[cache] usable saved proxy: none", printedTextStr)
        self.assertRegex(printedTextStr, r"\[discovery\] took \d+\.\d{3} seconds")
        self.assertRegex(printedTextStr, r"Total run time: \d+\.\d{2} seconds operation=run")

    def testRunInfoPrintsValidationPassSummaryWhenProxyKeepsWorking(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = VerboseElasticIpPoolService(
            keyValStoreProxyStr="custom-key-source",
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeWorkingElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            saveWorkingProxyBool=True,
        )

        with capturePackageLogs() as printMock:
            resultStr = service.run()

        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertEqual(resultStr, "proxy-one.example.net:8080")
        self.assertIn("[validation] first pass started", printedTextStr)
        self.assertIn("[validation] second pass started", printedTextStr)
        self.assertIn("[validation] third pass started", printedTextStr)
        self.assertIn(
            "[validation] first pass finished; passed=1",
            printedTextStr,
        )
        self.assertIn(
            "[validation] second pass finished; passed=1",
            printedTextStr,
        )
        self.assertIn(
            "[validation] third pass finished; passed=1",
            printedTextStr,
        )
        self.assertIn("[cache] stored proxy list:", printedTextStr)

    def testRunUsesWorkingSavedProxyWithoutDiscoveryOrSave(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        keyValStoreProxy.valueStr = '["saved-fast.example.net:8080"]'
        proxyScrapeProxy = FakeProxyScrapeProxy()
        service = VerboseElasticIpPoolService(
            keyValStoreProxyStr="custom-key-source",
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeWorkingElasticIpHealthCheckProxy(),
            proxyScrapeProxy=proxyScrapeProxy,
        )

        with capturePackageLogs() as printMock:
            resultStr = service.run()

        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertEqual(resultStr, "saved-fast.example.net:8080")
        self.assertEqual(service.finalValueStr, "saved-fast.example.net:8080")
        self.assertEqual(service.rankedProxyList, ["saved-fast.example.net:8080"])
        self.assertEqual(proxyScrapeProxy.fetchCountInt, 0)
        self.assertEqual(keyValStoreProxy.setValueStr, "")
        self.assertIn(
            "[cache] usable saved proxy: saved-fast.example.net:8080",
            printedTextStr,
        )
        self.assertIn("saved-fast.example.net:8080", printedTextStr)
        self.assertNotIn("[discovery] starting ProxyScrape search", printedTextStr)

    def testRepeatedRunClearsCachedProxyThatNoLongerWorks(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        keyValStoreProxy.valueStr = '["saved-fast.example.net:8080"]'
        service = VerboseElasticIpPoolService(
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeWorkingElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
        )

        with capturePackageLogs() as printMock:
            self.assertEqual(service.run(), "saved-fast.example.net:8080")
            self.assertEqual(service.rankedProxyList, ["saved-fast.example.net:8080"])

            printMock.reset_mock()
            service.elasticIpHealthCheckProxy = FakeElasticIpHealthCheckProxy()
            self.assertIsNone(service.run())

        outputStr = "\n".join(" ".join(map(str, call.args)) for call in printMock.call_args_list)
        self.assertIn("[run] selected proxy: none", outputStr)
        self.assertIn("[run] working proxy list: []", outputStr)
        self.assertNotIn("[cache] working proxy list:", outputStr)
        self.assertEqual(outputStr.count("Total run time:"), 1)
        self.assertIsNone(service.finalValueStr)
        self.assertEqual(service.rankedProxyList, [])
        self.assertEqual(service.rankedProxyDictList, [])

    def testRunReturnsWorkingProxyWhenCacheSaveFails(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy(storedBool=False)
        service = VerboseElasticIpPoolService(
            keyValStoreProxyStr="custom-key-source",
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeWorkingElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            saveWorkingProxyBool=True,
        )

        with capturePackageLogs() as printMock:
            resultStr = service.run()

        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertEqual(resultStr, "proxy-one.example.net:8080")
        self.assertIn("[cache] save skipped:", printedTextStr)
        self.assertIn("Proxy value was not stored in KeyVal.", printedTextStr)
        self.assertIn(
            "[run] selected proxy: proxy-one.example.net:8080",
            printedTextStr,
        )
        self.assertIn("proxy-one.example.net:8080", printedTextStr)

    def testRunDebugPrintsDetailedCandidateAndProxyTestLines(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        service = VerboseElasticIpPoolService(
            keyValStoreProxyStr="custom-key-source",
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
            loggerLevelStr="DEBUG",
        )

        with capturePackageLogs() as printMock:
            service.run()

        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertIn("[proxyscrape] request URL:", printedTextStr)
        self.assertIn("[candidate] 1/1: proxy-one.example.net:8080", printedTextStr)
        self.assertIn("[validation] testing proxy: proxy-one.example.net:8080", printedTextStr)
        self.assertIn("[validation] result:", printedTextStr)
        self.assertIn("proxy-one.example.net:8080", printedTextStr)

    def testRunUsesLoggerEnvironmentValue(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()

        with patch.dict("os.environ", {LOGGER_LEVEL_ENV_NAME_STR: "debug"}):
            service = VerboseElasticIpPoolService(
                keyValStoreProxyStr="custom-key-source",
                keyValStoreProxy=keyValStoreProxy,
                elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(),
                proxyScrapeProxy=FakeProxyScrapeProxy(),
                geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
            )

        with capturePackageLogs() as printMock:
            service.run()

        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertIn("[run] log level: DEBUG", printedTextStr)
        self.assertIn("[validation] testing proxy: proxy-one.example.net:8080", printedTextStr)
        self.assertIn("proxy-one.example.net:8080", printedTextStr)

    def testDebuggingEnvironmentValueOverridesLoggerEnvironmentValue(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()

        with patch.dict(
            "os.environ",
            {
                DEBUGGING_ENV_NAME_STR: "true",
                LOGGER_LEVEL_ENV_NAME_STR: "info",
            },
        ):
            service = VerboseElasticIpPoolService(
                keyValStoreProxyStr="custom-key-source",
                keyValStoreProxy=keyValStoreProxy,
                elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(),
                proxyScrapeProxy=FakeProxyScrapeProxy(),
                geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
            )

        self.assertEqual(service.loggerLevelStr, "DEBUG")

    def testCustomEnvFileSetsTheLoggerLevel(self) -> None:
        with (
            tempfile.TemporaryDirectory() as temporaryDirectoryStr,
            patch.dict("os.environ", {}, clear=True),
        ):
            envFilePath = Path(temporaryDirectoryStr) / "custom.env"
            envFilePath.write_text("LOGGER=ERROR\n", encoding="utf-8")
            service = VerboseElasticIpPoolService(envFilePathStr=str(envFilePath))

        self.assertEqual(service.loggerLevelStr, "ERROR")

    def testWorkerCountReachesThePoolService(self) -> None:
        service = VerboseElasticIpPoolService(proxyValidationWorkerCountInt=2)

        self.assertEqual(service.proxyValidationWorkerCountInt, 2)

    def testRunReadsTheCounterOnceAndStillLogsIt(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()
        proxyStr = "proxy-one.example.net:8080"
        service = VerboseElasticIpPoolService(
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeWorkingElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            loggerLevelStr="INFO",
        )
        cacheKeyStr = service.getKeyValProxyKey()
        counterKeyStr = service.getKeyValProxyTranslationCountKey()
        valueByKeyDict = {cacheKeyStr: json.dumps([proxyStr]), counterKeyStr: "12"}

        def getValue(keyStr: str) -> dict:
            keyValStoreProxy.getKeyList.append(keyStr)
            return {"exists": True, "value": valueByKeyDict[keyStr]}

        with patch.object(keyValStoreProxy, "getValue", getValue), capturePackageLogs() as printMock:
            self.assertEqual(service.run(), proxyStr)

        self.assertEqual(keyValStoreProxy.getKeyList, [cacheKeyStr, counterKeyStr])
        outputStr = "\n".join(call.args[0] for call in printMock.call_args_list)
        self.assertIn(
            f"[translation-count] key={counterKeyStr} count=12 source=keyval event=read "
            f"proxy={proxyStr} scope=pool",
            outputStr,
        )

    def testRunFallsBackToInfoForInvalidExplicitLoggerLevel(self) -> None:
        keyValStoreProxy = FakeKeyValStoreProxy()

        service = VerboseElasticIpPoolService(
            keyValStoreProxyStr="custom-key-source",
            keyValStoreProxy=keyValStoreProxy,
            elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(),
            proxyScrapeProxy=FakeProxyScrapeProxy(),
            geonodeFreeProxyListProxy=FakeGeonodeFreeProxyListProxy(),
            loggerLevelStr="trace",
        )

        with capturePackageLogs() as printMock:
            service.run()

        printedTextStr = "\n".join(
            " ".join(str(arg) for arg in call.args)
            for call in printMock.call_args_list
        )
        self.assertIn("[run] log level: INFO", printedTextStr)
        self.assertNotIn("[validation] testing proxy: proxy-one.example.net:8080", printedTextStr)


class MinimalKeyValStoreProxy:
    """Only the two methods the base service calls on a store."""

    def __init__(self) -> None:
        self.valueByKeyDict: dict[str, str] = {}

    def getValue(self, keyStr: str) -> dict:
        valueStr = self.valueByKeyDict.get(keyStr)
        return {"key": keyStr, "exists": valueStr is not None, "value": valueStr}

    def setValue(self, keyStr: str, valueStr: str) -> dict:
        self.valueByKeyDict[keyStr] = valueStr
        return {"key": keyStr, "stored": True, "value": valueStr}


class SingleCandidateProviderProxy:
    def fetchProxyCandidateText(self) -> dict:
        return {
            "status_code": 200,
            "proxy_candidate_text": "proxy-one.example.net:8080\n",
        }


class AlwaysWorkingHealthCheckProxy:
    def testProxy(self, proxyStr: str) -> dict:
        return {
            "proxy": proxyStr,
            "isWorking": True,
            "timingMs": 50,
            "checkedAt": "2026-01-01T00:00:00Z",
            "error": None,
            "statusCode": 200,
        }


class UnusedProxyUsageHistoryRepo:
    def isProxyDisabled(self, proxyStr: str) -> bool:
        return False

    def getProxyUsageCount(self, proxyStr: str) -> int:
        return 0

    def recordProxyUsage(self, proxyStr: str, usageRecordDict: dict | None = None) -> dict:
        return {"usage_count": 1}

    def markProxyDisabled(self, proxyStr: str) -> dict:
        return {}


class VerboseElasticIpPoolServiceMinimalStoreTest(unittest.TestCase):
    def testStoreWithoutUrlBuildersStillSavesTheProxyList(self) -> None:
        keyValStoreProxy = MinimalKeyValStoreProxy()
        service = VerboseElasticIpPoolService(
            keyValStoreProxy=keyValStoreProxy,
            proxyScrapeProxy=SingleCandidateProviderProxy(),
            geonodeFreeProxyListProxy=SingleCandidateProviderProxy(),
            elasticIpHealthCheckProxy=AlwaysWorkingHealthCheckProxy(),
            proxyUsageHistoryRepo=UnusedProxyUsageHistoryRepo(),
            proxyValidationSuccessCountInt=1,
            envFilePathStr="missing.env",
            loggerLevelStr="ERROR",
        )

        service.run()

        self.assertIn("proxy-one.example.net:8080", str(service.finalValueStr))
        self.assertIsNotNone(
            keyValStoreProxy.valueByKeyDict.get(service.getKeyValProxyKey()),
        )


if __name__ == "__main__":
    unittest.main()
