"""argus.formulas: LaTeX in report markdown, found, auto-formatted and masked."""
from __future__ import annotations

import time

import pytest

from argus.formulas import autoformat, clip, displayed, in_cell, mask, unmask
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


def test_a_long_name_between_dollars_is_a_symbol_of_the_formula_above_it():
    text = ("$$targetPartition = hash(keyBytes)$$\n\nwhere $targetPartition$ is the index and $keyBytes$ the key, "
            "but not \\(London\\), $HOME, a price in US$ or $AAPL and $NVDA.")
    assert [f.tex for f in mask(text)[1]] == ["targetPartition = hash(keyBytes)", "targetPartition", "keyBytes"]
    for shell in ("Concatenate $PREFIX$SUFFIX to form the name.", "The key is $BUCKET$_SUFFIX here."):
        assert mask(shell) == (shell, []), "two shell variables in a row"


def test_letters_side_by_side_in_a_ratio_are_a_formula():
    text = "The $YZ/e(X)$ estimator, a precision of $TP/(TP+FP)$, an accuracy of $(TP+TN)/n$ and\n\n$$RSS/(n-p)$$"
    assert [f.tex for f in mask(text)[1]] == ["YZ/e(X)", "TP/(TP+FP)", "(TP+TN)/n", "RSS/(n-p)"]


def test_letters_between_bars_are_a_formula_and_a_tables_amounts_are_none():
    text = "A vocabulary of $|V|$ words, the ratio $|A|/|B|$, a norm $||x||$ and the gap $|X - Y|$."
    assert [f.tex for f in mask(text)[1]] == ["|V|", "|A|/|B|", "||x||", "|X - Y|"]
    assert mask("|a|b|c|\n|---|---|---|\n|$5|$6|x|\n|$5||$6|\n|$|x|$7|\n|US$|x|US$|\n| $ |x| $ |\n")[1] == []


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


