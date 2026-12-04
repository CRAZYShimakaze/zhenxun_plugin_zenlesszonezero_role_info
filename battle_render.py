"""绝区零战绩图片渲染。"""

from __future__ import annotations

import asyncio
import base64
import copy
from io import BytesIO
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape


_ROOT = Path(__file__).resolve().parent
_TEMPLATES = _ROOT / "templates"
_ALLOWED_DOMAINS = ("mihoyo.com", "miyoushe.com", "hoyoverse.com", "hoyolab.com")
_MAX_IMAGE_BYTES = 4 * 1024 * 1024
_ENV = Environment(loader=FileSystemLoader(str(_TEMPLATES)), autoescape=select_autoescape(("html",)))


def _trusted_url(url: object) -> bool:
    if not isinstance(url, str) or not url or any(char.isspace() for char in url):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        return (
            parsed.scheme.lower() == "https"
            and parsed.username is None and parsed.password is None
            and parsed.port in (None, 443)
            and any(host == domain or host.endswith("." + domain) for domain in _ALLOWED_DOMAINS)
        )
    except ValueError:
        return False


async def _fetch_icon(client: httpx.AsyncClient, semaphore: asyncio.Semaphore, url: str) -> str | None:
    async with semaphore:
        for _ in range(4):
            if not _trusted_url(url):
                return None
            try:
                async with client.stream("GET", url, follow_redirects=False) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            return None
                        url = urljoin(url, location)
                        continue
                    response.raise_for_status()
                    content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                    if content_type and not (content_type.startswith("image/") or content_type == "application/octet-stream"):
                        return None
                    if int(response.headers.get("content-length") or 0) > _MAX_IMAGE_BYTES:
                        return None
                    chunks, size = [], 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > _MAX_IMAGE_BYTES:
                            return None
                        chunks.append(chunk)
                return await asyncio.to_thread(_normalize_icon, b"".join(chunks))
            except (httpx.HTTPError, ValueError):
                return None
    return None


def _normalize_icon(data: bytes) -> str | None:
    try:
        from PIL import Image

        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > 4_000_000:
                return None
            image.seek(0)
            image.thumbnail((256, 256), Image.Resampling.LANCZOS)
            output = BytesIO()
            image.convert("RGBA").save(output, format="PNG")
            return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")
    except Exception:
        return None


async def _embed_icons(report: dict) -> dict:
    report = copy.deepcopy(report)
    items = []
    for row in report.get("rows", []):
        items.append(row)
        items.extend(row.get("avatars", []))
    urls = {item.get("icon") for item in items if _trusted_url(item.get("icon"))}
    if urls:
        semaphore = asyncio.Semaphore(8)
        async with httpx.AsyncClient(timeout=httpx.Timeout(12, connect=5), follow_redirects=False) as client:
            results = await asyncio.gather(*(_fetch_icon(client, semaphore, url) for url in urls))
        images = dict(zip(urls, results))
    else:
        images = {}
    for item in items:
        item["icon"] = images.get(item.get("icon")) or ""
    return report


def render_battle_html(report: dict) -> str:
    """渲染已内嵌图标的数据，不允许 HTML 直接访问远程 URL。"""
    cleaned = copy.deepcopy(report)
    for row in cleaned.get("rows", []):
        for item in [row, *row.get("avatars", [])]:
            icon = item.get("icon", "")
            if not isinstance(icon, str) or not icon.startswith("data:image/png;base64,"):
                item["icon"] = ""
    return _ENV.get_template("zzz_battle.html").render(
        report=cleaned,
        font_uri=(_ROOT / "res" / "fonts" / "hywh.ttf").as_uri(),
    )


async def render_battle_report(report: dict) -> bytes:
    from nonebot import require

    require("nonebot_plugin_htmlrender")
    from nonebot_plugin_htmlrender import html_to_pic

    html = render_battle_html(await _embed_icons(report))
    return await html_to_pic(
        html=html,
        template_path=_TEMPLATES.as_uri() + "/",
        type="png",
        device_scale_factor=2,
        viewport={"width": 720, "height": 10},
        screenshot_timeout=30_000,
    )
