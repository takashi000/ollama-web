/* Shared, bounded rendering for untrusted editor, message and history LaTeX. */
"use strict";
window.MathPolicy = (() => {
  const maxLength = 2048;
  const maxDepth = 32;
  // An explicit product vocabulary. No user macros, URLs, HTML, CSS or dimensions.
  const commands = new Set(`
    frac dfrac tfrac sqrt binom dbinom tbinom
    alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron
    pi rho sigma tau upsilon phi chi psi omega
    varepsilon vartheta varpi varrho varsigma varphi
    Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
    sum prod int iint iiint oint oiint infty partial nabla bigcup bigcap
    lim limsup liminf sup inf max min det gcd lcm sin cos tan arcsin arccos arctan
    sinh cosh tanh coth sec csc cot arcsinh arccosh arctanh log ln lg lb exp
    left right lbrace rbrace vert Vert mid lvert rvert lVert rVert
    lfloor rfloor lceil rceil langle rangle lbrack rbrack lparen rparen
    cdot times div pm mp le leq ge geq lt gt ne neq approx equiv sim simeq cong propto
    ll gg lesssim gtrsim prec succ preceq succeq asymp doteq bmod mod pmod
    in notin ni owns subset supset subseteq supseteq subsetneq supsetneq
    nsubseteq nsupseteq cup cap setminus smallsetminus emptyset varnothing complement aleph
    forall exists nexists land lor wedge vee neg lnot implies impliedby iff not
    top bot models vdash dashv therefore because
    to rightarrow leftarrow leftrightarrow Rightarrow Leftarrow Leftrightarrow
    Longleftrightarrow Longrightarrow Longleftarrow mapsto uparrow downarrow Uparrow Downarrow
    angle measuredangle sphericalangle triangle perp parallel nparallel circ prime
    overrightarrow overleftarrow overleftrightarrow odot otimes oplus triangleleft triangleright
    Pr mathrm mathbf mathit mathbb mathcal mathbin mathrel operatorname text
    overline underline vec hat bar dot ddot tilde widetilde widehat
    ldots cdots vdots ddots dots quad qquad space colon backslash
    displaystyle textstyle limits nolimits
  `.trim().split(/\s+/));
  function check(latex) {
    if (!latex.trim()) return "empty";
    if (latex.length > maxLength) return "limit";
    // '<' and '>' are ordinary math relations. HTML is never an input format.
    if (/<\/?(?:script|img|svg|math|iframe|object|embed|a|div|span|style|link|meta|input|button|video|audio|source|table|form)\b[^<>]*>/i.test(latex)) return "unsupported";
    let depth = 0;
    let consumed = 0;
    for (const match of latex.matchAll(/\\([a-zA-Z]+|[\s\S])|([^\\])/g)) {
      consumed += match[0].length;
      if (match[1] !== undefined) {
        if (!commands.has(match[1]) && !["{", "}", ",", ";", ":", "!", " ", "_", "%"].includes(match[1])) return "unsupported";
      } else {
        const ch = match[2];
        if (/[$%#&\u0000-\u0008\u000b-\u001f]/u.test(ch)) return "unsupported";
        if (ch === "{" && ++depth > maxDepth) return "limit";
        if (ch === "}" && --depth < 0) return "invalid";
      }
    }
    if (depth || consumed !== latex.length) return "invalid";
    return null;
  }
  function render(latex, target, displayMode = false) {
    const error = check(latex);
    target.textContent = latex;
    if (error) return error;
    if (!window.katex?.render) return "unavailable";
    try {
      katex.render(latex, target, {
        displayMode, throwOnError: true, trust: false, strict: "error",
        maxSize: 10, maxExpand: 200, macros: Object.create(null),
        output: "htmlAndMathml", globalGroup: false,
      });
      return null;
    } catch {
      target.textContent = latex;
      return "invalid";
    }
  }
  function renderAll(root) {
    let budget = 16384;
    let count = 0;
    for (const node of root.querySelectorAll(".math-inline, .math-block")) {
      const latex = node.textContent;
      budget -= latex.length;
      if (budget < 0 || ++count > 128) continue;
      render(latex, node, node.classList.contains("math-block"));
    }
  }
  return Object.freeze({ maxLength, maxDepth, check, render, renderAll });
})();
