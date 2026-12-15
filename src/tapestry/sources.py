"""Any source as passages: what a reading is made of, whatever was read (docs/primitives/EPISODE.md).

    read(url) -> {"title", "url", "sections": [(heading, text), ...]} or raises Unreadable
    read_public(url) -> the same, for a machine that reads on others' behalf: only what is on the
                        public web, never what its own machine or network can reach

A source is anything with an address: a wiki page goes through its site's API, so its furniture
is left out; an arXiv abstract or PDF is read as its HTML version; other HTML as sections under
its headings; a PDF through pdftotext; plain text by paragraphs. A section too long for one
passage is split at paragraphs, so nothing is cut. A source that can't be read raises
Unreadable, with why, and is never returned empty.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import tempfile
import urllib.parse
import urllib.request
from html import unescape
from html.parser import HTMLParser
from typing import Callable

AGENT = "tapestry/0 (reads a source an agent asked to learn from, once)"
PASSAGE = 7_500   # the most one passage holds: under what a drawer is shown of one turn
MIN_SECTION_CHARS = 80

SKIPPED_CLASSES = {"navbox", "reference", "references", "mw-editsection", "toc", "gallery", "noprint",
                   "mw-references-wrap", "reflist", "hatnote", "thumbcaption", "wikia-gallery", "metadata",
                   "mw-empty-elt", "sistersitebox", "navigation-not-searchable"}
SKIPPED_SECTIONS = {"references", "gallery", "external links", "see also", "navigation", "notes", "further reading",
                    "videos", "trivia", "citations", "bibliography", "sources"}
VOID = {"br", "img", "hr", "input", "meta", "link", "wbr", "source", "col", "area"}


class _Sections(HTMLParser):
    """A rendered page as its sections of plain text, without its furniture."""

    def __init__(self) -> None:
        super().__init__()
        self.sections: list[list[str]] = [["", ""]]   # [heading, text]
        self._open: list[bool] = []                   # per open element: is it skipped
        self._heading: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag in VOID:
            return
        classes = set((dict(attrs).get("class") or "").split())
        self._open.append(bool(self._open and self._open[-1]) or tag in ("script", "style", "sup")
                          or bool(classes & SKIPPED_CLASSES))
        if tag in ("h2", "h3") and not self._open[-1]:
            self._heading = []
        elif tag in ("p", "li", "tr", "div", "h4", "dd", "dt") and not self._open[-1]:
            self.sections[-1][1] += "\n"

    def handle_endtag(self, tag):
        if tag in VOID or not self._open:
            return
        self._open.pop()
        if tag in ("h2", "h3") and self._heading is not None:
            self.sections.append(["".join(self._heading).strip(), ""])
            self._heading = None
        elif tag in ("td", "th"):
            self.sections[-1][1] += " "

    def handle_data(self, data):
        if self._open and self._open[-1]:
            return
        if self._heading is not None:
            self._heading.append(data)
        else:
            self.sections[-1][1] += data


def sections(html: str) -> list[tuple[str, str]]:
    p = _Sections()
    p.feed(html)
    out = []
    for heading, text in p.sections:
        text = "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
        if heading.lower() not in SKIPPED_SECTIONS and len(text) >= MIN_SECTION_CHARS:
            out.append((heading, text))
    return out



class Unreadable(Exception):
    pass


# IPv6 ranges Python calls global that can lead to a private address: two that carry an IPv4
# address inside them, and the retired site-local range.
_LEADS_INSIDE = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "2002::/16", "fec0::/10")]


def _is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast and not any(ip in n for n in _LEADS_INSIDE)


class _PublicHTTP(http.client.HTTPConnection):
    def connect(self) -> None:
        # Connects to the address it checked: looking the name up again could give another one.
        found = [where[:2] for *_, where in socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)]
        if not all(_is_public(address) for address, _ in found):
            raise OSError(f"{self.host} isn't on the public web")
        for i, where in enumerate(found, 1):
            try:
                self.sock = socket.create_connection(where, self.timeout)
                return
            except OSError:
                if i == len(found):
                    raise


class _PublicHTTPS(http.client.HTTPSConnection, _PublicHTTP):
    """HTTPSConnection wraps whatever connection the next class makes, which is _PublicHTTP's."""


class _PublicHandler(urllib.request.HTTPHandler, urllib.request.HTTPSHandler):
    def http_open(self, req):
        return self.do_open(_PublicHTTP, req)

    def https_open(self, req):
        return self.do_open(_PublicHTTPS, req)


def _public_opener() -> urllib.request.OpenerDirector:
    """Every redirect is opened here too, so it is checked like the first address. Built by hand
    because build_opener adds proxies and FTP, which would connect without the check."""
    opener = urllib.request.OpenerDirector()
    for handler in (_PublicHandler, urllib.request.HTTPRedirectHandler, urllib.request.HTTPDefaultErrorHandler,
                    urllib.request.HTTPErrorProcessor, urllib.request.UnknownHandler):
        opener.add_handler(handler())
    return opener


Fetch = Callable[[str], tuple[bytes, str, str]]


