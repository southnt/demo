// /review keyboard: move between the columns (context, work, chat, graph) and widen one.
// Tab / Shift+Tab: next / previous column while no column is entered (focus on the page or on a column itself).
// Enter: into the column (its first control; Tab then moves control by control as usual). Esc: back out to the column.
// 1-4: jump to a column by its fixed number (1 context, 2 work, 3 chat, 4 graph), even when some are not on the page yet. F: widen the current column across the page; F or Esc again: back to the columns.
// Keys are ignored while typing (text boxes, selects) and while an IME composes. Without JS the page is unchanged.
(function () {
  "use strict";
  const main = document.getElementById("cols");
  if (!main) return;
  const NAMES = { ctx: "Tổng quan & nhật ký", work: "Việc cần làm", chat: "Nói với agent", graph: "Đồ thị & checkpoint" };
  const KEY = "nippo.zoom";
  let hint = null, hintTimer = 0, last = null;

  function all() { return Array.prototype.slice.call(main.querySelectorAll(":scope > .col")); }
  // the order the eye reads: the CSS order (one-column layout puts chat or work first by stage), then the page order
  function ordered() {
    const cols = all();
    return cols.map(function (c, i) { return { c: c, o: parseInt(getComputedStyle(c).order, 10) || 0, i: i }; })
      .filter(function (x) { return !main.dataset.zoom || x.c.classList.contains("zoomed"); })
      .sort(function (a, b) { return a.o - b.o || a.i - b.i; })
      .map(function (x) { return x.c; });
  }
  function key(c) { return c.id.replace("col-", ""); }
  // the fixed number of a column (data-n from page.py): 4 is always the graph, whatever the stage shows
  const NUM = { ctx: 1, work: 2, chat: 3, graph: 4 };
  function num(c) { return parseInt(c.dataset.n, 10) || NUM[key(c)] || 0; }
  function byNum(n) { return all().filter(function (c) { return num(c) === n; })[0] || null; }
  function nums() { return all().map(num).sort().map(String).join(" "); }
  function colOf(el) { return el && el.closest ? el.closest("#cols > .col") : null; }
  function typing(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    if (el.tagName === "TEXTAREA" || el.tagName === "SELECT") return true;
    return el.tagName === "INPUT" && !/^(checkbox|radio|button|submit|reset)$/.test(el.type);
  }
  function kbd(t) { const k = document.createElement("kbd"); k.textContent = t; return k; }

  function say(parts, ms) {
    if (!hint) {
      hint = document.createElement("div");
      hint.className = "colhint";
      hint.setAttribute("role", "status");
      document.body.appendChild(hint);
    }
    hint.replaceChildren.apply(hint, parts);
    hint.hidden = false;
    clearTimeout(hintTimer);
    hintTimer = setTimeout(function () { hint.hidden = true; }, ms || 2600);
  }

  function focusCol(c) {
    if (!c) return;
    last = c;
    c.focus({ preventScroll: true });
    const r = c.getBoundingClientRect();
    if (r.top < 70 || r.top > window.innerHeight * 0.6) c.scrollIntoView({ block: "start", behavior: "smooth" });
    const list = ordered(), n = list.indexOf(c) + 1;
    const b = document.createElement("b");
    b.textContent = num(c) + " · " + (NAMES[key(c)] || "") + " (" + n + "/" + list.length + ")";
    const keys = nums().split(" ").map(kbd);
    say(main.dataset.zoom
      ? [b, " — ", kbd("Enter"), " vào · ", kbd("F"), " / ", kbd("Esc"), " thu về · "].concat(keys, [" phóng cột khác"])
      : [b, " — ", kbd("Enter"), " vào · ", kbd("Tab"), " cột sau · ", kbd("F"), " phóng to · "].concat(keys, [" nhảy cột"]));
  }

  function enter(c) {
    const sel = 'summary, a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), ' +
      'textarea:not([disabled]), [tabindex="0"]';
    const first = Array.prototype.find.call(c.querySelectorAll(sel), function (el) { return el.getClientRects().length; });
    if (first) { first.focus(); first.scrollIntoView({ block: "nearest" }); }
  }

  // ---- F: widen one column ----
  let bar = null;
  function zoom(c, remember) {
    if (c && presenting()) setPresentation(false);
    all().forEach(function (x) { x.classList.toggle("zoomed", x === c); });
    if (c) main.dataset.zoom = key(c); else delete main.dataset.zoom;
    try { if (remember !== false) window.sessionStorage.setItem(KEY, c ? key(c) : ""); } catch (e) { /* storage off */ }
    if (!bar) {
      bar = document.createElement("div");
      bar.className = "zoombar";
      bar.setAttribute("role", "status");
      main.parentNode.insertBefore(bar, main);
    }
    bar.hidden = !c;
    if (c) {
      const b = document.createElement("b"), btn = document.createElement("button");
      b.textContent = "Đang phóng to: " + (NAMES[key(c)] || "");
      btn.type = "button";
      btn.textContent = "Thu về các cột (F / Esc)";
      btn.addEventListener("click", function () { const was = c; zoom(null); focusCol(was); });
      bar.replaceChildren(b, document.createTextNode(" · các cột khác tạm ẩn, không mất gì."), btn);
      if (c.getBoundingClientRect().top < 0) main.scrollIntoView({ block: "start" });
    }
    graphSize(c && key(c) === "graph");
    window.dispatchEvent(new Event("resize"));  // app.js re-measures the chat height
  }

  // the graph already spans the page, so widening it means drawing it at a readable size (scrolls sideways),
  // centred on the node that waits; un-zoomed, the fit / "Phóng to" choice of app.js comes back
  function graphSize(big) {
    const pre = document.querySelector("#graph pre:is(.mermaid,.diagram)"), svg = pre && pre.querySelector("svg");
    if (!svg || !svg.viewBox || !svg.viewBox.baseVal) return;
    if (big) {
      if (!("w" in svg.dataset)) { svg.dataset.w = svg.style.width; svg.dataset.mw = svg.style.maxWidth; }
      svg.classList.remove("fitted");
      svg.style.maxWidth = "none";
      svg.style.width = Math.max(900, Math.round(svg.viewBox.baseVal.width * 0.8)) + "px";
      const here = svg.querySelector("g.node.here");
      if (here) {
        const r = here.getBoundingClientRect(), box = pre.getBoundingClientRect();
        pre.scrollLeft += r.left + r.width / 2 - (box.left + pre.clientWidth / 2);
      }
    } else if ("w" in svg.dataset) {
      svg.style.width = svg.dataset.w; svg.style.maxWidth = svg.dataset.mw;
      delete svg.dataset.w; delete svg.dataset.mw;
      window.dispatchEvent(new Event("review-map"));
    }
  }

  // Presentation and F are mutually exclusive. Keep the ordinary graph preferences intact.
  const present = document.getElementById("present-toggle");
  const manage = document.getElementById("manage-toggle");
  function presenting() { return document.body.dataset.mode === "present"; }
  const brief = main.querySelector(".col-chat > .brief");
  const wideStage = matchMedia("(min-width:900px)");
  function placeBrief() {
    if (!brief) return;
    const region = presenting() ? (wideStage.matches ? "ctx" : "work") : "chat";
    (document.getElementById("col-" + region) || byNum(3)).append(brief);
  }
  wideStage.addEventListener("change", placeBrief);
  function setPresentation(on) {
    if (on && main.dataset.zoom) zoom(null);
    if (on) document.body.dataset.mode = "present";
    else delete document.body.dataset.mode;
    placeBrief();
    present.setAttribute("aria-pressed", String(on));
    manage.setAttribute("aria-pressed", String(!on));
    if (on) document.getElementById("graph-box").open = true;
    try { sessionStorage.setItem("nippo.present", on ? "1" : "0"); } catch (e) { /* storage off */ }
    window.dispatchEvent(new Event("review-layout"));
  }
  present.parentElement.hidden = false;
  [present, manage].forEach(button => button.addEventListener("click", () => {
    if ((button === present) === presenting() && !main.dataset.zoom) return;
    if (main.dataset.zoom) zoom(null);
    setPresentation(button === present);
    window.scrollTo({ top: 0, behavior: "instant" });
  }));

  // A fragment can cross from a zoomed region into a hidden one.
  main.addEventListener("reveal-region", event => {
    const col = colOf(event.target);
    if (main.dataset.zoom && col && !col.classList.contains("zoomed")) zoom(null);
  });

  // a reload (every button posts and reloads) keeps the widened column for this tab
  try {
    if (sessionStorage.getItem("nippo.present") === "1") setPresentation(true);
    const saved = window.sessionStorage.getItem(KEY), c = saved && document.getElementById("col-" + saved);
    if (c && !presenting()) zoom(c, false);
    if (c && !presenting() && saved === "graph") {  // mermaid draws after load and app.js then sets the fit size: widen after that
      let tries = 0;
      const wait = function () {
        const fit = document.getElementById("graph-fit");
        if (fit && !fit.hidden) graphSize(main.dataset.zoom === "graph"); else if (++tries < 50) setTimeout(wait, 200);
      };
      wait();
    }
  } catch (e) { /* storage off */ }

  document.addEventListener("keydown", function (e) {
    if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.altKey || e.ctrlKey || e.metaKey) return;
    if (document.querySelector("dialog[open]")) return;  // a reminder dialog has the keys (Esc closes it, Tab stays inside)
    const a = document.activeElement;
    const free = !a || a === document.body || a === document.documentElement;
    const onCol = !free && a.parentElement === main && a.classList.contains("col");
    const inCol = colOf(a);
    if (e.key === "Escape") {
      if (inCol && !onCol) { e.preventDefault(); focusCol(inCol); return; }  // out of a control, back to its column
      if (main.dataset.zoom) { e.preventDefault(); const z = main.querySelector(".col.zoomed"); zoom(null); focusCol(z); }
      return;
    }
    if (typing(a)) return;
    if (e.key === "Tab" && (onCol || free)) {
      const list = ordered();
      if (!list.length) return;
      const i = onCol ? list.indexOf(a) : -1;
      if (e.shiftKey && i === 0) return;  // Shift+Tab from the first column: on to the top bar, as the browser does
      e.preventDefault();
      focusCol(list[(i + (e.shiftKey ? -1 : 1) + list.length) % list.length]);
      return;
    }
    if (e.key === "Enter" && onCol) { e.preventDefault(); enter(a); return; }
    if (e.shiftKey) return;
    if (/^[1-4]$/.test(e.key)) {
      const n = parseInt(e.key, 10), c = byNum(n);
      e.preventDefault();
      if (!c) {  // e.g. 1 or 2 while the agent runs: say why nothing moved instead of doing nothing
        const want = Object.keys(NUM).filter(function (k) { return NUM[k] === n; })[0];
        const b = document.createElement("b");
        b.textContent = (NAMES[want] || "Cột " + n) + " chưa có ở bước này";
        say([b, " — có: "].concat(nums().split(" ").map(kbd)), 2600);
        return;
      }
      if (main.dataset.zoom && !c.classList.contains("zoomed")) zoom(c);
      focusCol(c);
      return;
    }
    if (e.key === "f" || e.key === "F") {
      e.preventDefault();
      if (main.dataset.zoom) { const z = main.querySelector(".col.zoomed"); zoom(null); focusCol(z); return; }
      const c = inCol || last || document.getElementById("col-work") || all()[0];
      zoom(c);
      focusCol(c);
    }
  });
  document.addEventListener("focusin", function (e) { const c = colOf(e.target); if (c) last = c; });

  // the top bar says the keys exist (a button that shows them)
  const top = document.querySelector("header.top");
  if (top) {
    // A very long brief must remain reachable by page scrolling.
    const rail = byNum(3);
    function fitRail() {
      const height = getComputedStyle(top).position === "sticky" ? top.offsetHeight : 0;
      main.style.setProperty("--review-top", height + "px");
      if (!rail) return;
      const briefHeight = brief && brief.parentElement === rail ? brief.offsetHeight + 16 : 0;
      const minChat = parseFloat(getComputedStyle(rail.querySelector(".chat")).minHeight) || 0;
      rail.classList.toggle("tall", height + 24 + minChat + briefHeight > innerHeight);
    }
    window.addEventListener("resize", fitRail);
    window.addEventListener("review-layout", fitRail);
    const measure = new ResizeObserver(fitRail);
    measure.observe(top);
    if (brief) measure.observe(brief);
    const b = document.createElement("button");
    b.type = "button";
    b.className = "theme keys";
    b.textContent = "⌨ Phím";
    b.title = "Tab: đổi cột · Enter: vào cột · Esc: ra · F: phóng to cột · 1 Tổng quan & nhật ký · 2 Việc cần làm · 3 Nói với agent · 4 Đồ thị & checkpoint";
    b.addEventListener("click", function () {
      say([kbd("Tab"), " đổi cột · ", kbd("Enter"), " vào cột · ", kbd("Esc"), " ra cột · ", kbd("F"), " phóng to / thu về · ",
        kbd("1"), " " + NAMES.ctx + " ", kbd("2"), " " + NAMES.work + " ", kbd("3"), " " + NAMES.chat + " ", kbd("4"), " " + NAMES.graph], 6000);
    });
    const theme = document.getElementById("theme-toggle");
    top.insertBefore(b, theme || null);
  }
})();

