"use strict";
// StreamDrop Miner web interface: talks to docker/web/server.py.

const $ = (id) => document.getElementById(id);
let dropsTab = "kick";
let state = { items: [], accounts: [], settings: {}, reward_cases: [] };
let rewardHistory = [];
let dropHistory = [];
let campaigns = [];
let login = null;
const logs = [];

// ---- helpers ---------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "style") el.style.cssText = value;
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

function clock(seconds) {
  seconds = Math.max(0, Math.floor(seconds || 0));
  const hours = Math.floor(seconds / 3600), minutes = Math.floor((seconds % 3600) / 60);
  if (hours) return minutes ? `${hours}h ${minutes}m` : `${hours}h`;
  return minutes ? `${minutes}m` : `${seconds}s`;
}

function bar(percent, color) {
  return h("div", { class: "bar" }, h("i", { style: `width:${Math.max(0, Math.min(100, percent))}%;background:${color}` }));
}

function toast(title, message) {
  const el = h("div", { class: "toast" }, h("b", {}, title), message || "");
  $("toasts").append(el);
  setTimeout(() => el.remove(), 6000);
}

async function command(name, payload = {}) {
  try {
    const response = await fetch(`api/command/${name}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (result && result.items) applyState(result);
    if (result && result.ok === false && result.error && !result.needs_name) toast("Something went wrong", result.error);
    return result || {};
  } catch (error) {
    toast("No connection", String(error));
    return { ok: false, error: String(error) };
  }
}

const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

// ---- navigation --------------------------------------------------------------

// Every page and tab has its own address (#points/history, #settings/kick/player), so Back and
// links work; changing tabs adds a step to the browser history.
let routeReady = false, routing = false, currentPage = "main";
function pageHash() {
  const tab = {
    drops: dropsTab === "kick" ? "" : dropsTab, points: pointsTab === "channels" ? "" : pointsTab,
    subs: subsTab === "active" ? "" : subsTab, rewards: rewardsTab === "drops" ? "" : rewardsTab,
    logs: logTab, settings: settingsPath(),
  }[currentPage];
  return `#${currentPage}${tab ? `/${tab}` : ""}`;
}
function syncHash() {
  if (!routeReady || routing) return;
  const hash = pageHash();
  if (location.hash !== hash) window.history.pushState(null, "", hash);
}
function route(hash) {
  routing = true;
  // from the address, no tab means the first tab (a click on the menu keeps the last one)
  const first = { drops: "kick", points: "channels", subs: "active", rewards: "drops", logs: "all", settings: "general" };
  let page = String(hash || "").replace(/^#/, "") || "main";
  if (!page.includes("/") && first[page]) page += `/${first[page]}`;
  try { showPage(page); } finally { routing = false; }
  const hash2 = pageHash();
  if (location.hash !== hash2) window.history.replaceState(null, "", hash2);
}
window.addEventListener("hashchange", () => { if (location.hash !== pageHash()) route(location.hash); });
document.addEventListener("click", (e) => {
  const link = e.target.closest?.("[data-go]");
  if (link) { e.preventDefault(); showPage(link.dataset.go); }
});

// Icons for the phone's bottom bar (hidden on wider screens).
const NAV_ICONS = {
  main: '<path d="M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01"/>',
  drops: '<path d="M12 2.7S6 9 6 14a6 6 0 0 0 12 0c0-5-6-11.3-6-11.3z"/>',
  points: '<path d="M12 3l2.8 5.7 6.2.9-4.5 4.4 1 6.2L12 17.3l-5.5 2.9 1-6.2L3 9.6l6.2-.9z"/>',
  rewards: '<path d="M20 12v9H4v-9M2 7h20v5H2zM12 21V7M12 7H7.5a2.5 2.5 0 1 1 0-5C11 2 12 7 12 7zM12 7h4.5a2.5 2.5 0 1 0 0-5C13 2 12 7 12 7z"/>',
  logs: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h8"/>',
  subs: '<path d="M20.8 4.6a5.5 5.5 0 0 0-7.8 0L12 5.7l-1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21.2l8.8-8.8a5.5 5.5 0 0 0 0-7.8z"/>',
  accounts: '<path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/>',
  settings: '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
};
document.querySelectorAll(".nav-item[data-page]").forEach((b) => {
  const ico = document.createElement("span");
  ico.className = "ico";
  ico.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${NAV_ICONS[b.dataset.page] || ""}</svg>`;
  b.prepend(ico);
});
// The fade on the right says there is more to swipe to; gone once you're at the end.
const navBar = document.querySelector(".nav");
const navEnd = () => navBar.classList.toggle("at-end", navBar.scrollLeft + navBar.clientWidth >= navBar.scrollWidth - 12);
navBar.addEventListener("scroll", navEnd, { passive: true });
addEventListener("resize", navEnd);

function showPage(page) {
  // "points/history" or "settings/kick/player" opens that tab too
  const text = String(page || "main");
  const name = text.split("/")[0], tab = text.slice(name.length + 1);
  page = document.getElementById(`page-${name}`) ? name : "main";
  currentPage = page;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  const current = document.querySelector(`.nav-item[data-page="${page}"]`);
  if (current && matchMedia("(max-width: 760px)").matches) current.scrollIntoView({ block: "nearest", inline: "nearest" });
  navEnd();
  document.querySelectorAll(".page").forEach((p) => p.classList.toggle("hidden", p.id !== `page-${page}`));
  if (page === "rewards") { loadHistory(); loadDrops(); }
  if (page === "points") { loadPoints(); if (pointsTab === "predictions") { loadPredictions(); fillBetSettings(); } }
  if (page === "subs") loadSubs();
  if (page === "drops") openDrops();
  if (tab) {
    if (page === "drops") showDropsTab(tab);
    if (page === "points") showPointsTab(tab);
    if (page === "subs") showSubsTab(tab);
    if (page === "rewards") showRewardsTab(tab);
    if (page === "logs") showLogTab(tab === "all" ? "" : tab);
  }
  if (page === "settings") showSettingsTab(tab || settingsPath());
  syncHash();
}

// Settings: General, Kick (Queue, Player), Twitch (Channel points, Drops), Notifications.
let settingsTab = "general";
const settingsSub = { kick: "queue", twitch: "points" };
const OLD_SETTINGS = { queue: "kick/queue", player: "kick/player", twitch: "twitch" };
const settingsPath = () => settingsSub[settingsTab] ? `${settingsTab}/${settingsSub[settingsTab]}` : settingsTab;
function showSettingsTab(path) {
  path = OLD_SETTINGS[path] || path;
  let [tab, sub] = String(path || "").split("/");
  if (!document.querySelector(`#settings-tabs [data-tab="${tab}"]`)) tab = "general";
  settingsTab = tab;
  if (settingsSub[tab]) {
    const bar = document.querySelector(`.subtabs[data-site="${tab}"]`);
    if (sub && bar.querySelector(`[data-sub="${sub}"]`)) settingsSub[tab] = sub;
  }
  const panel = settingsPath();
  document.querySelectorAll("#settings-tabs [data-tab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
    b.setAttribute("aria-selected", b.dataset.tab === tab ? "true" : "false");
  });
  document.querySelectorAll(".subtabs[data-site]").forEach((bar) => {
    bar.classList.toggle("hidden", bar.dataset.site !== tab);
    bar.querySelectorAll("[data-sub]").forEach((b) => {
      const on = bar.dataset.site === tab && b.dataset.sub === settingsSub[tab];
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  });
  document.querySelectorAll("[data-panel]").forEach((p) => p.classList.toggle("hidden", p.dataset.panel !== panel));
  if (tab === "general") fillGameSuggestions();
  syncHash();
}
document.querySelectorAll("#settings-tabs [data-tab]").forEach((b) => b.addEventListener("click", () => showSettingsTab(b.dataset.tab)));
document.querySelectorAll(".subtabs[data-site] [data-sub]").forEach((b) => b.addEventListener("click",
  () => showSettingsTab(`${b.closest(".subtabs").dataset.site}/${b.dataset.sub}`)));
document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.page)));

// ---- state -------------------------------------------------------------------

function applyState(next) {
  state = { ...state, ...next };
  const noAccount = !(state.accounts || []).length;
  $("sync").disabled = noAccount;
  $("sync").title = noAccount ? "Add a Kick account first" : "Read drop progress from Kick";
  renderMain();
  twitchAccountOptions();
  renderAccounts();
  renderSettings();
  renderCases();
  renderProfiles();
}

function accountOptions(select) {
  const current = select.value;
  select.replaceChildren(...(state.accounts || []).map((a) => h("option", { value: a.id }, a.name || a.id)));
  if (!state.accounts?.length) select.append(h("option", { value: "" }, "No account"));
  if ([...select.options].some((o) => o.value === current)) select.value = current;
}

// The Twitch channels being watched for a drop: [{login, channel, campaign, drop}].
function twitchWatching() {
  const out = [];
  for (const account of twitchDrops) {
    for (const c of account.campaigns || []) {
      if (!c.watching) continue;
      const open = c.drops.filter(isOpen);
      out.push({ login: account.login, channel: c.watching, campaign: c,
        drop: open.find((x) => x.current < x.required) || open[0] || { name: c.name, current: 0, required: 0 } });
    }
  }
  return out;
}

// Accounts looking for a drop channel right after Start queue.
function twitchSearching() {
  if (state.settings?.twitch_drops_paused) return [];
  const busy = new Set(twitchWatching().map((w) => w.login));
  return twitchDrops.filter((a) => a.searching && !busy.has(a.login)).map((a) => a.login);
}

function renderMain() {
  const twitchNow = twitchWatching();
  const finding = twitchSearching();
  // the same words for both sites: who is being watched and how long is left
  const kickActive = (state.items || []).filter((i) => i.status === "Watching" && !i.is_reward_case && i.creator);
  const kickText = kickActive.length
    ? kickActive.map((i) => `Watching ${i.creator}` + (i.target_seconds ? ` · ${clock(Math.max(0, i.target_seconds - i.watched_seconds))} left` : "")).join(" · ")
    : state.status || "Ready";
  const twitchText = twitchNow.length
    ? twitchNow.map((w) => `Watching ${w.channel}` + (w.drop.required ? ` · ${clock(Math.max(0, w.drop.required - w.drop.current) * 60)} left` : "")).join(" · ")
    : !(state.twitch_accounts || []).length ? ""
    : state.settings?.twitch_drops_paused ? "Stopped (Start queue starts drops)"
    : finding.length ? "Finding a drop channel…" : "No drop to watch";
  $("status").replaceChildren(h("span", { class: "status-part" }, h("span", { class: "kick-chip" }, "Kick"), kickText),
    ...(twitchText ? [h("span", { class: "status-part" }, h("span", { class: "twitch-chip" }, "Twitch"), twitchText)] : []));
  $("status").title = [kickText, twitchText].filter(Boolean).join("\n");
  document.querySelectorAll(".account-select").forEach(accountOptions);

  const items = state.items || [];
  const active = items.filter((i) => i.status === "Watching");
  $("watching-title").classList.toggle("hidden", !active.length && !twitchNow.length && !finding.length);
  $("watching").replaceChildren(...active.map(watchCard), ...twitchNow.map(twitchWatchCard), ...finding.map(twitchStartingCard));
  // Kick's queue runs but has no stream yet (Twitch shows its own Starting card)
  const waiting = state.queue_running && !active.length;
  $("waiting").classList.toggle("hidden", !waiting);
  $("waiting-text").replaceChildren(h("span", { class: "kick-chip" }, "Kick"), " ", state.status || "Waiting");

  renderTwitchQueue();
  $("queue-empty").classList.toggle("hidden", items.length > 0);
  renderEarning();
  // The queue watches drops top to bottom; reward-case rows (farm:) are not part of that order.
  const ordered = items.filter((i) => !String(i.id || "").startsWith("farm:"));
  const move = (item, direction) => command("move_item", { item_id: item.id, direction });
  $("queue").replaceChildren(...items.map((item) => {
    const position = ordered.indexOf(item);
    const progress = item.target_seconds ? `${clock(item.watched_seconds)} / ${clock(item.target_seconds)}` : item.progress || clock(item.watched_seconds);
    return queueRow(
      position < 0 ? null : orderArrows(position, ordered.length, (direction) => move(item, direction)),
      [...dropCell(item, false), h("div", { class: "qmeta" }, [item.creator, progress, item.account].filter(Boolean).join(" · "))],
      h("span", { class: `badge${item.wont_finish ? " warn" : ""}${item.status === "Upcoming" ? " upcoming" : ""}${item.status === "Watching" ? " active" : ""}` }, item.wont_finish ? `${item.status} · late` : (item.status || "")),
      h("button", { class: "link", title: "Remove", "aria-label": "Remove", onclick: () => command("remove", { item_id: item.id }) }, "✕"));
  }));
}

// One row of a queue column: order and arrows, the drop, its status, and remove.
function queueRow(order, body, status, remove) {
  return h("div", { class: "qrow" },
    h("div", { class: "order" }, order || ""),
    h("div", { class: "qbody" }, ...body),
    h("div", { class: "qstatus" }, status || ""),
    h("div", {}, remove || ""));
}

function orderArrows(position, count, move) {
  return h("span", { class: "order-wrap" },
    h("span", { class: "order-n" }, String(position + 1)),
    h("button", { class: "link arrow", title: "Move up", "aria-label": "Move up", disabled: position === 0 ? "" : null,
      onclick: () => move("up") }, "↑"),
    h("button", { class: "link arrow", title: "Move down", "aria-label": "Move down", disabled: position === count - 1 ? "" : null,
      onclick: () => move("down") }, "↓"));
}

// The game's icon, the drop, and for several rewards one tile per reward with its own progress.
function gameIcon(item) {
  const name = item.game || item.title || item.drop || "?";
  return item.game_image
    ? h("img", { class: "game-icon", src: imageUrl(item.game_image), alt: "", loading: "lazy",
      onerror: (e) => e.target.replaceWith(h("span", { class: "game-icon letter" }, name.slice(0, 1).toUpperCase())) })
    : h("span", { class: "game-icon letter", "aria-hidden": "true" }, name.slice(0, 1).toUpperCase());
}

function dropNotes(item) {
  const notes = [];
  if (item.starts_note) notes.push(h("div", { class: "note upcoming" }, item.starts_note));
  if (item.wont_finish) notes.push(h("div", { class: "note warn" }, item.finish_note));
  if (item.status === "Watching" && item.kick_counted_minutes !== null && item.kick_counted_minutes !== undefined) {
    notes.push(h("div", { class: "note" }, `Kick counted ${item.kick_counted_minutes}m in the last hour`));
  }
  return notes;
}

function dropCell(item, chip) {
  const minutes = (s) => `${Math.floor((s || 0) / 60)}m`;
  const body = item.rewards?.length
    ? [
      h("div", { class: "drop-title" }, chip ? h("span", { class: "kick-chip" }, "Kick") : null, item.title || item.drop || "Drop"),
      item.subtitle ? h("div", { class: "url" }, item.subtitle) : null,
      h("div", { class: "reward-tiles" }, ...item.rewards.map((r) => h("div", { class: `reward-tile${r.done ? " done" : ""}` },
        r.image ? h("img", { src: imageUrl(r.image), alt: "", loading: "lazy", onerror: (e) => e.target.remove() }) : h("span", { class: "tile-img" }),
        h("div", { class: "tile-text" },
          h("div", { class: "reward-name", title: r.name }, r.name),
          h("div", { class: "reward-progress" }, r.done ? "Done" : `${minutes(r.watched_seconds)} / ${minutes(r.target_seconds)}`),
          bar(r.target_seconds ? r.watched_seconds * 100 / r.target_seconds : 0, cssVar("--drop")))))),
    ]
    : [h("div", {}, chip ? h("span", { class: "kick-chip" }, "Kick") : null, item.drop || "Drop"), h("div", { class: "url" }, item.url || ""),
      item.target_seconds ? bar(item.watched_seconds * 100 / item.target_seconds, cssVar("--drop")) : null];
  return [h("div", { class: "drop-cell" }, gameIcon(item), h("div", { class: "drop-body" }, ...body, ...dropNotes(item)))];
}

function watchCard(item) {
  const isCase = !!item.is_reward_case;
  const color = cssVar(isCase ? "--case" : "--drop");
  const cases = item.cases || [];
  const pill = isCase ? "Reward case" : item.live ? "LIVE" : "Starting";
  const card = h("div", { class: "card" },
    h("div", { class: "watch-head" },
      h("span", { class: "dot", style: `background:${color}` }),
      h("span", { class: "kick-chip" }, "Kick"),
      h("b", {}, item.creator || "Starting…"),
      h("span", { class: "pill", style: `color:${color};border-color:${color}` }, pill)),
    h("div", { class: "sub" }, isCase && cases.length ? `${cases.length} open reward case${cases.length === 1 ? "" : "s"} · ${item.account}` : item.drop));
  if (isCase && cases.length) {
    for (const c of cases) card.append(caseRow(c, color));
  } else if (item.target_seconds) {
    const left = Math.max(0, item.target_seconds - item.watched_seconds);
    card.append(bar(item.watched_seconds * 100 / item.target_seconds, color),
      h("div", { class: "sub" }, `${clock(item.watched_seconds)} of ${clock(item.target_seconds)} · ${clock(left)} left`));
  } else {
    card.append(h("div", { class: "sub" }, `Watching for ${clock(item.watched_seconds)}`));
  }
  return card;
}

function twitchWatchCard(w) {
  const color = cssVar("--twitch");
  const d = w.drop;
  const many = new Set(twitchDrops.map((a) => a.login)).size > 1;
  return h("div", { class: "card" },
    h("div", { class: "watch-head" },
      h("span", { class: "dot", style: `background:${color}` }),
      h("span", { class: "twitch-chip" }, "Twitch"),
      h("b", {}, w.channel, autoBadge(w.campaign)),
      h("span", { class: "pill", style: `color:${color};border-color:${color}` }, "LIVE")),
    h("div", { class: "sub" }, `${d.name} | ${w.campaign.game}${many ? ` | ${w.login}` : ""}`),
    bar(d.required ? d.current * 100 / d.required : 0, color),
    h("div", { class: "sub" }, `${clock(d.current * 60)} of ${clock(d.required * 60)} · ${clock(Math.max(0, d.required - d.current) * 60)} left`));
}

// "Auto" next to a Twitch campaign that is farmed without being added (as on Browse drops).
function autoBadge(c) {
  return c.priority > 0 && !c.added ? h("span", { class: "badge auto", title: "Farmed without adding it: it can run on a channel you follow" + (c.anywhere ? ", or the top stream" : "") + ". Add it to put it first." }, "Auto") : null;
}

// Like Kick's "Starting…" card: Start queue was pressed and the drop channel is being found.
function twitchStartingCard(login) {
  const color = cssVar("--twitch");
  const many = (state.twitch_accounts || []).length > 1;
  return h("div", { class: "card" },
    h("div", { class: "watch-head" },
      h("span", { class: "spinner", style: `border-top-color:${color}` }),
      h("span", { class: "twitch-chip" }, "Twitch"),
      h("b", {}, "Starting…"),
      h("span", { class: "pill", style: `color:${color};border-color:${color}` }, "Starting")),
    h("div", { class: "sub" }, `Finding the best channel for your drops${many ? ` · ${login}` : ""}`));
}

function caseText(c) {
  const left = Math.max(0, c.target_seconds - c.watched_seconds);
  const minutes = `${Math.floor(c.watched_seconds / 60)} / ${Math.floor(c.target_seconds / 60)} min`;
  return left ? `${minutes} · ${clock(left)} left` : `${minutes} · ready to claim`;
}

function caseRow(c, color) {
  return h("div", {},
    h("div", { class: "case-row" }, h("b", {}, c.name), h("span", {}, caseText(c))),
    bar(c.target_seconds ? c.watched_seconds * 100 / c.target_seconds : 0, color));
}

// ---- queue controls ------------------------------------------------------------

// Twitch reacts on the page at once, like Kick; the backend's answer follows within a second or two.
function twitchQueueNow(running) {
  if (!(state.twitch_accounts || []).length) return;
  state.settings = { ...state.settings, twitch_drops_paused: !running };
  for (const account of twitchDrops) {
    account.searching = running && !!account.campaigns?.length;
    if (!running) for (const c of account.campaigns || []) c.watching = "";
  }
  renderMain();
  renderTwitchCampaigns();
}
$("start").onclick = () => { twitchQueueNow(true); command("start_queue"); };
$("stop").onclick = () => { twitchQueueNow(false); command("stop_queue"); };
$("skip").onclick = () => command("skip_creator");
$("sync").onclick = async () => {
  $("sync").disabled = true;
  toast("Syncing progress", "Reading drop progress from Kick…");
  const result = await command("sync_progress");
  $("sync").disabled = !(state.accounts || []).length;
  if (result.ok) toast("Progress synced", result.updated ? `${result.updated} drop(s) updated from Kick.` : "Everything already matches Kick.");
};
$("add-link-open").onclick = () => { $("add-link").classList.remove("hidden"); addLinkSite(); };
// A twitch.tv address picks a Twitch account, anything else a Kick account.
function addLinkSite() {
  const twitch = /(^|\/\/|\.)twitch\.tv\//i.test($("add-link-url").value) || /^twitch\.tv/i.test($("add-link-url").value);
  const logins = (state.twitch_accounts || []).map((a) => a.login);
  const pick = $("add-link-twitch");
  if ([...pick.options].map((o) => o.value).join() !== logins.join()) pick.replaceChildren(...logins.map((l) => h("option", { value: l }, l)));
  pick.classList.toggle("hidden", !twitch || logins.length < 2);
  $("add-link-kick").classList.toggle("hidden", twitch);
}
$("add-link-url").addEventListener("input", addLinkSite);
$("add-link-close").onclick = () => $("add-link").classList.add("hidden");
$("add-link").onsubmit = async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const result = await command("add_manual", {
    url: form.get("url"), minutes: Number(form.get("minutes") || 0), account_id: form.get("account_id") || null,
    twitch_account: form.get("twitch_account") || null,
  });
  if (result.ok) { event.target.reset(); $("add-link").classList.add("hidden"); }
};

// ---- browse drops ------------------------------------------------------------

async function loadCachedDrops() {
  const result = await command("cached_drops");
  if (result.campaigns?.length) { campaigns = result.campaigns; renderCampaigns(); }
  kickStatus(campaigns.length ? `${campaigns.length} campaigns (saved list). Refresh to load the latest from Kick.` : "No saved list yet. Refresh to load drops from Kick.");
}

// Opening Browse drops shows the saved list at once and fetches the latest from Kick
// (a direct API call), unless that was done less than a minute ago.
let lastDropsFetch = 0;
let fetchingDrops = false;

async function refreshDrops() {
  if (fetchingDrops) return;
  fetchingDrops = true;
  $("drops-refresh").disabled = true;
  kickStatus(campaigns.length ? `${campaigns.length} campaigns. Updating from Kick…` : "Loading Kick drops…");
  try {
    const result = await command("fetch_drops");
    lastDropsFetch = Date.now();
    if (result.ok) {
      campaigns = result.campaigns || [];
      renderCampaigns();
      kickStatus(`${campaigns.length} campaigns · checked ${new Date().toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}.`);
    }
  } finally {
    fetchingDrops = false;
    $("drops-refresh").disabled = false;
  }
}

async function openDrops() {
  if (!campaigns.length) await loadCachedDrops();
  if (Date.now() - lastDropsFetch > 60_000) refreshDrops();
}

$("drops-refresh").onclick = refreshDrops;

// Kick gives some images as a path on its image server.
const imageUrl = (url) => (!url ? "" : /^https?:/.test(url) ? url : `https://ext.cdn.kick.com/${url.replace(/^\/+/, "")}`);

function campaignStatus(c) {
  if (c.is_expired) return "Ended";
  if (!c.has_started) return "Starts soon";
  return { claimed: "Claimed", in_progress: "In progress", "in progress": "In progress" }[c.status] || "Active";
}

// Work the status out from the dates, so a list saved days ago is still right.
function campaignKind(c) {
  const now = Date.now();
  const ends = Date.parse(c.ends_at), starts = Date.parse(c.starts_at);
  if (c.is_expired || ends <= now) return "ended";
  if (!c.has_started && !(starts <= now)) return "soon";
  return "active";
}

function campaignCard(c) {
  const queued = (state.items || []).some((i) => i.drop && c.name && i.drop.startsWith(c.name));
  const image = imageUrl(c.reward_image || c.game_image);
  const kind = campaignKind(c);
  let status = kind === "ended" ? "Ended" : kind === "soon" ? "Starts"
    : ({ claimed: "Claimed", in_progress: "In progress", "in progress": "In progress" }[c.status] || "Active");
  const when = kind === "ended" ? c.ends_at : kind === "soon" ? c.starts_at : null;
  if (when && !isNaN(new Date(when))) status += ` · ${new Date(when).toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
  return h("div", { class: `card campaign ${kind}` },
    h("div", { class: "campaign-top" },
      image ? h("img", { src: image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : null,
      h("div", {},
        h("b", {}, c.name),
        h("div", { class: "meta" }, `${c.game} · ${c.minutes} min`),
        kind === "soon"
          ? h("ul", { class: "reward-list" }, ...String(c.rewards || "").split(", ").filter(Boolean).map((r) => h("li", {}, r)))
          : h("div", { class: "meta" }, c.rewards || ""),
        h("div", { class: "meta" }, `Channels: ${c.channels || "-"}`))),
    h("div", { class: "actions" },
      h("span", { class: `badge ${kind}` }, status),
      kind === "ended" || c.status === "claimed" ? null : h("button", {
        class: "primary", disabled: queued,
        onclick: async (event) => {
          event.target.disabled = true;
          const result = await command("add_campaign", { campaign: c.raw || c, account_id: $("drops-account").value || null });
          if (result.ok) toast("Added", kind === "soon" ? `${c.name} — farming starts when the drop begins` : c.name);
          else event.target.disabled = false;
        },
      }, queued ? "In queue" : kind === "soon" ? "Add for later" : "Add")));
}

// Upcoming drops per game: a header with "Add all <game>", then one card per reward.
function upcomingRewardCards(c) {
  const rewards = Array.isArray(c.raw?.rewards) && c.raw.rewards.length
    ? c.raw.rewards.map((r) => ({ name: r.name || c.name, minutes: r.required_units || c.minutes, image: r.image_url }))
    : String(c.rewards || c.name).split(", ").filter(Boolean).map((name) => ({ name, minutes: c.minutes }));
  return rewards.map((r) => {
    const image = imageUrl(r.image || c.game_image);
    return h("div", { class: "card campaign soon" },
      h("div", { class: "campaign-top" },
        image ? h("img", { src: image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : null,
        h("div", {},
          h("b", {}, c.game || c.name),
          h("div", {}, r.name),
          h("div", { class: "meta" }, `${r.minutes} min · ${c.channels || "any stream in the category"}`),
          h("div", { class: "meta" }, c.name))));
  });
}

const startsLabel = (when) => (!isNaN(new Date(when))
  ? new Date(when).toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })
  : "soon");

function upcomingGameGroups(list) {
  const games = new Map();
  for (const c of list) {
    const key = c.game || c.name;
    if (!games.has(key)) games.set(key, []);
    games.get(key).push(c);
  }
  const groups = [];
  let total = 0;
  for (const [game, items] of games) {
    const cards = items.flatMap(upcomingRewardCards);
    total += cards.length;
    const queued = items.every((c) => (state.items || []).some((i) => i.drop && c.name && i.drop.startsWith(c.name)));
    const names = [...new Set(items.map((c) => c.name))].join(", ");
    groups.push(h("div", { class: "game-group" },
      h("div", { class: "game-group-head" },
        h("div", {},
          h("b", {}, game),
          h("div", { class: "meta" }, `${cards.length} reward${cards.length === 1 ? "" : "s"} · ${names} · starts ${startsLabel(items[0].starts_at)}`)),
        h("button", {
          class: "primary", disabled: queued,
          onclick: async (event) => {
            event.target.disabled = true;
            const account = $("drops-account").value || null;
            const result = await command("add_campaigns", { campaigns: items.map((c) => c.raw || c), account_id: account });
            if (result.ok) toast("Added", `All ${game} drops — farming starts when the drop begins`);
            else event.target.disabled = false;
          },
        }, queued ? "In queue" : `Add all ${game}`)),
      h("div", { class: "grid wide" }, ...cards)));
  }
  return { groups, total };
}

const openGroups = new Set();  // which collapsed groups the user opened

function renderCampaigns() {
  const byStart = (a, b) => (Date.parse(a.starts_at) || 0) - (Date.parse(b.starts_at) || 0);
  // the same groups, in the same order, as the Twitch tab
  const claimed = (c) => c.status === "claimed";
  const groups = [
    ["active", "Active", campaigns.filter((c) => campaignKind(c) === "active" && !claimed(c)), false],
    ["upcoming", "Upcoming", campaigns.filter((c) => campaignKind(c) === "soon").sort(byStart), true],
    ["claimed", "Claimed", campaigns.filter((c) => campaignKind(c) === "active" && claimed(c)), true],
    ["ended", "Ended", campaigns.filter((c) => campaignKind(c) === "ended"), true],
  ];
  const nodes = [];
  for (const [key, title, list, collapsible] of groups) {
    if (!list.length) continue;
    let grid, count;
    if (key === "upcoming") {
      const { groups, total } = upcomingGameGroups(list);
      grid = h("div", { class: "game-groups" }, ...groups);
      count = total;
    } else {
      grid = h("div", { class: "grid wide" }, ...list.map(campaignCard));
      count = list.length;
    }
    if (!collapsible) {
      nodes.push(h("h2", { class: "group-title" }, `${title} (${count})`), grid);
      continue;
    }
    const details = h("details", { class: `group ${key}` },
      h("summary", { class: "group-title" }, `${title} (${count})`,
        key === "upcoming" ? h("span", { class: "muted small" }, " · add one now; it starts when the drop begins") : null),
      grid);
    details.open = openGroups.has(key);
    details.addEventListener("toggle", () => { if (details.open) openGroups.add(key); else openGroups.delete(key); });
    nodes.push(details);
  }
  $("campaigns").replaceChildren(...nodes);
}

// ---- Twitch drops ---------------------------------------------------------------

// Kick's loading messages only show while the Kick tab is open.
function kickStatus(text) {
  if (dropsTab === "kick") $("drops-status").textContent = text;
}

let twitchDrops = [];  // [{login, target, campaigns: [...]}] per signed-in Twitch account

let twitchRefreshing = false;
let lastTwitchFetch = 0;

async function loadTwitchDrops(refresh = false) {
  const result = await command("twitch_drops", refresh ? { refresh: true } : {});
  if (!result.ok) return;
  twitchDrops = result.accounts || [];
  if (refresh && result.refreshing) {
    // the answer is the saved list; the fresh one comes with the next twitch_drops event
    twitchRefreshing = true;
    lastTwitchFetch = Date.now();
    $("twitch-drops-refresh").disabled = true;
    clearTimeout(loadTwitchDrops.timer);
    loadTwitchDrops.timer = setTimeout(() => { twitchRefreshing = false; $("twitch-drops-refresh").disabled = false; renderTwitchCampaigns(); }, 45_000);
  } else if (!refresh && twitchRefreshing && twitchDrops.some((a) => a.error || (a.synced && Date.parse(a.synced) >= lastTwitchFetch - 1000))) {
    twitchRefreshing = false;
    $("twitch-drops-refresh").disabled = false;
    clearTimeout(loadTwitchDrops.timer);
  }
  renderTwitchCampaigns();
  renderMain();
}
$("twitch-drops-refresh").onclick = () => loadTwitchDrops(true);
$("twitch-drops-account").onchange = () => renderTwitchCampaigns();

function twitchAccountOptions() {
  const select = $("twitch-drops-account");
  const current = select.value;
  const logins = (state.twitch_accounts || []).map((a) => [a.login, a.name || a.login]).filter(([l]) => l);
  select.replaceChildren(...(logins.length > 1 ? [h("option", { value: "" }, "All accounts")] : []),
    ...logins.map(([login, name]) => h("option", { value: login }, name)));
  if (!logins.length) select.append(h("option", { value: "" }, "No Twitch account"));
  if ([...select.options].some((o) => o.value === current)) select.value = current;
}

function twitchStatus(text) {
  if (dropsTab === "twitch") $("drops-status").textContent = text;
}

function showDropsTab(tab) {
  if (!document.querySelector(`#drops-tabs [data-dtab="${tab}"]`)) tab = "kick";
  dropsTab = tab;
  document.querySelectorAll("#drops-tabs [data-dtab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.dtab === tab);
    b.setAttribute("aria-selected", b.dataset.dtab === tab ? "true" : "false");
  });
  document.querySelectorAll("[data-dpanel]").forEach((p) => p.classList.toggle("hidden", p.dataset.dpanel !== tab));
  $("drops-kick-tools").classList.toggle("hidden", tab !== "kick");
  $("drops-twitch-tools").classList.toggle("hidden", tab !== "twitch");
  $("drops-status").textContent = tab === "kick" ? (campaigns.length ? `${campaigns.length} campaigns.` : "Kick drop campaigns.") : "";
  if (tab === "twitch") {
    twitchAccountOptions();
    // like Kick: show the saved list at once, and check Twitch when that's over a minute ago
    loadTwitchDrops(Date.now() - lastTwitchFetch > 60_000);
  }
  syncHash();
}
document.querySelectorAll("#drops-tabs [data-dtab]").forEach((b) => b.addEventListener("click", () => showDropsTab(b.dataset.dtab)));
showDropsTab("kick");
setTimeout(loadTwitchDrops, 500);

