"""Code samples of a report, copied from the pages the research read
(docs/superpowers/specs/2026-12-25-report-formats-design.md).

No model writes code here. ``find`` takes the blocks of code out of a page's
saved text, fenced or not; one call of the content step names at most two of
them and their lines by number; ``take`` copies those lines when they are whole
statements. What a sample shows is a model's phrase, and the panel's judge reads
it beside the code. ``draw`` writes the section, page cited, at build time.
"""
from __future__ import annotations

import re
from itertools import starmap
from os.path import commonprefix

from .jsonx import parse_json_obj

HEADING = "Code samples"
LABEL = "Copied word for word from the pages cited. Argus has not run it."
MAX_SAMPLES, MAX_LINES, SHOWS_CHARS = 2, 30, 90
_CHARS, _PER_PAGE, _BLOCK_LINES, _LINE = 14_000, 6, 45, 120        # of the prompt that offers the blocks
_LONGEST = 200                                     # characters of a line: minified code is no sample
_HIDDEN = re.compile(r"\[email\s*protected\]")       # what a page shows in place of "name@host", package versions too

_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)")
_NO_CODE = {"text", "txt", "plain", "plaintext", "output", "bibtex", "bib", "latex", "tex", "mermaid", "markdown", "md",
            "diff", "log", "csv"}
# A line that is code by its form. ponytail: the common languages; one it misses on a page without fences costs a sample
_CODE = re.compile(r"""\s*(?:
    (?:(?:let|const|var|val|auto|final|mut|export|static)\s+)*[\w.\[\]"'*&]+(?:\s*:\s*[\w\[\], .|&<>]+)?\s*[-+*/%|&^:]?=(?!=)\s*\S.*
  | .*[;{}]
  | [\w.:!]+\(.*\)[;:,?]?
  | @\w[\w.]*(?:\(.*)?
  | (?:def|class|func|fn|function|proc|struct|impl|for|while|if|elif|else|try|except|with|switch|pub|public|private|static|async)\b.*[:{(=]
  | (?:import|from|using|package|\#include|use)\s+[\w.<"'{:*/@-]+(?:\s+(?:import|as|from)\s+.+|[;>"'}]*)
  | [\w."'=\s\[\](){},:<>*&@-]*[(\[{]
  | [)\]}]+[;,)?]*(?:\.\w+\(.*)?
  | (?:\$|>>>|sudo|pip3?|uvx?|npm|npx|yarn|pnpm|cargo|git|docker|kubectl|curl|wget|brew|apt|apt-get|conda|poetry|pdm|python3?|node|cmake|helm)
    \s+[\w./-]+(?:\s+\S+){0,12}(?<![.:])
  | (?:SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|FROM|WHERE|GROUP\ BY|ORDER\ BY|JOIN|WITH)\s.+(?<!\.)
  )\s*""", re.X)
_COMMENT = re.compile(r"\s*(?:#(?![#\[])|//|/\*|\*/|--\s)")
_LIST = re.compile(r"\s*(?:[-*+•]|\d+[.)])\s")
_LEAD_IN = re.compile(r"(?:[A-Z][a-z]+(?: [a-z]+){1,4}|Examples?|Usage|Output|Note): (?=\S)")      # "Supported example: ("
_PROMPT = re.compile(r"\s*(?:>>>|In \[\d+\]:)(?: |$)")
_MORE = re.compile(r"\s*\.\.\.:?(?: |$)")
_PROSE = re.compile(r"\s*[A-Z][a-z]+(?: [\w'’,()-]+){5,}")
_BETWEEN = 3                                       # blank or comment lines inside one block
_STRING = re.compile(r"""(\"\"\"|''').*?\1|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n()\[\]{}])*'|'(?:\\.|[^\\\n])'""", re.S)
_REMARKS = (r"(?:#|//).*", r"#.*", r"(?!)")        # "//" divides in Python, "#" is no comment in CSS
_GOES_ON = re.compile(r"\s*(?:[.)\]}]|(?:else|elif|elsif|except|catch|finally|end|fi|done|esac|and|or)\b)")
_OPENS = re.compile(r".*(?:[:,\\=+(\[{]|&&|\|\|)\s*")
# What can stand without what it is in: a method, an item, an element, else what opens a body or a key.
# ponytail: not a method whose brace has a line of its own (C#); it is taken with its class
_WHOLE = re.compile(r"\s*(?:[@<]\w|-\s|(?:async|def|class|func|fn|function|pub|public|private|protected|static|export)\b).*"
                    r"|(?!\s*(?:return|yield|throw)\b).*[^\s=(\[,]\s*[:{]\s*")
