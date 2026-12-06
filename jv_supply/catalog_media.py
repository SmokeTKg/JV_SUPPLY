"""Resolución y normalización de imágenes reales; nunca genera portadas."""

import asyncio
import hashlib
import ipaddress
import re
import socket
import time
import warnings
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from io import BytesIO
from urllib.parse import urljoin, urlparse
from typing import Protocol

import httpx
from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError


MAX_DOWNLOAD = 5_000_000
MAX_CACHE_BYTES = 32_000_000


def allowed_image_host(host: str) -> bool:
    host = host.removesuffix(".").lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        host = host.encode("idna").decode("ascii")
        if host.endswith((".localhost", ".local", ".localdomain", ".internal", ".lan", ".home.arpa")):
            return False
        labels = host.split(".")
        return (
            len(host) <= 253 and len(labels) >= 2 and not labels[-1].isdigit()
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)
        )
    return address.is_global and not address.is_multicast and "%" not in host


def product_photo(image: str | None, provider_id: str) -> str | None:
    if not isinstance(image, str) or not image.strip():
        return None
    image = image.strip()
    if any(ord(character) < 32 or ord(character) == 127 for character in image) or "\\" in image:
        return None
    try:
        reference = urlparse(image)
        if reference.scheme and (reference.scheme not in {"https", "http"} or not reference.netloc):
            return None
        if image.startswith("~/"):
            return None
        if provider_id == "canboso":
            image = urljoin("https://canboso.com/", image)
        parsed = urlparse(image)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username or parsed.password:
            return None
        if ("[" in parsed.netloc or "]" in parsed.netloc) and not re.fullmatch(r"\[[^\[\]]+\](?::[0-9]+)?", parsed.netloc):
            return None
        if parsed.port == 0:
            return None
        if not allowed_image_host(parsed.hostname):
            return None
        normalized = httpx.URL(image).copy_with(fragment=None)
        if not allowed_image_host(normalized.host):
            return None
        return str(normalized)
    except (ValueError, httpx.InvalidURL):
        return None


@dataclass(frozen=True)
class ApprovedLogo:
    url: str
    source_url: str


OFFICIAL_LOGOS: dict[tuple[str, str], ApprovedLogo] = {}


@dataclass(frozen=True)
class CatalogImage:
    data: bytes
    identity: str


class LocalImageSource(Protocol):
    async def provider_image(self, image: str | None, product_ref: tuple[str, str] | None) -> CatalogImage | None: ...

    async def official_logo(self, product_ref: tuple[str, str] | None) -> CatalogImage | None: ...


