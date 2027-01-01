import json
import random
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from itertools import islice
from json import JSONDecodeError

from n_proxy.core.constant.elastic_ip_pool_constant import (
    DEFAULT_PROXY_CANDIDATE_LIMIT_INT,
    DEFAULT_PROXY_RELEASE_CHANNEL_STR,
    DEFAULT_PROXY_RESULT_COUNT_INT,
    DEFAULT_PROXY_SAVE_WORKING_PROXY_BOOL,
    DEFAULT_PROXY_SELECTION_MODE_STR,
    DEFAULT_PROXY_SHUFFLE_CANDIDATE_BOOL,
    DEFAULT_PROXY_USE_SAVED_PROXY_BOOL,
    DEFAULT_KEY_VAL_PROXY_TRANSLATION_COUNT_KEY_STR,
    DEFAULT_PROXY_TRANSLATION_MAX_USE_COUNT_INT,
    DEFAULT_PROXY_TRANSLATION_MIN_HEALTH_COUNT_INT,
    KEY_VAL_PROXY_TRANSLATION_COUNT_KEY_ENV_NAME_STR,
    KEY_VAL_PROXY_TRANSLATION_COUNT_VARIABLE_NAME_STR,
    PROXY_TRANSLATION_MAX_USE_COUNT_ENV_NAME_STR,
    PROXY_TRANSLATION_MIN_HEALTH_COUNT_ENV_NAME_STR,
    KEY_VAL_MAX_SAVED_PROXY_COUNT_INT,
    KEY_VAL_MAX_VALUE_LENGTH_INT,
    KEY_VAL_DUMMY_PROXY_KEY_STR,
    KEY_VAL_DUMMY_PROXY_VALUE_STR,
    MAX_PROXY_USAGE_COUNT_INT,
    PROXY_SOURCE_GEONODE_FREE_DISCOVERED_PROXY_STR,
    PROXY_SOURCE_PROXYSCRAPE_DISCOVERED_PROXY_STR,
    PROXY_SOURCE_SAVED_PROXY_STR,
    PROXY_SELECTION_MODE_RANDOM_STR,
    PROXY_MAX_TIMING_MILLISECOND_INT,
    PROXY_VALIDATION_SUCCESS_COUNT_INT,
    PROXY_VALIDATION_WORKER_COUNT_INT,
)
from n_proxy.core.helper.proxy_address_format_helper import normalizeProxyAddress
from n_proxy.core.helper.env_value_helper import getEnvIntValue, getEnvValue
from n_proxy.core.helper.string_hash_helper import hashStringValue
from n_proxy.core.proxy.elastic_ip_health_check_proxy import ElasticIpHealthCheckProxy
from n_proxy.core.proxy.geonode_free_proxy_list_proxy import (
    GeonodeFreeProxyListProxy,
    GeonodeFreeProxyListProxyError,
)
from n_proxy.core.proxy.key_val_store_proxy import KeyValStoreProxy, KeyValStoreProxyError
from n_proxy.core.proxy.proxy_scrape_proxy import ProxyScrapeProxy, ProxyScrapeProxyError
from n_proxy.core.repo.elastic_ip_pool_repo import ElasticIpPoolRepo
from n_proxy.core.repo.firebase_proxy_usage_history_repo import (
    FirebaseProxyUsageHistoryRepo,
)