const boxArt = (url) => String(url || "").replace("{width}", "144").replace("{height}", "192");
const isOpen = (d) => !d.claimed && !d.subs && d.required > 0;

// What a Twitch campaign is doing for one account, as a short status.
function twitchCampaignStatus(c) {
  if (c.upcoming || Date.parse(c.starts_at) > Date.now()) {
    const at = new Date(c.starts_at);
    return [isNaN(at) ? "Starts soon" : `Starts ${at.toLocaleDateString(undefined, { day: "numeric", month: "short" })}`, ""];
  }
  if (!c.drops.length) return ["Twitch shares no details yet", ""];
  if (c.drops.length && c.drops.every((d) => d.claimed)) return ["Done", "claimed"];
  // sub drops come from subscribing, not watching: say so instead of a button that can't do anything
  if (!c.drops.some(isOpen) && c.drops.some((d) => !d.claimed && d.subs)) return ["Needs a sub", ""];
  if (!c.connected && !(state.settings?.twitch_added_drops || []).includes(c.id)) return ["Not linked", "warn"];
  const open = c.drops.filter(isOpen);
  if (open.length && open.every((d) => d.current >= d.required)) return ["Claiming…", "active"];
  if (c.watching) return [`Watching ${c.watching}`, "active"];
  if (!c.drops.some(isOpen)) return ["Nothing to watch", ""];
  if (c.drops.some((d) => d.current > 0 && !d.claimed)) return ["In progress", "active"];
  return ["Waiting for a channel", ""];
}

