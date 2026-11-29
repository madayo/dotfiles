"use strict";

const $ = (id) => document.getElementById(id);
const statusCategories = {
  waiting: {color: "青", label: "処理中"},
  cli: {color: "赤", label: "CUI 対応"},
  review: {color: "琥珀色", label: "未読"},
  continue: {color: "オレンジ", label: "要観察"},
  archive: {color: "緑", label: "アーカイブ"},
  history: {color: "灰色", label: "履歴のみ"},
};
const statusInfo = {
  processing: ["◷", "処理中", "waiting", "AI が応答を作成中、または処理の完了を待っています。"],
  permission: ["🔒", "権限承認待ち", "cli", "CUI で実行を承認または拒否してください。"],
  awaiting_choice: ["☷", "CUIで選択待ち", "cli", "CUI で選択または回答してください。"],
  unread: ["!", "未読", "review", "新しい返信を確認してください。読んだら「既読にする」を押せます。"],
  read: ["✓", "既読", "continue", "最新の返信は確認済みです。続きがあるセッションとして様子を見ます。新しい返信が届くと未読になります。"],
  archived: ["▣", "アーカイブ", "archive", "通常の一覧から外して保管しています。履歴を見返したり、やり取りを再開したりするときは、アーカイブ一覧から開けます。"],
  history_only: ["▤", "履歴のみ", "history", "ローカル履歴から確認できるセッションです。対応状況は不明です。"],
};
const providers = {
  claude: ["Claude Code", "claude.png"],
  codex: ["Codex", "codex.png"],
};
const actionInfo = {
  read: ["既読にする", "M5 12l4 4L19 6"],
  rename: ["名前変更", "M15 5l4 4M4 16L16.5 3.5a2 2 0 0 1 3 3L7 19l-4 1 1-4z"],
  archive: ["アーカイブ", "M4 4h16v4H4zM6 8v12h12V8M10 12h4"],
  restore: ["復元", "M4 11a8 8 0 1 1 2.3 6M4 5v6h6"],
  delete: ["削除", "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5"],
};
const projectIcons = {
  folder: "M3 7a2 2 0 0 1 2-2h4l3 3h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  branch: "M6 9v6m12-6a6 6 0 0 1-6 6H6M6 9a3 3 0 1 1 0-6 3 3 0 0 1 0 6zm0 12a3 3 0 1 1 0-6 3 3 0 0 1 0 6zM18 9a3 3 0 1 1 0-6 3 3 0 0 1 0 6z",
};
const hour = 3_600_000;
const day = 24 * hour;
const dateFormat = new Intl.DateTimeFormat("ja-JP", {dateStyle: "short", timeStyle: "short"});
const timeFormat = new Intl.DateTimeFormat("ja-JP", {timeStyle: "medium"});
const usageDateFormat = new Intl.DateTimeFormat("ja-JP", {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"});
const usagePercentFormat = new Intl.NumberFormat("ja-JP", {maximumFractionDigits: 1});
const keyFor = (row) => JSON.stringify([row.provider, row.id]);
let snapshot = [];
let view = "all";
let selected = new Set();
let pendingDialog;
let loading = false;
let detailsRequest;
let detailsRow;
const messagePreviews = new Map();
const openErrors = new Map();
const openGroups = new Set();
const categoryCounts = new Map();
const errorStorageKey = "session-dashboard:open-errors";
const groupingStorageKey = "session-dashboard:grouping";
let syncErrors = new Map();
let usageErrors = new Map();
let fetchingRateLimits = false;
let queuedUsageRefresh = false;
let rateLimits = {};
const previewRows = new WeakMap();
const previewObserver = new IntersectionObserver((entries) => {
  for (const entry of entries) {
    if (entry.isIntersecting && entry.target.isConnected) {
      previewObserver.unobserve(entry.target);
      updateMessagePreview(entry.target, previewRows.get(entry.target));
    }
  }
}, {rootMargin: "120px"});

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function button(text, action, className) {
  const element = node("button", text, className);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}

function lineIcon(shape, className) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  if (className) svg.setAttribute("class", className);
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", shape);
  svg.append(path);
  return svg;
}

function actionButton(action, handler) {
  const [label, shape] = actionInfo[action];
  const control = button(undefined, handler, action === "delete" ? "icon-action danger" : "icon-action");
  control.title = label;
  control.setAttribute("aria-label", label);
  control.append(lineIcon(shape));
  return control;
}

function saveErrors() {
  try {
    sessionStorage.setItem(errorStorageKey, JSON.stringify([...openErrors.keys()]));
  } catch {
    // The open error panel also works when tab storage is unavailable.
  }
}

function showError(title, detail, reveal = false) {
  const key = JSON.stringify([title, detail]);
  let entry = openErrors.get(key);
  if (!entry) {
    entry = node("article", undefined, "error-entry");
    const text = node("pre", detail, "error-detail");
    text.tabIndex = 0;
    const actions = node("div", undefined, "error-actions");
    const status = node("span", "", "error-copy-status");
    status.setAttribute("role", "status");
    const copy = button("コピー", async () => {
      try {
        await navigator.clipboard.writeText(detail);
        status.textContent = "コピーしました。";
      } catch {
        const range = document.createRange();
        range.selectNodeContents(text);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        status.textContent = "本文を選択しました。コピー操作を行ってください。";
      }
    });
    const close = button("閉じる", () => {
      entry.remove();
      openErrors.delete(key);
      saveErrors();
      $("errors").hidden = openErrors.size === 0;
    });
    actions.append(status, copy, close);
    entry.append(node("h3", title), text, actions);
    openErrors.set(key, entry);
    saveErrors();
    $("errors").hidden = false;
    $("error-list").append(entry);
  }
  if (reveal) entry.scrollIntoView({block: "nearest"});
}

function showToast(text) {
  const toast = node("p", text, "toast");
  $("toasts").append(toast);
  setTimeout(() => toast.remove(), 3500);
}

function inCategory(row, category) {
  if (category === "archive") return row.archived;
  const [, , rowCategory] = statusInfo[row.status];
  return !row.archived && rowCategory === category;
}

function visible(rows) {
  const query = $("search").value.trim().toLocaleLowerCase();
  const provider = $("provider").value;
  const now = Date.now();
  const days = Number($("days").value);
  return rows.filter((row) => {
    if (provider && row.provider !== provider) return false;
    if (query && ![row.title, row.project, row.branch, row.id].some(
      (value) => value && value.toLocaleLowerCase().includes(query))) return false;
    if (view === "cleanup") return $("days").validity.valid && days > 0 &&
      row.historyAvailable && !row.active && row.updated > 0 &&
      row.updated < now - days * day && (!row.archivedUntil || row.archivedUntil <= now);
    return view === "all" ? !row.archived : inCategory(row, view);
  });
}

function labelBadge(provider, iconOnly = false) {
  const [name, icon] = providers[provider];
  const badge = node("span", undefined, "provider " + provider);
  const img = node("img");
  img.src = icon;
  img.alt = iconOnly ? name : "";
  badge.append(img);
  if (iconOnly) badge.title = name;
  else badge.append(name);
  return badge;
}

function usageTime(seconds) {
  const date = new Date(seconds * 1000);
  const time = node("time", usageDateFormat.format(date));
  time.dateTime = date.toISOString();
  return time;
}

function remainingTime(milliseconds) {
  const hours = Math.floor(milliseconds / hour);
  if (!hours) return "あと1時間未満";
  const days = Math.floor(hours / 24);
  const hoursWithinDay = hours % 24;
  const daysText = days ? `${days}日` : "";
  const hoursText = hoursWithinDay ? `${hoursWithinDay}時間` : "";
  return `あと${daysText}${hoursText}`;
}

function renderUsageWindow(provider, duration, window) {
  const row = node("div", undefined, "usage-window");
  const header = node("div", undefined, "usage-window-heading");
  const used = window?.usedPercent;
  const reset = window?.resetsAt;
  const hasReset = Number.isFinite(reset) && reset > 0;
  const remaining = reset * 1000 - Date.now();
  const expired = hasReset && remaining <= 0;
  const available = Number.isFinite(used) && used >= 0 && !expired;
  let value = "使用率未取得";
  if (expired) value = "更新待ち";
  else if (available) value = `使用 ${usagePercentFormat.format(used)}%`;
  header.append(node("strong", duration), node("span", value));
  row.append(header);
  if (available) {
    const bar = node("progress", undefined, "usage-bar");
    bar.max = 100;
    bar.value = Math.min(100, used);
    bar.dataset.level = used >= 80 ? "high" : used >= 50 ? "medium" : "low";
    bar.setAttribute("aria-label", `${providers[provider][0]} ${duration} の使用率`);
    row.append(bar);
  }
  const detail = node("div", undefined, "usage-meta");
  if (hasReset) {
    if (!expired) row.append(node("strong", remainingTime(remaining), "usage-reset-countdown"));
    detail.append(usageTime(reset), expired ? " 前回のリセット予定" : " リセット");
  } else {
    detail.textContent = "リセット時刻未取得";
  }
  row.append(detail);
  return row;
}

function renderRateLimits() {
  const cards = Object.keys(providers).map((provider) => {
    const info = rateLimits[provider];
    const card = node("div", undefined, "panel usage-card");
    const heading = node("h3");
    heading.append(labelBadge(provider));
    const meta = node("div", undefined, "usage-meta");
    const observed = Math.max(info?.observedAt || 0, ...Object.values(info?.windows || {}).map((window) => window?.observedAt || 0));
    if (observed > 0) meta.append("最終取得 ", usageTime(observed));
    if (usageErrors.has(provider) || usageErrors.has("connection")) {
      if (observed > 0) meta.append(" · ");
      meta.append(node("span", "取得エラー", "usage-error"));
    }
    const header = node("div", undefined, "usage-card-heading");
    header.append(heading, meta);
    const windows = node("div", undefined, "usage-windows");
    for (const duration of ["5h", "1w"]) windows.append(renderUsageWindow(provider, duration, info?.windows?.[duration]));
    card.append(header, windows);
    return card;
  });
  $("rate-limits").replaceChildren(...cards);
}

function stateBadge(status) {
  const [icon, label, category] = statusInfo[status];
  const badge = node("span", undefined, `status ${status} category-${category}`);
  const mark = node("span", icon, "status-icon");
  mark.setAttribute("aria-hidden", "true");
  badge.append(mark, node("span", label));
  return badge;
}

function userMessageUrl(row, full = false) {
  const query = new URLSearchParams({provider: row.provider, id: row.id});
  query.set(full ? "full" : "preview", "1");
  return (full ? "api/user-messages?" : "api/user-message?") + query;
}

function renderMessagePreview(container, row, {text, error}) {
  const focused = container.contains(document.activeElement);
  if (error) {
    const retry = button("メッセージを再取得", () => {
      messagePreviews.delete(keyFor(row));
      updateMessagePreview(container, row);
    }, "message-preview");
    container.replaceChildren(retry);
  } else if (!text) {
    container.replaceChildren(node("span", "テキストメッセージなし", "message-note"));
  } else {
    const control = button(text, () => openUserMessages(row), "message-preview");
    control.setAttribute("aria-haspopup", "dialog");
    control.setAttribute("aria-label", `${text}。${row.title} の直近のメッセージを開く`);
    container.replaceChildren(control);
  }
  if (focused) container.querySelector(".message-preview")?.focus({preventScroll: true});
}

async function updateMessagePreview(container, row) {
  const key = keyFor(row);
  let entry = messagePreviews.get(key);
  if (!entry || entry.updated !== row.updated) {
    const next = {updated: row.updated, result: entry?.result};
    next.response = fetchJson(userMessageUrl(row))
      .catch((error) => {
        showError(providers[row.provider][0] + " のメッセージ取得", error.message);
        return {error: true};
      })
      .then((result) => {
        next.result = result;
        return result;
      });
    entry = next;
    messagePreviews.set(key, entry);
  }
  const result = await entry.response;
  if (container.isConnected && messagePreviews.get(key) === entry) renderMessagePreview(container, row, result);
}

function openDetails(title, rowKey) {
  detailsRow = rowKey;
  $("details-title").textContent = title;
  $("details-content").replaceChildren();
  $("details-dialog").showModal();
}

function openStatusHelp() {
  openDetails("状態の説明");
  const guide = node("div", undefined, "status-guide");
  for (const [category, {color, label}] of Object.entries(statusCategories)) {
    const section = node("section", undefined, "status-guide-section");
    const heading = node("h3", undefined, "status-guide-heading");
    heading.id = `status-guide-${category}`;
    heading.append(node("span", color, `status category-${category}`), node("span", label, "status-guide-label"));
    section.setAttribute("aria-labelledby", heading.id);
    const list = node("dl");
    for (const [status, [, , group, description]] of Object.entries(statusInfo)) {
      if (group !== category) continue;
      const term = node("dt");
      term.append(stateBadge(status));
      list.append(term, node("dd", description));
    }
    section.append(heading, list);
    guide.append(section);
  }
  $("details-content").append(guide);
}

async function openUserMessages(row) {
  openDetails("直近のユーザーメッセージ", keyFor(row));
  const context = node("p", providers[row.provider][0] + " · " + row.title, "project");
  const loading = node("p", "読み込み中…");
  loading.setAttribute("role", "status");
  $("details-content").append(context, loading);
  const request = new AbortController();
  detailsRequest = request;
  try {
    const {messages} = await fetchJson(userMessageUrl(row, true), {signal: request.signal});
    if (request.signal.aborted) return;
    if (!messages.length) {
      loading.textContent = "テキストメッセージがありません。";
      return;
    }
    const list = node("div", undefined, "recent-messages");
    for (const [index, {text}] of messages.entries()) {
      const entry = node("section", undefined, "recent-message");
      const title = node("h3", index === 0 ? "最新" : `${index}件前`);
      entry.append(title, node("pre", text, "message-body"));
      list.append(entry);
    }
    loading.replaceWith(list);
  } catch (error) {
    if (!request.signal.aborted) {
      $("details-dialog").close();
      showError("メッセージの取得 · " + row.title, error.message, true);
    }
  }
}

function projectEntry(value, label, icon) {
  const entry = node("span", undefined, "project-entry");
  entry.title = label;
  entry.append(lineIcon(icon, "project-icon"), node("span", label + " ", "visually-hidden"), node("span", value));
  return entry;
}

function rowNode(row) {
  const tr = node("tr");
  tr.dataset.key = keyFor(row);
  if (view === "cleanup") {
    const checkCell = node("td");
    const check = node("input");
    check.type = "checkbox";
    check.checked = selected.has(keyFor(row));
    check.setAttribute("aria-label", row.title + " を選択");
    check.addEventListener("change", () => {
      if (check.checked) selected.add(keyFor(row));
      else selected.delete(keyFor(row));
      updateSelection(visible(snapshot));
    });
    checkCell.append(check);
    tr.append(checkCell);
  }
  const product = node("td", undefined, "provider-cell");
  product.append(labelBadge(row.provider, true));
  const session = node("td");
  session.append(node("div", row.title, "title"));
  if (row.project || row.branch) {
    const project = node("p", undefined, "project project-meta");
    if (row.project) project.append(projectEntry(row.project, "フォルダ", projectIcons.folder));
    if (row.branch) project.append(projectEntry(row.branch, "ブランチ", projectIcons.branch));
    session.append(project);
  }
  if (row.historyAvailable) {
    const previews = node("div", undefined, "message-previews");
    previews.append(node("span", "メッセージを読み込み中…", "message-note"));
    previewRows.set(previews, row);
    session.append(previews);
  }
  if (view === "cleanup") session.append(node("p", `最終更新から ${Math.floor((Date.now() - row.updated) / day)} 日経過`, "project"));
  if (view === "archive" && row.archivedUntil) {
    session.append(node("p", "保護期限 " + dateFormat.format(row.archivedUntil), "project"));
  }
  const state = node("td", undefined, "state-cell");
  const time = node(row.updated ? "time" : "span", row.updated ? dateFormat.format(row.updated) : "—", "timestamp");
  if (row.updated) time.dateTime = new Date(row.updated).toISOString();
  state.append(stateBadge(row.status), time);
  const actions = node("td", undefined, "actions-cell");
  const group = node("div", undefined, "row-actions");
  actions.append(group);
  if (row.historyAvailable) {
    if (row.status === "unread") {
      const control = actionButton("read", () => act("read", [row]));
      control.disabled = !row.replyId || row.replyId.startsWith("event:");
      if (control.disabled) control.title = "返信が履歴に保存されるのを待っています";
      group.append(control);
    }
    if (view !== "cleanup") {
      group.append(actionButton("rename", () => openDialog("rename", [row])));
      if (row.archived) group.append(actionButton("restore", () => act("restore", [row])));
      else if (!["processing", "permission", "awaiting_choice"].includes(row.status)) {
        group.append(actionButton("archive", () => openDialog("archive", [row])));
      }
    }
    if (!row.active && (!row.archivedUntil || row.archivedUntil <= Date.now())) {
      group.append(actionButton("delete", () => openDialog("delete", [row])));
    }
  }
  tr.append(product, session, state, actions);
  return tr;
}

function updateSelection(rows) {
  const count = rows.filter((row) => selected.has(keyFor(row))).length;
  $("batch").disabled = !count;
  $("batch").textContent = count ? `${count} 件の履歴を削除` : "選択した履歴を削除";
  $("select-all").checked = rows.length > 0 && count === rows.length;
  $("select-all").indeterminate = count > 0 && count < rows.length;
}

function calendarDay(date) {
  return Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / day;
}

function renderRows(rows, columns) {
  const grouping = $("grouping").value;
  if (!grouping) return rows.map(rowNode);

  const today = calendarDay(new Date());
  const groups = new Map();
  for (const row of rows) {
    let label = "最終更新日不明";
    if (grouping === "folder") {
      label = row.project || "フォルダ不明";
    } else if (row.updated) {
      const elapsed = Math.max(0, today - calendarDay(new Date(row.updated)));
      label = elapsed ? `${elapsed}日前` : "今日";
    }
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(row);
  }
  const result = [];
  for (const [label, group] of groups) {
    const expanded = openGroups.has(label);
    const heading = node("tr", undefined, "group-heading");
    heading.dataset.groupKey = label;
    const cell = node("th");
    cell.colSpan = columns;
    const toggle = button(undefined, () => {
      if (expanded) openGroups.delete(label);
      else openGroups.add(label);
      render();
    }, "group-toggle");
    toggle.setAttribute("aria-expanded", String(expanded));
    const chevron = node("span", undefined, "group-chevron");
    chevron.setAttribute("aria-hidden", "true");
    toggle.append(chevron);
    if (grouping === "folder") toggle.append(lineIcon(projectIcons.folder, "project-icon"));
    toggle.append(node("span", label, "group-label"), node("span", `${group.length} 件`, "group-count"));
    cell.append(toggle);
    heading.append(cell);
    result.push(heading);
    if (expanded) result.push(...group.map(rowNode));
  }
  return result;
}

function render() {
  previewObserver.disconnect();
  const rows = visible(snapshot);
  const cleanup = view === "cleanup";
  $("age-filter").hidden = $("batch").hidden = $("select-column").hidden = !cleanup;
  $("total-count").textContent = snapshot.filter((row) => !row.archived).length;
  for (const [category, count] of categoryCounts) {
    count.textContent = snapshot.filter((row) => inCategory(row, category)).length;
  }
  const list = $("sessions");
  const focused = document.activeElement;
  const focusRow = focused?.closest("tbody tr");
  const focusKey = focusRow?.dataset.key;
  const focusGroup = focusRow?.dataset.groupKey;
  const focusPreview = focused?.matches(".message-preview");
  const actionSelector = "button:not(.message-preview),input";
  const focusIndex = focusRow ? [...focusRow.querySelectorAll(actionSelector)].indexOf(focused) : -1;
  const next = renderRows(rows, cleanup ? 5 : 4);
  list.replaceChildren(...next);
  for (const container of list.querySelectorAll(".message-previews")) {
    const row = previewRows.get(container);
    const entry = messagePreviews.get(keyFor(row));
    if (entry?.result) renderMessagePreview(container, row, entry.result);
    if (entry?.updated !== row.updated || !entry?.result) previewObserver.observe(container);
  }
  if (focusGroup !== undefined) {
    next.find((row) => row.dataset.groupKey === focusGroup)?.querySelector(".group-toggle")?.focus({preventScroll: true});
  } else if (focusKey) {
    const replacement = next.find((row) => row.dataset.key === focusKey);
    const control = focusPreview ? replacement?.querySelector(".message-preview") : replacement?.querySelectorAll(actionSelector)[focusIndex];
    control?.focus({preventScroll: true});
  }
  $("empty").hidden = rows.length > 0;
  $("empty").textContent = cleanup ? "削除候補はありません。" : "表示するセッションはありません。";
  updateSelection(rows);
}

async function fetchJson(path, options) {
  const response = await fetch(path, options);
  const body = await response.text();
  const status = `HTTP ${response.status} ${response.statusText}`.trimEnd();
  let data;
  try {
    data = JSON.parse(body);
  } catch (error) {
    const details = response.ok ? [status, String(error), body] : [status, body];
    throw new Error(details.filter(Boolean).join("\n"));
  }
  if (!response.ok) throw new Error(status + "\n" + (typeof data?.error === "string" ? data.error : body));
  return data;
}

function reportProviderErrors(errors, previous, activity, reveal) {
  const current = new Map(Object.entries(errors));
  for (const [provider, detail] of current) {
    if (reveal || previous.get(provider) !== detail) {
      const title = providers[provider] ? `${providers[provider][0]} の${activity}` : activity;
      showError(title, detail, reveal);
    }
  }
  return current;
}

async function refreshRateLimits(force = false) {
  if (fetchingRateLimits) {
    queuedUsageRefresh ||= force;
    return;
  }
  fetchingRateLimits = true;
  try {
    rateLimits = await fetchJson("api/rate-limits" + (force ? "?refresh=1" : ""));
    usageErrors = reportProviderErrors(rateLimits.errors, usageErrors, "利用枠の取得", force);
  } catch (error) {
    usageErrors = reportProviderErrors({connection: error.message}, usageErrors, "利用枠の取得", force);
  } finally {
    fetchingRateLimits = false;
    renderRateLimits();
    if (queuedUsageRefresh) {
      queuedUsageRefresh = false;
      refreshRateLimits(true);
    }
  }
}

async function refresh(force = false, notify = false) {
  if (loading) {
    if (force) setTimeout(() => refresh(true, notify), 250);
    return;
  }
  loading = true;
  $("refresh").setAttribute("aria-disabled", "true");
  try {
    const data = await fetchJson("api/sessions" + (force ? "?refresh=1" : ""));
    snapshot = data.sessions;
    const openKeys = new Set(snapshot.map(keyFor));
    for (const key of messagePreviews.keys()) {
      if (notify || !openKeys.has(key)) messagePreviews.delete(key);
    }
    render();
    $("sync").textContent = timeFormat.format(data.syncedAt) + " 更新";
    syncErrors = reportProviderErrors(data.errors, syncErrors, "履歴同期", notify);
    if (notify && syncErrors.size === 0) showToast("履歴を更新しました。");
  } catch (error) {
    syncErrors = reportProviderErrors({connection: error.message}, syncErrors, "履歴同期", notify);
    $("sync").textContent = "更新できませんでした";
  } finally {
    loading = false;
    $("refresh").removeAttribute("aria-disabled");
  }
}

function openDialog(action, rows) {
  pendingDialog = {action, rows};
  const deleting = action === "delete";
  const archiving = action === "archive";
  $("dialog-title").textContent = deleting ? "履歴を完全に削除" : archiving ? "セッションをアーカイブ" : "セッション名を変更";
  $("dialog-message").textContent = deleting ?
    "選択した履歴と、関連するサブエージェントの履歴を完全に削除します。" : rows[0].title;
  $("dialog-sessions").hidden = !deleting;
  $("dialog-sessions").replaceChildren(...rows.map((row) => node("li", providers[row.provider][0] + " · " + row.title)));
  $("title-label").hidden = action !== "rename";
  $("title-input").value = rows[0].title;
  $("retention-label").hidden = !archiving;
  $("retention").value = 30;
  $("confirm").textContent = deleting ? "完全に削除" : archiving ? "アーカイブ" : "保存";
  $("confirm").className = deleting ? "danger" : "primary";
  $("dialog").showModal();
  if (action === "rename") $("title-input").focus();
  else if (deleting) $("cancel").focus();
}

async function act(action, rows, value) {
  try {
    const data = await fetchJson("api/actions", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action, items: rows.map(({provider, id, updated, replyId}) => (
        {provider, id, updated, replyId})), value}),
    });
    for (const result of data.results) {
      if (result.ok) selected.delete(keyFor(result));
      else {
        const row = rows.find((item) => keyFor(item) === keyFor(result));
        showError("セッション操作 · " + (row?.title || result.id), result.error, true);
      }
    }
    if (data.results.every((result) => result.ok)) {
      showToast(action === "delete" ? `${rows.length} 件の履歴を削除しました。` : "更新しました。");
    }
  } catch (error) {
    showError("セッション操作", error.message, true);
  }
  await refresh();
}

