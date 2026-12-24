"use strict";

const $ = (id) => document.getElementById(id);
// 一覧の絞り込みは、起動している場所で分ける。状態（処理中など）は、行のバッジと並び順に使う。
const placeCategories = {
  browser: {label: "起動中(ブラウザ)"},
  cli: {label: "起動中(CLI)"},
  stopped: {label: "未起動"},
};
const statusCategories = {
  waiting: {color: "青", label: "処理中"},
  cli: {color: "赤", label: "CUI 対応"},
  idle: {color: "琥珀色", label: "入力待ち"},
  history: {color: "灰色", label: "未起動"},
};
// 状態は CUI 上の AI の動きだけで決まる。
const statusInfo = {
  processing: ["◷", "処理中", "waiting", "AI が応答を作成中、または処理の完了を待っています。"],
  permission: ["🔒", "承認待ち", "cli", "CUI で実行を承認または拒否してください。"],
  awaiting_choice: ["☷", "選択待ち", "cli", "CUI で選択または回答してください。"],
  idle: ["❯", "入力待ち", "idle", "AI の応答が終わり、CUI で次の指示を待っています。"],
  history_only: ["▤", "未起動", "history", "CLI で起動していないセッションです。ローカル履歴から確認できます。"],
  terminal_starting: ["◷", "起動中", "waiting", "端末で起動しています。セッションの情報を取得できるまで、少しお待ちください。"],
  terminal_exited: ["■", "終了済み", "cli", "端末の CLI が終了しました。出力を確認して、端末を終了してください。"],
  history_pending: ["▤", "履歴未保存", "history", "CUI で開いていないセッションで、会話履歴はまだ保存されていません。保存されると履歴の操作が使えます。"],
};
// 未読・既読の印は今は表示しないが、statusInfo と同じ形で再利用できるよう残す。
const replyMarks = {
  unread: ["!", "未読", "review", "新しい返信を確認してください。読んだら「既読にする」を押せます。"],
  read: ["✓", "既読", "continue", "最新の返信は確認済みです。新しい返信が届くと未読になります。"],
};
// 「既読にする」は行に表示しないため、アイコンの説明からも外す。
const hiddenActions = new Set(["read"]);
// 人が手で付けるラベル。並び順が表示順になる。
// app.py の SESSION_LABELS と同じキーと順序に揃える（片方だけ変えると、知らないラベルで描画が止まる）。
const sessionLabels = {
  delete_planned: ["🗑️", "削除予定", "もう使わないセッションです。整理のときに削除します。"],
  release_waiting: ["⭐", "リリース待ち", "マージ済みで、デプロイやリリースを待っています。"],
  reply_waiting: ["💬", "返信待ち", "レビュアーや依頼者など、人からの返事を待っています。"],
  order_waiting: ["⏳", "順序待ち", "先に片付ける別の作業が終わるまで止めています。"],
  needs_decision: ["🤔", "要判断", "AI が方針の承認や質問への回答を待っていて、自分が決めないと進みません。"],
  needs_check: ["🧪", "要動作確認", "実装は済んでいて、自分の手で動作を確かめる必要があります。"],
  archive: ["📦", "アーカイブ", "作業は終わっていて、見返すために残しています。"],
};
const providers = {
  claude: ["Claude Code", "claude.png"],
  codex: ["Codex", "codex.png"],
};
const usageLevels = [
  {id: "low", min: 0, color: "淡い緑", note: "残りの数値は緑"},
  {id: "green", min: 20, color: "緑"},
  {id: "medium", min: 50, color: "琥珀色"},
  {id: "high", min: 80, color: "赤"},
];
const actionInfo = {
  stop: ["端末を終了", "M6 6h12v12H6z"],
  terminal: ["端末で開く", "M4 5h16v14H4zM8 10l3 2-3 2M13 15h3"],
  resume: ["端末で再開", "M7 4l13 8-13 8z"],
  read: ["既読にする", "M5 12l4 4L19 6"],
  label: ["ラベル", "M3 3h8l10 10-8 8L3 11zM7.5 7.5h.01"],
  rename: ["名前変更", "M15 5l4 4M4 16L16.5 3.5a2 2 0 0 1 3 3L7 19l-4 1 1-4z"],
  delete: ["削除", "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5"],
  locked: ["削除ロック中", "M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3"],
};
const actionDescriptions = {
  stop: "ブラウザの端末で動いているセッションを終了します。実行中の処理も止まり、再開するときは会話を読み込み直します。",
  terminal: "このセッションを動かしている端末を、右の画面に表示します。",
  resume: "履歴のセッションを、端末で再開します。会話を読み込み直すため、トークンを使います。",
  read: "最新の返信を確認済みにします。",
  label: "セッションにラベルを付けたり外したりします。",
  rename: "セッション名を変更します。",
  delete: "セッションと関連するサブエージェントの履歴を完全に削除します。",
  locked: "Codex がこのセッションまたは関連するサブエージェントを使用中のため削除できません。ロックが解除されると自動で表示が更新されます。",
};
const projectIcons = {
  folder: "M3 7a2 2 0 0 1 2-2h4l3 3h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  branch: "M6 9v6m12-6a6 6 0 0 1-6 6H6",
};
const hour = 3_600_000;
const day = 24 * hour;
const batchLimit = 100;
const shortcutDoublePressMs = 700;
const shortcutWaitMs = 2000;
const dateFormat = new Intl.DateTimeFormat("ja-JP", {dateStyle: "short", timeStyle: "short"});
const timeFormat = new Intl.DateTimeFormat("ja-JP", {timeStyle: "medium"});
const errorDateFormat = new Intl.DateTimeFormat("ja-JP", {dateStyle: "short", timeStyle: "medium"});
const usageDateFormat = new Intl.DateTimeFormat("ja-JP", {month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit"});
const usagePercentFormat = new Intl.NumberFormat("ja-JP", {maximumFractionDigits: 1, roundingMode: "trunc"});
const keyFor = (row) => JSON.stringify([row.provider, row.id]);
let snapshot = [];
let cleaningUp = false;
let selected = new Set();
let pendingDialog;
let firstSemicolonAt;
let searchShortcutTimeout;
let loading = false;
let detailsRequest;
let detailsRow;
let detailsTrigger;
const staleIdleMs = 2 * hour;
let terminals = [];
let terminalView = null;
let terminalAuthorized = true;
let terminalStarting = false;
const launchCwdStorageKey = "session-dashboard:launch-cwd";
const splitWidthStorageKey = "session-dashboard:split-width";
const busyStatuses = new Set(["processing", "permission", "awaiting_choice"]);
const messagePreviews = new Map();
const openErrors = new Map();
const openGroups = new Set();
const categoryCounts = new Map();
const errorStorageKey = "session-dashboard:open-errors";
const groupingStorageKey = "session-dashboard:grouping";
let syncErrors;
let usageErrors;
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
  const control = button(undefined, handler, action === "delete" || action === "stop" ? "icon-action danger" : "icon-action");
  control.title = label;
  control.setAttribute("aria-label", label);
  control.append(lineIcon(shape));
  return control;
}

function saveErrors() {
  try {
    const records = [...openErrors.values()].map(({title, detail, occurredAt}) => ({title, detail, occurredAt}));
    sessionStorage.setItem(errorStorageKey, JSON.stringify(records));
  } catch {
    // The open error panel also works when tab storage is unavailable.
  }
}

function showError(title, detail, reveal = false, {occurredAt = Date.now(), keepTimestamp = false} = {}) {
  const key = JSON.stringify([title, detail]);
  const existing = openErrors.get(key);
  let entry = existing?.entry;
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
    entry.append(node("h3", title), node("p", undefined, "error-timestamp"), text, actions);
    $("errors").hidden = false;
    $("error-list").append(entry);
  }
  if (!existing || !keepTimestamp) {
    const stamp = entry.querySelector(".error-timestamp");
    const date = new Date(occurredAt);
    stamp.textContent = "発生日時 ";
    if (occurredAt !== null && Number.isFinite(date.getTime())) {
      const time = node("time", errorDateFormat.format(date));
      time.dateTime = date.toISOString();
      stamp.append(time);
    } else {
      stamp.append("不明");
    }
    openErrors.set(key, {title, detail, occurredAt, entry});
    saveErrors();
  }
  if (reveal) entry.scrollIntoView({block: "nearest"});
}