function twitchCampaignCard(c, account) {
  const [status, kind] = twitchCampaignStatus(c);
  const ends = c.ends_at && !isNaN(new Date(c.ends_at)) ? new Date(c.ends_at).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : "";
  const channels = c.allowed ? c.allowed.map((a) => a.name).slice(0, 6).join(", ") + (c.allowed.length > 6 ? ` +${c.allowed.length - 6}` : "") : "Any channel with drops";
  return h("div", { class: "card campaign" },
    h("div", { class: "campaign-top" },
      c.game_image ? h("img", { src: boxArt(c.game_image), alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : null,
      h("div", {},
        h("b", {}, c.name, c.priority > 0 && !c.added && c.drops.some(isOpen) ? h("span", {
          class: "badge auto", title: "Farmed without adding it: it can run on a channel you follow" + (c.anywhere ? ", or the top stream" : "") + ". Add it to put it first.",
        }, "Auto") : null),
        h("div", { class: "meta" }, [c.game, ends ? `ends ${ends}` : "", account].filter(Boolean).join(" · ")),
        h("div", { class: "meta" }, `Channels: ${channels}`),
        ...c.drops.map((d) => {
          const image = d.benefits?.[0]?.image;
          const done = d.claimed || (d.required && d.current >= d.required);
          return h("div", { class: "tw-drop" },
            image ? h("img", { src: image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : h("span", { class: "tile-img" }),
            h("div", {},
              h("div", {}, d.name, " ", h("span", { class: `muted small${done ? " done" : ""}` },
                d.claimed ? "Claimed" : d.subs ? `needs ${d.subs} sub(s)` : `${d.current} / ${d.required} min`)),
              d.subs ? null : bar(d.required ? d.current * 100 / d.required : 0, cssVar("--twitch"))));
        }))),
    h("div", { class: "actions" },
      h("span", { class: `badge ${kind}` }, status),
      !c.connected && c.link_url ? h("a", { class: "button", href: c.link_url, target: "_blank", rel: "noopener" }, "Link account") : null,
      twitchAddButton(c, kind)));
}

// Add: farm this campaign first, on a channel you follow or else the biggest stream with drops on.
function twitchAddButton(c, kind) {
  if (kind === "claimed") return null;
  // Sub drops come from subscribing, not watching: adding them can't help.
  if (!c.drops.some((d) => !d.claimed && !d.subs && d.required > 0)) {
    return null;
  }
  const added = (state.settings?.twitch_added_drops || []).includes(c.id);
  const upcoming = c.upcoming || Date.parse(c.starts_at) > Date.now();
  return h("button", {
    class: added ? "" : "primary",
    title: added ? "Stop putting this campaign first" : "Farm this one first: on a channel you follow, otherwise the biggest stream with drops",
    onclick: async (event) => {
      event.target.disabled = true;
      const list = (state.settings?.twitch_added_drops || []).filter((id) => id !== c.id);
      if (!added) list.push(c.id);
      const result = await command("update_settings", { twitch_added_drops: list });
      if (result.ok) {
        state.settings = { ...(state.settings || {}), twitch_added_drops: list };
        toast(added ? "Removed" : "Added", added ? c.name : upcoming ? `${c.name} — farming starts when the drop begins` : c.name);
        setTimeout(() => loadTwitchDrops(), 4000);
      }
      renderTwitchCampaigns();
    },
  }, added ? "Remove" : upcoming ? "Add for later" : "Add");
}

function renderTwitchCampaigns() {
  const signedIn = (state.twitch_accounts || []).length;
  const pick = $("twitch-drops-account").value;
  const shown = twitchDrops.filter((a) => !pick || a.login === pick);
  const list = [];
  for (const account of shown) for (const c of account.campaigns || []) list.push([c, shown.length > 1 ? account.login : ""]);
  $("twitch-drops-note").textContent = !signedIn
    ? "Add a Twitch account on the Accounts page to see its drops."
    : "Drops are farmed by themselves; which channels count is under Twitch drops in Settings. Add a campaign to put it first and let it use the top stream when none of your channels is live. Set the order on the Main menu. Finished drops are claimed for you.";
  const now = Date.now();
  const upcoming = (c) => c.upcoming || Date.parse(c.starts_at) > now;
  const ended = (c) => Date.parse(c.ends_at) <= now;
  const rank = (c) => ({ active: 0, warn: 1, "": 2, claimed: 3 }[twitchCampaignStatus(c)[1]] ?? 2);
  const byRank = (a, b) => rank(a[0]) - rank(b[0]) || String(a[0].ends_at).localeCompare(String(b[0].ends_at));
  const byStart = (a, b) => String(a[0].starts_at).localeCompare(String(b[0].starts_at));
  const bare = (c) => !c.drops.length;  // Twitch shared no details
  const groups = [
    ["tw-active", "Active", list.filter(([c]) => !bare(c) && !upcoming(c) && !ended(c) && rank(c) < 3).sort(byRank), false],
    ["tw-upcoming", "Upcoming", list.filter(([c]) => !bare(c) && upcoming(c) && !ended(c)).sort(byStart), true],
    ["tw-done", "Claimed", list.filter(([c]) => !bare(c) && !upcoming(c) && !ended(c) && rank(c) === 3).sort(byRank), true],
    ["tw-other", "Other", list.filter(([c]) => bare(c) && !ended(c)).sort(byRank), true],
  ];
  const nodes = [];
  for (const [key, title, items, collapsible] of groups) {
    if (!items.length) continue;
    const grid = h("div", { class: "grid wide" }, ...items.map(([c, account]) => twitchCampaignCard(c, account)));
    if (!collapsible) { nodes.push(h("h2", { class: "group-title" }, `${title} (${items.length})`), grid); continue; }
    const details = h("details", { class: "group" }, h("summary", { class: "group-title" }, `${title} (${items.length})`,
      key === "tw-other" ? h("span", { class: "muted small" }, " · running on channels you follow; Twitch shares no drop details for these") : null), grid);
    details.open = openGroups.has(key);
    details.addEventListener("toggle", () => { if (details.open) openGroups.add(key); else openGroups.delete(key); });
    nodes.push(details);
  }
  const count = groups.reduce((n, g) => n + g[2].length, 0);
  const errors = shown.filter((a) => a.error).map((a) => (shown.length > 1 ? `${a.login}: ` : "") + a.error);
  if (errors.length) {
    twitchRefreshing = false;
    $("twitch-drops-refresh").disabled = false;
    nodes.unshift(h("p", { class: "notice warn" }, `Couldn't update the Twitch drops. ${errors.join(" · ")}`));
  }
  const synced = shown.map((a) => Date.parse(a.synced)).filter((t) => t > 0).sort().pop();
  const when = synced ? new Date(synced).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) : "";
  twitchStatus(!signedIn ? "" : twitchRefreshing ? (count ? `${count} campaigns. Updating from Twitch…` : "Loading Twitch drops…")
    : count ? `${count} campaigns${when ? ` · checked ${when}` : ""}.` : "");
  $("twitch-campaigns").replaceChildren(...(nodes.length ? nodes
    : [h("p", { class: "empty muted" }, !signedIn ? "" : twitchRefreshing || (!synced && !errors.length) ? "Loading Twitch drops…" : errors.length ? "" : "No Twitch drop campaigns right now.")]));
}

// Main menu, Twitch column: the campaigns in the order they're farmed. The arrows set your own order;
// campaigns you didn't ask for (only on channels you follow) fold away under "show".
let showAllTwitch = false;

function renderTwitchQueue() {
  const signedIn = (state.twitch_accounts || []).length > 0;
  $("twitch-col").classList.toggle("hidden", !signedIn);
  $("queues").classList.toggle("single", !signedIn);
  if (!signedIn) return;
  const ranked = [];
  const linking = [];
  for (const account of twitchDrops) {
    for (const c of account.campaigns || []) {
      if (c.priority > 0) ranked.push([c, account.login]);
      else if (!c.connected && c.cares && c.drops.some(isOpen) && !c.upcoming) linking.push([c, account.login]);
    }
  }
  ranked.sort((a, b) => a[0].priority - b[0].priority);
  const paused = !!state.settings?.twitch_drops_paused;
  const ids = [...new Set(ranked.map(([c]) => c.id))];
  const started = (c) => c.drops.some((d) => d.current > 0 && !d.claimed);
  const important = ([c]) => c.watching || c.cares || c.added || started(c);
  const foldable = ranked.filter((r) => !important(r)).length;
  const shown = ranked.filter((r) => showAllTwitch || important(r));
  const hidden = ranked.length - shown.length;
  const move = async (id, direction) => {
    const list = [...ids];
    const at = list.indexOf(id), to = direction === "up" ? at - 1 : at + 1;
    if (at < 0 || to < 0 || to >= list.length) return;
    [list[at], list[to]] = [list[to], list[at]];
    const result = await command("update_settings", { twitch_drop_order: list });
    if (result.ok) { state.settings = { ...(state.settings || {}), twitch_drop_order: list }; setTimeout(() => loadTwitchDrops(), 1500); }
  };
  const many = new Set(ranked.map(([, login]) => login)).size > 1;
  const finding = new Set(twitchSearching());
  const rows = shown.map(([c, login]) => {
    const open = c.drops.filter(isOpen);
    const d = open.find((x) => x.current < x.required) || open[0] || c.drops[0] || { name: c.name, current: 0, required: 0 };
    const fallback = (state.settings?.twitch_drops_mode || "auto") === "auto";
    const claiming = !d.claimed && d.required > 0 && d.current >= d.required;
    const status = paused ? "Stopped" : claiming ? "Claiming…" : c.watching ? "Watching" : finding.has(login) ? "Starting…" : c.anywhere ? "No channel live" : fallback ? "In line" : "Waiting for a channel you follow";
    const tip = claiming ? "Fully watched. Twitch hands it out shortly and it gets claimed then." : c.watching ? "" : c.anywhere ? "No live stream with drops for this game right now."
      : fallback ? "Runs on a channel you follow when one streams the game, or on the top stream when nothing above it can run."
      : "Waits until a channel you follow streams this game. Add it to let it use the top stream.";
    return queueRow(
      orderArrows(ids.indexOf(c.id), ids.length, (direction) => move(c.id, direction)),
      [h("div", { class: "drop-cell" },
        c.game_image ? h("img", { class: "game-icon", src: boxArt(c.game_image), alt: "", loading: "lazy" }) : h("span", { class: "game-icon letter" }, (c.game || "?").slice(0, 1)),
        h("div", { class: "drop-body" },
          h("div", { class: "drop-title" }, d.name, autoBadge(c)),
          h("div", { class: "url" }, `${c.game} · ${c.name}`),
          bar(d.required ? d.current * 100 / d.required : 0, cssVar("--twitch")),
          h("div", { class: "qmeta" }, [c.watching, d.required ? `${clock(d.current * 60)} / ${clock(d.required * 60)}` : "", many ? login : "",
            c.connected ? "" : "link your account to claim"].filter(Boolean).join(" · "))))],
      h("span", { class: `badge${c.watching ? " active" : ""}`, title: tip }, status),
      c.added ? h("button", { class: "link", title: "Remove from the queue", "aria-label": "Remove", onclick: async () => {
        const added = (state.settings?.twitch_added_drops || []).filter((x) => x !== c.id);
        const order = (state.settings?.twitch_drop_order || []).filter((x) => x !== c.id);
        const result = await command("update_settings", { twitch_added_drops: added, twitch_drop_order: order });
        if (result.ok) { state.settings = { ...(state.settings || {}), twitch_added_drops: added, twitch_drop_order: order }; setTimeout(() => loadTwitchDrops(), 1500); }
      } }, "✕") : null);
  });
  if (foldable) {
    rows.push(h("div", { class: "qrow note-row" }, h("div", {}),
      h("div", { class: "muted small" }, showAllTwitch
        ? "Showing every campaign that can run on a channel you follow. "
        : `${hidden} more campaign${hidden === 1 ? "" : "s"} can run on channels you follow. `,
        h("button", { class: "link", onclick: () => { showAllTwitch = !showAllTwitch; renderTwitchQueue(); } }, showAllTwitch ? "Show fewer" : "Show them"))));
  }
  for (const [c, login] of linking) {
    rows.push(queueRow(null,
      [h("div", { class: "drop-cell" },
        c.game_image ? h("img", { class: "game-icon", src: boxArt(c.game_image), alt: "", loading: "lazy" }) : h("span", { class: "game-icon letter" }, (c.game || "?").slice(0, 1)),
        h("div", { class: "drop-body" },
          h("div", { class: "drop-title" }, c.name),
          h("div", { class: "url" }, `${c.game}${many ? ` · ${login}` : ""}`),
          h("div", { class: "qmeta" }, "Link your game account to Twitch, or this campaign won't count.")))],
      c.link_url ? h("a", { class: "button", href: c.link_url, target: "_blank", rel: "noopener" }, "Link account") : h("span", { class: "badge warn" }, "Link your account"),
      null));
  }
  const live = new Set((state.twitch_accounts || []).flatMap((a) => (a.watching || []).map((n) => `${a.login}|${n.toLowerCase()}`)));
  const manual = (state.settings?.twitch_manual || []).map((e) => {
    const on = live.has(`${e.account}|${e.channel}`);
    const watched = Number(e.watched || 0), target = Number(e.minutes || 0) * 60;
    return queueRow(null,
      [h("div", { class: "drop-cell" }, h("span", { class: "game-icon letter" }, e.channel.slice(0, 1).toUpperCase()),
        h("div", { class: "drop-body" },
          h("div", { class: "drop-title" }, e.channel),
          h("div", { class: "url" }, `twitch.tv/${e.channel}`),
          target ? bar(watched * 100 / target, cssVar("--twitch")) : null,
          h("div", { class: "qmeta" }, [target ? `${clock(watched)} / ${clock(target)}` : `watched ${clock(watched)}`, many ? e.account : ""].filter(Boolean).join(" · "))))],
      h("span", { class: `badge${on && !paused ? " active" : ""}` }, on ? "Watching" : "Waiting for live"),
      h("button", { class: "link", title: "Remove", "aria-label": "Remove", onclick: () => command("remove_twitch_link", { id: e.id }) }, "✕"));
  });
  rows.unshift(...manual);
  $("twitch-queue").replaceChildren(...rows);
  $("twitch-queue-empty").classList.toggle("hidden", rows.length > 0);
}

function renderEarning() {
  const accounts = (state.twitch_accounts || []).filter((a) => a.state === "running");
  const cards = [];
  for (const a of accounts) {
    const target = twitchDrops.find((t) => t.login === a.login)?.target;
    for (const name of a.watching || []) {
      if (name === target) continue;  // shown under Now watching
      cards.push(h("div", { class: "card earn-card" },
        h("div", {}, h("span", { class: "twitch-chip" }, "Twitch"), h("b", {}, name)),
        h("div", { class: "meta" }, (state.settings?.twitch_manual || []).some((e) => e.account === a.login && e.channel === name.toLowerCase())
          ? "Added with Add link, earning points" : "Earning points"),
        accounts.length > 1 ? h("div", { class: "meta" }, a.login) : null));
    }
    const rest = (a.online || 0) - (a.watching || []).length;
    if (rest > 0) cards.push(h("div", { class: "card earn-card" },
      h("div", {}, `${rest} more live`), h("div", { class: "meta" }, "In chat; chests, raids and predictions on")));
  }
  $("earning").classList.toggle("hidden", !cards.length);
  $("earning-cards").replaceChildren(...cards);
}

// ---- rewards -------------------------------------------------------------------

const RARITY = ["common", "uncommon", "rare", "epic", "legendary", "mythic"];
const RARITY_COLOR = { common: "#888780", uncommon: "#639922", rare: "#378add", epic: "#7f77dd", legendary: "#ba7517", mythic: "#e24b4a" };

async function loadHistory() {
  const result = await command("reward_history");
  if (result.history) { rewardHistory = result.history; renderHistory(); }
}
$("rewards-refresh").onclick = () => { loadHistory(); loadDrops(); command("state"); };

// Rewards has two tabs: Drops (claimed drops, the default) and Reward cases.
let rewardsTab = "drops";
function showRewardsTab(tab) {
  if (!document.querySelector(`#rewards-tabs [data-rtab="${tab}"]`)) tab = "drops";
  document.querySelectorAll("#rewards-tabs [data-rtab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.rtab === tab);
    b.setAttribute("aria-selected", b.dataset.rtab === tab ? "true" : "false");
  });
  rewardsTab = tab;
  document.querySelectorAll("[data-rpanel]").forEach((p) => p.classList.toggle("hidden", p.dataset.rpanel !== tab));
  syncHash();
}
document.querySelectorAll("#rewards-tabs [data-rtab]").forEach((b) => b.addEventListener("click", () => showRewardsTab(b.dataset.rtab)));
showRewardsTab("drops");

async function loadDrops() {
  const result = await command("drop_history");
  if (result.history) { dropHistory = result.history; renderDrops(); }
}
["df-platform", "df-game", "df-account"].forEach((id) => $(id).addEventListener("change", renderDropRows));
$("df-search").addEventListener("input", renderDropRows);

// Fills a filter with "All …" plus every value in the history, keeping the current choice.
function fillFilter(id, all, values) {
  const current = $(id).value;
  const options = [...new Set(values.filter(Boolean))].sort((a, b) => a.localeCompare(b));
  $(id).replaceChildren(h("option", { value: "" }, all), ...options.map((v) => h("option", { value: v }, v)));
  $(id).value = options.includes(current) ? current : "";
}

function renderDrops() {
  const weekAgo = Date.now() - 7 * 864e5;
  $("st-drops").textContent = dropHistory.length;
  $("st-week").textContent = dropHistory.filter((d) => d.claimed_at && new Date(d.claimed_at).getTime() >= weekAgo).length;
  $("st-games").textContent = new Set(dropHistory.map((d) => d.game).filter(Boolean)).size;
  $("st-accounts").textContent = new Set(dropHistory.map((d) => d.account).filter(Boolean)).size;
  fillFilter("df-game", "All games", dropHistory.map((d) => d.game));
  fillFilter("df-account", "All accounts", dropHistory.map((d) => d.account));
  renderDropRows();
}

// Kick keeps no claim time: older drops show the end of their campaign (or today while it runs).
function dropTime(value, d = {}) {
  if (!value) {
    if (!d.campaign_ends_at) return "Earlier";
    const by = new Date(Math.min(Date.now(), new Date(d.campaign_ends_at).getTime()));
    return isNaN(by) ? "Earlier" : `~${by.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}`;
  }
  const when = new Date(value);
  if (isNaN(when)) return "";
  const time = when.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(when).setHours(0, 0, 0, 0)) / 864e5);
  if (days === 0) return `Today, ${time}`;
  if (days === 1) return `Yesterday, ${time}`;
  return `${when.toLocaleDateString(undefined, { day: "numeric", month: "short" })}, ${time}`;
}

