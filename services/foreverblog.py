"""十年之约「今天读什么」挂件：服务端抓取，用本站样式渲染。

抓取失败时不能让侧栏空白半小时：
- 超时放宽到 8 秒并重试一次（服务器出网慢或偶发抖动）
- 用常见浏览器 UA / Accept，避免被 CDN 当成爬虫直接 403
- 失败结果只缓存 2 分钟，下一批请求就会重试
- 失败原因写进日志，方便在宝塔日志里定位
"""

from __future__ import annotations

import html
import logging
import re
import time

import requests

WIDGET_URL = "https://www.foreverblog.cn/widget/today.html?theme=dark"
WORMHOLE_URL = "https://www.foreverblog.cn/go.html"
ABOUT_URL = "https://www.foreverblog.cn/about.html"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
TTL = 1800
# 抓取失败后的重试间隔：短暂抖动不要影响半小时
FAIL_TTL = 120
TIMEOUT = 8

logger = logging.getLogger(__name__)

_cache: dict = {"ts": 0.0, "data": None}

_ARTICLE_RE = re.compile(
    r'<a class="article" href="([^"]+)"[^>]*>(.*?)</a>\s*<small>(.*?)</small>',
    re.S,
)
# 备用解析：结构微调（class 改名、small 换位置）时仍能取到标题与来源
_FALLBACK_RE = re.compile(r'<a class="article" href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_SMALL_RE = re.compile(r"<small[^>]*>(.*?)</small>", re.S)
_WORMHOLE_RE = re.compile(r'<a class="wormhole" href="([^"]+)"', re.S)

_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.foreverblog.cn/",
}


def _clean(value: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", value or "")).strip()


def _get(url: str) -> requests.Response:
    """请求一次；超时或连接错误时再试一次。"""
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            return requests.get(
                url, timeout=TIMEOUT, headers=_HEADERS, allow_redirects=True
            )
        except requests.RequestException as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.4)
    raise last_exc  # type: ignore[misc]


def _parse_articles(raw: str) -> list[dict]:
    articles: list[dict] = []
    seen: set[str] = set()

    def _push(url: str, title: str, source: str) -> None:
        title = _clean(title)
        url = html.unescape(url or "")
        if not title or url in seen:
            return
        if not url.lower().startswith(("http://", "https://")):
            return
        seen.add(url)
        articles.append({"url": url, "title": title, "source": _clean(source)})

    for url, title, source in _ARTICLE_RE.findall(raw):
        _push(url, title, source)

    if not articles:
        # 结构变化时的兜底：文章链接后紧跟的 <small> 当作来源
        smalls = [_clean(s) for s in _SMALL_RE.findall(raw)]
        for index, (url, title) in enumerate(_FALLBACK_RE.findall(raw)):
            _push(url, title, smalls[index] if index < len(smalls) else "")

    return articles[:2]


def _fetch() -> dict:
    data = {"articles": [], "wormhole": WORMHOLE_URL, "about": ABOUT_URL}
    try:
        resp = _get(WIDGET_URL)
    except Exception as exc:
        logger.warning("十年之约挂件抓取失败：%s: %s", type(exc).__name__, exc)
        return data

    if resp.status_code >= 400:
        logger.warning("十年之约挂件抓取返回 HTTP %s（%s）", resp.status_code, WIDGET_URL)
        return data

    raw = resp.text or ""
    data["articles"] = _parse_articles(raw)
    if not data["articles"]:
        logger.warning(
            "十年之约挂件页面结构未匹配：HTTP %s，正文 %s 字节，请检查 %s",
            resp.status_code,
            len(raw),
            WIDGET_URL,
        )

    match = _WORMHOLE_RE.search(raw)
    if match:
        wormhole = html.unescape(match.group(1))
        if wormhole.lower().startswith(("http://", "https://")):
            data["wormhole"] = wormhole
    return data


def widget() -> dict:
    """缓存 30 分钟；抓取失败时保留上一次成功结果，2 分钟后重试。"""
    now = time.time()
    cached = _cache.get("data")
    if cached is not None and now - float(_cache.get("ts") or 0) < TTL:
        return cached

    data = _fetch()
    if data["articles"]:
        _cache["data"] = data
        _cache["ts"] = now
        return data

    # 失败：把过期时间改成 2 分钟后，避免抖动导致半小时空白
    _cache["ts"] = now - TTL + FAIL_TTL
    if cached is not None:
        return cached  # 有旧数据就继续展示，不要变成空白
    _cache["data"] = data
    return data
