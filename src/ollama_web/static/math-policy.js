/* Shared, bounded rendering for untrusted editor, message and history LaTeX. */
"use strict";
window.MathPolicy = (() => {
  const maxLength = 2048;
  const maxDepth = 32;
  // An explicit product vocabulary. No user macros, URLs, HTML, CSS or dimensions.
  const commands = new Set(("frac dfrac tfrac sqrt alpha beta gamma delta epsilon theta lambda mu pi rho sigma phi omega Gamma Delta Theta Lambda Pi Sigma Phi Omega sum prod int infty lim sin cos tan log ln exp left right cdot times div pm mp le leq ge geq ne neq approx equiv in notin subset supset subseteq supseteq cup cap emptyset partial nabla forall exists to rightarrow leftarrow iff quad qquad mathrm mathbf mathit mathbb mathcal overline underline vec hat bar dot ddot ldots cdots lbrace rbrace vert Vert mid lvert rvert lVert rVert displaystyle textstyle limits nolimits operatorname").split(" "));
  function check(latex) {
    if (!latex.trim()) return "empty";
    if (latex.length > maxLength) return "limit";
    let depth = 0;
    for (const ch of latex) {
      if (ch === "{" && ++depth > maxDepth) return "limit";
      if (ch === "}" && --depth < 0) return "invalid";
    }
    if (depth) return "invalid";
    if (/[<>$%#&\u0000-\u0008\u000b-\u001f]/u.test(latex)) return "unsupported";
    for (const match of latex.matchAll(/\\([a-zA-Z]+|.)/gs)) {
      if (!commands.has(match[1]) && !["{", "}", ",", ";", ":", "!", " ", "_"].includes(match[1])) return "unsupported";
    }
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
