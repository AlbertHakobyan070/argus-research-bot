"""The fetch chain (v4 spec §2.8): one source → markdown on disk.

Rungs, in ``FetchConfig.chain`` order, first success wins:

- ``exa_text``     the search hit already carries Exa's page text — no request,
                   unless its formulas came flattened (``_flattened``): then the page
                   is read once through ``native``, and Exa's text stays unless that
                   has the LaTeX;
- ``native``       httpx + trafilatura / pypdf, by URL class: arXiv → ar5iv HTML,
                   else arXiv's own, else the PDF; a GitHub repo → its raw README;
                   a PDF → pypdf, each page's displayed formulas after it as LaTeX
                   (``formula_reader``, the ``ocr`` install group); anything else →
                   ``trafilatura.extract(html, include_links=False,
                   favor_recall=True)`` with every formula as LaTeX (``_with_latex``)
                   and every block of code in a fence (``_with_code``);
- ``exa_contents`` ``POST https://api.exa.ai/contents`` (the page taken from the
                   ledger's cap — or only counted, for a pinned source — and
                   ``costDollars`` added to it);
- ``intel_*``      the intel-stack scripts (snatch / crawl / stealth) — in the
                   chain only when both ``INTEL_*`` paths exist (checked at import);
- ``scrapling``    Scrapling's ``Fetcher`` (curl_cffi with a browser's TLS and
                   headers, no browser), then the same text extraction as ``native``
                   — the ``web`` install group;
- ``jina``         Jina Reader (``https://r.jina.ai/<url>``): Jina's servers render
                   the page and return its text. It sends the page address to Jina
                   AI; keyless it is spaced ``JINA_KEYLESS_INTERVAL_S`` apart
                   (``JINA_API_KEY``, when set, lifts that);
- ``browser``      headless Chromium through Playwright, one page at a time
                   (``_BROWSER_LOCK``), images, media and fonts not loaded, then the
                   ``native`` text extraction — the ``web`` install group plus the
                   Chromium build (``python -m playwright install chromium``).

A rung whose package is not installed is not in the chain (``available_chain``);
``missing_rungs`` names what a chain asks for that this install cannot run, and
``status`` describes every rung for ``/engines`` and the console. Word,
PowerPoint and Excel files are converted by MarkItDown (the ``convert`` install
group) in ``native`` and ``scrapling``; without it such a file fails its rung
with the install command.

Guards (spec §2.8, WP-B review):

- the URL is read the WHATWG way first (``\\`` is ``/`` in an http(s) URL), for
  every rung, so the host the guard checks is the host any rung reaches;
- before every network rung, and on every redirect hop of ``native``, every
  address the host resolves to must be global — an IPv6 address carrying an
  IPv4 one (mapped, compatible, NAT64) is judged by that IPv4 — and must not be
  this server's own endpoint (the proxy, the console's public URL; compared by
  normalised name and port, never by address); else ``error = "refused: private
  address (…)"`` and the chain stops;
- ``native`` sends each hop to the address the guard checked — never a second
  DNS lookup — with the original ``Host`` header and TLS ``sni_hostname``;
  through an HTTP(S) proxy from the environment (httpx's ``trust_env``
  selection, ``NO_PROXY`` included) the hop goes by name instead: the proxy
  resolves it, so the pin cannot apply (the guard still checks first);
- every download stops at ``FetchConfig.max_bytes`` decoded bytes: requests send
  ``Accept-Encoding: gzip, deflate``, bodies go through a bounded decompressor,
  any other ``Content-Encoding`` is refused. Text on disk is capped at
  ``max_chars_on_disk``;
- ``scrapling`` follows redirects itself, each hop through the guard and pinned
  to the checked addresses (curl's ``RESOLVE``, for the host as the guard read
  it: the URL curl gets carries that spelling), the transfer capped by curl's
  ``MAXFILESIZE_LARGE`` (on the decoded bytes). As in ``native``, an HTTP(S)
  proxy from the environment resolves the name itself, so the pin cannot apply
  through one (libcurl reads those variables);
- ``browser`` sends every connection Chromium makes through ``_Gate``, a SOCKS5
  proxy in this process: Chromium resolves no name itself, and the gate checks
  each host and connects to the checked addresses. That covers what a route
  cannot see: redirect hops, popups, WebSockets, workers. No QUIC, and WebRTC
  only through the proxy. Chromium runs with its sandbox on (Playwright turns
  it off by default). Each routed request is also checked before it is
  sent (a route on the context: images, media and fonts are not loaded). A
  refused redirect hop of the page discards it (``refused: …``). The gate
  stops at ``_BROWSER_NET_FACTOR × max_bytes`` received, and the HTML is
  checked against ``max_bytes``;
- a Word, PowerPoint or Excel file is a zip: the sizes its parts declare must
  sum to at most ``_OFFICE_INFLATED_MAX`` before MarkItDown reads it.

A rung's expected failures — HTTP status, network and timeout errors, a body
that does not decode, size, a third-party parser's exception — are its own
error type, recorded with the exception type; anything else propagates (an
own-endpoint variable the guard cannot read is an ``EngineConfigError``).
``rungs_tried`` lists every rung tried with its error (``""`` for the one that
succeeded), on success too.
"""
from __future__ import annotations

import functools
import hashlib
import importlib.metadata
import importlib.util
import ipaddress
import json
import logging
import math
import os
import re
import selectors
import socket
import tempfile
import threading
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
import pypdf
import trafilatura

from .. import tools
from ..formulas import in_cell
from ..tools import crawl_url, snatch_url
from . import formula_reader
from .registry import EngineConfigError
from .urls import canonical_url

if TYPE_CHECKING:
    from ..graph.run_config import FetchConfig
    from .ledger import SpendLedger

logger = logging.getLogger("argus.engines")

INTEL_RUNGS = frozenset({"intel_snatch", "intel_crawl", "intel_stealth"})
_RUNGS = frozenset({"exa_text", "native", "exa_contents", "scrapling", "jina", "browser"}) | INTEL_RUNGS
_MIN_CHARS = 200            # less text than this is a failed rung (the digest skips it anyway)
_EXA_TEXT_MIN = 300
_PAPER_MIN = 2_000          # arXiv's HTML of a paper handed in as a PDF is a line that points to it
_MAX_REDIRECTS = 5
_EXA_CONTENTS = "https://api.exa.ai/contents"
_UA = "Mozilla/5.0 (compatible; Argus research)"
_REDIRECTS = (301, 302, 303, 307, 308)
_ACCEPT_ENCODING = "gzip, deflate"          # decoded here, under the byte cap
_WBITS = {"gzip": 16 + zlib.MAX_WBITS, "x-gzip": 16 + zlib.MAX_WBITS, "deflate": zlib.MAX_WBITS}
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_HTTP_SCHEME = re.compile(r"\s*https?:", re.IGNORECASE)


def intel_available(stack_dir: Path, python_bin: Path) -> bool:
    """The intel-stack rungs need both its scripts folder and its interpreter."""
    return Path(stack_dir).is_dir() and Path(python_bin).is_file()


def _installed(*modules: str) -> bool:
    """Every module importable (``find_spec``: nothing is imported)."""
    return all(importlib.util.find_spec(m) is not None for m in modules)


INTEL_AVAILABLE = intel_available(tools.INTEL_STACK_DIR, tools.INTEL_PYTHON_BIN)
# The optional install groups (pyproject.toml), checked once at import like intel-stack.
SCRAPLING_AVAILABLE = _installed("scrapling", "curl_cffi", "browserforge")
BROWSER_AVAILABLE = _installed("playwright")
MARKITDOWN_AVAILABLE = _installed("markitdown")
OCR_AVAILABLE = _installed("pypdfium2", "onnxruntime", "tokenizers")
INSTALL = {"web": 'uv pip install -e ".[web]"', "convert": 'uv pip install -e ".[convert]"', "ocr": 'uv pip install -e ".[ocr]"',
           "chromium": "python -m playwright install chromium"}


