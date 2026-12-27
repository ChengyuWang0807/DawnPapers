"""公开采集共用的只读 HTTPS 通道。无账户状态，限制主机、频率与响应大小。"""

from html.parser import HTMLParser
import re
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

from .offline_evidence import public_text


HOSTS = frozenset({
    "antigravityreset.org", "aistudio.google.com", "developers.openai.com", "learn.chatgpt.com",
    "arxiv.org", "export.arxiv.org", "huggingface.co", "github.com", "api.github.com",
    "openai.com", "deepmind.google", "status.openai.com", "status.claude.com",
    "resetnow.ai", "codex-reset.com", "help.openai.com", "news.ycombinator.com",
    "hn.algolia.com", "x.com", "publish.x.com", "support.claude.com", "antigravity.google",
})
_lock = Lock()
_next = {}


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def trusted(url, hosts=HOSTS):
    if not isinstance(url, str) or len(url) > 2048 or re.search(r'[\s\\\x00-\x1f\x7f<>"]', url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.netloc in hosts and parts.netloc in HOSTS
                and not parts.fragment and not re.search(r"/\.{1,2}(/|$)", parts.path))
    except ValueError:
        return False


def check(cancelled):
    if cancelled():
        raise InterruptedError("采集已停止")


def _pace(host, cancelled, end):
    while True:
        check(cancelled)
        with _lock:
            now = monotonic()
            if now >= end:
                raise TimeoutError
            wait = _next.get(host, 0) - now
            if wait <= 0:
                _next[host] = now + (3.1 if host in ("export.arxiv.org", "arxiv.org") else 0.4)
                return
        sleep(min(wait, 0.1))


def get(url, cancelled, *, limit=4_000_000, timeout=14):
    """只允许同一 HTTPS 主机内两次重定向，按原始响应字节计上限。"""
    end = monotonic() + timeout
    opener = build_opener(_NoRedirect)
    for _ in range(3):
        if not trusted(url):
            raise ValueError("不支持的公开地址")
        host = urlsplit(url).netloc
        _pace(host, cancelled, end)
        request = Request(url, headers={"User-Agent": "DawnPapers/1.0", "Accept-Encoding": "identity"})
        try:
            response = opener.open(request, timeout=min(8, max(0.1, end - monotonic())))
        except HTTPError as exc:
            with exc:
                if exc.code not in (301, 302, 303, 307, 308) or not exc.headers.get("Location"):
                    raise
                target = urljoin(url, exc.headers["Location"])
                if not trusted(target, {host}):
                    raise ValueError("跨站重定向已拒绝") from None
                url = target
                continue
        with response:
            length = response.headers.get("Content-Length")
            encoding = response.headers.get("Content-Encoding", "identity").lower()
            if (response.status != 200 or encoding not in ("identity", "gzip")
                    or (length and not 0 <= int(length) <= limit)):
                raise ValueError("响应状态、编码或大小异常")
            data = bytearray()
            while True:
                check(cancelled)
                if monotonic() >= end:
                    raise TimeoutError
                chunk = response.read1(min(65536, limit + 1 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError("响应超过大小限制")
            if not data or (length and len(data) != int(length)):
                raise ValueError("响应为空或不完整")
            if encoding == "gzip":
                # 部分 RSS 即使请求 identity 也会压缩，传输和展开分别限长。
                decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
                try:
                    data = decoder.decompress(data, limit + 1)
                except zlib.error as exc:
                    raise ValueError("压缩数据异常") from exc
                if not data or len(data) > limit or not decoder.eof or decoder.unused_data:
                    raise ValueError("压缩数据不完整或展开超限")
            return bytes(data)
    raise ValueError("重定向次数超限")


def clean(value, limit=1800):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def excerpt(value):
    """公开示例也可能含本地路径，入库前采用与离线证据相同的省略规则。"""
    value = public_text(value)
    return "“" + value + "”" if value.startswith(("/", "\\")) else value


class Text(HTMLParser):
    """只收取静态文本，可限定正文容器，忽略脚本及样式。"""

    def __init__(self, html, selector=None):
        super().__init__()
        self.parts = []
        self.meta = {}
        self.selection = selector
        self.scope = None
        self.depth = 0
        self.skip = None
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in {"script", "style", "svg", "noscript", "template"}:
            self.skip = tag
            return
        attrs = dict(attrs)
        if tag == "meta":
            self.meta[attrs.get("property") or attrs.get("name")] = attrs.get("content") or ""
        if tag == "relative-time" and attrs.get("datetime"):
            self.meta.setdefault("time", attrs["datetime"])
        if self.scope == tag:
            self.depth += 1
        elif self.scope is None and self.selection and self.selection(tag, attrs):
            self.scope = tag
            self.depth = 1

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip:
                self.skip = None
        elif tag == self.scope:
            self.depth -= 1
            if not self.depth:
                self.scope = None

    def handle_data(self, data):
        if not self.skip and (not self.selection or self.scope):
            self.parts.append(data)

    def text(self, limit=1800):
        return clean(" ".join(self.parts), limit)
