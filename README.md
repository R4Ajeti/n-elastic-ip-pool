# n-elastic-ip-pool

`n-elastic-ip-pool` (version `1.0.14`) is a low-level Python package for discovering, validating,
ranking, caching, and returning working proxy/IP resources. It keeps provider
requests behind proxy classes, selection rules inside the service layer, and
storage access behind repository or KeyVal abstractions.

## Quick Start

Run a deterministic local flow with injected fake providers:

```python
from n_proxy.core.service.elastic_ip_pool_service import ElasticIpPoolService


class FakeProxyScrapeProxy:
    def fetchProxyCandidateText(self) -> dict:
        return {
            "status_code": 200,
            "proxy_candidate_text": "proxy-one.example.net:8080\n",
        }


class FakeElasticIpHealthCheckProxy:
    def testProxy(self, proxyStr: str) -> dict:
        return {
            "proxy": proxyStr,
            "isWorking": True,
            "timingMs": 50,
            "checkedAt": "2026-01-01T00:00:00Z",
            "error": None,
            "statusCode": 200,
        }


service = ElasticIpPoolService(
    proxyScrapeProxy=FakeProxyScrapeProxy(),
    elasticIpHealthCheckProxy=FakeElasticIpHealthCheckProxy(),
    proxyValidationSuccessCountInt=1,
    useSavedProxyBool=False,
    saveWorkingProxyBool=False,
)

proxyStr = service.get()

print(proxyStr)
print(service.rankedProxyList)
```

This example does not call the internet and does not write to public KeyVal
storage.

## Installation

Install from GitHub:

```bash
pip install "git+https://github.com/R4Ajeti/n-elastic-ip-pool.git"
```

Install with test dependencies:

```bash
pip install "n-elastic-ip-pool[test] @ git+https://github.com/R4Ajeti/n-elastic-ip-pool.git"
```

Install locally for development:

```bash
pip install -e ".[test]"
```

The package requires Python 3.14 or newer and uses `n-log-forge` for console,
timing, structured context, and optional isolated Sentry delivery.

## Purpose

This project is designed for legitimate proxy/IP health checking,
infrastructure-safe resource validation, reusable service logic, and clean
external API abstraction.

It does not provide scraping evasion, CAPTCHA bypass, rate-limit bypass,
credential stuffing, account abuse, spam automation, stealth workflow logic, or
restriction bypass behavior.

## Features

- `get()` returns a usable proxy string or `None`.
- `check()` reads saved proxy values from KeyVal and revalidates them before
  use.
- `search()` fetches proxy candidates, validates candidates, and ranks working
  proxies. ProxyScrape is tried first, with Geonode Free Proxy List used only
  as a fallback.
- `update(valueStr)` stores an explicit proxy value/list in KeyVal.
- Candidate proxy rows are normalized and deduplicated before validation.
- Up to 32 proxies are checked side by side, and each check has one time limit.
- Newly discovered proxies must pass the configured validation checks before
  they are returned or optionally saved. Cached proxies must pass one fresh check.
- Working proxies are ranked by average response timing, fastest first.
- KeyVal keys are hashed before storage.
- The verbose service exposes `finalValueStr` and `rankedProxyList` for manual
  runs and debugging.
- The codebase follows an N-layer structure: service, repo, proxy, helper, and
  constant.

## Basic Usage

```python
from n_proxy.core.service.elastic_ip_pool_service import ElasticIpPoolService

service = ElasticIpPoolService()

proxyStr = service.get()
print(proxyStr)
```

`get()` first tries cached KeyVal state through `check()`. If no saved proxy is
usable, it calls `search()` to discover and validate fresh candidates. Working
proxy lists are saved to KeyVal by default.

Every eligible cached proxy is checked once during the current lookup. Only
proxies that pass that check within the configured timing limit appear in
`rankedProxyList` and `rankedProxyDictList`; a working entry does not make the
rest of the cache usable. `get()` and `check()` return one selected working proxy,
not the cached list. Previous ranked results are cleared on each lookup, leaving
empty lists if no proxies pass and returning `None` when none are available.

## Public API

Return the best currently available proxy:

```python
from n_proxy.core.service.elastic_ip_pool_service import ElasticIpPoolService

service = ElasticIpPoolService()

proxyStr = service.get()
```

Check only the saved KeyVal proxy list:

```python
cachedProxyStr = service.check()
```

Discover and validate new candidates:

