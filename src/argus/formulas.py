r"""LaTeX formulas in markdown: found, written one way, and masked for whoever reads the rest.

One form everywhere, the one Obsidian and pandoc read: ``$x$`` inside a line, and a
displayed formula ``$$x$$`` on a line of its own with its citations after it.
``autoformat`` rewrites every other spelling a model or a page uses to it — ``\(x\)``,
``\[x\]``, ``$ x $``, ``$$`` over several lines, a ``math`` fence, a bare ``align``
environment, a formula with no delimiter at all, one typed in plain characters
(``p_θ(x|z)``) — and repairs what one renderer or another refuses. A second pass changes
nothing, and text without a formula comes back as it is: code, links, URLs and amounts of
money hold none. ``mask`` swaps each LaTeX formula for a placeholder, so markdown, sentence
and citation code never reads LaTeX, and ``unmask`` puts them back. ``clip`` shortens a text
without cutting into a formula, ``displayed`` lists a text's displayed formulas. ``fold``
spells a formula typed in Unicode (``θ̂₀``) as LaTeX does, for quote verification.

Pure functions, no I/O, and nothing of the graph package at import (it imports this module).
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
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
          rf"|(?<=[\w}}])\[(?!\d{{1,3}}\])[^\[\]\n$]*\])(?:[_^](?:{_BRACES}|\\[A-Za-z]+|[A-Za-z0-9*+-]))*")
_BARE = (rf"(?<![\w\\:/.])(?![aAI]\s){_PIECE}(?:(?:[ ]?{_INFIX}[ ]?|[ ](?![aAI]\b|\d|[(\[]))?{_PIECE}){{0,100}}")
_ENVS = (r"equation|displaymath|align|flalign|alignat|eqnarray|gather|multline|split|aligned|alignedat|gathered|cases"
         r"|array|[pbBvV]?matrix|smallmatrix")
_LONGEST = 4000         # characters: no formula is longer, and a delimiter that nothing closes costs no more than that
_GAP = r"\n[ \t\r>]*\n"                                         # a blank line, in a block quote too
_ENDS_LINE = _GAP + r"|\n[ \t]*(?:[-*+]|\d{1,3}[.)])[ \t]"      # or a list item: a formula in a line ends there


# words with formulas of their own in a formula: "\text{if $x > 0$}"
_WORDS = (r"\\(?:text[a-z]*|[mhf]box|(?:rotate|scale|resize|raise|reflect|f?color)box)(?:\[[^\[\]$\n]*\]|\{[^{}$\n]*\})*+"
          r"\{(?:[^{}$\\\n]|\\.){0,200}+(?:\$(?:[^$\\\n]|\\.){1,200}+\$(?:[^{}$\\\n]|\\.){0,200}+){1,9}+\}")


def _body(never: str = _GAP) -> str:
    """What stands between two delimiters: no "$" but in ``_WORDS``, no blank line and nothing of ``never`` in it."""
    return rf"(?:(?!{never})(?>{_WORDS}|[^$\\]|\\.)){{1,{_LONGEST}}}?"


_END_PAD = r"(?<![^\\]\s)\s*+"                                  # any space before a closing delimiter ("\ " is LaTeX's)
_OPEN = r"\$(?!(?<=[\w)\]]\$)\w*[A-Za-z]{2})"                   # a "$" that opens; "fit$coef" is R
# one that closes; right before a letter or a bracket, after a space or a sign, it opens the next name: "$BRK_B, $SPY", "$A_DIR/$B"
_CLOSE = r"\$(?![\d${]|(?:(?<=[\s.,;:/=<>&(\[]\$)|(?<=[^^_][+-]\$))[A-Za-z_\\(])"
_CODE = rf"(?<!`)(?P<tick>`+)(?!`)(?:(?!{_GAP}).)+?(?<!`)(?P=tick)(?!`)"           # a code span
_SCAN = re.compile(rf"""
    (?P<keep>\\\$ | {_CODE} | \]\([^)\n]{{0,2000}}+\) | https?://\S+)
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
    if kind == "tight" and tex.isascii() and tex.isalpha():     # "$targetPartition$", a name of the formula above it
        return True
    if (letters := re.sub(r"^[A-Za-z]\(([A-Za-z]+)\)$", r"\1", tex)).isalpha():        # "x", "OLS", "O(nkd)"
        return len(letters) <= 5
    if kind != "paren" and re.fullmatch(r"[A-Za-z(]\S*[-+*/|]\S*", tex) and not _PROSE.search(tex):
        words = [w for w in words if len(w) > 3]                # "YZ/e(X)", "TP/(TP+FP)": a product, a short name
    whole = tex[-1] not in ",.;:/|(-+" or re.fullmatch(r"(?=.*[A-Za-z])\|(?:[^|]*\|[^|]*\|)*[^|]*\|", tex)      # "|V|"; "5|" is a table's
    return (not words and bool(whole)
            and not (kind == "paren" and re.fullmatch(r"(?:1[89]|20)\d\d", tex)))        # "et al. \(2018\)"


