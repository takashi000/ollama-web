/* Local, reviewed LaTeX keys. Keep every page within six columns and five rows. */
"use strict";
window.MathKeyboard = (() => {
  const key = (label, insert) => {
    const caption = label === "␠" ? t("math.space") : label;
    const escaped = caption.replace(/[&<>\"]/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[ch]);
    return Object.freeze({
      label: `<span class="math-key-label">${escaped}</span>`,
      tooltip: caption, insert, variants: [],
      class: caption.length > 3 ? "small" : "",
    });
  };
  const symbols = (items) => items.map(([label, command]) => key(label, `\\${command}`));
  const category = (id, keys) => Object.freeze({ id, keys: Object.freeze(keys) });
  const alphabet = (letters) => [...letters].map((letter) => key(letter, letter));
  const lowerGreek = [
    ["α", "alpha"], ["β", "beta"], ["γ", "gamma"], ["δ", "delta"], ["ε", "epsilon"], ["ζ", "zeta"],
    ["η", "eta"], ["θ", "theta"], ["ι", "iota"], ["κ", "kappa"], ["λ", "lambda"], ["μ", "mu"],
    ["ν", "nu"], ["ξ", "xi"], ["ο", "omicron"], ["π", "pi"], ["ρ", "rho"], ["σ", "sigma"],
    ["τ", "tau"], ["υ", "upsilon"], ["φ", "phi"], ["χ", "chi"], ["ψ", "psi"], ["ω", "omega"],
    ["ϵ", "varepsilon"], ["ϑ", "vartheta"], ["ϖ", "varpi"], ["ϱ", "varrho"], ["ς", "varsigma"], ["ϕ", "varphi"],
  ];
  const categories = [
    category("basic", [
      ...alphabet("789+-"), key("×", "\\times"),
      ...alphabet("456xy"), key("÷", "\\div"),
      ...alphabet("123()"), key("√", "\\sqrt{#0}"),
      ...alphabet("0.="), key("a/b", "\\frac{#@}{#?}"), key("x²", "#0^{#?}"), key("xᵢ", "#0_{#?}"),
      ...symbols([["≠", "ne"], ["≤", "le"], ["≥", "ge"], ["±", "pm"], ["∞", "infty"], ["π", "pi"]]),
    ]),
    category("lowercase", [...alphabet("abcdefghijklmnopqrstuvwxyz"), key("␠", "\\,"), key(",", ","), key("x²", "#0^{#?}"), key("xᵢ", "#0_{#?}")]),
    category("uppercase", [...alphabet("ABCDEFGHIJKLMNOPQRSTUVWXYZ"), key("␠", "\\,"), key(",", ","), key("x²", "#0^{#?}"), key("xᵢ", "#0_{#?}")]),
    category("greek", symbols(lowerGreek)),
    category("greek_uppercase", [
      key("Α", "A"), key("Β", "B"), key("Γ", "\\Gamma"), key("Δ", "\\Delta"), key("Ε", "E"), key("Ζ", "Z"),
      key("Η", "H"), key("Θ", "\\Theta"), key("Ι", "I"), key("Κ", "K"), key("Λ", "\\Lambda"), key("Μ", "M"),
      key("Ν", "N"), key("Ξ", "\\Xi"), key("Ο", "O"), key("Π", "\\Pi"), key("Ρ", "P"), key("Σ", "\\Sigma"),
      key("Τ", "T"), key("Υ", "\\Upsilon"), key("Φ", "\\Phi"), key("Χ", "X"), key("Ψ", "\\Psi"), key("Ω", "\\Omega"),
    ]),
    category("relations", [
      ...alphabet("=<>"), ...symbols([
        ["≠", "ne"], ["≤", "le"], ["≥", "ge"], ["≈", "approx"], ["≡", "equiv"], ["∼", "sim"],
        ["≃", "simeq"], ["≅", "cong"], ["∝", "propto"], ["≪", "ll"], ["≫", "gg"], ["≲", "lesssim"],
        ["≳", "gtrsim"], ["≺", "prec"], ["≻", "succ"], ["≼", "preceq"], ["≽", "succeq"],
        ["±", "pm"], ["∓", "mp"], ["≍", "asymp"], ["≐", "doteq"],
      ]),
      key(":=", ":="), key("⋅", "\\cdot"), key("mod", "\\bmod"), key("%", "\\%"), key("!", "!"), key("π", "\\pi"),
    ]),
    category("functions", [
      key("a/b", "\\frac{#@}{#?}"), key("√", "\\sqrt{#0}"), key("∛", "\\sqrt[3]{#0}"), key("ⁿ√", "\\sqrt[#?]{#0}"), key("eˣ", "e^{#?}"), key("10ˣ", "10^{#?}"),
      key("log", "\\log\\left(#0\\right)"), key("ln", "\\ln\\left(#0\\right)"), key("logₐ", "\\log_{#?}\\left(#0\\right)"),
      ...["sin", "cos", "tan", "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh"].map((name) => key(name, `\\${name}\\left(#0\\right)`)),
      key("|x|", "\\left|#0\\right|"), key("‖x‖", "\\left\\Vert #0\\right\\Vert"), key("n!", "#@!"), key("nCr", "\\binom{#@}{#?}"),
      key("⌊x⌋", "\\left\\lfloor #0\\right\\rfloor"), key("⌈x⌉", "\\left\\lceil #0\\right\\rceil"),
      key("x⃗", "\\vec{#0}"), key("x̂", "\\hat{#0}"), key("x̄", "\\bar{#0}"), key("x̃", "\\tilde{#0}"), key("ẋ", "\\dot{#0}"), key("ẍ", "\\ddot{#0}"),
    ]),
    category("calculus", [
      key("∫ₐᵇ", "\\int_{#?}^{#?}#0"), key("∫", "\\int"), key("∬", "\\iint"), key("∭", "\\iiint"), key("∮", "\\oint"), key("∯", "\\oiint"),
      key("Σ", "\\sum_{#?}^{#?}#0"), key("Π", "\\prod_{#?}^{#?}#0"), key("lim", "\\lim_{x\\to #?}#0"), key("∞", "\\infty"), key("∂", "\\partial"), key("∇", "\\nabla"),
      key("d/dx", "\\frac{d#0}{dx}"), key("d²/dx²", "\\frac{d^{2}#0}{dx^{2}}"), key("∂/∂x", "\\frac{\\partial #0}{\\partial x}"),
      key("dx", "\\mathrm{d}x"), key("Δ", "\\Delta"), key("∇²", "\\nabla^{2}"),
      ...symbols([["sup", "sup"], ["inf", "inf"], ["max", "max"], ["min", "min"], ["lim sup", "limsup"], ["lim inf", "liminf"]]),
      ...symbols([["⋃", "bigcup"], ["⋂", "bigcap"], ["→", "to"], ["↦", "mapsto"], ["δ", "delta"], ["ε", "epsilon"]]),
    ]),
    category("sets", [
      ...["N", "Z", "Q", "R", "C", "P"].map((name) => key(name, `\\mathbb{${name}}`)),
      ...symbols([
        ["∈", "in"], ["∉", "notin"], ["∋", "ni"], ["⊂", "subset"], ["⊃", "supset"], ["⊆", "subseteq"],
        ["⊇", "supseteq"], ["⊊", "subsetneq"], ["⊋", "supsetneq"], ["⊈", "nsubseteq"], ["⊉", "nsupseteq"], ["∅", "emptyset"],
        ["∪", "cup"], ["∩", "cap"], ["∖", "setminus"], ["∁", "complement"], ["×", "times"], ["ℵ", "aleph"],
      ]),
    ]),
    category("logic", symbols([
      ["∧", "land"], ["∨", "lor"], ["¬", "neg"], ["⇒", "implies"], ["⇔", "iff"], ["⇐", "impliedby"],
      ["∀", "forall"], ["∃", "exists"], ["∄", "nexists"], ["⊤", "top"], ["⊥", "bot"], ["⊨", "models"],
      ["⊢", "vdash"], ["⊣", "dashv"], ["∴", "therefore"], ["∵", "because"], ["→", "rightarrow"], ["←", "leftarrow"],
      ["↔", "leftrightarrow"], ["↦", "mapsto"], ["↑", "uparrow"], ["↓", "downarrow"], ["⇑", "Uparrow"], ["⇓", "Downarrow"],
    ])),
    category("geometry", [
      ...symbols([["∠", "angle"], ["∡", "measuredangle"], ["∢", "sphericalangle"], ["△", "triangle"], ["⊥", "perp"], ["∥", "parallel"], ["∦", "nparallel"], ["≅", "cong"], ["∼", "sim"]]),
      key("°", "^{\\circ}"), key("′", "\\prime"), key("″", "\\prime\\prime"),
      key("AB̅", "\\overline{#0}"), key("AB⃗", "\\overrightarrow{#0}"), key("↔AB", "\\overleftrightarrow{#0}"), key("x⃗", "\\vec{#0}"),
      ...symbols([["⋅", "cdot"], ["×", "times"], ["⊙", "odot"], ["⊗", "otimes"], ["⊕", "oplus"], ["◦", "circ"], ["◁", "triangleleft"], ["▷", "triangleright"]]),
    ]),
    category("statistics", [
      key("P(A)", "P\\left(#0\\right)"), key("P(A|B)", "P\\left(#0\\mid #?\\right)"), key("Pr", "\\Pr"), key("E[X]", "\\mathbb{E}\\left[#0\\right]"),
      key("Var", "\\operatorname{Var}\\left(#0\\right)"), key("Cov", "\\operatorname{Cov}\\left(#0\\right)"),
      key("Corr", "\\operatorname{Corr}\\left(#0\\right)"), key("x̄", "\\bar{x}"), key("p̂", "\\hat{p}"), key("σ²", "\\sigma^{2}"),
      ...symbols([["σ", "sigma"], ["μ", "mu"], ["ρ", "rho"], ["∼", "sim"]]),
      key("N(μ,σ²)", "\\mathcal{N}\\left(#0,#?\\right)"), key("U(a,b)", "\\mathcal{U}\\left(#0,#?\\right)"), key("nCr", "\\binom{#@}{#?}"), key("n!", "#@!"),
      key("%", "\\%"), key("‰", "{}^{0}\\!/{_{00}}"), key("∩", "\\cap"), key("∪", "\\cup"), key("≤", "\\le"), key("≥", "\\ge"),
    ]),
    category("brackets", [
      key("(x)", "\\left(#0\\right)"), key("[x]", "\\left[#0\\right]"), key("{x}", "\\left\\lbrace #0\\right\\rbrace"),
      key("|x|", "\\left|#0\\right|"), key("‖x‖", "\\left\\Vert #0\\right\\Vert"), key("⟨x⟩", "\\left\\langle #0\\right\\rangle"),
      key("⌊x⌋", "\\left\\lfloor #0\\right\\rfloor"), key("⌈x⌉", "\\left\\lceil #0\\right\\rceil"),
      ...alphabet("()[]"), key("{", "\\lbrace"), key("}", "\\rbrace"), key("|", "\\vert"), key("‖", "\\Vert"),
      ...symbols([["…", "ldots"], ["⋯", "cdots"], ["⋮", "vdots"], ["⋱", "ddots"]]),
      key("xᵢ", "#0_{#?}"), key("x²", "#0^{#?}"), key("x̲", "\\underline{#0}"), key("x̅", "\\overline{#0}"),
    ]),
  ];
  return Object.freeze({ categories: Object.freeze(categories) });
})();
