"""Robust JSON parsing for weak-model output — shared by every v3 node.

Extracted from nodes.py (v2) where these helpers were hardened against
the 2026-07-12 empty-report bug: proxy-rerouted weak models write valid
findings but break the surrounding JSON (literal newlines inside string
values, fences, truncation). The v3 engine keeps every structured LLM
output SMALL, but still routes all of them through this parser. LaTeX in
a string value gets its backslashes escaped first (``escape_latex``).
"""
from __future__ import annotations

import json
import re

# LaTeX commands that start like a JSON escape: "\nu" would read as a newline and "u". Only whole words
# that are no English word after a line break ("\nexists", "\nless" and "\nmid" are left out).
_LATEX_NRT = frozenset(
    "nu nabla ne neq neg not notin nolimits nonumber notag newline natural ngeq nleq nsim "
    "tan tanh tag tau tbinom text textbf textit textrm textsc textsf textstyle texttt tfrac therefore theta thetasym tilde times to "
    "top triangle triangleq "
    "rVert rangle rbrace rbrack rceil rfloor rho right rightarrow rightharpoonup rm root rvert".split())
# These three are also a line break before "u", "e.g." and "eq. (7)": LaTeX only where a formula can stand.
_SHORT = frozenset({"nu", "ne", "neq"})
_ABBREVIATED = re.compile(r"\\neq?\.(?!\d)")          # "e.g.", "eq. (7)", but not "\ne .5"
_WORDS_AFTER = re.compile(r"\\neq?[ -][^\W\d_]{2}")   # "e lo sviluppo", "e-commerce"
_PRICE = re.compile(r"\$(?=\d[^$]*?(?<![\\A-Za-z{])[A-Za-z]{3})")      # "$5 million": no formula begins there
_LATEX_FIELD = re.compile(r'"latex"\s*:\s*"\Z')         # the digest's: a formula without dollars
_BACKSLASH = re.compile(r"\\(?:u[0-9a-fA-F]{4}|([a-zA-Z]+)|.)", re.S)


def _in_formula(before: str, word_follows: bool) -> bool:
    """Can a formula stand after ``before``: between dollars or ``\\(`` ``\\)``, or, if no word follows, after a space or a bracket?"""
    return (before.count(r"\(") > before.count(r"\)") or not word_follows and before[-1:] in " ([{"
            or _PRICE.sub("", before.replace("$$", "$")).count("$") % 2 == 1)


def escape_latex(t: str) -> str:
    """Double the backslash of a LaTeX command inside a JSON string.

    A model that writes ``"\\frac{a}{b}"`` with one backslash means the
    command, but JSON reads ``\\f``, ``\\b``, ``\\n``, ``\\t`` and ``\\r`` as control
    characters ("rac{a}{b}") and rejects the reply for any other letter
    (``\\sum``). Escapes that are right (``\\\\``, ``\\"``, ``\\/``, ``\\uXXXX``, a
    newline before a word) stay. Run before the first parse: the damage
    parses without an error.
    """
    def fix(m: re.Match) -> str:
        found, word = m.group(0), m.group(1)
        if word is None:
            return found if found[1:2] in ('\\', '"', "/", "u") else "\\" + found
        if word in ("b", "f") or _ABBREVIATED.match(t, m.start()) or word in _SHORT and not (
                _LATEX_FIELD.search(t[max(0, start - 40):start]) or _in_formula(t[start:m.start()], bool(_WORDS_AFTER.match(t, m.start())))):
            return found
        if word[0] in "nrt":
            return "\\" + found if word in _LATEX_NRT else found
        return "\\" + found

    out: list[str] = []
    in_str = False
    i = start = 0
    while i < len(t):
        if in_str and t[i] == "\\" and (m := _BACKSLASH.match(t, i)):
            out.append(fix(m))
            i = m.end()
            continue
        if t[i] == '"':
            in_str, start = not in_str, i + 1
        out.append(t[i])
        i += 1
    return "".join(out)


def repair_json(t: str) -> str:
    """Escape literal control chars inside JSON string values.

    The #1 cause of parse failures: a model writes a long string value
    with LITERAL newlines/tabs, which is invalid JSON. We walk the text
    tracking whether we're inside a quoted string and escape raw
    \\n \\r \\t so ``json.loads`` can recover the object.
    """
    out: list[str] = []
    in_str = False
    escaped = False
    for ch in t:
        if in_str:
            if escaped:
                out.append(ch)
                escaped = False
                continue
            if ch == "\\":
                out.append(ch)
                escaped = True
                continue
            if ch == '"':
                in_str = False
                out.append(ch)
                continue
            if ch == "\n":
                out.append("\\n")
                continue
            if ch == "\r":
                out.append("\\r")
                continue
            if ch == "\t":
                out.append("\\t")
                continue
            out.append(ch)
        else:
            if ch == '"':
                in_str = True
            out.append(ch)
    return "".join(out)