function dropTip(d) {
  if (d.claimed_at) return new Date(d.claimed_at).toLocaleString();
  if (!d.campaign_ends_at) return "Claimed before StreamDrop Miner kept this list";
  const day = (v, year) => new Date(v).toLocaleDateString(undefined, { day: "numeric", month: "short", ...(year ? { year: "numeric" } : {}) });
  const from = d.campaign_starts_at ? `${day(d.campaign_starts_at)} to ` : "before ";
  return `Kick doesn't keep the claim date. It was claimed during the campaign, ${from}${day(d.campaign_ends_at, true)}.`;
}

function renderDropRows() {
  const platform = $("df-platform").value, game = $("df-game").value, account = $("df-account").value;
  const search = $("df-search").value.trim().toLowerCase();
  const shown = dropHistory.filter((d) => (!platform || (d.platform || "kick") === platform) && (!game || d.game === game)
    && (!account || d.account === account)
    && (!search || [d.reward, d.campaign, d.game, d.account].join(" ").toLowerCase().includes(search)))
    // newest first; a Kick drop without a claim time counts from its campaign's start, the earliest it can be
    .map((d) => [Date.parse(d.claimed_at || d.campaign_starts_at || d.campaign_ends_at || "") || 0, d])
    .sort((a, b) => b[0] - a[0]).map(([, d]) => d);
  $("drops-empty").textContent = dropHistory.length
    ? "No drops match. Try another platform, game or account, or clear the search."
    : "No drops claimed yet. Drops are claimed automatically when they finish and show up here, together with the ones your accounts already had.";
  $("drops-empty").classList.toggle("hidden", shown.length > 0);
  $("drop-history").replaceChildren(...shown.map((d) => {
    const image = imageUrl(d.image || d.game_image);
    const platformName = d.platform === "twitch" ? "Twitch" : "Kick";
    return h("tr", {},
      h("td", { style: "width:52px" }, image ? h("img", { class: "thumb drop-thumb", src: image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : h("div", { class: "thumb drop-thumb" })),
      h("td", {}, h("b", {}, d.reward || ""), h("div", { class: "url" }, d.campaign || ""),
        h("div", { class: "url drop-more" }, [d.game, d.account].filter(Boolean).join(" · "))),
      h("td", { class: "wide-only" }, d.game || ""),
      h("td", { class: "wide-only" }, d.account || ""),
      h("td", { class: "muted", title: dropTip(d) }, dropTime(d.claimed_at, d)),
      h("td", {}, h("span", { class: `rarity platform-${d.platform === "twitch" ? "twitch" : "kick"}` }, platformName)));
  }));
}

$("accounts-check").onclick = async () => {
  $("accounts-check").disabled = true;
  const result = await command("check_accounts");
  $("accounts-check").disabled = false;
  if (result.ok) toast("Logins checked", (state.accounts || []).map((a) => `${a.name}: ${a.login_status === "ok" ? "works" : a.login_status === "expired" ? "sign in again" : "unknown"}`).join(", ") || "No accounts.");
};

// Kick watch streak and level per account, read from Kick's API.
// Level and streak of one account, in the menu above Settings; a picker when there are several.
function renderProfiles() {
  const accounts = (state.accounts || []).filter((a) => a.level != null || a.streak != null);
  const box = $("nav-profile");
  if (!accounts.length) { box.replaceChildren(); return; }
  const chosen = accounts.find((a) => a.id === state.settings?.profile_account) || accounts[0];
  const a = chosen;
  const picker = accounts.length > 1
    ? h("select", { class: "profile-pick", title: "Account shown here",
        onchange: (e) => command("update_settings", { profile_account: e.target.value }) },
      ...accounts.map((x) => h("option", { value: x.id, selected: x.id === a.id ? "" : null }, x.name || x.id)))
    : h("b", { class: "profile-name" }, a.name || a.id);
  box.replaceChildren(h("div", { class: "profile" },
    a.level_badge ? h("img", { src: a.level_badge, alt: "", referrerpolicy: "no-referrer" }) : null,
    h("div", { class: "profile-main" },
      picker,
      a.level != null ? h("div", { class: "meta" }, h("span", { class: "kick-chip" }, "Kick"), `Level ${a.level}`) : null,
      a.level_progress != null ? h("div", { class: "bar", title: `${Math.round(a.level_progress * 100)}% to level ${a.level + 1}` },
        h("span", { style: `width:${Math.round(a.level_progress * 100)}%` })) : null),
    a.streak != null ? h("div", { class: "streak" }, h("b", {}, String(a.streak)), h("span", { class: "muted small" }, "day streak")) : null));
}

function renderCases() {
  const cases = state.reward_cases || [];
  $("cases-title").classList.toggle("hidden", !cases.length);
  const color = cssVar("--case");
  $("cases").replaceChildren(...cases.map((c) => {
    let detail = c.account;
    if (c.ends_at) {
      const ends = new Date(new Date(c.ends_at).getTime() - 1000);
      if (!isNaN(ends)) detail += ` · event until ${ends.toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
    }
    return h("div", { class: "card" }, h("b", {}, c.name), h("div", { class: "sub" }, detail),
      bar(c.target_seconds ? c.watched_seconds * 100 / c.target_seconds : 0, color), h("div", { class: "sub" }, caseText(c)));
  }));
}

function renderHistory() {
  const duplicates = rewardHistory.filter((e) => e.duplicate);
  const minutes = duplicates.reduce((sum, e) => sum + (e.watch_minutes || 0), 0);
  const best = rewardHistory.filter((e) => !e.duplicate).sort((a, b) => RARITY.indexOf(b.rarity) - RARITY.indexOf(a.rarity))[0];
  $("st-opened").textContent = rewardHistory.length;
  $("st-new").textContent = rewardHistory.length - duplicates.length;
  $("st-dup").textContent = minutes ? `${duplicates.length} · +${minutes} min` : duplicates.length;
  $("st-best").textContent = best ? cap(best.rarity || "item") : "-";
  $("history-empty").classList.toggle("hidden", rewardHistory.length > 0);
  $("history").replaceChildren(...rewardHistory.map((e) => {
    const color = e.duplicate ? RARITY_COLOR.common : RARITY_COLOR[e.rarity] || RARITY_COLOR.common;
    const title = e.duplicate ? (e.watch_minutes ? `Duplicate · +${e.watch_minutes} min watch time` : "Duplicate") : [caseItemName(e.item), e.type].filter(Boolean).join(" ");
    const when = new Date(e.claimed_at);
    // Kick gives some cases a date only (midnight UTC): no made-up time then
    const dateOnly = !isNaN(when) && when.getUTCHours() === 0 && when.getUTCMinutes() === 0 && when.getUTCSeconds() === 0;
    return h("tr", {},
      h("td", { style: "width:56px" }, e.image ? h("img", { class: "thumb", src: e.image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : h("div", { class: "thumb" })),
      h("td", {}, h("b", {}, title), h("div", { class: "url" }, e.case || "")),
      h("td", {}, h("span", { class: "rarity", style: `color:${color};border-color:${color}` }, e.duplicate ? "Duplicate" : cap(e.rarity || "item"))),
      h("td", {}, e.account || ""),
      h("td", { class: "muted" }, isNaN(when) ? "" : when.toLocaleString(undefined, dateOnly
        ? { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" }
        : { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })));
  }));
}
// Kick's internal names for some items ("placeholderxp") as people read them ("XP").
function caseItemName(item) {
  const m = /^placeholder[ _-]?([a-z0-9]+)$/i.exec(String(item || ""));
  if (!m) return item;
  return m[1].length <= 3 ? m[1].toUpperCase() : cap(m[1].toLowerCase());
}
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);

// ---- logs ----------------------------------------------------------------------

function addLog(log) {
  logs.push(log);
  if (logs.length > 2000) logs.shift();
  const box = $("logs");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  const site = log.platform === "twitch" ? h("span", { class: "twitch-chip log-site" }, "Twitch")
    : log.platform === "kick" ? h("span", { class: "kick-chip log-site" }, "Kick") : null;
  const line = h("div", { "data-platform": log.platform || "" }, `[${log.time || ""}] `, site, log.message);
  line.hidden = !!logTab && log.platform !== logTab;
  box.append(line);
  while (box.childNodes.length > 2000) box.firstChild.remove();
  if (atBottom) box.scrollTop = box.scrollHeight;
}
// All, Kick or Twitch; general lines (settings, backups) show under All only.
let logTab = "";
function showLogTab(tab) {
  if (!document.querySelector(`#log-tabs [data-ltab="${tab}"]`)) tab = "";
  logTab = tab;
  $("logs").classList.toggle("one-site", !!tab);
  document.querySelectorAll("#log-tabs [data-ltab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.ltab === tab);
    b.setAttribute("aria-selected", b.dataset.ltab === tab ? "true" : "false");
  });
  for (const line of $("logs").children) line.hidden = !!tab && line.dataset.platform !== tab;
  $("logs").scrollTop = $("logs").scrollHeight;
  syncHash();
}
document.querySelectorAll("#log-tabs [data-ltab]").forEach((b) => b.addEventListener("click", () => showLogTab(b.dataset.ltab)));
showLogTab("");
// On (re)connecting, the container sends its latest lines; lines cleared here stay hidden.
let logsClearedAt = "";
function showLogHistory(history) {
  logs.length = 0;
  $("logs").replaceChildren();
  const start = logsClearedAt ? history.findIndex((l) => logKey(l) === logsClearedAt) + 1 : 0;
  history.slice(Math.max(0, start)).forEach(addLog);
  $("logs").scrollTop = $("logs").scrollHeight;
}
const logKey = (log) => `${log.time}|${log.message}`;
$("logs-clear").onclick = () => {
  if (logs.length) logsClearedAt = logKey(logs[logs.length - 1]);
  logs.length = 0;
  $("logs").replaceChildren();
};

// ---- accounts ------------------------------------------------------------------

// Kick and Twitch accounts share one row layout: name, site, status with a detail line, and the same buttons.
function accountRow({ name, handle, site, badge, badgeClass, detail, signIn, rename, remove }) {
  return h("tr", {},
    h("td", {}, h("b", {}, name), handle ? h("div", { class: "meta" }, `@${handle}`) : null),
    h("td", {}, h("span", { class: `rarity platform-${site}` }, site === "twitch" ? "Twitch" : "Kick")),
    h("td", {}, h("span", { class: `badge ${badgeClass || ""}` }, badge), detail ? h("div", { class: "meta" }, detail) : null),
    h("td", { style: "text-align:right" },
      h("button", { class: "link", onclick: signIn }, "Sign in again"),
      h("button", { class: "link", onclick: rename }, "Rename"),
      h("button", { class: "link danger", onclick: remove }, "Remove")));
}

const TWITCH_STATES = { running: "Signed in · earning points", sign_in: "Sign in again", error: "Paused, retrying", off: "Signed in · points off" };

function twitchRow(a) {
  const watching = twitchWatching().filter((w) => w.login === a.login).map((w) => w.channel);
  const detail = a.state === "running"
    ? [`${a.online} of ${a.channels} followed channels live`, a.watching.length ? `watching ${a.watching.join(", ")}` : ""].filter(Boolean).join(" · ")
    : a.error || "";
  return accountRow({
    name: a.name, handle: a.login, site: "twitch",
    badge: TWITCH_STATES[a.state] || "Starting", badgeClass: a.state === "running" ? "active" : a.state === "sign_in" ? "expired" : "",
    detail: [detail, watching.length ? `drops on ${watching.join(", ")}` : ""].filter(Boolean).join(" · "),
    signIn: startTwitchLogin,
    rename: () => { const name = prompt(`Name shown here (the Twitch account stays @${a.login})`, a.name); if (name) command("twitch_rename_account", { login: a.login, name }); },
    remove: () => { if (confirm(`Remove ${a.name}? This signs it out of Twitch here; its points history stays.`)) command("twitch_remove_account", { login: a.login }); },
  });
}

let twitchLoginId = "";
async function startTwitchLogin() {
  const result = await command("twitch_login_start");
  if (!result.ok) { toast("Twitch sign-in", result.error || "Didn't work"); return; }
  twitchLoginId = result.login_id;
  $("twitch-login-code").textContent = result.user_code;
  $("twitch-login-link").href = result.verification_uri;
  $("twitch-login-status").textContent = "Waiting for you to enter the code...";
  $("twitch-login").classList.remove("hidden");
  $("twitch-login").scrollIntoView({ behavior: "smooth", block: "nearest" });
}
function twitchLoginDone(event) {
  if (event.login_id !== twitchLoginId) return;
  if (event.ok) { $("twitch-login").classList.add("hidden"); twitchLoginId = ""; toast("Twitch", `Signed in as ${event.login}`); command("state"); }
  else $("twitch-login-status").textContent = event.error || "Sign-in failed.";
}
$("twitch-login-start").onclick = startTwitchLogin;
$("twitch-login-cancel").onclick = () => { command("twitch_login_cancel", { login_id: twitchLoginId }); twitchLoginId = ""; $("twitch-login").classList.add("hidden"); };
// navigator.clipboard only works on https or localhost; the Docker page is often plain http on the LAN
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall back below */ }
  const area = h("textarea", { style: "position:fixed;opacity:0" }, text);
  document.body.append(area);
  area.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  area.remove();
  return ok;
}
for (const id of ["twitch-login-copy"]) {
  $(id).onclick = async () => {
    const ok = await copyText($("twitch-login-code").textContent);
    const button = $(id), label = button.textContent;
    button.textContent = ok ? "Copied" : "Select the code and copy it";
    setTimeout(() => { button.textContent = label; }, 1800);
  };
}

function renderAccounts() {
  const accounts = state.accounts || [], twitch = state.twitch_accounts || [];
  $("accounts-empty").classList.toggle("hidden", accounts.length + twitch.length > 0);
  $("accounts").replaceChildren(...accounts.map((a) => {
    const items = (state.items || []).filter((i) => i.account === a.name && !String(i.id || "").startsWith("farm:"));
    const watching = items.filter((i) => i.status === "Watching").map((i) => i.creator).filter(Boolean);
    return accountRow({
      name: a.name || a.id, handle: a.kick_username || "", site: "kick",
      badge: a.login_status === "expired" ? "Sign in again" : a.login_status === "ok" || a.cookies_valid ? "Signed in · checked with Kick" : "Sign in again",
      badgeClass: a.login_status === "expired" ? "expired" : a.login_status === "ok" ? "active" : "",
      detail: [`${items.length} drop${items.length === 1 ? "" : "s"} in the queue`, watching.length ? `watching ${watching.join(", ")}` : ""].filter(Boolean).join(" · "),
      signIn: () => startLogin(a.id),
      rename: () => { const name = prompt(`Name shown here${a.kick_username ? ` (the Kick account stays @${a.kick_username})` : ""}`, a.name); if (name) command("rename_account", { account_id: a.id, name }); },
      remove: () => { if (confirm(`Remove ${a.name}? Its saved Kick login is deleted.`)) command("remove_account", { account_id: a.id }); },
    });
  }), ...twitch.map(twitchRow));
}

let info = { vnc: true, vnc_url: "", vnc_token: "" };
fetch("api/info").then((r) => r.json()).then((data) => {
  info = data;
  $("nav-version").textContent = info.version ? (info.version.startsWith("dev") ? info.version : `v${info.version}`) : "";
  $("quality").disabled = !!info.low_bandwidth;
  $("quality-note").textContent = info.low_bandwidth
    ? "Fixed at 160p, the lowest bandwidth. Set KDM_LOW_BANDWIDTH=0 on the container to choose."
    : "";
  renderVersion();
  showWhatsNew();
}).catch(() => {});

function vncUrl() {
  if (info.vnc_url) return info.vnc_url;
  // Through this page's own address and port, so a changed port mapping just works.
  const socket = encodeURIComponent(`vnc/websockify?token=${info.vnc_token}`);
  return `/vnc/vnc.html?autoconnect=1&resize=scale&path=${socket}`;
}

function loginStep(step, message = "") {
  for (const id of ["login-form", "login-code-form", "login-busy", "login-viewer"]) $(id).classList.toggle("hidden", id !== step);
  if (step === "login-viewer") {
    $("login-viewer-message").textContent = message;
    $("login-vnc").href = vncUrl();
    $("login-vnc").classList.toggle("hidden", !info.vnc);
    $("login-vnc-note").textContent = info.vnc ? "" : "The browser viewer is turned off (KDM_VNC=0); turn it on to finish here.";
  }
  if (step === "login-code-form") { $("login-code-message").textContent = message || "Enter the code Kick asks for: from your authenticator app, or the one Kick emailed you."; $("login-code").value = ""; $("login-code").focus(); }
  if (step === "login-busy") $("login-busy-text").textContent = message || "Signing in…";
}

function loginError(message) {
  $("login-error").textContent = message || "";
  $("login-error").classList.toggle("hidden", !message);
}

function closeLogin() {
  login = null;
  $("login").classList.add("hidden");
  $("login-password").value = "";
  loginError("");
}

async function startLogin(accountId = null) {
  loginError("");
  $("login").classList.remove("hidden");
  loginStep("login-busy", "Opening Kick in the container…");
  const result = await command("start_login", accountId ? { account_id: accountId } : {});
  if (!result.ok) { closeLogin(); return; }
  login = { login_id: result.login_id, account_id: result.account_id || accountId };
  loginStep("login-form");
  $("login-user").focus();
}

async function askName() {
  const name = prompt("Kick did not report the user name. Which account is this?");
  if (!name) return null;
  return command("finish_login", { ...login, account_name: name });
}

async function handleLoginResult(result, retryStep) {
  if (!result.ok && !result.needs_name) { loginStep(retryStep); loginError(result.error); return; }
  if (result.needs_name || result.step === "name") result = (await askName()) || { ok: false };
  if (result.step === "done" || (result.ok && result.account_id && !result.step)) {
    toast("Account saved", result.account_name || "");
    closeLogin();
    return;
  }
  if (result.step === "code") { loginError(""); loginStep("login-code-form", result.message); return; }
  if (result.step === "error") { loginStep(retryStep); loginError(result.message); return; }
  loginError("");
  loginStep("login-viewer", `${result.message || "Kick needs one more step."} Finish it in the container's browser:`);
}

$("login-start").onclick = () => startLogin();
$("login-form").onsubmit = async (event) => {
  event.preventDefault();
  if (!login) return;
  loginError("");
  loginStep("login-busy", "Signing in to Kick… this takes up to half a minute.");
  const result = await command("login_password", { ...login, user: $("login-user").value.trim(), password: $("login-password").value });
  $("login-password").value = "";
  handleLoginResult(result, "login-form");
};
$("login-code-form").onsubmit = async (event) => {
  event.preventDefault();
  if (!login) return;
  loginError("");
  loginStep("login-busy", "Checking the code…");
  handleLoginResult(await command("login_code", { ...login, code: $("login-code").value }), "login-code-form");
};
$("login-enter-code").onclick = () => loginStep("login-code-form");
$("login-use-viewer").onclick = () => loginStep("login-viewer", "Sign in to Kick in the container's browser:");
for (const button of document.querySelectorAll(".login-cancel")) {
  button.onclick = async () => {
    if (login) await command("cancel_login", login);
    closeLogin();
  };
}
$("login-finish").onclick = async () => {
  if (!login) return;
  loginError("");
  let result = await command("finish_login", login);
  if (result.needs_name) result = (await askName()) || { ok: false };
  if (result.ok) { toast("Account saved", result.account_name || ""); closeLogin(); }
  else if (result.error) loginError(`${result.error} Finish signing in first, then press Done.`);
};

// ---- settings --------------------------------------------------------------------

function renderSettings() {
  const settings = state.settings || {};
  // "Your games" are the ones on the games list (Settings, General); campaigns you Add always may use any channel.
function twitchModeNote() {
  $("twitch-drops-mode-note").textContent = {
    off: "No Twitch drops are farmed.",
    followed: "Drops only count on channels you follow that stream the game. Campaigns you Add on Browse drops may still use the top stream.",
    auto: "A channel you follow comes first. Campaigns you Add and games on your games list (Settings, General) use the top stream when none of yours is live. When none of those can run, the next campaign in your Twitch order on the Main menu runs on the top stream.",
    all: "A channel you follow comes first, otherwise the top stream with drops, for every Twitch campaign.",
  }[$("twitch-drops-mode").value] || "";
}
$("notify-batch").onchange = async () => {
  const result = await command("update_settings", { notify_batch_seconds: Number($("notify-batch").value) });
  if (result.ok) toast("Saved", "Notifications");
};
$("twitch-drops-mode").onchange = async () => {
  twitchModeNote();
  const result = await command("update_settings", { twitch_drops_mode: $("twitch-drops-mode").value });
  if (result.ok) toast("Saved", "Twitch drops");
};

document.querySelectorAll("[data-setting]").forEach((input) => { input.checked = !!settings[input.dataset.setting]; });
  if (document.activeElement !== $("twitch-drops-mode")) $("twitch-drops-mode").value = settings.twitch_drops_mode || "auto";
  if (document.activeElement !== $("notify-batch")) $("notify-batch").value = String(settings.notify_batch_seconds ?? 60);
  twitchModeNote();
  const set = [settings.discord_set && "Discord", settings.pushover_set && "Pushover"].filter(Boolean);
  // Saved keys show as their first three characters, e.g. "uQi***".
  $("discord-webhook").placeholder = settings.discord_hint ? `Saved: …/webhooks/${settings.discord_hint}` : "https://discord.com/api/webhooks/...";
  $("pushover-user").placeholder = settings.pushover_user_hint ? `Saved: ${settings.pushover_user_hint}` : "Your user key from pushover.net";
  $("pushover-token").placeholder = settings.pushover_token_hint ? `Saved: ${settings.pushover_token_hint}` : "Create an application on pushover.net";
  renderViewerSetting();
  renderNotifyTable(settings);
  renderAutoAdd(settings);
  $("notify-state").textContent = set.length ? `Saved: ${set.join(" and ")}. The keys are not shown again; enter new ones to replace them.` : "Nothing set yet.";
  if (document.activeElement !== $("farm-channel")) {
    $("farm-channel").value = (settings.farm_channel || "").replace(/^https?:\/\/(www\.)?kick\.com\//, "");
  }
  $("quality").value = settings.stream_quality || "160";
}
document.querySelectorAll("[data-setting]").forEach((input) =>
  input.addEventListener("change", () => command("update_settings", { [input.dataset.setting]: input.checked })));
$("quality").onchange = () => command("update_settings", { stream_quality: $("quality").value });
$("farm-channel").onchange = () => command("update_settings", { farm_channel: $("farm-channel").value.trim() });
$("delete-finished").onclick = () => command("delete_finished");

// ---- live events -------------------------------------------------------------------


// ---- Points (Twitch channel points) ------------------------------------------

const RANGES = [["7 days", 7], ["30 days", 30], ["90 days", 90], ["1 year", 365], ["All time", 0]];
const STRATEGIES = [
  ["SMART", "Smart", "Bets on the side most people pick, unless the gap is small: then on the side with the most points."],
  ["MOST_VOTED", "Most voted", "Bets on the side most people picked."],
  ["HIGH_ODDS", "High odds", "Bets on the side that pays out the most."],
  ["PERCENTAGE", "Best odds %", "Bets on the side with the best chance by odds."],
  ["SMART_MONEY", "Smart money", "Follows the side with the biggest single bet."],
  ["NUMBER_1", "Always side 1", "Always bets on the first side."],
  ["NUMBER_2", "Always side 2", "Always bets on the second side."],
];
const MARKER_COLORS = { streak: "#45c1ff", prediction: "#ffe045", win: "#36b535", lose: "#ff4545" };
let pointsChannels = [];
const openPoints = new Set();  // channels opened on the Points page, to show their rewards
const pointsRewards = {};  // "account|channel" -> twitch_rewards answer (or {loading} / {error})
let pointsTab = "channels";

for (const id of ["pt-range", "ph-range"]) {
  $(id).replaceChildren(...RANGES.map(([label, days]) => h("option", { value: days }, label)));
  $(id).value = "30";
}
$("bet-strategy").replaceChildren(...STRATEGIES.map(([value, label]) => h("option", { value }, label)));

const fmt = (n) => Number(n || 0).toLocaleString();
function shortNum(n) {
  if (n >= 1e6) return `${(n / 1e6).toLocaleString(undefined, { maximumFractionDigits: 2 })}M`;
  if (n >= 1e4) return `${(n / 1e3).toLocaleString(undefined, { maximumFractionDigits: 1 })}k`;
  return fmt(n);
}
const signed = (n) => `${n >= 0 ? "+" : ""}${fmt(n)}`;

function showPointsTab(tab) {
  if (!document.querySelector(`#points-tabs [data-ptab="${tab}"]`)) tab = "channels";
  pointsTab = tab;
  document.querySelectorAll("#points-tabs [data-ptab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.ptab === tab);
    b.setAttribute("aria-selected", b.dataset.ptab === tab ? "true" : "false");
  });
  document.querySelectorAll("[data-ppanel]").forEach((p) => p.classList.toggle("hidden", p.dataset.ppanel !== tab));
  if (tab === "history") loadPointsHistory();
  if (tab === "predictions") { loadPredictions(); fillBetSettings(); }
  syncHash();
}
document.querySelectorAll("#points-tabs [data-ptab]").forEach((b) => b.addEventListener("click", () => showPointsTab(b.dataset.ptab)));

// A filled line with coloured markers, as SVG; labels get enough digits to differ.
function lineChart(el, points, markers = []) {
  el.replaceChildren();
  if (!points.length) { el.append(h("p", { class: "muted empty" }, "No points yet")); return; }
  const W = el.clientWidth || 800, H = el.clientHeight || 160, L = 64, B = 22, T = 8, R = 8;
  const pw = W - L - R, ph = H - T - B;
  const minX = points[0][0];
  let maxX = points[points.length - 1][0];
  let minY = Math.min(...points.map((p) => p[1])), maxY = Math.max(...points.map((p) => p[1]));
  if (maxX === minX) maxX = minX + 1;
  if (maxY - minY < 1) { maxY += 1; minY = Math.max(0, minY - 1); }
  const pad = (maxY - minY) * 0.08; minY = Math.max(0, minY - pad); maxY += pad;
  const X = (x) => L + (x - minX) / (maxX - minX) * pw, Y = (y) => T + ph - (y - minY) / (maxY - minY) * ph;
  const step = (maxY - minY) / 3;
  const label = (v) => v >= 1e6 && step >= 1e3 ? `${(v / 1e6).toFixed(step >= 1e5 ? 1 : step >= 1e4 ? 2 : 3)}M`
    : v >= 1e4 && v < 1e6 && step >= 100 ? `${(v / 1e3).toFixed(step >= 1e3 ? 0 : 1)}k` : fmt(Math.round(v));
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("width", W); svg.setAttribute("height", H);
  const add = (tag, attrs, text) => {
    const n = document.createElementNS(ns, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text) n.textContent = text;
    svg.append(n);
    return n;
  };
  for (let i = 0; i <= 3; i++) {
    const v = minY + step * i, y = Y(v);
    add("line", { x1: L, x2: W - R, y1: y, y2: y, class: "grid-line" });
    add("text", { x: 0, y: y + 4, class: "axis" }, label(v));
  }
  const day = (x) => new Date(x).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  add("text", { x: X(minX), y: H - 4, class: "axis" }, day(minX));
  add("text", { x: X(maxX), y: H - 4, class: "axis", "text-anchor": "end" }, day(maxX));
  const line = points.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(" ");
  add("polygon", { points: `${X(minX)},${T + ph} ${line} ${X(maxX)},${T + ph}`, class: "area" });
  add("polyline", { points: line, class: "line" });
  for (const [x, kind, text] of markers) {
    if (x < minX || x > maxX) continue;
    let value = points[0][1];
    for (const p of points) { if (p[0] > x) break; value = p[1]; }
    const dot = add("circle", { cx: X(x), cy: Y(value), r: 4.5, fill: MARKER_COLORS[kind] || "#999", class: "marker" });
    const title = document.createElementNS(ns, "title");
    title.textContent = `${new Date(x).toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}  ${text}`;
    dot.append(title);
  }
  el.append(svg);
}

const channelKey = (c) => new Set(pointsChannels.map((x) => x.account)).size > 1 ? `${c.channel} (${c.account})` : c.channel;

function avatarColor(name) {
  const colors = ["#7c3aed", "#be185d", "#0e7490", "#a16207", "#4d7c0f", "#c2410c", "#2563eb", "#0f766e"];
  let hash = 17;
  for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) | 0;
  return colors[(hash & 0x7fffffff) % colors.length];
}

async function loadPoints() {
  const result = await command("points_overview", { days: Number($("pt-range").value) });
  if (!result.channels) return;
  pointsChannels = result.channels;
  $("pt-total").textContent = shortNum(result.total);
  $("pt-total").title = `${fmt(result.total)} points`;
  $("pt-total-label").textContent = `Points on ${pointsChannels.length} channel${pointsChannels.length === 1 ? "" : "s"}`;
  $("pt-today").textContent = signed(result.today);
  $("pt-streaks").textContent = fmt(result.streaks_month);
  $("pt-accounts").textContent = new Set(pointsChannels.map((c) => c.account).filter(Boolean)).size;
  lineChart($("pt-chart"), result.chart || []);
  fillFilter("pf-account", "All accounts", pointsChannels.map((c) => c.account));
  const before = $("ph-channel").value;
  fillHistoryChannels();
  // History opened before the channels were known (a link to #points/history): draw it now
  if (pointsTab === "history" && $("ph-channel").value !== before) loadPointsHistory();
  renderPointRows();
}

function renderPointRows() {
  const account = $("pf-account").value, search = $("pf-search").value.trim().toLowerCase();
  const shown = pointsChannels.filter((c) => (!account || c.account === account) && (!search || c.channel.includes(search)));
  $("points-empty").textContent = pointsChannels.length
    ? "No channel matches. Try another account or clear the search."
    : "No channel points yet. Import your old Twitch miner under Settings.";
  $("points-empty").classList.toggle("hidden", shown.length > 0);
  $("points-rows").replaceChildren(...shown.flatMap((c) => {
    const key = `${c.account}|${c.channel}`;
    const open = openPoints.has(key);
    const alerts = rewardAlerts(c).length;
    const row = h("tr", {
      class: `clickable${open ? " open" : ""}`, title: `Last change ${new Date(c.last_seen).toLocaleString()}. Click to see what you can buy.`,
      onclick: () => { if (open) openPoints.delete(key); else { openPoints.add(key); loadRewards(c); } renderPointRows(); },
    },
    h("td", {}, h("span", { class: "chev", "aria-hidden": "true" }, open ? "▾" : "▸"),
      h("span", { class: "avatar", style: `background:${avatarColor(c.channel)}` }, c.channel.slice(0, 1).toUpperCase()), h("b", {}, c.channel),
      alerts ? h("span", { class: "alert-count", title: `${alerts} points alert${alerts === 1 ? "" : "s"} on` }, `🔔 ${alerts}`) : null),
    h("td", { title: `${fmt(c.points)} points` }, h("b", {}, shortNum(c.points))),
    h("td", { class: c.today > 0 ? "gain" : c.today < 0 ? "loss" : "muted" }, signed(c.today)),
    h("td", { class: "wide-only muted" }, c.streak ? "Streak kept today" : ""),
    h("td", { class: "wide-only muted" }, c.account));
    return open ? [row, h("tr", { class: "rewards-row" }, h("td", { colspan: "5" }, rewardsPanel(c)))] : [row];
  }));
}

// The alerts set for a channel: reward ids.
function rewardAlerts(c) {
  return (state.settings?.twitch_reward_alerts || []).filter((a) => a.account === c.account && a.channel === c.channel).map((a) => a.reward_id);
}

async function loadRewards(c, refresh = false) {
  const key = `${c.account}|${c.channel}`;
  if (pointsRewards[key] && !pointsRewards[key].error && !refresh) return;
  pointsRewards[key] = { loading: true };
  const result = await command("twitch_rewards", { account: c.account, channel: c.channel, refresh });
  pointsRewards[key] = result.ok ? result : { error: result.error || "Couldn't load the rewards." };
  renderPointRows();
}

// What a channel sells for its points, each with a bar to its price and a bell for "tell me when I have enough".
function rewardsPanel(c) {
  const data = pointsRewards[`${c.account}|${c.channel}`] || { loading: true };
  const history = h("button", { class: "link", onclick: (e) => { e.stopPropagation(); $("ph-channel").value = channelKey(c); showPointsTab("history"); } }, "Points history");
  if (data.loading || data.error) {
    return h("div", { class: "rewards" }, h("div", { class: "rewards-head" }, h("span", { class: "muted" }, data.error || "Loading rewards…"), history));
  }
  const balance = typeof data.balance === "number" ? data.balance : c.points || 0;
  const alerts = new Set(rewardAlerts(c));
  const toggle = async (r, on) => {
    const result = await command("twitch_reward_alert", { account: c.account, channel: c.channel, reward_id: r.id, title: r.title, cost: r.cost, balance, on });
    if (!result.ok) return;
    const others = (state.settings?.twitch_reward_alerts || []).filter((a) => !(a.account === c.account && a.channel === c.channel && a.reward_id === r.id));
    state.settings = { ...(state.settings || {}), twitch_reward_alerts: on ? [...others, { account: c.account, channel: c.channel, reward_id: r.id, title: r.title, cost: r.cost }] : others };
    renderPointRows();
  };
  const rows = data.rewards.map((r) => {
    const on = alerts.has(r.id), enough = balance >= r.cost;
    const tags = [r.paused ? "paused" : "", r.sold_out ? "sold out" : "", r.sub_only ? "subs only" : ""].filter(Boolean);
    return h("div", { class: `reward${r.available ? "" : " unavailable"}`, title: r.prompt || "" },
      r.image ? h("img", { src: r.image, alt: "", loading: "lazy", style: r.color ? `background:${r.color}` : "" })
        : h("span", { class: "reward-icon", style: r.color ? `background:${r.color}` : "" }, "★"),
      h("div", { class: "reward-body" },
        h("div", {}, r.title, ...tags.map((t) => h("span", { class: "badge small-tag" }, t))),
        h("div", { class: "muted small" }, enough ? "You can buy this" : `${fmt(r.cost - balance)} to go`, on ? " · alert on" : "")),
      bar(Math.min(100, r.cost ? balance * 100 / r.cost : 100), cssVar("--twitch")),
      h("span", { class: `reward-cost${enough ? " gain" : ""}` }, fmt(r.cost)),
      h("button", { class: `bell${on ? " on" : ""}`, "aria-pressed": on ? "true" : "false",
        title: on ? "Alert on: you get a notification when you have enough points. Click to turn it off." : "Tell me when I have enough points for this",
        onclick: (e) => { e.stopPropagation(); toggle(r, !on); } }, on ? "🔔" : "🔕"));
  });
  return h("div", { class: "rewards" },
    h("div", { class: "rewards-head" },
      h("span", { class: "muted" }, !data.enabled ? "This channel has channel points switched off."
        : data.rewards.length ? "" : "This channel sells nothing for points right now."),
      history),
    ...rows);
}

async function loadPointsHistory() {
  const c = pointsChannels.find((x) => channelKey(x) === $("ph-channel").value);
  if (!c) { lineChart($("ph-chart"), []); $("ph-summary").textContent = ""; return; }
  const result = await command("points_channel", { account: c.account, channel: c.channel, days: Number($("ph-range").value) });
  const series = result.series || [];
  lineChart($("ph-chart"), series, result.events || []);
  const gained = series.length > 1 ? series[series.length - 1][1] - series[0][1] : 0;
  $("ph-summary").textContent = series.length ? `${signed(gained)} points in this period` : "Nothing in this period";
}

async function loadPredictions() {
  const result = await command("points_predictions");
  if (!result.predictions) return;
  $("bet-made").textContent = fmt(result.made); $("bet-won").textContent = fmt(result.won); $("bet-lost").textContent = fmt(result.lost);
  $("bet-empty").classList.toggle("hidden", result.predictions.length > 0);
  $("bet-rows").replaceChildren(...result.predictions.slice(0, 100).map((p) => h("tr", {},
    h("td", { style: "width:20px" }, h("span", { class: "dot", style: `background:${MARKER_COLORS[p.kind] || "#999"}` })),
    h("td", {}, h("b", {}, p.channel)), h("td", {}, p.text),
    h("td", { class: "muted wide-only" }, new Date(p.x).toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" })))));
}

let fillingBet = false;
function fillBetSettings() {
  const s = state.settings || {}, bet = s.twitch_bet || {};
  fillingBet = true;
  $("bet-on").checked = s.twitch_predictions !== false;
  $("bet-strategy").value = bet.strategy || "SMART";
  $("bet-percentage").value = bet.percentage ?? 5;
  $("bet-max").value = bet.max_points ?? 50000;
  $("bet-gap").value = bet.percentage_gap ?? 20;
  $("bet-delay").value = bet.delay ?? 6;
  $("bet-stealth").checked = !!bet.stealth_mode;
  fillingBet = false;
  updateBetControls();
}
function updateBetControls() {
  const strategy = STRATEGIES.find((x) => x[0] === $("bet-strategy").value) || STRATEGIES[0];
  $("bet-help").textContent = strategy[2];
  const on = $("bet-on").checked;
  for (const id of ["bet-strategy", "bet-percentage", "bet-max", "bet-delay", "bet-stealth"]) $(id).disabled = !on;
  $("bet-gap").disabled = !on || strategy[0] !== "SMART";
}
async function saveBet() {
  if (fillingBet) return;
  updateBetControls();
  const whole = (id) => Math.max(0, Math.round(Number($(id).value) || 0));
  const result = await command("update_settings", {
    twitch_predictions: $("bet-on").checked,
    twitch_bet: {
      strategy: $("bet-strategy").value, percentage: whole("bet-percentage"), max_points: whole("bet-max"),
      percentage_gap: whole("bet-gap"), delay: whole("bet-delay"), stealth_mode: $("bet-stealth").checked,
    },
  });
  if (result.ok === false) toast("Not saved", result.error || "");
}
for (const id of ["bet-on", "bet-strategy", "bet-percentage", "bet-max", "bet-gap", "bet-delay", "bet-stealth"]) $(id).addEventListener("change", saveBet);

$("pt-range").addEventListener("change", loadPoints);
$("pf-account").addEventListener("change", renderPointRows);
$("pf-search").addEventListener("input", renderPointRows);
$("ph-channel").addEventListener("change", loadPointsHistory);
$("ph-search").addEventListener("input", () => {
  const before = $("ph-channel").value;
  fillHistoryChannels();
  if ($("ph-channel").value !== before) loadPointsHistory();
});

// History's channel list, narrowed by the search box (channel or account name); keeps the choice when it still fits.
function fillHistoryChannels() {
  const search = $("ph-search").value.trim().toLowerCase();
  const picked = $("ph-channel").value;
  const keys = pointsChannels.filter((c) => !search || `${c.channel} ${c.account}`.toLowerCase().includes(search)).map(channelKey);
  $("ph-channel").replaceChildren(...(keys.length ? keys.map((k) => h("option", { value: k }, k)) : [h("option", { value: "" }, "No channel matches")]));
  $("ph-channel").value = keys.includes(picked) ? picked : (keys[0] || "");
}
$("ph-range").addEventListener("change", loadPointsHistory);
$("points-refresh").onclick = () => { loadPoints(); if (pointsTab === "history") loadPointsHistory(); if (pointsTab === "predictions") loadPredictions(); };
let resizeTimer = 0;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if ($("page-points").classList.contains("hidden")) return;
    loadPoints();
    if (pointsTab === "history") loadPointsHistory();
  }, 250);
});

$("import-zip").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.size > 220 * 1024 * 1024) {
    $("import-status").textContent = "That zip is too big (max about 220 MB). Leave out the cookies and old log backups.";
    return;
  }
  $("import-status").textContent = `Uploading ${file.name}...`;
  const data = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  }).catch(() => "");
  const result = await command("twitch_import", { zip_b64: data });
  $("import-status").textContent = result.ok ? "Importing... this can take a minute for a big history." : `Import failed: ${result.error || "unknown error"}`;
});