class ElasticIpPoolService:
    """Service for Elastic IP pool business rules."""

    def __init__(
        self,
        elasticIpPoolRepo: ElasticIpPoolRepo | None = None,
        elasticIpHealthCheckProxy: ElasticIpHealthCheckProxy | None = None,
        keyValStoreProxy: KeyValStoreProxy | None = None,
        proxyScrapeProxy: ProxyScrapeProxy | None = None,
        geonodeFreeProxyListProxy: GeonodeFreeProxyListProxy | None = None,
        proxyUsageHistoryRepo: FirebaseProxyUsageHistoryRepo | None = None,
        keyValStoreProxyStr: str = KEY_VAL_DUMMY_PROXY_KEY_STR,
        dummyProxyValueStr: str = KEY_VAL_DUMMY_PROXY_VALUE_STR,
        proxyValidationSuccessCountInt: int = PROXY_VALIDATION_SUCCESS_COUNT_INT,
        proxyMaxTimingMillisecondInt: int = PROXY_MAX_TIMING_MILLISECOND_INT,
        proxySelectionModeStr: str = DEFAULT_PROXY_SELECTION_MODE_STR,
        proxyResultCountInt: int = DEFAULT_PROXY_RESULT_COUNT_INT,
        proxyCandidateLimitInt: int = DEFAULT_PROXY_CANDIDATE_LIMIT_INT,
        proxyShuffleCandidateBool: bool = DEFAULT_PROXY_SHUFFLE_CANDIDATE_BOOL,
        proxyRandomSeedInt: int | None = None,
        maxProxyUsageCountInt: int = MAX_PROXY_USAGE_COUNT_INT,
        useSavedProxyBool: bool = DEFAULT_PROXY_USE_SAVED_PROXY_BOOL,
        saveWorkingProxyBool: bool = DEFAULT_PROXY_SAVE_WORKING_PROXY_BOOL,
        releaseChannelStr: str = DEFAULT_PROXY_RELEASE_CHANNEL_STR,
        keyValProxyTranslationCountKeyStr: str | None = None,
        proxyTranslationMaxUseCountInt: int | None = None,
        proxyTranslationMinHealthCountInt: int | None = None,
        envFilePathStr: str = ".env",
        proxyValidationWorkerCountInt: int = PROXY_VALIDATION_WORKER_COUNT_INT,
    ) -> None:
        self.elasticIpPoolRepo = elasticIpPoolRepo or ElasticIpPoolRepo()
        self.proxyUsageHistoryRepo = (
            proxyUsageHistoryRepo or FirebaseProxyUsageHistoryRepo()
        )
        self.proxyMaxTimingMillisecondInt = max(
            1,
            int(proxyMaxTimingMillisecondInt or 1),
        )
        # A check that the service creates gives up at the service's own limit.
        self.elasticIpHealthCheckProxy = (
            elasticIpHealthCheckProxy
            or ElasticIpHealthCheckProxy(
                timeoutMillisecondInt=self.proxyMaxTimingMillisecondInt,
            )
        )
        self.hasInjectedKeyValStoreProxyBool = keyValStoreProxy is not None
        self.keyValStoreProxy = keyValStoreProxy or KeyValStoreProxy()
        self.proxyScrapeProxy = proxyScrapeProxy or ProxyScrapeProxy()
        self.geonodeFreeProxyListProxy = (
            geonodeFreeProxyListProxy or GeonodeFreeProxyListProxy()
        )
        self.keyValStoreProxyStr = keyValStoreProxyStr
        self.dummyProxyValueStr = dummyProxyValueStr
        self.proxyValidationSuccessCountInt = max(
            1,
            int(proxyValidationSuccessCountInt or 1),
        )
        self.proxyValidationWorkerCountInt = max(
            1,
            int(proxyValidationWorkerCountInt or 1),
        )
        self.proxySelectionModeStr = self.normalizeProxySelectionMode(
            proxySelectionModeStr,
        )
        self.proxyResultCountInt = max(0, int(proxyResultCountInt or 0))
        self.proxyCandidateLimitInt = max(0, int(proxyCandidateLimitInt or 0))
        self.proxyShuffleCandidateBool = bool(proxyShuffleCandidateBool)
        self.proxyRandomSeedInt = proxyRandomSeedInt
        self.proxyRandom = random.Random(proxyRandomSeedInt)
        self.maxProxyUsageCountInt = max(1, int(maxProxyUsageCountInt or 1))
        self.useSavedProxyBool = bool(useSavedProxyBool)
        self.saveWorkingProxyBool = bool(saveWorkingProxyBool)
        self.releaseChannelStr = str(
            releaseChannelStr or DEFAULT_PROXY_RELEASE_CHANNEL_STR,
        ).lower()
        self.rankedProxyDictList: list[dict] | None = None
        self.rankedProxyList: list[str] | None = None
        self.keyValProxyTranslationCountKeyStr = str(
            keyValProxyTranslationCountKeyStr
            if keyValProxyTranslationCountKeyStr is not None
            else getEnvValue(
                KEY_VAL_PROXY_TRANSLATION_COUNT_KEY_ENV_NAME_STR,
                DEFAULT_KEY_VAL_PROXY_TRANSLATION_COUNT_KEY_STR,
                envFilePathStr,
            )
        ).strip() or DEFAULT_KEY_VAL_PROXY_TRANSLATION_COUNT_KEY_STR
        self.proxyTranslationMaxUseCountInt = (
            proxyTranslationMaxUseCountInt
            if proxyTranslationMaxUseCountInt is not None
            else getEnvIntValue(
                PROXY_TRANSLATION_MAX_USE_COUNT_ENV_NAME_STR,
                DEFAULT_PROXY_TRANSLATION_MAX_USE_COUNT_INT,
                envFilePathStr,
            )
        )
        self.proxyTranslationMinHealthCountInt = (
            proxyTranslationMinHealthCountInt
            if proxyTranslationMinHealthCountInt is not None
            else getEnvIntValue(
                PROXY_TRANSLATION_MIN_HEALTH_COUNT_ENV_NAME_STR,
                DEFAULT_PROXY_TRANSLATION_MIN_HEALTH_COUNT_INT,
                envFilePathStr,
            )
        )
        if self.proxyTranslationMaxUseCountInt <= 0:
            self.proxyTranslationMaxUseCountInt = DEFAULT_PROXY_TRANSLATION_MAX_USE_COUNT_INT
        if self.proxyTranslationMinHealthCountInt >= 0:
            self.proxyTranslationMinHealthCountInt = DEFAULT_PROXY_TRANSLATION_MIN_HEALTH_COUNT_INT
        self.proxyTranslationCountByKeyDict: dict[str, int] = {}
        self.unsavedProxyTranslationKeySet: set[str] = set()
        self.selectedProxyTranslationCountStateDict: dict | None = None

    def get(self) -> str | None:
        if self.useSavedProxyBool:
            storedProxyValueStr = self.check()
            if storedProxyValueStr:
                return storedProxyValueStr

        return self.search()

    def check(self) -> str | None:
        # Previous results are not usable until this lookup validates them again.
        self.rankedProxyDictList = []
        self.rankedProxyList = []
        keyValKeyStr = self.getKeyValProxyKey()
        try:
            resultDict = self.keyValStoreProxy.getValue(keyValKeyStr)
        except KeyValStoreProxyError:
            self.onSavedProxyValueRead(keyValKeyStr, None)
            return None

        self.onSavedProxyValueRead(keyValKeyStr, resultDict)
        if not resultDict.get("exists") or not resultDict.get("value"):
            return None

        savedProxyList = self.parseSavedProxyList(str(resultDict["value"]))
        if not savedProxyList:
            return None

        translationCountStateDict = self.readProxyTranslationCountState(
            str(savedProxyList[0]["proxy"]),
        )
        if self.isProxyTranslationLimitReached(translationCountStateDict["count"]):
            return None

        allowedProxyList = [
            str(savedProxyDict["proxy"])
            for savedProxyDict in savedProxyList
            if self.isProxyHistoryUsageAllowed(str(savedProxyDict["proxy"]))
        ]
        workingProxyList = [
            self.buildWorkingProxyRecord(
                str(testResultDict["proxy"]),
                [self.getTimingMsInt(testResultDict)],
                str(testResultDict["checkedAt"]),
            )
            for testResultDict in self.testProxyList(allowedProxyList)
            if self.isProxyTestResultUsable(testResultDict)
        ]

        self.rankedProxyDictList = self.limitWorkingProxyList(
            self.rankWorkingProxyList(workingProxyList),
        )
        if not self.rankedProxyDictList:
            return None

        self.rankedProxyList = [
            str(proxyDict["proxy"])
            for proxyDict in self.rankedProxyDictList
        ]

        selectedProxyDict = self.rankedProxyDictList[0]
        selectedProxyStr = str(selectedProxyDict["proxy"])
        if translationCountStateDict["source"] == "missing":
            # Another process may have created the counter during the checks above.
            translationCountStateDict = self.ensureProxyTranslationCount(
                selectedProxyStr,
            )
        self.selectedProxyTranslationCountStateDict = translationCountStateDict
        self.recordSuccessfulProxyUsage(
            selectedProxyStr,
            self.buildProxyUsageRecord(selectedProxyDict, PROXY_SOURCE_SAVED_PROXY_STR),
        )

        return selectedProxyStr

    def onSavedProxyValueRead(self, keyStr: str, resultDict: dict | None) -> None:
        return None

    def search(self) -> str | None:
        self.rankedProxyDictList = []
        self.rankedProxyList = []
        proxyScrapeResultStr = self.searchProviderProxyCandidateList(
            PROXY_SOURCE_PROXYSCRAPE_DISCOVERED_PROXY_STR,
            self.fetchProxyScrapeCandidateText(),
        )
        if proxyScrapeResultStr:
            return proxyScrapeResultStr

        return self.searchProviderProxyCandidateList(
            PROXY_SOURCE_GEONODE_FREE_DISCOVERED_PROXY_STR,
            self.fetchGeonodeFreeProxyCandidateText(),
        )

    def searchProviderProxyCandidateList(
        self,
        sourceNameStr: str,
        proxyCandidateTextStr: str,
    ) -> str | None:
        self.rankedProxyDictList = []
        self.rankedProxyList = []
        proxyCandidateList = self.parseProxyCandidateList(proxyCandidateTextStr)
        if not proxyCandidateList:
            return None

        workingProxyList = self.validateProxyCandidateList(
            proxyCandidateList,
            proxyUsagePrecheckedBool=True,
        )
        self.rankedProxyDictList = self.limitWorkingProxyList(
            self.rankWorkingProxyList(workingProxyList),
        )
        if not self.rankedProxyDictList:
            return None

        self.rankedProxyList = [
            str(proxyDict["proxy"])
            for proxyDict in self.rankedProxyDictList
        ]
        selectedProxyDict = self.rankedProxyDictList[0]
        selectedProxyStr = str(selectedProxyDict["proxy"])

        # Only a successful fresh discovery starts a new translation cycle.
        self.selectedProxyTranslationCountStateDict = self.resetProxyTranslationCount(
            selectedProxyStr,
        )

        if self.shouldSaveWorkingProxyList():
            try:
                self.saveWorkingProxyList(self.rankedProxyDictList)
            except (KeyValStoreProxyError, RuntimeError) as error:
                self.onWorkingProxySaveFailure(error)
        else:
            self.onWorkingProxySaveSkipped()

        self.recordSuccessfulProxyUsage(
            selectedProxyStr,
            self.buildProxyUsageRecord(selectedProxyDict, sourceNameStr),
        )

        return selectedProxyStr

    def update(self, valueStr: str) -> str:
        if valueStr is None:
            raise ValueError("valueStr is required before saving to KeyVal.")

        if not self.hasWorkingProxySaveTarget():
            raise ValueError(
                "A non-empty keyValStoreProxyStr or keyValStoreProxy is required "
                "before saving to KeyVal.",
            )

        keyValKeyStr = self.getKeyValProxyKey()
        resultDict = self.keyValStoreProxy.setValue(
            keyValKeyStr,
            valueStr,
        )

        if not resultDict.get("stored"):
            raise RuntimeError("Proxy value was not stored in KeyVal.")

        return str(resultDict.get("value") or valueStr)

    def fetchProxyCandidateText(self) -> str:
        return self.fetchProxyScrapeCandidateText()

    def fetchProxyScrapeCandidateText(self) -> str:
        try:
            resultDict = self.proxyScrapeProxy.fetchProxyCandidateText()
        except ProxyScrapeProxyError:
            return ""

        statusCodeInt = int(resultDict.get("status_code") or 0)
        if statusCodeInt < 200 or statusCodeInt >= 300:
            return ""

        return str(resultDict.get("proxy_candidate_text") or "")

    def fetchGeonodeFreeProxyCandidateText(self) -> str:
        try:
            resultDict = self.geonodeFreeProxyListProxy.fetchProxyCandidateText()
        except GeonodeFreeProxyListProxyError:
            return ""

        statusCodeInt = int(resultDict.get("status_code") or 0)
        if statusCodeInt < 200 or statusCodeInt >= 300:
            return ""

        return str(resultDict.get("proxy_candidate_text") or "")

    def parseProxyCandidateList(self, proxyCandidateTextStr: str) -> list[str]:
        proxyCandidateList = []
        seenProxySet = set()

        for lineStr in proxyCandidateTextStr.splitlines():
            normalizedProxyStr = normalizeProxyAddress(lineStr)
            if not normalizedProxyStr or normalizedProxyStr in seenProxySet:
                continue

            seenProxySet.add(normalizedProxyStr)
            proxyCandidateList.append(normalizedProxyStr)

        return self.prepareProxyCandidateList(proxyCandidateList)

    def prepareProxyCandidateList(self, proxyCandidateList: list[str]) -> list[str]:
        preparedProxyCandidateList = list(proxyCandidateList)

        if self.proxyShuffleCandidateBool:
            self.proxyRandom.shuffle(preparedProxyCandidateList)

        allowedProxyIterator = (
            proxyStr
            for proxyStr in preparedProxyCandidateList
            if self.isProxyHistoryUsageAllowed(proxyStr)
        )
        # Each history check may be a remote read, so stop once the limit is filled.
        return list(islice(allowedProxyIterator, self.proxyCandidateLimitInt or None))

    def parseSavedProxyList(self, savedValueStr: str) -> list[dict]:
        try:
            savedValue = json.loads(savedValueStr)
        except (JSONDecodeError, TypeError):
            return self.normalizeSavedProxyList(savedValueStr)

        return self.normalizeSavedProxyList(savedValue)

    def normalizeSavedProxyList(self, savedValue) -> list[dict]:
        if isinstance(savedValue, str):
            normalizedProxyStr = normalizeProxyAddress(savedValue)
            if not normalizedProxyStr:
                return []
            return [{"proxy": normalizedProxyStr}]

        if isinstance(savedValue, dict):
            normalizedProxyStr = normalizeProxyAddress(str(savedValue.get("proxy", "")))
            if not normalizedProxyStr:
                return []
            return [{**savedValue, "proxy": normalizedProxyStr}]

        if not isinstance(savedValue, list):
            return []

        proxyList = []
        seenProxySet = set()
        for savedProxy in savedValue:
            normalizedProxyList = self.normalizeSavedProxyList(savedProxy)
            if not normalizedProxyList:
                continue

            normalizedProxyDict = normalizedProxyList[0]
            proxyStr = str(normalizedProxyDict["proxy"])
            if proxyStr in seenProxySet:
                continue

            seenProxySet.add(proxyStr)
            proxyList.append(normalizedProxyDict)

        return proxyList

    def validateProxyCandidateList(
        self,
        proxyCandidateList: list[str],
        proxyUsagePrecheckedBool: bool = False,
    ) -> list[dict]:
        proxyCheckByProxyDict = {
            proxyStr: {
                "proxy": proxyStr,
                "timingMsList": [],
                "lastCheckedAt": "",
            }
            for proxyStr in proxyCandidateList
            if proxyUsagePrecheckedBool or self.isProxyHistoryUsageAllowed(proxyStr)
        }

        for passNumberInt in range(1, self.proxyValidationSuccessCountInt + 1):
            if not proxyCheckByProxyDict:
                break

            self.onProxyValidationPassStart(passNumberInt)
            nextProxyCheckByProxyDict = {}

            for proxyCheckDict, testResultDict in zip(
                proxyCheckByProxyDict.values(),
                self.testProxyList(list(proxyCheckByProxyDict)),
                strict=True,
            ):
                if not self.isProxyTestResultUsable(testResultDict):
                    continue

                normalizedProxyStr = str(testResultDict["proxy"])
                proxyCheckDict["proxy"] = normalizedProxyStr
                proxyCheckDict["timingMsList"].append(self.getTimingMsInt(testResultDict))
                proxyCheckDict["lastCheckedAt"] = str(testResultDict["checkedAt"])
                nextProxyCheckByProxyDict[normalizedProxyStr] = proxyCheckDict

            self.onProxyValidationPassFinish(
                passNumberInt,
                len(nextProxyCheckByProxyDict),
            )
            proxyCheckByProxyDict = nextProxyCheckByProxyDict

        return [
            self.buildWorkingProxyRecord(
                str(proxyCheckDict["proxy"]),
                list(proxyCheckDict["timingMsList"]),
                str(proxyCheckDict["lastCheckedAt"]),
            )
            for proxyCheckDict in proxyCheckByProxyDict.values()
            if len(proxyCheckDict["timingMsList"]) >= self.proxyValidationSuccessCountInt
        ]

    def onProxyValidationPassStart(self, passNumberInt: int) -> None:
        return None

    def onProxyValidationPassFinish(
        self,
        passNumberInt: int,
        passedProxyCountInt: int,
    ) -> None:
        return None

    def retestProxyUntilReady(self, proxyCheckDict: dict) -> dict | None:
        while len(proxyCheckDict["timingMsList"]) < self.proxyValidationSuccessCountInt:
            testResultDict = self.testProxy(str(proxyCheckDict["proxy"]))
            if not self.isProxyTestResultUsable(testResultDict):
                return None

            proxyCheckDict["timingMsList"].append(self.getTimingMsInt(testResultDict))
            proxyCheckDict["lastCheckedAt"] = str(testResultDict["checkedAt"])

        return proxyCheckDict

    def testProxyList(self, proxyList: list[str]) -> list[dict]:
        """Test proxies side by side and return their results in the given order.

        ``testProxy`` and the health check then run in worker threads, so replacements
        for them must be thread-safe. One worker tests in the calling thread instead.
        """
        workerCountInt = min(self.proxyValidationWorkerCountInt, len(proxyList))
        if workerCountInt <= 1:
            return [self.testProxy(proxyStr) for proxyStr in proxyList]

        # Each worker gets the caller's context, which holds the running log timers.
        contextList = [copy_context() for _ in proxyList]
        with ThreadPoolExecutor(
            max_workers=workerCountInt,
            thread_name_prefix="proxy-validation",
        ) as executor:
            return list(
                executor.map(
                    lambda context, proxyStr: context.run(self.testProxy, proxyStr),
                    contextList,
                    proxyList,
                ),
            )

    def testProxy(self, proxyStr: str) -> dict:
        return self.elasticIpHealthCheckProxy.testProxy(proxyStr)

    def isProxyTestResultUsable(self, testResultDict: dict) -> bool:
        if not testResultDict.get("isWorking"):
            return False

        return self.getTimingMsInt(testResultDict) <= self.proxyMaxTimingMillisecondInt

    def isProxyUsageAllowed(self, proxyStr: str) -> bool:
        if self.isProxyTranslationLimitReached(self.readProxyTranslationCountState(proxyStr)["count"]):
            return False

        return self.isProxyHistoryUsageAllowed(proxyStr)

    def isProxyHistoryUsageAllowed(self, proxyStr: str) -> bool:
        """Check per-resource history independently of the pool's translation cycle."""
        try:
            if self.proxyUsageHistoryRepo.isProxyDisabled(proxyStr):
                return False

            usageCountInt = self.proxyUsageHistoryRepo.getProxyUsageCount(proxyStr)
        except Exception as error:
            self.onProxyUsageHistoryFailure(error)
            return True

        if usageCountInt >= self.maxProxyUsageCountInt:
            self.markProxyUsageDisabled(proxyStr)
            return False

        return True

    def getKeyValProxyTranslationCountKey(self, proxyStr: str | None = None) -> str:
        """Return one stable pool key, derived only from the variable name.

        The optional proxy argument preserves existing callers and validation;
        neither its address nor configured namespace values affect this key.
        """
        if proxyStr is not None and not normalizeProxyAddress(proxyStr):
            raise ValueError("A valid proxy address is required for translation feedback.")
        return hashStringValue(KEY_VAL_PROXY_TRANSLATION_COUNT_VARIABLE_NAME_STR)

    def getProxyTranslationCount(self, proxyStr: str) -> int:
        return self.getProxyTranslationCountState(proxyStr)["count"]

    def getProxyTranslationCountState(self, proxyStr: str) -> dict:
        """Get a counter, creating and verifying zero immediately if absent."""
        return self.ensureProxyTranslationCount(proxyStr)

    def readProxyTranslationCountState(self, proxyStr: str) -> dict:
        """Observe counter state without writes for eligibility and verification."""
        keyStr = self.getKeyValProxyTranslationCountKey(proxyStr)
        localCountInt = self.proxyTranslationCountByKeyDict.get(keyStr, 0)
        if keyStr in self.unsavedProxyTranslationKeySet or not (
            self.useSavedProxyBool or self.saveWorkingProxyBool
        ):
            return {"key": keyStr, "count": localCountInt, "source": "local"}
        try:
            resultDict = self.keyValStoreProxy.getValue(keyStr)
            value = resultDict.get("value")
            missingBool = not resultDict.get("exists") or value is None or (
                isinstance(value, str) and value.strip().lower() in {"", "null"}
            )
            countInt = 0 if missingBool else int(value)
        except (KeyValStoreProxyError, TypeError, ValueError, KeyError) as error:
            self.onProxyTranslationCountFailure(error)
            return {"key": keyStr, "count": localCountInt, "source": "local-fallback"}
        self.proxyTranslationCountByKeyDict[keyStr] = countInt
        return {
            "key": keyStr,
            "count": countInt,
            "source": "missing" if missingBool else "keyval",
        }

    def ensureProxyTranslationCount(self, proxyStr: str) -> dict:
        """Initialize a confirmed absent/null counter, preserving existing values."""
        stateDict = self.readProxyTranslationCountState(proxyStr)
        if stateDict["source"] != "missing" or not (
            self.saveWorkingProxyBool and self.hasWorkingProxySaveTarget()
        ):
            return stateDict
        self.saveProxyTranslationCount(proxyStr, 0)
        return self.verifyProxyTranslationCount(proxyStr)

    def verifyProxyTranslationCount(self, proxyStr: str) -> dict:
        """Read a saved counter back; keep local progress if it is not available."""
        keyStr = self.getKeyValProxyTranslationCountKey(proxyStr)
        localCountInt = self.proxyTranslationCountByKeyDict.get(keyStr, 0)
        stateDict = self.readProxyTranslationCountState(proxyStr)
        if stateDict["source"] in {"missing", "local-fallback"}:
            self.proxyTranslationCountByKeyDict[keyStr] = localCountInt
            self.unsavedProxyTranslationKeySet.add(keyStr)
            self.onProxyTranslationCountFailure(
                KeyValStoreProxyError("Translation count could not be verified in KeyVal."),
            )
            return {"key": keyStr, "count": localCountInt, "source": "local"}
        # A valid newer stored value is authoritative; never overwrite it just
        # because another worker may have updated the counter after our write.
        return stateDict

    def isProxyTranslationLimitReached(self, countInt: int) -> bool:
        return (
            countInt >= self.proxyTranslationMaxUseCountInt
            or countInt <= self.proxyTranslationMinHealthCountInt
        )

    def recordSubtitleTranslationResult(
        self,
        proxyStr: str,
        successBool: bool,
        proxyFailureBool: bool = False,
        rediscoverBool: bool = True,
    ) -> str | None:
        """Report one completed subtitle outcome; return the next proxy to use.

        Call exactly once per subtitle, not per line, health check, or selection.
        Only explicitly proxy-caused failures decrement the signed counter.
        KeyVal read/modify/write is intended for a single writer per database.
        Set rediscoverBool=False when retaining a validated retry list for one
        subtitle; the next pool lookup enforces thresholds without a mid-job search.
        """
        if not normalizeProxyAddress(proxyStr):
            raise ValueError("A valid proxy address is required for translation feedback.")
        if successBool and proxyFailureBool:
            raise ValueError("A successful translation cannot also be a proxy failure.")
        if not successBool and not proxyFailureBool:
            return proxyStr
        countInt = self.getProxyTranslationCount(proxyStr)
        # A late result cannot revive a pool cycle that has already reached a limit.
        if not self.isProxyTranslationLimitReached(countInt):
            countInt += 1 if successBool else -1
        self.saveProxyTranslationCount(proxyStr, countInt)
        if rediscoverBool and self.isProxyTranslationLimitReached(countInt):
            return self.search()
        return proxyStr

    def resetProxyTranslationCount(self, proxyStr: str) -> dict:
        """Start one new translation cycle for the entire freshly validated pool."""
        self.saveProxyTranslationCount(proxyStr, 0)
        return self.verifyProxyTranslationCount(proxyStr)

    def saveProxyTranslationCount(self, proxyStr: str, countInt: int) -> None:
        keyStr = self.getKeyValProxyTranslationCountKey(proxyStr)
        self.proxyTranslationCountByKeyDict[keyStr] = countInt
        self.unsavedProxyTranslationKeySet.add(keyStr)
        storedBool = False
        if self.saveWorkingProxyBool and self.hasWorkingProxySaveTarget():
            try:
                resultDict = self.keyValStoreProxy.setValue(keyStr, str(countInt))
                if not resultDict.get("stored"):
                    raise KeyValStoreProxyError("Translation count was not stored.")
                self.unsavedProxyTranslationKeySet.discard(keyStr)
                storedBool = True
            except KeyValStoreProxyError as error:
                self.onProxyTranslationCountFailure(error)
        self.onProxyTranslationCountUpdated(keyStr, countInt, storedBool)

    def onProxyTranslationCountUpdated(
        self,
        keyStr: str,
        countInt: int,
        storedBool: bool,
    ) -> None:
        return None

    def onProxyTranslationCountFailure(self, error: Exception) -> None:
        return None

    def recordSuccessfulProxyUsage(
        self,
        proxyStr: str,
        usageRecordDict: dict | None = None,
    ) -> None:
        try:
            resultDict = self.proxyUsageHistoryRepo.recordProxyUsage(
                proxyStr,
                usageRecordDict,
            )
            usageCountInt = int(
                resultDict.get("usage_count")
                or self.proxyUsageHistoryRepo.getProxyUsageCount(proxyStr)
                or 0,
            )
            if usageCountInt >= self.maxProxyUsageCountInt:
                self.proxyUsageHistoryRepo.markProxyDisabled(proxyStr)
        except Exception as error:
            self.onProxyUsageHistoryFailure(error)

    def markProxyUsageDisabled(self, proxyStr: str) -> None:
        try:
            self.proxyUsageHistoryRepo.markProxyDisabled(proxyStr)
        except Exception as error:
            self.onProxyUsageHistoryFailure(error)

    def buildProxyUsageRecord(self, workingProxyDict: dict, sourceStr: str) -> dict:
        return {
            "source": sourceStr,
            "checked_at": str(workingProxyDict.get("lastCheckedAt") or ""),
            "average_timing_ms": self.getTimingMsInt(
                {"timingMs": workingProxyDict.get("averageTimingMs")},
            ),
            "success_count": int(workingProxyDict.get("successCount") or 0),
        }

    def onProxyUsageHistoryFailure(self, error: Exception) -> None:
        return None

    def rankWorkingProxyList(self, workingProxyList: list[dict]) -> list[dict]:
        rankedWorkingProxyList = sorted(
            workingProxyList,
            key=lambda workingProxyDict: (
                int(workingProxyDict.get("averageTimingMs") or 0),
                str(workingProxyDict.get("proxy") or ""),
            ),
        )

        if self.proxySelectionModeStr == PROXY_SELECTION_MODE_RANDOM_STR:
            self.proxyRandom.shuffle(rankedWorkingProxyList)

        return rankedWorkingProxyList

    def limitWorkingProxyList(self, workingProxyList: list[dict]) -> list[dict]:
        if not self.proxyResultCountInt:
            return workingProxyList

        return workingProxyList[: self.proxyResultCountInt]

    def saveWorkingProxyList(self, workingProxyList: list[dict]) -> str:
        # Store reusable proxy values only; full ranking metadata is too long for KeyVal path writes.
        valueStr = self.buildSavedProxyValueStr(workingProxyList)
        if not valueStr:
            return ""

        return self.update(valueStr)

    def shouldSaveWorkingProxyList(self) -> bool:
        if not self.saveWorkingProxyBool:
            return False

        return self.hasWorkingProxySaveTarget()

    def hasWorkingProxySaveTarget(self) -> bool:
        return (
            self.hasKeyValStoreProxySource()
            or self.hasInjectedKeyValStoreProxyBool
        )

    def hasKeyValStoreProxySource(self) -> bool:
        return bool(self.keyValStoreProxyStr)

    def buildSavedProxyValueStr(self, workingProxyList: list[dict]) -> str:
        proxyValueList = []
        for workingProxyDict in workingProxyList:
            if len(proxyValueList) >= self.getMaxSavedProxyCountInt():
                break

            proxyStr = str(workingProxyDict.get("proxy") or "")
            if not proxyStr:
                continue

            candidateProxyValueList = [*proxyValueList, proxyStr]
            candidateValueStr = json.dumps(
                candidateProxyValueList,
                ensure_ascii=True,
                separators=(",", ":"),
            )
            if len(candidateValueStr) > KEY_VAL_MAX_VALUE_LENGTH_INT:
                if proxyValueList:
                    break
                continue

            proxyValueList = candidateProxyValueList

        if not proxyValueList:
            return ""

        return json.dumps(
            proxyValueList,
            ensure_ascii=True,
            separators=(",", ":"),
        )

    def onWorkingProxySaveFailure(self, error: Exception) -> None:
        return None

    def onWorkingProxySaveSkipped(self) -> None:
        return None

    def buildWorkingProxyRecord(
        self,
        proxyStr: str,
        timingMsList: list[int],
        lastCheckedAtStr: str,
    ) -> dict:
        successCountInt = len(timingMsList)
        averageTimingMsInt = int(round(sum(timingMsList) / successCountInt))
        return {
            "proxy": proxyStr,
            "averageTimingMs": averageTimingMsInt,
            "successCount": successCountInt,
            "lastCheckedAt": lastCheckedAtStr,
        }

    def getTimingMsInt(self, testResultDict: dict) -> int:
        timingMsValue = testResultDict.get("timingMs")
        if isinstance(timingMsValue, (int, float)):
            return max(0, int(round(timingMsValue)))

        return self.proxyMaxTimingMillisecondInt + 1

    def getKeyValProxyKey(self) -> str:
        return hashStringValue(self.keyValStoreProxyStr)

    def getKeyValDummyProxyKey(self) -> str:
        return self.getKeyValProxyKey()

    def getMaxSavedProxyCountInt(self) -> int:
        if self.proxyResultCountInt:
            return min(self.proxyResultCountInt, KEY_VAL_MAX_SAVED_PROXY_COUNT_INT)

        return KEY_VAL_MAX_SAVED_PROXY_COUNT_INT

    def normalizeProxySelectionMode(self, proxySelectionModeStr: str) -> str:
        normalizedProxySelectionModeStr = str(
            proxySelectionModeStr or DEFAULT_PROXY_SELECTION_MODE_STR,
        ).lower()
        if normalizedProxySelectionModeStr == PROXY_SELECTION_MODE_RANDOM_STR:
            return PROXY_SELECTION_MODE_RANDOM_STR

        return DEFAULT_PROXY_SELECTION_MODE_STR

    def getAvailableResource(self) -> dict | None:
        """Select a usable proxy/IP resource once business rules are implemented."""
        raise NotImplementedError("Elastic IP pool selection is not implemented yet.")

    def markResourceFailed(self, resourceIdStr: str) -> None:
        """Record a failed proxy/IP resource once business rules are implemented."""
        raise NotImplementedError("Elastic IP pool failure handling is not implemented yet.")