def parse_json_obj(text: str, *, min_keys: int = 1,
                   require_any: tuple[str, ...] | None = None) -> dict:
    """Best-effort JSON parse; tolerates ```json fences and embedded JSON.

    Strategy:
      1. Strip outer fences and try direct parse (raw, then repaired).
      2. Balanced-brace match — outermost valid JSON object (raw, then
         repaired), respecting ``require_any``.
      3. Fall back to a ```json fenced block.

    ``min_keys`` rejects trivially-empty objects like ``{}``.
    ``require_any`` (e.g. ``("findings","no_evidence")``) forces the
    parser to accept ONLY an object containing at least one of those
    top-level keys — so a truncated/newline-broken response can't cause
    it to latch onto an inner object.
    """
    raw = text or ""

    def _accept(d) -> dict | None:
        if not isinstance(d, dict):
            return None
        if len(d) < min_keys:
            return None
        if require_any and not any(k in d for k in require_any):
            return None
        return d

    def _try(candidate: str) -> dict | None:
        candidate = escape_latex(candidate)
        for variant in (candidate, repair_json(candidate)):
            try:
                d = _accept(json.loads(variant))
                if d is not None:
                    return d
            except Exception:
                continue
        return None

    # 1. Direct (after fence stripping), raw then repaired.
    t = raw.strip()
    t = re.sub(r"^```(?:json)?", "", t, flags=re.IGNORECASE).strip()
    t = re.sub(r"```$", "", t).strip()
    d = _try(t)
    if d is not None:
        return d
    # 2. Balanced braces — try the span that starts at each '{', left to
    #    right. A failed span advances one character, so inner objects
    #    are tried too (``require_any`` stops it latching onto one).
    #    Brace counting is not string-aware: a '{' inside a string value
    #    shifts the span.
    s = t
    i = 0
    while i < len(s):
        if s[i] == "{":
            depth = 0
            for j in range(i, len(s)):
                if s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                    if depth == 0:
                        d = _try(s[i:j + 1])
                        if d is not None:
                            return d
                        break
            i += 1
        else:
            i += 1
    # 3. Try json-fenced block.
    m = re.search(r"```json\s*(\{.*?\})\s*```", raw, re.DOTALL |
                  re.IGNORECASE)
    if m:
        d = _try(m.group(1))
        if d is not None:
            return d
    raise ValueError(
        f"no useful JSON object found in: {raw[:200]!r} "
        f"(required >= {min_keys} keys"
        + (f", any of {require_any}" if require_any else "") + ")"
    )


def salvage_objects(text: str, *, required_keys: tuple[str, ...]) -> list[dict]:
    """Extract objects with the given keys from unrecoverable JSON.

    Scans for ``{...}`` spans whose every key in ``required_keys`` is
    present AND truthy, and returns them in order. Last-resort so real
    content the model produced isn't thrown away because its wrapper
    JSON broke.

    It rescues TRUNCATED output: the wrapper's opening brace never
    closes, so the scan walks on into the inner objects. A wrapper that
    DOES close but is broken in the middle (e.g. an unescaped quote) is
    tried as one span, fails, and is skipped whole — the valid objects
    inside it are never revisited, so the result is ``[]``.
    """
    out: list[dict] = []
    s = text or ""
    i = 0
    while i < len(s):
        if s[i] == "{":
            depth = 0
            for j in range(i, len(s)):
                if s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                    if depth == 0:
                        span = escape_latex(s[i:j + 1])
                        for variant in (span, repair_json(span)):
                            try:
                                obj = json.loads(variant)
                            except Exception:
                                continue
                            if (isinstance(obj, dict)
                                    and all(obj.get(k) for k in required_keys)):
                                out.append(obj)
                            break
                        i = j
                        break
        i += 1
    return out


def salvage_findings(text: str) -> list[dict]:
    """v2-compatible wrapper: finding objects have claim + citation_urls."""
    return salvage_objects(text, required_keys=("claim", "citation_urls"))


__all__ = ["escape_latex", "repair_json", "parse_json_obj", "salvage_objects",
           "salvage_findings"]
