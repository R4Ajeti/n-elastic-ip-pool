import re
from urllib.parse import urlsplit

_DOMAIN_LABEL_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_PORT_PATTERN = re.compile(r"[0-9]{1,5}")


def normalizeProxyAddress(proxyAddressStr: str) -> str | None:
    """Return a clean host:port proxy address when the value is reusable."""
    if not isinstance(proxyAddressStr, str):
        return None

    cleanedProxyAddressStr = proxyAddressStr.strip()
    if not cleanedProxyAddressStr or any(char.isspace() for char in cleanedProxyAddressStr):
        return None
    # isdigit() and lower() would otherwise let look-alikes such as a full-width 8 pass.
    if not cleanedProxyAddressStr.isascii():
        return None

    if "://" in cleanedProxyAddressStr:
        try:
            parsedProxyAddress = urlsplit(cleanedProxyAddressStr)
            portInt = parsedProxyAddress.port
        except ValueError:
            return None
        if parsedProxyAddress.scheme not in {"http", "https"}:
            return None
        if parsedProxyAddress.username or parsedProxyAddress.password:
            return None
        hostStr = parsedProxyAddress.hostname
    else:
        if cleanedProxyAddressStr.count(":") != 1:
            return None
        hostStr, portTextStr = cleanedProxyAddressStr.rsplit(":", 1)
        hostStr = hostStr.strip("[]")
        if not _PORT_PATTERN.fullmatch(portTextStr):
            return None
        portInt = int(portTextStr)

    if not hostStr or not portInt:
        return None

    if portInt < 1 or portInt > 65535:
        return None

    hostStr = hostStr.lower()
    if not _isHostFormatValid(hostStr):
        return None

    return f"{hostStr}:{portInt}"


def isProxyAddressFormatValid(proxyAddressStr: str) -> bool:
    """Return whether a proxy address can be normalized to host:port."""
    return normalizeProxyAddress(proxyAddressStr) is not None


def _isHostFormatValid(hostStr: str) -> bool:
    if len(hostStr) > 253:
        return False

    if _isIpv4AddressFormatValid(hostStr):
        return True

    labelList = hostStr.rstrip(".").split(".")
    # A host that ends in a number is an IPv4 address, and this one is not valid.
    if len(labelList) < 2 or labelList[-1].isdigit():
        return False

    return all(_DOMAIN_LABEL_PATTERN.match(labelStr) for labelStr in labelList)


def _isIpv4AddressFormatValid(hostStr: str) -> bool:
    octetList = hostStr.split(".")
    if len(octetList) != 4:
        return False

    for octetStr in octetList:
        if not octetStr.isdigit():
            return False
        if len(octetStr) > 1 and octetStr.startswith("0"):
            return False
        octetInt = int(octetStr)
        if octetInt < 0 or octetInt > 255:
            return False

    return True