def mask(md: str) -> tuple[str, list[Formula]]:
    """``md`` with a placeholder (``PLACEHOLDER``) for each formula, and the formulas."""
    if PLACEHOLDER.search(md):                      # private-use characters of its own that look like one: out
        md = re.sub(f"[{_INLINE}{_DISPLAY}{_END}]", "", md)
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
                    kind == "tight" and len(tex) > 5 and tex.isalpha() and re.match(r"\w", text[m.end():m.end() + 1])) or (  # "$PREFIX$SUFFIX"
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
            body = None
            if fence := re.match(r" {0,3}(`{3,}|~{3,})", lines[k]):
                close = re.compile(rf" {{0,3}}{fence[1][0]}{{{len(fence[1])},}}\s*")
                while end < len(lines) and code[end] and not close.fullmatch(lines[end]):
                    end += 1
                if end < len(lines):                            # else nothing closes it: no formula
                    end += 1
                    body = _fenced(lines[k:end])
            block = "".join(lines[k:end])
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


# --- typed in plain characters: "p_θ(x|z)", "z = μ + σ⊙ε" -----------------------------------------------------------

SIGNS = {c: t + " " * t[-1].isalpha() for c, t in zip(           # in LaTeX; a command ends before the next letter
    "−’′·⋅×÷±≤≥≪≫≠≈∼~∝≡∈∉∞∂∇∑∏∫→←↦⊙⊗⊕∘‖∥∣…⋯µϕϵ∆ℓ", (
        r"- ' ' \cdot \cdot \times \div \pm \leq \geq \ll \gg \neq \approx \sim \sim \propto \equiv \in \notin \infty \partial \nabla "
        r"\sum \prod \int \to \leftarrow \mapsto \odot \otimes \oplus \circ \| \| | \ldots \cdots \mu \phi \epsilon \Delta \ell"
    ).split(), strict=True)}
SIGNS |= {unicodedata.lookup(f"GREEK {'SMALL' if n.islower() else 'CAPITAL'} LETTER {n.upper().replace('BDA', 'DA')}"):
          f"\\{n} " for n in _GREEK.split() if not n.startswith("var")}
_GL = "".join(c for c in SIGNS if c.isalpha()) + "∆"
_FONTS = "\u2102\u210b-\u210e\u2110-\u2112\u2115\u2119-\u211d\u2124\u2130-\u2133\U0001d400-\U0001d7ff"   # ℝ ℒ 𝔼 𝐱
_ACCENTED = "âĉêĝĥîĵôŝûŵŷẑãẽĩñõũỹāēīōūȳẋẏ"
_ACCENTED += _ACCENTED.upper() + "\u1fb1"                        # ᾱ
_UP, _DOWN = "²³¹⁰ⁱ⁴-ⁿᴬ-ᵡʰ-ʸˡ-ˣᶜᶠᶻᶿ", "₀-₎ₐ-ₜᵢ-ᵪⱼ"
_PARENS = r"\((?:[^()\n]++|\([^()\n]*+\))++\)"
# what a "*" multiplies: a symbol, a norm, a bracket with an operator in it. Else it is an index: "θ*", "V*(s)", "p(x*|z)"
_FACTOR = (r"(?:[\w√∑∏∫∂∇]|[|‖∥]{1,2}(?=[\w(√∂∇−-])(?:[^|‖∥()\n]++|\([^()\n]*+\))++[|‖∥]"
           r"|\((?:[^-−+*/∂∇√(){}\n]++|\{[^{}\n]*+\}|\([^()\n]*+\))*+[-−+*/∂∇√])")
# an index without braces that goes on in other letters ("x_iβ", "w^Tx", "x^2dx") ends nobody knows where, but for "E_qφ"
_SUB = rf"(?:\\?_(?:{_BRACES}|(?!\d+[A-Za-z{_GL}]|(?<![E𝔼]_)[A-Za-z]+[{_GL}])[A-Za-z0-9{_GL}]+)|[{_DOWN}]+)"
_SUP = (rf"(?:\^(?:{_BRACES}|{_PARENS}|[-−+]?(?!\d+[A-Za-z{_GL}]|T[A-Za-z{_GL}])[A-Za-z0-9{_GL}∞]+|\*)|[{_UP}]+"
        rf"|\*(?!\*|{_FACTOR}))")
_PRIME = rf"(?:['’′](?![^\W_])|(?<![^_^][cdjlmnstuCDJLMNSTU])['’′](?=[{_GL}]))?"     # "X'β"; not the one of "θ's", "l'α"
_INDEXED = rf"{_PRIME}(?:{_SUB}{_SUP}?|{_SUP}{_SUB}?)?{_PRIME}"
_LETTER = rf"(?:(?<![A-Za-z])(?![Aa] [^\W\d_])[A-Za-z](?![A-Za-z])|[{_GL}{_FONTS}{_ACCENTED}])[\u0302-\u0304\u0307]?"
_GREEK_WORD = rf"(?:{_GREEK.replace(' xi ', ' ').replace(' ', '|')})(?![A-Za-z])"       # "xi" is x_i that lost its index
_NAME = rf"(?:(?:KL|ELBO|MSE|Var|Cov|Corr)(?![A-Za-z])|{_GREEK_WORD})"
_CALLED = r"[A-Za-z]{2,12}(?=\()"
_LETTERS = r"[a-z][A-Z](?=[_₀-₉])|[A-Z]{2}(?=\^T|ᵀ)|[A-Z]{2,4}(?=_[a-z])|d[b-df-hj-np-tv-z](?![A-Za-z])"         # xW₁, QKᵀ, SS_res, dx
_NUMBER = (r"(?:(?:(?<![(\[,])[1-9]\d{0,2}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|(?<![\w)\]}])\.\d+)(?:[eE][-−+]?\d+(?![A-Za-z]))?%?"
           r"|[¼½¾⅓⅔]|∞")
_SUM = (rf"[ΣΠ](?=_\{{[^{{}}]*[=∈]|(?:{_SUB}{_SUP}?)? ?(?:[^\W_{_UP}{_DOWN}]|[√∑∏])|{_SUB}{_SUP}? ?[(\[]"      # no matrix
        r"| ?\([^()|;,]{0,200} [-−+] )")
_FUNCTION = rf"(?:(?:arg ?(?:max|min)|log|ln|exp|max|min|sup|inf|lim|det|Pr|sin|cos|tanh?)(?![A-Za-z])|[∑∏∫∇∂]|√(?! [\dA-Z])|{_SUM})"
_FUNCTIONS = re.compile(rf"(?:{_FUNCTION}{_INDEXED} ?){{0,5}}+")
_OPERANDS = [re.compile(rf"(?:{_NAME}|{_CALLED}|{_LETTER}|{_LETTERS}|{_NUMBER}{more}){_INDEXED}")
             for more in ("", r"|…|\.{3}|·")]                   # inside brackets also "f(·)" and "(x_1, …, x_n)"
_APART = [re.compile(                                           # what stands between two operands
    rf" ?(?:<=|>=|<<|>>|:=|<(?!/?[A-Za-z][^<>\n]{{0,200}}>)|[+=>≤≥≪≫≠≈∼∝≡∈∉⊙⊗⊕∘·⋅×÷±/→←↦−]|~(?!~)|{more}) ?[-−]?(?=\S)"
    rf"| (?={_FUNCTION}|{_NAME}[_^(\[{_UP}]|d[b-df-hj-np-tv-z](?![A-Za-z]))"
    rf"|(?<!\d) (?={_LETTER}[_^{_UP}{_DOWN}]|[{_GL}](?![\w-]))|(?=[^\d\s(\[])")
    for more in (rf"(?<= )[-*](?= )|(?<! )\*(?={_FACTOR})|-(?=[\d(])|(?<=[\w)\]])\|(?=[\w(])", "[-*]")]
_APART.append(re.compile(rf"{_APART[1].pattern}| (?=[^\s)])"))   # in a cost's brackets a blank too: "O(n^2 d)"
_COST = re.compile(r"(?<![^\W\d_])[OΘΩ]\Z")
_OPENS_GROUP = re.compile(r"(\(|\[(?!\d{1,3}[\],;–-])|(?:(?<=∈)|(?<=∈ ))\[|‖|∥|\|\|?) ?")                       # no citation
_LISTED = re.compile(r" ?(?:(?:\\?\|){1,2}|[,;:‖∥]) ?")         # between a group's entries: "(z|x; θ)"
_INDEX = re.compile(_INDEXED)


def _typed_end(text: str, pos: int, depth: int = 0, bars: str = "") -> int:
    """Where the formula typed in plain characters at ``pos`` ends; ``pos`` itself where there is none.
    ``bars`` are open there: the next one of the kind closes its group; an "O" is a cost's bracket."""
    start = end = pos
    pos += text.startswith(("-", "−"), pos)
    while end - start < 400 and (after := _operand_end(text, pos, depth, bars)) > pos:
        end = after
        if not (apart := _APART[2 if "O" in bars else depth > 0].match(text, end)):
            break
        pos = apart.end()
    return end


def _operand_end(text: str, pos: int, depth: int, bars: str) -> int:
    for at in dict.fromkeys((_FUNCTIONS.match(text, pos).end(), pos)):                  # "Σ_k (the covariance …)": no sum
        operand = _OPERANDS[depth > 0].match(text, at)
        after = operand.end() if operand else _group_end(text, at, depth, bars)
        if after > at:
            break
    else:
        return pos
    while after > at:                                           # f(x), E_q[log p(x)]
        at, after = after, _group_end(text, after, depth, bars) if text.startswith(("(", "["), after) else after
    return pos if text.startswith("(", at) else at              # "N(the prior)"


def _group_end(text: str, pos: int, depth: int, bars: str = "") -> int:
    m = _OPENS_GROUP.match(text, pos)
    if not m or depth > 3 or m[1][0] in bars:
        return pos
    close, at, bars = {"(": ")", "[": "]"}.get(m[1], m[1]), m.end(), bars + m[1][0].strip("([")
    bars += "O" * bool(_COST.search(text, max(0, pos - 2), pos))
    while (after := _typed_end(text, at, depth + 1, bars)) > at:
        if text.startswith((close, f" {close}"), after):
            return _INDEX.match(text, text.index(close, after) + len(close)).end()
        if not (m := _LISTED.match(text, after)):
            break
        at = m.end()
    return pos


# what only a formula has: a Greek index, a condition ("p(x|z)"), N(0, 1), a sum — or a relation between symbols
_SURE = re.compile(rf"[_^](?:\{{[^{{}}]*)?[{_GL}{_FONTS}]|_{_GREEK_WORD}|[NU]\( ?(?:0|[{_GL}]|mu(?!\w)) ?[^,()]?,"
                   rf"|(?:{_LETTER}|{_NAME}){_INDEXED}[(\[](?:[^()\[\]]|\([^()]*\))*[|;‖∥]|[∑∏∫√∇∂⊙⊗∝∈∉‖∥{_FONTS}]")
_CODED = re.compile(r"[A-Za-z]{2}_[A-Za-z]{3}\w*[ =][^,;.\n]{0,12}sqrt\(")                       # "max_features=sqrt(p)"
_RELATED = re.compile(r"[=≤≥≪≫≠≈∼~∝≡<>+·⊙×→]| [-−] ")
_SYMBOL = re.compile(rf"[{_GL}{_UP}{_DOWN}∞^]|_\w(?![A-Za-z])")
# what is one in a text that has a formula: an index, a call of one letter; and the Greek letters of its formulas
_LIKELY = re.compile(rf"[{_UP}{_DOWN}^]|_(?:\{{|\w{{1,2}}(?!\w))|(?<![A-Za-z])(?:[A-Z]_\w|[A-Za-z]['’′]?\((?!n\))|[EPV]\[)"
                     rf"|[{_GL}](?:_|['’′]?\()")
_UNIT = re.compile(r"(?:\d[\d.,]*)?(?:m[²³]|[µμ](?:[smglLMAVWFHJNT]|mol|Pa|Hz|Sv)|[kMm]?Ω|H₂O?|[NO]₂|O₃)(?![\w(^])")
_WORDS = re.compile("[α-ωά-ώ]{3}|[\U0001d400-\U0001d7ff]{3}")    # Greek; and letters styled for a post's headline
_NONE = "\ue003"                                                # where no formula is, nor goes on
_STARTS = re.compile(rf"(?P<kept>{_CODE}|(?:\[[^\[\]\n]*+)?\]\([^)\n]{{0,2000}}+\)|https?://\S+|</?[A-Za-z][^<>\n]*+>)"
                     rf"|(?<![^\W\d_]['’])(?<![\w\u0300-\u036f\\./:@#&^)\]}}${_INLINE}{_DISPLAY}{_END}-])"  # Cohen's κ
                     r"(?=[-−]?(?:[^\W_]|[(‖∥∑∏∫√∇∂]|\|\S))", re.S)
_GOES_ON = re.compile(rf"[\w\\^@{{${_INLINE}{_DISPLAY}]|\.\w|,\d")  # "n_gpu_layers", "x_1.py", "θ$_0$", "0,05"
_MARKED = re.compile(r"[^\s*'’]{1,12}[*'’](?= ?[=<>≤≥≠≈∼~∝≡∈∉]|[(\[_^])")                    # "*β* = 0.4", "'β' = 2"
_HEADLINE = re.compile("[\U0001d400-\U0001d433\U0001d5a0-\U0001d6a3]{3}")                       # 𝗛𝗼𝘄 𝘁𝗼
_HINT = re.compile(rf"[{_GL}{_FONTS}{_UP}{_DOWN}∑∏∫√∇∂∝∈⊙⊗‖∥∞]|\|\||[A-Za-z][_^]|(?<![A-Za-z])(?:(?:[A-Za-z]|sqrt)[(\[]|[A-Za-z]\*(?!\*))")


def _typed(masked: str, found: list[Formula]) -> str:
    """``mask``'s text with the formulas typed in plain characters masked too, in LaTeX: those that can be
    nothing else and, in a text that has a formula, its other symbols."""
    if not _HINT.search(masked) or len(re.findall("[α-ωά-ώ]{3}", masked)) > 3:           # or a text in Greek
        return masked
    from .graph.assemble import _code_lines
    lines = masked.splitlines(keepends=True)                    # a "|" between two cells is in no formula
    text = "".join(_NONE * len(line) if code else re.sub(r"(?<!\\)\|", _NONE, line) if line.lstrip().startswith("|")
                   else line for line, code in zip(lines, _code_lines(lines), strict=True))
    typed = {run: tex for run in _runs(text) if _is_formula(tex := _typeset(masked[run[0]:run[1]]), "tight")}
    if not found and not any(sure for *_, sure in typed):
        return masked

    def symbols_in(texs: Iterable[str]) -> set[str]:            # Greek letters, and letters with a star ("b^")
        names = {n.removeprefix("var") for tex in texs for n in re.findall(
            r"(?<=\\)[A-Za-z]+|(?<![A-Za-z\\_])[A-Za-z]\^(?=\{?(?:\*|\\ast|\\star))", tex)}
        return {n for n in names if n[-1] == "^" or n in _GREEK.split()}
    taken = {run for run in typed if run[2] or _LIKELY.search(masked, run[0], run[1])}
    symbols = symbols_in([f.tex for f in found] + [typed[run] for run in taken])
    while more := {run for run in typed.keys() - taken if symbols_in([typed[run]]) & symbols}:
        taken |= more
        symbols |= symbols_in(typed[run] for run in more)
    out, last = [], 0
    for start, end, sure in sorted(taken):
        found.append(Formula(typed[start, end, sure], False, masked[start:end]))
        out += [masked[last:start], f"{_INLINE}{len(found) - 1}{_END}"]
        last = end
    return "".join(out) + masked[last:]


def _runs(text: str) -> list[tuple[int, int, bool]]:
    """What is typed like a formula in ``text``: from, to, and whether it can be nothing else."""
    runs, pos = [], 0
    while m := _STARTS.search(text, pos):
        pos = m.end()
        if m["kept"]:
            continue
        if text[pos - 1:pos] in ("*", "'", "‘") and (marked := _MARKED.match(text, pos)):
            pos = marked.end()
            continue
        end = _typed_end(text, pos)
        if end == pos or text[pos] == "(" and text[end - 1] == ")" and _group_end(text, pos, 0) == end and (
                "," not in text[pos:end] or _RELATED.search(text, pos, end)):           # "(θ = 1)": a remark
            pos += 1
            continue
        if _GOES_ON.match(text, end):
            pos = end
            continue
        mark, line = text[end - 1], text.rfind("\n", 0, pos) + 1                        # *θ*, 'the θ'
        end -= mark in "*'" and bool(re.compile(rf"(?<![\w\\{mark}])\{mark}(?=[^\s{mark}])").search(
            text, max(text.rfind("\n\n", 0, pos), pos - 300), pos + 1))
        run, number = text[pos:end], re.search(r"\d ?$", text[max(0, pos - 2):pos])
        sure = bool(_SURE.search(run) or _RELATED.search(run) and _SYMBOL.search(run)
                    or "sqrt(" in run and not _CODED.search(text, max(line, pos - 40), end))
        unit = _UNIT.match(run)
        if ((sure or not number and not re.match(rf"-[A-Za-z{_GL}]", text[end:end + 2])                                  # β-VAE
             and re.search(rf"[{_GL}]|(?<![A-Za-z])[A-Za-z]\*|{_LIKELY.pattern}", run)) and not _WORDS.search(run)
                and not _HEADLINE.search(text, max(line, pos - 40), end + 40)
                and not (unit and (number or run[0].isdigit() or unit.end() == len(run)))):                              # 5 kΩ
            runs.append((pos, end, sure))
        pos = end
    return runs


_FUNCTION_WORDS = frozenset("log ln exp max min sup inf lim det Pr sin cos tan tanh".split())
_ACCENTS = {"\u0302": "hat", "\u0303": "tilde", "\u0304": "bar", "\u0307": "dot"}


def _font(m: re.Match) -> str:
    name, base = unicodedata.name(m[0], ""), unicodedata.normalize("NFKC", m[0])
    for style, command in (("DOUBLE-STRUCK", "mathbb"), ("SCRIPT", "mathcal"), ("BOLD", "mathbf")):
        if style in name:
            return rf"\{command if base.isascii() else 'boldsymbol'}{{{base}}}"
    return base


def _typeset(run: str) -> str:
    """A formula typed in plain characters, in LaTeX. "\0" ends a command here: a space, before a letter."""
    def plain(m: re.Match) -> str:
        return unicodedata.normalize("NFKC", m[0])

    def index(m: re.Match) -> str:                                                      # x^(i), but e^(-z) is e^{-z}
        return f"{m[1]}{{{m[2] if m[2][1:-1].isalnum() else m[2][1:-1]}}}"
    tex = re.sub(r"\\([_*])", r"\1", run).replace(r"\|\|", "‖").replace("||", "‖")
    tex = tex.replace(r"\|", "‖" if re.search(r"KL|D[_({]", tex) and not re.search("[‖∥]", tex) else "|")    # else an escaped "|"
    tex = tex.replace("<=", "≤").replace(">=", "≥").replace("<<", "≪").replace(">>", "≫").replace("...", "…")
    tex = re.sub(r"(?<![A-Za-z])sqrt(?=\()", "√", tex)
    tex = re.sub(r"(?<![\w(\[,.])[1-9]\d{0,2}(?:,\d{3})+(?!\d)", lambda m: m[0].replace(",", "{,}"), tex)
    tex = re.sub(r"(?<![\w.])(\d+(?:\.\d+)?)[eE]([-−]?)\+?0*(\d+)(?![\w.])", r"\1 × 10^{\2\3}", tex)
    tex = re.sub("[¼½¾⅓⅔]", lambda m: r"\frac{%s}{%s}" % tuple(plain(m).split("\u2044")), tex)
    tex = re.sub(rf"[{_ACCENTED}]", lambda m: unicodedata.normalize("NFD", m[0]), tex)
    tex = re.sub(rf"[{_FONTS}]", _font, tex)
    tex = re.sub(rf"[{_UP}]+", lambda m: f"^{{{plain(m)}}}", tex)
    tex = re.sub(rf"[{_DOWN}]+", lambda m: f"_{{{plain(m)}}}", tex)
    tex = re.sub(rf"([_^])({_PARENS})", index, tex)
    tex = re.sub(rf"([_^])([-−+]?[A-Za-z0-9{_GL}∞]+)", r"\1{\2}", tex)
    tex = re.sub(r"(?<![A-Za-z])((?:max|min|sup|inf)_\{\w)\}['’′]", r"\1'}", tex)
    tex = re.sub(_SUM, lambda m: "∑∏"[m[0] == "Π"], tex)
    tex = re.sub(r"(\^\{[^{}]*)\}['’′]", r"\1'}", tex)
    tex = re.sub(rf"(?<=[^\s^])\*(?!\*|\\|{_FACTOR}|(?<=\d\*)\()", "^{*}", tex)
    tex = re.sub(r"(\w)([\u0302-\u0304\u0307])", lambda m: rf"\{_ACCENTS[m[2]]}{{{m[1]}}}", tex)
    for _ in range(3):                                                                  # a root may stand in a root
        tex = re.sub(r"√ ?(?:\(((?:[^()]|\([^()]*\))*)\)|((?:\\\w+\{\w\}|\d+|\w)(?:[_^]\{[^{}]*\})*))", r"\\sqrt{\1\2}", tex)
    tex = re.sub(rf"(?<![A-Za-z\\]){_GREEK_WORD}", r"\\\g<0>" + "\0", tex)
    tex = re.sub(r"(?<![A-Za-z\\])arg ?(max|min)(?![A-Za-z])", r"\\arg\\\1" + "\0", tex)
    tex = re.sub(r"(?:(?<![A-Za-z\\{])|(?<=\\sqrt\{))(?!d[a-z](?![A-Za-z])|[a-z][A-Z]_|[A-Z]{2}\^)[A-Za-z]{2,}(?![A-Za-z}])",
                 lambda m: f"\\{m[0]}\0" if m[0] in _FUNCTION_WORDS else rf"\operatorname{{{m[0]}}}", tex)
    tex = "".join(c if c == " " else SIGNS.get(c, c).replace(" ", "\0") for c in tex.replace("*}", "\1").replace("*", "⋅"))
    tex = re.sub(r"(?<!\\)%", r"\\%", tex.replace("\1", "*}"))
    tex = re.sub(r"([_^])\{([^\\{}]|\\[A-Za-z]+\0?)\}", r"\1\2" + "\0", tex)
    return re.sub("\0+(?=[A-Za-z])", " ", tex).replace("\0", "")


# --- writing --------------------------------------------------------------------------------------------------------

_ENV_NAMES = {"equation": "", "displaymath": "", "align": "aligned", "flalign": "aligned", "eqnarray": "aligned",
              "split": "aligned", "gather": "gathered", "multline": "gathered"}
_NUMBERED = re.compile(rf"\\(begin|end)\{{({'|'.join(_ENV_NAMES)})\*?\}}")
# shorthands papers define for themselves, and fonts not every renderer has
_SPELLED_OUT = ({n: rf"\mathbb{{{n[0]}}}" for n in "E EE R RR N NN Z ZZ Q QQ C CC PP".split()}
                | {n: rf"\operatorname{{{n}}}" for n in "Var Cov Corr KL tr diag sign softmax".split()}
                | {"mathbbm": r"\mathbb", "mathbbmss": r"\mathbb", "mathds": r"\mathbb", "symbf": r"\boldsymbol", "symbfit": r"\boldsymbol",
                   "mbox": r"\text", "textsc": r"\text", "indep": r"\perp", "upmodels": r"\perp", "mathbfcal": r"\mathcal",
                   "euscr": r"\mathcal", "nicefrac": r"\frac", "dd": r"\mathrm{d}", "rightsquarrow": r"\leadsto",
                   "operatornamewithlimits": r"\operatorname*"})
_LETTER_NAME = re.compile(r"\\operatorname(\*?)\s*\{\s*(\\math[a-z]+\s*\{[^{}]*\})\s*\}")       # \operatorname{\mathbb{E}}: "mathbbE" in the PDF
_CITES_IN = re.compile(r"(.*?\S)(?:\\[,;: ]|\\q?quad(?![A-Za-z])|~|\s)++((?:\[\d{1,3}\]\s*)+)")
_COLOUR = r"\s*+(?:\[\w+\]\s*+)?\{[^{}]*\}"                     # after \color: "{red}", "[HTML]{FF0000}"
_COLOURS = [(re.compile(command), left + "\0") for command, left in (                       # and what is left without them
    (rf"\\(?:text)?color{_COLOUR}", ""), (rf"\\colorbox{_COLOUR}", r"\\text"), (rf"\\fcolorbox{_COLOUR}{_COLOUR}", r"\\fbox"),
    (r"\\bbox\s*+\[(?:(?!border)[^\[\]])*+border[^\[\]]*+\]", r"\\boxed"), (r"\\bbox\s*+\[[^\[\]]*+\]", ""),
    (r"(\\enclose\s*+\{[^{}]*+\})\s*+\[[^\[\]]*+\]", r"\1"))]


def _spell_out(tex: str) -> str:
    tex = re.sub(r"\\([A-Za-z]+)", lambda m: _SPELLED_OUT.get(m[1], m[0]), tex)
    tex = re.sub(r"\\overset\s*\{\s*([\^~¯])\s*\}(?=\s*\{)", lambda m: {"^": r"\hat", "~": r"\tilde", "¯": r"\bar"}[m[1]], tex)
    return _LETTER_NAME.sub(lambda m: rf"\mathop{{{m[2]}}}" if m[1] else m[2], tex)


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
    for command, left in _COLOURS:      # a page's black is no ink for a dark screen, and its yellow no ground for a light one
        tex = command.sub(left, tex)
    tex = re.sub(r"(\\[A-Za-z]+)\0+(?=[A-Za-z])", r"\1 ", tex).replace("\0", "")    # "\alpha\color{red}b": not "\alphab"
    tex = re.sub(r"(\\begin\{array\})\s*\[[tbc]?\]", r"\1", _spell_out(tex))
    tex = _NUMBERED.sub(lambda m: f"\\{m[1]}{{{name}}}" if (name := _ENV_NAMES[m[2]]) else "", tex)
    tex = re.sub(r"^\\displaystyle(?![A-Za-z])\s*", "", " ".join(tex.split())).rstrip("\\ ")     # "\$" would escape
    cites = ""
    if tex.endswith("]") and (m := _CITES_IN.fullmatch(tex)):
        tex, cites = m[1], "".join(m[2].split())
    return re.sub(r"(?<!\\)\[\s*(\d{1,3})(?=\s*(?:[\],;]|[–—-]\s*\d))", r"[{\1}", tex), cites      # else a citation


# a value: "\eta = 0.9", "95\%", "p < {.05}", "[0.12, 0.58]"; an index, a power or a bound of 0 or 1 is none
_STATED = re.compile(r"(?:^|[=<>≤≥≈]|\\(?:approx|sim|leq?|geq?)(?![A-Za-z]))[\s{}]*(?:\\(?:math[a-z]+|text[a-z]*|boldsymbol|bm)(?![A-Za-z])[\s{}]*)?"
                     r"[-−+]?(?![01](?!(?:[.,]|\{,\}|\\,)?\d|e[-+]?\d|\s*(?:\\?%|\\(?:times|cdot)\s*10)))(\.?\d+(?:(?:[.,]|\{,\}|\\,)\d+)*)")
_INTERVAL = re.compile(r"\[([^][,]*),([^][,]*)\]")


def stated(tex: str) -> list[str]:
    """The values that a formula states, the ends of an interval too, but none in an index or a power ("i = 2" under a sum)."""
    tex = re.sub(rf"[_^]\s*{_BRACES}", "", tex)
    parts = (tex, *(end for ends in _INTERVAL.findall(tex) for end in ends))
    return [re.sub(r"\{,\}|\\,", ",", value) for part in parts for value in _STATED.findall(part)]


def in_cell(tex: str) -> str:
    """``tex`` for a table cell, which a "|" would end: an array's column line is a dashed one there."""
    tex = re.sub(rf"(\\begin\{{array\}}(?:\[[tcb]\])?)({_BRACES})", lambda m: m[1] + m[2].replace("|", ":"), tex)
    return re.sub(r"\\\\|\\?\|", lambda m: {"|": r"\vert ", r"\|": r"\Vert "}.get(m[0], m[0]), tex).strip()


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


_SIGNED = re.compile(rf"{_INLINE}[0-9]{{1,6}}{_END}(?: ?(?:<<|>>|<=|>=) ?{_INLINE}[0-9]{{1,6}}{_END})+")


def _joined(masked: str, found: list[Formula]) -> str:
    """``mask``'s text with formulas and the signs typed between them ("$a$ << $b$") as one."""
    def one(m: re.Match) -> str:
        signed = re.sub(" ?([<>][<>=]) ?", lambda sign: f" {_typeset(sign[1])} ", m[0])
        tex = unmask(signed, found, lambda f: f.tex)
        if len(tex) > _LONGEST:                                     # no formula then
            return m[0]
        found.append(Formula(tex, False, unmask(m[0], found), "".join(found[int(k)].cites for k in re.findall("[0-9]+", m[0]))))
        return f"{_INLINE}{len(found) - 1}{_END}"
    return _SIGNED.sub(one, masked)


def _written(md: str) -> str:
    """One pass of ``autoformat``."""
    masked, found = mask(md)
    masked = _joined(_typed(masked, found), found)
    if not found:
        return md

    def write(line: str, row: bool = False) -> str:
        def one(m: re.Match) -> str:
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
        raw = found[int(pieces[k])].raw
        words = [*pieces[k - 1].split()[-20:], *raw.split(), *pieces[k + 1].split()[:12]]
        out.append((raw, unmask(" ".join(words), found)))
    return out


# --- one spelling, for quote verification -----------------------------------------------------------------------------

_MARKS = {"\u0302": "hat", "\u0303": "tilde", "\u0304": "bar", "\u0305": "bar", "\u0307": "dot"}      # θ̂ θ̃ θ̄ θ̅ θ̇
_SIGNS = dict(zip("√∞∑∏∫∂∇∈∉∝≡≃≪≫⊂⊆∪∩⊥⊤∆", ("sqrt infty sum prod int partial nabla in notin propto equiv simeq ll gg "
                                            "subset subseteq cup cap perp t delta").split(), strict=True))
_ALIASES = {"varepsilon": "epsilon", "varphi": "phi", "vartheta": "theta", "varrho": "rho", "varsigma": "sigma",
            "ell": "l", "widehat": "hat", "widetilde": "tilde", "overline": "bar", "leq": "≤", "le": "≤",
            "leqslant": "≤", "geq": "≥", "ge": "≥", "geqslant": "≥", "neq": "≠", "ne": "≠", "pm": "±",
            "top": "t", "intercal": "t", "prime": "′"}
# the operators, each as the sign that it prints. A fraction's stands before its numerator, as in LaTeX: "a/b" is "⁄ a b"
_OPERATORS = {name: sign for sign, names in {
    "⁄": "frac cfrac dfrac tfrac", "/": "over", "·": "cdot", "×": "times", "÷": "div", "⋆": "ast star", "∘": "circ",
    "⊙": "odot", "⊗": "otimes", "⊕": "oplus", "|": "mid vert lvert rvert", "‖": "Vert lVert rVert parallel",
    "⟨": "langle", "⟩": "rangle", "⌊": "lfloor", "⌋": "rfloor", "⌈": "lceil", "⌉": "rceil", "∼": "sim", "≈": "approx", "…": "dots ldots cdots",
    "→": "to rightarrow longrightarrow xrightarrow", "←": "leftarrow longleftarrow xleftarrow", "↔": "leftrightarrow longleftrightarrow",
    "⇒": "Rightarrow Longrightarrow implies", "⇐": "Leftarrow Longleftarrow", "⇔": "Leftrightarrow Longleftrightarrow iff", "↦": "mapsto longmapsto",
    "↑": "uparrow", "↓": "downarrow"}.items() for name in names.split()}
OPERATORS = "".join(dict.fromkeys(_OPERATORS.values()))
_TYPED = str.maketrans({"⋅": "·", "∙": "·", "°": "∘", "∥": "‖", "∣": "|", "∗": "⋆", "⋯": "…", "⟶": "→", "⟹": "⇒", "⟺": "⇔", "⟼": "↦"})
_STOPS = r"-−+=<>≤≥≠≈∼,;:|/·×⋅÷\s"
_TERM = rf"(?:[^{_STOPS}(){{}}\[\]]|{_BRACES}|{_GROUP}|\[[^\[\]\n]*\])++(?![ ]?/[⁰¹²³⁴-⁹])"
_SLASH = re.compile(rf"((?<![⁰¹²³⁴-⁹])[⁰¹²³⁴-⁹]++(?=/[⁰¹²³⁴-⁹])|(?<![^{_STOPS}({{\[])(?:{_TERM}[ ]?/[ ]?)*{_TERM})"
                    r"[ ]?(?:/|\\over(?![A-Za-z]))")                      # a numerator typed before its sign: "a/b/c" is (a/b)/c
# commands that only lay a formula out
_LAYOUT = re.compile(r"(?:left|right|middle|[bB]igg?[lrm]?|(?:display|text|script)style|math[a-z]+|boldsymbol|bm|text[a-z]*"
                     r"|rm|bf|it|cal|[hm]box|operatorname|(?:over|under)set|stackrel|boxed|q?quad|[lr]brac[ek]|(?:no)?limits)")
_SCRIPTS = re.compile("[\u00b2\u00b3\u00b9\u2070-\u209c\u1d2c-\u1d6a]+")                                # x² θ₀ n⁻¹ Aᵀ xᵢ
_LETTERS = re.compile(f"[{''.join(_SIGNS)}\u00b5\u0370-\u03ff\u2100-\u214f\U0001d400-\U0001d7ff]")        # signs, Greek, 𝔼


_BRACED = re.compile(rf"\\(?:under|over)brace\s*+({_BRACES})(?:\s*+[_^]\s*+(?:\\[A-Za-z]++\s*+)?(?:{_BRACES}|\w))?")


_NAMED = _ALIASES | _OPERATORS


def unlabelled(text: str) -> str:
    """``text`` without the braces under and over its formulas and their labels."""
    return _BRACED.sub(lambda m: m[1][1:-1], text)


def _spelled(m: re.Match) -> str:
    c = unicodedata.normalize("NFKC", m[0])
    if c in _SIGNS:
        return f" {_SIGNS[c]} "
    if len(c) > 1 or not c.isalnum():                       # "™" is "TM" there
        return m[0]
    name = unicodedata.name(c, "").split()
    return f" {name[3].lower().replace('lamda', 'lambda') if name[0] == 'GREEK' and len(name) > 3 else c} "


def fold(text: str) -> str:
    """``text`` with its formulas in one spelling, whether typed in LaTeX or in Unicode: letters and signs by their
    LaTeX names, operators as the signs they print (``OPERATORS``), layout commands and equation numbers out."""
    text = re.sub(r"\\(?:tag\*?|label|begin|end)\{[^{}]*\}", " ", _spell_out(text))
    for _ in range(3):                                          # "a/b/c": the inner one in the next round
        if text == (text := _SLASH.sub(r" ⁄ \1 ", text)):
            break
    text = re.sub(r"\^\s*(?:\*|\{\s*\*\s*\})", " ⋆ ", text.replace(r"\|", "‖").replace("||", "‖"))
    text = re.sub(r"([.·⋅])(?: ?\1){2}", "…", text)
    text = re.sub(r"(?m)^[^\\$\n]+$", lambda m: re.sub(r"(?<=\s)~(?=\s)", "∼", m[0]), text).translate(_TYPED)      # LaTeX's "~" is a space
    text = re.sub(r"\\([A-Za-z]+)", lambda m: " " if _LAYOUT.fullmatch(m[1]) else f" {_NAMED.get(m[1], m[1])} ", text)
    text = re.sub(rf"(\w)([{''.join(_MARKS)}])", lambda m: f" {_MARKS[m[2]]} {m[1]}", text)
    text = _SCRIPTS.sub(lambda m: f" {unicodedata.normalize('NFKC', m[0])} ", text)
    return _LETTERS.sub(_spelled, text)


# commands that draw the same; what sets only sizes and spaces; the signs that a part of a formula ends at; what stands between two
_ALIKE = {name: sign for sign, names in {
    "|": "mid vert lvert rvert", r"\|": "Vert lVert rVert parallel", r"\leq": "le leqslant", r"\geq": "ge geqslant", r"\neq": "ne",
    r"\to": "rightarrow", r"\frac": "dfrac tfrac", r"\dots": "ldots cdots", r"\top": "intercal", "*": "ast star", "'": "prime"
}.items() for name in names.split()}
_SIZES = re.compile(r"\\(?:left|right)\.|\\(?:left|right|middle|[bB]igg?[lrm]?|(?:display|text|script)style|(?:no)?limits|nonumber)"
                    r"(?![A-Za-z])|\\(?:begin|end|tag\*?|label)\{[^{}]*\}(?:\{[lcr|: ]*\})?|\\\\(?:\[[^\]]*\])?|\\[,;:!> ]|[&~]")
_EDGE = r"(?:[-+=<>≤≥≠,;:.]|\\(?:leq|geq|neq|equiv|approx|sim|simeq|propto|to|in|coloneqq|triangleq|pm)(?![A-Za-z]))"
_JOINT = re.compile(r"\\q?quad(?![A-Za-z])|\\(?:text|mathrm|mbox)\{\s*(?:where|and|with|for|if|when|or|such that)(?![A-Za-z])[^{}]*\}"
                    rf"|\\\\(?:\[[^\]]*\])?(?![\s&]*{_EDGE})")      # a line that begins with a sign goes on with the last one


def _laid_out(tex: str) -> str:
    """The signs of a formula's LaTeX, a space between any two, in one spelling and with all of its layout."""
    tex = _SIZES.sub(" ", _JOINT.sub(",", tex)).replace("...", r"\dots ")
    out = " ".join(_ALIKE.get(sign[1:], sign) for sign in re.findall(r"\\[A-Za-z]+|\\.|\d+|\S", tex))
    for _ in range(4):
        out = re.sub(r"\{ (\S+) \}", r"\1", out)                  # x_{i} is x_i
    return re.sub(r",(?: ,)+", ",", out.replace("^ '", "'")).strip(" .,;")


def stands_in(part: str, tex: str) -> bool:
    """Is ``part`` the formula ``tex``, or a part of it from one relation, sign or comma to the next, laid out alike?"""
    return bool(re.search(rf"(?:^|{_EDGE} ){re.escape(_laid_out(part))}(?: {_EDGE}|$)", _laid_out(tex)))


__all__ = ["Formula", "OPERATORS", "PLACEHOLDER", "SIGNS", "autoformat", "clip", "displayed", "fold", "in_cell", "mask", "stands_in", "stated", "unlabelled", "unmask"]
