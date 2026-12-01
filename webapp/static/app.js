/* Bandharu Mini App — vanilla JS single-page app with hash routing. */
(function () {
  "use strict";

  const tg = window.Telegram && window.Telegram.WebApp;
  const initData = (tg && tg.initData) || "";
  const view = document.getElementById("view");
  const FOLLOWME = "https://m.followme.mv/public/?pg=info&id=";
  const TZ = "Indian/Maldives";

  if (tg) {
    if (initData) document.documentElement.classList.add("tg");
    tg.ready();
    tg.expand();
    if (tg.disableVerticalSwipes) try { tg.disableVerticalSwipes(); } catch (_) {}
    tg.BackButton.onClick(() => history.length > 1 ? history.back() : go("#/home"));
  }

  // ---------------------------------------------------------------- utils
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const go = (hash) => { location.hash = hash; };
  const haptic = (kind) => { try { tg && tg.HapticFeedback && (kind === "select" ? tg.HapticFeedback.selectionChanged() : tg.HapticFeedback.notificationOccurred(kind)); } catch (_) {} };

  const fmtTime = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
  const fmtDay = new Intl.DateTimeFormat("en-GB", { timeZone: TZ, day: "numeric", month: "short" });
  const dayKey = (d) => new Intl.DateTimeFormat("en-CA", { timeZone: TZ }).format(d);

  function when(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const t = fmtTime.format(d);
    const today = dayKey(new Date());
    const y = dayKey(new Date(Date.now() - 864e5));
    const k = dayKey(d);
    if (k === today) return t;
    if (k === y) return "Yesterday " + t;
    return fmtDay.format(d) + " " + t;
  }
  function ago(iso) {
    if (!iso) return "";
    let m = Math.max(0, Math.round((Date.now() - new Date(iso)) / 60000));
    if (m < 1) return "just now";
    if (m < 60) return m + "m";
    const h = Math.floor(m / 60); m %= 60;
    if (h < 24) return h + "h" + (m ? " " + m + "m" : "");
    const d = Math.floor(h / 24);
    return d + "d" + (h % 24 ? " " + (h % 24) + "h" : "");
  }

  let toastTimer;
  function toast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2200);
  }

  async function api(path, opts = {}) {
    const res = await fetch("/api" + path, {
      method: opts.method || "GET",
      headers: Object.assign({ "X-Telegram-Init-Data": initData }, opts.body ? { "Content-Type": "application/json" } : {}),
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    let data = null;
    try { data = await res.json(); } catch (_) {}
    if (!res.ok) {
      const err = new Error((data && data.error) || "HTTP " + res.status);
      err.status = res.status; err.data = data;
      throw err;
    }
    return data;
  }

  const ERRORS = {
    limit_reached: "You've reached the limit of 20. Remove one first.",
    no_port: "Island not found.",
    no_vessel: "Vessel not found.",
  };

  // ---------------------------------------------------------------- pieces
  function statusChip(st) {
    if (!st) return "";
    if (st.state === "at_sea") return `<span class="chip sea">⛴ At sea</span>`;
    if (st.state === "in_port") return `<span class="chip port">⚓ In port</span>`;
    return `<span class="chip idle">Inactive</span>`;
  }
  function statusText(st) {
    if (!st || st.state === "unknown") return "No recent movements";
    const p = st.port ? esc(st.port.name) : "?";
    if (st.state === "at_sea") return `Left ${p} · ${ago(st.since)} ago`;
    if (st.state === "in_port") return `At ${p} · ${ago(st.since)}`;
    return `Last seen at ${p} · ${when(st.since)}`;
  }
  const vesselIcon = (type) => {
    const t = (type || "").toLowerCase();
    if (t.includes("speed")) return "🚤";
    if (t.includes("dhoni")) return "⛵";
    if (t.includes("cargo") || t.includes("barge") || t.includes("tug")) return "🚢";
    if (t.includes("ferry")) return "⛴";
    return "🛥";
  };

  function vesselRow(v, extra = "") {
    return `<a class="row" href="#/vessel/${v.id}">
      <div class="ic">${vesselIcon(v.type)}</div>
      <div class="main"><div class="t">${esc(v.name)}</div><div class="s">${statusText(v.status)}</div></div>
      <div class="end">${statusChip(v.status)}</div>${extra}</a>`;
  }
  function eventRow(e, { showPort = true, showVessel = true } = {}) {
    const arr = e.event === "arrival";
    const title = showVessel ? esc(e.vessel.name) : (arr ? "Arrived at " : "Departed ") + esc(e.port.name);
    const sub = showVessel
      ? (showPort ? `${arr ? "Arrived at" : "Departed"} ${esc(e.port.name)}` : (arr ? "Arrived" : "Departed"))
      : esc(e.vessel.type || "");
    const href = showVessel ? `#/vessel/${e.vessel.id}` : `#/port/${e.port.id}`;
    return `<a class="row" href="${href}">
      <div class="ic">${arr ? "🟢" : "🔴"}</div>
      <div class="main"><div class="t">${title}</div><div class="s">${sub}</div></div>
      <div class="end time">${when(e.time)}</div></a>`;
  }
  // "▲ 12% vs last week" badge; nothing when last week had no data.
  function delta(now, last) {
    if (!last) return "";
    const pct = Math.round(((now - last) / last) * 100);
    if (pct === 0) return `<div class="delta">same as last week</div>`;
    return `<div class="delta ${pct > 0 ? "up" : "down"}">${pct > 0 ? "▲" : "▼"} ${Math.abs(pct)}% vs last week</div>`;
  }
  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  function routeList(list, empty = "No completed trips yet") {
    if (!list || !list.length) return `<div class="card"><div class="empty">${empty}</div></div>`;
    return `<div class="card">${list.map((r) => `
      <a class="row" href="#/port/${r.to.id}"><div class="ic">🧭</div>
        <div class="main"><div class="t">${esc(r.from.name)} → ${esc(r.to.name)}</div><div class="s">usually ${esc(r.typical)}</div></div>
        <div class="end">${plural(r.trips, "trip")}</div></a>`).join("")}</div>`;
  }
  function events(list, opts) {
    if (!list || !list.length) return `<div class="card"><div class="empty">No movements yet</div></div>`;
    return `<div class="card">${list.map((e) => eventRow(e, opts)).join("")}</div>`;
  }
  const loading = (n = 3) => Array.from({ length: n }, (_, i) => `<div class="skel" style="height:${i ? 140 : 90}px;margin-bottom:10px"></div>`).join("");

  // Vertical bar chart rendered as inline SVG.
  function barChart(values, labels, { height = 120, labelEvery = 1, highlightMax = true, valueLabels = false } = {}) {
    const n = values.length;
    const W = 320, H = height, top = valueLabels ? 14 : 6, bottom = 16;
    const max = Math.max(1, ...values);
    const slot = W / n, bw = Math.max(2, slot * 0.68);
    let bars = "";
    values.forEach((v, i) => {
      const h = v ? Math.max(2, (v / max) * (H - top - bottom)) : 0;
      const x = i * slot + (slot - bw) / 2;
      const y = H - bottom - h;
      const cls = highlightMax && v === max && v > 0 ? "bar peak" : highlightMax ? "bar dim" : "bar";
      bars += `<rect class="${cls}" x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${bw.toFixed(1)}" height="${h.toFixed(1)}" rx="2"><title>${esc(labels[i])}: ${v}</title></rect>`;
      if (valueLabels && v) bars += `<text class="val" x="${(x + bw / 2).toFixed(1)}" y="${(y - 3).toFixed(1)}" text-anchor="middle">${v}</text>`;
      if (i % labelEvery === 0) bars += `<text x="${(i * slot + slot / 2).toFixed(1)}" y="${H - 3}" text-anchor="middle">${esc(labels[i])}</text>`;
    });
    return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img"><line class="grid" x1="0" x2="${W}" y1="${H - bottom + 0.5}" y2="${H - bottom + 0.5}"/>${bars}</svg>`;
  }
  const hours24 = Array.from({ length: 24 }, (_, h) => String(h).padStart(2, "0"));

  // Horizontal ranked bars; items: [{label, value, href?}]
  function rankBars(items, unit = "") {
    if (!items.length) return `<div class="card"><div class="empty">Nothing to show</div></div>`;
    const max = Math.max(1, ...items.map((i) => i.value));
    return `<div class="card"><div class="hbar">${items.map((i) => `
      ${i.href ? `<a class="lbl" href="${i.href}">${esc(i.label)}</a>` : `<div class="lbl">${esc(i.label)}</div>`}
      <div class="num">${i.value}${unit}</div>
      <div class="track"><div class="fill" style="width:${(i.value / max) * 100}%"></div></div>`).join("")}</div></div>`;
  }

  // ---------------------------------------------------------------- state
  let me = null;
  async function loadMe(force) {
    if (!me || force) me = await api("/me");
    return me;
  }
  async function setSubscribed(kind, id, on) {
    try {
      if (on) await api("/subscriptions", { method: "POST", body: { type: kind, id } });
      else await api(`/subscriptions/${kind}/${id}`, { method: "DELETE" });
      haptic("success");
      toast(on ? "Subscribed ✓" : "Removed");
      me = null;
      return true;
    } catch (e) {
      haptic("error");
      toast(ERRORS[e.message] || "Something went wrong. Try again.");
      return false;
    }
  }

  // ---------------------------------------------------------------- views
  let feedScope = "mine";

  async function viewHome() {
    const name = (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.first_name) || "";
    view.innerHTML = `<div class="page-title">${name ? "Hi " + esc(name) + " 👋" : "Bandharu Live"}</div>
      <div class="page-sub">Vessel movements across the Maldives</div>${loading()}`;
    const [ov, feed] = await Promise.all([api("/overview"), api("/feed?limit=20&scope=" + feedScope)]);
    const f = ov.fleet, t = ov.today;
    const nowH = Number(new Intl.DateTimeFormat("en-GB", { timeZone: TZ, hour: "2-digit", hourCycle: "h23" }).format(new Date()));
    const typeRows = Object.entries(f.at_sea_by_type).slice(0, 6).map(([k, v]) => ({ label: k, value: v }));

    view.innerHTML = `
      <div class="page-title">${name ? "Hi " + esc(name) + " 👋" : "Bandharu Live"}</div>
      <div class="page-sub">Updated ${when(ov.generated_at)} · ${f.total.toLocaleString()} vessels tracked</div>

      <div class="tiles">
        <div class="tile"><div class="v">${f.at_sea}</div><div class="l"><span class="dot sea"></span>At sea now</div></div>
        <div class="tile"><div class="v">${f.in_port}</div><div class="l"><span class="dot port"></span>In port now</div></div>
        <div class="tile"><div class="v">${t.trips}</div><div class="l">Trips today</div>${delta(ov.compare.today.trips, ov.compare.last_week.trips)}</div>
        <div class="tile"><div class="v">${t.active_vessels}</div><div class="l">Vessels moved today</div>${delta(ov.compare.today.vessels, ov.compare.last_week.vessels)}</div>
      </div>

      <div class="section-h">Trips by hour <small>today</small></div>
      <div class="card pad">${barChart(t.hourly_arrivals.map((v, i) => (i > nowH ? 0 : v)), hours24, { labelEvery: 3 })}</div>

      <div class="section-h">Busiest islands <small>trips today</small></div>
      ${rankBars(t.busiest_ports.map((p) => ({ label: p.name, value: p.arrivals, href: "#/port/" + p.id })))}

      <div class="section-h">Most active vessels <small>trips today</small></div>
      ${rankBars(t.most_active_vessels.map((v) => ({ label: v.name, value: v.trips, href: "#/vessel/" + v.id })))}

      <div class="section-h">Popular routes <small>today</small></div>
      ${routeList(t.routes)}

      ${typeRows.length ? `<div class="section-h">At sea by type</div>${rankBars(typeRows)}` : ""}

      <div class="section-h"><span>Activity</span></div>
      <div class="seg" id="seg"><button data-s="mine" class="${feedScope === "mine" ? "on" : ""}">My islands & vessels</button><button data-s="all" class="${feedScope === "all" ? "on" : ""}">Everywhere</button></div>
      <div style="height:8px"></div>
      <div id="feed">${renderFeed(feed)}</div>`;

    document.querySelectorAll("#seg button").forEach((b) => b.addEventListener("click", async () => {
      feedScope = b.dataset.s;
      haptic("select");
      document.querySelectorAll("#seg button").forEach((x) => x.classList.toggle("on", x === b));
      document.getElementById("feed").innerHTML = `<div class="skel" style="height:200px"></div>`;
      document.getElementById("feed").innerHTML = renderFeed(await api("/feed?limit=20&scope=" + feedScope));
    }));
  }
  function renderFeed(feed) {
    if (feed.empty_reason === "no_subscriptions") {
      return `<div class="card"><div class="empty"><div class="e">⭐</div>You're not following anything yet.<div class="btn-row"><a class="btn" href="#/explore">Find islands & vessels</a></div></div></div>`;
    }
    if (!feed.events.length) return `<div class="card"><div class="empty">No movements in the last 48 hours</div></div>`;
    return events(feed.events);
  }

  let searchTimer, lastQuery = "";
  async function viewExplore() {
    view.innerHTML = `
      <div class="page-title">Explore</div>
      <div class="page-sub">Search any island or vessel to see live status and stats</div>
      <div class="search"><input id="q" type="search" placeholder="Island or vessel name" autocomplete="off" value="${esc(lastQuery)}"></div>
      <div id="results"></div>`;
    const input = document.getElementById("q");
    const results = document.getElementById("results");
    const run = async () => {
      const q = input.value.trim();
      lastQuery = q;
      if (q.length < 2) { results.innerHTML = await exploreDefault(); return; }
      results.innerHTML = `<div class="skel" style="height:160px"></div>`;
      const r = await api("/search?q=" + encodeURIComponent(q));
      if (input.value.trim() !== q) return;
      if (!r.ports.length && !r.vessels.length) {
        results.innerHTML = `<div class="card"><div class="empty"><div class="e">🔍</div>Nothing matches “${esc(q)}”</div></div>`;
        return;
      }
      results.innerHTML =
        (r.ports.length ? `<div class="section-h">Islands</div><div class="card">${r.ports.map((p) => `
          <a class="row" href="#/port/${p.id}"><div class="ic">🏝</div><div class="main"><div class="t">${esc(p.name)}</div></div><span class="chev"></span></a>`).join("")}</div>` : "") +
        (r.vessels.length ? `<div class="section-h">Vessels</div><div class="card">${r.vessels.map((v) => vesselRow(v)).join("")}</div>` : "");
    };
    input.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(run, 250); });
    run();
  }
  async function exploreDefault() {
    const [ov, ch, pop] = await Promise.all([api("/overview"), api("/channels"), api("/popular")]);
    const types = Object.entries(ov.fleet.by_type).slice(0, 8).map(([k, v]) => ({ label: k, value: v }));
    return `
      <div class="section-h">Busiest islands <small>trips today</small></div>
      ${rankBars(ov.today.busiest_ports.map((p) => ({ label: p.name, value: p.arrivals, href: "#/port/" + p.id })))}
      ${pop.vessels.length ? `<div class="section-h">Most followed vessels</div>
        ${rankBars(pop.vessels.map((v) => ({ label: v.name, value: v.followers, href: "#/vessel/" + v.id })))}` : ""}
      ${pop.ports.length ? `<div class="section-h">Most followed islands</div>
        ${rankBars(pop.ports.map((p) => ({ label: p.name, value: p.followers, href: "#/port/" + p.id })))}` : ""}
      <div class="section-h">Fleet by type <small>${ov.fleet.total} vessels · ${ov.ports_total} islands</small></div>
      ${rankBars(types)}
      ${ch.length ? `<div class="section-h">Island channels</div><div class="card">${ch.map((c) => `
        <a class="row" href="https://t.me/${esc(c.username)}" data-tglink><div class="ic">📣</div>
          <div class="main"><div class="t">${esc(c.port.name)}</div><div class="s">@${esc(c.username)}</div></div><span class="chev"></span></a>`).join("")}</div>
        <div class="note">Channels post every arrival and departure for their island.</div>` : ""}`;
  }

  async function viewSubs() {
    view.innerHTML = `<div class="page-title">My Subscriptions</div><div class="page-sub">&nbsp;</div>${loading(2)}`;
    const m = await loadMe(true);
    const portRows = m.ports.map((p) => `
      <div class="row"><a class="row plain" style="padding:0;min-height:0" href="#/port/${p.id}">
        <div class="ic">🏝</div><div class="main"><div class="t">${esc(p.name)}</div>
        <div class="s">${plural(p.arrivals_today, "trip")} today · ${p.vessels_in_port} in port</div></div></a>
        <button class="icon-btn" data-unsub="port" data-id="${p.id}" data-name="${esc(p.name)}">Remove</button></div>`).join("");
    const vesselRows = m.vessels.map((v) => `
      <div class="row"><a class="row plain" style="padding:0;min-height:0" href="#/vessel/${v.id}">
        <div class="ic">${vesselIcon(v.type)}</div><div class="main"><div class="t">${esc(v.name)} ${statusChip(v.status)}</div>
        <div class="s">${statusText(v.status)}</div></div></a>
        <button class="icon-btn" data-unsub="vessel" data-id="${v.id}" data-name="${esc(v.name)}">Remove</button></div>`).join("");

    let hint = "";
    if (!m.vessels.length && m.ports.length) hint = `<div class="note">⚠️ Alerts need at least one vessel. Follow a vessel to start getting notifications.</div>`;
    else if (m.vessels.length && !m.ports.length) hint = `<div class="note">You'll get alerts for your vessels at <b>every</b> island. Add islands to narrow it down.</div>`;
    else if (m.vessels.length && m.ports.length) hint = `<div class="note">You're alerted when one of your vessels arrives at or departs one of your islands.</div>`;

    view.innerHTML = `
      <div class="page-title">My Subscriptions</div>
      <div class="page-sub">Tap an item for live status and stats</div>

      <div class="card">
        <label class="row" style="cursor:pointer">
          <div class="ic">🚦</div>
          <div class="main"><div class="t">Departure alerts</div><div class="s" id="dep-sub">${m.settings.notify_on_departure ? "On: you get arrivals and departures" : "Off: you only get arrivals"}</div></div>
          <span class="switch"><input type="checkbox" id="dep" ${m.settings.notify_on_departure ? "checked" : ""}><span></span></span>
        </label>
      </div>
      ${hint}
      <div class="section-h">Islands <small>${m.ports.length}/${m.limits.ports}</small></div>
      <div class="card">${portRows || `<div class="empty">No islands yet</div>`}</div>
      <div class="section-h">Vessels <small>${m.vessels.length}/${m.limits.vessels}</small></div>
      <div class="card">${vesselRows || `<div class="empty">No vessels yet</div>`}</div>
      <div class="btn-row"><a class="btn" href="#/explore">＋ Add island or vessel</a></div>

      <div class="section-h">How alerts work</div>
      <div class="card pad" style="font-size:14px">
        <div>• Follow at least <b>one vessel</b> to get alerts.</div>
        <div>• With no islands, you get your vessels' movements at every island.</div>
        <div>• With islands, you only get your vessels' movements at those islands.</div>
        <div>• Want everything at one island? Join its island channel in Explore.</div>
      </div>

      <div class="section-h">About</div>
      <div class="card">
        <a class="row" href="https://followme.mv" data-ext><div class="ic">🛰</div><div class="main"><div class="t">Data by FollowMe.mv</div><div class="s">Vessel positions update about every minute</div></div><span class="chev"></span></a>
        <a class="row" href="https://t.me/shahumeen" data-tglink><div class="ic">💬</div><div class="main"><div class="t">Contact support</div><div class="s">@shahumeen</div></div><span class="chev"></span></a>
      </div>`;

    const dep = document.getElementById("dep");
    dep.addEventListener("change", async () => {
      haptic("select");
      try {
        const r = await api("/me/settings", { method: "POST", body: { notify_on_departure: dep.checked } });
        dep.checked = r.notify_on_departure;
        document.getElementById("dep-sub").textContent = r.notify_on_departure ? "On: you get arrivals and departures" : "Off: you only get arrivals";
        me = null;
        toast(r.notify_on_departure ? "Departure alerts on" : "Departure alerts off");
      } catch (_) {
        dep.checked = !dep.checked;
        toast("Couldn't save. Try again.");
      }
    });

    view.querySelectorAll("[data-unsub]").forEach((b) => b.addEventListener("click", () => {
      const doIt = async () => {
        b.disabled = true;
        if (await setSubscribed(b.dataset.unsub, Number(b.dataset.id), false)) viewSubs();
        else b.disabled = false;
      };
      const msg = `Stop following ${b.dataset.name}?`;
      if (tg && tg.showConfirm && initData) tg.showConfirm(msg, (ok) => ok && doIt());
      else if (confirm(msg)) doIt();
    }));
  }

  function followButtons(kind, obj) {
    const btn = obj.subscribed
      ? `<button class="btn ghost" id="follow">★ Following</button>`
      : `<button class="btn" id="follow">☆ Follow</button>`;
    return btn;
  }
  function wireFollow(kind, obj, rerender) {
    const b = document.getElementById("follow");
    if (!b) return;
    b.addEventListener("click", async () => {
      b.disabled = true;
      if (await setSubscribed(kind, obj.id, !obj.subscribed)) { obj.subscribed = !obj.subscribed; obj.followers += obj.subscribed ? 1 : -1; rerender(); }
      else b.disabled = false;
    });
  }

  async function viewVessel(id) {
    view.innerHTML = loading(4);
    const [v, stats] = await Promise.all([api("/vessels/" + id), api("/vessels/" + id + "/stats").catch(() => null)]);
    const render = () => {
      const st = v.status;
      const contact = v.contact ? String(v.contact).replace(/[^\d+]/g, "") : "";
      view.innerHTML = `
        <div class="card hero">
          <div class="name">${vesselIcon(v.type)} ${esc(v.name)}</div>
          <div class="meta">${esc(v.type || "Vessel")} · ${v.followers} follower${v.followers === 1 ? "" : "s"}</div>
          <div class="status-line">${statusChip(st)}<span class="big">${statusText(st)}</span></div>
          <div class="btn-row">
            ${followButtons("vessel", v)}
            ${contact ? `<a class="btn ghost" href="tel:${esc(contact)}" data-ext>📞 Call</a>` : ""}
            <a class="btn ghost" href="${FOLLOWME}${v.id}" data-ext>🗺 Map</a>
          </div>
        </div>
        ${vesselStatsHtml(stats)}
        <div class="section-h">Recent movements</div>
        ${events(v.recent, { showVessel: false })}`;
      wireFollow("vessel", v, render);
    };
    render();
  }

  function vesselStatsHtml(s) {
    if (!s) return "";
    const period = s.period ? `${esc(s.period.start_display)} – ${esc(s.period.end_display)}` : "last 7 days";
    if (s.inactive) return `<div class="section-h">Last 7 days <small>${period}</small></div><div class="card"><div class="empty">😴 No trips in the last 7 days</div></div>`;
    const daily = (s.daily_trips || []).slice().sort((a, b) => a.date_key.localeCompare(b.date_key));
    const hourly = hours24.map((_, h) => Math.round(((s.hourly_travel_seconds || {})[h] || 0) / 60));
    const trips = daily.reduce((a, d) => a + d.arrivals, 0);
    const lt = s.longest_trip;
    return `
      <div class="section-h">Last 7 days <small>${period}</small></div>
      <div class="kv">
        <div class="tile"><div class="v">${trips}</div><div class="l">Trips</div></div>
        <div class="tile"><div class="v">${esc(s.active_time || "0m")}</div><div class="l">Time at sea</div></div>
        <div class="tile"><div class="v">${(s.visited_islands_ranked || []).length}</div><div class="l">Islands visited</div></div>
        <div class="tile"><div class="v">${lt ? esc(lt.duration) : "–"}</div><div class="l">Longest trip</div></div>
      </div>
      ${lt ? `<div class="note">Longest: ${esc(lt.from)} → ${esc(lt.to)}, departed ${esc(lt.departure)}</div>` : ""}
      <div class="section-h">Trips per day</div>
      <div class="card pad">${barChart(daily.map((d) => d.arrivals), daily.map((d) => d.day), { valueLabels: true })}</div>
      <div class="section-h">When it sails <small>minutes at sea by hour</small></div>
      <div class="card pad">${barChart(hourly, hours24, { labelEvery: 3 })}</div>
      <div class="section-h">Most visited islands</div>
      ${rankBars((s.visited_islands_ranked || []).slice(0, 8).map((r) => ({ label: r.port, value: r.count })), "×")}`;
  }

  async function viewPort(id) {
    view.innerHTML = loading(4);
    const [p, stats] = await Promise.all([api("/ports/" + id), api("/ports/" + id + "/stats").catch(() => null)]);
    const render = () => {
      view.innerHTML = `
        <div class="card hero">
          <div class="name">🏝 ${esc(p.name)}</div>
          <div class="meta">${p.followers} follower${p.followers === 1 ? "" : "s"}${p.channel ? ` · <a href="https://t.me/${esc(p.channel.username)}" data-tglink>@${esc(p.channel.username)}</a>` : ""}</div>
          <div class="btn-row">
            ${followButtons("port", p)}
            ${p.channel ? `<a class="btn ghost" href="https://t.me/${esc(p.channel.username)}" data-tglink>📣 Channel</a>` : ""}
          </div>
        </div>

        <div class="section-h">Today</div>
        <div class="tiles">
          <div class="tile"><div class="v">${p.today.arrivals}</div><div class="l"><span class="dot port"></span>Trips in (arrivals)</div></div>
          <div class="tile"><div class="v">${p.today.departures}</div><div class="l"><span class="dot dep"></span>Departures</div></div>
        </div>

        <div class="section-h">In port now <small>${p.in_port.length}</small></div>
        ${p.in_port.length ? `<div class="card">${p.in_port.map((v) => `
          <a class="row" href="#/vessel/${v.id}"><div class="ic">${vesselIcon(v.type)}</div>
          <div class="main"><div class="t">${esc(v.name)}</div><div class="s">${esc(v.type || "")}</div></div>
          <div class="end">since ${when(v.status.since)}</div></a>`).join("")}</div>` : `<div class="card"><div class="empty">No vessels docked right now</div></div>`}

        <div class="section-h">Routes from & to here <small>last 7 days</small></div>
        ${routeList(p.routes, "No completed trips in the last 7 days")}

        ${portStatsHtml(stats)}

        <div class="section-h">Recent movements</div>
        ${events(p.recent, { showPort: false })}`;
      wireFollow("port", p, render);
    };
    render();
  }

  function portStatsHtml(s) {
    if (!s) return "";
    if (s.error) return `<div class="section-h">Yesterday</div><div class="card"><div class="empty">${esc(s.error)}</div></div>`;
    const hourly = Array(24).fill(0);
    Object.entries(s.hourly_counts || {}).forEach(([k, v]) => { const h = Number(k.slice(11, 13)); if (h >= 0 && h < 24) hourly[h] += v; });
    const top = Object.entries(s.vessel_trips || {}).slice(0, 6).map(([k, v]) => ({ label: k, value: v }));
    const origins = Object.entries(s.destination_counts || {}).slice(0, 6).map(([k, v]) => ({ label: k, value: v }));
    const types = Object.entries(s.vessel_type_trips || {}).map(([k, v]) => ({ label: k, value: v }));
    const lt = s.longest_trip;
    return `
      <div class="section-h">Yesterday <small>${esc(s.date || "")}</small></div>
      <div class="kv">
        <div class="tile"><div class="v">${s.total_trips ?? 0}</div><div class="l">Trips</div></div>
        <div class="tile"><div class="v">${s.unique_vessels ?? 0}</div><div class="l">Different vessels</div></div>
      </div>
      ${lt ? `<div class="note">Longest trip in: ${lt.tie ? esc(lt.description) : `${esc(lt.vessel)} from ${esc(lt.from)} (${esc(lt.duration)})`}</div>` : ""}
      <div class="section-h">Movements by hour</div>
      <div class="card pad">${barChart(hourly, hours24, { labelEvery: 3 })}</div>
      ${top.length ? `<div class="section-h">Most frequent vessels <small>trips</small></div>${rankBars(top)}` : ""}
      ${origins.length ? `<div class="section-h">Arriving from</div>${rankBars(origins)}` : ""}
      ${types.length > 1 ? `<div class="section-h">By vessel type</div>${rankBars(types)}` : ""}`;
  }

  // ---------------------------------------------------------------- router
  const routes = [
    [/^#\/home$/, viewHome, "home"],
    [/^#\/explore$/, viewExplore, "explore"],
    [/^#\/subs$/, viewSubs, "subs"],
    [/^#\/vessel\/(\d+)$/, viewVessel, null],
    [/^#\/port\/(\d+)$/, viewPort, null],
  ];
  let renderSeq = 0;
  async function router() {
    if (location.hash === "#/settings") { location.replace("#/subs"); return; }
    const hash = location.hash || "#/home";
    const match = routes.find(([re]) => re.test(hash)) || routes[0];
    const [re, fn, tab] = match;
    const args = (hash.match(re) || []).slice(1);
    const seq = ++renderSeq;

    document.body.classList.toggle("detail", !tab);
    document.querySelectorAll("#tabbar a").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
    if (tg) tab ? tg.BackButton.hide() : tg.BackButton.show();
    window.scrollTo(0, 0);

    try {
      await fn(...args);
    } catch (e) {
      if (seq !== renderSeq) return;
      console.error(e);
      view.innerHTML = e.status === 401
        ? `<div class="err">🔒 Please open this app from the Bandharu bot in Telegram.</div>`
        : e.status === 404
        ? `<div class="err">Not found.</div>`
        : `<div class="err">Couldn't load this page.<div class="btn-row"><button class="btn ghost" onclick="location.reload()">Retry</button></div></div>`;
    }
  }

  // External / Telegram links open through the Telegram client when available.
  document.addEventListener("click", (ev) => {
    const a = ev.target.closest("a[data-tglink], a[data-ext]");
    if (!a || !tg || !initData) return;
    const href = a.getAttribute("href");
    if (href.startsWith("tel:")) return;
    ev.preventDefault();
    if (a.hasAttribute("data-tglink")) tg.openTelegramLink(href);
    else tg.openLink(href);
  });
  document.querySelectorAll("#tabbar a").forEach((a) => a.addEventListener("click", () => haptic("select")));

  window.addEventListener("hashchange", router);
  router();
})();