def _missing(rung: str) -> str:
    """Why this install cannot run ``rung`` ("" when it can)."""
    if rung in INTEL_RUNGS and not INTEL_AVAILABLE:
        return f"intel-stack not found ({tools.INTEL_STACK_DIR})"
    if rung == "scrapling" and not SCRAPLING_AVAILABLE:
        return f"not installed — {INSTALL['web']}"
    if rung == "browser" and not BROWSER_AVAILABLE:
        return f"not installed — {INSTALL['web']}, then {INSTALL['chromium']}"
    return ""


def available_chain(chain: list[str]) -> list[str]:
    """``chain`` without the rungs this install cannot run."""
    return [r for r in chain if not _missing(r)]


def missing_rungs(chain: list[str]) -> list[str]:
    """``"<rung>: <why>"`` for each rung of ``chain`` this install cannot run."""
    return [f"{r}: {why}" for r in dict.fromkeys(chain) if (why := _missing(r))]


@dataclass
class FetchResult:
    ok: bool
    markdown_path: str | None = None
    title: str = ""
    chars: int = 0
    fetcher: str = ""
    ms: int = 0
    error: str = ""
    rungs_tried: list[dict] = field(default_factory=list)   # [{"rung", "error"}]; "" for the winner


class _Refused(Exception):
    """The SSRF guard refused the target: no rung may fetch it."""


class _RungError(Exception):
    """An expected failure of this rung (HTTP status, network / timeout, size, a
    third-party parser's exception, with its type); the chain moves on."""


# ---------------------------------------------------------------------------
# the SSRF guard
# ---------------------------------------------------------------------------

def _whatwg(url: str) -> str:
    """An http(s) URL with ``\\`` read as ``/`` before its query or fragment, as
    browsers read it (WHATWG): ``http://127.0.0.1\\@evil.example/`` goes to
    127.0.0.1, whatever ``urlsplit`` makes of it."""
    if not _HTTP_SCHEME.match(url):
        return url
    cut = min([i for i in (url.find("?"), url.find("#")) if i >= 0] or [len(url)])
    return url[:cut].replace("\\", "/") + url[cut:]


def _norm_host(host: str) -> str:
    """The host as the resolver and the request see it: IDNA-encoded (``。``, ``．``
    and ``｡`` are label separators too), lowercase, no trailing dot. ``UnicodeError``
    for a name IDNA cannot encode."""
    return host.encode("idna").decode("ascii").lower().rstrip(".")


def _port(parts) -> int:
    return parts.port or (443 if parts.scheme == "https" else 80)


def _split(url: str) -> tuple[str, int]:
    """``(host, port)`` of an http(s) URL, the host normalised (``_norm_host``)."""
    try:
        parts = urlsplit(url)
        port = _port(parts)
    except ValueError as e:                       # a bad port, an unclosed bracket
        raise _RungError(f"malformed URL {url!r} ({e})") from e
    try:
        host = _norm_host(parts.hostname or "")
    except UnicodeError as e:                     # an empty or overlong label, a name IDNA rejects
        raise _RungError(f"dns: {parts.hostname} is not a valid host name (UnicodeError: {e})") from e
    if not host or parts.scheme not in ("http", "https"):
        raise _RungError(f"not an http(s) URL: {url!r}")
    return host, port


def _resolve(host: str) -> list[str]:
    """Every address ``host`` resolves to, in the resolver's order."""
    return list(dict.fromkeys(info[4][0] for info in socket.getaddrinfo(host, None)))


def _addresses(host: str) -> list[str]:
    try:
        return [str(ipaddress.ip_address(host))]
    except ValueError:
        pass
    try:
        return _resolve(host)
    except socket.gaierror as e:
        raise _RungError(f"dns: {host} did not resolve (gaierror: {e})") from e


