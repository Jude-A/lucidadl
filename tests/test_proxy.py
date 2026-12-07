"""Proxy environment handling: an unusable proxy (e.g. ``all_proxy=socks://``) must
not stop lucidadl from building its HTTP clients. Pure stdlib (no httpx needed)."""

import unittest
from unittest.mock import patch

from lucidadl import api

SOCKS = "socks://127.0.0.1:1080/"
HTTP = "http://127.0.0.1:8080/"


class ProxySettingsTests(unittest.TestCase):
    def test_usable_environment_is_left_to_httpx(self):
        for env in ({}, {"https_proxy": HTTP, "http_proxy": HTTP},
                    {"ALL_PROXY": HTTP}, {"no_proxy": "localhost"}):
            self.assertEqual(api.httpx_proxy_settings(env), ({}, None), env)

    def test_reported_environment_uses_the_https_proxy(self):
        env = {"all_proxy": SOCKS, "https_proxy": HTTP, "http_proxy": HTTP,
               "ftp_proxy": "http://127.0.0.1:1080/", "no_proxy": "localhost"}
        kwargs, warning = api.httpx_proxy_settings(env)
        self.assertEqual(kwargs, {"proxy": HTTP})
        self.assertIn("all_proxy=socks://127.0.0.1:1080", warning)
        self.assertIn("using https_proxy", warning)

    def test_only_an_unusable_proxy_connects_directly_with_a_warning(self):
        kwargs, warning = api.httpx_proxy_settings({"all_proxy": SOCKS})
        self.assertEqual(kwargs, {"trust_env": False})
        self.assertIn("connects directly", warning)

    def test_http_only_proxy_is_not_used_for_https_traffic(self):
        kwargs, _ = api.httpx_proxy_settings({"all_proxy": SOCKS, "http_proxy": HTTP})
        self.assertEqual(kwargs, {"trust_env": False})

    def test_usable_all_proxy_is_kept_when_https_proxy_is_broken(self):
        kwargs, warning = api.httpx_proxy_settings(
            {"https_proxy": "socks4://h:1", "all_proxy": HTTP})
        self.assertEqual(kwargs, {"proxy": HTTP})
        self.assertIn("https_proxy=socks4://h:1", warning)

    def test_socks5_depends_on_optional_socks_support(self):
        env = {"all_proxy": "socks5://127.0.0.1:1080"}
        with patch.object(api, "_proxy_usable", side_effect=lambda url: True):
            self.assertEqual(api.httpx_proxy_settings(env), ({}, None))
        with patch.object(api, "_proxy_usable",
                          side_effect=lambda url: not url.startswith("socks")):
            self.assertEqual(api.httpx_proxy_settings(env)[0], {"trust_env": False})

    def test_lowercase_wins_and_credentials_are_never_shown(self):
        env = {"HTTPS_PROXY": "http://upper:1", "https_proxy": "http://user:secret@lower:2",
               "ALL_PROXY": SOCKS}
        kwargs, warning = api.httpx_proxy_settings(env)
        self.assertEqual(kwargs, {"proxy": "http://user:secret@lower:2"})
        self.assertNotIn("secret", warning)
        self.assertIn("http://lower:2", warning)


if __name__ == "__main__":
    unittest.main()