@pytest.mark.parametrize("raw, want", [
    ("The decoder p_θ(x|z) gives a likelihood.", r"The decoder $p_\theta(x|z)$ gives a likelihood."),
    ("The trick: z = μ_φ(x) + σ_φ(x) ⊙ u, with u drawn", r"The trick: $z = \mu_\phi(x) + \sigma_\phi(x) \odot u$, with u drawn"),
    ("the ELBO, log p_θ(x) ≥ −D_KL(q_φ(z|x) ‖ p_θ(z)) + E_{q_φ(z|x)}[log p_θ(x|z)], combining [3].",
     r"the ELBO, $\log p_\theta(x) \geq -D_{KL}(q_\phi(z|x) \| p_\theta(z)) + E_{q_\phi(z|x)}[\log p_\theta(x|z)]$, combining [3]."),
    ("such as z ~ N(0, I) [7][8].", r"such as $z \sim N(0, I)$ [7][8]."),
    ("P(X|z;θ)=N(X|f(z;θ),σ²I), which allows", r"$P(X|z;\theta)=N(X|f(z;\theta),\sigma^2 I)$, which allows"),
    ("so p_θ(x) = ∫ p_θ(x|z)p(z)dz has no", r"so $p_\theta(x) = \int p_\theta(x|z)p(z)dz$ has no"),
    ("where q_theta(z|x_i) and mu_theta(z) are", r"where $q_\theta(z|x_i)$ and $\mu_\theta(z)$ are"),
    ("the condition s_pi * s_r << sqrt(n)/log p, weaker than (s^g)^2 + (s^m)^2 ≪ n, holds",
     r"the condition $s_\pi \cdot s_r \ll \sqrt{n}/\log p$, weaker than $(s^g)^2 + (s^m)^2 \ll n$, holds"),
    ("it grows like sqrt(sqrt(n)), not √(√n + 1)", r"it grows like $\sqrt{\sqrt{n}}$, not $\sqrt{\sqrt{n} + 1}$"),
    ("at rate 1/sqrt(n), so sqrt(n)-consistent, with sqrt(log(1/r_n)) >> 1",
     r"at rate $1/\sqrt{n}$, so $\sqrt{n}$-consistent, with $\sqrt{\log(1/r_n)} \gg 1$"),
    ("the model y = Xβ + ε and R² = 0.93", r"the model $y = X\beta + \epsilon$ and $R^2 = 0.93$"),
    ("returns G_t = ∑_{k=0}^∞ γ^k r_{t+k+1} (discounted)", r"returns $G_t = \sum_{k=0}^\infty \gamma^k r_{t+k+1}$ (discounted)"),
    ("θ̂ = argmin_θ ‖y − Xθ‖₂² / √n", r"$$\hat{\theta} = \arg\min_\theta \|y - X\theta\|_2^2 / \sqrt{n}$$"),
    ("in θ̃0 ± Φ⁻¹(1 − α/2)σ̂/√N", r"in θ̃0 ± $\Phi^{-1}(1 - \alpha/2)\hat{\sigma}/\sqrt{N}$"),               # not from the "0" on
    ("KL(q_φ(z|x)∥p_θ(z|x)), and D_KL(q||p) >= 0", r"$\operatorname{KL}(q_\phi(z|x)\|p_\theta(z|x))$, and $D_{KL}(q\|p) \geq 0$"),
    (r"With D_{KL}(P\|Q)=0, KL(q(z\|x) \|\| p) and the optimal θ̂* or V*(s) ≥ 2 * θ",
     r"With $D_{KL}(P\|Q)=0$, $\operatorname{KL}(q(z|x) \| p)$ and the optimal $\hat{\theta}^*$ or $V^*(s) \geq 2 \cdot \theta$"),
    ("the loss Σ_{i=1}^N log p(x_i) with N(μ, Σ_k), but p(xi) and z = θ, or z ~ p(z|x) = N(the prior)",
     r"the loss $\sum_{i=1}^N \log p(x_i)$ with $N(\mu, \Sigma_k)$, but p(xi) and $z = \theta$, or $z \sim p(z|x)$ = N(the prior)"),
    ("- **p\\_θ(x|z)**: the *decoder*, E[Y|X] and 𝔼[ŷ]", r"- **$p_\theta(x|z)$**: the *decoder*, $E[Y|X]$ and $\mathbb{E}[\hat{y}]$"),
    ("| p_θ(x) = 1 | σ² |\n|---|---|\n| β = 2 | θ|β |",
     "| $p_\\theta(x) = 1$ | $\\sigma^2$ |\n|---|---|\n| $\\beta = 2$ | $\\theta$|$\\beta$ |"),
    ("KL(q_φ(z|x) ‖ p(z)) = −½ Σ_{j=1}^{J} (1 + log(σ_j²) − μ_j² − σ_j²)",
     r"$$\operatorname{KL}(q_\phi(z|x) \| p(z)) = -\frac{1}{2} \sum_{j=1}^J (1 + \log(\sigma_j^2) - \mu_j^2 - \sigma_j^2)$$"),
    ("Attention(Q, K, V) = softmax(QKᵀ/√dₖ)V",
     r"$$\operatorname{Attention}(Q, K, V) = \operatorname{softmax}(QK^T/\sqrt{d_k})V$$"),
    ("Q(s,a) ← Q(s,a) + α[r + γ max_a' Q(s',a') − Q(s,a)]",
     r"$$Q(s,a) \leftarrow Q(s,a) + \alpha[r + \gamma \max_{a'} Q(s',a') - Q(s,a)]$$"),
    ("x_t = √ᾱ_t x_0 + √(1−ᾱ_t) ε, with σ(z) = 1/(1 + e^(−z)) and log L(θ) = Σᵢ₌₁ᴺ log p(xᵢ|θ)",
     r"$x_t = \sqrt{\bar{\alpha}_t} x_0 + \sqrt{1-\bar{\alpha}_t} \epsilon$, with $\sigma(z) = 1/(1 + e^{-z})$ and "
     r"$\log L(\theta) = \sum_{i=1}^N \log p(x_i|\theta)$"),
    ("Adam (β₁ = 0.9, ε = 10⁻⁸) at λ = 1e-4 and β = 10,000; R² = 1 − SS_res/SS_tot for x ∈ ℝᵈ as n → ∞",
     r"Adam ($\beta_1 = 0.9$, $\epsilon = 10^{-8}$) at $\lambda = 1 \times 10^{-4}$ and $\beta = 10{,}000$; "
     r"$R^2 = 1 - \operatorname{SS}_{res}/\operatorname{SS}_{tot}$ for $x \in \mathbb{R}^d$ as $n \to \infty$"),
    ("so ℙ(Ŷ=Y|P̂=p)=p, ρ = cov(X, Y)/(σ_X σ_Y), E[Y(1) − Y(0)|X = x], and |x − μ| < ε, where θ's gradient is ∂L/∂θ",
     r"so $\mathbb{P}(\hat{Y}=Y|\hat{P}=p)=p$, $\rho = \operatorname{cov}(X, Y)/(\sigma_X \sigma_Y)$, $E[Y(1) - Y(0)|X = x]$, "
     r"and $|x - \mu| < \epsilon$, where $\theta$'s gradient is $\partial L/\partial\theta$"),
    # a star between two factors is a product, else an index; and a prime belongs to the index before it
    ("w = w − η*(∂L/∂w) + λ*‖w‖² and Q*(s_{t+1}, a) = r + γ*max_a V*(s), y = θ*x + b*√k, all at θ*",
     r"$w = w - \eta\cdot(\partial L/\partial w) + \lambda\cdot\|w\|^2$ and $Q^*(s_{t+1}, a) = r + \gamma\cdot\max_a V^*(s)$, "
     r"$y = \theta\cdot x + b\cdot\sqrt{k}$, all at $\theta^*$"),
    ("V^π'(s) ≥ V^π(s), and p(x) ∝ e^(−½ x₁² − ½ x₂² − ½ x₃² − ½ x₄²)",
     r"$V^{\pi'}(s) \geq V^\pi(s)$, and $p(x) \propto e^{-\frac{1}{2} x_1^2 - \frac{1}{2} x_2^2 - \frac{1}{2} x_3^2 - \frac{1}{2} x_4^2}$"),
    ("log p_θ(x) ≥ E_qφ(z|x)[log p_θ(x|z)] in short, and Y = X'β + ε, y_t = x_t'β, but la valeur de l'α = 1 and θ's x*",
     r"$\log p_\theta(x) \geq E_{q\phi}(z|x)[\log p_\theta(x|z)]$ in short, and $Y = X'\beta + \epsilon$, $y_t = x_t'\beta$, "
     r"but la valeur de l'α = 1 and $\theta$'s x*"),
    ("the predictive p(y*|x*, D) with KL(q*‖p) and ‖x*‖ ≤ ‖θ‖, α*(f(x) + 1)",
     r"the predictive $p(y^*|x^*, D)$ with $\operatorname{KL}(q^*\|p)$ and $\|x^*\| \leq \|\theta\|$, $\alpha\cdot(f(x) + 1)$"),
    ("good agreement (Cohen's κ = 0.81), Cronbach’s α = .87", r"good agreement (Cohen's $\kappa = 0.81$), Cronbach’s $\alpha = .87$"),
    # an index or a Greek letter alone counts in a text that has a formula
    ("With $\\phi$: here φ and θ_0 are weights, x_i data, p(z) a prior, *θ* free, a β-VAE takes 5 μs.",
     "With $\\phi$: here $\\phi$ and $\\theta_0$ are weights, $x_i$ data, $p(z)$ a prior, *$\\theta$* free, a β-VAE takes 5 μs."),
    ("With $\\theta$: la loi de θ_0, H₂O at 5 m², NF-κB, a `code span with θ_1\nover two lines` and page(s) [3].",
     "With $\\theta$: la loi de $\\theta_0$, H₂O at 5 m², NF-κB, a `code span with θ_1\nover two lines` and page(s) [3]."),
    # and a letter with a star, where a formula has that one; a star that ends an emphasis is none
    ("The bias is $b^* \\propto 1$. The source's b* is the main term; the rest is c*, not the *starred b* or **b**.",
     "The bias is $b^* \\propto 1$. The source's $b^*$ is the main term; the rest is c*, not the *starred b* or **b**."),
    ("With $b^*$, *the value\nof b* is\n\nanother, and b* the same.", "With $b^*$, *the value\nof b* is\n\nanother, and $b^*$ the same."),
    # in a cost, a blank stands between two factors
    ("With $x$: O(n^2 d + k d^2), O(n √n), O(n (d + k)^2) or Θ(N K d), not O(n), O(see below) or f(n d).",
     r"With $x$: $O(n^2 d + k d^2)$, $O(n \sqrt{n})$, $O(n (d + k)^2)$ or $\Theta(N K d)$, not O(n), O(see below) or f(n d)."),
    # a sign typed between two formulas makes one of them
    ("the condition $s_g \\cdot s_m$ << $\\sqrt{n}$ holds, as $a$ <= $b$ >= c_1 and $n$ << 9 do",
     r"the condition $s_g \cdot s_m \ll \sqrt{n}$ holds, as $a \leq b \geq c_1$ and $n$ << 9 do"),
    ("so $a [1]$ >> $b [2]$ holds", "so $a \\gg b$ [1][2] holds"),
])
def test_a_formula_typed_in_plain_characters_becomes_latex(raw, want):
    assert fmt(raw) == want