for (const [category, {label}] of Object.entries(statusCategories)) {
  const tab = node("button", undefined, `category-${category}`);
  tab.type = "button";
  tab.dataset.view = category;
  const count = node("span", undefined, "view-count");
  tab.append(node("span", label), count);
  $("status-filters").append(tab);
  categoryCounts.set(category, count);
}

$("views").addEventListener("click", (event) => {
  const tab = event.target.closest("button[data-view]");
  if (!tab) return;
  if (view !== tab.dataset.view) openGroups.clear();
  view = tab.dataset.view;
  for (const sibling of $("views").querySelectorAll("button")) {
    if (sibling === tab) sibling.setAttribute("aria-current", "page");
    else sibling.removeAttribute("aria-current");
  }
  $("heading").textContent = statusCategories[view]?.label || {
    all: "セッション", cleanup: "古いセッションの整理",
  }[view];
  selected.clear();
  render();
});
for (const id of ["search", "provider", "days"]) {
  $(id).addEventListener("input", () => { selected.clear(); render(); });
}
$("grouping").addEventListener("change", () => {
  openGroups.clear();
  try {
    localStorage.setItem(groupingStorageKey, $("grouping").value);
  } catch {
    // Grouping also works when browser storage is unavailable.
  }
  render();
});
$("select-all").addEventListener("change", () => {
  selected = new Set($("select-all").checked ? visible(snapshot).slice(0, 100).map(keyFor) : []);
  render();
});
$("batch").addEventListener("click", () => {
  const rows = visible(snapshot).filter((row) => selected.has(keyFor(row)));
  if (rows.length > 100) return showError("履歴の削除", "一度に削除できるのは 100 件です。", true);
  if (rows.length) openDialog("delete", rows);
});
$("refresh").addEventListener("click", () => {
  if (loading) return;
  refresh(true, true);
  refreshRateLimits(true);
});
$("status-help").addEventListener("click", openStatusHelp);
$("details-dialog").addEventListener("close", () => {
  detailsRequest?.abort();
  detailsRequest = undefined;
  if (detailsRow) {
    const row = [...$("sessions").rows].find((row) => row.dataset.key === detailsRow);
    row?.querySelector(".message-preview")?.focus({preventScroll: true});
  } else {
    $("status-help").focus();
  }
  detailsRow = undefined;
});
$("cancel").addEventListener("click", () => $("dialog").close());
$("dialog-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const {action, rows} = pendingDialog;
  const value = action === "rename" ? $("title-input").value.trim() :
    action === "archive" ? Number($("retention").value) : undefined;
  if (action === "rename" && !value) return $("title-input").focus();
  $("dialog").close();
  act(action, rows, value);
});
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  refresh(true);
  refreshRateLimits();
});
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
setInterval(() => { if (!document.hidden) refreshRateLimits(); }, 15000);
try {
  for (const entry of JSON.parse(sessionStorage.getItem(errorStorageKey) || "[]")) {
    const [title, detail] = JSON.parse(entry);
    showError(title, detail);
  }
} catch {
  // A saved error is optional when opening the page.
}
try {
  const savedGrouping = localStorage.getItem(groupingStorageKey);
  if (savedGrouping === "elapsed" || savedGrouping === "folder") $("grouping").value = savedGrouping;
} catch {
  // Grouping starts off when browser storage is unavailable.
}
refresh(true);
renderRateLimits();
refreshRateLimits();