function importDone(event) {
  $("import-status").textContent = event.ok ? `${event.text}` : `Import failed: ${event.error}`;
  if (event.ok) { toast("Twitch import done", event.text); loadPoints(); loadPredictions(); loadDrops(); loadSubs(); }
}

// ---- Subscriptions ---------------------------------------------------------------

let subs = [];
let subsTab = "active";
function showSubsTab(tab) {
  if (!document.querySelector(`#subs-tabs [data-stab="${tab}"]`)) tab = "active";
  subsTab = tab;
  document.querySelectorAll("#subs-tabs [data-stab]").forEach((b) => {
    b.classList.toggle("active", b.dataset.stab === tab);
    b.setAttribute("aria-selected", b.dataset.stab === tab ? "true" : "false");
  });
  renderSubRows();
  syncHash();
}
document.querySelectorAll("#subs-tabs [data-stab]").forEach((b) => b.addEventListener("click", () => showSubsTab(b.dataset.stab)));

async function loadSubs() {
  const result = await command("subscriptions");
  if (!result.subscriptions) return;
  subs = result.subscriptions;
  const now = Date.now(), gifts = subs.filter((s) => (s.kind || "gift") === "gift");
  const monthStart = new Date(new Date().getFullYear(), new Date().getMonth(), 1).getTime();
  const daysLeft = (s) => (new Date(s.ends_at).getTime() - now) / 864e5;
  $("ss-active").textContent = gifts.filter((s) => s.active).length;
  $("ss-month").textContent = gifts.filter((s) => s.received_at && new Date(s.received_at).getTime() >= monthStart).length;
  $("ss-total").textContent = gifts.length;
  $("ss-ending").textContent = gifts.filter((s) => s.active && daysLeft(s) < 7).length;
  fillFilter("sf-account", "All accounts", subs.map((s) => s.account));
  renderSubRows();
}