_CLOSES = {")": "(", "]": "[", "}": "{"}

SYSTEM = f"""You choose the code samples of a research report. You get the user's
question and blocks of code copied from the pages the research read, their lines
numbered.

Return ONLY JSON:
{{"samples": [{{"block": 2, "first": 1, "last": 9, "language": "python",
              "shows": "<what these lines do, at most {SHOWS_CHARS} characters>"}}, ...]}}

- At most {MAX_SAMPLES}, the most useful first: the shortest that show the reader how to do
  what the question is about, in the language it is about. Two only if they show
  different things: the same in a second language is not. [] if none helps.
- "first" and "last": whole statements, at most {MAX_LINES} lines. No statement begins
  before "first", and every bracket and body that opens also ends.
- No program output, no logs, no licence text, and nothing the page shows as
  wrong or asks about.
- "shows": one plain phrase about what the lines do. No praise, no result they
  do not state.
"""


# ---------------------------------------------------------------------------
# The blocks of a page
# ---------------------------------------------------------------------------

def _indent(line: str) -> int:
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _tidy(lines: list[str]) -> list[str]:
    """``lines`` without the blank ones around them and the indentation they share."""
    while lines and not lines[0].strip():
        lines = lines[1:]
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    shared = len(commonprefix([ln[:len(ln) - len(ln.lstrip())] for ln in lines if ln.strip()]))      # tabs or spaces
    return [ln[shared:].rstrip() for ln in lines]


def _prints(lines: list[str]) -> bool:
    """A report can show it: the PDF's Courier has a glyph for every character, no line is endless, no fence inside
    ends the block and the page hides none of it."""
    text = "\n".join(lines)
    try:
        text.encode("cp1252")
    except UnicodeEncodeError:
        return False
    return "```" not in text and not _HIDDEN.search(text) and max(map(len, lines)) <= _LONGEST


def _fenced(lines: list[str]) -> list[tuple[str, list[str]]]:
    out, k = [], 0
    while k < len(lines):
        opening = _FENCE.match(lines[k])
        k += 1
        if not opening:
            continue
        start = k
        while k < len(lines) and not ((m := _FENCE.match(lines[k])) and m[1].startswith(opening[1])
                                      and not lines[k][m.end(1):].strip()):
            k += 1
        out.append((re.sub(r"^(?:i?python3?|pycon|py3?)$", "python", opening[2].lower()), lines[start:k]))
        k += 1
    return [(language, block) for language, block in out if language not in _NO_CODE]


def _typed(language: str, lines: list[str]) -> tuple[str, list[str]]:
    """Of an interactive session what was typed, without its prompts; any other block as it is."""
    if not any(map(_PROMPT.match, lines)):
        return language, lines
    out, typing = [], False
    for ln in lines:
        prompt = _PROMPT.match(ln) or (_MORE.match(ln) if typing else None)
        if typing := bool(prompt):
            out.append(ln[prompt.end():])
    return "python", out


def _label(line: str, block: list[str]) -> bool:
    """The page's own words after ``block`` ("read_csv · Available on feature csv"): letters no code has, and the
    statement before them is whole."""
    before = next((ln for ln in reversed(block) if ln.strip() and _indent(ln) < _indent(line)), "")
    return not (line.isascii() or _OPENS.fullmatch(before) or _GOES_ON.match(line))


