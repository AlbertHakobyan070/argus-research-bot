r"""LaTeX formulas in markdown: found, written one way, and masked for whoever reads the rest.

One form everywhere, the one Obsidian and pandoc read: ``$x$`` inside a line, and a
displayed formula ``$$x$$`` on a line of its own with its citations after it.
``autoformat`` rewrites every other spelling a model or a page uses to it — ``\(x\)``,
``\[x\]``, ``$ x $``, ``$$`` over several lines, a ``math`` fence, a bare ``align``
environment, a formula with no delimiter at all — and repairs what one renderer or
another refuses. A second pass changes nothing, and text without a formula comes back as
it is: code, links, URLs and amounts of money hold none. ``mask`` swaps each formula for a
placeholder, so markdown, sentence and citation code never reads LaTeX, and ``unmask``
puts them back. ``clip`` shortens a text without cutting into a formula, ``displayed``
lists a text's displayed formulas. ``fold`` spells a formula typed in Unicode (``θ̂₀``) as
LaTeX does, for quote verification.

Pure functions, no I/O, and nothing of the graph package at import (it imports this module).
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from typing import NamedTuple


class Formula(NamedTuple):
    tex: str                # what a renderer takes: one line, repaired
    display: bool
    raw: str                # as the text has it, delimiters included
    cites: str = ""         # "[3][4]" written inside the formula: they belong after it


_INLINE, _DISPLAY, _END = "\ue000", "\ue002", "\ue001"          # private-use characters: no report holds them
PLACEHOLDER = re.compile(f"[{_INLINE}{_DISPLAY}]([0-9]{{1,6}}){_END}")      # group 1: the index into ``mask``'s formulas

# --- finding --------------------------------------------------------------------------------------------------------

_BRACES = r"\{(?:[^{}\n]|\{(?:[^{}\n]|\{(?:[^{}\n]|\{[^{}\n]*\})*+\})*+\})*+\}"        # nested four deep
_GREEK = ("alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi pi rho sigma "
          "tau upsilon phi varphi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega")
# what makes undelimited text a formula (no \text or \log: Windows paths hold those)
_KNOWN = re.compile(r"\\(?:" + "|".join((_GREEK + " frac dfrac tfrac sqrt hat widehat bar overline tilde widetilde vec "
                    "mathbb mathbf mathcal mathrm mathsf boldsymbol operatorname underbrace overset sum prod int infty "
                    "partial nabla ell leq geq neq approx").split()) + r")(?![A-Za-z])")
_INFIX = (r"(?:[-+=<>/−≤≥≈±×·∈→]|\\(?:leq?|geq?|neq?|approx|sim|propto|equiv|in|to|times|cdot|pm|mid|rightarrow)"
          r"(?![A-Za-z])|\\[,;:!])")
_INSIDE = r"[^()\n$\\]|\\[^()\n]"
_GROUP = rf"\((?:{_INSIDE}|\((?:{_INSIDE})*+\))*+\)"
_PIECE = (rf"(?:\\(?!begin|end)[A-Za-z]+(?:\[[^\[\]\n]*\])?(?:{_BRACES})*|\d+(?:\.\d+)?|d?[A-Za-z](?![A-Za-z])|{_GROUP}"
          rf"|(?<=[\w}}])\[(?!\d{{1,3}}\])[^\[\]\n]*\])(?:[_^](?:{_BRACES}|\\[A-Za-z]+|[A-Za-z0-9*+-]))*")
_BARE = (rf"(?<![\w\\:/.])(?![aAI]\s){_PIECE}(?:(?:[ ]?{_INFIX}[ ]?|[ ](?![aAI]\b|\d|[(\[]))?{_PIECE}){{0,100}}")
_ENVS = (r"equation|displaymath|align|flalign|alignat|eqnarray|gather|multline|split|aligned|alignedat|gathered|cases"
         r"|array|[pbBvV]?matrix|smallmatrix")
_LONGEST = 4000         # characters: no formula is longer, and a delimiter that nothing closes costs no more than that
_GAP = r"\n[ \t\r>]*\n"                                         # a blank line, in a block quote too
_ENDS_LINE = _GAP + r"|\n[ \t]*(?:[-*+]|\d{1,3}[.)])[ \t]"      # or a list item: a formula in a line ends there


def _body(never: str = _GAP) -> str:
    """What stands between two delimiters: no "$", no blank line and nothing of ``never`` in it."""
    return rf"(?:(?!{never})(?:[^$\\]|\\.)){{1,{_LONGEST}}}?"


_END_PAD = r"(?<![^\\]\s)\s*+"                                  # any space before a closing delimiter ("\ " is LaTeX's)
_OPEN = r"\$(?!(?<=[\w)\]]\$)\w*[A-Za-z]{2})"                   # a "$" that opens; "fit$coef" is R
# one that closes; right before a letter or a bracket, after a space or a sign, it opens the next name: "$BRK_B, $SPY", "$A_DIR/$B"
_CLOSE = r"\$(?![\d${]|(?:(?<=[\s.,;:/=<>&(\[]\$)|(?<=[^^_][+-]\$))[A-Za-z_\\(])"
_SCAN = re.compile(rf"""
    (?P<keep>\\\$ | (?<!`)(?P<tick>`+)(?!`)(?:(?!{_GAP}).)+?(?<!`)(?P=tick)(?!`) | \]\([^)\n]*\) | https?://\S+)
  | (?P<env>(?:(?<!\\)\\)?\\begin\{{(?P<name>{_ENVS})(?P<star>\*?)\}}{_body()}\\{{1,2}}end\{{(?P=name)(?P=star)\}})
  | (?<!\$)\$\$(?!\$)(?P<block>\s*+{_body()}{_END_PAD})\$\$(?!\$)
  | (?<!\w)\\{{1,2}}\[(?P<bracket>\s*+{_body(_GAP + r"|\\{1,2}\[(?!-?[\d.]+[ ]?[a-z]{2}\])")}{_END_PAD})\\{{1,2}}\](?!\(|\[\D)
  | \\{{1,2}}\((?P<paren>{_body(_ENDS_LINE + r"|\\{1,2}\(")})\\{{1,2}}\)
  | {_OPEN}(?![\s$])(?P<tight>{_body(_ENDS_LINE)})(?<!\s){_CLOSE}
  | {_OPEN}(?![\d$])(?P<loose>{_body(_ENDS_LINE)}){_CLOSE}
  | (?P<bare>{_BARE})
  | (?P<open>)(?=\$|\\\()
""", re.X | re.S)
_LATEX = re.compile(r"\\[A-Za-z|{}]|[\^_]")
_RELATION = re.compile(r"[=<>≤≥≠≈∼∈→±×·∑∏∫√∞∂∇Α-Ωα-ω]")
_WORDED = re.compile(r"\\(?:text[a-z]*|mathrm|mbox|operatorname\*?)\{[^{}]*\}")       # words belong there
_NO_FUNCTION = r"(?!(?:log|ln|exp|min|max|sup|inf|lim|sin|cos|tan|tanh|det|dim|arg|argmin|argmax|mod)(?![A-Za-z]))"
_WORD = re.compile(rf"(?<![\\A-Za-z]){_NO_FUNCTION}[A-Za-z]{{2,}}(?![A-Za-z(])")
_PROSE = re.compile(r"(?<![\\A-Za-z])(?:(?:and|or|the|to|of|per|with|is|are|was|were|from|by|on|at|for)(?![A-Za-z])"
                    r"|[A-Za-z]{3,},?\s[A-Za-z]{3,})", re.I)
_SPOKEN = re.compile(rf"[\w,;]\s+{_NO_FUNCTION}[A-Za-z]{{3,}}(?![A-Za-z(_^{{])")       # a word after a word, no operator between
_DOCUMENT = re.compile(r"\\(?:documentclass|usepackage|section|item|(?:re)?newcommand|def|title|author|cite|ref|include)")
_FENCE_INFO = re.compile(r" {0,3}(`{3,}|~{3,})[ \t]*(math|katex|latex|tex)[ \t]*", re.I)
_OPENS = re.compile(r"\$(?!\d)|\\{1,2}\(")
_SHELL = re.compile(r"\A[=<>;&]|;\s*[A-Za-z]{2}|[=<>;&]\Z")      # "echo $$ > run.pid; kill $$"
_TWO = ("block", "bracket", "paren")             # their opening delimiter is two characters long


def _alone(text: str, m: re.Match) -> bool:
    """Nothing but citations is on the match's lines."""
    around = text[text.rfind("\n", 0, m.start()) + 1:m.start()] + text[m.end():].partition("\n")[0]
    return not re.search(r"\w", re.sub(r"\[\d{1,3}\]", "", around))


def _is_formula(tex: str, kind: str) -> bool:
    """Is what stands between two delimiters LaTeX, and not money, a shell variable or
    escaped markdown?"""
    if not tex or re.search(r"`|\*\*\w", _WORDED.sub(" ", tex)):         # "$7, `$x$`" and "$_59_**BTC**$" are amounts
        return False
    latex, words = _LATEX.search(tex), _WORD.findall(_WORDED.sub(" ", tex))
    if kind == "bare":                                          # "(see \theta below)" is prose around one
        return bool(_KNOWN.search(tex)) and not any(len(w) > 2 for w in words)
    if latex and "\\" not in tex and (_PROSE.search(tex) or _SPOKEN.search(tex)):      # "$user_id or the US$": a name, then words
        return False
    if kind == "env" or (latex and kind != "loose"):
        return True
    if kind == "loose":
        return bool(latex) and not _PROSE.search(_WORDED.sub(" ", tex))
    if kind == "bracket":                                       # "\[42, 42\]" is an escaped bracket,
        return bool(_RELATION.search(tex))                      # and so is "\[n = 50\]" inside a sentence
    if re.search(r"[€£¥₹]", tex) or (words and tex[0].isdigit()):        # "$5 = US$": two amounts
        return False
    if _RELATION.search(tex) and (kind == "block" or not _PROSE.search(tex)):
        return True
    if (letters := re.sub(r"^[A-Za-z]\(([A-Za-z]+)\)$", r"\1", tex)).isalpha():        # "x", "OLS", "O(nkd)"
        return len(letters) <= 5
    return (not words and tex[-1] not in ",.;:/|(-+"
            and not (kind == "paren" and re.fullmatch(r"(?:1[89]|20)\d\d", tex)))        # "et al. \(2018\)"


def mask(md: str) -> tuple[str, list[Formula]]:
    """``md`` with a placeholder (``PLACEHOLDER``) for each formula, and the formulas."""
    if not re.search(r"[\\$]|(?:```|~~~)[ \t]*(?:math|katex|latex|tex)", md, re.I):
        return md, []
    from .graph.assemble import _code_lines         # here: the graph package imports this module
    found: list[Formula] = []

    def put(body: str, display: bool, raw: str) -> str:
        tex, cites = _clean(body)
        if not tex:                                             # a label alone
            return raw
        found.append(Formula(tex, display, raw, cites))
        return f"{_DISPLAY if display else _INLINE}{len(found) - 1}{_END}"

    def prose(text: str) -> str:
        out, last, pos, opened = [], 0, 0, -1                   # opened: the last delimiter that closes nowhere
        while m := _SCAN.search(text, pos):
            kind, start = m.lastgroup, m.start()
            if kind == "keep":
                pos = m.end()
                continue
            tex = m[kind].strip()
            if not _is_formula(tex, kind) or (
                    (kind == "bracket" or kind == "block" and _SHELL.search(tex)) and not _LATEX.search(tex)
                    and not _alone(text, m)) or (
                    kind == "bare" and last <= opened > start - _LONGEST and not re.search(_GAP, text[opened:start])):
                if _OPENS.match(text, start):
                    opened = start
                pos = m.end() if kind == "bare" and not _KNOWN.search(m[0]) else start + (2 if kind in _TWO else 1)
                continue
            out += [text[last:start], put(m[kind], kind in ("env", "block", "bracket"), m[0])]
            last = pos = m.end()
        return "".join(out) + text[last:]

    lines = md.splitlines(keepends=True)
    code = _code_lines(lines)
    out: list[str] = []
    k = 0
    while k < len(lines):
        end = k + 1
        if not code[k]:
            while end < len(lines) and not code[end]:
                end += 1
            out.append(prose("".join(lines[k:end])))
        else:
            if fence := re.match(r" {0,3}(`{3,}|~{3,})", lines[k]):
                close = re.compile(rf" {{0,3}}{fence[1][0]}{{{len(fence[1])},}}\s*")
                while end < len(lines) and code[end] and not close.fullmatch(lines[end]):
                    end += 1
                end = min(end + 1, len(lines))
            block = "".join(lines[k:end])
            body = _fenced(lines[k:end])
            newline = "\n" if block.endswith("\n") else ""
            out.append(block if body is None else put(body, True, block.removesuffix("\n")) + newline)
        k = end
    return "".join(out), found


def _fenced(lines: list[str]) -> str | None:
    """The formula a fenced block displays: any in a ``math`` fence; in a ``latex`` one
    only when the block is that and no document source."""
    info = _FENCE_INFO.fullmatch(lines[0].rstrip("\r\n"))
    body = "".join(lines[1:-1]).strip()
    if not info or not 0 < len(body) <= _LONGEST:
        return None
    whole = _SCAN.match(body)
    if whole and whole.end() == len(body) and (inner := whole["block"] or whole["bracket"] or whole["env"]):
        return inner
    if info[2].lower() in ("math", "katex"):
        return body
    formula = (("\n" not in body or r"\\" in body) and _LATEX.search(body) and not re.search(rf"\$|{_GAP}", body)
               and not _DOCUMENT.search(body) and not _PROSE.search(_WORDED.sub(" ", body)))
    return body if formula else None


def unmask(text: str, found: list[Formula], write: Callable[[Formula], str] = lambda f: f.raw) -> str:
    """``mask``'s text with every formula back: as it was written, or as ``write`` gives it."""
    return PLACEHOLDER.sub(lambda m: write(found[int(m[1])]) if int(m[1]) < len(found) else m[0], text)


# --- writing --------------------------------------------------------------------------------------------------------

_ENV_NAMES = {"equation": "", "displaymath": "", "align": "aligned", "flalign": "aligned", "eqnarray": "aligned",
              "split": "aligned", "gather": "gathered", "multline": "gathered"}
_NUMBERED = re.compile(rf"\\(begin|end)\{{({'|'.join(_ENV_NAMES)})\*?\}}")
# shorthands papers define for themselves, and fonts not every renderer has
_SPELLED_OUT = ({n: rf"\mathbb{{{n[0]}}}" for n in "E EE R RR N NN Z ZZ Q QQ C CC PP".split()}
                | {n: rf"\operatorname{{{n}}}" for n in "Var Cov Corr KL tr diag sign softmax".split()}
                | {"mathbbm": r"\mathbb", "mathds": r"\mathbb", "symbf": r"\boldsymbol", "symbfit": r"\boldsymbol",
                   "mbox": r"\text", "textsc": r"\text", "indep": r"\perp"})
_CITES_IN = re.compile(r"(.*?\S)(?:\\[,;: ]|\\q?quad(?![A-Za-z])|~|\s)++((?:\[\d{1,3}\]\s*)+)")


def _spell_out(tex: str) -> str:
    return re.sub(r"\\([A-Za-z]+)", lambda m: _SPELLED_OUT.get(m[1], m[0]), tex)


def _clean(body: str) -> tuple[str, str]:
    """A formula's LaTeX on one line, as every renderer takes it, and the citations at its end."""
    tex = re.sub(r"\n[ \t]*(?:>[ \t]?)+", "\n", body)               # a block quote's line prefix
    tex = re.sub(r"(?<=\d)%", r"\\%", tex)                          # "50%" is a percentage,
    tex = re.sub(r"(?<!\\)%[^\n]*\n", "\n", tex)                    # any other "%" opens a TeX comment
    tex = re.sub(r"(?<!\\)%", r"\\%", tex).strip()
    if re.search(r"\\\\begin\{", tex):                              # every backslash escaped once too often
        tex = tex.replace("\\\\", "\\")
    elif r"\begin{" not in tex:                                     # there "\\alpha" is a line break and a word
        tex = re.sub(r"(?<!\\)\\\\(?=[A-Za-z]{2}|\|)", r"\\", tex)
    tex = re.sub(r"(?<!\\)\\([\[\]])", r"\1", tex)                  # brackets escaped as in prose
    tex = re.sub(r"\\label\{[^{}]*\}|\\(?:nonumber|notag)(?![A-Za-z])", "", tex)
    tex = re.sub(r"\\(?:text)?color(?:\[\w+\])?\s*\{[^{}]*\}", "", tex)   # a page's black is no ink for a dark screen
    tex = _spell_out(tex)
    tex = _NUMBERED.sub(lambda m: f"\\{m[1]}{{{name}}}" if (name := _ENV_NAMES[m[2]]) else "", tex)
    tex = re.sub(r"^\\displaystyle(?![A-Za-z])\s*", "", " ".join(tex.split())).rstrip("\\ ")     # "\$" would escape
    cites = ""
    if tex.endswith("]") and (m := _CITES_IN.fullmatch(tex)):
        tex, cites = m[1], "".join(m[2].split())
    return re.sub(r"(?<!\\)\[\s*(\d{1,3})(?=\s*(?:[\],;]|[–—-]\s*\d))", r"[{\1}", tex), cites      # else a citation


def in_cell(tex: str) -> str:
    """``tex`` for a table cell, which a "|" would end."""
    return re.sub(r"\|", r"\\vert ", re.sub(r"\\\|", r"\\Vert ", tex)).strip()


_CITES = r"(?:\[\d{1,3}\][ \t]*+)+"
_ALONE = re.compile(rf"^([ \t]*){_INLINE}([0-9]{{1,6}}){_END}[ \t]*+({_CITES})?[.,;:]?[ \t]*$", re.M)
_BLOCK = re.compile(rf"(?<![ \t])[ \t]*+({_DISPLAY}[0-9]{{1,6}}{_END}(?:[.,;:]?[ \t]*{_CITES})?)(?:[.,;:]+(?=\s|$))?[ \t]*")
_SUBSTANTIAL = re.compile(r"[=<>≤≥≈]|\\(?:d?frac|sum|prod|int|min|max|leq?|geq?|approx|sim|begin)(?![A-Za-z])|.{40}")
_HOLDS_LINE = re.compile(r"(?:\s|>|(?:[-*+•]|\d{1,9}[.)])\s)+")      # indented, a quote or a list item


def autoformat(md: str) -> str:
    """``md`` with every formula in the canonical form (see the module doc); ``md`` itself without one."""
    for _ in range(4):                          # a formula set apart can leave the next one alone on its line
        before, md = md, _written(md)
        if md == before:
            break
    return md


def _apart(masked: str, found: list[Formula]) -> str:
    """``mask``'s text with each formula that is alone on its line a displayed one."""
    return _ALONE.sub(lambda m: f"{m[1]}{_DISPLAY}{m[2]}{_END} {m[3] or ''}".rstrip()
                      if any(_SUBSTANTIAL.search(f.tex) for f in found[int(m[2]):int(m[2]) + 1]) else m[0], masked)


def _written(md: str) -> str:
    """One pass of ``autoformat``."""
    masked, found = mask(md)
    if not found:
        return md

    def write(line: str, row: bool = False) -> str:
        def one(m: re.Match) -> str:
            if int(m[1]) >= len(found):                             # the text's own private-use characters
                return m[0]
            tex, display = found[int(m[1])].tex, m[0][0] == _DISPLAY
            if row:
                tex = in_cell(tex)
            if not display:
                tex = re.sub(r"\s*\\tag\*?\{[^{}]*\}", "", tex)      # only a displayed formula takes a number
            mark, before, after = "$" * (1 + display), line[:m.start()][-1:], line[m.end():m.end() + 1]
            return (" " * (before in ("$", "\\")) + mark + tex + mark      # next to these, its "$" would mean something else
                    + " " * (after.isdigit() or after in ("$", _INLINE, _DISPLAY)))
        return PLACEHOLDER.sub(one, line)

    cited = [f" {f.cites}" if f.cites else "" for f in found]
    masked = PLACEHOLDER.sub(lambda m: m[0] + "".join(cited[int(m[1]):int(m[1]) + 1]), masked)
    masked = _apart(masked, found)
    masked = re.sub(rf"({_DISPLAY}\d+{_END})[.,;:]?[ \t]*\n[ \t]*(?=\[\d{{1,3}}\])", r"\1 ", masked)
    out: list[str] = []
    apart = False                                                   # below a displayed formula: a blank line
    for line in masked.split("\n"):
        if apart and line.strip():
            out.append("")
        apart = False
        row = line.lstrip().startswith("|")
        held = _HOLDS_LINE.match(line)
        rest = _BLOCK.sub("", line[held.end() if held else 0:])
        if row or re.match(r" {0,3}#{1,6}\s", line) or (rest.strip() and not re.search(r"\w", rest)):
            line = line.replace(_DISPLAY, _INLINE)                  # a cell, a heading, "**$$x$$**": inside its line
        if held or not _BLOCK.search(line):
            out.append(write(line, row))
            continue
        for k, piece in enumerate(_BLOCK.split(line)):              # text, formula, text, …
            if not piece.strip():
                continue
            if k and out and out[-1].strip():
                out.append("")
            apart = bool(k % 2)
            if apart:                                               # the formula, its citations, no punctuation
                formula, _, cites = piece.partition(_END)
                piece = f"{formula}{_END} {cites.strip('.,;: ')}"
            out.append(write(piece.rstrip()))
    return "\n".join(out)


_COUNTED = 60           # characters of a formula that count in ``clip``: its source is far longer than what it prints


def clip(text: str, limit: int) -> str:
    """``text`` cut between words to about ``limit`` characters, never inside a formula: of
    one, only the first ``_COUNTED`` count, and one that opens the text always stays."""
    if len(text) <= limit:
        return text
    masked, found = mask(text)
    out, used = "", 0
    for word in re.findall(r"(?<!\s)\s*+\S+", masked):
        piece = unmask(word, found)
        used += len(unmask(word, found, lambda f: f.raw[:_COUNTED]))
        if used > limit:
            return out or (piece if PLACEHOLDER.search(word) else piece[:limit])
        out += piece
    return out


def displayed(md: str) -> list[tuple[str, str]]:
    """Each displayed formula of ``md`` (one alone on its line is one too) as ``md`` writes it, and an
    excerpt: the formula on one line, between the few words before and after it that say what it is."""
    masked, found = mask(md)
    pieces = re.split(f"{_DISPLAY}([0-9]{{1,6}}){_END}", _apart(masked, found))      # text, index, text, …, text
    out = []
    for k in range(1, len(pieces), 2):
        if int(pieces[k]) < len(found):                             # else the text's own private-use characters
            raw = found[int(pieces[k])].raw
            words = [*pieces[k - 1].split()[-20:], *raw.split(), *pieces[k + 1].split()[:12]]
            out.append((raw, unmask(" ".join(words), found)))
    return out


# --- one spelling, for quote verification -----------------------------------------------------------------------------

_MARKS = {"\u0302": "hat", "\u0303": "tilde", "\u0304": "bar", "\u0305": "bar", "\u0307": "dot"}      # θ̂ θ̃ θ̄ θ̅ θ̇
_SIGNS = {"√": "sqrt", "∞": "infty", "∑": "sum", "∏": "prod", "∫": "int", "∂": "partial", "∇": "nabla",
          "∈": "in"}
_ALIASES = {"varepsilon": "epsilon", "varphi": "phi", "vartheta": "theta", "varrho": "rho", "varsigma": "sigma",
            "ell": "l", "widehat": "hat", "widetilde": "tilde", "overline": "bar", "leq": "≤", "le": "≤",
            "leqslant": "≤", "geq": "≥", "ge": "≥", "geqslant": "≥", "neq": "≠", "ne": "≠", "pm": "±"}
# commands that only lay a formula out, or whose sign (/ · × → ∈ ≈ …) is no token of a quote either
_LAYOUT = re.compile(r"(?:left|right|middle|[bB]igg?[lrm]?|(?:display|text|script)style|math[a-z]+|boldsymbol|bm|text[a-z]*"
                     r"|operatorname|[dt]?frac|cdot|times|q?quad|mid|[lr]?[vV]ert|(?:long)?rightarrow|to|sim|approx"
                     r"|[lc]?dots|(?:no)?limits)")
_SCRIPTS = re.compile("[\u00b2\u00b3\u00b9\u2070-\u209c\u1d2c-\u1d6a]+")                                # x² θ₀ n⁻¹ Aᵀ xᵢ
_LETTERS = re.compile("[√∞∑∏∫∂∇∈\u00b5\u0370-\u03ff\u2100-\u214f\U0001d400-\U0001d7ff]")                # signs, Greek, 𝔼


_BRACED = re.compile(rf"\\(?:under|over)brace\s*+({_BRACES})(?:\s*+[_^]\s*+(?:\\[A-Za-z]++\s*+)?(?:{_BRACES}|\w))?")


def unlabelled(text: str) -> str:
    """``text`` without the braces under and over its formulas and their labels."""
    return _BRACED.sub(r"\1", text)


def _spelled(m: re.Match) -> str:
    c = unicodedata.normalize("NFKC", m[0])
    if c in _SIGNS:
        return f" {_SIGNS[c]} "
    if len(c) > 1 or not c.isalnum():                       # "™" is "TM" there
        return m[0]
    name = unicodedata.name(c, "").split()
    return f" {name[3].lower().replace('lamda', 'lambda') if name[0] == 'GREEK' and len(name) > 3 else c} "


def fold(text: str) -> str:
    """``text`` with its formulas in one spelling, whether typed in LaTeX or in Unicode:
    letters and signs by their LaTeX names, layout commands and equation numbers out."""
    text = re.sub(r"\\(?:tag\*?|label|begin|end)\{[^{}]*\}", " ", _spell_out(text))
    text = re.sub(r"\\([A-Za-z]+)", lambda m: " " if _LAYOUT.fullmatch(m[1]) else f" {_ALIASES.get(m[1], m[1])} ", text)
    text = re.sub(rf"(\w)([{''.join(_MARKS)}])", lambda m: f" {_MARKS[m[2]]} {m[1]}", text)
    text = _SCRIPTS.sub(lambda m: f" {unicodedata.normalize('NFKC', m[0])} ", text)
    return _LETTERS.sub(_spelled, text)


__all__ = ["Formula", "PLACEHOLDER", "autoformat", "clip", "displayed", "fold", "in_cell", "mask", "unlabelled", "unmask"]
