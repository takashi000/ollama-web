"use strict";
window.configureMathLive = function () {
  if (!window.MathfieldElement || !window.DOMPurify?.isSupported || !window.MathPolicy) {
    throw new Error("math dependencies unavailable");
  }
  const M = MathfieldElement;
  M.fontsDirectory = new URL("vendor/mathlive/fonts", document.querySelector("script[src$='mathlive-config.js']").src).href;
  M.soundsDirectory = null;
  M.computeEngine = null;
  M.plonkSound = null;
  M.keypressSound = null;
  M.speechEngine = "local";
  M.speakHook = () => {};
  M.readAloudHook = () => {};
  M.locale = document.documentElement.lang === "ja" ? "ja" : "en";
  M.createHTML = (html) => {
    // Reject event-bearing markup before an inert DOM parser can compile an
    // event attribute and report a CSP violation (Chromium 156). DOMPurify
    // remains the sanitizer, including for inputs this early check misses.
    if (/\son[a-z]+\s*=/i.test(html)) html = "";
    // Keep MathLive's SVG/UI, but never allow a URL-bearing element or attribute.
    const fragment = DOMPurify.sanitize(html, {
      RETURN_DOM_FRAGMENT: true,
      ADD_ATTR: ["contenteditable"],
      FORBID_TAGS: ["a", "img", "image", "audio", "video", "iframe", "object", "embed", "style", "foreignObject", "animate", "set"],
      FORBID_ATTR: ["href", "xlink:href", "src", "srcset", "formaction", "action"],
    });
    for (const el of fragment.querySelectorAll("[style]")) {
      if (/url\s*\(|expression\s*\(|@import|position\s*:\s*(fixed|absolute)/i.test(el.getAttribute("style"))) el.removeAttribute("style");
    }
    const host = document.createElement("div");
    host.append(fragment);
    return host.innerHTML;
  };
  const mf = new M();
  mf.mathVirtualKeyboardPolicy = "manual";
  mf.addEventListener("mount", () => { mf.menuItems = []; });
  mf.addEventListener("mount", () => {
    mf.keybindings = mf.keybindings.filter((binding) => !/speak|readAloud|compute|evaluate|menu/i.test(JSON.stringify(binding.command)));
  });
  // Defense in depth for interactive command entry (paste is checked before parsing).
  const macros = {};
  for (const name of ["href", "htmlData", "htmlClass", "htmlId", "htmlStyle", "class", "cssId", "style", "includegraphics", "enclose", "bbox", "fontfamily", "color", "textcolor", "colorbox", "fcolorbox"]) {
    macros[name] = { args: 2, def: "#2" };
  }
  mf.addEventListener("mount", () => {
    mf.inlineShortcuts = {};
    mf.macros = { ...mf.macros, ...macros };
  });
  return mf;
};