function showToast(text) {
  const toast = node("p", text, "toast");
  $("toasts").append(toast);
  setTimeout(() => toast.remove(), 3500);
}

// 起動している場所。ダッシュボードの端末があればブラウザ、起動中の状態ならCLI、それ以外は未起動。
const runningStatuses = new Set(["processing", "permission", "awaiting_choice", "idle", "terminal_starting", "terminal_exited"]);
function placeFor(row) {
  if (row.terminal) return "browser";
  return runningStatuses.has(row.status) ? "cli" : "stopped";
}

// 並び順: 対応が必要なもの（CUI 対応・終了済み）→ 処理中 → 入力待ち → 未起動。
const attentionOrder = {permission: 0, awaiting_choice: 0, terminal_exited: 0, processing: 1, terminal_starting: 1, idle: 2};
function attentionRank(row) {
  return attentionOrder[row.status] ?? 3;
}

function visible(rows) {
  const query = $("search").value.trim().toLocaleLowerCase();
  const providerFilters = $("provider-filters").querySelectorAll("input:checked");
  const enabledProviders = new Set([...providerFilters].map((input) => input.value));
  const enabledPlaces = new Set(placeOptions.filter((input) => input.checked).map((input) => input.value));
  const enabledLabels = new Set(labelOptions.filter((input) => input.checked).map((input) => input.value));
  const now = Date.now();
  const days = Number($("days").value);
  const matches = rows.filter((row) => {
    if (!enabledProviders.has(row.provider)) return false;
    if (query && ![row.title, row.project, row.branch, row.id].some(
      (value) => value && value.toLocaleLowerCase().includes(query))) return false;
    // ラベルは選んだもののどれかが付いた行に絞る。何も選ばなければ 0 件になる。
    // ラベルのない行は、全ラベルにチェックがあるときだけ表示する。
    if (row.labels.length ? !row.labels.some((label) => enabledLabels.has(label))
      : enabledLabels.size < labelOptions.length) return false;
    if (cleaningUp) return $("days").validity.valid && days > 0 &&
      row.historyAvailable && !row.active && row.updated > 0 &&
      row.updated < now - days * day;
    return enabledPlaces.has(placeFor(row));
  });
  // 同じ順位の中は、サーバーが返した順（最終更新の新しい順）のまま。
  if (!cleaningUp) matches.sort((a, b) => attentionRank(a) - attentionRank(b));
  return matches;
}