```python
freshProxyStr = service.search()
```

Store an explicit proxy list value:

```python
service = ElasticIpPoolService(keyValStoreProxyStr="my-local-demo-key-source")
service.update('["proxy-one.example.net:8080","proxy-two.example.net:8080"]')
```

After `get()`, `check()`, or `search()`, inspect the ranked proxy list:

```python
print(service.rankedProxyList)
print(service.rankedProxyDictList)
```

## Validation Flow

The service uses this flow:

```text
get()
  |
  +-- check() saved KeyVal values
  |     |
  |     +-- revalidate saved proxies
  |
  +-- search() when cache is empty or unusable
        |
        +-- fetch ProxyScrape candidate text
        +-- fetch Geonode Free Proxy List candidate text only if needed
        +-- normalize and deduplicate rows
        +-- test the proxies side by side against the target URL
        +-- require repeated successful validation
        +-- reject slow or failing proxies
        +-- rank working proxies by average timing
        +-- optionally save a compact proxy list to KeyVal
```

By default, a proxy must pass three successful checks and stay within the
configured timing limit before it is considered usable.

Saved and new proxies are checked side by side, up to
`proxyValidationWorkerCountInt` (32 by default) at a time. Every pass tests the
proxies that passed the one before it, and results keep the candidate order.
An injected health check or an overridden `testProxy` is then called from several
threads at once, so make it thread-safe or pass `proxyValidationWorkerCountInt=1`
to check one proxy after another in the calling thread.

With `proxyCandidateLimitInt`, usage history is read only until the limit is
filled, not for every fetched row.

## External Sources

The current provider abstractions are:

- `n_proxy/core/proxy/proxy_scrape_proxy.py` fetches candidate proxy rows from
  ProxyScrape.
- `n_proxy/core/proxy/geonode_free_proxy_list_proxy.py` fetches fallback candidate
  proxy rows from Geonode Free Proxy List.
- `n_proxy/core/proxy/elastic_ip_health_check_proxy.py` tests whether a candidate proxy
  can reach the configured target URL.
- `n_proxy/core/proxy/key_val_store_proxy.py` reads and writes saved proxy state through
  KeyVal.

External web calls are implemented only in `n_proxy/core/proxy/` and are packaged under
`n_proxy.core.proxy`. Services call those proxy classes instead of calling
provider URLs directly.

Requests to KeyVal, ProxyScrape, and Geonode race the host's IPv6 and IPv4
addresses (RFC 8305), so a broken IPv6 route delays them by a fraction of a second
instead of a full timeout for every address. A connection's timeout covers the
whole race, however many addresses the host has. `HTTP_PROXY`, `HTTPS_PROXY`, and
`NO_PROXY` still apply to these requests.

## Configuration

Runtime configuration can be passed through constructors when you need custom
providers, targets, timeouts, or validation thresholds:

```python
from n_proxy.core.proxy.elastic_ip_health_check_proxy import ElasticIpHealthCheckProxy
from n_proxy.core.proxy.key_val_store_proxy import KeyValStoreProxy
from n_proxy.core.proxy.proxy_scrape_proxy import ProxyScrapeProxy
from n_proxy.core.service.elastic_ip_pool_service import ElasticIpPoolService

service = ElasticIpPoolService(
    keyValStoreProxy=KeyValStoreProxy(baseUrlStr="https://api.keyval.org"),
    proxyScrapeProxy=ProxyScrapeProxy(countryFilterStr="all"),
    elasticIpHealthCheckProxy=ElasticIpHealthCheckProxy(
        targetUrlStr="https://api.ipify.org?format=json",
    ),
    proxyValidationSuccessCountInt=3,
    proxyValidationWorkerCountInt=32,
    proxyMaxTimingMillisecondInt=2000,
    saveWorkingProxyBool=False,
)
```

A service built without `elasticIpHealthCheckProxy` creates a check whose timeout
is its `proxyMaxTimingMillisecondInt`, so a larger limit also lets a silent proxy
hold a check for that long. A check you pass in keeps its own
`timeoutMillisecondInt` (2000 by default), so set both when they should match.

The app supports these environment variables:

```bash
export DEBUGGING=true
export LOGGER=INFO
export keyValStoreProxyStr="my-local-demo-key-source"
export KEY_VAL_BASE_URL="https://api.keyval.org"
export KEY_VAL_AUTH_TOKEN=""
export PROXY_TEST_TARGET_URL="https://api.ipify.org?format=json"
export PROXY_MAX_TIMING_MILLISECOND=2000
```