(function () {
  "use strict";
  const menu = document.querySelector(".inspect-menu");
  if (!menu) return;
  const box = document.getElementById("graph-box");
  const jump = document.querySelector(".inspect-link");
  document.querySelector(".runbar").append(jump);
  jump.hidden = menu.hidden = false;
  function choose(view) {
    box.dataset.view = view;
    menu.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
    box.querySelectorAll(".inspect-panel").forEach(p => {
      p.hidden = p.dataset.panel !== view;
      if (!p.hidden && p.querySelector("details")) p.querySelector("details").open = true;
    });
    if (view === "map") window.dispatchEvent(new Event("review-map"));
  }
  menu.addEventListener("click", e => {
    if (e.target.matches("button")) choose(e.target.dataset.view);
  });
  jump.addEventListener("click", () => {
    box.open = true;
    choose("route");
    document.getElementById("col-graph").scrollIntoView({ block: "start" });
    menu.querySelector("button").focus({ preventScroll: true });
  });
  window.addEventListener("review-layout", () => choose("route"));
  choose("route");
})();

// On phones, put supporting counts inside the existing activity disclosure.
(function () {
  const phone = matchMedia("(max-width:600px)");
  document.querySelectorAll(".daily-counts").forEach(counts => {
    const details = counts.parentElement.querySelector(".daily-details details");
    const secondary = Array.from(counts.querySelectorAll("span")).slice(1);
    const compact = document.createElement("div");
    compact.className = "daily-breakdown";
    details.querySelector("summary").after(compact);
    function arrange() {
      (phone.matches ? compact : counts).append(...secondary);
    }
    phone.addEventListener("change", arrange);
    arrange();
  });
})();

