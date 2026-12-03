"""Read publicly available Douyin work pages, profile cards, and media."""
import json
import re
import time
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PAGES = ("douyin.com", "iesdouyin.com")
MEDIA = (*PAGES, "douyinvod.com", "bytevod.com", "douyincdn.com")
URL = re.compile(r"https?://[A-Za-z0-9./?=&_%#+:~@-]+", re.I)
VIDEO = re.compile(r"/(?:share/|m/)?video/(\d{8,22})/?$")
PROFILE = re.compile(r"/user/[A-Za-z0-9_-]{4,180}/?$")


def allowed(url, domains):
    try:
        u = urlsplit(url)
        return (u.scheme == "https" and not u.username and not u.password
                and u.port in (None, 443) and any(u.hostname == d or
                (u.hostname or "").endswith("." + d) for d in domains))
    except (TypeError, ValueError):
        return False


def normalize(url):
    if not allowed(url, PAGES):
        return None
    u = urlsplit(url)
    match = VIDEO.fullmatch(u.path)
    key = match[1] if match else parse_qs(u.query).get("modal_id", [""])[0]
    if re.fullmatch(r"\d{8,22}", key):
        return "https://www.douyin.com/video/" + key
    if u.hostname == "v.douyin.com" and re.fullmatch(r"/[A-Za-z0-9_-]+/?", u.path):
        return "https://v.douyin.com/" + u.path.strip("/") + "/"
    if PROFILE.fullmatch(u.path):
        return "https://www.douyin.com" + u.path.rstrip("/")


def links(text):
    found = (normalize(m[0].rstrip(".,:")) for m in URL.finditer(text))
    return list(dict.fromkeys(url for url in found if url))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch(url, domains, limit, stream=None):
    opener = build_opener(NoRedirect)
    deadline = time.monotonic() + (120 if stream else 25)
    for _ in range(6):
        if not allowed(url, domains):
            raise ValueError("不支持该跳转地址。")
        try:
            response = opener.open(Request(url, headers={"User-Agent": "Mozilla/5.0",
                                   "Accept-Encoding": "identity"}), timeout=12)
        except HTTPError as exc:
            with exc:
                if exc.code in (301, 302, 303, 307, 308) and exc.headers.get("Location"):
                    url = urljoin(url, exc.headers["Location"])
                    continue
                raise ValueError(f"来源站点返回 HTTP {exc.code}。") from exc
        with response:
            data = bytearray()
            count = 0
            while chunk := response.read(65536):
                count += len(chunk)
                if count > limit or time.monotonic() > deadline:
                    raise ValueError("文件过大或读取超时。")
                if stream is None:
                    data.extend(chunk)
                else:
                    stream.write(chunk)
            return url, bytes(data)
    raise ValueError("链接跳转次数过多。")


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cards = {}
        self.meta = {}
        self.media = []
        self.script = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            self.meta[a.get("property") or a.get("name")] = a.get("content") or ""
        if tag == "script":
            self.script = []
        if tag == "a":
            link = normalize(urljoin("https://www.douyin.com", a.get("href") or ""))
            if link and "/video/" in link:
                self.cards.setdefault(link, {"url": link, "title": a.get("title") or ""})
        if tag in ("video", "source") and allowed(a.get("src") or "", MEDIA):
            self.media.append(a["src"])

    def handle_data(self, text):
        if self.script is not None:
            self.script.append(text)

    def handle_endtag(self, tag):
        if tag != "script" or self.script is None:
            return
        raw = "".join(self.script).strip()
        self.script = None
        if raw.startswith(("%7B", "%5B")):
            raw = unquote(raw)
        if raw.startswith("window._ROUTER_DATA"):
            raw = raw.partition("=")[2].strip().rstrip(";")
        if not raw.startswith(("{", "[")):
            return
        try:
            stack = [json.loads(raw)]
        except (ValueError, RecursionError):
            return
        while stack:
            obj = stack.pop()
            if isinstance(obj, list):
                stack.extend(obj)
            if not isinstance(obj, dict):
                continue
            stack.extend(obj.values())
            key = str(obj.get("aweme_id") or obj.get("awemeId") or "")
            if not re.fullmatch(r"\d{8,22}", key):
                continue
            url = "https://www.douyin.com/video/" + key
            video = obj.get("video") or {}
            play = (video.get("play_addr") or video.get("playAddr") or {}) if isinstance(video, dict) else {}
            urls = (play.get("url_list") or play.get("urlList") or []) if isinstance(play, dict) else []
            author = obj.get("author") or {}
            self.cards[url] = {
                "url": url, "title": str(obj.get("desc") or "")[:500],
                "author": str(author.get("nickname") or "")[:180] if isinstance(author, dict) else "",
                "author_id": (author.get("sec_uid") or author.get("secUid")) if isinstance(author, dict) else None,
                "published": obj.get("create_time") or obj.get("createTime"),
                "media": [u for u in urls if isinstance(u, str) and allowed(u, MEDIA)],
            }


def inspect_page(url):
    final, body = fetch(url, PAGES, 6 * 1024**2)
    canonical = normalize(final)
    if not canonical:
        raise ValueError("公开页面未返回可识别的作品或主页。")
    page = Page()
    page.feed(body.decode("utf-8", "replace"))
    return canonical, page