// 行ではラベルを絵文字だけで示し、名前と意味はカーソルを合わせたときに出す。
function sessionLabelChip(label) {
  const [emoji, name, description] = sessionLabels[label];
  const chip = node("span", emoji, "session-label");
  chip.title = `${name}：${description}`;
  chip.setAttribute("role", "img");
  chip.setAttribute("aria-label", name);
  return chip;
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

function remainingPercent(used) {
  // 0.1% 単位の整数で計算し、残りを実際より多く見せない。
  return Math.max(0, 1000 - Math.ceil(used * 10)) / 10;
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
  const value = node("span", "残り未取得");
  if (expired) value.textContent = "更新待ち";
  const level = available ? usageLevels.findLast(({min}) => used >= min).id : undefined;
  if (available) {
    const number = node("span", usagePercentFormat.format(remainingPercent(used)), "usage-remaining usage-level");
    number.dataset.level = level;
    value.replaceChildren("残り ", number, "%");
  }
  header.append(node("strong", duration), value);
  row.append(header);
  if (available) {
    const bar = node("progress", undefined, "usage-bar usage-level");
    bar.max = 100;
    bar.value = Math.min(100, used);
    bar.dataset.level = level;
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
    if (usageErrors?.has(provider) || usageErrors?.has("connection")) {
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

function openDetails(title, {rowKey, trigger} = {}) {
  cancelSearchShortcut();
  detailsRow = rowKey;
  detailsTrigger = trigger;
  $("details-title").textContent = title;
  $("details-content").replaceChildren();
  $("details-dialog").showModal();
}

function isDialogBackdrop(event) {
  const dialog = event.currentTarget;
  if (event.target !== dialog) return false;
  const {left, right, top, bottom} = dialog.getBoundingClientRect();
  return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
}

function openStatusHelp(event) {
  openDetails("状態の説明", {trigger: event.currentTarget});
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

function openIconHelp(event) {
  const button = event.currentTarget;
  const lockRowKey = button.closest("tbody tr")?.dataset.key;
  // 一覧は定期的に作り直されるため、行の削除ロックから開いたときは閉じる時点のボタンを探し直す。
  const trigger = lockRowKey
    ? () => [...$("sessions").rows].find((row) => row.dataset.key === lockRowKey)?.querySelector(".delete-lock") ?? $("icon-help")
    : button;
  openDetails("アイコンの説明", {trigger});
  const guide = node("div", undefined, "status-guide icon-guide");
  const list = node("dl");
  for (const [action, [label, shape]] of Object.entries(actionInfo)) {
    if (hiddenActions.has(action)) continue;
    const term = node("dt");
    const icon = node("span", undefined, action === "locked" ? "icon-action delete-lock" : "icon-action");
    icon.append(lineIcon(shape));
    term.append(icon, label);
    list.append(term, node("dd", actionDescriptions[action]));
  }
  guide.append(list);
  $("details-content").append(guide);
}

function openUsageHelp(event) {
  openDetails("使用率の色の説明", {trigger: event.currentTarget});
  const guide = node("ul", undefined, "usage-guide");
  for (const [index, {id, min, color, note}] of usageLevels.entries()) {
    const next = usageLevels[index + 1];
    const lower = min ? `${min}%以上` : "";
    const upper = next ? `${next.min}%未満` : "";
    const marker = node("span", undefined, "usage-swatch usage-level");
    marker.dataset.level = id;
    marker.setAttribute("aria-hidden", "true");
    const item = node("li");
    item.append(marker, node("span", `${lower}${upper} · ${color}${note ? `（${note}）` : ""}`));
    guide.append(item);
  }
  $("details-content").append(guide);
}

async function openUserMessages(row) {
  openDetails("直近のユーザーメッセージ", {rowKey: keyFor(row)});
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

function projectIcon(kind) {
  const icon = lineIcon(projectIcons[kind], `project-icon ${kind}-icon`);
  if (kind === "branch") {
    const dots = document.createElementNS(icon.namespaceURI, "path");
    dots.setAttribute("class", "branch-dots");
    dots.setAttribute("d", "M6 9a3 3 0 1 1 0-6 3 3 0 0 1 0 6zm0 12a3 3 0 1 1 0-6 3 3 0 0 1 0 6zM18 9a3 3 0 1 1 0-6 3 3 0 0 1 0 6z");
    icon.append(dots);
  }
  return icon;
}

function projectEntry(value, label, kind) {
  const entry = node("span", undefined, "project-entry");
  entry.title = label;
  entry.append(projectIcon(kind), node("span", label + " ", "visually-hidden"), node("span", value));
  return entry;
}

function timestampLine(label, value) {
  const line = node("span", undefined, "timestamp");
  const date = value ? new Date(value) : null;
  const time = node(date ? "time" : "span", date ? dateFormat.format(date) : "—");
  if (date) time.dateTime = date.toISOString();
  line.append(node("span", label), time);
  return line;
}

function rowNode(row) {
  const tr = node("tr");
  tr.dataset.key = keyFor(row);
  if (cleaningUp) {
    const checkCell = node("td", undefined, "select-cell");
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
  // セッションの情報は1つの欄に、状態と日時と操作・タイトル・パスとブランチ・本文の段に分けて積む。
  const session = node("td");
  const top = node("div", undefined, "row-top");
  const info = node("div", undefined, "row-info");
  info.append(labelBadge(row.provider, true), stateBadge(row.status));
  const place = placeFor(row);
  if (place !== "stopped") {
    const chip = node("span", place === "browser" ? "ブラウザ" : "CLI", `session-place ${place}`);
    chip.title = place === "browser" ? "このダッシュボードの端末で動いています。" : "Windows Terminal などの CLI で動いています。";
    info.append(chip);
  }
  if (row.status === "idle" && row.updated > 0 && Date.now() - row.updated >= staleIdleMs) {
    const stale = node("span", "放置", "session-stale");
    stale.title = "入力待ちが2時間以上続いています。";
    info.append(stale);
  }
  if (row.memoryKb > 0) {
    const memory = node("span", formatMemory(row.memoryKb), "session-memory");
    memory.title = "このセッションの CLI と、その子プロセスが使っているメモリです。";
    info.append(memory);
  }
  if (row.created) {
    const elapsed = Math.max(0, calendarDay(new Date()) - calendarDay(new Date(row.created)));
    info.append(node("span", `${elapsed}日経過`, "session-elapsed"));
  }
  info.append(timestampLine("開始", row.created), timestampLine("最終更新", row.updated));
  // 操作は独立した塊にし、1段目の右端に固定する。
  const group = node("div", undefined, "row-actions");
  top.append(info, group);
  const title = node("div", undefined, "title");
  // ラベルはタイトルの文字と見分けられるよう、まとめて1つの枠に入れる。
  if (row.labels.length) {
    const labels = node("span", undefined, "session-labels");
    labels.append(...row.labels.map(sessionLabelChip));
    title.append(labels);
  }
  title.append(row.title);
  if (row.conversationEmpty) {
    const badge = node("span", undefined, "conversation-empty");
    badge.append(lineIcon("M4 4h16v12H9l-5 4z", "project-icon"), node("span", "やり取りなし"));
    title.append(badge);
  }
  session.append(top, title);
  if (row.project || row.branch) {
    const project = node("p", undefined, "project project-meta");
    if (row.project) project.append(projectEntry(row.project, "フォルダ", "folder"));
    if (row.branch) project.append(projectEntry(row.branch, "ブランチ", "branch"));
    session.append(project);
  }
  if (row.historyAvailable) {
    const previews = node("div", undefined, "message-previews");
    previews.append(node("span", "メッセージを読み込み中…", "message-note"));
    previewRows.set(previews, row);
    session.append(previews);
  }
  if (cleaningUp) session.append(node("p", `最終更新から ${Math.floor((Date.now() - row.updated) / day)} 日経過`, "project"));
  // 操作を常に同じ位置に並べ、使えない操作は押せない状態で表示する。
  const history = row.historyAvailable;
  const labelAction = actionButton("label", () => openDialog("label", [row]));
  labelAction.disabled = !history || cleaningUp;
  const rename = actionButton("rename", () => openDialog("rename", [row]));
  rename.disabled = !history || cleaningUp;
  let removal;
  if (history && row.deleteLocked) {
    removal = actionButton("locked", openIconHelp);
    removal.classList.add("delete-lock");
    removal.title = actionDescriptions.locked;
    removal.setAttribute("aria-label", "削除ロック中。アイコンの説明を開く");
    removal.setAttribute("aria-haspopup", "dialog");
  } else {
    removal = actionButton("delete", () => openDialog("delete", [row]));
    removal.disabled = !history || row.active;
  }
  const terminalAction = row.terminal ?
    actionButton("terminal", () => openTerminal(row.terminal)) :
    actionButton("resume", () => startTerminal({provider: row.provider, resume: row.id}));
  terminalAction.disabled = cleaningUp || !terminalAuthorized || (!row.terminal && (!history || row.active));
  if (terminalAction.disabled && !cleaningUp) {
    terminalAction.title = terminalAuthorized ?
      "端末で開いているセッションだけ、ここから表示できます。" : "端末を使うには、up が表示するトークン付きの URL を開いてください。";
  }
  const stopAction = actionButton("stop", () => endTerminals([row.terminal]));
  stopAction.disabled = cleaningUp || !terminalAuthorized || !row.terminal;
  if (stopAction.disabled && !cleaningUp) {
    stopAction.title = terminalAuthorized ?
      "ブラウザの端末で動いているセッションだけ、ここから終了できます。" : "端末を使うには、up が表示するトークン付きの URL を開いてください。";
  }
  group.append(terminalAction, stopAction, labelAction, rename, removal);
  tr.append(session);
  return tr;
}

function selectedForAction(rows, action) {
  return rows.filter((row) => selected.has(keyFor(row)) && (action !== "delete" || !row.deleteLocked));
}

function updateSelection(rows) {
  const count = rows.filter((row) => selected.has(keyFor(row))).length;
  for (const button of $("cleanup-actions").querySelectorAll("button")) {
    const [label] = actionInfo[button.dataset.action];
    const eligible = selectedForAction(rows, button.dataset.action).length;
    button.disabled = !eligible;
    button.textContent = eligible ? `${eligible} 件の履歴を${label}` : `選択した履歴を${label}`;
  }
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
  // 行は注意の順に並んでいる。グループの順番は、各グループの最新の更新で決め、注意の順はグループの中だけで使う。
  const latest = (group) => Math.max(...group.map((row) => row.updated || 0));
  const ordered = [...groups].sort((a, b) => latest(b[1]) - latest(a[1]));
  for (const [label, group] of ordered) {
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
    if (grouping === "folder") toggle.append(projectIcon("folder"));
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
  $("age-filter").hidden = $("cleanup-actions").hidden = !cleaningUp;
  const resultCount = $("result-count");
  const memoryTotal = rows.reduce((sum, row) => sum + (row.memoryKb || 0), 0);
  const countLabel = `表示件数 ${rows.length.toLocaleString("ja-JP")} 件` +
    (memoryTotal > 0 ? ` · 合計メモリ ${formatMemory(memoryTotal)}` : "");
  if (resultCount.textContent !== countLabel) resultCount.textContent = countLabel;
  for (const [category, count] of categoryCounts) {
    count.textContent = snapshot.filter((row) => placeFor(row) === category).length;
  }
  const endable = rows.filter((row) => row.terminal).length;
  const endVisible = $("end-visible-terminals");
  endVisible.hidden = cleaningUp || !terminalAuthorized || endable === 0;
  endVisible.textContent = `表示中のブラウザ端末 ${endable} 件を終了`;
  for (const [label, count] of labelCounts) {
    count.textContent = snapshot.filter((row) => row.labels.includes(label)).length;
  }
  const list = $("sessions");
  const focused = document.activeElement;
  const focusRow = focused?.closest("tbody tr");
  const focusKey = focusRow?.dataset.key;
  const focusGroup = focusRow?.dataset.groupKey;
  const focusPreview = focused?.matches(".message-preview");
  const actionSelector = "button:not(.message-preview),input";
  const focusIndex = focusRow ? [...focusRow.querySelectorAll(actionSelector)].indexOf(focused) : -1;
  const next = renderRows(rows, cleaningUp ? 2 : 1);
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
    let control;
    if (focusPreview) {
      control = replacement?.querySelector(".message-preview");
    } else if (replacement && focusIndex >= 0) {
      // 押せなくなった操作にはフォーカスできないため、同じ行の次の、なければ前の押せる操作へ移す。
      const controls = [...replacement.querySelectorAll(actionSelector)];
      control = controls.slice(focusIndex).find((candidate) => !candidate.disabled) ??
        controls.slice(0, focusIndex).reverse().find((candidate) => !candidate.disabled);
    }
    control?.focus({preventScroll: true});
  }
  $("empty").hidden = rows.length > 0;
  $("empty").textContent = cleaningUp ? "削除候補はありません。" : "表示するセッションはありません。";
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
    if (reveal || previous?.get(provider) !== detail) {
      const title = provider === "codex-unsaved" ? "Codex の未保存セッションの取得" :
        providers[provider] ? `${providers[provider][0]} の${activity}` : activity;
      // The first poll may see an error already restored from this tab's storage.
      showError(title, detail, reveal, {keepTimestamp: !previous && !reveal});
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
    // 端末の一覧は、要求のたびにサーバーが取り直す。この時計（ブラウザ）だけで、画面を開いたあとの要求かを判断する。
    const requestedAt = Date.now();
    const data = await fetchJson("api/sessions" + (force ? "?refresh=1" : ""));
    snapshot = data.sessions;
    terminalAuthorized = data.terminalAuthorized !== false;
    // 一覧を取得できなかったとき（null）は、端末が0件になったとは扱わない。
    if (Array.isArray(data.terminals)) {
      terminals = data.terminals;
      renderTerminals(requestedAt);
    } else {
      renderTerminals();
    }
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
  cancelSearchShortcut();
  const deleting = action === "delete";
  const labeling = action === "label";
  pendingDialog = {action, rows};
  $("dialog-title").textContent = deleting ? "履歴を完全に削除" : labeling ? "ラベルを編集" : "セッション名を変更";
  $("dialog-message").textContent = deleting ?
    "選択した履歴と、関連するサブエージェントの履歴を完全に削除します。" : rows[0].title;
  $("dialog-sessions").hidden = !deleting;
  $("dialog-sessions").replaceChildren(...rows.map((row) => node("li", providers[row.provider][0] + " · " + row.title)));
  $("title-label").hidden = action !== "rename";
  $("title-input").value = rows[0].title;
  $("label-choices").hidden = !labeling;
  $("label-choice-list").replaceChildren(...Object.entries(sessionLabels).map(([label, [emoji, name, description]]) => {
    const choice = node("label", undefined, "label-choice");
    const input = node("input");
    input.type = "checkbox";
    input.value = label;
    input.checked = rows[0].labels.includes(label);
    const text = node("span", undefined, "label-choice-text");
    text.append(node("span", `${emoji} ${name}`, "label-choice-name"), node("span", description, "label-choice-note"));
    choice.append(input, text);
    return choice;
  }));
  $("confirm").textContent = deleting ? "完全に削除" : "保存";
  $("confirm").className = deleting ? "danger" : "primary";
  $("dialog").showModal();
  if (action === "rename") $("title-input").focus();
  else if (labeling) $("label-choices").querySelector("input").focus();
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
      const completed = action === "delete";
      showToast(completed ? `${rows.length} 件の履歴を${actionInfo[action][0]}しました。` : "更新しました。");
    }
  } catch (error) {
    showError("セッション操作", error.message, true);
  }
  await refresh();
}

const placeFilters = $("place-filters");
const allPlaces = $("all-places");
const placeOptions = Object.entries(placeCategories).map(([category, {label}]) => {
  const option = node("label", undefined, `category-place-${category}`);
  const input = node("input");
  input.type = "checkbox";
  input.value = category;
  input.defaultChecked = true;
  input.setAttribute("form", "search-filters");
  const count = node("span", undefined, "view-count");
  option.append(input, node("span", label), count);
  placeFilters.append(option);
  categoryCounts.set(category, count);
  return input;
});

const labelCounts = new Map();
const labelOptions = Object.entries(sessionLabels).map(([label, [emoji, name]]) => {
  const option = node("label");
  const input = node("input");
  input.type = "checkbox";
  input.value = label;
  input.defaultChecked = true;
  input.setAttribute("form", "search-filters");
  const count = node("span", undefined, "label-count");
  option.append(input, node("span", `${emoji} ${name}`), count);
  $("label-filters").append(option);
  labelCounts.set(label, count);
  return input;
});

function updateAllPlaces() {
  allPlaces.checked = placeOptions.every((input) => input.checked);
  allPlaces.indeterminate = !allPlaces.checked && placeOptions.some((input) => input.checked);
}

function rememberGrouping(value) {
  try {
    localStorage.setItem(groupingStorageKey, value);
  } catch {
    // Grouping also works when browser storage is unavailable.
  }
}

function resetFilters() {
  $("search-filters").reset();
  updateAllPlaces();
  placeFilters.scrollLeft = 0;
  openGroups.clear();
  selected.clear();
  rememberGrouping($("grouping").value);
  render();
}

function cancelSearchShortcut() {
  firstSemicolonAt = undefined;
  if (searchShortcutTimeout === undefined) return;
  clearTimeout(searchShortcutTimeout);
  searchShortcutTimeout = undefined;
  document.body.removeAttribute("data-shortcut-pending");
  $("search-shortcut-status").textContent = "";
}

$("cleanup-view").addEventListener("click", (event) => {
  cleaningUp = !cleaningUp;
  const control = event.currentTarget;
  control.textContent = cleaningUp ? "一覧に戻る" : "セッションの整理";
  control.toggleAttribute("data-cleanup-active", cleaningUp);
  placeFilters.disabled = cleaningUp;
  $("heading").textContent = cleaningUp ? "セッションの整理" : "セッション一覧";
  openGroups.clear();
  selected.clear();
  render();
});
placeFilters.addEventListener("change", (event) => {
  if (event.target === allPlaces) {
    for (const input of placeOptions) input.checked = allPlaces.checked;
  }
  updateAllPlaces();
  openGroups.clear();
  render();
});
function labelFiltersChanged() {
  // ほかの絞り込みと同じく、隠れた行の選択を残さない。
  selected.clear();
  openGroups.clear();
  render();
}

function setAllLabels(checked) {
  for (const input of labelOptions) input.checked = checked;
  labelFiltersChanged();
}

$("label-filters").addEventListener("change", labelFiltersChanged);
$("labels-select-all").addEventListener("click", () => setAllLabels(true));
$("labels-clear").addEventListener("click", () => setAllLabels(false));
placeFilters.addEventListener("keydown", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || event.defaultPrevented || event.isComposing ||
      event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return;
  if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
  event.preventDefault();
  const options = [allPlaces, ...placeOptions];
  const step = event.key === "ArrowLeft" ? -1 : 1;
  options[(options.indexOf(input) + step + options.length) % options.length].focus();
});
for (const [provider, [name]] of Object.entries(providers)) {
  const option = node("label");
  const input = node("input");
  input.type = "checkbox";
  input.value = provider;
  input.defaultChecked = true;
  input.setAttribute("aria-label", name);
  option.append(input, labelBadge(provider, true));
  $("provider-filters").append(option);
}
for (const id of ["search", "provider-filters", "days"]) {
  $(id).addEventListener("input", () => { selected.clear(); render(); });
}
$("grouping").addEventListener("change", (event) => {
  openGroups.clear();
  rememberGrouping(event.target.value);
  render();
});
$("search-filters").addEventListener("submit", (event) => event.preventDefault());
$("reset-filters").append(lineIcon("M3 3v6h6M3.5 9a9 9 0 1 1-.5 6"));
$("reset-filters").addEventListener("click", resetFilters);
const scrollTopButton = $("scroll-top");
// Keep the button while it has focus so keyboard users do not lose their place.
const updateScrollTopButton = () => {
  scrollTopButton.hidden = window.scrollY < 200 && !scrollTopButton.matches(":focus-visible");
};
scrollTopButton.append(lineIcon("M12 19V5M5 12l7-7 7 7"));
scrollTopButton.addEventListener("click", () => {
  const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
  window.scrollTo({top: 0, behavior: smooth ? "smooth" : "auto"});
});
// Switching windows also blurs the button; keep it until focus really moves elsewhere.
scrollTopButton.addEventListener("blur", () => { if (document.hasFocus()) updateScrollTopButton(); });
window.addEventListener("scroll", updateScrollTopButton, {passive: true});
updateScrollTopButton();
document.addEventListener("keydown", (event) => {
  // The terminal passes every key to the CLI, including Escape and `;`.
  if (event.target instanceof Element && event.target.closest("#terminal-panel")) return;
  if (event.repeat) return;
  if (event.defaultPrevented || event.isComposing || event.key === "Process" ||
      event.ctrlKey || event.altKey || event.shiftKey || event.metaKey ||
      document.hidden || document.querySelector("dialog[open]")) {
    cancelSearchShortcut();
    return;
  }
  if (event.key === "Escape") {
    const focused = document.activeElement;
    const hasFocusedControl = focused instanceof HTMLElement && focused !== document.body;
    if (hasFocusedControl || searchShortcutTimeout !== undefined) event.preventDefault();
    cancelSearchShortcut();
    if (hasFocusedControl) focused.blur();
    return;
  }
  const target = event.target;
  if (target instanceof HTMLElement && (
    target.isContentEditable || target.matches("textarea, input:not([type=checkbox], [type=radio])")
  )) {
    cancelSearchShortcut();
    return;
  }
  if (searchShortcutTimeout !== undefined) {
    cancelSearchShortcut();
    const key = event.key.toLowerCase();
    if (key === "f" || key === "r" || key === "a" || key === "c") event.preventDefault();
    if (key === "f") $("search").focus();
    if (key === "r") resetFilters();
    if (key === "a") setAllLabels(true);
    if (key === "c") setAllLabels(false);
    return;
  }
  if (event.key !== ";") {
    firstSemicolonAt = undefined;
    return;
  }
  event.preventDefault();
  const now = performance.now();
  if (firstSemicolonAt === undefined || now - firstSemicolonAt > shortcutDoublePressMs) {
    firstSemicolonAt = now;
    return;
  }
  firstSemicolonAt = undefined;
  document.body.setAttribute("data-shortcut-pending", "");
  $("search-shortcut-status").textContent = "ショートカット入力待ち（F / R / A / C）";
  searchShortcutTimeout = setTimeout(cancelSearchShortcut, shortcutWaitMs);
});
document.addEventListener("compositionstart", cancelSearchShortcut);
document.addEventListener("pointerdown", cancelSearchShortcut);
window.addEventListener("blur", cancelSearchShortcut);
$("select-all").addEventListener("change", () => {
  selected = new Set($("select-all").checked ? visible(snapshot).slice(0, batchLimit).map(keyFor) : []);
  render();
});
$("cleanup-actions").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  const [label] = actionInfo[action];
  const rows = selectedForAction(visible(snapshot), action);
  if (rows.length > batchLimit) {
    return showError(`履歴の${label}`, `一度に${label}できるのは ${batchLimit} 件です。`, true);
  }
  if (rows.length) openDialog(action, rows);
});
$("refresh").addEventListener("click", () => {
  if (loading) return;
  refresh(true, true);
  refreshRateLimits(true);
});
$("status-help").addEventListener("click", openStatusHelp);
$("icon-help").addEventListener("click", openIconHelp);
$("usage-help").addEventListener("click", openUsageHelp);
for (const dialog of document.querySelectorAll("dialog")) {
  let pressedBackdrop = false;
  dialog.addEventListener("pointerdown", (event) => {
    pressedBackdrop = event.isPrimary && event.button === 0 && isDialogBackdrop(event);
  });
  dialog.addEventListener("click", (event) => {
    if (pressedBackdrop && isDialogBackdrop(event)) dialog.close();
    pressedBackdrop = false;
  });
  dialog.addEventListener("close", () => {
    pressedBackdrop = false;
  });
}
$("details-dialog").addEventListener("close", () => {
  detailsRequest?.abort();
  detailsRequest = undefined;
  if (detailsRow) {
    const row = [...$("sessions").rows].find((row) => row.dataset.key === detailsRow);
    row?.querySelector(".message-preview")?.focus({preventScroll: true});
  } else (typeof detailsTrigger === "function" ? detailsTrigger() : detailsTrigger)?.focus({preventScroll: true});
  detailsRow = undefined;
  detailsTrigger = undefined;
});
$("cancel").addEventListener("click", () => $("dialog").close());
$("end-cancel").addEventListener("click", () => $("end-dialog").close());
$("dialog-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const {action, rows} = pendingDialog;
  const value = action === "rename" ? $("title-input").value.trim() :
    action === "label" ? [...$("label-choices").querySelectorAll("input:checked")].map((input) => input.value) : undefined;
  if (action === "rename" && !value) return $("title-input").focus();
  $("dialog").close();
  act(action, rows, value);
});
document.addEventListener("visibilitychange", () => {
  setTerminalPaused(document.hidden);
  if (document.hidden) {
    cancelSearchShortcut();
    return;
  }
  refresh(true);
  refreshRateLimits();
});
setInterval(() => { if (!document.hidden) refresh(); }, 2000);
setInterval(() => { if (!document.hidden) refreshRateLimits(); }, 15000);
try {
  for (const entry of JSON.parse(sessionStorage.getItem(errorStorageKey) || "[]")) {
    if (typeof entry === "string") {
      const [title, detail] = JSON.parse(entry);
      showError(title, detail, false, {occurredAt: null});
    } else {
      const {title, detail, occurredAt} = entry;
      showError(title, detail, false, {occurredAt: Number.isFinite(occurredAt) ? occurredAt : null});
    }
  }
} catch {
  // A saved error is optional when opening the page.
}
try {
  const savedGrouping = localStorage.getItem(groupingStorageKey);
  const grouping = $("grouping");
  if ([...grouping.options].some((option) => option.value === savedGrouping)) grouping.value = savedGrouping;
} catch {
  // Grouping starts off when browser storage is unavailable.
}

// ---- 端末 ----
function formatMemory(kib) {
  const mib = kib / 1024;
  return mib >= 1024 ? `${(mib / 1024).toFixed(1)} GB` : `${Math.round(mib)} MB`;
}

function terminalRow(item) {
  return item.session ? snapshot.find((candidate) => candidate.provider === item.session[0] && candidate.id === item.session[1]) : undefined;
}

function terminalTitleText(item) {
  if (item.exited != null) return `（終了済み・コード ${item.exited}）`;
  const folder = item.cwd.split("/").filter(Boolean).pop() || item.cwd;
  return terminalRow(item)?.title ?? (folder || "起動中");
}

function terminalTitle(item) {
  return `${providers[item.provider][0]} · ${terminalTitleText(item)}`;
}

// 右の画面の題名。製品はロゴ付きで出し、題名は、使える幅いっぱいに出して、はみ出した分は省く。
function setTerminalTitle(provider, text) {
  const title = $("terminal-title");
  if (title.dataset.provider === provider && title.dataset.text === text) return;
  title.dataset.provider = provider;
  title.dataset.text = text;
  const label = node("span", text, "terminal-title-text");
  title.title = `${providers[provider][0]} · ${text}`;
  title.replaceChildren(labelBadge(provider), label);
}

// 終了の確認。ブラウザ標準の confirm() は、ブラウザの設定や状態で表示されず、何も起きないことがあるため、ページ内のダイアログを使う。
let endDialogOpen = false;
function confirmEnd(items, busy) {
  if (endDialogOpen) return Promise.resolve(false);
  endDialogOpen = true;
  const dialog = $("end-dialog");
  $("end-message").textContent = items.length === 1 ? "この端末のセッションを終了します。" : `${items.length} 件の端末のセッションを終了します。`;
  $("end-sessions").replaceChildren(...items.map((item) => node("li", terminalTitle(item))));
  $("end-busy").hidden = busy === 0;
  $("end-busy").textContent = `うち ${busy} 件は、処理中または対応待ちです。`;
  dialog.returnValue = "";
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => {
      endDialogOpen = false;
      resolve(dialog.returnValue === "end");
    }, {once: true});
    dialog.showModal();
    $("end-cancel").focus();
  });
}