def _judged(addr: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """The address the guard judges: an IPv6 address carrying an IPv4 one — mapped
    (``::ffff:a.b.c.d``), compatible (``::a.b.c.d``, not ``::`` or ``::1``) or NAT64
    (``64:ff9b::/96``) — by that IPv4 address."""
    ip = ipaddress.ip_address(addr.split("%", 1)[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            return ip.ipv4_mapped
        if (int(ip) >> 32 == 0 and int(ip) > 1) or ip in _NAT64:
            return ipaddress.IPv4Address(int(ip) & 0xFFFF_FFFF)
    return ip


def _own_endpoints() -> set[tuple[str, int]]:
    """This server's own endpoints — the proxy (``FREELLMAPI_BASE_URL``) and the
    console's public URL — as normalised ``(host, port)`` pairs. Never compared by
    address: a public endpoint's address is shared (a CDN, a tunnel edge), and a
    private one is refused by the private-address rule anyway. A variable the guard
    cannot read is an ``EngineConfigError`` naming it and its host — never its value,
    which may carry ``user:password@`` into the chat and the log: no fetch can be checked."""
    own: set[tuple[str, int]] = set()
    for env in ("FREELLMAPI_BASE_URL", "ARGUS_WEBAPP_PUBLIC_URL"):
        parts = None
        try:
            parts = urlsplit(os.environ.get(env, "").strip())
            host = _norm_host(parts.hostname or "")
            if host:
                own.add((host, _port(parts)))
        except ValueError as e:      # UnicodeError (an empty or overlong label), a bad port, an unclosed bracket
            where = f" (host {parts.hostname!r})" if parts is not None else ""     # urlsplit failed: no host to name
            raise EngineConfigError(f"{env}{where} is not a valid endpoint URL ({type(e).__name__}: {e})") from e
    return own


def check_target(url: str) -> list[str]:
    """The addresses ``url``'s host resolves to, each one checked: ``_Refused`` for
    this server's own endpoint or a non-global address, ``_RungError`` for a
    malformed URL or a name that does not resolve."""
    host, port = _split(url)
    if (host, port) in _own_endpoints():
        raise _Refused(f"refused: private address (own endpoint {host}:{port})")
    addrs = _addresses(host)
    for a in addrs:
        ip = _judged(a)
        if not ip.is_global:
            raise _Refused(f"refused: private address ({host} → {ip})")
    return addrs


# ---------------------------------------------------------------------------
# HTTP: every hop through the guard and to the address it checked, the byte cap
# ---------------------------------------------------------------------------

def _http_client(cfg: FetchConfig, *, pinned: bool = False) -> httpx.Client:
    """No keep-alive: the pool keys connections by address, so a later hop to another
    name on the same address would reuse a TLS session verified for the first name.
    httpx's ``trust_env`` mounts the environment's HTTP(S) proxies (``NO_PROXY``
    honoured); a ``pinned`` client has an explicit transport, so httpx mounts none and
    a request to a checked address never goes through a proxy."""
    limits = httpx.Limits(max_keepalive_connections=0)
    return httpx.Client(timeout=cfg.timeout_s, follow_redirects=False,
                        headers={"User-Agent": _UA, "Accept-Encoding": _ACCEPT_ENCODING}, limits=limits,
                        transport=httpx.HTTPTransport(limits=limits) if pinned else None)


def _open(env: httpx.Client, pinned: httpx.Client, url: str, addrs: list[str],
          headers: dict[str, str] | None = None) -> httpx.Response:
    """A streamed GET of ``url``. When an HTTP(S) proxy from the environment applies
    to it, by name through ``env``: the proxy resolves the name, so the pin cannot
    apply. Otherwise on ``pinned``, to the checked addresses in order (the next one
    when a connection fails or times out, as a connect by name would):
    ``scheme://<address>[:port]/path?query`` with the original ``Host`` header and
    ``sni_hostname``, so TLS still verifies the real name. ``headers`` are added
    to the request."""
    extra = dict(headers or {})
    # httpx's own trust_env selection (it has no public call for it): the one send() makes
    if env._transport_for_url(httpx.URL(url)) is not env._transport:
        return env.send(env.build_request("GET", url, headers={**extra, "Accept-Encoding": _ACCEPT_ENCODING}),
                        stream=True)
    parts = urlsplit(url)
    name = _norm_host(parts.hostname or "")        # the name the guard checked, IDNA-encoded
    host = f"[{name}]" if ":" in name else name
    if parts.port and parts.port != (443 if parts.scheme == "https" else 80):
        host += f":{parts.port}"

    def send(addr: str) -> httpx.Response:
        netloc = (f"[{addr}]" if ":" in addr else addr) + (f":{parts.port}" if parts.port else "")
        request = pinned.build_request(
            "GET", urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, "")),
            headers={**extra, "Host": host, "Accept-Encoding": _ACCEPT_ENCODING}, extensions={"sni_hostname": name})
        return pinned.send(request, stream=True)

    *rest, last = addrs
    for addr in rest:
        try:
            return send(addr)
        except (httpx.ConnectError, httpx.ConnectTimeout):   # a refused or a blackholed address
            continue
    return send(last)


def _too_large(cfg: FetchConfig) -> _RungError:
    return _RungError(f"too large (> {cfg.max_bytes} bytes)")


def _read_body(r: httpx.Response, cfg: FetchConfig) -> bytes:
    """The body, decoded as it streams in and never more than ``cfg.max_bytes``
    decoded bytes (+ one chunk): gzip / deflate through a bounded ``zlib``
    decompressor; any other ``Content-Encoding`` is refused before a byte is decoded."""
    declared = int(r.headers.get("content-length") or 0)
    if declared > cfg.max_bytes:
        raise _RungError(f"too large ({declared} > {cfg.max_bytes} bytes)")
    encoding = r.headers.get("content-encoding", "")
    codings = [c for c in (t.strip().lower() for t in encoding.split(",")) if c and c != "identity"]
    if len(codings) > 1 or (codings and codings[0] not in _WBITS):
        raise _RungError(f"Content-Encoding {encoding!r} refused (only gzip or deflate is decoded)")
    inflate = zlib.decompressobj(_WBITS[codings[0]]) if codings else None
    body, raw = bytearray(), 0
    for chunk in r.iter_raw():
        raw += len(chunk)
        if raw > cfg.max_bytes:
            raise _too_large(cfg)
        if inflate is None:
            body += chunk
        while inflate is not None and chunk and not inflate.eof:
            try:
                body += inflate.decompress(chunk, cfg.max_bytes - len(body) + 1)
            except zlib.error as e:
                raise _RungError(f"{codings[0]}: zlib.error: {e}") from e
            if len(body) > cfg.max_bytes:
                raise _too_large(cfg)
            chunk = inflate.unconsumed_tail
        if len(body) > cfg.max_bytes:
            raise _too_large(cfg)
        if inflate is not None and inflate.eof:
            break                                  # past the end of the compressed stream: nothing to keep
    return bytes(body)


def _get(client: httpx.Client, url: str, cfg: FetchConfig,
         headers: dict[str, str] | None = None) -> tuple[str, bytes, str]:
    """(final URL, decoded body, content-type) of a GET: at most ``_MAX_REDIRECTS``
    redirects, every hop read the WHATWG way, through the guard and sent to the
    address it checked — or by name through the environment's proxy, when one
    applies (``_open``); the body under the byte cap. ``client`` trusts the
    environment; the pinned hops go on a client of their own. ``headers`` go only
    to the first URL's host: a redirect elsewhere never carries them (a key)."""
    pinned = _http_client(cfg, pinned=True)
    origin = urlsplit(_whatwg(url)).netloc.lower()
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            url = _whatwg(url)
            same = urlsplit(url).netloc.lower() == origin
            r = _open(client, pinned, url, check_target(url), headers if same else None)
            try:
                if r.status_code in _REDIRECTS:
                    location = r.headers.get("location")
                    if not location:
                        raise _RungError(f"HTTP {r.status_code} without a Location")
                    try:
                        url = urljoin(url, location)
                    except ValueError as e:
                        raise _RungError(f"HTTP {r.status_code} to a malformed Location {location!r} ({e})") from e
                    continue
                if r.status_code >= 400:
                    raise _RungError(f"HTTP {r.status_code}")
                return url, _read_body(r, cfg), r.headers.get("content-type", "")
            finally:
                r.close()
    except (httpx.TransportError, httpx.InvalidURL) as e:     # network, timeout, protocol; a URL httpx rejects
        raise _RungError(f"{type(e).__name__}: {e}") from e
    finally:
        pinned.close()
    raise _RungError(f"more than {_MAX_REDIRECTS} redirects")


def _is_pdf(url: str, ctype: str, body: bytes) -> bool:
    """A PDF by content type, ``.pdf`` path or ``%PDF-`` bytes — but an HTML
    response is HTML whatever its path says."""
    mtype = ctype.split(";", 1)[0].strip().lower()
    if mtype in ("text/html", "application/xhtml+xml"):
        return False
    return "pdf" in mtype or urlsplit(url).path.lower().endswith(".pdf") or body[:5] == b"%PDF-"


def _pdf_text(body: bytes, limit: int) -> str:
    """The PDF's text, page by page, until ``limit`` chars (all that is kept on disk), each
    page's displayed formulas after it as LaTeX when the ``ocr`` install group is there."""
    pages, total = [], 0
    try:
        for page in pypdf.PdfReader(BytesIO(body)).pages:
            pages.append((page.extract_text() or "").strip())
            total += len(pages[-1]) + 2
            if total >= limit:
                break
    except Exception as e:      # a third-party parser on untrusted bytes: what it raises is this rung's failure
        raise _RungError(f"pdf: {type(e).__name__}: {e}") from e
    if OCR_AVAILABLE:
        try:
            for n, formulas in formula_reader.read(body, len(pages)).items():
                pages[n] += "\n\n" + "\n\n".join([_READ_FROM_PAGE, *(f"\\[{tex}\\]" for tex in formulas)])
        except Exception as e:  # the same bytes in other parsers, and a model to download: the text is there without them
            logger.warning("a PDF's formulas were not read: %s: %s", type(e).__name__, e)
    return "\n\n".join(pages).strip()


_READ_FROM_PAGE = "(The displayed formulas of the page above, read from its picture:)"
_MATHS_MARKUP = re.compile(rb"<math[\s>]|math/tex|\blatex\b|\$\$|\\\[|\\begin\{", re.I)
_DRAWN = {"katex", "katex-display", "mwe-math-element"}         # a <span> around a formula's MathML and its rendering
_LOOKS = re.compile(r"\\(?:displaystyle|tiny|scriptsize|footnotesize|small|normalsize|large)(?![A-Za-z])\s*"
                    r"|\\color\s*(?:\[\w+\])?\s*\{[^{}]*\}|\\vskip\s*-?[\d.]+pt")


def _classes(el) -> set[str]:
    return set((el.get("class") or "").split())


def _tex(math) -> str:
    """The LaTeX a ``<math>`` element carries: KaTeX's and LaTeXML's annotation,
    LaTeXML's ``alttext``, Wikipedia's ``data-mw``; ``""`` without one."""
    note = math.find('.//annotation[@encoding="application/x-tex"]')
    tex = (note.text if note is not None else "") or math.get("alttext") or ""
    if not tex and math.get("data-mw"):
        try:
            tex = str(json.loads(math.get("data-mw"))["body"]["extsrc"])
        except (ValueError, KeyError, TypeError):               # not what Wikipedia writes there
            return ""
    return _one_line(tex)


def _one_line(tex: str) -> str:
    """``tex`` without its comments, colours and sizes."""
    return " ".join(_LOOKS.sub("", re.sub(r"(?<!\\)%[^\n]*\n", " ", tex)).split())


def _equation(table) -> str:
    """The LaTeX of a LaTeXML equation, which is laid out as a table: a row per line of an
    aligned one, and the equation's number in a cell of its own."""
    rows, numbers = [], []
    for tr in table.iter("tr"):
        cells = []
        for td in tr.iter("td"):
            if "ltx_eqn_eqno" in _classes(td):
                numbers += re.findall(r"\w[\w.]*", td.text_content())
            elif not _classes(td) & {"ltx_eqn_center_padleft", "ltx_eqn_center_padright"}:
                words = " ".join(td.text_content().split())
                cells.append(" ".join(_tex(m) for m in td.iter("math")) or (f"\\text{{{words}}}" if words else ""))
        if any(cells):
            rows.append(cells)
    tex = (" ".join(c for c in rows[0] if c) if len(rows) == 1 else
           "\\begin{aligned} " + " \\\\ ".join(" & ".join(r) for r in rows) + " \\end{aligned}" if rows else "")
    return tex + (f" \\tag{{{numbers[0]}}}" if tex and len(numbers) == 1 else "")


def _with_latex(html: bytes):
    """The page with each formula's LaTeX in place of its rendering, ``\\(…\\)`` or
    ``\\[…\\]``: the text extraction drops MathML, reads a drawn formula letter by letter
    and an equation laid out as a table as one. The page itself when it marks up none.
    ponytail: MathML that carries no LaTeX is left to the extraction, a converter if a run needs one."""
    tree = trafilatura.load_html(html) if _MATHS_MARKUP.search(html) else None
    if tree is None:
        return html

    def put(el, tex: str, display: bool) -> None:
        if any(a.tag in ("td", "th") for a in el.iterancestors()):
            tex = in_cell(tex)
        el.tail = (f" \\[{tex}\\] " if display else f"\\({tex}\\)") + (el.tail or "")
        el.drop_tree()                                          # its tail stays

    for table in tree.xpath('//table[contains(@class, "ltx_equation")]'):
        if tex := _equation(table):
            paragraph = table.makeelement("p")
            table.addprevious(paragraph)
            paragraph.text = f"\\[{tex}\\]"
            table.drop_tree()
    drawings = [(math, [a for a in math.iterancestors("span") if _classes(a) & _DRAWN and len(a.findall(".//math")) == 1])
                for math in tree.iter("math")]                  # what holds two formulas is no drawing of either
    for math, drawn in drawings:
        if not (tex := _tex(math)):
            continue
        whole = drawn[-1] if drawn else math
        put(whole, tex, math.get("display") == "block" or "katex-display" in _classes(whole))
    for script in tree.xpath('//script[starts-with(@type, "math/tex")]'):
        while (before := script.getprevious()) is not None and (before.get("class") or "").startswith("MathJax") \
                and not (before.tail or "").strip():
            before.drop_tree()                                  # MathJax's preview and its rendering
        if tex := _one_line(script.text or ""):
            put(script, tex, "mode=display" in script.get("type"))
    for image in tree.xpath('//img[@alt][contains(concat(" ", @class, " "), " latex ")]'):       # WordPress
        if tex := _one_line(image.get("alt")):
            put(image, tex, False)
    for div in tree.iter("div"):
        if re.match(r"\s*(?:\$\$|\\\[|\\begin\{)", div.text or ""):
            div.tag = "p"                                       # a div's own text is not read
    return tree


_BEGIN, _END, _LINE_END, _SPACE, _TAB = _CODE_SIGNS = "␂␃␊␠␉"       # printable, or the extraction drops them; ␤ is its own
_LANGUAGE = re.compile(r"\b(?:(?:language|lang|highlight-source)-([\w+#]+)|highlight-([\w+#]+) notranslate)")
_NUMBERED = re.compile(r"line-?_?n(?:o|um)|gutter", re.I)


def _code_of(pre) -> str:
    """The text of a ``<pre>`` with its line ends, also where a line is an element of its own; no line
    numbers and no button."""
    for el in [el for el in pre.iterdescendants() if el.tag in ("button", "script", "style")
               or (_NUMBERED.search(el.get("class") or "") and re.fullmatch(r"[\d\s]+", el.text_content()))]:
        el.drop_tree()
    for el in pre.iter("br", "div", "p", "li", "tr"):
        if el.tag == "br" or not (el.text_content().endswith("\n") or (el.tail or "").startswith("\n")):
            el.tail = "\n" + (el.tail or "")
    lines = re.sub(r"\r\n?", "\n", pre.text_content()).split("\n")
    return "\n".join(ln.rstrip() for ln in lines).strip("\n")


def _with_code(page) -> tuple[object, bool]:
    """``page`` (bytes or tree) with each ``<pre>`` as a paragraph of one line, signs for its line ends, tabs
    and spaces, and whether it has any: the extraction runs one in a list together with the words around it, and
    every example of a Sphinx reference is in one. One in a table's cell stays, and so does a page that
    writes such signs itself."""
    tree = page
    if isinstance(page, bytes):
        tree = trafilatura.load_html(page) if re.search(rb"<pre[\s>]", page, re.I) else None
    if tree is None or set(_CODE_SIGNS) & set(tree.text_content()):
        return page, False
    for table in list(tree.iter("table")):
        pres = table.findall(".//pre")
        if len(pres) == 2 and re.fullmatch(r"[\d\s]+", pres[0].text_content()):          # line numbers beside the code
            table.addprevious(pres[1])
            pres[0].drop_tree()
            if not table.text_content().strip():                                         # it may have a caption
                table.drop_tree()
    for pre in list(tree.iter("pre")):
        if any(a.tag in ("td", "th") for a in pre.iterancestors()) or not (code := _code_of(pre)):
            continue
        near = [pre, *pre.iter("code"), *list(pre.iterancestors())[:2]]
        said = next((m for el in near if (m := _LANGUAGE.search(el.get("class") or ""))), None)
        language = (said[1] or said[2]).lower() if said else ""
        paragraph = pre.makeelement("p")
        paragraph.text = "".join([_BEGIN, "" if language in ("default", "none", "fallback") else language, _LINE_END,
                                  re.sub(r"[^\S\n]", _SPACE, code.replace("\t", _TAB)).replace("\n", _LINE_END), _END])
        paragraph.tail = pre.tail
        pre.getparent().replace(pre, paragraph)
    return tree, True


def _code_back(text: str) -> str:
    """The blocks ``_with_code`` put on one line, fenced and on lines of their own again."""
    def plain(coded: str) -> str:
        return coded.replace(_LINE_END, "\n").replace(_SPACE, " ").replace(_TAB, "\t")

    def block(m: re.Match) -> str:
        code = plain(m[2])
        fence = "`" * max([3, *(len(ticks) + 1 for ticks in re.findall("`+", code))])
        return f"\n{fence}{m[1]}\n{code}\n{fence}\n"
    text = re.sub(rf"\s*{_BEGIN}([^{_LINE_END}]*){_LINE_END}(.*?){_END}\s*", block, text)
    return plain(text).replace(_BEGIN, "").replace(_END, "")            # a block the extraction cut in two


def _html_text(html: bytes, url: str) -> tuple[str, str]:
    """trafilatura on the raw bytes (it detects the encoding itself), formulas as LaTeX, code in fences."""
    try:
        page, coded = _with_code(_with_latex(html))
        text = trafilatura.extract(page, url=url, include_links=False, favor_recall=True) or ""
        text = _code_back(text) if coded else text
        meta = trafilatura.extract_metadata(html, default_url=url) if len(text.strip()) >= _MIN_CHARS else None
    except Exception as e:      # a third-party parser on untrusted bytes: what it raises is this rung's failure
        raise _RungError(f"trafilatura: {type(e).__name__}: {e}") from e
    if len(text.strip()) < _MIN_CHARS:
        raise _RungError(f"no article text extracted ({len(text.strip())} chars)")
    return text, (meta.title if meta is not None and meta.title else "")


_OFFICE_TYPES = {"application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
                 "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
                 "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx"}
OFFICE_SUFFIXES = frozenset(_OFFICE_TYPES.values())


def _office_suffix(url: str, ctype: str) -> str | None:
    """``.docx`` / ``.pptx`` / ``.xlsx`` by content type, else by the URL's path —
    but an HTML response is HTML whatever its path says."""
    mtype = ctype.split(";", 1)[0].strip().lower()
    if mtype in _OFFICE_TYPES:
        return _OFFICE_TYPES[mtype]
    if mtype in ("text/html", "application/xhtml+xml"):
        return None
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    return suffix if suffix in OFFICE_SUFFIXES else None


_OFFICE_INFLATED_MAX = 64 * 1024 * 1024      # an Office file is a zip: all its parts, inflated, at most this


def _office_text(body: bytes, suffix: str) -> str:
    """A Word / PowerPoint / Excel file's text through MarkItDown (the ``convert``
    group), once its parts are known to inflate to at most ``_OFFICE_INFLATED_MAX``
    (a zip bomb). The sizes the zip declares bound that: its parsers (mammoth,
    python-pptx, openpyxl) read through ``zipfile``, which never inflates a part
    past its declared size (a part that would fails its CRC check)."""
    if not MARKITDOWN_AVAILABLE:
        raise _RungError(f"a {suffix} file: reading it needs the convert install group ({INSTALL['convert']})")
    try:
        with zipfile.ZipFile(BytesIO(body)) as zf:
            inflated = sum(info.file_size for info in zf.infolist())
    except Exception as e:      # zipfile on untrusted bytes: what it raises is this rung's failure
        raise _RungError(f"a {suffix} file that does not unzip ({type(e).__name__}: {e})") from e
    if inflated > _OFFICE_INFLATED_MAX:
        raise _RungError(f"a {suffix} file too large unzipped (> {_OFFICE_INFLATED_MAX} bytes)")
    from markitdown import MarkItDown
    try:
        result = MarkItDown(enable_plugins=False).convert_stream(BytesIO(body), file_extension=suffix)
    except Exception as e:      # a third-party parser on untrusted bytes: what it raises is this rung's failure
        raise _RungError(f"markitdown: {type(e).__name__}: {e}") from e
    return (result.text_content or "").strip()


def _convert(url: str, body: bytes, ctype: str, cfg: FetchConfig) -> tuple[str, str]:
    """A downloaded body → ``(text, title)``: a PDF through pypdf, an Office file
    through MarkItDown, anything else as HTML through trafilatura."""
    if _is_pdf(url, ctype, body):
        return _pdf_text(body, cfg.max_chars_on_disk), ""
    suffix = _office_suffix(url, ctype)
    if suffix:
        return _office_text(body, suffix), ""
    return _html_text(body, url)


def _page(client: httpx.Client, url: str, cfg: FetchConfig) -> tuple[str, str]:
    final, body, ctype = _get(client, url, cfg)
    return _convert(final, body, ctype, cfg)


_ARXIV_ABS = "https://arxiv.org/abs/"
_AR5IV_HOSTS = ("ar5iv.labs.arxiv.org", "ar5iv.org")


def _arxiv(client: httpx.Client, paper: str, cfg: FetchConfig) -> tuple[str, str]:
    """ar5iv's HTML rendering, else arXiv's own (ar5iv lags the new papers), else the PDF,
    whose formulas are only what ``formula_reader`` can read of them."""
    try:
        final, body, _ctype = _get(client, f"https://ar5iv.labs.arxiv.org/html/{paper}", cfg)
        if urlsplit(final).hostname not in _AR5IV_HOSTS:
            raise _RungError(f"ar5iv has no rendering (redirected to {final})")
        return _html_text(body, final)
    except _RungError as e:
        ar5iv_error = e
    try:
        final, body, _ctype = _get(client, f"https://arxiv.org/html/{paper}", cfg)
        text, title = _html_text(body, final)
        if len(text) < _PAPER_MIN:
            raise _RungError(f"only {len(text)} chars of text")
        return text, title
    except _RungError as e:
        html_error = e
    try:
        _final, body, _ctype = _get(client, f"https://arxiv.org/pdf/{paper}", cfg)
        return _pdf_text(body, cfg.max_chars_on_disk), ""
    except _RungError as e:
        raise _RungError(f"ar5iv: {ar5iv_error}; html: {html_error}; pdf: {e}") from e


def _github_repo(url: str) -> tuple[str, str] | None:
    parts = urlsplit(canonical_url(url))
    segments = [s for s in parts.path.split("/") if s]
    return (segments[0], segments[1]) if parts.hostname == "github.com" and len(segments) == 2 else None


def _native(url: str, source: dict, cfg: FetchConfig) -> tuple[str, str]:
    with _http_client(cfg) as client:
        canonical = canonical_url(url)
        if canonical.startswith(_ARXIV_ABS):
            return _arxiv(client, canonical[len(_ARXIV_ABS):], cfg)
        repo = _github_repo(url)
        if repo:
            readme = f"https://raw.githubusercontent.com/{repo[0]}/{repo[1]}/HEAD/README.md"
            try:
                _final, body, _ctype = _get(client, readme, cfg)
            except _RungError as e:
                raise _RungError(f"README: {e}") from e
            return body.decode("utf-8", errors="replace"), f"{repo[0]}/{repo[1]}"
        return _page(client, url, cfg)


def _exa_contents(url: str, cfg: FetchConfig, ledger: SpendLedger | None, pinned: bool) -> tuple[str, str]:
    """``pinned``: the page is counted, never taken from the cap (spec §2.8) — the
    counter is shared, so it does reduce what remains for unpinned pages."""
    key = os.environ.get("EXA_API_KEY", "").strip()
    if not key:
        raise _RungError("no EXA_API_KEY")
    if ledger is None:
        raise _RungError("page budget spent")
    if pinned:
        ledger.count("exa_contents_pages")
    elif not ledger.take("exa_contents_pages"):
        raise _RungError("page budget spent")
    try:
        with _http_client(cfg) as client:
            r = client.post(_EXA_CONTENTS, json={"urls": [url], "text": {"maxCharacters": cfg.max_chars_on_disk}},
                            headers={"x-api-key": key})
    except (httpx.TransportError, httpx.DecodingError) as e:     # network, timeout; a body that does not decode
        raise _RungError(f"{type(e).__name__}: {e}") from e
    if r.status_code >= 400:
        raise _RungError(f"HTTP {r.status_code}: {r.text[:200]}")
    try:
        data = r.json()
    except ValueError as e:
        raise _RungError(f"malformed reply: not JSON ({type(e).__name__}: {e})") from e
    text, title = _exa_reply(data, ledger)
    if len(text.strip()) < _MIN_CHARS:
        raise _RungError(f"no text (statuses: {data.get('statuses')})")
    return text, title


def _exa_reply(data, ledger: SpendLedger) -> tuple[str, str]:
    """The first result's text and title from a ``/contents`` reply, with
    ``costDollars.total`` (a finite number) added to the ledger first (it was
    billed). A reply of any other shape is this rung's ``malformed reply: …`` error."""
    def kind(value) -> str:
        return "missing" if value is None else f"a JSON {type(value).__name__}"

    if not isinstance(data, dict):
        raise _RungError(f"malformed reply: {kind(data)}, not an object")
    cost = data.get("costDollars")
    if not isinstance(cost, dict):
        raise _RungError(f"malformed reply: costDollars is {kind(cost)}, not an object")
    total = cost.get("total")
    if isinstance(total, bool) or not isinstance(total, int | float):
        raise _RungError(f"malformed reply: costDollars.total is {kind(total)}, not a number")
    try:
        usd = float(total)
    except OverflowError as e:                           # an integer beyond any float
        raise _RungError(f"malformed reply: costDollars.total is not a finite number (OverflowError: {e})") from e
    if not math.isfinite(usd):                           # NaN, ±Infinity, 1e999
        raise _RungError(f"malformed reply: costDollars.total is {usd}, not a finite number")
    if usd:
        ledger.add_usd(usd)
    results = data.get("results")
    if not isinstance(results, list):
        raise _RungError(f"malformed reply: results is {kind(results)}, not a list")
    first = results[0] if results else {}
    if not isinstance(first, dict):
        raise _RungError(f"malformed reply: a result is {kind(first)}, not an object")
    text, title = first.get("text") or "", first.get("title") or ""
    if not isinstance(text, str) or not isinstance(title, str):
        raise _RungError(f"malformed reply: a result's text is {kind(text)}, its title {kind(title)}")
    return text, title


def _intel(rung: str, url: str) -> tuple[str, str]:
    if rung == "intel_snatch":
        res = snatch_url(url, kind="auto")
    elif rung == "intel_crawl":
        res = crawl_url(url, deep=False, max_pages=4)
    else:
        res = snatch_url(url, kind="auto", stealth=True)
    if not (res.ok and res.markdown_path):
        raise _RungError(res.error or "not ok")
    return Path(res.markdown_path).read_text(encoding="utf-8", errors="replace"), getattr(res, "title", "")


# ---------------------------------------------------------------------------
# the free-web rungs: Scrapling, Jina Reader, a headless browser
# ---------------------------------------------------------------------------

def _resolve_pin(host: str, port: int, addrs: list[str]) -> str:
    """curl's ``RESOLVE`` entry sending ``host:port`` to the checked addresses."""
    return f"{host}:{port}:" + ",".join(f"[{a}]" if ":" in a else a for a in addrs)


def _as_checked(url: str, host: str) -> str:
    """``url`` with ``host`` (``_split``'s: IDNA, lowercase, no trailing dot) as its
    host and no user info or fragment, so the name curl connects to is the name
    its ``RESOLVE`` entry pins: ``example.com.`` would miss ``example.com:443:…``
    and be looked up again."""
    parts = urlsplit(url)
    netloc = f"[{host}]" if ":" in host else host
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path or "/", parts.query, ""))