def normalize_photo(data: bytes) -> CatalogImage | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP", "GIF", "BMP", "ICO")) as original:
                if original.width * original.height > 16_000_000:
                    return None
                original.verify()
            with Image.open(BytesIO(data)) as original:
                original.seek(0)
                original.load()
                picture = ImageOps.exif_transpose(original).convert("RGBA")
                picture.thumbnail((1600, 1600))
                alpha = picture.getchannel("A")
                if alpha.getbbox() is None:
                    return None
                color = (255, 255, 255)
                if alpha.getextrema()[0] < 255:
                    mean = ImageStat.Stat(picture.convert("RGB"), mask=alpha).mean
                    if sum(mean) / 3 > 190:
                        color = (24, 32, 44)
                background = Image.new("RGB", picture.size, color)
                background.paste(picture, mask=alpha)
                width, height = background.size
                padded = (max(width, (height + 19) // 20), max(height, (width + 19) // 20))
                if padded != background.size:
                    canvas = Image.new("RGB", padded, color)
                    canvas.paste(background, ((padded[0] - width) // 2, (padded[1] - height) // 2))
                    background = canvas
                output = BytesIO()
                background.save(output, format="JPEG", quality=90)
        content = output.getvalue()
        if len(content) > MAX_DOWNLOAD:
            return None
        return CatalogImage(content, hashlib.sha256(content).hexdigest())
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError, OverflowError,
            Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None


async def public_address(url: str) -> bool:
    parsed = httpx.URL(url)
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parsed.host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
        return bool(addresses) and all(ipaddress.ip_address(address[4][0]).is_global for address in addresses)
    except (OSError, ValueError):
        return False


class CatalogImages:
    def __init__(self, *, client: httpx.AsyncClient | None = None,
                 logos: Mapping[tuple[str, str], ApprovedLogo] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 address_check: Callable[[str], Awaitable[bool]] = public_address,
                 local_assets: LocalImageSource | None = None, allow_remote: bool = True) -> None:
        self._client = client
        self._owns_client = client is None
        self._logos = dict(OFFICIAL_LOGOS if logos is None else logos)
        self._clock = clock
        self._address_check = address_check
        self._local_assets = local_assets
        self._allow_remote = allow_remote
        self._cache: OrderedDict[str, tuple[float, CatalogImage | None]] = OrderedDict()
        self._file_ids: OrderedDict[str, str] = OrderedDict()
        self._lock = asyncio.Lock()
        self._cache_bytes = 0

    async def get(self, image: str | None, product_ref: tuple[str, str] | None = None) -> CatalogImage | None:
        if self._local_assets:
            local = await self._local_assets.provider_image(image, product_ref)
            if local:
                return local
        provider_id = product_ref[0] if product_ref else ""
        candidates = []
        original = product_photo(image, provider_id)
        if original and self._allow_remote:
            candidates.append(original)
        for url in candidates:
            asset = await self._get_url(url)
            if asset is not None:
                return asset
        if self._local_assets:
            official_local = await self._local_assets.official_logo(product_ref)
            if official_local:
                return official_local
        candidates = []
        logo = self._logos.get(product_ref) if product_ref else None
        if logo and self._allow_remote:
            official = product_photo(logo.url, "")
            source = product_photo(logo.source_url, "")
            if official and source and official.startswith("https://") and source.startswith("https://"):
                candidates.append(official)
        for url in dict.fromkeys(candidates):
            asset = await self._get_url(url)
            if asset is not None:
                return asset
        return None

    async def original(self, image: str | None, provider_id: str) -> bytes | None:
        url = product_photo(image, provider_id)
        if not url:
            return None
        try:
            data = await asyncio.wait_for(self._download(url), timeout=15)
        except TimeoutError:
            return None
        if data and await asyncio.to_thread(normalize_photo, data):
            return data
        return None

    async def _get_url(self, url: str) -> CatalogImage | None:
        async with self._lock:
            entry = self._cache.get(url)
            if entry is not None and entry[0] > self._clock():
                self._cache.move_to_end(url)
                return entry[1]
            try:
                data = await asyncio.wait_for(self._download(url), timeout=15)
            except TimeoutError:
                data = None
            asset = await asyncio.to_thread(normalize_photo, data) if data else None
            old = self._cache.pop(url, None)
            if old and old[1]:
                self._cache_bytes -= len(old[1].data)
            self._cache[url] = (self._clock() + (3600 if asset else 120), asset)
            self._cache_bytes += len(asset.data) if asset else 0
            while len(self._cache) > 32 or self._cache_bytes > MAX_CACHE_BYTES:
                discarded = self._cache.popitem(last=False)[1][1]
                self._cache_bytes -= len(discarded.data) if discarded else 0
            return asset

    async def _download(self, url: str) -> bytes | None:
        if self._client is None:
            self._client = httpx.AsyncClient(trust_env=False)
        try:
            for _attempt in range(4):
                if not await asyncio.wait_for(self._address_check(url), timeout=5):
                    return None
                async with self._client.stream(
                    "GET", url, headers={"Accept": "image/*"},
                    timeout=httpx.Timeout(10, connect=5), follow_redirects=False,
                ) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        url = product_photo(urljoin(url, location), "") if location else None
                        if not url:
                            return None
                        continue
                    if response.status_code != 200:
                        return None
                    if int(response.headers.get("content-length", "0")) > MAX_DOWNLOAD:
                        return None
                    content = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=65536):
                        content.extend(chunk)
                        if len(content) > MAX_DOWNLOAD:
                            return None
                    return bytes(content)
        except (httpx.HTTPError, ValueError, OSError, TimeoutError):
            return None
        return None

    def file_id(self, image: CatalogImage) -> str | None:
        return self._file_ids.get(image.identity)

    def forget_file_id(self, image: CatalogImage) -> None:
        self._file_ids.pop(image.identity, None)

    def remember(self, image: CatalogImage, message: object) -> None:
        photos = getattr(message, "photo", None)
        if photos:
            self._file_ids[image.identity] = photos[-1].file_id
            self._file_ids.move_to_end(image.identity)
            while len(self._file_ids) > 64:
                self._file_ids.popitem(last=False)

    async def aclose(self) -> None:
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None
        self._cache.clear()
        self._cache_bytes = 0
        self._file_ids.clear()
