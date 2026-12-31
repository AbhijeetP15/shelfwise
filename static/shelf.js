(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const plain = s => s.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase()
    .replace(/['’]/g, "").replace(/[^a-z0-9]+/g, " ").trim();

  // ---------- Real covers ----------
  // Ask Open Library about each ISBN, and only use its cover when the title and
  // author match ours. Otherwise the drawn cover stays.
  const KEY = "shelfwise-covers-1";
  let known = {};
  try { known = JSON.parse(localStorage.getItem(KEY)) || {}; } catch {}

  const samePrefix = (a, b) => a === b || a.startsWith(b + " ") || b.startsWith(a + " ");
  function matches(el, found) {
    const authors = (found.authors || []).map(a => plain(a.name || ""));
    const surname = plain(el.dataset.author).split(" ").pop();
    return samePrefix(plain(el.dataset.title), plain(found.title || "")) &&
      (!authors.length || authors.some(a => a.split(" ").includes(surname)));
  }
  function show(el, url) {
    const img = new Image();
    img.alt = "";
    img.onload = () => { if (img.naturalWidth > 20) el.append(img); };
    img.src = url;
  }
  async function loadCovers(els) {
    const ask = [];
    for (const el of els) {
      const id = el.dataset.isbn + "|" + el.dataset.title;
      if (id in known) { if (known[id]) show(el, known[id]); }
      else if (/^[0-9Xx-]{10,17}$/.test(el.dataset.isbn)) ask.push([id, el]);
    }
    if (!ask.length) return;
    try {
      const keys = [...new Set(ask.map(([, el]) => "ISBN:" + el.dataset.isbn))].join(",");
      const res = await fetch("https://openlibrary.org/api/books?format=json&jscmd=data&bibkeys=" + encodeURIComponent(keys));
      if (!res.ok) return;
      const data = await res.json();
      for (const [id, el] of ask) {
        const found = data["ISBN:" + el.dataset.isbn];
        const url = found && found.cover && matches(el, found) ? found.cover.large || found.cover.medium : "";
        known[id] = /^https:\/\/covers\.openlibrary\.org\//.test(url) ? url : "";
        if (known[id]) show(el, known[id]);
      }
      try { localStorage.setItem(KEY, JSON.stringify(known)); } catch {}
    } catch { /* offline or blocked: the drawn covers stay */ }
  }
  loadCovers($$(".cover[data-isbn]"));

  // ---------- Turn a book by dragging it ----------
  $$(".stage").forEach(stage => {
    const tome = $(".tome", stage);
    let from = null, ry = 26, rx = 4;
    const set = () => { tome.style.setProperty("--ry", ry + "deg"); tome.style.setProperty("--rx", rx + "deg"); };
    stage.turn = (y, x = 4) => { ry = y; rx = x; set(); };
    stage.addEventListener("pointerdown", e => {
      from = [e.clientX, e.clientY, ry, rx];
      tome.classList.remove("settle");
      stage.setPointerCapture(e.pointerId);
    });
    stage.addEventListener("pointermove", e => {
      if (!from) return;
      ry = from[2] + (e.clientX - from[0]) * .6;
      rx = Math.max(-35, Math.min(35, from[3] - (e.clientY - from[1]) * .3));
      set();
    });
    const stop = () => { from = null; };
    stage.addEventListener("pointerup", stop);
    stage.addEventListener("pointercancel", stop);
  });

  $$("form[data-confirm]").forEach(f => f.addEventListener("submit", e => {
    if (!confirm(f.dataset.confirm)) e.preventDefault();
  }));

  // ---------- Names above spines ----------
  const tip = document.createElement("div");
  tip.className = "tip"; tip.hidden = true; tip.setAttribute("aria-hidden", "true");
  document.body.append(tip);
  const showTip = e => {
    const s = e.target.closest && e.target.closest(".spine");
    if (!s || e.pointerType === "touch") { tip.hidden = true; return; }
    const r = s.getBoundingClientRect();
    tip.replaceChildren(Object.assign(document.createElement("b"), { textContent: s.dataset.title }), s.dataset.author);
    tip.hidden = false;
    const half = tip.offsetWidth / 2 + 8;
    tip.style.left = Math.max(half, Math.min(innerWidth - half, r.left + r.width / 2)) + "px";
    tip.style.top = Math.max(tip.offsetHeight + 4, r.top - 20) + "px";
  };
  document.addEventListener("pointerover", showTip);
  document.addEventListener("focusin", showTip);
  addEventListener("scroll", () => { tip.hidden = true; }, { passive: true, capture: true });

  // ---------- The home shelf ----------
  const shelf = $("#shelf"), dialog = $("#pulled");
  if (!shelf || !shelf.children.length) return;
  $(".tools").hidden = false;
  let spines = $$(".spine", shelf);
  const text = new Map(spines.map(s => [s, plain(`${s.dataset.title} ${s.dataset.author} ${s.dataset.genre}`)]));

  // Put the books in a new order, with each one sliding to its place
  const by = {
    genre: (a, b) => a.dataset.genre.localeCompare(b.dataset.genre) || by.author(a, b),
    author: (a, b) => {
      const last = s => plain(s.dataset.author).split(" ").pop();
      return last(a).localeCompare(last(b)) || a.dataset.title.localeCompare(b.dataset.title);
    },
    h: (a, b) => b.dataset.h - a.dataset.h || by.genre(a, b),
  };
  let order = "genre";
  function arrange() {
    const missed = s => s.classList.contains("miss");
    const next = [...spines].sort((a, b) => missed(a) - missed(b) || by[order](a, b));
    if (next.every((s, i) => s === spines[i])) return;
    const before = new Map(spines.map(s => [s, [s.offsetLeft, s.offsetTop]]));
    spines = next;
    shelf.append(...spines);
    if (calm) return;
    const after = spines.map(s => [s.offsetLeft, s.offsetTop]);
    spines.forEach((s, i) => {
      const [x, y] = before.get(s), [nx, ny] = after[i];
      s.getAnimations().forEach(a => { if (!(a instanceof CSSTransition)) a.cancel(); });
      s.animate([{ transform: `translate(${x - nx}px,${y - ny}px)` }, { transform: getComputedStyle(s).transform }],
        { duration: 600, delay: i * 2, easing: "cubic-bezier(.3,1.1,.4,1)", fill: "backwards" });
    });
  }
  $$("[data-sort]").forEach(btn => btn.addEventListener("click", () => {
    $$("[data-sort]").forEach(b => b.setAttribute("aria-pressed", b === btn));
    order = btn.dataset.sort;
    arrange();
  }));

  // Search as you type: matches move to the front of the shelf
  const input = $("#q"), hits = $("#hits");
  let wait;
  const filter = () => {
    const words = plain(input.value).split(" ").filter(Boolean);
    let n = 0;
    for (const s of spines) {
      const hit = words.every(w => text.get(s).includes(w));
      s.classList.toggle("hit", !!words.length && hit);
      s.classList.toggle("miss", !!words.length && !hit);
      n += hit;
    }
    hits.textContent = !words.length ? "" : n ? `${n} ${n === 1 ? "book" : "books"} moved to the front` : "Nothing on the shelf matches that";
    clearTimeout(wait);
    wait = setTimeout(() => { if (n || !words.length) arrange(); }, 180);
  };
  input.addEventListener("input", filter);
  if (input.value) filter();

  // One tab stop for the shelf, arrow keys to move along it
  const focusOn = s => { spines.forEach(x => { x.tabIndex = -1; }); s.tabIndex = 0; s.focus(); };
  shelf.addEventListener("keydown", e => {
    const i = spines.indexOf(document.activeElement);
    const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: spines.length - 1 }[e.key];
    if (i < 0 || to === undefined || !spines[to]) return;
    e.preventDefault();
    focusOn(spines[to]);
  });

  // Pull a book out
  let pulled = null;
  function pull(s) {
    pulled = s;
    tip.hidden = true;
    const d = s.dataset, copies = +d.copies, tome = $(".tome", dialog), stage = $(".stage", dialog);
    ["--bg", "--fg", "--accent"].forEach(v => tome.style.setProperty(v, s.style.getPropertyValue(v)));
    const cover = document.createElement("span");
    cover.className = "cover art-" + d.art;
    Object.assign(cover.dataset, { isbn: d.isbn, title: d.title, author: d.author });
    cover.append(
      Object.assign(document.createElement("span"), { className: "cover-title" + (d.long ? " long" : ""), textContent: d.title }),
      Object.assign(document.createElement("span"), { className: "cover-author", textContent: d.author }));
    $(".front", dialog).replaceChildren(cover);
    $(".side span", dialog).textContent = d.title;
    $("#p-title").textContent = d.title;
    $(".by", dialog).textContent = d.author;
    const genre = $(".genre", dialog);
    genre.textContent = d.genre;
    genre.href = "/books?genre=" + encodeURIComponent(d.genre);
    const stock = $(".stock", dialog);
    stock.textContent = copies ? `${copies} left` : "Unavailable";
    stock.className = "stock" + (copies ? copies <= 2 ? " low" : "" : " none");
    $$("[data-href]", dialog).forEach(a => { a.href = a.dataset.href + d.id; });
    $$("[data-action]", dialog).forEach(f => { f.action = f.dataset.action + d.id; });
    $$("[data-next]", dialog).forEach(i => { i.value = i.dataset.next + d.id; });
    const borrow = $(".borrow", dialog);
    if (borrow) {
      borrow.dataset.label ||= borrow.textContent;
      borrow.disabled = !copies;
      borrow.textContent = copies ? borrow.dataset.label : "Every copy is out";
    }
    s.classList.add("out");
    tome.classList.remove("settle");
    stage.turn(calm ? 26 : 90, calm ? 4 : 0);        // spine first, as it sat on the shelf
    dialog.showModal();
    loadCovers([cover]);
    if (!calm) requestAnimationFrame(() => requestAnimationFrame(() => { tome.classList.add("settle"); stage.turn(26); }));
  }
  shelf.addEventListener("click", e => {
    const s = e.target.closest(".spine");
    if (!s || e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    pull(s);
  });
  dialog.addEventListener("click", e => { if (e.target === dialog) dialog.close(); });
  $(".close", dialog).addEventListener("click", () => dialog.close());
  dialog.addEventListener("close", () => { if (pulled) { pulled.classList.remove("out"); focusOn(pulled); tip.hidden = true; } });

  $("#surprise").addEventListener("click", () => {
    const visible = spines.filter(s => !s.classList.contains("miss") && +s.dataset.copies);
    if (!visible.length) return;
    const s = visible[Math.floor(Math.random() * visible.length)];
    s.scrollIntoView({ block: "center", inline: "center", behavior: calm ? "auto" : "smooth" });
    setTimeout(() => pull(s), calm ? 0 : 450);
  });
})();