`DEBUGGING=true` selects `DEBUG`, while `DEBUGGING=false` selects `INFO`.
When both logging variables are nonblank, `DEBUGGING` takes precedence over
`LOGGER`. If `DEBUGGING` is unset or blank, `LOGGER` controls the level.

`keyValStoreProxyStr` is a namespace/source string that is hashed before use as
the KeyVal storage key. Do not put secrets in public KeyVal values.

`KEY_VAL_BASE_URL` enables external KeyVal-compatible cache reads and writes.
Leave it blank to keep the run local. `KEY_VAL_AUTH_TOKEN` is optional and is
sent as a bearer token only when a private compatible provider requires it.
`PROXY_TEST_TARGET_URL` is the endpoint every candidate must reach. It must be an
`http` or `https` URL with a host; a target of another kind raises `ValueError`
when the health check is created.
`PROXY_MAX_TIMING_MILLISECOND` controls both the health-check timeout and the
maximum accepted response time. The timeout covers a whole check, from connecting
to reading the answer, so a proxy that sends one byte at a time cannot hold it open,
and neither can a proxy host with many addresses.
Resolving a proxy's host name is not covered. Checks always go through the
candidate: `NO_PROXY` and the system's proxy exceptions are ignored, and a redirect
is followed only to `http` or `https`. A redirect to anything else ends the check
as `http_status_<code>`.

A failed check names its cause in `error`: `invalid_proxy_format`,
`http_status_<code>`, or the class of the exception, such as `TimeoutError` or
`ConnectionRefusedError`. A connection error that `urllib` wraps in `URLError` is
reported by the error inside it.

## Live Provider Demo

From a repository checkout, the live provider flow is available through the
app entry point:

```bash
DEBUGGING=true LOGGER=info python3 -m n_proxy.app.key_value_proxy_app
```

The app uses ProxyScrape and the configured health-check URL. KeyVal cache reads
and writes are enabled by default. When `KEY_VAL_BASE_URL` is blank, the default
KeyVal endpoint is used. Set `keyValStoreProxyStr` in `.env` to use a separate
cache namespace.

Live runs are network-dependent and can fail because of provider availability,
provider limits, target availability, or candidate proxy quality.

## KeyVal Persistence

To enable the public KeyVal provider, configure:

```text
KEY_VAL_BASE_URL=https://api.keyval.org
```

Saved proxy values are intentionally compact because public KeyVal path writes
have small value limits. The service saves reusable proxy strings, not full
ranking metadata, and caps saved values before they exceed the configured
length. The app uses the default KeyVal endpoint when `KEY_VAL_BASE_URL` is
blank. Pass `useSavedProxyBool=False` to skip cache reads or
`saveWorkingProxyBool=False` for a read-only service instance. Set
`keyValStoreProxyStr` to use a separate cache namespace.

## Subtitle Translation Feedback

Configure the signed translation counter independently of the existing Firebase
selection/usage history:

```text
PROXY_TRANSLATION_MAX_USE_COUNT=50
PROXY_TRANSLATION_MIN_HEALTH_COUNT=-3
```

These settings work for both service classes and the app builder. Explicit
constructor arguments (`proxyTranslationMaxUseCountInt`,
`proxyTranslationMinHealthCountInt`) override
the process environment, which overrides `.env` (or `envFilePathStr`). Missing,
blank, malformed, or wrong-sign environment limits fall back to `50` and `-3`.

One shared counter covers the entire proxy list, accumulating **successful
subtitles minus proxy-caused failures** across all its proxies. It is not
a total-success counter or a consecutive-failure counter. Selection and health
checks do not change it; existing Firebase selection history and its separate
`maxProxyUsageCountInt` option remain unchanged for compatibility.

This package does not translate subtitles itself. The calling application must
report each completed subtitle exactly once, using the proxy that handled it:

```python
# After a whole subtitle is translated successfully:
proxyStr = service.recordSubtitleTranslationResult(proxyStr, successBool=True)

# Alternatively, after a confirmed proxy connection/transport failure:
proxyStr = service.recordSubtitleTranslationResult(
    proxyStr, successBool=False, proxyFailureBool=True,
)

# A consumer that already owns a validated retry list can defer rediscovery
# until its next list lookup, preventing another pool request mid-subtitle:
service.recordSubtitleTranslationResult(
    proxyStr, successBool=True, rediscoverBool=False,
)

# Unrelated translation failures do not affect the counter:
proxyStr = service.recordSubtitleTranslationResult(proxyStr, successBool=False)
```

