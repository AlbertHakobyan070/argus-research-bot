"""argus.formulas: LaTeX in report markdown, found, auto-formatted and masked."""
from __future__ import annotations

import time

import pytest

from argus.formulas import autoformat, clip, displayed, mask, unmask
from argus.graph.research import QuoteIndex, quote_verified


def fmt(md: str) -> str:
    """``autoformat``, checked to be a fixed point: a second pass changes nothing."""
    once = autoformat(md)
    assert autoformat(once) == once
    return once


# --- delimiters -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    (r"the rates \(r_n^m\) and \(r_n^\ell\) hold", r"the rates $r_n^m$ and $r_n^\ell$ hold"),
    (r"over-escaped \\(\\theta_0\\) too", r"over-escaped $\theta_0$ too"),
    (r"with $ \sigma^2 $ known", r"with $\sigma^2$ known"),
    (r"for \(n\)2 cases", "for $n$ 2 cases"),
    (r"so \(a\)\(b\) and US$\(c\)", "so $a$ $b$ and US$ $c$"),
    (r"for \(n\) and \(k-1\) folds", "for $n$ and $k-1$ folds"),
    ("the $n$th of $K=5$ folds, $p(x|z)$, $O(n log n)$ and $x$.", "the $n$th of $K=5$ folds, $p(x|z)$, $O(n log n)$ and $x$."),
])
def test_inline_formulas_become_dollar_formulas(raw, want):
    assert fmt(raw) == want


def test_a_product_of_letters_in_a_call_is_a_formula():
    text = "Time $O(nkd)$ and memory $O(nmr)$, but not $f(parameters)$ or $HOME(abc)$."
    assert [f.tex for f in mask(text)[1]] == ["O(nkd)", "O(nmr)"]


@pytest.mark.parametrize("raw, want", [
    (r"converge faster than \sqrt{n} [9].", r"converge faster than $\sqrt{n}$ [9]."),
    (r"the space \mathbb{R}^{d} is", r"the space $\mathbb{R}^{d}$ is"),
    (r"at a \sqrt{n} rate, and \theta, a parameter", r"at a $\sqrt{n}$ rate, and $\theta$, a parameter"),
    (r"terms (see \theta below) and (or \(\kappa\)-free) ones", r"terms (see $\theta$ below) and (or $\kappa$-free) ones"),
    (r"a prior p_{\theta}(z)=\mathcal{N}(0,I) (the usual one)", r"a prior $p_{\theta}(z)=\mathcal{N}(0,I)$ (the usual one)"),
    (r"D_{KL}(P\|Q)=\int_{\mathcal{X}}p(x)\,\log\left(\frac{p(x)}{q(x)}\right)\,dx",
     r"$$D_{KL}(P\|Q)=\int_{\mathcal{X}}p(x)\,\log\left(\frac{p(x)}{q(x)}\right)\,dx$$"),
])
def test_a_formula_without_delimiters_gets_them(raw, want):
    assert fmt(raw) == want


@pytest.mark.parametrize("raw", [
    "\\[\nE = mc^2\n\\]", "$$\nE = mc^2\n$$", "$$E = mc^2$$", "```math\nE = mc^2\n```", "```latex\n$$E = mc^2$$\n```",
    "```latex\nE = mc^2\n```", "\\begin{equation}\nE = mc^2 \\label{eq:1}\n\\end{equation}",
    "\\begin{equation*}E = mc^2\\end{equation*}", r"\\begin{equation}E = mc^2\\end{equation}"])
def test_every_spelling_of_a_displayed_formula_becomes_one_line(raw):
    assert fmt(raw) == "$$E = mc^2$$"


@pytest.mark.parametrize("raw, want", [
    (r"> \\begin{align}a &= \\alpha\\end{align}", r"> $$\begin{aligned}a &= \alpha\end{aligned}$$"),
    (r"- cut: $\begin{align}a = b\end{align}$$", r"- cut: $ $$\begin{aligned}a = b\end{aligned}$$ $$"),
    (r"- so \[a = \beta\]\(c\) or \\\(d_1\)", r"- so $$a = \beta$$ $c$ or \ $d_1$"),
])
def test_a_formula_inside_its_line_touches_no_other_dollar(raw, want):
    assert fmt(raw) == want


def test_numbered_environments_become_the_ones_every_renderer_draws():
    assert fmt("\\begin{align}\na &= b \\nonumber \\\\\nc &= d\n\\end{align}") == (
        r"$$\begin{aligned} a &= b \\ c &= d \end{aligned}$$")
    assert fmt("$$\\begin{gather*}a\\\\b\\end{gather*}$$") == r"$$\begin{gathered}a\\b\end{gathered}$$"


# --- layout -----------------------------------------------------------------------------------------------------

