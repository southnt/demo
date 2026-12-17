// Runs only on this machine: draws the graph with the vendored mermaid.min.js, then adds node tooltips,
// report tabs (vi / ja, Vietnamese open at load), copy buttons and the raw-markdown view. Without JS the page still shows everything.
(function () {
  "use strict";

  // ---- graph: tooltip per node, text read from the "Mỗi node làm gì" list the server printed ----
  const help = {};
  document.querySelectorAll("#node-help dt[data-node]").forEach(function (dt) {
    const st = dt.querySelector(".st");
    help[dt.dataset.node] = { text: dt.nextElementSibling ? dt.nextElementSibling.textContent : "", st: st ? st.textContent : "" };
  });
  let tip = null;

  // Under the node (in the left-to-right strip the next nodes sit to its right), else above it.
  function place(r) {
    const gap = 8, w = tip.offsetWidth, h = tip.offsetHeight, W = window.innerWidth, H = window.innerHeight;
    let left = r.left, top = r.bottom + gap;
    if (top + h > H - gap) top = r.top - h - gap;
    tip.style.left = Math.max(gap, Math.min(left, W - w - gap)) + "px";
    tip.style.top = Math.max(gap, Math.min(top, H - h - gap)) + "px";
  }

  function show(name, g) {
    if (viewer && window.matchMedia("(max-width: 700px), (hover: none)").matches) return;
    const h = help[name];
    if (!h) return;
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "tip";
      tip.setAttribute("role", "tooltip");
      document.body.appendChild(tip);
    }
    const title = document.createElement("b");
    title.textContent = name;
    tip.replaceChildren(title, document.createTextNode(h.text));
    if (h.st) {
      const s = document.createElement("span");
      s.className = "st";
      s.textContent = h.st;
      tip.appendChild(s);
    }
    tip.hidden = false;
    place(g.getBoundingClientRect());
  }

  function hide() { if (tip) tip.hidden = true; }

  const viewer = document.getElementById("viewer");
  function openViewer(title, ...items) {
    viewer.querySelector("h2").textContent = title;
    viewer.querySelector(".viewer-body").replaceChildren(...items);
    viewer.showModal();
    viewer.scrollTop = 0;
    hide();
  }
  if (viewer) {
    viewer.querySelector("button").addEventListener("click", () => viewer.close());
    viewer.addEventListener("close", () => {
      if (viewer.open) return; // A queued close may arrive after the next node opens.
      viewer.querySelector(".viewer-body").replaceChildren();
      hide();
    });
    const log = document.querySelector(".chat ol.log");
    if (log) {
      const scroll = log.closest(".scrollbox");
      const showMore = () => scroll.classList.toggle("more-below",
        scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight > 3);
      scroll.addEventListener("scroll", showMore, {passive:true});
      if (window.ResizeObserver) {
        const watcher = new ResizeObserver(showMore);
        watcher.observe(scroll);
        watcher.observe(log);
      }
      showMore();
      const expand = document.createElement("button");
      expand.type = "button";
      expand.textContent = "Đọc rộng ↗";
      expand.className = "read-chat";
      log.closest(".chat").querySelector("h2").append(expand);
      expand.addEventListener("click", () => {
        const copy = log.cloneNode(true);
        openViewer("Hội thoại", copy);
        copy.lastElementChild.scrollIntoView({block:"start"});
        viewer.scrollTop = Math.max(0, viewer.scrollTop - 70);
      });
    }
  }

  window.addEventListener("resize", hide);
  document.addEventListener("scroll", hide, true);

  function wire() {
    document.querySelectorAll("pre:is(.mermaid,.diagram) svg g.node").forEach(function (g) {
      const m = /flowchart-(.+)-\d+$/.exec(g.id);
      const name = m && m[1];
      if (!name || !help[name]) return;
      g.setAttribute("tabindex", "0");
      g.setAttribute("aria-label", name + ": " + help[name].text);
      if (viewer) {
        g.setAttribute("role", "button");
        g.setAttribute("aria-haspopup", "dialog");
        const inspect = () => {
          const text = document.createElement("p");
          text.textContent = help[name].text;
          const status = document.createElement("strong");
          const actor = document.querySelector(".actors [data-actor='" + g.dataset.actor + "']");
          status.textContent = [actor && actor.textContent, help[name].st].filter(Boolean).join(" · ");
          const tpl = document.getElementById("trace-" + name);
          openViewer(name, status, text, tpl ? tpl.content.cloneNode(true) : "Chưa có lần hoàn thành trên nhánh này.");
        };
        g.addEventListener("click", inspect);
        g.addEventListener("keydown", e => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            inspect();
          }
        });
      }
      g.addEventListener("mouseenter", function () { show(name, g); });
      g.addEventListener("mouseleave", hide);
      g.addEventListener("focus", function () { show(name, g); });
      g.addEventListener("blur", hide);
    });
  }
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") hide(); });

  if (document.querySelector("pre.diagram")) {
    wire();
    graphPref();
  } else if (window.mermaid) {
    // the server draws a left-to-right strip; on a narrow screen it would shrink to unreadable, so draw top-down
    if (window.matchMedia("(max-width: 900px)").matches) {
      document.querySelectorAll("pre.mermaid").forEach(function (p) { p.textContent = p.textContent.replace("graph LR;", "graph TD;"); });
    }
    // the review page sets its own face in --font; mermaid measures labels when it draws, so wait for the font first
    const face = getComputedStyle(document.body).getPropertyValue("--font").trim();
    mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: "neutral",
      themeVariables: { fontSize: face ? "13px" : "15px", fontFamily: face || "system-ui, sans-serif" } });
    const fontsReady = document.fonts && face ? document.fonts.ready : Promise.resolve();
    fontsReady.then(function () { return mermaid.run({ querySelector: "pre.mermaid" }); }).then(wire).then(graphPref);
  }

  // ---- approval forms: ask before cancelling, and show that a press is being processed ----
  const decide = document.querySelectorAll('form[action="/decide"]');
  let busy = false;
  document.querySelectorAll("button[data-confirm]").forEach(function (b) {
    b.addEventListener("click", function (e) { if (!window.confirm(b.dataset.confirm)) e.preventDefault(); });
  });
  decide.forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (busy) { e.preventDefault(); return; }
      busy = true;
      if (e.submitter) e.submitter.textContent = "Đang xử lý…";
      // Disable only after the browser has read the form: a disabled button would drop its action=… value.
      setTimeout(function () {
        decide.forEach(function (g) { g.querySelectorAll("button").forEach(function (b) { b.disabled = true; }); });
      }, 0);
    });
  });

  // ---- a run started by the ▶ button: update only the progress line, reload once when it ends ----
  // (a full-page refresh redrew the graph every few seconds and the page flickered)
  const job = document.getElementById("job");
  if (job && window.fetch) {
    const step = job.querySelector(".step"), el = job.querySelector(".el"), slow = job.querySelector(".slow");
    const ago = function (sec) {  // same text as web.py _ago
      const m = Math.floor(sec / 60), s = sec % 60;
      return m ? m + " phút " + String(s).padStart(2, "0") + " giây" : s + " giây";
    };
    // the graph is drawn once; each poll only moves the "ran" / "here" classes (mermaid's own classDef colours)
    const paint = function (s) {
      const ran = s.ran || [], here = s.here || "";
      if (!here && !ran.length) return;
      document.querySelectorAll("pre:is(.mermaid,.diagram) svg g.node").forEach(function (g) {
        const m = /flowchart-(.+)-\d+$/.exec(g.id);
        const name = m && m[1];
        if (!name) return;
        g.classList.toggle("here", name === here);
        if (name === here && !g.classList.contains("tracking")) {
          const pre = g.closest("pre");
          const r = g.getBoundingClientRect(), box = pre.getBoundingClientRect();
          pre.scrollLeft += r.left + r.width / 2 - box.left - pre.clientWidth / 2;
          pre.scrollTop += r.top + r.height / 2 - box.top - pre.clientHeight / 2;
        }
        g.classList.toggle("tracking", name === here);
        if (name === here) g.classList.remove("ran");
        else if (ran.indexOf(name) >= 0) g.classList.add("ran");
      });
    };
    const poll = function () {
      fetch(job.dataset.status || "/status?date=" + encodeURIComponent(job.dataset.day), { cache: "no-store", credentials: "same-origin" })
        .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
        .then(function (s) {
          if (!s.running) { window.location.reload(); return; }
          paint(s);
          livePath(s);
          if (step.textContent !== s.step) step.textContent = s.step;  // unchanged text: no new announcement
          el.textContent = "đã chạy " + ago(s.elapsed);
          slow.hidden = s.idle <= 120;  // web.py SLOW
          setTimeout(poll, every);
        })
        .catch(function () { el.textContent = "mất kết nối với server, đang thử lại…"; setTimeout(poll, 5000); });
    };
    // /review: each node lights up as it runs (one small JSON per poll; the server is local)
    const every = (job.dataset.status || "").indexOf("/review") === 0 ? 500 : 1500;
    const livePath = function (s) {
      const bar = document.querySelector(".rv .runbar");
      if (!bar || !(s.ran || []).length && !s.here) return;
      let ol = bar.querySelector("ol.path.live");
      if (!ol) {
        ol = document.createElement("ol");
        ol.className = "path live";
        ol.setAttribute("aria-label", "Đang chạy qua");
        const pill = bar.querySelector("#pill");
        if (pill && pill.nextSibling) bar.insertBefore(ol, pill.nextSibling); else bar.appendChild(ol);
      }
      const items = (s.ran || []).map(function (n, i) {
        const t = (s.took || [])[i], k = (s.marks || [])[i];
        const mark = k === "err" ? "✗" : k === "pause" ? "⏸" : "✓";
        return { cls: k === "err" ? "err" : "ran", mark: mark, name: n, t: typeof t === "number" ? t.toFixed(1) + "s" : "" };
      });
      if (s.here) items.push({ cls: "here", mark: "⏳", name: s.here, t: "" });
      const key = JSON.stringify(items);
      if (ol.dataset.key === key) return;  // nothing new: no DOM churn
      ol.dataset.key = key;
      ol.textContent = "";
      items.forEach(function (it) {
        const li = document.createElement("li"), code = document.createElement("code");
        li.className = it.cls;
        code.textContent = it.name;
        li.append(it.mark + " ", code);
        if (it.t) { const sm = document.createElement("small"); sm.textContent = " " + it.t; li.append(sm); }
        ol.appendChild(li);
      });
    };
    setTimeout(poll, every);
  }

  // ---- /review: graph open / collapsed is remembered (mermaid must draw while open, so close it after drawing) ----
  function graphPref() {
    const box = document.getElementById("graph-box");
    if (!box) return;
    let saved = null;
    try { saved = window.localStorage.getItem("nippo.graph"); } catch (e) { /* storage off: always open */ }
    let workOpen = saved !== "closed" || !!box.dataset.keep;
    function restore() { box.open = presenting() || workOpen; }
    restore();
    window.addEventListener("review-layout", restore);
    zoom();
    box.addEventListener("toggle", function () {
      if (presenting()) return;
      workOpen = box.open;
      try { window.localStorage.setItem("nippo.graph", box.open ? "open" : "closed"); } catch (e) { /* ignore */ }
    });
  }
  if (!window.mermaid && !document.querySelector("pre.diagram")) graphPref();

  // Fit the complete graph, or zoom and centre on the node waiting for input.
  function presenting() { return document.body.dataset.mode === "present"; }
  function zoom() {
    const pre = document.querySelector("#graph pre:is(.mermaid,.diagram)"), svg = pre && pre.querySelector("svg");
    const btn = document.getElementById("graph-fit");
    if (!svg || !btn) return;
    const w = svg.viewBox.baseVal.width;
    let fit = true, presentationFit = true;
    try { fit = window.localStorage.getItem("nippo.graphfit") !== "0"; } catch (e) { /* default */ }
    function apply() {
      const fitted = presenting() ? presentationFit : fit;
      const natural = pre.classList.contains("diagram") ? Math.max(1050, pre.clientWidth * 1.5) : w;
      svg.classList.toggle("fitted", fitted);
      svg.style.maxWidth = fitted ? (pre.classList.contains("diagram") ? "100%" : w + "px") : "none";
      svg.style.width = fitted ? "100%" : Math.round(natural * (presenting() ? 1 : 0.8)) + "px";
      btn.textContent = fitted ? "Phóng to (chữ dễ đọc)" : "Thu vừa khung";
      const here = svg.querySelector("g.node.here");
      if (here && (!fitted || pre.scrollWidth > pre.clientWidth)) {
        const r = here.getBoundingClientRect(), box = pre.getBoundingClientRect();
        pre.scrollLeft += r.left + r.width / 2 - (box.left + pre.clientWidth / 2);
        if (presenting()) pre.scrollTop += r.top + r.height / 2 - (box.top + pre.clientHeight / 2);
      }
    }
    window.addEventListener("review-map", apply);
    btn.hidden = false;
    btn.addEventListener("click", function () {
      if (presenting()) presentationFit = !presentationFit;
      else {
        fit = !fit;
        try { window.localStorage.setItem("nippo.graphfit", fit ? "1" : "0"); } catch (e) { /* ignore */ }
      }
      apply();
    });
    window.addEventListener("review-layout", function () { presentationFit = true; apply(); });
    if (window.ResizeObserver) new ResizeObserver(function () {
      if (presenting() && pre.clientWidth) apply();
    }).observe(pre);
    apply();
  }

  // run picker: open the chosen run at once (the "Mở" button stays for no-JS)
  const pick = document.querySelector("form.pickrun select");
  if (pick) pick.addEventListener("change", function () { pick.form.submit(); });

  // chat: as tall as the space left under its top edge, so the confirm card and the composer stay on screen
  // (sticky at 12px once scrolled; before that it starts under the header). CSS falls back to 160px.
  const chat = document.querySelector(".rv .chat");
  if (chat) {
    let queued = false;
    const fitChat = function () {
      queued = false;
      const top = Math.max(12, Math.round(chat.getBoundingClientRect().top));
      document.documentElement.style.setProperty("--chat-top", top + "px");
      if (presenting()) {
        const main = document.getElementById("cols");
        main.style.setProperty("--stage-height", Math.floor(window.innerHeight - main.offsetTop - 12) + "px");
      }
    };
    const later = function () { if (!queued) { queued = true; window.requestAnimationFrame(fitChat); } };
    window.addEventListener("scroll", later, { passive: true });
    window.addEventListener("resize", later);
    window.addEventListener("review-layout", fitChat);
    // opening a <details> (state diff, summary, graph) moves the chat without a scroll: measure again
    document.addEventListener("toggle", later, true);
    if (window.ResizeObserver) new ResizeObserver(later).observe(document.querySelector(".rv main.rv") || document.body);
    fitChat();
    // Only once per rendered conversation. Resizing must not undo manual scrolling.
    const startReading = function () {
      // Switching from stacked columns to the presentation grid can move the browser's scroll anchor.
      if (presenting() && window.innerWidth >= 900) window.scrollTo({ top: 0, behavior: "instant" });
      fitChat();
      const log = chat.querySelector(".scrollbox");
      const newest = log && log.querySelector(".log > li:last-child");
      if (newest) {
        // offsetTop ignores the entrance animation. The scrollbox is the offset parent.
        const top = newest.offsetHeight > log.clientHeight ? newest.offsetTop : log.scrollHeight;
        log.scrollTo({ top: top, behavior: "instant" });
      }
      const confirm = chat.querySelector(".ask.confirm");
      if (confirm && confirm.getBoundingClientRect().bottom > window.innerHeight) {
        confirm.scrollIntoView({ block: "nearest", behavior: "instant" });
      }
    };
    // The theme switch and column controls finish building the header at DOMContentLoaded.
    // On a phone that can add a whole row above the confirmation card.
    function chatReady() {
      (document.fonts ? document.fonts.ready : Promise.resolve()).then(function () {
        window.requestAnimationFrame(startReading);
        window.addEventListener("review-layout", startReading);
      });
    }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", chatReady, { once: true });
    else chatReady();
  }

  // chat: Enter sends, Shift+Enter is a new line; an IME (Japanese) uses Enter to confirm a word, so not while composing
  document.querySelectorAll(".rv .chat form.say textarea").forEach(function (ta) {
    ta.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
      e.preventDefault();
      if (ta.value.trim() && ta.form.requestSubmit) ta.form.requestSubmit();
    });
  });

  // reminder dialogs (one per ticket that may be reminded, opened by its "✉ Nhắc" button): a Vietnamese and a Japanese
  // box, one switch. Edits not yet sent survive a chat question, a scope change or a reload of this tab (sessionStorage,
  // keyed run|ticket|lang, and run|ticket|lang for the switch); a ticket shown as sent clears its keys.
  const store = {
    get: function (k) { try { return window.sessionStorage.getItem("nippo.rm." + k); } catch (e) { return null; } },
    set: function (k, v) { try { if (v === null) window.sessionStorage.removeItem("nippo.rm." + k); else window.sessionStorage.setItem("nippo.rm." + k, v); } catch (e) { /* storage off */ } },
  };
  document.querySelectorAll(".nudge.sent[data-key]").forEach(function (c) {
    ["vi", "ja", "lang"].forEach(function (x) { store.set(c.dataset.key + "|" + x, null); });
  });
  document.querySelectorAll("dialog.rm-dlg").forEach(function (dlg) {
    const form = dlg.querySelector("form.rm"), count = dlg.querySelector("output.count");
    const boxes = Array.from(dlg.querySelectorAll("textarea[data-lang]"));
    const radios = Array.from(dlg.querySelectorAll('input[name="lang"]'));
    const sk = boxes.length ? boxes[0].dataset.key : "";
    let opener = null;
    const box = function () { const r = radios.find(function (x) { return x.checked; }); return boxes.find(function (b) { return r && b.dataset.lang === r.value; }) || boxes[0]; };
    const show = function () {
      const cur = box();
      boxes.forEach(function (b) { b.hidden = b !== cur; });
      if (count) count.textContent = cur.value.length + "/4000 · ";
      return cur;
    };
    boxes.forEach(function (b) {
      const orig = b.value, k = sk + "|" + b.dataset.lang, kept = store.get(k);
      if (kept !== null && kept !== orig) { b.value = kept; b.classList.add("edited"); }
      b.addEventListener("input", function () {
        b.classList.toggle("edited", b.value !== orig);
        store.set(k, b.value === orig ? null : b.value);
        show();
      });
    });
    const lang = store.get(sk + "|lang");
    radios.forEach(function (r) {
      if (lang && r.value === lang) r.checked = true;
      r.addEventListener("change", function () { store.set(sk + "|lang", r.value); show().focus(); });
    });
    show();
    dlg.querySelector("[data-close]").addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("click", function (e) { if (e.target === dlg) dlg.close(); });  // a click on the backdrop
    dlg.addEventListener("close", function () { if (opener) opener.focus(); });
    document.querySelectorAll('.rm-open[data-dlg="' + dlg.id + '"]').forEach(function (btn) {
      btn.addEventListener("click", function () {
        opener = btn;
        dlg.showModal();
        const cur = show();
        cur.focus();
        cur.setSelectionRange(0, 0);
        cur.scrollTop = 0;
      });
    });
    form.addEventListener("submit", function () { show(); });
  });

  // /review forms: one press at a time (the agent works in the background; a second press would only be refused)
  let sent = false;
  document.querySelectorAll('form[action="/review/act"]').forEach(function (f) {
    f.addEventListener("submit", function (e) {
      if (e.defaultPrevented) return;  // e.g. the question above was answered "Cancel"
      if (sent) { e.preventDefault(); return; }
      sent = true;
      if (e.submitter && e.submitter.tagName === "BUTTON" && !e.submitter.classList.contains("chip")) e.submitter.textContent = "Đang gửi…";
      // disable after the browser has read the form: a disabled button would drop its action=… value
      setTimeout(function () { document.querySelectorAll('form[action="/review/act"] button').forEach(function (b) { b.disabled = true; }); }, 0);
    });
  });
  window.addEventListener("pageshow", function (e) {  // back/forward cache: a restored page must be usable again
    if (!e.persisted) return;
    sent = false;
    document.querySelectorAll('form[action="/review/act"] button').forEach(function (b) { b.disabled = false; });
  });

  // ---- report card: Vietnamese open at load (press the open tab again to close); formatted or raw, copy ----
  const card = document.getElementById("report");
  if (!card) return;
  const panes = Array.from(card.querySelectorAll(".pane"));
  const tabs = Array.from(card.querySelectorAll("[role=tab]"));
  const rawBtn = card.querySelector("[data-act=raw]"), tools = card.querySelector(".tools");
  const first = tabs.find(function (t) { return t.dataset.tab === "vi"; }) || tabs[0];
  let lang = first ? first.dataset.tab : null, raw = false;  // null: closed, only the bar shows

  function sync() {
    panes.forEach(function (p) {
      p.hidden = p.dataset.lang !== lang;
      p.querySelector(".md").hidden = raw;
      p.querySelector(".raw").hidden = !raw;
    });
    tabs.forEach(function (t, i) {
      const on = t.dataset.tab === lang;
      t.setAttribute("aria-selected", String(on));
      t.tabIndex = on || (!lang && i === 0) ? 0 : -1;  // one tab stop for the tab list; arrows move inside it
    });
    tools.hidden = !lang;
    card.classList.toggle("closed", !lang);
    rawBtn.textContent = raw ? "Xem dạng đã định dạng" : "Xem markdown gốc";
  }

  function markdown() { return card.querySelector('.pane[data-lang="' + lang + '"] .raw').textContent; }
  function plain() { return markdown().replace(/\*\*/g, "").replace(/^#{1,4} /gm, ""); }

  async function copy(btn, text) {
    const label = btn.dataset.label || (btn.dataset.label = btn.textContent);  // not "✓ Đã copy" on a 2nd click
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (e) {  // older browsers: copy through a temporary text area
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand("copy");
      ta.remove();
    }
    btn.textContent = ok ? "✓ Đã copy" : "Không copy được";
    btn.classList.toggle("ok", ok);
    clearTimeout(btn.timer);
    btn.timer = setTimeout(function () { btn.textContent = label; btn.classList.remove("ok"); }, 1500);
  }

  card.querySelectorAll("[data-js]").forEach(function (e) { e.hidden = false; });
  tabs.forEach(function (t, i) {
    t.addEventListener("click", function () { lang = lang === t.dataset.tab ? null : t.dataset.tab; sync(); });
    t.addEventListener("keydown", function (e) {
      const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
      const j = e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : step ? (i + step + tabs.length) % tabs.length : -1;
      if (j < 0) return;
      e.preventDefault();
      lang = tabs[j].dataset.tab;
      sync();
      tabs[j].focus();
    });
  });
  rawBtn.addEventListener("click", function () { raw = !raw; sync(); });
  card.querySelector("[data-act=copy-md]").addEventListener("click", function (e) { copy(e.currentTarget, markdown()); });
  card.querySelector("[data-act=copy-text]").addEventListener("click", function (e) { copy(e.currentTarget, plain()); });
  sync();
})();