// Local filters never change review scope, recipients or the journal window.
(function () {
  "use strict";
  const panel = document.querySelector(".actions");
  const rows = Array.from(panel?.querySelectorAll("tr[data-window]") || []);
  if (!rows.length) return;
  const mobile = matchMedia("(max-width:960px)");
  const quick = panel.querySelector(".quick-filter");
  const result = panel.querySelector(".filter-result");
  const more = panel.querySelector(".more-work");
  const all = panel.querySelector("#due-all");
  let rule = "", expanded = false;
  quick.hidden = false;
  panel.classList.add("enhanced");

  function render() {
    const due = panel.querySelector('[name="deadline"]:checked')?.value || "all";
    const limited = mobile.matches && !expanded && !panel.closest(".zoomed");
    let count = 0;
    const totals = new Map();
    for (const row of rows) {
      const match = (due === "all" || row.dataset.window === due) &&
        (!rule || row.dataset.flags.split(" ").includes(rule));
      if (match) {
        count++;
        totals.set(row.parentElement, (totals.get(row.parentElement) || 0) + 1);
      }
      row.hidden = !match || (limited && count > 5);
    }
    panel.querySelectorAll(".grp").forEach(group => {
      const n = group.parentElement.querySelectorAll("tr[data-window]:not([hidden])").length;
      group.hidden = !n;
      group.querySelector("b").textContent = totals.get(group.parentElement) || 0;
    });
    quick.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.rule === rule)));
    result.hidden = !rule && due === "all";
    result.querySelector("output").textContent = count + "/" + rows.length + " ticket";
    panel.querySelector(".action-list").hidden = !count;
    panel.querySelector(".action-empty").hidden = !!count;
    more.hidden = !limited || count <= 5;
    if (!more.hidden) more.textContent = "Xem thêm " + (count - 5) + " việc";
  }

  function reset() {
    if (all) all.checked = true;
    rule = "";
    expanded = false;
    render();
  }
  quick.addEventListener("click", event => {
    const button = event.target.closest("button");
    if (!button) return;
    rule = button.dataset.rule;
    expanded = false;
    render();
  });
  panel.querySelector(".deadline-chips")?.addEventListener("change", () => { expanded = false; render(); });
  result.querySelector("button").addEventListener("click", () => { reset(); quick.querySelector("button").focus(); });
  more.addEventListener("click", () => {
    expanded = true;
    render();
    rows.filter(row => !row.hidden)[5]?.querySelector("summary")?.focus();
  });
  panel.addEventListener("reveal-region", event => {
    if (!event.target.hidden) return;
    expanded = true;
    render();
    if (event.target.hidden) { reset(); expanded = true; render(); }
  });
  mobile.addEventListener("change", render);
  new MutationObserver(render).observe(panel.closest(".col"), {attributes:true, attributeFilter:["class"]});
  render();
})();

// Open all enclosing disclosures before native fragment navigation.
(function () {
  function reveal(hash) {
    if (!/^#(ev|act)-/.test(hash)) return;
    const target = document.getElementById(hash.slice(1));
    target?.dispatchEvent(new Event("reveal-region", {bubbles:true}));
    const view = target?.closest(".daily-views > div");
    if (view) view.previousElementSibling.previousElementSibling.checked = true;
    for (let d = target?.closest("details"); d; d = d.parentElement?.closest("details")) {
      d.open = true;
    }
    return target;
  }
  document.addEventListener("click", event => {
    const link = event.target.closest('a[href^="#ev-"], a[href^="#act-"]');
    if (link) reveal(link.hash);
  });
  function followHash() {
    reveal(location.hash)?.scrollIntoView({block: "nearest"});
  }
  window.addEventListener("hashchange", followHash);
  followHash();
})();