def test_a_displayed_formula_gets_its_own_line_and_keeps_its_citation():
    raw = (r"A bound separates the noise:" "\n" r"$$a=\frac{b}{c}$$ [29]. The factor $\kappa$ scales it [29].")
    want = (r"A bound separates the noise:" "\n\n" r"$$a=\frac{b}{c}$$ [29]" "\n\n"
            r"The factor $\kappa$ scales it [29].")
    assert fmt(raw) == want
    assert fmt(raw.replace("$$ [29].", "$$\n[29].")) == want


def test_a_formula_alone_on_its_line_is_displayed():
    raw = "Intro [2].\n\n" r"$\min\Big(\rho\hat{A},\mathrm{clip}(\rho)\hat{A}\Big)-\beta D_{\mathrm{KL}}$ [33]." "\n\nNext."
    assert fmt(raw) == ("Intro [2].\n\n" r"$$\min\Big(\rho\hat{A},\mathrm{clip}(\rho)\hat{A}\Big)-\beta D_{\mathrm{KL}}$$ [33]"
                        "\n\nNext.")
    assert fmt("defined as:\n$y = f(x)$ [3].\n- item:\n  $y = g(x)$") == (
        "defined as:\n\n$$y = f(x)$$ [3]\n\n- item:\n  $$y = g(x)$$")
    assert fmt("Symbols:\n\n$x$\n\nend") == "Symbols:\n\n$x$\n\nend"          # one symbol is not an equation


def test_a_citation_written_inside_the_formula_moves_out():
    assert fmt(r"$$E = mc^2 \quad [3][4]$$") == "$$E = mc^2$$ [3][4]"
    assert fmt("so $x = 1 [3]$ holds") == "so $x = 1$ [3] holds"


def test_lists_quotes_tables_and_headings_keep_their_line():
    assert fmt("- The bound: \\[a^2 = b\\] [3]\n- next") == "- The bound: $$a^2 = b$$ [3]\n- next"
    assert fmt("> as \\[a^2 = b\\] says") == "> as $$a^2 = b$$ says"
    assert fmt("## The \\(\\beta\\)-VAE and $$x^2$$") == r"## The $\beta$-VAE and $x^2$"
    assert fmt("- $$x^2 = y$$\n1. $x^2 = y$") == "- $$x^2 = y$$\n1. $x^2 = y$"
    assert fmt("**$$x^2 = y$$**") == "**$x^2 = y$**"
    assert fmt("| a | b |\n|---|---|\n| $p(x|z)$ and $\\|x\\|$ | $$y^2$$ |") == (
        "| a | b |\n|---|---|\n| $p(x\\vert z)$ and $\\Vert x\\Vert$ | $y^2$ |")


def test_a_multi_line_formula_in_a_quote_or_list_loses_the_line_prefix():
    assert fmt("> \\[\n> a^2 = b\n> \\]") == "> $$a^2 = b$$"
    assert fmt("- item\n  $$\n  a^2 = b\n  $$\n- next") == "- item\n  $$a^2 = b$$\n- next"


# --- what is not a formula ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "It costs $5 per month and $10 per year.",
    "Between $4,900–$5,400/oz, up from $0.10 to $0.01, or ($5) of revenue ($).",
    "The \\[$1M context\\](\\[18\\]…) and \\[$18\\] and \\[15\\], values \\[42, 42\\], \\[n = 50\\].",
    "Prices in US$ 10 and AU$ 5 a month, so A$5 = US$ 3.3, US$5 or AU$ 5",
    "costs 5$ and 10$ a month",
    "| Plan | Price |\n|---|---|\n| Pro | $5 | $10 |\n| Max|$5|$10|",
    "Escaped \\$x_1\\$ stays.",
    "Code `$x_1$` and `\\(a\\)` stay.",
    "From $5 to $7, `$x$` in code, \\[a note\\], $9 `x_1 = 2$` too.",
    "```python\nprice = \"$x_1$\"\n```",
    "```latex\n\\documentclass{article}\n\\begin{document}$x$\\end{document}\n```",
    "```markdown\n```math\nx^2\n```",
    "    indented = '$x_1$'",
    "[a link](https://x.org/$a_1$/b) and https://x.org/$a_1$",
    "Path C:\\temp\\new, \\Assets\\Argus\\text\\ and regex \\d+ \\w, \\citep raptor2024, C:\\beta",
    "set $HOME/bin and $PATH first, PATH=$HOME/bin:$PATH",
    "cp $SRC_DIR/a.txt $DST, then export A=$X_1; echo $B",
    "PATH=$HOME_DIR/bin:$PATH, then $BASE_NAME.$EXT and $FOO_BAR-$BAZ",
    "Tickers $BRK_B, $SPY, fields $user_id, $org_id.",
    "Rates $~~_59943_**BCH**04:49~~$~~_210_ of the day",
    "The $user_id or the US$ 5 fee, the $org_id, rates $~~5, the $file_name variable, $(pwd) and $ alone",
    "echo $$ > run.pid; kill $$",
    "fit = Model$new(x_1, y)\nprint(fit$coef)\nprint(fit$std_err)\nsummary(fit)$r_squared",
    "$train_ids\n  - 6\n  - 13\n  - $x",
    "$$ and $$$ mark cheap and dear places",
    "He paid $5 (e.g. \\(see note\\)), Smith et al. \\(2018\\).",
    "Nothing to draw: $$\\label{eq:1}$$ or $$\\nonumber$$",
    "We call $x_i\r\n\r\nand it costs a lot$ here.",
    "",
])
def test_ordinary_text_is_left_alone(text):
    assert fmt(text) == text
    assert mask(text) == (text, [])