Each call returns the proxy to use next, or `None` if rediscovery finds no usable
replacement. By default, at `>= 50` or `<= -3`, fresh `search()` runs immediately.
An exhausted shared counter prevents reuse of the cached list, but does not
block fresh candidate validation. Per-proxy Firebase exclusions still apply. No
subtitle is automatically retried. Only classify confirmed proxy failures as
`proxyFailureBool=True`, not invalid input, provider quotas, or application errors.
With `rediscoverBool=False`, only feedback is recorded and the same proxy string
is returned (not a recommendation to reuse it). The next pool lookup enforces
the persisted limits. This lets a consumer finish its already-validated retry
list without fetching the pool again during a subtitle.

The actual KeyVal key is the SHA-256 hash of the fixed variable name
`keyValProxyTranslationCountKeyStr`. Obtain it with
`service.getKeyValProxyTranslationCountKey()`; the existing `proxyStr` argument
is optional and no longer affects the key. Proxy addresses, list contents, and
configured namespace values never change it. The legacy
`KEY_VAL_PROXY_TRANSLATION_COUNT_KEY` setting and constructor argument remain
accepted for compatibility but no longer control the storage key. All instances
using the same KeyVal database share this counter, even with different cache
namespaces. Old per-proxy counters are not read, combined, or deleted.
Values are plain signed decimal strings (`"1"`, `"50"`, `"-3"`), not JSON lists
or history objects. Missing
or null counters are initialized to `0` after selecting a validated cached proxy
when writes are enabled, using the same KeyVal key/provider as translation
feedback. The service reads the new record back to verify it. This initialization
works independently of logging level and does not overwrite existing numbers.
Provider errors and malformed values do not trigger initialization. In read-only
or local-only mode, absent counters remain an effective local zero.
Direct calls to `getProxyTranslationCount(proxyStr)` and
`getProxyTranslationCountState(proxyStr)` also initialize a missing/null/empty
counter immediately: GET the key, SET it to `0`, then GET it again to verify.
This does not require running discovery or selecting a proxy first. Existing
numeric values are preserved. Cache eligibility checks use
`readProxyTranslationCountState(proxyStr)`, which only observes state and does
not initialize the counter. Using a saved list reads the counter once; only a
missing counter is read again right before it is created. A browser request to the
KeyVal GET endpoint alone cannot create the key; the updated package must run.
Successful fresh discovery resets the shared counter to `0` exactly once for
the entire returned ranked working list, starting a new translation cycle.
This also applies
to fallback-provider discovery and threshold-triggered rediscovery. Cached-proxy
checks and failed searches do not reset the counter. Fresh discovery may return
previously selected proxies if they pass validation and historical usage checks.

Counters use the same KeyVal provider/authentication as the proxy cache. Both
cache flags set to `False` keep counters entirely local. With
`saveWorkingProxyBool=False`, feedback is retained locally without database
writes; otherwise each outcome is persisted. Skipping saved proxy selection with
`useSavedProxyBool=False` performs fresh discovery, resetting the shared counter
only after a working list is found.

KeyVal failures do not turn a completed translation into an error: local counter
progress (including a fresh-discovery reset) is retained, thresholds still apply,
and later feedback retries writes.
Verbose INFO output includes the hashed counter key, number, and save status
after each reset or translation-result update. Search your logs for
`[translation-count]`, for example:

```text
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [translation-count] key=<hashed-counter-key> count=0 source=keyval event=write stored=true scope=pool
```

Cached selections preserve existing counters and initialize only missing/null
ones, then log the current value. This works with
`run()`, `get()`, and `check()` on the verbose service:

```text
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [translation-count] key=<hashed-counter-key> count=12 source=keyval event=read proxy=proxy-one.example.net:8080 scope=pool
```

On read events, `source=keyval` means the value was read from the database
(on write events, it means the provider acknowledged the save). `source=missing`
means the key does not exist yet (effective count zero). `source=local` means
local-only/unsaved state; `source=local-fallback` means the database read failed
or was invalid, so this is not a verified database value. No selected proxy
produces an explicit `no selected proxy` message instead of an invented key.