def _scrapling_get(url: str, pin: str, cfg: FetchConfig):
    """One GET through a Scrapling ``FetcherSession`` (a browser's TLS and headers),
    no redirect followed, its curl session pinned to ``pin`` and capped. curl_cffi
    takes curl options only per session, and Scrapling creates that session itself:
    its ``_curl_session`` (Scrapling 0.5) is where they go — gone, the rung fails."""
    from curl_cffi import CurlOpt                 # the web install group (available_chain checked it)
    from curl_cffi.curl import CurlError
    from scrapling.fetchers import FetcherSession

    with FetcherSession(follow_redirects=False, retries=1, timeout=cfg.timeout_s) as session:
        curl = getattr(session, "_curl_session", None)
        if curl is None or not hasattr(curl, "curl_options"):
            raise _RungError(f"scrapling {_version('scrapling')}: no curl session to pin the checked address to")
        curl.curl_options = {CurlOpt.RESOLVE: [pin], CurlOpt.MAXFILESIZE_LARGE: cfg.max_bytes}
        try:
            return session.get(url)
        except CurlError as e:                    # network, timeout, TLS, the size cap
            raise _RungError(f"scrapling: {type(e).__name__}: {e}") from e


def _scrapling(url: str, cfg: FetchConfig) -> tuple[str, str]:
    """Scrapling (curl_cffi impersonating a browser): redirects followed here,
    each hop through the guard and pinned to its checked addresses, the transfer
    capped; then ``_convert``."""
    for _ in range(_MAX_REDIRECTS + 1):
        url = _whatwg(url)
        addrs = check_target(url)
        host, port = _split(url)
        url = _as_checked(url, host)
        page = _scrapling_get(url, _resolve_pin(host, port, addrs), cfg)
        headers = {str(k).lower(): str(v) for k, v in (page.headers or {}).items()}
        if page.status in _REDIRECTS:
            location = headers.get("location")
            if not location:
                raise _RungError(f"HTTP {page.status} without a Location")
            try:
                url = urljoin(url, location)
            except ValueError as e:
                raise _RungError(f"HTTP {page.status} to a malformed Location {location!r} ({e})") from e
            continue
        if page.status >= 400:
            raise _RungError(f"HTTP {page.status}")
        body = page.body
        if isinstance(body, str):
            body = body.encode(page.encoding or "utf-8", errors="replace")
        if len(body) > cfg.max_bytes:
            raise _too_large(cfg)
        return _convert(url, body, headers.get("content-type", ""), cfg)
    raise _RungError(f"more than {_MAX_REDIRECTS} redirects")