@pytest.mark.parametrize("raw, want", [
    (r"with $\theta $ and $ \theta$ known", r"with $\theta$ and $\theta$ known"),
    ("where $ x_1 $ is", "where $x_1$ is"),
    ("so $$ y = a + b $$ holds", "so\n\n$$y = a + b$$\n\nholds"),
    ("$$ accuracy = correct / total $$", "$$accuracy = correct / total$$"),
    ("$$\n\nx = 1\n\n$$", "$$x = 1$$"),
    ("$$x = 1\\ $$", "$$x = 1$$"),
    ("the $MSE_test$ and the $x_i$s", "the $MSE_test$ and the $x_i$s"),
    (r"100$\times$, minADE$_6$, θ$θ_0$, 2$x_i$", r"100$\times$, minADE$_6$, θ$θ_0$, 2$x_i$"),
])
def test_space_inside_the_delimiters_of_a_formula(raw, want):
    assert fmt(raw) == want
    assert mask(raw)[1]


@pytest.mark.parametrize("text", [
    "```math\nx = " + "1" * 60 + " !\n```", "```latex\n" + "\\pi " * 60 + "!\n```",
    "$$" + " " * 20_000 + "x", "\\[" + " " * 20_000 + "x", "$$x" + " " * 20_000 + "y", "$a^2$" + " " * 20_000 + "y $a^2$",
    "\\[" * 10_000, "\\\\(" * 10_000, "\\(\\[" * 5_000, "](" * 10_000, "\\[1\\] " * 3_000, "$ " * 10_000 + "\\alpha",
    "\\alpha + (foo bar) + " * 1_000, "$x_1" + "~" * 20_000 + "$"], ids=lambda text: repr(text[:14]))
def test_no_text_takes_long(text):
    """``re`` holds the interpreter while it looks: a page that made it take minutes would stop the bot."""
    start = time.process_time()
    autoformat(text)
    clip(text + " " * 20_000 + "y", 50)
    assert time.process_time() - start < 3


# --- LaTeX that one renderer or another would refuse ----------------------------------------------------------------

@pytest.mark.parametrize("raw, want", [
    ("$x_1 + 5%$", r"$x_1 + 5\%$"),
    ("$$\na = b % a note\n+ c\n$$", "$$a = b + c$$"),
    (r"so $\\frac{a}{b} + \\alpha$ holds", r"so $\frac{a}{b} + \alpha$ holds"),
    (r"$\mathbb{E}\[Y^2\]$", r"$\mathbb{E}[Y^2]$"),
    (r"so $\displaystyle\sum_i x_i$ holds", r"so $\sum_i x_i$ holds"),
    (r"so $x = 1 \tag{2}$ holds", "so $x = 1$ holds"),
    (r"so ${\color[rgb]{1,0,0}x_1} + \textcolor{red}{y} \color{blue} > 0$", "so ${x_1} + {y} > 0$"),
])
def test_small_repairs(raw, want):
    assert fmt(raw) == want


def test_a_formula_left_alone_by_a_displayed_one_is_displayed_too():
    assert fmt(r"Both hold: \[\alpha = b\], \(c = d\).") == "Both hold:\n\n$$\\alpha = b$$\n\n$$c = d$$"
    assert fmt("$$a = b$$ $c = d$") == "$$a = b$$\n\n$$c = d$$"


def test_a_formula_cut_short_or_ending_in_a_backslash_is_left_closed():
    assert fmt(r"the cosine $c=\cos(\mathbb{E}[\hat{g}],g") == r"the cosine $c=\cos(\mathbb{E}[\hat{g}],g"
    assert fmt(r"a vector $X=(X_{1})\ $ here") == r"a vector $X=(X_{1})$ here"
    assert fmt("| $\\left\\\\|a\\right\\\\|$ |") == r"| $\left\Vert a\right\Vert$ |"


def test_a_line_break_before_a_command_is_no_escaped_command():
    text = r"$$a = b \\\alpha = c$$"
    assert fmt(text) == text


