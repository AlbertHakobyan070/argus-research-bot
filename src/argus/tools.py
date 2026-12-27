"""Subprocess wrappers around the intel-stack scripts, plus search, PDF
and YouTube helpers — plain functions the graph nodes and the bot call
(not LangChain ``@tool`` objects).

These wrap, do not reimplement:
  - snatch.py   (universal downloader / web-hunter)
  - crawl.py    (crawl4ai wrapper)
  - article_convert.py (URL/local file -> clean markdown)

Each tool:
  - runs the script as a subprocess with a timeout
  - parses stdout / the resulting files
  - returns a typed Pydantic model the graph nodes can consume

We never import the intel-stack modules directly because they import
playwright/crawl4ai at module top level; keeping them as subprocesses
gives us isolation + lets us time-bound them.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, Field

from . import diagram, media
from .formulas import PLACEHOLDER, SIGNS, Formula, autoformat, mask, unmask

logger = logging.getLogger("argus.tools")

# Optional dependency: DDGS is a free, no-key web search backend. The package
# was renamed from ``duckduckgo_search`` to ``ddgs`` in 2025; the old name
# still installs but its DuckDuckGo endpoint is dead and returns zero hits
# (observed 2026-07-08). We import the maintained ``ddgs`` package first and
# only fall back to the legacy name if it isn't present. Both expose the same
# ``DDGS().text(query, ...)`` API returning ``{title, href, body}`` dicts.
# Tests inject a fake DDGS via ``monkeypatch.setattr(tools, "DDGS", ...)``.
try:  # pragma: no cover - exercised only at runtime when the package is present
    from ddgs import DDGS as _DDGS  # type: ignore[import-not-found]
except Exception:  # pragma: no cover
    try:
        from duckduckgo_search import DDGS as _DDGS  # type: ignore[import-not-found]
    except Exception:  # pragma: no cover - we want graceful degradation
        _DDGS = None  # type: ignore[assignment]

# Re-export under a stable name so tests can ``monkeypatch.setattr(tools, "DDGS", ...)``.
DDGS = _DDGS

INTEL_STACK_DIR = Path(os.environ.get(
    "INTEL_STACK_DIR",
    r"A:\Hermes\Agents\intel-stack\scripts",
)).expanduser()
PYTHON_BIN = Path(sys.executable)  # the argus venv's python

# Some intel-stack scripts need their own venv (feedparser, crawl4ai,
# scrapling, markitdown, yt_dlp). Set INTEL_PYTHON to override; default
# to intel-stack's venv python on this host.
INTEL_PYTHON_BIN = Path(os.environ.get(
    "INTEL_PYTHON",
    r"A:\Hermes\Agents\intel-stack\venv\Scripts\python.exe",
)).expanduser()

DEFAULT_TIMEOUT_S = int(os.environ.get("ARGUS_TOOL_TIMEOUT", "120"))


class SnatchResult(BaseModel):
    ok: bool
    folder: str | None = None
    markdown_path: str | None = None
    title: str = ""
    url: str = ""
    error: str | None = None
    duration_s: float = 0.0


class CrawlResult(BaseModel):
    ok: bool
    folder: str | None = None
    markdown_path: str | None = None
    pages: list[str] = Field(default_factory=list)
    error: str | None = None
    duration_s: float = 0.0


class NormalizeResult(BaseModel):
    ok: bool
    markdown_path: str | None = None
    markdown_text: str = ""
    title: str = ""
    error: str | None = None
    duration_s: float = 0.0


def _run_script(script: str, args: list[str], *, timeout: int = DEFAULT_TIMEOUT_S,
                env_extra: dict[str, str] | None = None,
                python_bin: Path | None = None) -> tuple[int, str, str]:
    """Run an intel-stack script and capture stdout/stderr.

    Default interpreter is INTEL_PYTHON_BIN because every intel-stack
    script depends on heavy modules (feedparser, crawl4ai, scrapling,
    markitdown, yt_dlp) that live only in the intel-stack venv. Routing
    them through PYTHON_BIN (the argus venv) returns ModuleNotFoundError
    instantly — see T2 of Argus Pattern E decomposition.

    We strip PYTHONPATH so the intel-stack subprocess doesn't accidentally
    inherit the argus venv paths or the global Hermes PYTHONPATH leak.
    """
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    if env_extra:
        env.update(env_extra)
    py = python_bin or INTEL_PYTHON_BIN
    cmd = [str(py), str(INTEL_STACK_DIR / script), *args]
    logger.debug("exec: %s", " ".join(cmd))
    try:
        proc = subprocess.run(
            cmd, cwd=str(INTEL_STACK_DIR),
            capture_output=True, text=True,
            timeout=timeout, env=env, encoding="utf-8", errors="replace",
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or "") if isinstance(e.stdout, str) else "", (
            f"timeout after {timeout}s"
        )

def _parse_json_field(out: str, field: str) -> str:
    r"""Extract ``field`` from the last JSON-looking line of stdout.

    Several intel-stack scripts (snatch.py, crawl.py) print a single
    JSON object on stdout like ``{"ok": true, "folder": "A:\..."}``.
    Returns the value of ``field`` if found, else "".

    Defensive: scans *all* lines (not just the last) for one that
    starts with ``{`` and ends with ``}`` and parses; the canonical
    contract is the LAST line is the JSON line, but tools occasionally
    print status banners before it.
    """
    if not out:
        return ""
    candidates = []
    for ln in out.splitlines():
        ln = ln.strip()
        if ln.startswith("{") and ln.endswith("}"):
            candidates.append(ln)
    for ln in reversed(candidates):
        try:
            import json as _json
            obj = _json.loads(ln)
            v = obj.get(field)
            if isinstance(v, str) and v.strip():
                return v
        except Exception:
            continue
    return ""


def _parse_article_convert_path(out: str, *, prefer: str = "md") -> str | None:
    r"""Extract the artifact path from ``article_convert.py`` stdout.

    The script prints lines like ``md: A:\path\file.md`` or
    ``pdf: A:\path\file.pdf`` as its last data line. ``prefer``
    chooses which kind to return (default ``md``); if absent, returns
    the first md/pdf/html line found.
    """
    if not out:
        return None
    md_path = None
    pdf_path = None
    for raw in out.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        # Strip a leading "<kind>: " prefix if present.
        for kind in ("md", "pdf", "html"):
            prefix = f"{kind}: "
            if ln.lower().startswith(prefix):
                candidate = ln[len(prefix):].strip()
                # Defensive: confirm it looks like an absolute path
                # on this host (A:\... or /...).
                if (("\\" in candidate or "/" in candidate)
                        and Path(candidate).exists()):
                    if kind == "md" and md_path is None:
                        md_path = candidate
                    elif kind == "pdf" and pdf_path is None:
                        pdf_path = candidate
                break
    return md_path or pdf_path


def snatch_url(url: str, *, kind: str = "auto",
               dest: str | None = None,
               stealth: bool = False,
               transcript: bool = False,
               timeout: int = DEFAULT_TIMEOUT_S) -> SnatchResult:
    """Run snatch.py for a single URL. Returns the local markdown path.

    Contract (T5 fix): ``snatch.py`` prints a single JSON line on stdout
    like ``{"ok": true, "kind": "articles", "folder": "A:\\\\...\\\\dir"}``.
    Parse the JSON; use ``payload["folder"]`` as the directory. Only
    return ok=True when that directory actually exists and contains
    >=1 .md. Old behavior set ok=True whenever rc==0 even if folder
    parsing failed (e.g. grabbed the literal JSON line as folder,
    which never resolved on disk) — that was the silent-empty-report
    bug observed in t_7f2b625c.

    ``stealth=True`` passes ``--stealth`` so snatch.py escalates to
    Scrapling's ``StealthyFetcher`` (camoufox) for bot-walled / Cloudflare
    article sites. Argus uses this as a last-resort fetch retry (Phase 2).
    ``transcript=True`` passes ``--transcript`` so video URLs yield their
    caption track as markdown evidence.
    """
    args = [url, "--kind", kind]
    if dest:
        args += ["--dest", dest]
    if stealth:
        args.append("--stealth")
    if transcript:
        args.append("--transcript")
    t0 = time.time()
    rc, out, err = _run_script("snatch.py", args, timeout=timeout)
    duration = time.time() - t0
    if rc != 0:
        return SnatchResult(ok=False, url=url, error=(err or out)[-500:],
                            duration_s=duration)
    folder = _parse_json_field(out, "folder")
    md = None
    title = ""
    if folder and Path(folder).is_dir():
        mds = sorted(Path(folder).rglob("*.md"))
        if mds:
            md = str(mds[0])
            try:
                text = mds[0].read_text(encoding="utf-8", errors="replace")
                for ln in text.splitlines():
                    if ln.startswith("# "):
                        title = ln[2:].strip()
                        break
            except Exception:
                pass
    ok = bool(md) and Path(md).exists()
    return SnatchResult(ok=ok, folder=folder or None, markdown_path=md,
                        title=title, url=url, duration_s=duration)


def crawl_url(url: str, *, deep: bool = False, max_pages: int = 8,
              depth: int = 1,
              timeout: int = DEFAULT_TIMEOUT_S) -> CrawlResult:
    """Crawl a documentation site / SPA via crawl.py.

    Contract (T5 fix): ``crawl.py`` prints a single JSON line on stdout
    with at least ``{"ok": true, "folder": "A:\\\\...\\\\dir", ...}``.
    Parse the JSON; use ``payload["folder"]`` as the directory and
    collect up to ``max_pages`` .md files under it. Only return ok=True
    when the directory exists AND produced >=1 .md. Old behavior set
    ok=True whenever rc==0 even if folder parsing failed.
    """
    args = [url, "--max-pages", str(max_pages), "--depth", str(depth)]
    if deep:
        args.append("--deep")
    t0 = time.time()
    rc, out, err = _run_script("crawl.py", args, timeout=timeout)
    duration = time.time() - t0
    if rc != 0:
        return CrawlResult(ok=False, error=(err or out)[-500:],
                           duration_s=duration)
    folder = _parse_json_field(out, "folder")
    md = None
    pages: list[str] = []
    if folder and Path(folder).is_dir():
        # crawl.py writes each page as "<!-- source: <url> -->" + markdown, then an
        # index.md summary ("# Crawl of …") — which sorted first whenever the page's
        # slug sorts after "index" and was returned as the page (run 104a2cb1).
        mds = [p for p in sorted(Path(folder).rglob("*.md")) if _is_crawled_page(p)]
        if mds:
            md = str(mds[0])
            pages = [str(p) for p in mds[:max_pages]]
    ok = bool(md) and Path(md).exists()
    return CrawlResult(ok=ok, folder=folder or None, markdown_path=md,
                        pages=pages, duration_s=duration)


_CRAWLED_PAGE = "<!-- source:"


def _is_crawled_page(path: Path) -> bool:
    """A page crawl.py saved (it opens with its source line), not its index.md summary."""
    with path.open(encoding="utf-8", errors="replace") as f:
        return f.read(len(_CRAWLED_PAGE)) == _CRAWLED_PAGE


def normalize_to_markdown(source: str, *, md_only: bool = True,
                           timeout: int = DEFAULT_TIMEOUT_S) -> NormalizeResult:
    """Convert URL or local file -> clean markdown via article_convert.py.

    Contract (T5 fix): ``article_convert.py`` prints the destination
    **as a single-prefixed line**, e.g. ``md: A:\\\\path\\\\file.md``
    (with ``--md-only``, ``pdf:`` and ``html:`` are also possible). The
    old parser treated this line as a *folder* and ran ``rglob('*.md')``
    on it, which never matched because the line is a file path with a
    ``md: `` prefix — that was the silent-empty-report bug. New parser
    strips the ``<kind>: `` prefix and uses the path directly as the
    markdown file path (and verifies it exists).
    """
    args = [source, "--md-only"]
    t0 = time.time()
    rc, out, err = _run_script("article_convert.py", args, timeout=timeout)
    duration = time.time() - t0
    if rc != 0:
        return NormalizeResult(ok=False, error=(err or out)[-500:],
                               duration_s=duration)
    md_path = _parse_article_convert_path(out, prefer="md")
    md_text = ""
    title = ""
    if md_path and Path(md_path).is_file():
        try:
            md_text = Path(md_path).read_text(encoding="utf-8", errors="replace")
            for ln in md_text.splitlines():
                if ln.startswith("# "):
                    title = ln[2:].strip()
                    break
        except Exception:
            pass
    ok = bool(md_path) and Path(md_path).exists() and bool(md_text)
    return NormalizeResult(ok=ok, markdown_path=md_path if ok else None,
                           markdown_text=md_text[:20000],
                           title=title, duration_s=duration)


def markdown_to_pdf(md_text: str, pdf_path: str, *, title: str = "") -> list[str]:
    """Render markdown -> PDF with ReportLab Platypus (no browser).

    ReportLab is the only renderer. A failure is raised to the caller;
    there is no Chromium / intel-stack fallback. ``report_builder_node``
    catches it and records ``pdf: <exc>`` in the run's errors, as it does
    what comes back: the formulas the finished PDF could not draw as they
    are meant, one line per kind of problem.
    """
    return _render_pdf_reportlab(md_text, pdf_path, title=title)


def _drawn(found: Sequence[Formula]) -> str:
    """The first line of the keywords of a PDF that has these formulas drawn. Below it stands what could not be drawn."""
    if not found:
        return ""
    return "formulas drawn " + hashlib.sha256("\n".join(f"{f.display} {f.tex}" for f in found).encode()).hexdigest()[:12]


def _keywords(pdf_path: Path) -> list[str]:
    """The lines of the keywords that Argus gave a PDF (``_drawn``). One that pypdf cannot read has none."""
    import pypdf
    try:
        meta = pypdf.PdfReader(pdf_path).metadata
    except pypdf.errors.PyPdfError:
        return [""]
    keywords = meta and meta.keywords or ""
    return keywords.split("\n") if keywords.startswith("formulas drawn ") else [""]


@contextmanager
def _replacing(path: Path) -> Iterator[Path]:
    """A new file to write beside ``path``, whose place it takes once it is whole."""
    new = path.with_name(f".{path.stem}-{secrets.token_hex(4)}{path.suffix}")
    try:
        yield new
        try:
            os.replace(new, path)
        except PermissionError as e:
            raise PermissionError(f"{path.name} could not be replaced, it may be open in another program "
                                  f"({e.strerror})") from e
    finally:
        new.unlink(missing_ok=True)


def refresh_report(folder: Path, *, title: str, pdf: bool = True) -> list[str]:
    """A saved report as a new one is, before it is sent again: its formulas in the
    canonical form in report.md, where nothing else changes, and with ``pdf`` drawn in
    report.pdf, which is rendered anew unless it has them and no other. One with the
    reader's own notes in it stays beside the new one, named after the time they were
    saved. A report without a formula keeps its files. Returns what the PDF could not
    draw (``markdown_to_pdf``); a failure is raised, and leaves the file it concerns whole.
    """
    md_path, pdf_path = folder / "report.md", folder / "report.pdf"
    for path in (md_path, pdf_path):
        if path.is_symlink():           # it may lead out of the folder that the caller has checked
            raise RuntimeError(f"{path.name} is a link to another file")
    if not md_path.exists():
        return []
    saved = md_path.read_bytes()
    text = saved.decode("utf-8").replace("\r\n", "\n")
    fresh = autoformat(text)
    found = mask(fresh)[1]
    if found and fresh != text:         # before the PDF: rendering takes seconds, and an edit saved while it runs stays
        with _replacing(md_path) as new:
            new.write_text(fresh, encoding="utf-8", newline="\r\n" if b"\r\n" in saved else "\n")
            if md_path.read_bytes() != saved:
                raise RuntimeError("report.md was saved by another program at this moment; ask for it once more")
    if not pdf or not pdf_path.exists():
        return []
    mark, *problems = _keywords(pdf_path)
    if mark == _drawn(found):
        return problems
    with _replacing(pdf_path) as new:
        problems = markdown_to_pdf(fresh, str(new), title=title)
        old = pdf_path.read_bytes()
        if b"ReportLab" not in old[:99] or old.count(b"%%EOF") > 1:     # another program has saved it: a viewer, with notes
            saved_at = time.strftime("%Y%m%d_%H%M%S", time.localtime(pdf_path.stat().st_mtime))
            with _replacing(pdf_path.with_name(f"report-{saved_at}.pdf")) as kept:       # never through a link of that name
                kept.write_bytes(old)
        if pdf_path.read_bytes() != old:
            raise RuntimeError("report.pdf was saved by another program at this moment; ask for it once more")
        return problems


# ---------------------------------------------------------------------------
# PDF type system — "old money" editorial design (2026-07-16 redesign).
#
# Two serif families instead of the old sans-heading/serif-body mismatch:
#   Cardo        — display face for the title page + section headings
#                  (a Renaissance book-face, dignified rather than loud)
#   Crimson Text — body face (warm, literary, reads like a printed book)
#   Cormorant SC — small caps, used only for the tracked title-page kicker
#
# Bundled as static TTFs under assets/fonts/ (OFL-licensed, see OFL.txt in
# that folder) so rendering is identical on any machine/CI runner — never
# dependent on whatever happens to be installed in Windows' font list.
# ---------------------------------------------------------------------------

FONTS_DIR = Path(__file__).resolve().parent / "assets" / "fonts"

_REPORT_FONT_ROLES: dict[str, str] | None = None


def _register_report_fonts() -> dict[str, str]:
    """Register the bundled report fonts once per process.

    Returns a role -> registered-font-name map so callers never need to
    know the underlying file names. A missing or broken font file raises
    (ReportLab's ``TTFError``) and nothing is cached: there is no hidden
    base14 fallback (v4 WP-C) — report_builder records the PDF failure as
    an ``[r<k>] pdf:`` line and a degradation note, and report.md still
    ships.
    """
    global _REPORT_FONT_ROLES
    if _REPORT_FONT_ROLES is not None:
        return _REPORT_FONT_ROLES
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    custom = {
        "display": "Cardo-Regular", "display_bold": "Cardo-Bold",
        "display_italic": "Cardo-Italic",
        "body": "CrimsonText-Regular", "body_italic": "CrimsonText-Italic",
        "body_semibold": "CrimsonText-SemiBold",
        "body_bold": "CrimsonText-Bold",
        "body_bold_italic": "CrimsonText-BoldItalic",
        "caps": "CormorantSC-SemiBold",
    }
    for name in dict.fromkeys(custom.values()):
        pdfmetrics.registerFont(TTFont(name, str(FONTS_DIR / f"{name}.ttf")))
    pdfmetrics.registerFontFamily(
        "Cardo", normal="Cardo-Regular", bold="Cardo-Bold",
        italic="Cardo-Italic", boldItalic="Cardo-Bold")
    pdfmetrics.registerFontFamily(
        "CrimsonText", normal="CrimsonText-Regular",
        bold="CrimsonText-Bold", italic="CrimsonText-Italic",
        boldItalic="CrimsonText-BoldItalic")
    _REPORT_FONT_ROLES = custom
    return _REPORT_FONT_ROLES


# Emoji / pictograph ranges — Argus's chat-facing strings (progress
# messages, appendix headings) use emoji freely, which is correct for
# Telegram but renders as a missing-glyph box ("▯▯") in every text font
# available to ReportLab (base14 and the bundled serifs alike, since none
# carry color/symbol glyphs). Stripped only in the PDF text path — the
# .md file and Telegram messages keep their emoji untouched.
_EMOJI_RE = re.compile(
    "(?:["
    "\U0001F300-\U0001FAFF"   # pictographs, symbols, supplemental, emoticons
    "\U00002600-\U000027BF"   # misc symbols + dingbats (incl. warning sign)
    "\U0001F1E6-\U0001F1FF"   # regional indicator flags
    "\U0000FE0F"              # variation selector-16 (emoji presentation)
    "\U0000200D"              # zero-width joiner
    "]|[\U00002190-\U000021FF]\U0000FE0F)+\\s?",       # an arrow only as an emoji: "E → 0" is text
    flags=re.UNICODE,
)
# In a paragraph's markup, outside code: a sign with its accents that the text's font may lack.
_SIGN_RE = re.compile(r'(?P<code><font name="Courier".*?</font>)|[^\x00-\u02ff\ue000-\uf8ff][\u0300-\u036f]*', re.S)


def _strip_emoji(text: str) -> str:
    return _EMOJI_RE.sub("", text or "")


# [title](address "tooltip") in the PDF's text: brackets inside title and address come in pairs. A code span, matched
# first, holds no link.
_LINK_RE = re.compile(r"`([^`]+)`|(?<![\\!])\[((?:\[[^\[\]]*\]|[^\[\]])+)\]"
                      r"\((https?://(?:\([^\s()]*\)|[^\s()])+)(?:\s+\"[^\"]*\")?\)")
# The source list. A fenced block, matched first, holds none.
_SOURCES_RE = re.compile(r"^[ \t]*```.*?(?:^[ \t]*```|\Z)|^## Sources[ \t]*$.*?(?=^#{1,2} |^-{3,}[ \t]*$|^[ \t]*```|\Z)", re.M | re.S)
# An entry of it: a page's title can hold any sign and line breaks, a file's address spaces.
_SOURCE_RE = re.compile(r"^(\d{1,3}\. )\[((?:.*\n(?!\d{1,3}\. ))*?.*)\]\((https?://\S*|file://.*)\)[ \t]*$", re.M)
_URL_SIGNS = ":/?#[]@!$&'()*+,;=%"          # what an address may hold besides letters, digits and "-._~"


def _render_pdf_reportlab(md_text: str, pdf_path: str, *, title: str) -> list[str]:
    """Old-money editorial PDF via ReportLab (no browser).

    Design: warm ivory page, a single hairline frame, one serif type
    system throughout (Cardo for display/headings, Crimson Text for
    body, Cormorant SC for the tracked title-page kicker), an oxblood
    + brass accent palette instead of the old flat blue, and grouped
    "card" treatment for blockquotes/warnings/the quality summary
    (previously each blockquote LINE rendered as its own fragment —
    the quality summary read as loose italic lines, not a cohesive
    box). ReportLab is the only render path (fast, deterministic, no
    browser); a failure propagates to the caller.

    Why ReportLab and not a browser
    -------------------------------
    Some Windows machines (Albert's is one) have flaky pagefile behaviour
    when Chromium spins up. The ReportLab path is ~50ms and produces a
    deterministic, font-safe PDF even on a constrained host.
    """
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.enums import TA_LEFT
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.platypus import (
        BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer,
        Preformatted, Table, TableStyle, HRFlowable, Flowable, KeepTogether,
    )
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics

    fonts = _register_report_fonts()

    # ---- palette: warm ivory paper, oxblood + brass accents ------------
    PAPER = colors.HexColor("#FBF7EE")       # page background
    PAPER_EDGE = colors.HexColor("#F1E8D6")  # zebra / card fill tint
    INK = colors.HexColor("#2A2420")         # body ink (warm near-black)
    INK_SOFT = colors.HexColor("#5B5044")    # meta / caption ink
    ACCENT = colors.HexColor("#6E2A34")      # oxblood -- headings, rules, cites
    GOLD = colors.HexColor("#9C7A3C")        # brass -- fine rules, borders
    GOLD_SOFT = colors.HexColor("#C9AE7C")
    QUALITY_BG = colors.HexColor("#F4ECDD")
    WARNING_BG = colors.HexColor("#F3E4DC")
    WARNING_ACCENT = colors.HexColor("#8C3229")
    CODE_BG = colors.HexColor("#F1E9D8")
    CODE_INK = colors.HexColor("#2A2420")
    CODE_DARK_BG = colors.HexColor("#2A2420")
    CODE_DARK_INK = colors.HexColor("#EDE3CF")
    PAGE_W, PAGE_H = A4
    MARGIN = 20 * mm
    FRAME_INSET = 10 * mm
    content_width = PAGE_W - 2 * MARGIN

    # ---- styles ------------------------------------------------------------
    h1 = ParagraphStyle(
        "ArgusH1", fontName=fonts["display_bold"], fontSize=25, leading=30,
        textColor=INK, alignment=TA_LEFT, spaceAfter=0, spaceBefore=0,
    )
    kicker = ParagraphStyle(
        "ArgusKicker", fontName=fonts["caps"], fontSize=13, leading=16,
        textColor=ACCENT, spaceAfter=6,
    )
    h2 = ParagraphStyle(
        "ArgusH2", fontName=fonts["display_bold"], fontSize=15, leading=19,
        textColor=ACCENT, spaceBefore=16, spaceAfter=3, keepWithNext=1,
    )
    h3 = ParagraphStyle(
        "ArgusH3", fontName=fonts["display_italic"], fontSize=12.5,
        leading=16, textColor=INK, spaceBefore=11, spaceAfter=4,
        keepWithNext=1,
    )
    h4 = ParagraphStyle(
        "ArgusH4", fontName=fonts["body_italic"], fontSize=10.5, leading=13,
        textColor=INK_SOFT, spaceBefore=8, spaceAfter=2, keepWithNext=1,
    )
    body = ParagraphStyle(
        "ArgusBody", fontName=fonts["body"], fontSize=10.7, leading=15.5,
        textColor=INK, spaceAfter=5, alignment=TA_LEFT,
    )
    bullet = ParagraphStyle(
        "ArgusBullet", parent=body, leftIndent=14, bulletIndent=4,
        spaceAfter=3,
    )
    numbered = ParagraphStyle(              # room for two digits: a wider number moves its first line right
        "ArgusNumbered", parent=bullet, leftIndent=24,
        bulletFontName=fonts["body"], bulletFontSize=body.fontSize,
    )
    table_head = ParagraphStyle(            # a cell is a Paragraph: its style decides, not the TableStyle
        "ArgusTableHead", parent=body, fontName=fonts["body_bold"],
        textColor=PAPER,
    )
    card_text = ParagraphStyle(
        "ArgusCardText", parent=body, fontName=fonts["body_italic"],
        textColor=INK_SOFT, spaceAfter=0,
    )
    code = ParagraphStyle(
        "ArgusCode", parent=body, fontName="Courier", fontSize=9, leading=11,
        leftIndent=8, textColor=CODE_INK, backColor=CODE_BG,
    )
    codeblock = ParagraphStyle(
        # Colour comes from the wrapping Table in _code_card (below), not
        # from this style's backColor — Preformatted does not reliably
        # paint a ParagraphStyle backColor, which left fenced code blocks
        # rendering as near-invisible pale text with no visible panel.
        "ArgusCodeBlock", parent=code, backColor=None,
        textColor=CODE_DARK_INK, fontSize=8.5, leading=11,
    )
    meta = ParagraphStyle(
        "ArgusMeta", parent=body, fontName=fonts["body_italic"],
        fontSize=8.7, textColor=INK_SOFT, leading=11,
    )
    def esc(s: str) -> str:
        return (s.replace("&", "&amp;")
                 .replace("<", "&lt;")
                 .replace(">", "&gt;"))

    def _track(s: str) -> str:
        """Manual letter-spacing for the small-caps kicker (ReportLab
        ParagraphStyle has no native tracking support): one space between
        letters, three between words. The three are no-break spaces: a
        Paragraph collapses a run of plain ones to a single space."""
        return "\u00a0\u00a0\u00a0".join(" ".join(w) for w in s.split(" ") if w)

    atoms: list[str] = []
    letters = {*pdfmetrics.getFont(fonts["body"]).face.charToGlyph, *range(0x370, 0x400)}    # Greek: the headings' font has it

    def atom(markup: str) -> str:
        """A placeholder for finished markup: no rule of ``md_inline_to_rl`` can cut through it."""
        atoms.append(markup)
        return f"\ue004{len(atoms) - 1}\ue005"

    def link(title: str, address: str, accent: str = "#6E2A34") -> str:
        """``title`` (markup) that opens ``address``. Only a web address can be opened."""
        address = unmask(address, found)
        # Where the title says nothing, its address stands beside it: a title without a word (a formula is a drawing, and
        # cannot be clicked, and ``sign`` makes one of "ℓ"), or with letters that print as empty boxes.
        words = re.sub(rf"<[^>]*>|(?:{PLACEHOLDER.pattern}|ℓ)\S*", "", title)
        if not re.search(r"\w", words) or any(char.isalpha() and ord(char) not in letters for char in words):
            title += f" ({esc(address)})"
        if not address.startswith("http"):
            return atom(title)
        return atom(f'<a href="{esc(quote(address, safe=_URL_SIGNS))}" color="{accent}">{title}</a>')

    def source(m: re.Match) -> str:
        """An entry of the source list, on one line. The title is the page's own: text, no Markdown.
        ``verify_citations`` repeats behind an address what follows its first ")": "x_(1)/y" comes as "x_(1)/y)/y"."""
        address = unmask(m[3], found)
        if address.count(")") > address.count("("):
            address = re.sub(r"^([^)]*\)(.*))\)\2$", r"\1", address)
        return m[1] + link(esc(_strip_emoji(" ".join(m[2].split()))), address)

    def md_inline_to_rl(text: str, accent: str = "#6E2A34") -> str:
        """Light inline-MD -> ReportLab miniHTML: **bold**, *em*, `code`, [title](url), [n]."""
        def whole(m: re.Match) -> str:
            if m[1]:
                return atom(f'<font name="Courier" color="#2A2420" backColor="#F1E9D8">{esc(m[1])}</font>')
            title = f"[{m[2]}]" if re.fullmatch(r"\d{1,3}", m[2]) else m[2]         # a citation keeps its brackets
            return link(md_inline_to_rl(title, accent), m[3], accent)

        s = esc(_LINK_RE.sub(whole, text))
        s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", s)
        s = re.sub(r"\[(\d+)\]",
                   rf'<font color="{accent}"><b>[\1]</b></font>', s)
        # markdown's escaped brackets print bare, as report.md renders them;
        # after the [n] styling, so an escaped "\[3\]" is no citation
        s = s.replace("\\[", "[").replace("\\]", "]")
        return re.sub("\ue004(\\d+)\ue005", lambda m: atoms[int(m[1])], s)

    # ---- formulas ----------------------------------------------------------
    # Placeholders from here on: no rule below reads LaTeX. (A source PDF's text can hold
    # private-use characters of its own; no font here has a glyph for them.)
    masked, found = mask(autoformat(re.sub("[\ue000-\ue005]", "", md_text or "")))
    masked = _SOURCES_RE.sub(lambda m: _SOURCE_RE.sub(source, m[0]) if m[0].startswith("#") else m[0], masked)
    if found:
        from . import pdf_formulas
    alone = re.compile(rf"\s*{PLACEHOLDER.pattern}\s*((?:\[\d{{1,3}}\]\s*)*)")
    undrawn: dict[str, str] = {}            # a problem -> the first formula that has it
    mark = _drawn(found)                    # before ``sign`` adds to them

    def draw_formula(k: int, style, room: float):
        """Formula ``k`` no wider than ``room``; its LaTeX in the code face if the engine refuses it."""
        try:
            drawn = pdf_formulas.Drawn(found[k], style, room)
            problems = drawn.problems
        except ValueError as e:
            drawn, problems = f'<font name="Courier">{esc(found[k].tex)}</font>', [str(e)]
        for problem in problems:
            undrawn.setdefault(problem, found[k].tex)
        return drawn

    def sign(m: re.Match, glyphs: dict) -> str:
        """One that the text's font lacks, and would print as an empty box: from the headings' font ("β", "≈"), and
        a mathematical one that this lacks too ("⊙", "⇒") as a formula."""
        nonlocal pdf_formulas
        if m["code"] or ord(m[0][0]) in glyphs:
            return m[0]
        if ord(m[0][0]) in pdfmetrics.getFont(fonts["display"]).face.charToGlyph:
            return f'<font name="{fonts["display"]}">{m[0]}</font>'
        if not re.match("[ℓ←-⇪∀-⋿]", m[0]):
            return m[0]
        from . import pdf_formulas
        found.append(Formula(SIGNS.get(m[0], m[0]).strip(), False, m[0]))
        return f"\ue000{len(found) - 1}\ue001"

    def prose(html: str, style, room: float = content_width, **kwargs):
        """A paragraph, with its formulas drawn in it."""
        glyphs = pdfmetrics.getFont(style.fontName).face.charToGlyph
        html = _SIGN_RE.sub(lambda m: sign(m, glyphs), html)
        if not PLACEHOLDER.search(html):
            return Paragraph(html, style, **kwargs)
        return pdf_formulas.paragraph(html, style, lambda k: draw_formula(k, style, room or content_width), **kwargs)

    def equation(k: int, cites: str):
        """A displayed formula on a line of its own, its citations at the right edge."""
        beside = stringWidth(cites, fonts["body_bold"], body.fontSize) + 10 if cites else 0
        drawn = draw_formula(k, body, content_width - beside)
        if isinstance(drawn, str):
            return Paragraph(f"{drawn} {md_inline_to_rl(cites)}", body)
        return pdf_formulas.Equation(drawn, cites, fonts["body_bold"], ACCENT)

    def cell_room(grid: list[list[str]]) -> float:
        """How wide a formula in the table may be: what the columns without one leave, and they
        keep their longest word and 60 % of an equal share."""
        columns, pad = max(map(len, grid)), 14
        share = content_width / columns
        with_formula = {k for row in grid for k, cell in enumerate(row) if PLACEHOLDER.search(cell)}
        taken = sum(max([0.6 * share, *(Paragraph(md_inline_to_rl(row[k]), body if n else table_head).minWidth() + pad
                                        for n, row in enumerate(grid) if k < len(row))])
                    for k in range(columns) if k not in with_formula)
        return max((content_width - taken) / max(1, len(with_formula)), share, 2 * pad) - pad

    class _OrnamentalRule(Flowable):
        """A slender hairline-gap-hairline rule with a small centred
        diamond mark -- a chapter-break flourish in place of a flat solid
        divider bar. Pure vector drawing so it never depends on a
        dingbat/fleuron glyph being present in the text fonts."""

        def __init__(self, width: float, mark_size: float = 3.0):
            super().__init__()
            self.width = width
            self.mark_size = mark_size
            self.height = mark_size * 2 + 10

        def wrap(self, availWidth, availHeight):
            return (availWidth, self.height)

        def draw(self):
            c = self.canv
            y = self.height / 2.0
            s = self.mark_size
            gap = s * 2.6
            mid = self.width / 2.0
            c.setStrokeColor(GOLD)
            c.setLineWidth(0.7)
            c.line(0, y, mid - gap, y)
            c.line(mid + gap, y, self.width, y)
            c.setFillColor(ACCENT)
            p = c.beginPath()
            p.moveTo(mid, y + s)
            p.lineTo(mid + s, y)
            p.lineTo(mid, y - s)
            p.lineTo(mid - s, y)
            p.close()
            c.drawPath(p, fill=1, stroke=0)

    class _WithItsText(KeepTogether):
        """A heading and what stands under it: both on the next page where
        that cannot begin on this one. (``KeepTogether`` itself wants room
        for all of it: half a page would stay empty before a long table.)"""

        def split(self, availWidth, availHeight):
            parts, text = super().split(availWidth, availHeight), self._content[-1]
            room = availHeight - self._H + text.wrapOn(self.canv, availWidth, availHeight)[1]
            begins = room > 0 and text.splitOn(self.canv, availWidth, room)
            text.keepWithNext = 0       # a heading itself only at the report's end: nothing to stay with, split like any text
            return [self.NullActionFlowable(), *self._content] if begins else parts

    least = 1e-6        # Table's splitInRow, the least that a split leaves: with 1, a rest 0.9 points over a page is an error

    def _card(lines_html: list, *, border, accent, fill):
        """One or more already-inline-formatted lines rendered as a
        single bordered, tinted card with a coloured left accent bar --
        used for the quality summary, warnings, and blockquotes. Replaces
        the old per-line paragraph rendering, which fragmented a single
        callout into loose disconnected lines."""
        para = prose("<br/>\n".join(lines_html), card_text, content_width - 28)
        room = PAGE_H - 2 * MARGIN - 18                         # a page's, less the card's padding
        tbl = Table([[para]], colWidths=[content_width - 6],
                    splitInRow=least * (para.wrap(content_width - 28, room)[1] > room)) # only where no page holds it
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), fill),
            ("BOX", (0, 0), (-1, -1), 0.6, border),
            ("LINEBEFORE", (0, 0), (0, -1), 3, accent),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),                # a split that leaves the page no line is none
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
            ("LEFTPADDING", (0, 0), (-1, -1), 13),
            ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ]))
        return [tbl, Spacer(1, 9)]

    def _code_card(text: str) -> list:
        """Fenced code block as a dark panel — Table-painted background
        (reliable) rather than Preformatted's own backColor (proved to
        not paint reliably, leaving code nearly invisible pale-on-pale).
        A line too long for the panel is set smaller, down to 6.5 pt, then
        wrapped."""
        room = (content_width - 32) / 0.6                       # less the paddings; a letter of Courier is 0.6 em wide
        size = max(6.5, min(codeblock.fontSize, room / max(1, *map(len, text.split("\n")))))
        fits = ParagraphStyle("ArgusCodeFits", parent=codeblock, fontSize=size, leading=size * codeblock.leading / codeblock.fontSize)
        pre = Preformatted(text, fits, maxLineLength=round(room / size), splitChars=" ,;", newLineChars="    ")
        tbl = Table([[pre]], colWidths=[content_width - 6],
                    splitInRow=least * (pre.wrap(content_width, 0)[1] > PAGE_H - 2 * MARGIN - 16)) # only where no page holds it
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), CODE_DARK_BG),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ]))
        return [tbl, Spacer(1, 8)]

    def _diagram_card(text: str) -> list:
        """The drawing of a block that ``diagram.markdown`` wrote; nothing for any other."""
        from reportlab.graphics import shapes
        if not (ours := diagram.parse(text)):
            return []
        d = diagram.layout(*ours, lambda t: stringWidth(t, fonts["body"], diagram.SIZE))

        def up(points) -> list[float]:              # a page's y grows upwards
            return [d.height - v if k % 2 else v for k, v in enumerate(points)]

        def words(x: float, y: float, text: str, font: str, size: float, ink) -> None:
            art.add(shapes.String(*up((x, y)), text, fontName=fonts[font], fontSize=size, fillColor=ink, textAnchor="middle"))

        art = shapes.Drawing(d.width, d.height)
        for a in d.arrows:
            way = shapes.Path(strokeColor=GOLD, strokeWidth=1, fillColor=None)
            way.moveTo(*up(a.start))
            for step in a.steps:
                (way.lineTo if len(step) == 2 else way.curveTo)(*up(step))
            art.add(way)
            art.add(shapes.Polygon(up([v for point in a.head() for v in point]), fillColor=GOLD, strokeColor=None))
        for b in d.boxes:
            art.add(shapes.Rect(*up((b.x, b.y + b.h)), b.w, b.h, rx=5, ry=5, fillColor=QUALITY_BG, strokeColor=GOLD, strokeWidth=0.8))
            for x, y, line in b.text():
                words(x, y, line, "body", diagram.SIZE, INK)
        for k, a in enumerate(d.arrows, 1):
            x, y = a.badge
            art.add(shapes.Circle(*up((x, y)), diagram.BADGE, fillColor=PAPER, strokeColor=ACCENT, strokeWidth=0.8))
            words(x, y + 3, str(k), "body_bold", 8.5, ACCENT)
        art.renderScale = min(1, (PAGE_H - 2 * MARGIN - 40) / d.height)
        # in a table: a heading above keeps it as it keeps any other block
        return [Table([[art]], style=[("ALIGN", (0, 0), (0, 0), "CENTER")]), Spacer(1, 8)]

    # ---- page background + hairline frame -----------------------------
    def _draw_page(canvas, _doc):
        canvas.saveState()
        canvas.setFillColor(PAPER)
        canvas.rect(0, 0, PAGE_W, PAGE_H, fill=1, stroke=0)
        canvas.setStrokeColor(GOLD_SOFT)
        canvas.setLineWidth(0.8)
        fx, fy = FRAME_INSET, FRAME_INSET
        fw, fh = PAGE_W - 2 * FRAME_INSET, PAGE_H - 2 * FRAME_INSET
        canvas.rect(fx, fy, fw, fh, fill=0, stroke=1)
        # Small corner ticks -- a restrained engraved-stationery detail.
        canvas.setStrokeColor(ACCENT)
        canvas.setLineWidth(1.1)
        tick = 6
        for cx, cy, dx, dy in (
            (fx, fy + fh, 1, -1), (fx + fw, fy + fh, -1, -1),
            (fx, fy, 1, 1), (fx + fw, fy, -1, 1),
        ):
            canvas.line(cx, cy, cx + dx * tick, cy)
            canvas.line(cx, cy, cx, cy + dy * tick)
        canvas.restoreState()

    doc = BaseDocTemplate(
        str(pdf_path), pagesize=A4,
        title=title or "Argus report",
        author="Argus (coding-app)",
        subject=f"Research report: {title or 'report'}",
        keepTogetherClass=_WithItsText,
    )
    text_frame = Frame(
        MARGIN, MARGIN, content_width, PAGE_H - 2 * MARGIN,
        leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0,
    )
    doc.addPageTemplates([
        PageTemplate(id="argus", frames=[text_frame], onPage=_draw_page),
    ])

    # ---- markdown -> flowables ------------------------------------------
    flow: list = []
    in_code = False
    code_buf: list[str] = []
    table_buf: list[str] = []
    in_table = False
    quote_buf: list[tuple] = []  # (raw_marker_text, html_text)
    in_quote = False
    seen_h1 = False

    def flush_table() -> list:
        if not table_buf:
            return []
        grid = [[c.strip() for c in row.strip().strip("|").split("|")] for row in table_buf]
        if len(grid) >= 2 and all(
            set(c.replace("|", "").replace(":", "").replace("-", "").strip()) == set()
            for c in table_buf[1]
        ):
            grid.pop(1)
        room = cell_room(grid) if found else 0
        rows = [[prose(md_inline_to_rl(c, "#FBF7EE"), table_head, room) for c in grid[0]],
                *([prose(md_inline_to_rl(c), body, room) for c in row] for row in grid[1:])]
        # Columns too wide for the page are scaled down together with their padding (14), and one narrower than that is
        # an error: then only what the padding leaves is shared out.
        words = [max(row[k].minWidth() for row in rows if k < len(row)) for k in range(max(map(len, rows)))]
        widths = None
        if (min(words) + 14) * content_width <= 14 * (sum(words) + 14 * len(words)):
            shares = [max(width, 1) for width in words]                             # an empty column needs some too
            widths = [14 + share * (content_width - 14 * len(words)) / sum(shares) for share in shares]
        drawn = any(map(PLACEHOLDER.search, table_buf))
        room = content_width - 14.1 * len(words)                # the padding, and a little for rounding
        if not drawn and sum(words) <= room:
            # Text alone is shared out as a browser does: a line of its own for each cell if the page is wide enough,
            # else its longest word and the more of the rest the more text the column holds.
            def line(cell) -> float:
                cell.wrap(10_000, PAGE_H)
                return max(cell.getActualLineWidths0(), default=0)
            lines = [max(line(row[k]) for row in rows if k < len(row)) for k in range(len(words))]
            over = sum(lines) - room
            widths = [14.1 + (width - over / len(lines) if over <= 0 else word + (width - word) * (1 - over / (sum(lines) - sum(words))))
                      for word, width in zip(words, lines)]
        tbl = Table(rows, hAlign="LEFT", colWidths=widths)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), ACCENT),
            ("FONTNAME", (0, 1), (-1, -1), fonts["body"]),
            ("FONTSIZE", (0, 0), (-1, -1), 9.3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("GRID", (0, 0), (-1, -1), 0.4, GOLD_SOFT),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [PAPER, PAPER_EDGE]),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE" if drawn else "TOP"),
        ]))
        tbl.wrap(content_width, PAGE_H)
        header, *under = tbl._rowHeights
        if max(header, *under, 0) > PAGE_H - 2 * MARGIN:        # no page holds that row: it goes on over the next
            tbl.splitInRow = least
            tbl.setStyle([("VALIGN", (0, 0), (-1, -1), "TOP")])
        elif header + max(under, default=0) <= PAGE_H - 2 * MARGIN:
            tbl.repeatRows = 1                                  # each page names the columns
        return [tbl, Spacer(1, 8)]

    def _is_quote_line(s: str) -> bool:
        # A bare ">" (no trailing space) is a blank blockquote-continuation
        # line — render_title_block emits exactly this between "Quality
        # summary" and its metrics. Treating only "> " as a quote line
        # broke the continuation there, splitting one card into two with
        # a stray literal ">" rendered as plain body text in between.
        t = s.lstrip()
        return t == ">" or t.startswith("> ")

    def _quote_marker(s: str) -> str:
        t = s.lstrip()
        return "" if t == ">" else t[2:].strip()

    def flush_quote() -> list:
        if not quote_buf:
            return []
        raw0 = quote_buf[0][0]
        html_lines = [h for _, h in quote_buf]
        if raw0.startswith("**Quality summary"):
            return _card(html_lines, border=GOLD, accent=ACCENT,
                        fill=QUALITY_BG)
        if raw0.upper().startswith("WARNING"):
            return _card(html_lines, border=WARNING_ACCENT,
                        accent=WARNING_ACCENT, fill=WARNING_BG)
        return _card(html_lines, border=GOLD_SOFT, accent=GOLD,
                    fill=PAPER_EDGE)

    for raw in masked.splitlines():
        line = _strip_emoji(raw.rstrip())
        if in_table and not line.lstrip().startswith("|"):
            flow.extend(flush_table())
            table_buf = []
            in_table = False
        if in_quote and not _is_quote_line(line):
            flow.extend(flush_quote())
            quote_buf = []
            in_quote = False
        if line.strip().startswith("```"):
            if in_code:
                flow.extend(_diagram_card("\n".join(code_buf)) or _code_card("\n".join(code_buf)))
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(line)
            continue
        if line.lstrip().startswith("|"):
            in_table = True
            table_buf.append(line)
            continue
        if not line.strip():
            flow.append(Spacer(1, 4))
            continue
        if (m := alone.fullmatch(line)) and found[int(m[1])].display:
            flow.append(equation(int(m[1]), "".join(m[2].split())))
        elif line.startswith("# "):
            text = line[2:].strip()
            if not seen_h1:
                flow.append(Paragraph(_track(esc("ARGUS RESEARCH DOSSIER")),
                                      kicker))
                flow.append(prose(esc(text), h1))
                flow.append(Spacer(1, 8))
                flow.append(_OrnamentalRule(content_width))
                flow.append(Spacer(1, 6))
                seen_h1 = True
            else:
                flow.append(prose(esc(text), h1))
                flow[-1].keepWithNext = 1       # not the title: one longer than its page goes on over the next
                flow.append(Spacer(1, 6))
                flow.append(HRFlowable(width="100%", thickness=0.8,
                                       color=GOLD, spaceBefore=2,
                                       spaceAfter=8))
        elif line.startswith("## "):
            flow.append(Spacer(1, 3))
            flow.append(prose(esc(line[3:].strip()), h2))
            flow.append(HRFlowable(width="100%", thickness=0.6,
                                   color=GOLD_SOFT, spaceBefore=1,
                                   spaceAfter=7, hAlign="LEFT"))
        elif line.startswith("### "):
            flow.append(prose(esc(line[4:].strip()), h3))
        elif line.startswith("#### "):
            flow.append(prose(esc(line[5:].strip()), h4))
        elif _is_quote_line(line):
            in_quote = True
            raw_marker = _quote_marker(line)
            html = md_inline_to_rl(raw_marker) if raw_marker else ""
            quote_buf.append((raw_marker, html))
        elif line.lstrip().startswith("- "):
            text = md_inline_to_rl(line.lstrip("- ").strip())
            flow.append(prose(text, bullet, content_width - bullet.leftIndent, bulletText="•"))
        elif m := re.fullmatch(r"\s*(\d{1,3}\.)\s+(.+)", line):
            text = md_inline_to_rl(m[2])
            flow.append(prose(text, numbered, content_width - numbered.leftIndent, bulletText=m[1]))
        elif line.strip() == "---":
            flow.append(HRFlowable(width="55%", thickness=0.6,
                                   color=GOLD_SOFT, spaceBefore=10,
                                   spaceAfter=10, hAlign="CENTER"))
        elif line.startswith("_") and line.endswith("_") and len(line) > 1:
            flow.append(prose(md_inline_to_rl(line.strip("_")), meta))
        else:
            flow.append(prose(md_inline_to_rl(line), body))

    if in_table:
        flow.extend(flush_table())
    if in_quote:
        flow.extend(flush_quote())
    if in_code and code_buf:
        flow.extend(_code_card("\n".join(code_buf)))

    for above, under in zip(flow, flow[1:]):        # a heading takes its rule, the blank lines and a line in italics under it along
        if above.getKeepWithNext() and (isinstance(under, (Spacer, HRFlowable)) or getattr(under, "style", None) is meta):
            under.keepWithNext = 1

    problems = [f"formula `{tex[:80].replace('`', chr(39))}`: {problem}" for problem, tex in undrawn.items()]
    if found:
        doc.keywords = "\n".join([mark, *problems])
    doc.build(flow, **({"canvasmaker": pdf_formulas.FormulaCanvas} if found else {}))
    return problems


# ---------------------------------------------------------------------------
# Web search (handoff action #4 — see HANDOFF-RESEARCH-2026-07-08.md §6)
# ---------------------------------------------------------------------------
#
# ``ddgs_search`` — the duckduckgo-search library, free, no key — returns
# ``list[{url, title, snippet, source}]``. The research engine reaches it
# through graph/search_providers.py, which turns any exception raised here
# (package missing, network, parse, library bug) into the wave's errors
# line — a failed search is never an empty result.


def _normalize_web_hit(
    *, url: str, title: str, snippet: str, source: str
) -> dict[str, str]:
    """Build a single hit dict; never raise on missing keys."""
    return {
        "url": (url or "").strip(),
        "title": (title or "").strip(),
        "snippet": (snippet or "").strip(),
        "source": source,
    }


def _validate_timelimit(timelimit: str | None) -> str | None:
    """Validate the timelimit arg. Empty string is treated as None so callers
    don't have to special-case missing env vars. Anything outside the
    whitelist raises ValueError so callers don't silently send garbage to
    DDGS (which would either ignore it or raise a confusing TypeError).
    Returns the normalized value (None or one of d/w/m/y).
    """
    effective = timelimit if timelimit else None
    if effective is not None and effective not in ("d", "w", "m", "y"):
        raise ValueError(
            f"timelimit must be one of ['d', 'w', 'm', 'y'] or None, got {timelimit!r}"
        )
    return effective


def ddgs_search(query: str, *, max_results: int = 8,
                timelimit: str | None = None) -> list[dict[str, str]]:
    """Search DuckDuckGo via DDGS — the ``ddgs`` package, with the legacy
    ``duckduckgo_search`` name as fallback (see the import block at top).

    Raises ``RuntimeError`` if the library is not installed, and lets any
    DDGS exception propagate (v4: a failed search is reported, never an
    empty result). The mapping from DDGS's ``{href,title,body}`` to our
    unified ``{url,title,snippet}`` schema lives here so callers never have
    to know the source library's field names.

    ``timelimit`` (lifted from NVIDIA AI-Q Blueprint's
    sources/duckduckgo_news_search/src/register.py) scopes results to a
    recency window: ``"d"``=day, ``"w"``=week, ``"m"``=month, ``"y"``=year,
    or ``None`` for no limit. Empty string is treated as None.
    """
    if not (query or "").strip():
        return []
    effective_timelimit = _validate_timelimit(timelimit)
    if DDGS is None:  # pragma: no cover - package not installed on this host
        raise RuntimeError("ddgs_search: neither the ddgs nor the duckduckgo_search package is installed")
    # The library's ``text`` is a context-manager-required method on
    # some versions, and a plain method on others. Use the plain form
    # (matches duckduckgo_search >= 6.x) and fall back to context
    # form on AttributeError for robustness.
    client = DDGS()
    # Build kwargs. Always include timelimit (with None when unset) so
    # callers/tests can observe the decision.
    text_kwargs: dict = {
        "max_results": max(1, int(max_results)),
        "timelimit": effective_timelimit,
    }
    try:
        hits = client.text(query, **text_kwargs)
    except AttributeError:
        with DDGS() as ctx:
            hits = ctx.text(query, **text_kwargs)

    out: list[dict[str, str]] = []
    for h in (hits or [])[: max(1, int(max_results))]:
        if not isinstance(h, dict):
            continue
        out.append(_normalize_web_hit(
            url=h.get("href") or h.get("url") or "",
            title=h.get("title") or "",
            snippet=h.get("body") or h.get("snippet") or "",
            source="ddgs",
        ))
    return out


# ---------------------------------------------------------------------------
# YouTube search (Phase 2) — yt-dlp lives in the intel-stack venv, so we shell
# out to it the same way the fetch wrappers do. Metadata-only (flat playlist)
# keeps it fast: no per-video extraction, no download.
# ---------------------------------------------------------------------------

def _run_yt_dlp(args: list[str], *, timeout: int = 60) -> tuple[int, str, str]:
    """Run ``python -m yt_dlp`` in the ARGUS venv.

    This used to borrow the intel-stack interpreter, which made /find and
    YouTube transcripts depend on a sibling repo that only exists on the
    Windows box. yt-dlp is a declared argus dependency (pyproject), so the
    argus venv already has it and is the correct interpreter — unlike
    ``_run_script``, whose scripts really do need intel-stack's extras
    (feedparser / crawl4ai / markitdown).

    PYTHONPATH is cleared for the same reason as ``_run_script``: the
    parent Hermes venv leaks an incompatible pydantic_core.
    """
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    cmd = [*media._YTDLP_PREFIX, *args]
    logger.debug("exec: %s", " ".join(cmd))
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            env=env, encoding="utf-8", errors="replace",
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as e:
        return 124, (e.stdout or "") if isinstance(e.stdout, str) else "", (
            f"timeout after {timeout}s"
        )


def youtube_search(query: str, *, max_results: int = 6, shorts: bool = False,
                   timeout: int = 60) -> list[dict[str, Any]]:
    """Search YouTube via yt-dlp's ``ytsearch`` and return video metadata.

    Returns a list of ``{url, title, channel, duration, views, snippet,
    source}`` dicts (``source="youtube"``). Fail-soft: any error (yt-dlp
    missing, network, parse) returns ``[]`` so callers never crash.

    ``shorts=True`` biases the query toward Shorts (appends ``#shorts``);
    YouTube Shorts are just short videos, so results are still normal watch
    URLs. ``--flat-playlist`` keeps it fast (metadata only, no download).
    """
    q = (query or "").strip()
    if not q:
        return []
    if shorts:
        q = f"{q} #shorts"
    n = max(1, int(max_results))
    args = [
        f"ytsearch{n}:{q}",
        "--flat-playlist", "--dump-json",
        "--no-warnings", "--quiet", "--ignore-errors",
    ]
    t0 = time.time()
    rc, out, err = _run_yt_dlp(args, timeout=timeout)
    if rc != 0 and not out.strip():
        logger.warning("youtube_search: yt-dlp rc=%s err=%s", rc,
                       (err or "")[-200:])
        return []
    results: list[dict[str, Any]] = []
    for line in out.splitlines():
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            d = json.loads(line)
        except Exception:
            continue
        vid = d.get("id") or ""
        url = (d.get("url") or d.get("webpage_url")
               or (f"https://www.youtube.com/watch?v={vid}" if vid else ""))
        if not url:
            continue
        results.append({
            "url": url,
            "title": d.get("title") or "",
            "channel": d.get("channel") or d.get("uploader") or "",
            "duration": d.get("duration"),
            "views": d.get("view_count"),
            "snippet": (d.get("description") or "")[:400],
            "source": "youtube",
        })
        if len(results) >= n:
            break
    logger.info("youtube_search: %d result(s) in %.1fs", len(results),
                time.time() - t0)
    return results


def _vtt_to_text(vtt_path: Path) -> str:
    """Strip VTT/WebVTT cues to plain readable text.

    WebVTT format (per the smoke test):
        WEBVTT
        Kind: captions
        Language: en

        00:00:01.200 --> 00:00:03.360
        Some text line one
        line two

        00:00:05.318 --> 00:00:07.974
        ...

    We drop the WEBVTT header, the cue timings, any NOTE / STYLE / Kind:
    blocks, and any <...> positioning tags. Cue bodies are kept verbatim,
    joining multi-line cues with a single space.

    Empty input -> ``""`` (never raises).
    """
    try:
        raw = vtt_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""

    # WebVTT often starts with "WEBVTT" or "WEBVTT\nKind: captions".
    # Strip the header section until the first blank line.
    if raw.startswith("WEBVTT"):
        # Skip until first double newline (cue blocks follow)
        head, _, rest = raw.partition("\n\n")
        # If 'rest' still contains the Kind/Language metadata, drop the
        # metadata block too (single trailing line preceding an empty line).
        # Pragmatic: just strip any line matching metadata-ish patterns.
        lines = rest.splitlines()
    else:
        lines = raw.splitlines()

    out_blocks: list[str] = []
    block: list[str] = []
    timing_re = re.compile(
        r"^\d{1,2}:\d{2}:\d{2}\.\d{3}\s+-->\s+\d{1,2}:\d{2}:\d{2}\.\d{3}"
    )
    for line in lines:
        line = line.replace("CARRIAGERETURN", "")
        stripped = line.strip()
        if not stripped:
            if block:
                text = " ".join(b.strip() for b in block if b.strip())
                if text:
                    out_blocks.append(text)
                block = []
            continue
        if timing_re.match(stripped):
            # new cue — flush previous block first
            if block:
                text = " ".join(b.strip() for b in block if b.strip())
                if text:
                    out_blocks.append(text)
                block = []
            continue
        if stripped.startswith(("NOTE", "STYLE", "Kind:", "Language:")):
            continue
        # drop positioning tags like <c.color>...</c>, <00:00:01.200>
        s = re.sub(r"<[^>]+>", "", stripped).strip()
        if s:
            block.append(s)
    if block:
        text = " ".join(b.strip() for b in block if b.strip())
        if text:
            out_blocks.append(text)
    return "\n".join(_dedup_rolling_captions(out_blocks))


def _dedup_rolling_captions(blocks: list[str]) -> list[str]:
    """Collapse YouTube's rolling-caption overlap between cue blocks.

    Auto-generated captions repeat each cue's tail at the head of the
    next cue ("A B C" → "A B C D" → "C D E F"), so a naive join reads
    every phrase twice (live report, 2026-07-10). For each block we find
    the longest word-level overlap between the emitted tail and the new
    block's head, and keep only the extension. Fully-repeated cues are
    dropped; blocks that extend the previous one are merged into it so
    the prose flows.
    """
    def norm(w: str) -> str:
        # Case/punctuation-insensitive comparison: whisper and YouTube
        # both re-case/re-punctuate the repeated words across segments
        # ("…so happy right now." → "Happy right now…").
        return re.sub(r"[^\w']+", "", w).lower()

    out_words: list[str] = []
    out_norm: list[str] = []
    merged: list[str] = []
    for b in blocks:
        words = b.split()
        if not words:
            continue
        words_norm = [norm(w) for w in words]
        tail_norm = out_norm[-40:]
        overlap = 0
        for k in range(min(len(words), len(tail_norm)), 0, -1):
            if tail_norm[-k:] == words_norm[:k]:
                overlap = k
                break
        new = words[overlap:]
        if not new:
            continue  # cue was a full repeat of what we already emitted
        out_words.extend(new)
        out_norm.extend(words_norm[overlap:])
        if overlap and merged:
            merged[-1] = merged[-1] + " " + " ".join(new)
        else:
            merged.append(" ".join(new))
    return merged


class YouTubeTranscriptResult(BaseModel):
    """Result of a single-video transcript fetch. Fail-soft: ``ok=False``
    on any backend/parse error; the caller decides what to surface."""
    ok: bool
    url: str = ""
    title: str = ""
    channel: str = ""
    duration: int | None = None
    language: str = ""
    transcript_text: str = ""
    # Bytes already in memory (utf-8 encoded transcript). The caller can
    # ship them straight to Telegram via BytesIO without a tempdir hop.
    transcript_bytes: bytes = b""
    # Suggested filename for the .txt download. Usually
    # ``<video_id>.txt`` so the user gets a recognisable attachment.
    suggested_filename: str = "transcript.txt"
    # On-disk deliverable path (persistent cache / vault). The constructor
    # was already passing this, but the field was missing — Pydantic v2
    # silently dropped it and reading ``r.transcript_path`` raised
    # AttributeError on the (rare) empty-bytes fallback path.
    transcript_path: str | None = None
    error: str | None = None
    duration_s: float = 0.0


def youtube_video_transcript(
    url: str, *, langs: str = "en.*", timeout: int = 90,
    format: str = "txt", out_dir: Path | str | None = None,
) -> YouTubeTranscriptResult:
    """Fetch ONLY the transcript of one YouTube video.

    No media download (``--skip-download``); yt-dlp writes ``.vtt``
    auto-subtitles to a tmp dir, we strip timings, return plain text.

    ``format`` controls the output:
      - "txt" (default): timings stripped, plain prose (legacy behaviour)
      - "srt":           raw .vtt body with timestamps preserved; the
                         ``transcript_bytes`` payload and the file the
                         bot ships as ``.srt`` are both the verbatim .vtt
    Any other value raises ``ValueError`` before yt-dlp is invoked.

    ``langs`` is forwarded to ``--sub-langs`` (default ``"en.*"`` covers
    all English variants — en-US, en-GB, etc.). The smoke-test video
    produced ``jNQXAC9IVRw.en-en.vtt``; we accept any ``*.vtt``.

    The result's ``transcript_path`` points at the on-disk ``.txt`` /
    ``.srt`` deliverable — in ``out_dir`` (the vault) when given, else in
    the tempdir cache ``argus_ytt_out`` that cache_cleanup ages out (also
    readable via transcript_text). Caller can attach the ``.txt`` to a
    Telegram chat directly — ~10-20 kB for a 10-min video.
    """
    fmt = (format or "txt").lower()
    if fmt not in ("txt", "srt"):
        raise ValueError(
            f"format must be 'txt' or 'srt' (got {format!r})"
        )

    t0 = time.time()
    url = (url or "").strip()
    if not url:
        return YouTubeTranscriptResult(ok=False, error="empty url")
    if not url.startswith(("http://", "https://")):
        return YouTubeTranscriptResult(
            ok=False, url=url, error="not a http(s) url")

    # yt-dlp writes `<outtmpl>.<lang>.<ext>`; use a per-call tmpdir so
    # concurrent fetches don't clobber each other. tempfile is imported
    # at module top so tests can monkeypatch ``tools.tempfile.TemporaryDirectory``.
    with tempfile.TemporaryDirectory(prefix="argus_ytt_") as tmpd:
        tmpdir = Path(tmpd)
        out_tmpl = str(tmpdir / "%(id)s.%(ext)s")
        args = [
            "--skip-download",
            "--write-auto-subs",
            "--write-info-json",
            "--ignore-errors",      # a translated track is often refused (429): go on to the info file
            f"--sub-langs={langs}",
            "--no-warnings",
            "-o", out_tmpl,
            url,
        ]
        # ``--write-info-json`` lets us recover title/channel/duration even
        # though we ran with --skip-download (info-json is metadata-only).
        rc, _out, err = _run_yt_dlp(args, timeout=timeout)
        if rc != 0 and rc != 1:
            # rc=1 sometimes fires when one sub-lang fetches a 429 — the
            # .vtt may still be on disk. Warn and continue.
            logger.warning(
                "youtube_video_transcript: yt-dlp rc=%s err=%s", rc,
                (err or "")[-200:])
        # Find the .vtt and .info.json
        vtt_files = sorted(tmpdir.glob("*.vtt"))
        info_files = sorted(tmpdir.glob("*.info.json"))
        if not vtt_files:
            return YouTubeTranscriptResult(
                ok=False, url=url, duration_s=time.time() - t0,
                error=("no .vtt produced; yt-dlp said: "
                       + ((err or "").strip() or "no stderr")[-300:]))
        # Prefer the first English-flavoured track; else fall back to any vtt.
        chosen: Path | None = None
        for f in vtt_files:
            if ".en" in f.stem or f.stem.endswith("-en"):
                chosen = f
                break
        if chosen is None:
            chosen = vtt_files[0]
        # Format='srt' -> ship the raw .vtt bytes with timestamps intact.
        # Format='txt' (default) -> run _vtt_to_text to get plain prose.
        if fmt == "srt":
            try:
                raw_vtt = chosen.read_text(encoding="utf-8", errors="replace")
            except Exception:
                return YouTubeTranscriptResult(
                    ok=False, url=url, duration_s=time.time() - t0,
                    error=f"vtt read failed ({chosen.name})")
            if not raw_vtt:
                return YouTubeTranscriptResult(
                    ok=False, url=url, duration_s=time.time() - t0,
                    error=f"vtt parse empty ({chosen.name})")
            transcript = raw_vtt
            ext = "srt"
        else:
            transcript = _vtt_to_text(chosen)
            if not transcript:
                return YouTubeTranscriptResult(
                    ok=False, url=url, duration_s=time.time() - t0,
                    error=f"vtt parse empty ({chosen.name})")
            ext = "txt"
        # Parse info.json for metadata if present
        title = ""
        channel = ""
        duration = None
        language = ""
        if info_files:
            try:
                info = json.loads(info_files[0].read_text(
                    encoding="utf-8", errors="replace"))
                title = info.get("title") or ""
                channel = info.get("channel") or info.get("uploader") or ""
                duration = info.get("duration")
                # info dict can carry 'subtitles' or 'automatic_captions'.
            except Exception:
                pass
        # Detect language from the chosen filename suffix
        # 'jNQXAC9IVRw.en-en.vtt' -> 'en-en'
        m = re.match(r".+\.([a-z]{2}(?:[-_][a-zA-Z]{2,4})?)\.vtt$",
                     chosen.name)
        if m:
            language = m.group(1)
        # Derive a stable filename for the .txt/.srt download from the
        # video id in the chosen filename (the vtt stub wraps it). Fall
        # back to the info.json id; fall back to a hash of the URL.
        vid = (chosen.stem.split(".", 1)[0]
               or (info.get("id") if info_files else "")
               or re.sub(r"\W+", "_", url))
        # v2 Phase 3: with ``out_dir`` (the DS-vault transcripts folder)
        # the deliverable gets the vault naming scheme
        # <upload_date>_<id>_<title60>.<ext>; the legacy default stays
        # the tempdir cache with the bare-id name (aged out at startup).
        if out_dir is not None:
            upload_date = ""
            if info_files:
                try:
                    upload_date = str(info.get("upload_date") or "")
                except Exception:
                    upload_date = ""
            safe_title = re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("_")
            fname = f"{upload_date or 'na'}_{vid}_{safe_title[:60]}.{ext}"
        else:
            fname = f"{vid}.{ext}"
        # Persist the deliverable OUTSIDE the tempdir so its cleanup
        # doesn't take the file with it.
        out_path = None
        try:
            stable_dir = (Path(out_dir) if out_dir is not None
                          else Path(tempfile.gettempdir()) / "argus_ytt_out")
            stable_dir.mkdir(parents=True, exist_ok=True)
            out_path = stable_dir / fname
            out_path.write_text(transcript, encoding="utf-8")
        except Exception:
            out_path = None  # not fatal — caller still has bytes
        return YouTubeTranscriptResult(
            ok=True, url=url, title=title, channel=channel,
            duration=duration, language=language,
            transcript_text=transcript,
            transcript_bytes=transcript.encode("utf-8"),
            suggested_filename=fname,
            transcript_path=str(out_path) if out_path else None,
            duration_s=time.time() - t0,
        )

