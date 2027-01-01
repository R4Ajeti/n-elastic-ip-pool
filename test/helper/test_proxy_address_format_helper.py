import unittest

from n_proxy.core.helper.proxy_address_format_helper import (
    isProxyAddressFormatValid,
    normalizeProxyAddress,
)


class ProxyAddressFormatHelperTest(unittest.TestCase):
    def testNormalizeProxyAddressAcceptsHostPort(self) -> None:
        self.assertEqual(
            normalizeProxyAddress("Proxy-One.Example.Net:8080"),
            "proxy-one.example.net:8080",
        )

    def testNormalizeProxyAddressAcceptsHttpUrl(self) -> None:
        self.assertEqual(
            normalizeProxyAddress("http://proxy-one.example.net:8080"),
            "proxy-one.example.net:8080",
        )

    def testIsProxyAddressFormatValidRejectsCredentialUrl(self) -> None:
        self.assertFalse(
            isProxyAddressFormatValid("http://user:pass@proxy-one.example.net:8080"),
        )

    def testMalformedAddressIsRejectedInsteadOfRaising(self) -> None:
        for proxyStr in (
            "http://[broken",
            "http://[not-ip]:80",
            "http://proxy-one.example.net:port",
            "1.2.3.4:" + "1" * 5000,
            "1.2.3.4:\u00b2",
            "1.2.3.\u00b2:80",
        ):
            with self.subTest(proxyStr=proxyStr[:40]):
                self.assertIsNone(normalizeProxyAddress(proxyStr))

    def testLookAlikeCharactersAreRejected(self) -> None:
        # A full-width 8, and the Kelvin sign that lower() turns into a plain k.
        for proxyStr in ("\uff18.8.8.8:80", "1.2.3.4:\uff18080", "\u212aey.example.net:80"):
            with self.subTest(proxyStr=ascii(proxyStr)):
                self.assertIsNone(normalizeProxyAddress(proxyStr))

    def testInvalidIpv4AddressIsNotTakenForADomain(self) -> None:
        for hostStr in (
            "999.1.1.1",
            "01.2.3.4",
            "1.2.3",
            "1.2.3.4.5",
        ):
            with self.subTest(hostStr=hostStr):
                self.assertIsNone(normalizeProxyAddress(f"{hostStr}:80"))
                self.assertIsNone(normalizeProxyAddress(f"http://{hostStr}:80"))
        self.assertEqual(normalizeProxyAddress("203.0.113.10:80"), "203.0.113.10:80")
        self.assertEqual(normalizeProxyAddress("1.example.net:80"), "1.example.net:80")

    def testIsProxyAddressFormatValidRejectsInvalidPort(self) -> None:
        self.assertFalse(isProxyAddressFormatValid("proxy-one.example.net:70000"))


if __name__ == "__main__":
    unittest.main()