def _is_code(line: str) -> bool:
    return bool(_CODE.fullmatch(line)) and line.isascii() and not _PROSE.match(line) and not _LIST.match(line)


def _bare(lines: list[str]) -> list[tuple[str, list[str]]]:
    """Runs of lines that are code by their form, with what is indented, commented or blank between them. The
    words that lead into one on its first line are the page's, and begin a new one."""
    led = [m.end() if (m := _LEAD_IN.match(ln)) and _is_code(ln[m.end():]) else 0 for ln in lines]
    code = [_is_code(ln[at:]) for ln, at in zip(lines, led)]
    out, k = [], 0
    while k < len(lines):
        if not code[k]:
            k += 1
            continue
        start = end = first = k
        while start and _COMMENT.match(lines[start - 1]):
            start -= 1
        while k < len(lines) and k - end <= _BETWEEN and (k == first or not led[k]):
            ln = lines[k]
            if code[k] or (_indent(ln) >= 2 and ln.strip() and not _LIST.match(ln) and not _PROSE.match(ln)
                           and not _label(ln, lines[start:k])):
                end = k
            elif ln.strip() and not _COMMENT.match(ln):
                break
            k += 1
        k = end + 1
        if sum(code[start:k]) >= 2:
            out.append(("", [*lines[start:first], lines[first][led[first]:], *lines[first + 1:k]]))
    return out


def find(text: str) -> list[tuple[str, list[str]]]:
    """The blocks of code in a page's saved text as ``(language or "", lines)``: its fenced ones, or
    where the page has lost its fences the lines that are code by their form."""
    lines = text.split("\n")
    blocks = starmap(_typed, _fenced(lines) if any(map(_FENCE.match, lines)) else _bare(lines))
    return [(language, tidy) for language, block in blocks if (tidy := _tidy(block)) and _prints(tidy)]


def offer(request: str, pages: list[tuple[int, str, str]]) -> list[dict]:
    """The blocks of ``pages`` (source id, title, text) that one prompt has room for: every page has its
    turn before one has a second, those sharing words with the ``request`` first."""
    asked = set(re.findall(r"[a-z]{3,}", request.lower()))
    turns: list[tuple[int, int, dict]] = []
    for order, (source_id, title, text) in enumerate(pages):
        mine = [{"source_id": source_id, "title": title, "language": language, "lines": lines} for language, lines in find(text)]
        mine.sort(key=lambda b: -len(asked & set(re.findall(r"[a-z]{3,}", "\n".join(b["lines"]).lower()))))
        turns += [(turn, order, b) for turn, b in enumerate(mine[:_PER_PAGE])]
    out, used = [], 0
    for _, _, block in sorted(turns, key=lambda t: t[:2]):
        used += sum(min(len(ln), _LINE) + 5 for ln in block["lines"][:_BLOCK_LINES]) + 80
        if used > _CHARS:
            break
        out.append(block)
    return out


# ---------------------------------------------------------------------------
# The choice
# ---------------------------------------------------------------------------

def prompt(request: str, blocks: list[dict], shown: list[dict], rejected: list[str]) -> str:
    offered = "\n\n".join(
        f"Block {n}: from [{b['source_id']}] {b['title'] or '(untitled)'}{', ' + b['language'] if b['language'] else ''}\n"
        + "\n".join(f"{k}| {ln[:_LINE]}" for k, ln in enumerate(b["lines"][:_BLOCK_LINES], start=1))
        for n, b in enumerate(blocks, start=1))
    return "\n\n".join(x for x in [
        f"Question: {request}", offered,
        "The report shows now:\n" + "\n".join(f"- from [{s['source_id']}] {s['shows']}: {s['code'][:_LINE]}" for s in shown)
        if shown else "",
        "Rejected before. Choose other lines, or leave it out:\n" + "\n".join(rejected) if rejected else "",
        "Return the samples JSON."] if x)