_JINA = "https://r.jina.ai/"
JINA_KEYLESS_INTERVAL_S = 3.1      # keyless Reader: 20 requests a minute (x-ratelimit-limit "20;w=60")
_JINA_LOCK = threading.Lock()
_jina_last = [0.0]                 # monotonic time of the last keyless request, process-wide
_sleep = time.sleep


def _jina(url: str, cfg: FetchConfig) -> tuple[str, str]:
    """Jina Reader's JSON for ``url``: its servers fetch and render the page."""
    key = os.environ.get("JINA_API_KEY", "").strip()
    if not key:
        with _JINA_LOCK:                          # one keyless request per interval, whatever the threads
            wait = JINA_KEYLESS_INTERVAL_S - (time.monotonic() - _jina_last[0])
            if wait > 0:
                _sleep(wait)
            _jina_last[0] = time.monotonic()
    headers = {"Accept": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    with _http_client(cfg) as client:
        _final, body, _ctype = _get(client, _JINA + url, cfg, headers=headers)
    try:
        reply = json.loads(body)
    except ValueError as e:
        raise _RungError(f"jina: malformed reply, not JSON ({type(e).__name__}: {e})") from e
    data = reply.get("data") if isinstance(reply, dict) else None
    if not isinstance(data, dict):
        raise _RungError(f"jina: malformed reply, no data object (code {reply.get('code') if isinstance(reply, dict) else '?'})")
    status = str(data.get("httpStatus") or "")
    if status.isdigit() and int(status) >= 400:
        raise _RungError(f"the site answered Jina with HTTP {status}")
    text, title = data.get("content") or "", data.get("title") or ""
    if not isinstance(text, str) or not isinstance(title, str):
        raise _RungError("jina: malformed reply, content or title is not text")
    return text, title


_BROWSER_LOCK = threading.Lock()   # one Chromium at a time: the bot's host has little free memory
_BROWSER_SKIP = frozenset({"image", "media", "font"})
_SETTLE_MS = 5000                  # after the DOM is ready, wait this long at most for the network to go quiet


def _first_line(e: Exception) -> str:
    return (str(e).strip().splitlines() or [type(e).__name__])[0][:300]


_BROWSER_NET_FACTOR = 4            # the browser receives at most this many times max_bytes in all (page, scripts, styles)
# no QUIC, and WebRTC only through the proxy (over TCP, so through the gate): no UDP leaves Chromium
_BROWSER_ARGS = ("--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp")


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = conn.recv(n - len(data))
        if not chunk:
            raise ConnectionError("closed during the SOCKS handshake")
        data += chunk
    return data


def _socks_reply(code: int) -> bytes:
    """A SOCKS5 reply (RFC 1928): 0 granted, 2 not allowed, 4 host unreachable,
    5 connection refused, 7 command or 8 address type not supported."""
    return bytes([5, code, 0, 1, 0, 0, 0, 0, 0, 0])


class _Gate:
    """A SOCKS5 proxy on 127.0.0.1 that every connection Chromium makes goes
    through: the page, its subresources, redirect hops, popups, workers and
    WebSockets. Given a SOCKS5 proxy, Playwright has Chromium resolve no name
    itself, and ``bypass="<-loopback>"`` proxies loopback too, whatever the
    environment says. So the gate sees each host by name: ``check_target`` runs,
    and the connection goes to the checked addresses, never a second lookup.
    A refused host gets reply 2 (recorded in ``refused``). Past
    ``_BROWSER_NET_FACTOR × max_bytes`` received, every connection is closed
    (``too_large``)."""

    def __init__(self, cfg: FetchConfig) -> None:
        self._timeout = cfg.timeout_s
        self._cap = cfg.max_bytes * _BROWSER_NET_FACTOR
        self._lock = threading.Lock()
        self._open: set[socket.socket] = set()
        self.received = 0
        self.refused: list[str] = []
        self.failures: list[Exception] = []
        self._closed = False
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port = self._server.getsockname()[1]
        self._accepting = threading.Thread(target=self._accept, name="argus-browser-gate", daemon=True)
        self._accepting.start()

    @property
    def too_large(self) -> bool:
        return self.received > self._cap

    def close(self) -> None:
        """Close every relayed connection and stop listening: once a call returns,
        the port refuses connections. Closing a socket does not wake an
        ``accept()`` blocked on it everywhere (on Linux it goes on listening), so
        the first call makes one connection of its own to wake it, and the accept
        thread closes it; every call waits for that."""
        with self._lock:
            first, self._closed = not self._closed, True
            sockets, self._open = list(self._open), set()
        for s in sockets:
            s.close()
        if first:
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=self._timeout).close()
            except ConnectionRefusedError:        # the accept thread has closed it already
                pass
        self._accepting.join()

    def _track(self, s: socket.socket) -> socket.socket:
        with self._lock:
            self._open.add(s)
        return s

    def _accept(self) -> None:
        with self._server:
            while True:
                try:
                    conn, _addr = self._server.accept()
                except OSError as e:              # nothing closes the socket but this thread: a real failure
                    self.failures.append(e)
                    return
                if self._closed:                  # close()'s own connection, or one that came after it
                    conn.close()
                    return
                threading.Thread(target=self._serve, args=(self._track(conn),), daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        upstream = None
        try:
            conn.settimeout(self._timeout)
            target = self._handshake(conn)
            if target is None:
                return
            host, port = target
            try:
                addrs = check_target(f"http://{f'[{host}]' if ':' in host else host}:{port}/")
            except _Refused as e:
                self.refused.append(str(e))
                conn.sendall(_socks_reply(2))
                return
            except _RungError:                    # a name that does not resolve, a malformed one
                conn.sendall(_socks_reply(4))
                return
            upstream = self._connect(addrs, port)
            if upstream is None:
                conn.sendall(_socks_reply(5))
                return
            conn.sendall(_socks_reply(0))
            self._relay(conn, upstream)
        except OSError:      # reset, closed or timed out: Chromium sees the connection fail, as it would without the gate
            pass
        except Exception as e:      # a bug, or an own-endpoint variable the guard cannot read: the rung raises it
            self.failures.append(e)
        finally:
            for s in (conn, upstream):
                if s is not None:
                    with self._lock:
                        self._open.discard(s)
                    s.close()

    def _handshake(self, conn: socket.socket) -> tuple[str, int] | None:
        """No authentication, CONNECT only: ``(host, port)``, or None once refused."""
        ver, n = _recv_exact(conn, 2)
        if ver != 5 or 0 not in _recv_exact(conn, n):
            conn.sendall(b"\x05\xff")
            return None
        conn.sendall(b"\x05\x00")
        ver, cmd, _rsv, atyp = _recv_exact(conn, 4)
        if atyp == 1:
            host = socket.inet_ntop(socket.AF_INET, _recv_exact(conn, 4))
        elif atyp == 3:                           # a name; latin-1 never fails, check_target judges it
            host = _recv_exact(conn, _recv_exact(conn, 1)[0]).decode("latin-1")
        elif atyp == 4:
            host = socket.inet_ntop(socket.AF_INET6, _recv_exact(conn, 16))
        else:
            conn.sendall(_socks_reply(8))
            return None
        port = int.from_bytes(_recv_exact(conn, 2), "big")
        if ver != 5 or cmd != 1:
            conn.sendall(_socks_reply(7))
            return None
        return host, port

    def _connect(self, addrs: list[str], port: int) -> socket.socket | None:
        for addr in addrs:                        # in the resolver's order, the next when one fails
            try:
                return self._track(socket.create_connection((addr, port), timeout=self._timeout))
            except OSError:
                continue
        return None

    def _relay(self, conn: socket.socket, upstream: socket.socket) -> None:
        upstream.settimeout(self._timeout)
        peer = {conn: upstream, upstream: conn}
        with selectors.DefaultSelector() as sel:
            sel.register(conn, selectors.EVENT_READ)
            sel.register(upstream, selectors.EVENT_READ)
            while True:
                ready = sel.select(timeout=self._timeout)
                if not ready:                     # idle this long: closed
                    return
                for key, _events in ready:
                    data = key.fileobj.recv(65536)
                    if not data:
                        return
                    if key.fileobj is upstream:
                        with self._lock:
                            self.received += len(data)
                        if self.too_large:
                            self.close()
                            return
                    peer[key.fileobj].sendall(data)


def _browser(url: str, cfg: FetchConfig) -> tuple[str, str]:
    """Headless Chromium renders ``url``, every connection through ``_Gate`` and
    every routed request through the guard as well (see the module doc); its
    HTML through ``_html_text``."""
    from playwright.sync_api import Error as PWError       # the web install group (available_chain checked it)
    from playwright.sync_api import TimeoutError as PWTimeout
    from playwright.sync_api import sync_playwright

    refused: list[str] = []
    gate: _Gate | None = None

    def verdict() -> None:
        """On every way out: what the gate or a redirect hop decided comes first."""
        if gate is not None and gate.failures:
            raise gate.failures[0]
        if refused:
            raise _Refused(f"{refused[0]} (a redirect in the browser)")
        if gate is not None and gate.too_large:
            raise _RungError(f"browser: too large (> {cfg.max_bytes * _BROWSER_NET_FACTOR} bytes received)")

    def guard(route) -> None:
        request = route.request
        if request.resource_type in _BROWSER_SKIP:
            route.abort("blockedbyclient")
            return
        if _HTTP_SCHEME.match(request.url):       # data: and blob: never leave the browser
            try:
                check_target(_whatwg(request.url))
            except (_Refused, _RungError):        # a private address, or a name that does not resolve
                route.abort("blockedbyclient")
                return
        route.continue_()

    def on_request(request) -> None:              # redirect hops are never routed: checked as announced
        if request.redirected_from is not None and _HTTP_SCHEME.match(request.url):
            try:
                check_target(_whatwg(request.url))
            except _Refused as e:
                refused.append(str(e))
            except _RungError:
                pass                              # a hop that does not resolve fails the navigation itself

    with _BROWSER_LOCK:
        gate = _Gate(cfg)
        try:
            with sync_playwright() as pw:
                try:
                    # chromium_sandbox: Playwright's default passes --no-sandbox; this page is untrusted
                    browser = pw.chromium.launch(proxy={"server": f"socks5://127.0.0.1:{gate.port}",
                                                        "bypass": "<-loopback>"}, args=list(_BROWSER_ARGS),
                                                 chromium_sandbox=True)
                except PWError as e:
                    raise _RungError(f"browser: Chromium did not start ({_first_line(e)}) — {INSTALL['chromium']}") from e
                try:
                    context = browser.new_context(service_workers="block")
                    context.route("**/*", guard)          # every page of the context: popups too
                    page = context.new_page()
                    page.on("request", on_request)
                    try:
                        response = page.goto(url, wait_until="domcontentloaded", timeout=cfg.timeout_s * 1000)
                    except PWTimeout as e:
                        verdict()
                        raise _RungError(f"browser: no page after {cfg.timeout_s} s") from e
                    except PWError as e:
                        verdict()
                        raise _RungError(f"browser: {_first_line(e)}") from e
                    verdict()
                    if response is not None and response.status >= 400:
                        raise _RungError(f"HTTP {response.status}")
                    try:
                        page.wait_for_load_state("networkidle", timeout=_SETTLE_MS)
                    except PWTimeout:
                        pass        # a page with steady background traffic never goes quiet: read what has rendered
                    verdict()
                    html, final, title = page.content(), page.url, page.title()
                finally:
                    browser.close()
        except PWError as e:        # the driver, a crashed renderer, a page read while it navigates
            verdict()
            raise _RungError(f"browser: {_first_line(e)}") from e
        finally:
            gate.close()
    verdict()
    body = html.encode("utf-8")
    if len(body) > cfg.max_bytes:
        raise _too_large(cfg)
    text, meta_title = _html_text(body, final)
    return text, title or meta_title


# ---------------------------------------------------------------------------
# what this install can fetch (/engines, the console)
# ---------------------------------------------------------------------------

def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return ""


@functools.cache
def chromium_path() -> str:
    """Playwright's Chromium executable when it is on disk, else "" (asks the
    Playwright driver once per process; the browser rung itself always tries)."""
    if not BROWSER_AVAILABLE:
        return ""
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as pw:
            path = pw.chromium.executable_path
    except PWError as e:
        raise EngineConfigError(f"the Playwright driver did not start: {_first_line(e)}") from e
    return path if Path(path).is_file() else ""


def status() -> list[dict]:
    """Every fetch rung: ``{rung, ok, detail}`` — what it uses, or what it needs.
    Blocking (the Playwright driver, once): call it from a thread."""
    rows = [("exa_text", True, "the text a search hit or one of your links already carries (no request)")]
    office = (f"Word, PowerPoint, Excel via MarkItDown {_version('markitdown')}" if MARKITDOWN_AVAILABLE
              else f"Word, PowerPoint, Excel need the convert group — {INSTALL['convert']}")
    formulas = ("and their displayed formulas from the page's picture" if OCR_AVAILABLE
                else f"their formulas as LaTeX need the ocr group — {INSTALL['ocr']}")
    rows.append(("native", True, f"httpx + trafilatura, PDFs via pypdf, {formulas}; {office}"))
    rows.append(("exa_contents", bool(os.environ.get("EXA_API_KEY", "").strip()),
                 "Exa /contents, from the run's page budget" if os.environ.get("EXA_API_KEY", "").strip()
                 else "needs EXA_API_KEY"))
    rows.append(("scrapling", SCRAPLING_AVAILABLE,
                 f"Scrapling {_version('scrapling')}, a browser's TLS and headers without a browser"
                 if SCRAPLING_AVAILABLE else _missing("scrapling")))
    rows.append(("jina", True, "Jina Reader (sends the page address to r.jina.ai); "
                 + ("JINA_API_KEY set" if os.environ.get("JINA_API_KEY", "").strip()
                    else f"keyless: one page every {JINA_KEYLESS_INTERVAL_S:g} s")))
    if BROWSER_AVAILABLE:
        try:
            chromium, problem = chromium_path(), ""
        except EngineConfigError as e:            # shown in its row; the rest of the status still renders
            chromium, problem = "", str(e)
        rows.append(("browser", bool(chromium), f"headless Chromium, Playwright {_version('playwright')}"
                     + ("" if chromium else f" — {problem or 'Chromium not found'}: {INSTALL['chromium']}")))
    else:
        rows.append(("browser", False, _missing("browser")))
    for rung in sorted(INTEL_RUNGS):
        rows.append((rung, INTEL_AVAILABLE, "intel-stack script" if INTEL_AVAILABLE else _missing(rung)))
    return [{"rung": r, "ok": ok, "detail": detail} for r, ok, detail in rows]


# ---------------------------------------------------------------------------
# the chain
# ---------------------------------------------------------------------------

def _scratch_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "argus_fetch"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _store(rung: str, url: str, text: str, cfg: FetchConfig) -> tuple[str, str]:
    """The text on disk, LF line ends, capped at ``max_chars_on_disk``; ``chars`` is its length."""
    text = re.sub(r"\r\n?", "\n", text).strip()[:cfg.max_chars_on_disk]
    path = _scratch_dir() / f"{rung}_{hashlib.sha1(url.encode()).hexdigest()[:16]}.md"
    path.write_text(text, encoding="utf-8", newline="\n")
    return str(path), text


_TYPED = re.compile("[∑∏∫√∂∇∞≤≥≈≠∈∉⊂∀∃∼∝⊥∥‖ℝℕℤ𝔼ℙα-ωΑ-Ω\u0302\u0303\u0304ˆ˜\U0001d400-\U0001d7ff"
                    "⇤⇠⇣⌘◆✓\uf8ff]")                             # ∗, ∼, brackets and θ, as many a PDF made on a Mac has them
_LATEX = re.compile(r"\\(?:[dt]?frac|sum|int|prod|sqrt|hat|bar|tilde|math[a-z]+|left|partial|nabla|log|text|operatorname"
                    r"|cdot|leq?|geq?|in|sim|alpha|beta|gamma|delta|epsilon|theta|lambda|mu|pi|rho|sigma|phi|psi|omega)"
                    r"(?![A-Za-z])")


def _flattened(text: str) -> bool:
    """Were its formulas typed out letter by letter (``θ̂ = ∑ᵢ ψᵢ``, ``p✓(x)``), their
    fractions and indices gone?"""
    return len(_TYPED.findall(text)) >= 15 and len(_LATEX.findall(text)) < 5


def fetch(source: dict, *, cfg: FetchConfig, ledger: SpendLedger | None, exa_enabled: bool,
          pinned: bool = False) -> FetchResult:
    """Fetch one search hit through the available chain (see the module doc).
    ``pinned``: a user-appended source, which never calls ``take``."""
    url = _whatwg(source.get("url") or "")
    t0 = time.monotonic()
    tried: list[dict] = []

    def ms() -> int:
        return int((time.monotonic() - t0) * 1000)

    for rung in available_chain(cfg.chain):
        if rung == "exa_text":
            text = (source.get("text") or "").strip()
            if len(text) <= _EXA_TEXT_MIN:
                continue                       # no inline text on this hit: not applicable
            title = source.get("title") or ""
            if _flattened(text) and "native" in cfg.chain:
                tried.append({"rung": rung, "error": "its formulas came without their LaTeX"})
                try:
                    check_target(url)
                    page, page_title = _native(url, source, cfg)
                    if len(_LATEX.findall(page)) < 5 or 2 * len(page) < len(text):
                        raise _RungError("no fuller text with LaTeX there")
                    rung, text, title = "native", page, page_title
                except (_Refused, _RungError) as e:
                    tried.append({"rung": "native", "error": str(e)})
        elif rung == "exa_contents" and not exa_enabled:
            continue
        else:
            if rung not in _RUNGS:
                raise ValueError(f"unknown fetch rung {rung!r}")
            try:
                check_target(url)
                text, title = (_native(url, source, cfg) if rung == "native" else
                               _exa_contents(url, cfg, ledger, pinned) if rung == "exa_contents" else
                               _scrapling(url, cfg) if rung == "scrapling" else
                               _jina(url, cfg) if rung == "jina" else
                               _browser(url, cfg) if rung == "browser" else
                               _intel(rung, url))
                if len(text.strip()) < _MIN_CHARS:
                    raise _RungError(f"only {len(text.strip())} chars of text")
            except _Refused as e:
                tried.append({"rung": rung, "error": str(e)})
                return FetchResult(ok=False, error=str(e), rungs_tried=tried, ms=ms())
            except _RungError as e:
                tried.append({"rung": rung, "error": str(e)})
                continue
        tried.append({"rung": rung, "error": ""})
        path, text = _store(rung, url, text, cfg)
        return FetchResult(ok=True, markdown_path=path, title=title or source.get("title") or "",
                           chars=len(text), fetcher=rung, ms=ms(), rungs_tried=tried)
    return FetchResult(ok=False, error="; ".join(f"{t['rung']}: {t['error']}" for t in tried)
                       or f"no fetch rung applies (chain: {cfg.chain})", rungs_tried=tried, ms=ms())


__all__ = ["FetchResult", "fetch", "available_chain", "missing_rungs", "status", "intel_available",
           "check_target", "INTEL_AVAILABLE", "SCRAPLING_AVAILABLE", "BROWSER_AVAILABLE", "MARKITDOWN_AVAILABLE",
           "INSTALL", "OFFICE_SUFFIXES"]