def test_a_line_break_in_a_matrix_is_no_escaped_command():
    tex = r"$$\begin{aligned}a&=1\\alpha&=2\\[2pt]c&=3\end{aligned}$$"
    assert fmt(tex) == tex


@pytest.mark.parametrize("raw, want", [
    (r"$\sqrt[3]{x}$", r"$\sqrt[{3}]{x}$"), ("$x_i[1]$", "$x_i[{1}]$"), ("$c \\in [0,1]$", r"$c \in [{0},1]$"),
    (r"$[1-\epsilon, 1+\epsilon]$", r"$[1-\epsilon, 1+\epsilon]$")])
def test_brackets_in_a_formula_never_look_like_a_citation(raw, want):
    from argus.graph.assemble import CITE_RE, normalize_cite_markers
    out = fmt(raw)
    assert out == want
    assert not CITE_RE.search(out)
    assert normalize_cite_markers(out) == out


# --- mask, clip ---------------------------------------------------------------------------------------------------

def test_displayed_gives_each_formula_as_written_and_the_words_around_it():
    far = " ".join(f"w{i}" for i in range(50))
    md = (f"{far} so that $q(z)$ is\n\n\\[z = \\mu\n + \\sigma\\]\n\nwhere $\\mu$ is the mean. {far}\n\n$a = b + 1$ [3]\n\n"
          "Then `$$x = 1$$` is code, $c = d$ stands in its line and\n\n$k$\n\nis no more than a letter.")
    first, second = displayed(md)
    assert first == ("\\[z = \\mu\n + \\sigma\\]",
                     " ".join(f"w{i}" for i in range(34, 50)) + " so that $q(z)$ is \\[z = \\mu + \\sigma\\] "
                     "where $\\mu$ is the mean. w0 w1 w2 w3 w4 w5 w6")
    assert second[0] == "$a = b + 1$" and second[1].endswith(
        "w49 $a = b + 1$ [3] Then `$$x = 1$$` is code, $c = d$ stands in its line")
    assert displayed("no formula, $5 and $6") == [] and displayed("") == []


def test_mask_and_unmask_round_trip():
    md = "Let \\(x_1\\) be:\n\n$$x_1 = 2$$ [3]\n\n`$no$` costs $5."
    masked, found = mask(md)
    assert [(f.tex, f.display) for f in found] == [("x_1", False), ("x_1 = 2", True)]
    assert "$5" in masked and "x_1" not in masked
    assert unmask(masked, found) == md


def test_a_text_holding_the_placeholder_characters_is_no_crash():
    text = "odd \ue0007\ue001 characters, $x^2$ and \ue002" + "9" * 5000 + "\ue001"
    assert unmask(*mask(text)) == autoformat(text) == clip(text, 9000) == text


@pytest.mark.parametrize("text, limit, want", [
    ("short $x_1$", 50, "short $x_1$"),
    ("the bound $a^2 + b^2 = c^2$ holds", 20, "the bound"),
    ("the bound $a^2 + b^2 = c^2$ holds", 29, "the bound $a^2 + b^2 = c^2$"),
    ("plain words are cut between words", 14, "plain words"),
    ("$a^2 + b^2 = c^2$ first", 8, "$a^2 + b^2 = c^2$"),
    ("unbreakable" * 3, 8, "unbreaka"),
    ("defined as $x = " + "a + " * 50 + "b$ here and there", 80, "defined as $x = " + "a + " * 50 + "b$ here and"),
])
def test_clip_never_cuts_inside_a_formula(text, limit, want):
    assert clip(text, limit) == want


@pytest.mark.parametrize("written, spelled", [
    (r"\E_{q}[\log p(x)] - \KL(q \| p)", r"\mathbb{E}_{q}[\log p(x)] - \operatorname{KL}(q \| p)"),
    (r"x \in \RR^d, \Var(x) = \EE[x^2]", r"x \in \mathbb{R}^d, \operatorname{Var}(x) = \mathbb{E}[x^2]"),
    (r"\mathbbm{1}(j \notin q) + \mathds{E}[Y]", r"\mathbb{1}(j \notin q) + \mathbb{E}[Y]"),
    (r"\Phi(\symbfit{o}) = W \mbox{ for } o", r"\Phi(\boldsymbol{o}) = W \text{ for } o"),
    (r"\Rightarrow \Exp \Zeta", r"\Rightarrow \Exp \Zeta"),                     # another command's first letters
])
def test_a_papers_private_shorthand_is_spelled_out(written, spelled):
    assert autoformat(f"So ${written}$ holds.") == f"So ${spelled}$ holds."
    # the page says it one way and the note the other: the quote is still found
    page, quote = (f"The paper then argues that {x} holds for every sample." for x in (written, spelled))
    assert quote_verified(quote, QuoteIndex(page)) and quote_verified(page, QuoteIndex(quote))