// 端末を終了する。確認のあと、1つずつ終了を要求し、失敗したものはまとめて報告する。
async function endTerminals(names) {
  const items = terminals.filter((item) => names.includes(item.name));
  if (!items.length) return;
  const busy = items.filter((item) => item.exited == null && busyStatuses.has(terminalRow(item)?.status)).length;
  if (!await confirmEnd(items, busy)) return;
  const results = await Promise.allSettled(items.map((item) => fetchJson("api/terminal", {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({action: "kill", name: item.name}),
  })));
  const failed = [];
  results.forEach((result, index) => {
    const item = items[index];
    if (result.status === "fulfilled") {
      if (terminalView?.name === item.name) closeTerminalView();
    } else {
      failed.push(`${terminalTitle(item)}: ${result.reason?.message ?? result.reason}`);
    }
  });
  if (failed.length) showError("セッションの終了", failed.join("\n"), true);
  else showToast(`${results.length} 件のセッションを終了しました。`);
  await refresh(true);
}

function setTerminalStatus(text) {
  $("terminal-status").textContent = text;
}

// observedAt は、一覧を要求した時刻（ブラウザの時計）。渡さなければ、端末が消えたかどうかは数えない。
function renderTerminals(observedAt) {
  $("terminal-new").disabled = !terminalAuthorized;
  $("terminal-summary").textContent = !terminalAuthorized ?
    "端末を使うには、up が表示するトークン付きの URL を開いてください" : "";
  const view = terminalView;
  if (view) {
    const shown = terminals.find((item) => item.name === view.name);
    const provider = view.name.split("-")[1];
    if (shown) setTerminalTitle(provider, terminalTitleText(shown));
    else if (view.ended || view.missing > 0) setTerminalTitle(provider, "（終了）");
    else if (!$("terminal-title").firstChild) setTerminalTitle(provider, view.name);
    // 起動した直後は、更新前の一覧に載っていないことがある。画面を開いたあとに取得した一覧で、
    // 2回続けて載っていないときだけ終了とみなす。
    if (terminals.some((item) => item.name === view.name)) view.missing = 0;
    else if (observedAt > view.openedAt) view.missing += 1;
    if (view.missing >= 2 && !view.ended) endTerminalView(view);
    const current = terminals.find((item) => item.name === view.name);
    if (current?.exited != null && !view.ended && !view.paused) {
      setTerminalStatus(`CLI が終了しました（コード ${current.exited}）。出力を確認し、左の一覧の「端末を終了」から終了してください`);
    }
  }
}

