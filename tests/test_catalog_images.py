"""Descarga y selección exacta de imágenes, con respuestas HTTP simuladas."""

import asyncio
import unittest
from io import BytesIO
from unittest.mock import AsyncMock

import httpx
from PIL import Image

from jv_supply.catalog_media import ApprovedLogo, CatalogImages, normalize_photo, product_photo


def image_data(color: str = "red", format: str = "PNG") -> bytes:
    output = BytesIO()
    Image.new("RGB", (80, 80), color).save(output, format=format)
    return output.getvalue()


async def public_test_address(url: str) -> bool:
    return True


class CatalogImageTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_image_is_first_and_is_downloaded_only_once(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            return httpx.Response(200, content=image_data(), headers={"Content-Type": "image/png"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address,
                                   logos={("canboso", "original"): ApprovedLogo("https://brand.example.test/logo.png", "https://brand.example.test/assets")})
            results = await asyncio.gather(*(images.get("/uploads/original.png", ("canboso", "original")) for _ in range(10)))
        self.assertEqual(requests, ["https://canboso.com/uploads/original.png"])
        self.assertTrue(all(result is results[0] for result in results))
        self.assertTrue(results[0].data.startswith(b"\xff\xd8"))

    async def test_relative_routes_and_urls_keep_query_and_encode_spaces(self) -> None:
        for path in ("/uploads/Logo original.png?v=1", "uploads/Logo original.png?v=1"):
            self.assertEqual(product_photo(path, "canboso"), "https://canboso.com/uploads/Logo%20original.png?v=1")
        self.assertEqual(product_photo("//cdn.example.test/photo.png", "canboso"), "https://cdn.example.test/photo.png")

    async def test_official_logo_is_selected_by_exact_provider_and_product_id(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            return httpx.Response(200, content=image_data("blue"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address,
                                   logos={("canboso", "specific-id"): ApprovedLogo("https://brand.example.test/exact.png", "https://brand.example.test/official-kit")})
            self.assertIsNone(await images.get(None, ("canboso", "similar-id")))
            self.assertIsNone(await images.get(None, ("other", "specific-id")))
            self.assertIsNotNone(await images.get(None, ("canboso", "specific-id")))
        self.assertEqual(requests, ["https://brand.example.test/exact.png"])

    async def test_broken_provider_image_can_use_only_its_approved_logo(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            if request.url.host == "canboso.com":
                return httpx.Response(404)
            return httpx.Response(200, content=image_data())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address,
                                   logos={("canboso", "exact"): ApprovedLogo("https://brand.example.test/logo.png", "https://brand.example.test/press")})
            self.assertIsNotNone(await images.get("/missing.png", ("canboso", "exact")))
        self.assertEqual(len(requests), 2)

    async def test_unknown_brand_has_no_fallback_and_does_not_search_the_web(self) -> None:
        images = CatalogImages(logos={}, address_check=public_test_address)
        self.assertIsNone(await images.get(None, ("canboso", "unknown-id")))
        self.assertIsNone(images._client)

    async def test_fallback_requires_a_valid_https_provenance_url(self) -> None:
        images = CatalogImages(logos={("canboso", "id"): ApprovedLogo("https://brand.example.test/logo.png", "")})
        self.assertIsNone(await images.get(None, ("canboso", "id")))
        self.assertIsNone(images._client)

    async def test_download_failures_are_cached_without_substituting_an_image(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(403, text="private response")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            for attempt in range(4):
                self.assertIsNone(await images.get("https://example.test/forbidden.png"))
        self.assertEqual(len(requests), 1)

    async def test_timeout_returns_no_image(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("request failed", request=request)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNone(await images.get("https://example.test/timeout.png"))

    async def test_html_is_rejected_even_when_mime_type_claims_it_is_an_image(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"<html>not an image</html>", headers={"Content-Type": "image/png"})
        )) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNone(await images.get("https://example.test/photo.png"))

    async def test_real_image_is_accepted_even_when_server_mime_type_is_wrong(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=image_data(), headers={"Content-Type": "application/octet-stream"})
        )) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNotNone(await images.get("https://example.test/image"))

    async def test_redirect_to_actual_image_is_followed(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(str(request.url))
            if request.url.path == "/start":
                return httpx.Response(302, headers={"Location": "/actual.png"})
            return httpx.Response(200, content=image_data())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNotNone(await images.get("https://example.test/start"))
        self.assertEqual(requests, ["https://example.test/start", "https://example.test/actual.png"])

    async def test_redirect_to_private_address_is_rejected(self) -> None:
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(302, headers={"Location": "http://127.0.0.1/private"})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNone(await images.get("https://example.test/start"))
        self.assertEqual(len(requests), 1)

    async def test_private_dns_resolution_does_not_download(self) -> None:
        respond = AsyncMock()
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, address_check=AsyncMock(return_value=False))
            self.assertIsNone(await images.get("https://example.test/private"))
        respond.assert_not_awaited()

    async def test_size_limit_is_enforced(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=b"bad", headers={"Content-Length": "9000000"})
        )) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNone(await images.get("https://example.test/large.png"))

    async def test_failure_cache_expires(self) -> None:
        now = [0.0]
        requests = []
        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(404) if len(requests) == 1 else httpx.Response(200, content=image_data())
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            images = CatalogImages(client=client, clock=lambda: now[0], address_check=public_test_address)
            self.assertIsNone(await images.get("https://example.test/image.png"))
            now[0] = 119
            self.assertIsNone(await images.get("https://example.test/image.png"))
            now[0] = 121
            self.assertIsNotNone(await images.get("https://example.test/image.png"))
        self.assertEqual(len(requests), 2)

    async def test_supported_images_are_normalized_and_corrupt_images_are_rejected(self) -> None:
        for format in ("PNG", "JPEG", "GIF"):
            with self.subTest(format=format):
                normalized = normalize_photo(image_data(format=format))
                self.assertIsNotNone(normalized)
                with Image.open(BytesIO(normalized.data)) as picture:
                    self.assertEqual(picture.format, "JPEG")
                    self.assertEqual(picture.size, (80, 80))
        self.assertIsNone(normalize_photo(b"broken PNG"))

    async def test_white_transparent_logo_keeps_its_pixels_visible(self) -> None:
        original = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        original.paste((255, 255, 255, 255), (20, 20, 60, 60))
        output = BytesIO()
        original.save(output, format="PNG")
        asset = normalize_photo(output.getvalue())
        self.assertIsNotNone(asset)
        with Image.open(BytesIO(asset.data)) as picture:
            self.assertLess(max(picture.getpixel((0, 0))), 60)
            self.assertGreater(min(picture.getpixel((40, 40))), 230)

    async def test_close_clears_image_cache_without_closing_borrowed_client(self) -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, content=image_data())
        )) as client:
            images = CatalogImages(client=client, address_check=public_test_address)
            self.assertIsNotNone(await images.get("https://example.test/image.png"))
            await images.aclose()
            self.assertEqual(len(images._cache), 0)
            self.assertFalse(client.is_closed)