def _fetch(url: str, open_: Callable = urllib.request.urlopen) -> tuple[bytes, str, str]:
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    try:
        with open_(req, timeout=40) as r:
            return r.read(), r.headers.get("Content-Type", ""), r.geturl()
    except Exception as e:
        raise Unreadable(f"couldn't fetch {url}: {type(e).__name__}: {e}") from None


def _fetch_public(url: str) -> tuple[bytes, str, str]:
    return _fetch(url, _public_opener().open)


def _split(sections: list[tuple[str, str]]) -> list[tuple[str, str]]:
    out = []
    for heading, text in sections:
        if len(text) <= PASSAGE:
            out.append((heading, text))
            continue
        part, n = "", 1
        for para in text.split("\n"):
            while len(para) > PASSAGE:          # one paragraph longer than a passage
                if part:
                    out.append((f"{heading} (part {n})".strip(), part)); n += 1; part = ""
                out.append((f"{heading} (part {n})".strip(), para[:PASSAGE])); n += 1
                para = para[PASSAGE:]
            if part and len(part) + len(para) + 1 > PASSAGE:
                out.append((f"{heading} (part {n})".strip(), part)); n += 1; part = ""
            part = f"{part}\n{para}" if part else para
        if part:
            out.append((f"{heading} (part {n})".strip() if n > 1 else heading, part))
    return out


def _mediawiki(url: str, fetch: Fetch) -> dict | None:
    """A wiki page through its site's own API, so the site's furniture is left out."""
    u = urllib.parse.urlparse(url)
    if "/wiki/" not in u.path:
        return None
    title = urllib.parse.unquote(u.path.split("/wiki/", 1)[1]).replace("_", " ")
    for api in (f"{u.scheme}://{u.netloc}/w/api.php", f"{u.scheme}://{u.netloc}/api.php"):
        q = urllib.parse.urlencode({"action": "parse", "page": title, "prop": "text", "format": "json",
                                    "redirects": 1, "formatversion": 2})
        try:
            body, _, _ = fetch(f"{api}?{q}")
            parsed = json.loads(body).get("parse")
        except (Unreadable, ValueError):
            continue
        if parsed and (found := sections(parsed["text"])):
            base = api.rsplit("/", 1)[0].removesuffix("/w")
            return {"title": parsed["title"], "sections": found,
                    "url": f"{base}/wiki/{urllib.parse.quote(parsed['title'].replace(' ', '_'))}"}
    return None


def _title(html: str, fallback: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    return " ".join(unescape(m.group(1)).split()) if m else fallback


def markdown(text: str, fallback: str) -> dict:
    """A Markdown document as its title and its sections under its headings, nested headings named
    with the ones above them, so a passage says where in the document it sits. Fenced code is never
    taken for a heading. Raises Unreadable when it says nothing."""
    title, trail, buf, out, fence = "", [], [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        m = None if fence else re.match(r"(#{1,4})\s+(.*?)\s*#*\s*$", line)
        if m is None:
            buf.append(line)
            continue
        if "".join(buf).strip():
            out.append((" > ".join(trail), "\n".join(buf).strip()))
        buf, level = [], len(m.group(1))
        if level == 1 and not title:
            title = m.group(2)
        trail = trail[:level - 1] + [m.group(2)]
    if "".join(buf).strip():
        out.append((" > ".join(trail), "\n".join(buf).strip()))
    found = _split(out)
    if not found:
        raise Unreadable(f"nothing readable in {fallback}")
    return {"title": title or fallback, "sections": found}


def read_public(url: str) -> dict:
    return read(url, _fetch_public)


def read(url: str, fetch: Fetch = _fetch) -> dict:
    url = url.strip()
    if not re.match(r"https?://", url):
        raise Unreadable(f"{url!r} is not a web address")
    page = _mediawiki(url, fetch)
    if page is None:
        m = re.match(r"https?://(?:www\.)?arxiv\.org/(?:abs|pdf|html)/([^?#]+?)(?:\.pdf)?/?$", url)
        if m:
            url = f"https://arxiv.org/html/{m.group(1)}"
        body, kind, final = fetch(url)
        if "pdf" in kind or body[:5] == b"%PDF-":
            if not shutil.which("pdftotext"):
                raise Unreadable("this is a PDF and pdftotext isn't installed")
            with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
                f.write(body); f.flush()
                text = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True,
                                      text=True, timeout=120).stdout
            paras = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text) if p.strip()]
            page = {"title": final.rsplit("/", 1)[-1], "url": final, "sections": [("", "\n".join(paras))]}
        elif "html" in kind or body.lstrip()[:1] == b"<":
            html = body.decode("utf-8", "replace")
            page = {"title": _title(html, final), "url": final, "sections": sections(html)}
        else:
            text = body.decode("utf-8", "replace")
            page = {"title": final.rsplit("/", 1)[-1], "url": final,
                    "sections": [("", "\n".join(" ".join(p.split()) for p in re.split(r"\n\s*\n", text)))]}
    page["sections"] = _split([(h, t) for h, t in page["sections"] if t.strip()])
    if not page["sections"]:
        raise Unreadable(f"nothing readable at {url}")
    return page