function base64ToBytes(text) {
  const binary = atob(text);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function postTerminal(view, body) {
  if (!view.streamId) return;
  // 順序を保つため、1つずつ送る。接続し直した場合に備えて、送る直前の stream を使う。
  view.sending = view.sending.then(() => {
    if (!view.streamId) return;
    return fetchJson("api/terminal", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({...body, stream: view.streamId}),
    });
  }).catch(() => {
    if (!view.ended) setTerminalStatus("送信できません");
  });
}

// UTF-16 のサロゲートペアを分けないように、入力を区切る。
function inputChunks(text, size = 16384) {
  const chunks = [];
  let start = 0;
  while (start < text.length) {
    let end = Math.min(start + size, text.length);
    const last = text.charCodeAt(end - 1);
    if (end < text.length && last >= 0xD800 && last <= 0xDBFF) end -= 1;
    chunks.push(text.slice(start, end));
    start = end;
  }
  return chunks;
}

function connectTerminal(view) {
  clearTimeout(view.retry);
  const query = new URLSearchParams({name: view.name, cols: view.term.cols, rows: view.term.rows});
  const source = new EventSource("api/terminal/stream?" + query);
  view.source = source;
  setTerminalStatus(view.connected ? "再接続中…" : "接続中…");
  source.addEventListener("ready", (event) => {
    view.streamId = event.data;
    view.connected = true;
    view.term.reset();
    setTerminalStatus("接続済み");
    postTerminal(view, {action: "resize", cols: view.term.cols, rows: view.term.rows});
    view.term.focus();
  });
  source.onmessage = (event) => view.term.write(base64ToBytes(event.data));
  source.addEventListener("end", () => {
    source.close();
    endTerminalView(view);
    refresh(true);
  });
  source.onerror = () => {
    source.close();
    view.streamId = null;
    if (view.ended || view.paused) return;
    setTerminalStatus("再接続中…");
    view.retry = setTimeout(() => retryTerminal(view), 2000);
  };
}