def test_formulas_that_would_be_too_long_as_one_stay_two():
    long = "$" + "a + " * 700 + "b$"
    assert len(mask(fmt(f"{long} << {long}"))[1]) == 2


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


@pytest.mark.parametrize("raw", [
    r"$$f(x) = \begin{cases} 1 & \text{if $x > 0$ or $y \in \{1, 2\}$} \\ 0 & \text{else} \end{cases}$$",
    r"$$Y \mathrel{\rotatebox[origin=c]{90}{$\models$}} D$$", r"so $Y \mathrel{\text{\scalebox{1.07}{$\perp$}}} D$ holds",
])
def test_a_formula_goes_on_after_the_dollars_in_its_words(raw):
    masked, [formula] = mask(raw)
    assert formula.raw in raw and "$" not in masked
    assert fmt(raw) == raw
    assert fmt(r"\[a = b \text{ if $x > 0$}\]") == r"$$a = b \text{ if $x > 0$}$$"
    assert [f.tex for f in mask(r"from $\text{\$5}$ to $\text{\$6}$")[1]] == [r"\text{\$5}", r"\text{\$6}"]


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
    assert in_cell(r"a \\|b| = \|c\|") == r"a \\\vert b\vert  = \Vert c\Vert", "a new row, then a bar"


def test_an_arrays_column_line_is_dashed_in_a_cell():
    """There "|" would end the cell, and ``\\vert`` is no column: KaTeX refuses the formula."""
    assert fmt(r"| $\left(\begin{array}{c|c||r} a & |b| & c \end{array}\right)$ | x |" "\n|---|---|\n") == (
        r"| $\left(\begin{array}{c:c::r} a & \vert b\vert & c \end{array}\right)$ | x |" "\n|---|---|\n")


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
    "```math\nx = 1\ny = 2", "```math\nx = 1\ny = 2\n", "Text\n\n~~~latex\n$$x = \\beta$$\nand more", "````math\nx = 1\n```", "```math",     # never closed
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
    "Set max_features=sqrt(p) or max_features = sqrt(n), call np.sqrt(x) and sqrt(), cout << x, 1 << 20, run >> log.txt",
    "The US$/EUR$ rate, $AND/OR$, $home/dir$, echo $(pwd)$HOME, $5M/yr$ and \\(yes/no\\) or \\(Fig.2\\) stay.",
    "fit = Model$new(x_1, y)\nprint(fit$coef)\nprint(fit$std_err)\nsummary(fit)$r_squared",
    "$train_ids\n  - 6\n  - 13\n  - $x",
    "$$ and $$$ mark cheap and dear places",
    "Set n_ctx = 4096, n_gpu_layers=35, top_p = 0.9 and x_train = 3 on 8 GB.",
    "Node.js ≥ 18, ≈ $3.50, 5–10× faster (±5 %), 20 mg/cm³, 5 μs, 3 kΩ, 50 m² → 60 m²",
    "β-VAE, TGF-β, the α/β ratio, the Δ of 2 %, φ and θ alone",
    "page(s), a(n) option, Section 3(a), f(x), O(n log n), E[3] and x_i",
    "`p_θ(x|z)` in code, https://x.org/p_θ(x|z) and [p_θ(x|z)](https://x.org)",
    "√ A new feature in 𝗯𝗼𝗹𝗱 letters, v_1.2, mail a_b@x.org, path/to/x_1.py, C:\\x_1, <b>θ</b>, H₂O, x | y || z",
    "reroute 0 % · judge diversity ⚠ · judged 32/32, C++ ≥ 17, A/B, I/O ≤ 3, A → B",
    "Η μέθοδος είναι απλή: α = 5 και β = 3, όπως λέει η μελέτη",
    "The slope was positive (*β* = 0.42, *SE* = 0.1), *pθ*(x) = Z, *γ* ∈ (0, 1), and the case 'β' = 2",
    "Where does the index end: y = w^Tφ(x), X^Tβ, y = x_iβ, y = β_0 + β_1x, ∫ x^2dx = 3",
    "Bei α = 0,05 und β = 0,2",
    "√ 24/7 support, √ 3 users, √ Included; 𝗛𝗼𝘄 𝘁𝗼 𝗯𝘂𝗶𝗹𝗱 𝗮𝗻 𝗔𝗜 𝗮𝗴𝗲𝗻𝘁",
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
    "\\alpha + (foo bar) + " * 1_000, "$x_1" + "~" * 20_000 + "$", ("$\\fcolorbox" + " " * 3_900 + "x$ ") * 5, "$\\bbox[" + "border" * 600 + "$",
    "$\\text{$a$ " * 2_000, "$x_1 \\text{$a" * 2_000, "$" + "\\text{a" * 4_000, "$" + "\\text{$a$}" * 2_000 + "\n\n" + "$ \\mbox{a $" * 2_000,
    "$a$ << $b$ x " * 8_000, "$a$ << " * 3_000,
    *("θ_0 = 1 " + s * (20_000 // len(s)) for s in ("](θ", "[θ](", "p(x|", "KL(q||", "E[", "‖", "|", "√(", "θ*", "Σ_k (", "·|", "|x|", "‖θ", "x* ", "x^((a)"))],
    ids=lambda text: repr(text[:14]))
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
    (r"so $\textcolor [HTML] {F00}{x} + \colorbox{shade}{$y$} > \fcolorbox{red}{(5,5,5)}{z}$", r"so ${x} + \text{$y$} > \fbox{z}$"),
    (r"so $\alpha\color{red}b + \colorbox{shade}x > \bbox[red, border: 1px solid]{y} \bbox[5px]{z} \enclose{box}[mathcolor=red]w$",
     r"so $\alpha b + \text x > \boxed{y} {z} \enclose{box}w$"),
    (r"so $\begin{array}[]{ll}a_1&b\end{array}$ holds", r"so $\begin{array}{ll}a_1&b\end{array}$ holds"),      # arXiv's HTML
    (r"so $\mathbfcal{K}_t \upmodels \nicefrac{1}{n} \dd z$ holds", r"so $\mathcal{K}_t \perp \frac{1}{n} \mathrm{d} z$ holds"),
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


@pytest.mark.parametrize("own, shown", [("\ue0000\ue001", "0"), ("\ue0021\ue001", "1"), ("\ue0007\ue001 << \ue0008\ue001", "7 << 8"),
                                        ("\ue000\ue0001\ue0010\ue001", "10"), ("\ue002" + "9" * 5000 + "\ue001", None), ("\ue000 \ue001", None)])
def test_a_texts_own_private_use_characters_are_no_formula(own, shown):
    """They look like ``mask``'s placeholders: the markers go, and characters that only resemble one stay."""
    text, want = f"odd {own} and $x^2$ or θ_0", f"odd {shown or own} and $x^2$ or θ_0"
    assert unmask(*mask(text)) == want
    assert fmt(text) == want.replace("θ_0", r"$\theta_0$")
    assert fmt(f"odd {own} alone") == f"odd {own} alone"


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
    (r"\operatorname{\mathbb{E}}[Y] = 2\operatorname {\mathbb {P}}(Y)", r"\mathbb{E}[Y] = 2\mathbb {P}(Y)"),       # arXiv's pages
    (r"\operatornamewithlimits{\mathbb{E}}_{x \sim p} \euscr{D}", r"\mathop{\mathbb{E}}_{x \sim p} \mathcal{D}"),
    (r"\operatornamewithlimits{arg\,min}_{u} f(u)", r"\operatorname*{arg\,min}_{u} f(u)"),
    (r"\sqrt{n}(\hat\theta - \theta) \rightsquarrow N(0, 1)", r"\sqrt{n}(\hat\theta - \theta) \leadsto N(0, 1)"),
    (r"{\overset{^}{\psi}}_{1} - \overset{~}{x} \in \mathbbmss{P}", r"{\hat{\psi}}_{1} - \tilde{x} \in \mathbb{P}"),        # Exa's text
])
def test_a_papers_private_shorthand_is_spelled_out(written, spelled):
    assert autoformat(f"So ${written}$ holds.") == f"So ${spelled}$ holds."
    # the page says it one way and the note the other: the quote is still found
    page, quote = (f"The paper then argues that {x} holds for every sample." for x in (written, spelled))
    assert quote_verified(quote, QuoteIndex(page)) and quote_verified(page, QuoteIndex(quote))