The `[run] limits` line is configuration only: `historicalUsageLimit=100`
belongs to the older Firebase usage history, while `translationMaxUseCount=50`
and `translationMinHealthCount=-3` are the subtitle counter thresholds.
Selection, validation, limits, and individual `[run] validated proxy:` timing
details are DEBUG-only, along with advanced `[run] options` and setup notes.

To verify the saved proxy value as well, search for `[proxy-cache]`:

```text
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [proxy-cache] variable=keyValStoreProxyStr key=<proxy-cache-key> value=["proxy-one.example.net:8080"] source=keyval event=read state=stored-value
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [run] selected proxy: proxy-one.example.net:8080
```

`keyValStoreProxyStr` names the pool-key configuration variable; `key=` is the
actual hashed database key, and `value=` is the saved proxy list with credentials
redacted. This is the stored snapshot, not a claim that every saved proxy is
working; the separate working-proxy summary contains only validated entries.
The cache key is separate from the shared translation-counter key.
Missing/unavailable reads are labeled explicitly. Use the configured KeyVal
database to look up either exact key; the logger does not expose bearer tokens
or the unhashed namespace.

Use the exact `key=` value in your KeyVal database to find the counter. You can
also read it through the existing provider abstraction:

```python
keyStr = service.getKeyValProxyTranslationCountKey(proxyStr)
counterDict = service.keyValStoreProxy.getValue(keyStr)
print(counterDict["value"])
```

Use `DEBUGGING=false` or `LOGGER=INFO` with `VerboseElasticIpPoolService` to see
the INFO lines. `stored=false` means the number is only local: persistence is
disabled or its write failed. Logs never include unhashed key namespaces, bearer
tokens, or full KeyVal URLs. DEBUG output additionally reports storage failure
types. Unsaved progress cannot survive a restart. KeyVal read/modify/write is
not atomic: use one reporting worker per KeyVal database; concurrent writers
require a provider with atomic counters. Limits depend on caller feedback and
are not a distributed quota guarantee.

## Sentry Logs

Set these variables in the process environment (or in the application's loaded
`.env` file). The same names work in all three repositories:

| Variable | Purpose | Default |
| --- | --- | --- |
| `SENTRY_DATA_SOURCE_NAME` | Sentry project DSN; enables remote logs when nonblank | Disabled |
| `SENTRY_ENVIRONMENT` | Deployment label, such as development or production | `production` |
| `SENTRY_RELEASE` | Optional deployed version or commit label | Unset |
| `SENTRY_LEVEL` | Minimum remote level: DEBUG, INFO, WARNING, ERROR, CRITICAL | `ERROR` |

`VerboseElasticIpPoolService` emits through `n-log-forge` and reads Sentry
settings from its `envFilePathStr` (default `.env`); exported values take
precedence. The base service remains silent.

No Sentry auth token is required. `SENTRY_LEVEL` applies an additional remote
threshold after the `LOGGER`/`DEBUGGING` gate. The `n-log-forge[sentry]`
dependency supplies an isolated client without replacing a host Sentry client,
and a blank data source name leaves remote delivery inactive. Records retain
the `n-proxy` package hierarchy, module source, severity, timing, metadata, and
requested exception traceback. Existing redaction remains in force.