function renderSubRows() {
  const platform = $("sf-platform").value, account = $("sf-account").value, search = $("sf-search").value.trim().toLowerCase();
  const active = subsTab === "active", now = Date.now();
  const shown = subs.filter((s) => !!s.active === active && (!platform || (s.platform || "twitch") === platform)
    && (!account || s.account === account) && (!search || `${s.channel} ${s.gifter}`.toLowerCase().includes(search)));
  shown.sort((a, b) => (active ? 1 : -1) * (new Date(a.ends_at) - new Date(b.ends_at)));
  $("subs-empty").textContent = !subs.length
    ? "No subs yet. Your Twitch and Kick subs show up here, gifted, Prime and your own; new gift subs get a notification. Import your old Twitch miner under Settings to bring in older gift subs from its logs."
    : active ? "No active subs. Ended ones are on the History tab." : "Nothing here. Try another platform or account, or clear the search.";
  $("subs-empty").classList.toggle("hidden", shown.length > 0);
  $("subs-rows").replaceChildren(...shown.map((s) => {
    const left = (new Date(s.ends_at).getTime() - now) / 864e5, days = Math.floor(left);
    const ends = new Date(s.ends_at);
    const leftText = !s.active ? `Ended ${ends.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })}`
      : days <= 0 ? (s.renews ? "Renews today" : "Ends today")
      : `${s.renews ? "renews " : ""}in ${days} day${days === 1 ? "" : "s"}`;
    const kick = s.platform === "kick";
    return h("tr", {},
      h("td", {}, h("span", { class: "avatar", style: `background:${avatarColor(s.channel.toLowerCase())}` }, s.channel.slice(0, 1).toUpperCase()), h("b", {}, s.channel)),
      h("td", { class: "wide-only", style: "white-space:nowrap" }, s.tier || "Sub"),
      h("td", {}, (s.kind || "gift") === "gift" ? (s.gifter || "Anonymous") : s.kind === "prime" ? "Prime" : "You"),
      h("td", { class: "wide-only muted", title: s.received_at ? new Date(s.received_at).toLocaleString() : "Unknown" },
        s.received_at ? new Date(s.received_at).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : ""),
      h("td", { title: `Ends ${ends.toLocaleString()}` },
        s.active ? h("span", { class: "left-bar" }, h("i", { style: `width:${Math.max(3, Math.min(100, left / 30 * 100))}%;background:var(--${kick ? "kick" : "twitch"})` })) : null,
        h("span", { class: s.active && left < 7 ? "soon" : "muted" }, leftText)),
      h("td", { class: "wide-only" }, h("span", { class: `rarity platform-${kick ? "kick" : "twitch"}` }, kick ? "Kick" : "Twitch")),
      h("td", { class: "wide-only muted" }, s.account));
  }));
}
["sf-platform", "sf-account"].forEach((id) => $(id).addEventListener("change", renderSubRows));
$("sf-search").addEventListener("input", renderSubRows);
$("subs-refresh").onclick = loadSubs;
showSubsTab("active");
showPointsTab("channels");