def parse(text: str) -> list[dict]:
    raw = parse_json_obj(text, require_any=("samples",)).get("samples")
    if not isinstance(raw, list):
        raise ValueError(f"'samples' is {type(raw).__name__}, not a list")
    return [s for s in raw if isinstance(s, dict)]


def _number(value, default: int) -> int:
    text = str(value).strip()
    return int(text) if text.isdecimal() else default


def _brackets(text: str) -> str:
    """What is wrong with the brackets of ``text``, "" when each one closes."""
    open_: list[str] = []
    for ch in text:
        if ch in "([{":
            open_.append(ch)
        elif ch in _CLOSES and (not open_ or open_.pop() != _CLOSES[ch]):
            return "starts in the middle of a statement"
    return "leaves a bracket open" if open_ else ""


def _half(before: list[str], lines: list[str], after: str) -> str:
    """Why ``lines`` are no whole statements ("" when they are); ``before``: those above them; ``after``: the next
    line with something on it."""
    first = next((ln for ln in lines if ln.strip() and not _COMMENT.match(ln)), "")
    inside = any(ln.strip() and not _COMMENT.match(ln) and _indent(ln) < _indent(first) for ln in before)
    if (_GOES_ON.match(first) or any(ln.strip() and _indent(ln) < _indent(first) for ln in lines)
            or inside and not _WHOLE.fullmatch(re.sub(_REMARKS[0], "", _STRING.sub('""', first)))):
        return "starts in the middle of a statement"
    text = _STRING.sub('""', "\n".join(lines))
    wrong = [_brackets(re.sub(remark, "", text)) for remark in _REMARKS]
    if all(wrong):
        return wrong[0]
    last = next((ln for ln in reversed(re.sub(_REMARKS[0], "", text).split("\n")) if ln.strip()), "")
    if _OPENS.fullmatch(last) or (after and (_GOES_ON.match(after) or _indent(after) > _indent(first))):
        return "leaves out the rest of its body"
    return ""


def take(raw: dict, blocks: list[dict]) -> tuple[dict | None, str]:
    """The lines a reply names, copied from their block: ``({"source_id", "language", "code", "at"}, "")`` — ``at``:
    the lines taken, as (block, line) —, or None and why not. A choice that stops inside a statement goes on to its end."""
    at = _number(raw.get("block"), 0)
    if not 0 < at <= len(blocks):
        return None, "names no block of the list"
    lines = blocks[at - 1]["lines"]
    first, last = _number(raw.get("first"), 1), min(_number(raw.get("last"), len(lines)), len(lines))
    if not 0 < first <= last or not any(ln.strip() for ln in lines[first - 1:last]):
        return None, "names no lines of its block"
    if last - first >= MAX_LINES:
        return None, f"too long: {last - first + 1} lines, at most {MAX_LINES}"
    why = ""
    for end in range(last, min(len(lines), first - 1 + MAX_LINES) + 1):
        half = _half(lines[:first - 1], lines[first - 1:end], next((ln for ln in lines[end:] if ln.strip()), ""))
        if not half:
            said = str(raw.get("language") or "").strip().lower()
            return {"source_id": blocks[at - 1]["source_id"], "code": "\n".join(_tidy(lines[first - 1:end])),
                    "language": blocks[at - 1]["language"] or (said if re.fullmatch(r"[\w+#.-]{1,20}", said) else ""),
                    "at": {(at, k) for k in range(first, end + 1)}}, ""
        why = why or half
    return None, why


# ---------------------------------------------------------------------------
# The section
# ---------------------------------------------------------------------------

def draw(samples: list[dict] | None) -> str:
    """The section without its heading, "" for no sample."""
    return "\n\n".join([f"_{LABEL}_", *(
        (f"**{s['shows']}** [{s['source_id']}]" if s["shows"] else f"From [{s['source_id']}]:")
        + f"\n\n```{s['language']}\n{s['code']}\n```" for s in samples)]) if samples else ""


__all__ = ["find", "offer", "prompt", "parse", "take", "draw", "SYSTEM", "HEADING", "LABEL", "MAX_SAMPLES", "SHOWS_CHARS"]