function retryTerminal(view) {
  if (view.ended || view.paused) return;
  if (!terminalAuthorized) {
    // トークンが変わったときは、接続を繰り返さずに、ログインし直すのを待つ。
    setTerminalStatus("ログインが必要です（up が表示する URL を開いてください）");
    view.retry = setTimeout(() => retryTerminal(view), 2000);
    return;
  }
  connectTerminal(view);
}

function endTerminalView(view) {
  view.ended = true;
  clearTimeout(view.retry);
  view.source?.close();
  view.streamId = null;
  setTerminalStatus("端末は終了しました");
}

// keepLayout が true のときは、端末を切り替えるだけなので、画面の配置とスクロールを動かさない。
function closeTerminalView(keepLayout = false) {
  const view = terminalView;
  if (!view) return;
  terminalView = null;
  view.ended = true;
  view.streamId = null;
  clearTimeout(view.retry);
  view.source?.close();
  view.observer.disconnect();
  view.term.dispose();
  $("terminal-screen").replaceChildren();
  if (keepLayout !== true) leaveTerminalLayout();
  $("terminal-title").replaceChildren();
  delete $("terminal-title").dataset.provider;
  delete $("terminal-title").dataset.text;
}

// 端末を開くと、本体の高さが画面に固定され、一覧は main の中でスクロールする。
// ウィンドウのスクロール位置が残ると、作業領域が画面の外へ押し出されるため、位置を main に引き継ぐ。
function enterTerminalLayout() {
  const workspace = $("workspace");
  if (workspace.classList.contains("terminal-open")) return;
  const scrolled = window.scrollY;
  $("terminal-panel").hidden = false;
  workspace.classList.add("terminal-open");
  document.body.classList.add("terminal-open");
  window.scrollTo(0, 0);
  workspace.querySelector("main").scrollTop = Math.max(0, scrolled - document.querySelector(".topbar").offsetHeight);
  applyLayout();
}