function connect() {
  const source = new EventSource("api/events");
  source.onopen = () => { $("conn").textContent = "Connected"; $("conn").className = "conn ok"; };
  source.onerror = () => { $("conn").textContent = "Reconnecting…"; $("conn").className = "conn bad"; };
  source.onmessage = (message) => {
    let event;
    try { event = JSON.parse(message.data); } catch { return; }
    switch (event.type) {
      case "state": applyState(event.state); break;
      case "log": addLog(event.log); break;
      case "log_history": showLogHistory(event.logs || []); break;
      case "notify": if (state.settings?.notifications !== false) toast(event.title, event.message); break;
      case "reward_history": rewardHistory = event.history || []; renderHistory(); break;
      case "drop_history": dropHistory = event.history || []; renderDrops(); break;
      case "twitch_drops": loadTwitchDrops(); break;
      case "points": if (!$("page-points").classList.contains("hidden")) loadPoints(); break;
      case "subscriptions": if (!$("page-subs").classList.contains("hidden")) loadSubs(); break;
      case "twitch_import": importDone(event); break;
      case "twitch_login": twitchLoginDone(event); break;
      case "drops_campaign":
        // The shown list stays until the new one is complete (refreshDrops replaces it).
        kickStatus(`Loading Kick drops… ${event.loaded} of ${event.total}`);
        break;
      case "drops_error": toast("Could not load drops", event.message); break;
    }
  };
}

window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyState({}));
connect();

// ---- notifications (Discord, Pushover) and the session viewer ----------------------