See the [Sentry Python Logs documentation](https://docs.sentry.io/platforms/python/logs/).

## Logging

Every package log line starts with a UTC timestamp and includes severity,
`N Proxy`, operation duration, module source, and message. Search for `N Proxy` or
the `n-proxy` source hierarchy to find all package output, `[translation-count]` for the
counter, or `[proxy-cache]` for the saved proxy key/value. Configuration and
individual validation details stay at DEBUG; normal INFO runs include cache state, the selected
proxy, and its counter.

The verbose service supports two log levels:

```bash
DEBUGGING=false python3 -m n_proxy.app.key_value_proxy_app
DEBUGGING=true python3 -m n_proxy.app.key_value_proxy_app
LOGGER=INFO python3 -m n_proxy.app.key_value_proxy_app
LOGGER=DEBUG python3 -m n_proxy.app.key_value_proxy_app
```

`DEBUGGING=false` or `LOGGER=INFO` prints the selected proxy, the validated
working proxy list, and cache/counter verification state. Each working proxy's
timing, success count and check timestamp are printed only at DEBUG.
Cached entries that fail the current check are not in the working list.
`DEBUGGING=true` or `LOGGER=DEBUG` also prints candidate rows and detailed
validation steps. Addresses are visible as `host:port`; credentials, URL paths,
query strings and KeyVal paths are not included in proxy-value output.

These messages come from `VerboseElasticIpPoolService.run()` in this package,
including when another application calls it. For example:

```text
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [cache] usable saved proxy: proxy-one.example.net:8080
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [cache] working proxy list: ["proxy-one.example.net:8080"]
```

On a cache miss, only the run selection/list summary is printed at INFO after
discovery instead:

```text
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [run] selected proxy: proxy-one.example.net:8080
2026-09-11 08:35:32.335Z | INFO | N Proxy | 0.1s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | [run] working proxy list: ["proxy-one.example.net:8080"]
```

Each lookup emits one `Total run time: <seconds> seconds operation=run` line. Consumers should retain the returned
working list for retries rather than call `run()` again per attempt.
An empty result is logged as `none` and `[]`. A passing pool check confirms only
the configured health-check target, not every destination website. With
`DEBUGGING` unset or blank, `LOGGER=WARNING`, `ERROR`, or `CRITICAL` suppresses
these INFO/DEBUG messages; standard numeric levels are accepted too.

## Architecture

The repository follows N-layer architecture:

```text
Controller or Entry Point
        |
        v
     Service
     /     \
    v       v
  Repo    Proxy
    |       |
    v       v
 Storage  External API
```

Layer responsibilities:

| Layer | Responsibility |
| --- | --- |
| `service` | Business rules and orchestration |
| `repo` | Local or future persistent data access |
| `proxy` | External API request and response abstraction |
| `helper` | Generic reusable utility functions |
| `constant` | Application constants only |

Current structure:

```text
n_proxy/
  app/
  core/
    constant/
    helper/
    proxy/
    service/
    repo/

test/
  constant/
  helper/
  proxy/
  service/
  repo/

raw/
  proxy/

skill/
```

## Proxy Contract

All external web API calls must go through `n_proxy/core/proxy/`.

Each proxy implementation has matching safe raw examples:

```text
raw/proxy/<proxy_name>/request.txt
raw/proxy/<proxy_name>/json/input.json
raw/proxy/<proxy_name>/json/output.json
```

The raw examples document request shape and expected payloads without storing
credentials, tokens, private infrastructure details, private IPs, or production
request dumps.

## Testing

Run the unit test suite from the repository root:

```bash
python3 -m unittest discover -s test -p "test_*.py"
```

Or run the pytest suite when installed with the test extra:

```bash
pytest
```

Tests use fakes and local fixtures for service behavior. They do not require
real proxy providers, real cloud credentials, paid services, private
infrastructure, or live Elastic IP ownership. Connection tests use loopback
servers; the HTTPS ones create a temporary certificate with the `openssl` command
and are skipped without it.

## Development Notes

When contributing, keep these project rules intact:

- Use singular folder and file naming.
- Keep service, repo, proxy, helper, and constant responsibilities separated.
- Put external API behavior in proxy classes only.
- Keep proxy selection and validation rules in the service layer.
- Update matching `raw/proxy/` examples whenever a proxy contract changes.
- Do not commit `.env` files, credentials, tokens, cookies, private keys,
  private IPs, or production request dumps.

## Versions

A push to `main` that does not change the version gets a follow-up
`Bump version to X.Y.Z` commit from `.github/workflows/version.yml`. It raises
the patch number in `pyproject.toml` and in this README. Run `git pull` before
your next commit to pick it up.

To choose the version yourself, change both files in your push; the workflow then
adds nothing. To prepare the same patch bump locally, run this on `main` before
you commit:

```bash
git fetch origin && python3 tool/bump_patch_version.py
```

The workflow fails, without changing anything, when the version goes back or is
not `MAJOR.MINOR.PATCH`. Set the next version by hand in that case.

## License

MIT

## Log format

All package logs use `TIMESTAMP | LEVEL | PACKAGE | DURATION | SOURCE | MESSAGE`.
The total runtime uses two decimal places and includes the operation name, even
when discovery raises an error. Existing INFO/DEBUG filtering and redaction remain unchanged.

```text
2026-09-11 08:35:32.335Z | INFO | N Proxy | 22.6s | n-proxy.n_elastic_ip_pool.service.verbose_elastic_ip_pool_service | Total run time: 22.56 seconds operation=run
```