function leaveTerminalLayout() {
  const workspace = $("workspace");
  const scrolled = workspace.querySelector("main").scrollTop;
  $("terminal-panel").hidden = true;
  workspace.classList.remove("terminal-open", "list-hidden", "terminal-hidden", "dragging");
  document.body.classList.remove("terminal-open");
  splitMode = "split";
  applyLayout();
  window.scrollTo(0, scrolled ? scrolled + document.querySelector(".topbar").offsetHeight : 0);
}

// 一覧と端末の幅、最小化。幅は保存し、最小化の状態は端末を閉じるまで保つ。
const splitMinList = 18, splitMinTerminal = 20, splitHandleWidth = 14;
let splitMode = "split";
let listWidth = null;
try {
  const saved = Number(localStorage.getItem(splitWidthStorageKey));
  if (Number.isFinite(saved) && saved > 0) listWidth = saved;
} catch {
  // 保存先が使えないときは、既定の幅を使う。
}

function remPixels(rem) {
  return rem * parseFloat(getComputedStyle(document.documentElement).fontSize);
}

function clampListWidth(width) {
  const total = $("workspace").clientWidth;
  return Math.min(Math.max(width, remPixels(splitMinList)), Math.max(remPixels(splitMinList), total - splitHandleWidth - remPixels(splitMinTerminal)));
}

function applyLayout() {
  const workspace = $("workspace");
  workspace.classList.toggle("list-hidden", splitMode === "list-hidden");
  workspace.classList.toggle("terminal-hidden", splitMode === "terminal-hidden");
  if (listWidth) workspace.style.setProperty("--list-width", `${listWidth}px`);
  else workspace.style.removeProperty("--list-width");
  const open = workspace.classList.contains("terminal-open");
  // 境界の2つのボタン。隠した側があるときは、その側を戻すボタンだけを出す。
  const listToggle = $("list-toggle"), terminalToggle = $("terminal-toggle");
  listToggle.hidden = splitMode === "terminal-hidden";
  terminalToggle.hidden = splitMode === "list-hidden";
  const listHidden = splitMode === "list-hidden", terminalHidden = splitMode === "terminal-hidden";
  listToggle.textContent = listHidden ? "▶" : "◀";
  terminalToggle.textContent = terminalHidden ? "◀" : "▶";
  const listLabel = listHidden ? "一覧を表示" : "一覧を隠す", terminalLabel = terminalHidden ? "端末を表示" : "端末を隠す";
  listToggle.title = listLabel;
  listToggle.setAttribute("aria-label", listLabel);
  terminalToggle.title = terminalLabel;
  terminalToggle.setAttribute("aria-label", terminalLabel);
  if (open) {
    const main = workspace.querySelector("main").getBoundingClientRect().width;
    $("split-grip").setAttribute("aria-valuenow", String(Math.round(main / workspace.clientWidth * 100)));
  }
}