$("notify-save").addEventListener("click", async () => {
  const payload = {};
  const webhook = $("discord-webhook").value.trim();
  const user = $("pushover-user").value.trim();
  const token = $("pushover-token").value.trim();
  if (webhook) payload.discord_webhook = webhook;
  if (user || token) {
    if (!user || !token) { toast("Pushover", "Enter both the user key and the application token."); return; }
    payload.pushover_user = user; payload.pushover_token = token;
  }
  if (!Object.keys(payload).length) { toast("Notifications", "Enter a Discord webhook or Pushover keys first."); return; }
  const result = await command("update_settings", payload);
  if (result?.ok) {
    for (const id of ["discord-webhook", "pushover-user", "pushover-token"]) $(id).value = "";
    toast("Notifications", "Saved. Use Send test to check it.");
  }
});
$("notify-test").addEventListener("click", async () => {
  const result = await command("test_notification", {});
  if (result?.ok) toast("Notifications", result.message || "Sent");
});
$("notify-clear").addEventListener("click", async () => {
  if (!confirm("Remove the Discord webhook and Pushover keys?")) return;
  const result = await command("update_settings", { discord_webhook: "", pushover_user: "", pushover_token: "" });
  if (result?.ok) toast("Notifications", "Cleared");
});
$("view-session").addEventListener("click", async () => {
  if (!info.vnc) { toast("View session", "The browser viewer is turned off (KDM_VNC=0)."); return; }
  const viewer = window.open(vncUrl(), "_blank");
  const result = await command("view_session", { show: true });
  if (result?.message) toast("View session", result.message);
  if (!viewer) toast("View session", "Allow pop-ups for this page to open the viewer.");
});
$("hide-session").addEventListener("click", () => command("view_session", { show: false }));

function renderViewerSetting() {
  const visible = state.settings?.show_in_viewer !== false;
  $("hide-session").classList.toggle("hidden", visible);
  $("viewer-note").textContent = visible
    ? "The players stay on the container's screen: View session opens the viewer to watch along. This costs a little CPU and bandwidth only while the viewer is open."
    : "The players run hidden, off the container's screen. View session puts them on screen for 10 minutes; Hide again hides them now.";
}

// ---- what's new ---------------------------------------------------------------------
// Shown once after each update (per browser); the newest version open, older ones folded.

function markdownBlock(text) {
  const box = h("div", { class: "notes" });
  let list = null;
  const inline = (line) => {
    const span = h("span");
    for (const part of line.split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
      if (/^\*\*.+\*\*$/.test(part)) span.append(h("b", {}, part.slice(2, -2)));
      else if (/^`.+`$/.test(part)) span.append(h("code", {}, part.slice(1, -1)));
      else if (part) span.append(part);
    }
    return span;
  };
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trimEnd();
    if (/^#{1,3} /.test(line)) { list = null; box.append(h("h4", {}, line.replace(/^#+ /, ""))); }
    else if (/^\s*- /.test(line)) { if (!list) { list = h("ul"); box.append(list); } list.append(h("li", {}, inline(line.replace(/^\s*- /, "")))); }
    else if (line.trim()) { list = null; box.append(h("p", {}, inline(line))); }
  }
  return box;
}

async function showWhatsNew(force = false) {
  // a test build (3.0.0-beta.N) shows its changes every time the beta number goes up
  const full = String(info.version || "");
  const current = full.includes("-beta.") ? full : full.split("-")[0];
  if (!force && (!current || current === "dev" || localStorage.getItem("kdm-whats-new") === current)) return;
  let notes = [];
  try { notes = (await (await fetch("api/release-notes")).json()).notes || []; } catch { return; }
  if (!notes.length) return;
  $("whats-new-body").replaceChildren(...notes.map((note, i) => h("details", { open: i === 0 ? "" : null },
    h("summary", {}, `Version ${note.version}${note.version === current ? " (this version)" : ""}`),
    markdownBlock(note.text))));
  $("whats-new").classList.remove("hidden");
  localStorage.setItem("kdm-whats-new", current);
  // shown by itself after an update: closes after 20 seconds unless you start reading it
  if (!force) whatsNewCountdown(20);
}
function whatsNewCountdown(seconds) {
  clearInterval(whatsNewCountdown.timer);
  const button = $("whats-new-close");
  const tick = () => {
    if (seconds <= 0) return closeWhatsNew();
    button.textContent = `Got it (${seconds--})`;
  };
  tick();
  whatsNewCountdown.timer = setInterval(tick, 1000);
}
function stopWhatsNewCountdown() {
  clearInterval(whatsNewCountdown.timer);
  $("whats-new-close").textContent = "Got it";
}
function closeWhatsNew() {
  stopWhatsNewCountdown();
  $("whats-new").classList.add("hidden");
}
$("whats-new-close").addEventListener("click", closeWhatsNew);
$("whats-new").addEventListener("click", (e) => { if (e.target.id === "whats-new") closeWhatsNew(); });
// reading (a click, scroll or key in the list) keeps it open
for (const type of ["pointerdown", "wheel", "keydown", "touchstart"]) {
  $("whats-new-body").addEventListener(type, stopWhatsNewCountdown, { passive: true });
}
$("nav-version").title = "What's new";
$("nav-version").addEventListener("click", (e) => { e.stopPropagation(); showWhatsNew(true); });

// ---- notifications: what goes where -------------------------------------------------

function renderNotifyTable(settings) {
  const names = settings.notify_event_names || {};
  const routes = settings.notify_events || {};
  const channels = [["app", "In app"], ["pwa", "Installed app"], ["discord", "Discord"], ["pushover", "Pushover"]];
  const configured = { app: true, pwa: (pushState?.devices || []).length > 0, discord: !!settings.discord_set, pushover: !!settings.pushover_set };
  const head = h("tr", {}, h("th", {}, "Event"), ...channels.map(([key, label]) =>
    h("th", { title: configured[key] ? "" : "Not set up yet" }, label, configured[key] ? "" : " (not set)")));
  const rows = Object.entries(names).map(([event, label]) => h("tr", {}, h("td", {}, label),
    ...channels.map(([channel]) => h("td", {}, h("input", {
      type: "checkbox", "aria-label": `${label}: ${channel}`, checked: routes[event]?.[channel] !== false,
      onchange: (e) => command("update_settings", { notify_events: { [event]: { [channel]: e.target.checked } } }),
    })))));
  $("notify-table").replaceChildren(h("thead", {}, head), h("tbody", {}, rows));
}

// ---- the installed app (PWA): push notifications to this device ----------------------

var pushState = { available: false, devices: [], public_key: "" };  // var: the Settings table may draw before this line runs

async function loadPush() {
  const result = await command("push_info");
  if (result.ok) pushState = { ...pushState, ...result };
  renderPush();
  renderNotifyTable(state.settings || {});
}

function pushKey(text) {
  const padded = (text + "=".repeat((4 - text.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(padded), (c) => c.charCodeAt(0));
}

// A name for this device in the list: "iPhone · Safari", "Windows · Edge" and so on.
function deviceName() {
  const ua = navigator.userAgent;
  const os = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android"
    : /Windows/.test(ua) ? "Windows" : /Mac OS X/.test(ua) ? "Mac" : /Linux/.test(ua) ? "Linux" : "Device";
  const browser = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "";
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone ? "app" : browser;
  return [os, installed].filter(Boolean).join(" · ");
}

async function thisSubscription() {
  if (!window.isSecureContext || !("serviceWorker" in navigator) || !("PushManager" in window)) return null;
  const reg = await navigator.serviceWorker.getRegistration();
  return reg ? reg.pushManager.getSubscription() : null;
}

async function renderPush() {
  const box = $("push-this");
  const say = (text, ...buttons) => box.replaceChildren(h("p", { class: "small" }, text), ...(buttons.length ? [h("div", { class: "row-buttons" }, ...buttons)] : []));
  const ios = /iPhone|iPad/.test(navigator.userAgent);
  if (!window.isSecureContext) {
    say("Open this page over HTTPS (your own domain with a certificate, for example through a reverse proxy) to turn this on. Browsers only allow notifications there.");
  } else if (!pushState.available) {
    say("This container can't send push notifications.");
  } else if (!("PushManager" in window) || !("serviceWorker" in navigator)) {
    say(ios ? "On iPhone and iPad: tap Share › Add to Home Screen, open StreamDrop Miner from there and turn it on here."
      : "This browser can't get push notifications.");
  } else {
    const sub = await thisSubscription();
    const known = sub && pushState.devices.some((d) => d.endpoint === sub.endpoint);
    if (known) {
      say("On for this device.",
        h("button", { onclick: async () => { const r = await command("push_test", { endpoint: sub.endpoint }); if (r.ok) toast("Test sent", "Check this device."); } }, "Send test"),
        h("button", { onclick: async () => { await command("push_unsubscribe", { endpoint: sub.endpoint }); await sub.unsubscribe().catch(() => {}); loadPush(); } }, "Turn off"));
    } else if (Notification.permission === "denied") {
      say("Notifications are blocked for this page. Allow them in the browser's or phone's settings, then come back here.");
    } else {
      say("Off for this device.", h("button", { class: "primary", onclick: turnOnPush }, "Turn on for this device"));
    }
  }
  $("push-devices").replaceChildren(...(pushState.devices.length ? [
    h("p", { class: "muted small sub-head" }, "Devices that get them"),
    ...pushState.devices.map((d) => h("div", { class: "device-row" },
      h("span", {}, d.name, d.added ? h("span", { class: "muted small" }, ` · since ${new Date(d.added * 1000).toLocaleDateString()}`) : null),
      h("button", { class: "link danger", onclick: async () => { await command("push_unsubscribe", { endpoint: d.endpoint }); loadPush(); } }, "Remove")))] : []));
}

async function turnOnPush() {
  try {
    if (await Notification.requestPermission() !== "granted") { renderPush(); return; }
    const reg = await navigator.serviceWorker.ready;
    let sub = await reg.pushManager.getSubscription();
    if (!sub) sub = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: pushKey(pushState.public_key) });
    const result = await command("push_subscribe", { subscription: sub.toJSON(), name: deviceName() });
    if (!result.ok) toast("Couldn't turn it on", result.error || "");
  } catch (exc) {
    toast("Couldn't turn it on", String(exc.message || exc));
  }
  loadPush();
}
loadPush();

// ---- add drops automatically --------------------------------------------------------

function renderAutoAdd(settings) {
  const games = settings.auto_add_games || [];
  $("auto-games").replaceChildren(...(games.length ? games.map((game) => h("span", { class: "chip" }, game,
    h("button", { class: "chip-x", "aria-label": `Stop adding ${game}`, title: "Remove",
      onclick: () => command("update_settings", { auto_add_games: games.filter((g) => g !== game) }) }, "×")))
    : [h("span", { class: "muted small" }, "No games chosen.")]));
  const accounts = state.accounts || [];
  const select = $("auto-account");
  if (document.activeElement !== select) {
    select.replaceChildren(h("option", { value: "" }, "First account"),
      ...accounts.map((a) => h("option", { value: a.id }, a.name || a.id)));
    select.value = settings.auto_add_account || "";
  }
}

let gameSuggestionsLoaded = false;
async function fillGameSuggestions() {
  if (gameSuggestionsLoaded) return;
  gameSuggestionsLoaded = true;
  const list = campaigns.length ? campaigns : ((await command("cached_drops")).campaigns || []);
  const games = [...new Set(list.map((c) => c.game).filter(Boolean))].sort();
  $("auto-game-list").replaceChildren(...games.map((g) => h("option", { value: g })));
}

async function addAutoGame() {
  const game = $("auto-game-input").value.trim();
  if (!game) { toast("Add drops automatically", "Type a game's name first, like Rust."); return; }
  const games = state.settings?.auto_add_games || [];
  if (!games.some((g) => g.toLowerCase() === game.toLowerCase())) {
    await command("update_settings", { auto_add_games: [...games, game] });
    toast("Add drops automatically", `${game}: its drops are added now and whenever new ones appear.`);
  }
  $("auto-game-input").value = "";
}
$("auto-game-add").addEventListener("click", addAutoGame);
$("auto-game-input").addEventListener("keydown", (e) => { if (e.key === "Enter") addAutoGame(); });
$("auto-account").addEventListener("change", (e) => command("update_settings", { auto_add_account: e.target.value }));

// ---- version, backups --------------------------------------------------------------

function renderVersion() {
  const version = info.version ? (String(info.version).startsWith("dev") ? info.version : `v${info.version}`) : "unknown";
  $("version-text").textContent = info.latest
    ? `This is ${version}. Version ${info.latest.version} is available: pull the :latest image to update.`
    : `This is ${version}.`;
  const banner = $("update-banner");
  if (info.latest) {
    banner.replaceChildren(h("span", {}, `Version ${info.latest.version} is available. Pull the :latest image and restart the container to update.`),
      info.latest.url ? h("a", { href: info.latest.url, target: "_blank", rel: "noopener" }, "What's in it") : null,
      h("button", { class: "link", onclick: () => { banner.classList.add("hidden"); sessionStorage.setItem("kdm-update-hidden", info.latest.version); } }, "Hide"));
    banner.classList.toggle("hidden", sessionStorage.getItem("kdm-update-hidden") === info.latest.version);
  }
}
$("whats-new-open").addEventListener("click", () => showWhatsNew(true));

$("export-data").addEventListener("click", async () => {
  const result = await command("export_data");
  if (!result.ok) return;
  const blob = new Blob([JSON.stringify(result.data, null, 2)], { type: "application/json" });
  const link = h("a", { href: URL.createObjectURL(blob), download: `kick-drop-miner-export-${new Date().toISOString().slice(0, 10)}.json` });
  document.body.append(link);
  link.click();
  link.remove();
  toast("Exported", `${result.summary}. Keep the file private: it holds your Kick sign-in.`);
});

$("import-file").addEventListener("change", async (e) => {
  const file = e.target.files?.[0];
  e.target.value = "";
  if (!file) return;
  if (!confirm(`Import ${file.name}? Accounts and drops you already have here stay; new ones are added, and the file's saved Kick logins replace older ones for the same account.`)) return;
  const result = await command("import_data", { data: await file.text() });
  if (result.ok) toast("Imported", `${result.imported_accounts} account(s), ${result.imported_items} drop(s), ${result.imported_settings} setting(s).`);
});

// Last, once everything above is defined.
route(location.hash);
routeReady = true;
// Installable on a phone's home screen (the service worker caches nothing).
if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("sw.js").catch(() => {});
