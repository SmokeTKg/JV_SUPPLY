"""Catálogo local y errores REST con transporte HTTP simulado."""

import unittest

import httpx

from jv_supply.providers.base import ProviderError, ProviderRegistry
from jv_supply.providers.demo import DemoProvider
from jv_supply.providers.transport import ReadOnlyTransport


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_catalog_has_no_purchase_capability(self) -> None:
        provider = ProviderRegistry((DemoProvider(),)).get("demo")
        products = await provider.products()
        self.assertEqual(products[0].external_id, "demo-001")
        self.assertFalse(hasattr(provider, "purchase"))

    async def test_registry_rejects_duplicate_and_unknown_provider(self) -> None:
        with self.assertRaises(ValueError):
            ProviderRegistry((DemoProvider(), DemoProvider()))
        with self.assertRaises(ProviderError):
            ProviderRegistry(()).get("unknown")

    async def test_json_response(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.extensions["timeout"]["connect"], 5)
            return httpx.Response(200, json={"items": []})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(await ReadOnlyTransport(client).get_json("https://example.test/products"), {"items": []})

    async def test_http_errors_invalid_json_redirect_and_timeout_are_safe(self) -> None:
        for mode in ("status", "json", "redirect", "timeout", "scalar"):
            with self.subTest(mode=mode):
                def respond(request: httpx.Request) -> httpx.Response:
                    if mode == "timeout":
                        raise httpx.ReadTimeout("secret-token", request=request)
                    if mode == "status":
                        return httpx.Response(503, text="secret-token")
                    if mode == "redirect":
                        return httpx.Response(302, headers={"location": "https://elsewhere.test"})
                    if mode == "scalar":
                        return httpx.Response(200, json=1)
                    return httpx.Response(200, text="secret-token")
                async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                    with self.assertRaises(ProviderError) as caught:
                        await ReadOnlyTransport(client).get_json("https://example.test/products")
                    self.assertNotIn("secret-token", str(caught.exception))

    async def test_insecure_url_is_rejected(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: self.fail("No debe acceder a la red"))) as client:
            with self.assertRaises(ProviderError):
                await ReadOnlyTransport(client).get_json("http://example.test")
