"use strict";
// Kick Drop Miner web interface: talks to docker/web/server.py.

const $ = (id) => document.getElementById(id);
let state = { items: [], accounts: [], settings: {}, reward_cases: [] };
let rewardHistory = [];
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

function showPage(page) {
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  document.querySelectorAll(".page").forEach((p) => p.classList.toggle("hidden", p.id !== `page-${page}`));
  if (page === "rewards") loadHistory();
  if (page === "drops" && !campaigns.length) loadCachedDrops();
  if (location.hash !== `#${page}`) window.history.replaceState(null, "", `#${page}`);
}
document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.page)));

// ---- state -------------------------------------------------------------------

function applyState(next) {
  state = { ...state, ...next };
  const noAccount = !(state.accounts || []).length;
  $("sync").disabled = noAccount;
  $("sync").title = noAccount ? "Add a Kick account first" : "Read drop progress from Kick";
  renderMain();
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

function renderMain() {
  $("status").textContent = state.status || "";
  $("status").title = state.status || "";
  document.querySelectorAll(".account-select").forEach(accountOptions);

  const items = state.items || [];
  const active = items.filter((i) => i.status === "Watching");
  $("watching-title").classList.toggle("hidden", !active.length);
  $("watching").replaceChildren(...active.map(watchCard));
  const waiting = state.queue_running && !active.length;
  $("waiting").classList.toggle("hidden", !waiting);
  $("waiting-text").textContent = state.status || "Waiting";

  $("queue-empty").classList.toggle("hidden", items.length > 0);
  $("queue").replaceChildren(...items.map((item) => h("tr", {},
    h("td", {}, h("div", {}, item.drop || "Drop"), h("div", { class: "url" }, item.url || "")),
    h("td", {}, item.creator || ""),
    h("td", {}, item.progress || (item.target_seconds ? `${clock(item.watched_seconds)} / ${clock(item.target_seconds)}` : clock(item.watched_seconds))),
    h("td", {}, item.account || ""),
    h("td", {}, h("span", { class: "badge" }, item.status || "")),
    h("td", {}, h("button", { class: "link", title: "Remove", onclick: () => command("remove", { item_id: item.id }) }, "✕")),
  )));
}

function watchCard(item) {
  const isCase = !!item.is_reward_case;
  const color = cssVar(isCase ? "--case" : "--drop");
  const cases = item.cases || [];
  const pill = isCase ? "Reward case" : item.live ? "LIVE" : "Starting";
  const card = h("div", { class: "card" },
    h("div", { class: "watch-head" },
      h("span", { class: "dot", style: `background:${color}` }),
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

$("start").onclick = () => command("start_queue");
$("stop").onclick = () => command("stop_queue");
$("skip").onclick = () => command("skip_creator");
$("sync").onclick = async () => {
  $("sync").disabled = true;
  toast("Syncing progress", "Reading drop progress from Kick…");
  const result = await command("sync_progress");
  $("sync").disabled = !(state.accounts || []).length;
  if (result.ok) toast("Progress synced", result.updated ? `${result.updated} drop(s) updated from Kick.` : "Everything already matches Kick.");
};
$("add-link-open").onclick = () => $("add-link").classList.remove("hidden");
$("add-link-close").onclick = () => $("add-link").classList.add("hidden");
$("add-link").onsubmit = async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  const result = await command("add_manual", {
    url: form.get("url"), minutes: Number(form.get("minutes") || 0), account_id: form.get("account_id") || null,
  });
  if (result.ok) { event.target.reset(); $("add-link").classList.add("hidden"); }
};

// ---- browse drops ------------------------------------------------------------

async function loadCachedDrops() {
  const result = await command("cached_drops");
  if (result.campaigns?.length) { campaigns = result.campaigns; renderCampaigns(); }
  $("drops-status").textContent = campaigns.length ? `${campaigns.length} campaigns (saved list). Refresh to load the latest from Kick.` : "No saved list yet. Refresh to load drops from Kick.";
}

$("drops-refresh").onclick = async () => {
  $("drops-refresh").disabled = true;
  campaigns = [];
  renderCampaigns();
  $("drops-status").textContent = "Loading Kick drops… (Chrome opens on the container's screen)";
  const result = await command("fetch_drops");
  $("drops-refresh").disabled = false;
  if (result.ok) { campaigns = result.campaigns || []; renderCampaigns(); $("drops-status").textContent = `${campaigns.length} campaigns.`; }
};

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
      kind === "ended" ? null : h("button", {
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
  const groups = [
    ["upcoming", "Upcoming", campaigns.filter((c) => campaignKind(c) === "soon").sort(byStart), true],
    ["active", "Active", campaigns.filter((c) => campaignKind(c) === "active"), false],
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

// ---- rewards -------------------------------------------------------------------

const RARITY = ["common", "uncommon", "rare", "epic", "legendary", "mythic"];
const RARITY_COLOR = { common: "#888780", uncommon: "#639922", rare: "#378add", epic: "#7f77dd", legendary: "#ba7517", mythic: "#e24b4a" };

async function loadHistory() {
  const result = await command("reward_history");
  if (result.history) { rewardHistory = result.history; renderHistory(); }
}
$("rewards-refresh").onclick = () => { loadHistory(); command("state"); };

$("accounts-check").onclick = async () => {
  $("accounts-check").disabled = true;
  const result = await command("check_accounts");
  $("accounts-check").disabled = false;
  if (result.ok) toast("Logins checked", (state.accounts || []).map((a) => `${a.name}: ${a.login_status === "ok" ? "works" : a.login_status === "expired" ? "sign in again" : "unknown"}`).join(", ") || "No accounts.");
};

// Kick watch streak and level per account, read from Kick's API.
function renderProfiles() {
  const accounts = (state.accounts || []).filter((a) => a.level != null || a.streak != null);
  $("profiles").replaceChildren(...accounts.map((a) => h("div", { class: "card profile" },
    a.level_badge ? h("img", { src: a.level_badge, alt: "", referrerpolicy: "no-referrer" }) : null,
    h("div", { class: "profile-main" },
      h("b", {}, a.name || a.id),
      a.level != null ? h("div", { class: "meta" }, `Level ${a.level}`) : null,
      a.level_progress != null ? h("div", { class: "bar", title: `${Math.round(a.level_progress * 100)}% to level ${a.level + 1}` },
        h("span", { style: `width:${Math.round(a.level_progress * 100)}%` })) : null),
    a.streak != null ? h("div", { class: "streak" }, h("b", {}, String(a.streak)), h("span", { class: "muted small" }, "day streak")) : null)));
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
    const title = e.duplicate ? (e.watch_minutes ? `Duplicate · +${e.watch_minutes} min watch time` : "Duplicate") : [e.item, e.type].filter(Boolean).join(" ");
    const when = new Date(e.claimed_at);
    return h("tr", {},
      h("td", { style: "width:56px" }, e.image ? h("img", { class: "thumb", src: e.image, alt: "", loading: "lazy", referrerpolicy: "no-referrer" }) : h("div", { class: "thumb" })),
      h("td", {}, h("b", {}, title), h("div", { class: "url" }, e.case || "")),
      h("td", {}, h("span", { class: "rarity", style: `color:${color};border-color:${color}` }, e.duplicate ? "Duplicate" : cap(e.rarity || "item"))),
      h("td", {}, e.account || ""),
      h("td", { class: "muted" }, isNaN(when) ? "" : when.toLocaleString(undefined, { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })));
  }));
}
const cap = (s) => (s ? s[0].toUpperCase() + s.slice(1) : s);

// ---- logs ----------------------------------------------------------------------

function addLog(log) {
  logs.push(log);
  if (logs.length > 2000) logs.shift();
  const box = $("logs");
  const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.append(h("div", {}, `[${log.time || ""}] ${log.message}`));
  while (box.childNodes.length > 2000) box.firstChild.remove();
  if (atBottom) box.scrollTop = box.scrollHeight;
}
$("logs-clear").onclick = () => { logs.length = 0; $("logs").replaceChildren(); };

// ---- accounts ------------------------------------------------------------------

function renderAccounts() {
  const accounts = state.accounts || [];
  $("accounts-empty").classList.toggle("hidden", accounts.length > 0);
  $("accounts").replaceChildren(...accounts.map((a) => h("tr", {},
    h("td", {}, h("b", {}, a.name || a.id),
      a.kick_username && a.kick_username !== a.name ? h("div", { class: "meta" }, `@${a.kick_username}`) : null),
    h("td", {}, a.login_status === "expired"
      ? h("span", { class: "badge expired" }, "Login expired · sign in again")
      : h("span", { class: `badge ${a.login_status === "ok" ? "active" : ""}` },
        a.login_status === "ok" ? "Signed in · checked with Kick" : a.cookies_valid ? "Signed in" : "Sign in again")),
    h("td", { style: "text-align:right" },
      h("button", { class: "link", onclick: () => startLogin(a.id) }, "Sign in again"),
      h("button", { class: "link", onclick: () => { const name = prompt(`Name shown here${a.kick_username ? ` (the Kick account stays @${a.kick_username})` : ""}`, a.name); if (name) command("rename_account", { account_id: a.id, name }); } }, "Rename"),
      h("button", { class: "link danger", onclick: () => { if (confirm(`Remove ${a.name}? Its saved Kick login is deleted.`)) command("remove_account", { account_id: a.id }); } }, "Remove")))));
}

let info = { vnc: true, vnc_url: "", vnc_token: "" };
fetch("api/info").then((r) => r.json()).then((data) => {
  info = data;
  $("nav-version").textContent = info.version ? (info.version.startsWith("dev") ? info.version : `v${info.version}`) : "";
  $("quality").disabled = !!info.low_bandwidth;
  $("quality-note").textContent = info.low_bandwidth
    ? "Fixed at 160p, the lowest bandwidth. Set KDM_LOW_BANDWIDTH=0 on the container to choose."
    : "";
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
  document.querySelectorAll("[data-setting]").forEach((input) => { input.checked = !!settings[input.dataset.setting]; });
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
      case "notify": if (state.settings?.notifications !== false) toast(event.title, event.message); break;
      case "reward_history": rewardHistory = event.history || []; renderHistory(); break;
      case "drops_campaign":
        campaigns.push(event.campaign);
        $("drops-status").textContent = `Loading Kick drops… ${event.loaded} of ${event.total}`;
        if (event.loaded % 6 === 0 || event.loaded === event.total) renderCampaigns();
        break;
      case "drops_error": toast("Could not load drops", event.message); break;
    }
  };
}

window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => applyState({}));
connect();
showPage((location.hash || "#main").slice(1) || "main");