function saveListWidth() {
  try {
    if (listWidth) localStorage.setItem(splitWidthStorageKey, String(Math.round(listWidth)));
    else localStorage.removeItem(splitWidthStorageKey);
  } catch {
    // 保存できなくても、幅は変えられる。
  }
}

// 隠れている間は、領域の幅が0になる。そのまま合わせると、端末が極端に小さくなり、同じセッションに
// つないでいる別の画面（Windows Terminal など）の大きさも変わってしまうため、見えているときだけ合わせる。
function fitIfVisible(fit) {
  const screen = $("terminal-screen");
  if (screen.clientWidth < 120 || screen.clientHeight < 60) return;
  fit.fit();
}

// 見えないタブでは、接続を閉じる。ブラウザが同じホストへ開ける接続の数には上限があるため。
function setTerminalPaused(paused) {
  const view = terminalView;
  if (!view || view.ended) return;
  if (paused) {
    view.paused = true;
    clearTimeout(view.retry);
    view.source?.close();
    view.source = null;
    view.streamId = null;
    setTerminalStatus("一時停止中（このタブが見えるときに再接続します）");
  } else if (view.paused) {
    view.paused = false;
    connectTerminal(view);
  }
}

function openTerminal(name) {
  // 端末を開く操作は、隠していた端末を見せる。
  if (splitMode === "terminal-hidden") splitMode = "split";
  if (terminalView?.name === name && !terminalView.ended) {
    applyLayout();
    terminalView.term.focus();
    return;
  }
  closeTerminalView(true);
  enterTerminalLayout();
  applyLayout();
  const term = new Terminal({
    cursorBlink: true, fontSize: 14, scrollback: 0, allowProposedApi: true,
    fontFamily: '"Cascadia Mono", "Noto Sans Mono CJK JP", ui-monospace, monospace',
    theme: {background: "#0b1220", foreground: "#e6eaf5"},
  });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  term.open($("terminal-screen"));
  try {
    const webgl = new WebglAddon.WebglAddon();
    webgl.onContextLoss(() => webgl.dispose());
    term.loadAddon(webgl);
  } catch {
    // WebGL が使えないときは、既定の描画のまま使う。
  }
  fitIfVisible(fit);
  const view = {name, term, fit, source: null, streamId: null, sending: Promise.resolve(), ended: false, connected: false, missing: 0, openedAt: Date.now()};
  terminalView = view;
  view.observer = new ResizeObserver(() => fitIfVisible(fit));
  view.observer.observe($("terminal-screen"));
  term.onData((data) => {
    for (const chunk of inputChunks(data)) postTerminal(view, {action: "input", data: chunk});
  });
  term.onResize(({cols, rows}) => postTerminal(view, {action: "resize", cols, rows}));
  term.attachCustomKeyEventHandler((event) => {
    // 範囲を選んでいるときの Ctrl+C は、CLI へ送らずにコピーする。
    if (event.type === "keydown" && event.ctrlKey && !event.shiftKey && !event.altKey &&
        event.key.toLowerCase() === "c" && term.hasSelection()) {
      navigator.clipboard.writeText(term.getSelection()).catch(() => {});
      return false;
    }
    return true;
  });
  renderTerminals();
  if (document.hidden) {
    // 起動の待ち時間の間にタブが隠れたときは、見えるようになるまで接続しない。
    view.paused = true;
    setTerminalStatus("一時停止中（このタブが見えるときに再接続します）");
  } else {
    connectTerminal(view);
  }
}

async function startTerminal(body) {
  if (terminalStarting) return;
  terminalStarting = true;
  try {
    const data = await fetchJson("api/terminal", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({action: "start", ...body}),
    });
    await refresh(true);
    openTerminal(data.name);
  } catch (error) {
    showError("端末の起動", error.message, true);
  } finally {
    terminalStarting = false;
  }
}

function openLaunchDialog() {
  cancelSearchShortcut();
  const folders = [...new Set(snapshot.map((row) => row.project).filter(Boolean))].slice(0, 30);
  $("launch-folders").replaceChildren(...folders.map((folder) => {
    const option = node("option");
    option.value = folder;
    return option;
  }));
  let saved = null;
  try {
    saved = localStorage.getItem(launchCwdStorageKey);
  } catch {
    // 保存先が使えないときは、一覧の先頭のフォルダを使う。
  }
  $("launch-cwd").value = saved || folders[0] || "";
  $("launch-dialog").showModal();
  $("launch-cwd").select();
}

$("terminal-new").addEventListener("click", openLaunchDialog);
$("launch-cancel").addEventListener("click", () => $("launch-dialog").close());
$("launch-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const provider = $("launch-form").elements["launch-provider"].value;
  const cwd = $("launch-cwd").value.trim();
  if (!cwd) return;
  try {
    localStorage.setItem(launchCwdStorageKey, cwd);
  } catch {
    // 保存できなくても起動はできる。
  }
  $("launch-dialog").close();
  startTerminal({provider, cwd});
});
$("end-visible-terminals").addEventListener("click", () => {
  endTerminals(visible(snapshot).filter((row) => row.terminal).map((row) => row.terminal));
});
$("terminal-detach").addEventListener("click", () => closeTerminalView());
$("list-toggle").addEventListener("click", () => {
  splitMode = splitMode === "list-hidden" ? "split" : "list-hidden";
  applyLayout();
});
$("terminal-toggle").addEventListener("click", () => {
  splitMode = splitMode === "terminal-hidden" ? "split" : "terminal-hidden";
  applyLayout();
  if (splitMode === "split") terminalView?.term.focus();
});
{
  const handle = $("split-grip");
  const resizeTo = (width) => {
    splitMode = "split";
    listWidth = clampListWidth(width);
    applyLayout();
  };
  handle.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    const startX = event.clientX;
    const startWidth = $("workspace").querySelector("main").getBoundingClientRect().width;
    $("workspace").classList.add("dragging");
    const move = (moveEvent) => resizeTo(startWidth + moveEvent.clientX - startX);
    const stop = () => {
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", stop);
      handle.removeEventListener("pointercancel", stop);
      $("workspace").classList.remove("dragging");
      saveListWidth();
    };
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", stop);
    handle.addEventListener("pointercancel", stop);
  });
  handle.addEventListener("keydown", (event) => {
    const step = {ArrowLeft: -24, ArrowRight: 24}[event.key];
    if (!step) return;
    event.preventDefault();
    resizeTo($("workspace").querySelector("main").getBoundingClientRect().width + step);
    saveListWidth();
  });
  handle.addEventListener("dblclick", () => {
    splitMode = "split";
    listWidth = null;
    applyLayout();
    saveListWidth();
  });
}
$("terminal-cli").addEventListener("click", async () => {
  if (!terminalView) return;
  try {
    await navigator.clipboard.writeText(`tmux -L session-dashboard attach -t ${terminalView.name}`);
    showToast("コマンドをコピーしました。");
  } catch (error) {
    showError("コマンドのコピー", error.message, true);
  }
});
refresh(true);
renderRateLimits();
refreshRateLimits();
