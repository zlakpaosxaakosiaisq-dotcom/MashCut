/* MashCut front-end — no framework, no build step, no external requests. */
(() => {
  "use strict";

  const TOKEN = document.querySelector('meta[name="mc-token"]')?.content || "";
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  const ICONS = {
    trash: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4.5h6V7m-8 0 .7 12.2A1.8 1.8 0 0 0 9.5 21h5a1.8 1.8 0 0 0 1.8-1.8L17 7M10 11v6M14 11v6"/></svg>',
    retry: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 11a8 8 0 1 0-2.3 6.1M20 5v6h-6"/></svg>',
    download: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v11m0 0 4-4m-4 4-4-4M5 19h14"/></svg>',
    report: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3.5h7l4 4V20.5H7zM14 3.5v4h4M10 12h5M10 15.5h5"/></svg>',
    play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13l10.5-6.5z"/></svg>',
    stop: '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6.5" y="6.5" width="11" height="11" rx="2"/></svg>',
    folder: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7.5A2.5 2.5 0 0 1 6 5h4l2 2.5h6A2.5 2.5 0 0 1 20.5 10v6.5A2.5 2.5 0 0 1 18 19H6a2.5 2.5 0 0 1-2.5-2.5z"/></svg>',
    export: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15V4m0 0 4 4m-4-4L8 8M5 14v4.5A1.5 1.5 0 0 0 6.5 20h11a1.5 1.5 0 0 0 1.5-1.5V14"/></svg>',
    edit: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4l10.5-10.5a2.1 2.1 0 0 0-3-3L5 17zM14 6.5l3 3"/></svg>',
    check: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m5 12.5 4.2 4.2L19 7"/></svg>',
  };

  const PRESET_ICONS = {
    fast: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M13 2.5 5.5 13h5.6l-.6 8.5L18.5 11h-5.7z"/></svg>',
    story: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 4.5h9.5A2.5 2.5 0 0 1 17 7v10a2.5 2.5 0 0 1-2.5 2.5H5z"/><path d="M17 8.2h1.5A1.5 1.5 0 0 1 20 9.7v8.8a2 2 0 0 1-2 2H8"/></svg>',
    promo: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 8.5h14l-1.2 11H6.2z"/><path d="M8.5 8.5V7a3.5 3.5 0 0 1 7 0v1.5"/></svg>',
  };

  const KIND_LABELS = { url: "TikTok", local: "本地", demo: "示例" };
  const STUDIO_SOURCE_FOLD_THRESHOLD = 4;
  const STATUS_LABELS = { queued: "排队中", running: "生成中", done: "已完成", failed: "失败", cancelled: "已取消" };
  const TRANSITION_LABELS = { fade: "淡入淡出", smoothleft: "左滑", wipeleft: "擦除", circleopen: "圆形展开", dissolve: "叠化", fadeblack: "黑场" };
  const ENCODER_LABELS = { libx264: "libx264 CPU", h264_nvenc: "NVIDIA NVENC", h264_qsv: "Intel QSV", h264_amf: "AMD AMF" };
  const AUDIO_MODE_LABELS = { library: "随机替换原声", mix: "随机混合原声", original: "仅原声", mute: "静音" };
  const ACCOUNT_GROUP_LABELS = { grouped: "按分组", flat: "不分组" };

  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);

  const readPref = (key, fallback) => {
    try {
      const value = localStorage.getItem(`mashcut.${key}`);
      return value === null ? fallback : value;
    } catch (_) {
      return fallback;
    }
  };
  const writePref = (key, value) => {
    try { localStorage.setItem(`mashcut.${key}`, String(value)); } catch (_) { /* private mode */ }
  };

  const initialTarget = Number(readPref("target", "15"));
  const initialCount = Number(readPref("count", "2"));
  const savedAudioMode = readPref("audioMode", "");
  const savedSwitcherGroup = readPref("accountSwitcherGroup", "grouped");
  const readArrayPref = (key) => {
    try {
      const value = JSON.parse(readPref(key, "[]"));
      return Array.isArray(value) ? value.map(String) : [];
    } catch (_) {
      return [];
    }
  };
  const ui = {
    view: readPref("view", "studio"),
    preset: readPref("preset", "fast"),
    target: Number.isFinite(initialTarget) ? initialTarget : 15,
    count: Number.isFinite(initialCount) ? initialCount : 2,
    title: "",
    audioMode: savedAudioMode,
    audioModeExplicit: Boolean(savedAudioMode),
    audioModeOpen: false,
    categoryIds: readArrayPref("categoryIds"),
    libraryCategoryFilter: readPref("libraryCategoryFilter", "all"),
    discoverySelected: new Set(),
    discoveryId: null,
    discoveryCategoryId: "",
    discoveryBusy: false,
    discoverySaving: false,
    libraryCategoryBusy: false,
    librarySelecting: false,
    librarySelected: new Set(),
    libraryBatchCategoryId: "",
    libraryBatchBusy: false,
    categoryBusy: false,
    editingCategoryId: null,
    categoryColor: "",
    categoryReturn: "",
    submitting: false,
    submittingUrls: false,
    uploading: false,
    uploadingAudio: false,
    importingAudioUrl: false,
    savingAccount: false,
    accountBusy: false,
    switchingAccountId: null,
    accountSwitcherOpen: false,
    accountSwitcherTrigger: null,
    accountSwitcherQuery: "",
    accountSwitcherGroup: ["grouped", "flat"].includes(savedSwitcherGroup)
      ? savedSwitcherGroup
      : "grouped",
    editingAccountId: null,
    editingAccountName: "",
    editingAccountGroup: "",
    demoLoading: false,
    refreshing: false,
    pendingRefresh: false,
    pollTimer: null,
    previewVariantId: null,
    sourcePreviewId: null,
    audioPlayingId: null,
    studioSourcesExpanded: false,
    studioSourcesInitialized: false,
    studioSourcesSeen: 0,
    exportingBatchId: null,
    deletingBatchId: null,
    exportDialogBatchId: null,
    exportSaving: false,
    exportBrowsing: false,
  };
  let state = null;
  let accountsSignature = "";

  // ---------- small utilities ----------
  function formatClock(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    const minutes = Math.floor(total / 60);
    const secs = String(total % 60).padStart(2, "0");
    return `${minutes}:${secs}`;
  }
  function formatTotal(seconds) {
    const value = Math.max(0, Number(seconds) || 0);
    if (value >= 60) {
      const minutes = Math.floor(value / 60);
      const secs = Math.round(value - minutes * 60);
      return `${minutes} 分 ${secs} 秒`;
    }
    return `${Math.round(value)} 秒`;
  }
  function formatSize(bytes) {
    let value = Number(bytes) || 0;
    const units = ["B", "KB", "MB", "GB"];
    for (const unit of units) {
      if (value < 1024 || unit === "GB") return unit === "B" ? `${Math.round(value)} B` : `${value.toFixed(1)} ${unit}`;
      value /= 1024;
    }
    return `${value.toFixed(1)} GB`;
  }
  function formatDate(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    try {
      return new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
    } catch (_) {
      return date.toLocaleString();
    }
  }
  function shortVersion(value) {
    const line = String(value || "").split(/\r?\n/)[0];
    return line.length > 58 ? `${line.slice(0, 56)}…` : line;
  }
  function encoderLabel(encoder) {
    return ENCODER_LABELS[encoder] || encoder || "—";
  }
  function presetInfo(key) {
    return state?.presets.find((item) => item.key === key) || { name: "混剪", accent: "#c8ff4d", max_shots: 18, avg_shot: 1.25, transition: 0.18 };
  }
  function findSource(id) { return state?.sources.find((item) => item.id === id); }
  function findVariant(id) { return state?.variants.find((item) => item.id === id); }
  function findBatch(id) { return state?.batches.find((item) => item.id === id); }
  function findAccount(id) { return state?.accounts.find((item) => item.id === id); }
  function activeAccount() { return state?.accounts.find((item) => item.active) || null; }
  function findCategory(id) { return state?.categories?.find((item) => item.id === id); }
  function uncategorizedReadySources() {
    return (state?.sources || []).filter((source) => source.status === "ready" && !source.category_id);
  }
  function selectedCategories() {
    return (ui.categoryIds || []).filter((id) => id === "uncategorized" ? uncategorizedReadySources().length > 0 : Boolean(findCategory(id)));
  }
  function readyForSelectedCategories() {
    const selected = selectedCategories();
    const ready = (state?.sources || []).filter((source) => source.status === "ready");
    if (!selected.length) return ready;
    return ready.filter((source) => selected.includes(source.category_id || "uncategorized"));
  }

  function toast(message, type = "success", duration = 3800) {
    const stack = $("#toastStack");
    if (!stack) return;
    const node = document.createElement("div");
    node.className = `toast ${type}`;
    node.textContent = message;
    stack.appendChild(node);
    while (stack.children.length > 4) stack.firstElementChild.remove();
    window.setTimeout(() => {
      node.classList.add("leaving");
      window.setTimeout(() => node.remove(), 240);
    }, duration);
  }

  async function api(path, options = {}) {
    const opts = { ...options };
    opts.headers = { ...(options.headers || {}), "X-MC-Token": TOKEN };
    const accountScope = state?.settings?.active_account_id;
    if (accountScope) opts.headers["X-MC-Account"] = accountScope;
    if (opts.body && typeof opts.body === "object" && !(opts.body instanceof Blob) && !(opts.body instanceof FormData)) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    let response;
    try {
      response = await fetch(path, opts);
    } catch (_) {
      throw new Error("无法连接本地服务，请确认 MashCut 正在运行。");
    }
    let data = {};
    try { data = await response.json(); } catch (_) { /* non-json error */ }
    if (!response.ok) {
      const error = new Error(data.error || `请求失败（${response.status}）`);
      error.status = response.status;
      throw error;
    }
    return data;
  }

  // ---------- state / polling ----------
  function normalizeUi() {
    if (!state) return;
    if (!state.presets.some((item) => item.key === ui.preset)) ui.preset = state.presets[0]?.key || "fast";
    const choices = state.limits.target_choices || [10, 15, 20, 30];
    if (!choices.includes(Number(ui.target))) ui.target = choices.includes(15) ? 15 : choices[0];
    ui.target = Number(ui.target);
    ui.count = Math.max(1, Math.min(state.limits.max_count || 6, Number(ui.count) || 2));
    ui.title = String(ui.title || "").slice(0, state.limits.max_title || 24);
    const audioCount = state.audio_stats?.count || 0;
    if (!["original", "mute", "library", "mix"].includes(ui.audioMode)) {
      ui.audioMode = audioCount > 0 ? "library" : "original";
    }
    if ((ui.audioMode === "library" || ui.audioMode === "mix") && audioCount === 0) {
      ui.audioMode = "original";
      ui.audioModeExplicit = false;
    }
    const validCategoryIds = new Set((state.categories || []).map((category) => category.id));
    if ((state.sources || []).some((source) => source.status === "ready" && !source.category_id)) {
      validCategoryIds.add("uncategorized");
    }
    const validSelected = (ui.categoryIds || []).filter((id) => validCategoryIds.has(id));
    // 款式筛选是单选：旧版本保存了多个分类时回到「全部」。
    const nextCategoryIds = validSelected.length > 1 ? [] : validSelected;
    if (JSON.stringify(nextCategoryIds) !== JSON.stringify(ui.categoryIds || [])) {
      ui.categoryIds = nextCategoryIds;
      writePref("categoryIds", JSON.stringify(nextCategoryIds));
    }
    if (ui.libraryCategoryFilter !== "all" && !validCategoryIds.has(ui.libraryCategoryFilter)) {
      ui.libraryCategoryFilter = "all";
      writePref("libraryCategoryFilter", "all");
    }
    if (!["grouped", "flat"].includes(ui.accountSwitcherGroup)) {
      ui.accountSwitcherGroup = "grouped";
    }
    ui.accountSwitcherQuery = String(ui.accountSwitcherQuery || "").slice(0, 80);
    if (ui.librarySelecting) {
      const visibleIds = new Set(libraryVisibleSources().map((source) => source.id));
      ui.librarySelected = new Set(
        Array.from(ui.librarySelected || []).filter((sourceId) => visibleIds.has(sourceId))
      );
      if (
        ui.libraryBatchCategoryId
        && ui.libraryBatchCategoryId !== "__uncategorized__"
        && !findCategory(ui.libraryBatchCategoryId)
      ) {
        ui.libraryBatchCategoryId = "";
      }
    } else {
      ui.librarySelected = new Set();
      ui.libraryBatchCategoryId = "";
    }
    const discovery = state.discovery || null;
    if (!discovery) {
      ui.discoveryId = null;
      ui.discoverySelected = new Set();
      ui.discoveryCategoryId = "";
    } else {
      if (ui.discoveryId !== discovery.id) {
        ui.discoveryId = discovery.id;
        ui.discoverySelected = new Set();
        ui.discoveryCategoryId = "";
      }
      const selectableIds = new Set(
        discovery.entries
          .filter((entry) => entry.library_status !== "ready" && entry.library_status !== "importing")
          .map((entry) => entry.video_id)
      );
      ui.discoverySelected = new Set(
        Array.from(ui.discoverySelected || []).filter((videoId) => selectableIds.has(videoId))
      );
      if (ui.discoveryCategoryId && !findCategory(ui.discoveryCategoryId)) ui.discoveryCategoryId = "";
    }
    if (ui.previewVariantId && !state.variants.some((v) => v.id === ui.previewVariantId)) {
      ui.previewVariantId = null;
    }
    if (ui.sourcePreviewId) {
      const previewSource = findSource(ui.sourcePreviewId);
      if (!previewSource || previewSource.status !== "ready" || !previewSource.video_url) {
        const dialog = $("#sourcePreviewDialog");
        if (dialog?.open) dialog.close();
        ui.sourcePreviewId = null;
      }
    }
  }

  function schedulePoll() {
    window.clearTimeout(ui.pollTimer);
    if (state && (state.stats.global_active_count ?? state.stats.active_count) > 0) {
      ui.pollTimer = window.setTimeout(() => refresh({ silent: true }), 1050);
    }
  }

  async function refresh({ silent = true } = {}) {
    if (ui.refreshing) { ui.pendingRefresh = true; return; }
    ui.refreshing = true;
    try {
      const previousActiveBatches = new Set((state?.batches || []).filter((b) => b.status === "running").map((b) => b.id));
      const previousScope = state ? (state.settings.active_account_id || "") : null;
      const next = await api("/api/state");
      state = next;
      const nextScope = next.settings.active_account_id || "";
      if (previousScope !== null && previousScope !== nextScope) {
        ui.categoryIds = [];
        ui.libraryCategoryFilter = "all";
        ui.librarySelecting = false;
        ui.librarySelected = new Set();
        ui.libraryBatchCategoryId = "";
        ui.libraryBatchBusy = false;
        ui.discoverySelected = new Set();
        ui.discoveryId = null;
        ui.discoveryCategoryId = "";
        ui.previewVariantId = null;
        const sourcePreviewDialog = $("#sourcePreviewDialog");
        if (sourcePreviewDialog?.open) sourcePreviewDialog.close();
        ui.sourcePreviewId = null;
        ui.editingCategoryId = null;
        ui.editingAccountId = null;
        ui.editingAccountName = "";
        ui.editingAccountGroup = "";
        ui.studioSourcesExpanded = false;
        ui.studioSourcesInitialized = false;
        ui.studioSourcesSeen = 0;
        writePref("categoryIds", "[]");
        writePref("libraryCategoryFilter", "all");
        closeAccountSwitcher();
        closeAudioModeMenu();
      }
      normalizeUi();
      const newlyFinished = next.batches.filter((b) => previousActiveBatches.has(b.id) && b.status !== "running");
      renderAll();
      for (const batch of newlyFinished) {
        if (batch.status === "done") toast(`「${batch.title}」已生成。`);
        else toast(`「${batch.title}」部分未完成。`, "error");
      }
    } catch (error) {
      if (!silent) toast(error.message, "error");
      else console.warn(error);
      if (error.status === 403) window.clearTimeout(ui.pollTimer);
    } finally {
      ui.refreshing = false;
      if (ui.pendingRefresh) {
        ui.pendingRefresh = false;
        refresh({ silent: true });
      } else {
        schedulePoll();
      }
    }
  }

  // ---------- renderers ----------
  function renderAll() {
    if (!state) return;
    updateEnvUI();
    updateAccountUI();
    renderPresets();
    renderTargetChips();
    syncStaticControls();
    renderSources();
    renderDiscovery();
    renderCategoryControls();
    renderCategoryDialog();
    renderOutputs();
    renderAudioLibrary();
    renderSettingsEnv();
    renderAccounts();
    renderAccountSwitcher();
    updateSummary();
    updateNavCounts();
    setView(ui.view, false);
  }

  function updateNavCounts() {
    $("#navSourceCount").textContent = String(state.stats.source_count);
    $("#navOutputCount").textContent = String(state.stats.variant_count);
    $("#navAudioCount").textContent = String(state.stats.audio_count || 0);
    $("#heroDemoBtn").hidden = !state.stats.demo_available || state.sources.some((s) => s.kind === "demo");
  }

  function updateEnvUI() {
    const env = state.env;
    const status = $("#settingsEnvStatus");
    const label = $("#settingsEnvStatusText");
    if (status && label) {
      status.classList.remove("warn", "bad");
      if (env.can_render && env.can_download) {
        label.textContent = "环境就绪";
      } else if (env.can_render) {
        label.textContent = "仅本地导入";
        status.classList.add("warn");
      } else {
        label.textContent = "缺少渲染组件";
        status.classList.add("bad");
      }
      status.title = `FFmpeg：${env.ffmpeg ? "可用" : "未找到"} · yt-dlp：${env.ytdlp ? "可用" : "未找到"} · ${env.encoder_label}`;
    }
    const banner = $("#envBanner");
    if (env.errors && env.errors.length) {
      banner.hidden = false;
      banner.classList.toggle("bad", !env.can_render);
      banner.textContent = `环境：${env.errors.join(" ")}`;
    } else {
      banner.hidden = true;
    }
  }

  function updateAccountUI() {
    const account = activeAccount();
    const handle = account?.handle || state.settings.handle || "";
    $("#accountText").textContent = handle ? `@${handle}` : "绑定原账号";
    $("#accountBtn").classList.toggle("unbound", !handle);
    $("#accountBtn").title = account
      ? `${account.name ? `${account.name} · ` : ""}@${handle} · 点击切换账号`
      : "添加 TikTok 原账号";
    $("#bindBanner").hidden = Boolean(handle);
    const tag = $("#importAccountTag");
    if (tag) {
      tag.hidden = !handle;
      $("#importAccountHandle").textContent = handle ? `@${handle}` : "—";
    }
    const urlInput = $("#urlInput");
    const urlBlocked = !handle || !state.env.can_download;
    urlInput.disabled = urlBlocked;
    urlInput.placeholder = !handle
      ? "先绑定账号，再粘贴链接或 ID…"
      : (!state.env.can_download
        ? "未检测到 yt-dlp，请本地导入"
        : `留空读取当前账号 @${handle} 的主页\n或粘贴主页链接 / 每行一条视频链接或 ID`);
    const importTip = $("#importTip");
    if (importTip) {
      importTip.textContent = handle && state.env.can_download ? "留空读当前账号 · 最多 50 条" : "最多 50 条";
    }
  }

  function accountMeta(account) {
    const bits = [];
    if (account.importing_count) bits.push(`下载中 ${account.importing_count}`);
    if (account.source_count) bits.push(`${account.source_count} 素材`);
    else bits.push("无素材");
    if (account.variant_count) bits.push(`${account.variant_count} 成片`);
    const used = formatDate(account.last_used_at);
    if (used) bits.push(`最近 ${used}`);
    return bits.join(" · ");
  }

  function accountRow(account) {
    const editing = ui.editingAccountId === account.id;
    const active = Boolean(account.active);
    const name = account.name
      ? `<span class="account-name" title="备注：${esc(account.name)}">${esc(account.name)}</span>`
      : "";
    const group = account.group
      ? `<span class="account-group-tag" title="分组：${esc(account.group)}">${esc(account.group)}</span>`
      : "";
    const actions = [
      active ? "" : `<button class="btn btn-soft btn-sm account-switch-btn" type="button" data-action="activate-account" data-id="${esc(account.id)}">切换</button>`,
      `<button class="account-icon-btn" type="button" data-action="edit-account" data-id="${esc(account.id)}" title="编辑备注与分组" aria-label="编辑 @${esc(account.handle)} 的备注与分组">${ICONS.edit}</button>`,
      `<button class="account-icon-btn danger" type="button" data-action="delete-account" data-id="${esc(account.id)}" title="删除账号" aria-label="删除账号 @${esc(account.handle)}">${ICONS.trash}</button>`,
    ].join("");
    const editRow = editing ? `
      <div class="account-edit-row">
        <input type="text" maxlength="${state.limits.max_account_name || 24}" data-account-edit-input value="${esc(ui.editingAccountName)}" placeholder="备注名（可选）" aria-label="账号备注">
        <input type="text" maxlength="${state.limits.max_account_group || 20}" data-account-edit-group-input value="${esc(ui.editingAccountGroup)}" placeholder="分组（可选）" aria-label="账号分组">
        <button class="btn btn-primary btn-sm" type="button" data-action="save-account-edit" data-id="${esc(account.id)}">保存</button>
        <button class="btn btn-ghost btn-sm" type="button" data-action="cancel-account-edit">取消</button>
      </div>` : "";
    return `
      <div class="account-row-wrap${active ? " active" : ""}${editing ? " editing" : ""}" data-account-id="${esc(account.id)}">
        <div class="account-row">
          <span class="account-avatar" aria-hidden="true">@</span>
          <div class="account-main">
            <div class="account-line">
              <strong class="account-handle" title="@${esc(account.handle)}">@${esc(account.handle)}</strong>
              ${active ? '<span class="account-current">当前</span>' : ""}
              ${name}
              ${group}
            </div>
            <span class="account-meta">${esc(accountMeta(account))}</span>
          </div>
          <div class="account-actions">${actions}</div>
        </div>
        ${editRow}
      </div>`;
  }

  function updateAccountFormState() {
    if (!state) return;
    const max = state.limits.max_accounts || 20;
    const atLimit = state.accounts.length >= max;
    const disabled = atLimit || ui.savingAccount;
    const handleInput = $("#accountHandleInput");
    const nameInput = $("#accountNameInput");
    const groupInput = $("#accountGroupInput");
    const button = $("#accountAddBtn");
    if (!handleInput || !nameInput || !button) return;
    handleInput.disabled = disabled;
    nameInput.disabled = disabled;
    if (groupInput) groupInput.disabled = disabled;
    button.disabled = disabled;
    button.classList.toggle("loading", ui.savingAccount);
    button.textContent = ui.savingAccount ? "添加中…" : (atLimit ? "已达上限" : "＋ 添加");
    handleInput.placeholder = atLimit ? "已达账号上限" : "TikTok 账号名";
  }

  function renderAccounts(force = false) {
    if (!state) return;
    const list = $("#accountList");
    if (!list) return;
    const signature = JSON.stringify([
      state.accounts.map((account) => [
        account.id, account.handle, account.name, account.group, account.active,
        account.source_count, account.importing_count, account.last_used_at,
      ]),
      ui.editingAccountId,
      ui.editingAccountGroup,
    ]);
    if (force || signature !== accountsSignature) {
      accountsSignature = signature;
      list.innerHTML = state.accounts.length
        ? state.accounts.map(accountRow).join("")
        : '<div class="account-empty"><strong>还没有账号</strong>在下方添加即可开始。</div>';
    }
    const max = state.limits.max_accounts || 20;
    const count = $("#accountCount");
    if (count) count.textContent = `${state.accounts.length} / ${max}`;
    updateAccountFormState();
  }

  function accountSwitcherRow(account) {
    const active = Boolean(account.active);
    const switching = ui.switchingAccountId === account.id;
    const remark = account.name
      ? `<span class="switcher-remark" title="${esc(account.name)}">${esc(account.name)}</span>`
      : "";
    const meta = account.importing_count
      ? `下载中 ${account.importing_count}`
      : (active ? "当前" : "点击切换");
    return `
      <button type="button" class="switcher-row${active ? " active" : ""}${switching ? " switching" : ""}"
        role="menuitemradio" aria-checked="${active ? "true" : "false"}"
        data-action="switch-account" data-id="${esc(account.id)}"${switching ? " disabled" : ""}>
        <span class="switcher-avatar" aria-hidden="true">@</span>
        <span class="switcher-main">
          <span class="switcher-name-line">
            <strong class="switcher-handle">@${esc(account.handle)}</strong>${remark}
          </span>
          <span class="switcher-meta">${esc(meta)}</span>
        </span>
        <span class="switcher-stats"><b>${Number(account.source_count || 0)}</b> 素材<br><b>${Number(account.variant_count || 0)}</b> 成片</span>
        <span class="switcher-check" aria-hidden="true">${active ? ICONS.check : ""}</span>
      </button>`;
  }

  function positionAccountSwitcher() {
    const menu = $("#accountSwitcher");
    const trigger = ui.accountSwitcherTrigger || $("#accountBtn");
    if (!menu || !trigger) return;
    const rect = trigger.getBoundingClientRect();
    // `position: fixed` is measured against the layout viewport, which excludes
    // a classic vertical scrollbar. Using innerWidth here made the panel sit
    // one scrollbar-width to the left of the viewport's safe gutter.
    const viewportWidth = document.documentElement.clientWidth || window.innerWidth;
    const viewportHeight = document.documentElement.clientHeight || window.innerHeight;
    const gutter = viewportWidth <= 560 ? 12 : 16;
    const desiredWidth = Math.min(360, viewportWidth - gutter * 2);
    const inSidebar = Boolean(trigger.closest?.(".sidebar"));
    const sidebarDock = inSidebar && !window.matchMedia("(max-width: 820px)").matches;
    if (sidebarDock) {
      // The account trigger lives at the bottom of the sidebar. Float the panel
      // directly above it, left-aligned to the dock. The panel may extend over
      // the content column, just like a menu opened above a bottom toolbar.
      const gap = 10;
      const availableAbove = Math.max(160, rect.top - gap - gutter);
      const left = Math.min(rect.left, viewportWidth - desiredWidth - gutter);
      menu.style.left = `${Math.round(Math.max(gutter, left))}px`;
      menu.style.right = "auto";
      menu.style.top = "auto";
      menu.style.bottom = `${Math.round(viewportHeight - rect.top + gap)}px`;
      menu.style.width = `${Math.round(desiredWidth)}px`;
      menu.style.maxHeight = `${Math.round(availableAbove)}px`;
      menu.dataset.placement = "above-account";
      return;
    }
    // On mobile the sidebar is a top navigation row: drop the panel below the
    // trigger and lock its right edge to the safe gutter. Other in-page
    // triggers stay right-aligned to their own position.
    const anchoredToRail = inSidebar;
    let right = anchoredToRail ? gutter : Math.max(gutter, viewportWidth - rect.right);
    let width = desiredWidth;
    if (!anchoredToRail) {
      const availableWidth = viewportWidth - right - gutter;
      if (availableWidth < width) {
        if (availableWidth >= Math.min(280, viewportWidth - gutter * 2)) {
          // Keep the right edge locked to the trigger and shave the panel width
          // instead of letting it spill over the right gutter.
          width = availableWidth;
        } else {
          // A trigger near the left edge cannot anchor a full panel; clamp the
          // panel to the right gutter so it stays fully on screen.
          width = desiredWidth;
          right = Math.max(gutter, viewportWidth - width - gutter);
        }
      }
    }
    const top = Math.max(12, rect.bottom + 8);
    menu.style.left = "auto";
    menu.style.right = `${Math.round(right)}px`;
    menu.style.top = `${Math.round(top)}px`;
    menu.style.bottom = "auto";
    menu.style.width = `${Math.round(width)}px`;
    menu.style.maxHeight = `${Math.max(240, viewportHeight - top - 12)}px`;
    menu.dataset.placement = "below-trigger";
  }

  function switcherAccountSearchBlob(account) {
    return `@${account.handle || ""} ${account.name || ""} ${account.group || ""}`
      .toLocaleLowerCase("zh-CN");
  }

  function filteredSwitcherAccounts() {
    const tokens = String(ui.accountSwitcherQuery || "")
      .trim()
      .toLocaleLowerCase("zh-CN")
      .split(/\s+/)
      .filter(Boolean);
    return (state?.accounts || []).filter((account) => {
      if (!tokens.length) return true;
      const blob = switcherAccountSearchBlob(account);
      return tokens.every((token) => blob.includes(token));
    });
  }

  function compareSwitcherAccounts(left, right) {
    const byName = () => String(left.handle || "").localeCompare(
      String(right.handle || ""),
      "zh-CN",
      { numeric: true, sensitivity: "base" }
    );
    const leftTime = Date.parse(left.last_used_at || left.created_at || "") || 0;
    const rightTime = Date.parse(right.last_used_at || right.created_at || "") || 0;
    return rightTime - leftTime
      || Number(Boolean(right.active)) - Number(Boolean(left.active))
      || byName();
  }

  function switcherGroupsMarkup(accounts) {
    if (ui.accountSwitcherGroup === "flat" || !accounts.some((account) => String(account.group || "").trim())) {
      return accounts.slice().sort(compareSwitcherAccounts).map(accountSwitcherRow).join("");
    }
    const sections = new Map();
    for (const account of accounts) {
      const rawGroup = String(account.group || "").trim();
      const key = rawGroup ? rawGroup.toLocaleLowerCase("zh-CN") : "__ungrouped__";
      if (!sections.has(key)) {
        sections.set(key, {
          key,
          label: rawGroup || "未分组",
          ungrouped: !rawGroup,
          active: false,
          accounts: [],
        });
      }
      const section = sections.get(key);
      section.accounts.push(account);
      if (account.active) section.active = true;
    }
    return Array.from(sections.values())
      .sort((left, right) => {
        if (left.active !== right.active) return left.active ? -1 : 1;
        if (left.ungrouped !== right.ungrouped) return left.ungrouped ? 1 : -1;
        return left.label.localeCompare(right.label, "zh-CN", { numeric: true, sensitivity: "base" });
      })
      .map((section, index) => `
        <div class="switcher-group" role="group" aria-labelledby="switcherGroupLabel${index}">
          <div class="switcher-group-head" id="switcherGroupLabel${index}">
            <span class="switcher-group-name">${esc(section.label)}</span>
            <span class="switcher-group-count">${section.accounts.length}</span>
          </div>
          <div class="switcher-group-rows">${section.accounts.slice().sort(compareSwitcherAccounts).map(accountSwitcherRow).join("")}</div>
        </div>`)
      .join("");
  }

  function renderAccountSwitcher() {
    if (!state) return;
    const list = $("#accountSwitcherList");
    if (!list) return;
    const allAccounts = state.accounts || [];
    const filteredAccounts = filteredSwitcherAccounts();
    const hasQuery = Boolean(String(ui.accountSwitcherQuery || "").trim());
    const focusedRow = document.activeElement?.closest?.(".switcher-row");
    const focusedId = focusedRow?.dataset.id || "";
    const count = $("#switcherAccountCount");
    if (count) {
      count.textContent = hasQuery
        ? `${filteredAccounts.length} / ${allAccounts.length} 个账号`
        : `${allAccounts.length} 个账号`;
    }
    const search = $("#switcherSearchInput");
    if (search && search.value !== ui.accountSwitcherQuery) search.value = ui.accountSwitcherQuery;
    const clear = $("#switcherSearchClear");
    if (clear) clear.hidden = !ui.accountSwitcherQuery;
    const groupMode = $("#switcherGroupMode");
    if (groupMode) syncCategorySelectTrigger(groupMode, ui.accountSwitcherGroup);
    if (!allAccounts.length) {
      list.innerHTML = '<div class="switcher-empty">还没有账号。<br>点击下方「管理账号」添加。</div>';
    } else if (!filteredAccounts.length) {
      list.innerHTML = `
        <div class="switcher-empty switcher-empty-search">
          <strong>没有匹配的账号</strong>
          <span>换个关键词，或清空搜索。</span>
          <button class="switcher-empty-action" type="button" data-action="clear-switcher-search">清空搜索</button>
        </div>`;
    } else {
      list.innerHTML = switcherGroupsMarkup(filteredAccounts);
    }
    if (focusedId && ui.accountSwitcherOpen) {
      const nextFocus = $$(".switcher-row", list).find((row) => row.dataset.id === focusedId);
      if (nextFocus) nextFocus.focus({ preventScroll: true });
    }
    if (ui.accountSwitcherOpen) positionAccountSwitcher();
  }

  function clearSwitcherSearch() {
    ui.accountSwitcherQuery = "";
    const search = $("#switcherSearchInput");
    if (search) {
      search.value = "";
      search.focus({ preventScroll: true });
    }
    renderAccountSwitcher();
  }

  function closeAccountSwitcher() {
    if (activeCategorySelect?.trigger?.closest?.("#accountSwitcher")) closeCategorySelect();
    const menu = $("#accountSwitcher");
    if (menu) menu.hidden = true;
    ui.accountSwitcherOpen = false;
    ui.accountSwitcherTrigger = null;
    ui.accountSwitcherQuery = "";
    const search = $("#switcherSearchInput");
    if (search) search.value = "";
    const clear = $("#switcherSearchClear");
    if (clear) clear.hidden = true;
    const accountButton = $("#accountBtn");
    if (accountButton) accountButton.setAttribute("aria-expanded", "false");
    const importToggle = $('#importAccountTag [data-action="toggle-account-switcher"]');
    if (importToggle) importToggle.setAttribute("aria-expanded", "false");
  }

  function openAccountSwitcher(trigger) {
    if (!state) return;
    if (activeCategorySelect) closeCategorySelect();
    const menu = $("#accountSwitcher");
    if (!menu) return;
    const opener = trigger || $("#accountBtn");
    ui.accountSwitcherTrigger = opener;
    ui.accountSwitcherOpen = true;
    renderAccountSwitcher();
    menu.hidden = false;
    positionAccountSwitcher();
    const accountButton = $("#accountBtn");
    if (accountButton) accountButton.setAttribute("aria-expanded", "true");
    if (opener !== accountButton) opener.setAttribute("aria-expanded", "true");
    const search = $("#switcherSearchInput");
    if (search) {
      search.focus({ preventScroll: true });
      search.select();
    } else {
      const focusTarget = menu.querySelector(".switcher-row.active") || menu.querySelector(".switcher-row");
      if (focusTarget) focusTarget.focus({ preventScroll: true });
    }
  }

  function toggleAccountSwitcher(trigger) {
    if (ui.accountSwitcherOpen) closeAccountSwitcher();
    else openAccountSwitcher(trigger);
  }

  function renderPresets() {
    const grid = $("#presetGrid");
    const signature = JSON.stringify(state.presets.map((p) => [p.key, p.name, p.description]));
    if (grid.dataset.signature !== signature) {
      grid.innerHTML = state.presets.map((preset) => `
        <button type="button" class="preset-card" data-action="select-preset" data-preset="${esc(preset.key)}" style="--accent:${esc(preset.accent)}" role="radio" aria-checked="false">
          <span class="preset-top">
            <span class="preset-icon">${PRESET_ICONS[preset.key] || PRESET_ICONS.fast}</span>
            <span class="preset-radio" aria-hidden="true"></span>
          </span>
          <span class="preset-name">${esc(preset.name)}</span>
          <span class="preset-desc">${esc(preset.description)}</span>
        </button>`).join("");
      grid.dataset.signature = signature;
    }
  }

  function renderTargetChips() {
    const wrap = $("#targetChips");
    const signature = JSON.stringify(state.limits.target_choices);
    if (wrap.dataset.signature !== signature) {
      wrap.innerHTML = state.limits.target_choices.map((choice) => `
        <button type="button" class="chip" data-action="set-target" data-target="${choice}" role="radio" aria-checked="false">${choice}s</button>`).join("");
      wrap.dataset.signature = signature;
    }
  }

  function syncStaticControls() {
    $$("#presetGrid .preset-card").forEach((card) => {
      const selected = card.dataset.preset === ui.preset;
      card.classList.toggle("selected", selected);
      card.setAttribute("aria-checked", selected ? "true" : "false");
    });
    $$("#targetChips .chip").forEach((chip) => {
      const selected = Number(chip.dataset.target) === Number(ui.target);
      chip.classList.toggle("selected", selected);
      chip.setAttribute("aria-checked", selected ? "true" : "false");
    });
    $("#countValue").textContent = String(ui.count);
    syncAudioModeControl();
  }

  function audioModeOptions() {
    return $$("#audioModeMenu [role='option']");
  }

  function closeAudioModeMenu({ focusTrigger = false } = {}) {
    const trigger = $("#audioModeBtn");
    const menu = $("#audioModeMenu");
    if (menu) menu.hidden = true;
    if (trigger) {
      trigger.classList.remove("open");
      trigger.setAttribute("aria-expanded", "false");
    }
    $("#styleSection")?.classList.remove("menu-open");
    ui.audioModeOpen = false;
    if (focusTrigger) trigger?.focus();
  }

  function openAudioModeMenu({ focusLast = false } = {}) {
    const trigger = $("#audioModeBtn");
    const menu = $("#audioModeMenu");
    if (!trigger || !menu) return;
    if (activeCategorySelect) closeCategorySelect();
    ui.audioModeOpen = true;
    menu.hidden = false;
    trigger.classList.add("open");
    trigger.setAttribute("aria-expanded", "true");
    $("#styleSection")?.classList.add("menu-open");
    const options = audioModeOptions().filter((option) => !option.disabled);
    const selected = options.find((option) => option.dataset.value === ui.audioMode);
    const target = focusLast ? options[options.length - 1] : (selected || options[0]);
    target?.focus({ preventScroll: true });
  }

  function focusAudioModeOption(step) {
    const options = audioModeOptions().filter((option) => !option.disabled);
    if (!options.length) return;
    let index = options.indexOf(document.activeElement);
    if (index < 0) index = options.findIndex((option) => option.dataset.value === ui.audioMode);
    index = (index + step + options.length) % options.length;
    options[index].focus({ preventScroll: true });
  }

  function syncAudioModeControl() {
    const trigger = $("#audioModeBtn");
    const label = $("#audioModeLabel");
    if (!trigger || !label) return;
    const count = state?.audio_stats?.count || 0;
    for (const option of audioModeOptions()) {
      const value = option.dataset.value;
      const selected = value === ui.audioMode;
      option.disabled = (value === "library" || value === "mix") && count === 0;
      option.classList.toggle("selected", selected);
      option.setAttribute("aria-selected", selected ? "true" : "false");
    }
    label.textContent = AUDIO_MODE_LABELS[ui.audioMode] || AUDIO_MODE_LABELS.original;
    trigger.setAttribute("aria-label", `成片音源：${label.textContent}`);
  }

  function sourcePlaceholder(source) {
    const strong = source.kind === "url" ? "TT" : (source.kind === "local" ? "LOCAL" : "DEMO");
    const label = source.kind === "url" ? "TikTok" : (source.kind === "local" ? "LOCAL" : "DEMO");
    return `<div class="thumb-placeholder kind-${esc(source.kind)}"><strong>${strong}</strong><span>${label}</span></div>`;
  }

  // ---------- custom selects ----------
  // Category pickers and account-switcher controls share one themed, accessible
  // listbox rendered in a body-level layer. Nothing relies on a native select popup.
  let activeCategorySelect = null;

  function categoryChoiceLabel(kind, value) {
    if (kind === "account-group") return ACCOUNT_GROUP_LABELS[value] || ACCOUNT_GROUP_LABELS.grouped;
    const key = value || "";
    if (!key) return kind === "source" ? "未分类" : (kind === "discovery" ? "不分类" : "选择分类…");
    if (kind === "batch" && key === "__uncategorized__") return "未分类";
    return findCategory(key)?.name || (kind === "source" ? "未分类" : (kind === "discovery" ? "不分类" : "选择分类…"));
  }

  function categoryChoices(kind) {
    if (kind === "account-group") {
      return Object.entries(ACCOUNT_GROUP_LABELS).map(([value, label]) => ({ value, label }));
    }
    const categories = (state?.categories || []).map((category) => ({
      value: category.id,
      label: category.name,
      color: category.color || "#7d8c80",
    }));
    if (kind === "batch") {
      return [
        { value: "", label: "选择分类…", color: "#7d8c80" },
        ...categories,
        { value: "__uncategorized__", label: "未分类", color: "#7d8c80" },
      ];
    }
    return [
      { value: "", label: kind === "source" ? "未分类" : "不分类", color: "#7d8c80" },
      ...categories,
    ];
  }

  function categorySelectTriggerHtml(kind, value, { id = "", sourceId = "", ariaLabel = "", disabled = false } = {}) {
    const current = value || "";
    const label = categoryChoiceLabel(kind, current);
    const placeholder = kind === "batch" && !current;
    const attributes = [
      `class="mc-select-trigger category-select-trigger${placeholder ? " is-placeholder" : ""}"`,
      `type="button"`,
      `role="combobox"`,
      `aria-haspopup="listbox"`,
      `aria-expanded="false"`,
      `aria-controls="categorySelectMenu"`,
      `aria-label="${esc(ariaLabel || (kind === "source"
        ? "款式分类"
        : (kind === "discovery" ? "分类" : (kind === "batch" ? "目标分类" : "选项"))))}"`,
      `data-category-select="${esc(kind)}"`,
      `data-value="${esc(current)}"`,
    ];
    if (disabled) attributes.push("disabled");
    if (id) attributes.push(`id="${esc(id)}"`);
    if (sourceId) attributes.push(`data-source-category="${esc(sourceId)}"`);
    return `<button ${attributes.join(" ")}><span class="mc-select-text">${esc(label)}</span><svg class="mc-select-chevron" viewBox="0 0 24 24" aria-hidden="true"><path d="m7 10 5 5 5-5"/></svg></button>`;
  }

  function syncCategorySelectTrigger(trigger, value) {
    if (!trigger) return;
    const kind = trigger.dataset.categorySelect || "source";
    const current = value || "";
    trigger.dataset.value = current;
    const label = trigger.querySelector(".mc-select-text");
    if (label) label.textContent = categoryChoiceLabel(kind, current);
    trigger.classList.toggle("is-placeholder", kind === "batch" && !current);
  }

  function closeCategorySelect({ focusTrigger = false } = {}) {
    const menu = $("#categorySelectMenu");
    if (menu) {
      menu.hidden = true;
      menu.innerHTML = "";
      menu.removeAttribute("style");
    }
    const active = activeCategorySelect;
    activeCategorySelect = null;
    if (active?.trigger) {
      active.trigger.classList.remove("open");
      active.trigger.setAttribute("aria-expanded", "false");
    }
    if (focusTrigger && active?.trigger?.isConnected) active.trigger.focus({ preventScroll: true });
  }

  function positionCategorySelectMenu() {
    if (!activeCategorySelect) return;
    const { trigger } = activeCategorySelect;
    const menu = $("#categorySelectMenu");
    if (!menu || !trigger?.isConnected) {
      closeCategorySelect();
      return;
    }
    const rect = trigger.getBoundingClientRect();
    const gap = 6;
    const viewportWidth = document.documentElement.clientWidth || window.innerWidth;
    const viewportHeight = document.documentElement.clientHeight || window.innerHeight;
    menu.style.minWidth = `${Math.max(176, Math.round(rect.width))}px`;
    menu.style.maxWidth = `${Math.min(320, viewportWidth - 16)}px`;
    const menuWidth = menu.offsetWidth;
    const menuHeight = menu.offsetHeight;
    const width = Math.min(menuWidth, viewportWidth - 16);
    let left = rect.left;
    if (left + width > viewportWidth - 8) left = viewportWidth - width - 8;
    left = Math.max(8, left);
    let top = rect.bottom + gap;
    if (top + menuHeight > viewportHeight - 8) {
      const above = rect.top - gap - menuHeight;
      top = above >= 8 ? above : Math.max(8, viewportHeight - menuHeight - 8);
    }
    menu.style.left = `${Math.round(left)}px`;
    menu.style.top = `${Math.round(top)}px`;
  }

  function openCategorySelectMenu(trigger, { focusLast = false } = {}) {
    if (!trigger || trigger.disabled) return;
    const menu = $("#categorySelectMenu");
    if (!menu) return;
    if (activeCategorySelect) closeCategorySelect();
    if (ui.audioModeOpen) closeAudioModeMenu();
    const kind = trigger.dataset.categorySelect || "";
    const isAccountSelect = kind === "account-group";
    if (ui.accountSwitcherOpen && !isAccountSelect) closeAccountSwitcher();
    const value = trigger.dataset.value || "";
    const choices = categoryChoices(kind);
    if (!choices.length) return;
    menu.setAttribute(
      "aria-label",
      kind === "source"
        ? "款式分类选项"
        : (kind === "discovery"
          ? "保存时使用的款式分类选项"
          : (kind === "account-group"
            ? "账号分组方式选项"
            : "批量修改目标分类选项"))
    );
    menu.innerHTML = choices.map((choice) => {
      const selected = choice.value === value;
      const style = choice.color ? ` style="--cat:${esc(choice.color)}"` : "";
      const dot = choice.color ? '<i class="mc-select-option-dot" aria-hidden="true"></i>' : "";
      return `<button class="mc-select-option${selected ? " selected" : ""}" type="button" role="option"
        aria-selected="${selected ? "true" : "false"}" data-value="${esc(choice.value)}"${style}>
        ${dot}<span class="mc-select-option-label">${esc(choice.label)}</span>
      </button>`;
    }).join("");
    activeCategorySelect = { trigger, kind };
    trigger.classList.add("open");
    trigger.setAttribute("aria-expanded", "true");
    menu.hidden = false;
    menu.style.left = "0px";
    menu.style.top = "0px";
    menu.style.visibility = "hidden";
    positionCategorySelectMenu();
    menu.style.visibility = "";
    const options = $$('[role="option"]', menu);
    const selected = options.find((option) => option.dataset.value === value) || options[0];
    const target = focusLast ? options[options.length - 1] : selected;
    target?.focus({ preventScroll: true });
    if (target) {
      const optionTop = target.offsetTop;
      const optionBottom = optionTop + target.offsetHeight;
      if (optionTop < menu.scrollTop) menu.scrollTop = optionTop;
      else if (optionBottom > menu.scrollTop + menu.clientHeight) menu.scrollTop = optionBottom - menu.clientHeight;
    }
  }

  function moveCategorySelectFocus(step) {
    if (!activeCategorySelect) return;
    const options = $$('#categorySelectMenu [role="option"]').filter((option) => !option.disabled);
    if (!options.length) return;
    let index = options.indexOf(document.activeElement);
    if (index < 0) index = options.findIndex((option) => option.dataset.value === (activeCategorySelect.trigger.dataset.value || ""));
    index = (index + step + options.length) % options.length;
    options[index].focus({ preventScroll: true });
  }

  async function selectCategoryOption(option) {
    if (!activeCategorySelect || !option) return;
    const { trigger, kind } = activeCategorySelect;
    const value = option.dataset.value || "";
    const current = trigger.dataset.value || "";
    if (kind === "account-group") {
      const next = value === "flat" ? "flat" : "grouped";
      closeCategorySelect({ focusTrigger: true });
      if (next !== ui.accountSwitcherGroup) {
        ui.accountSwitcherGroup = next;
        writePref("accountSwitcherGroup", next);
        renderAccountSwitcher();
      }
      return;
    }
    if (kind === "discovery") {
      ui.discoveryCategoryId = value;
      syncCategorySelectTrigger(trigger, value);
      closeCategorySelect({ focusTrigger: true });
      return;
    }
    if (kind === "batch") {
      ui.libraryBatchCategoryId = value;
      syncCategorySelectTrigger(trigger, value);
      syncLibraryBatchApplyState();
      closeCategorySelect({ focusTrigger: true });
      return;
    }
    if (kind === "source") {
      const sourceId = trigger.dataset.sourceCategory || "";
      closeCategorySelect();
      if (value !== current) {
        await changeSourceCategory(sourceId, value);
        const nextTrigger = $$("#sourceGridLibrary [data-source-category]")
          .find((node) => node.dataset.sourceCategory === sourceId);
        if (nextTrigger && !nextTrigger.disabled) nextTrigger.focus({ preventScroll: true });
      }
      return;
    }
    closeCategorySelect();
  }

  function sourceCard(source, editable = false) {
    const selecting = editable && ui.librarySelecting;
    const selected = selecting && ui.librarySelected.has(source.id);
    const importing = source.status === "importing";
    const failed = source.status === "failed";
    const playable = source.status === "ready" && Boolean(source.video_url);
    const showPlay = playable && !selecting;
    const job = source.job;
    const progress = Math.max(0, Math.min(100, Math.round((job?.progress || 0) * 100)));
    const stage = job?.stage || (importing ? "解析中" : "");
    const thumb = source.thumb_url && source.status === "ready"
      ? `<img src="${esc(source.thumb_url)}" alt="${esc(source.title)}" loading="lazy" decoding="async"${showPlay ? ` data-action="play-source" data-id="${esc(source.id)}"` : ""}>`
      : sourcePlaceholder(source);
    let metaLeft = "待导入";
    if (source.status === "ready") {
      metaLeft = source.kind === "url" ? "无水印源" : "";
    } else if (importing) {
      metaLeft = "导入中";
    } else if (failed) {
      metaLeft = "导入失败";
    }
    const metaRight = source.uploader ? `@${source.uploader}` : (source.kind === "demo" ? "" : "本机");
    const importingOverlay = importing ? `
      <div class="thumb-overlay">
        <div class="spinner" aria-hidden="true"></div>
        <span>${esc(stage)}</span>
        <div class="mini-progress"><i style="width:${progress}%"></i></div>
        <small>${progress}%</small>
      </div>` : "";
    const failedOverlay = failed ? `
      <div class="thumb-overlay failed">
        <span class="warn-mark">!</span>
        <span>导入失败</span>
      </div>` : "";
    const errorBlock = failed ? `
      <div class="source-error" title="${esc(source.error || "导入失败")}">${esc(source.error || "导入失败")}</div>
      ${source.kind === "url" ? `<button class="btn btn-soft btn-sm source-retry" type="button" data-action="retry-source" data-id="${esc(source.id)}">${ICONS.retry} 重试</button>` : ""}` : "";
    const badgeText = source.kind === "demo" ? "" : (KIND_LABELS[source.kind] || "素材");
    const categoryName = source.category_name || "未分类";
    const categoryColor = source.category_color || "#7d8c80";
    const categoryControl = editable && !selecting
      ? `<div class="source-category-edit" style="--cat:${esc(categoryColor)}">
          ${categorySelectTriggerHtml("source", source.category_id || "", {
            sourceId: source.id,
            ariaLabel: `设置「${source.title}」的款式分类`,
            disabled: ui.libraryCategoryBusy,
          })}
        </div>`
      : (source.category_id ? `<span class="source-category-tag" style="--cat:${esc(categoryColor)}" title="款式分类"><i></i>${esc(categoryName)}</span>` : "");
    const selectToggle = selecting
      ? `<button class="source-select-toggle" type="button" role="checkbox" aria-checked="${selected ? "true" : "false"}"
          data-action="toggle-library-select" data-id="${esc(source.id)}"
          title="${selected ? "取消选择" : "选择这张卡片"}" aria-label="${selected ? "取消选择" : "选择"}素材「${esc(source.title)}」">${ICONS.check}</button>`
      : "";
    const playButton = showPlay
      ? `<button class="source-play" type="button" data-action="play-source" data-id="${esc(source.id)}" title="播放素材" aria-label="播放素材「${esc(source.title)}」" aria-haspopup="dialog" aria-controls="sourcePreviewDialog">${ICONS.play}</button>`
      : "";
    return `
      <article class="source-card status-${esc(source.status)}${playable ? " playable" : ""}${selecting ? " selectable" : ""}${selected ? " selected" : ""}" data-source-id="${esc(source.id)}"${selecting ? ` aria-selected="${selected ? "true" : "false"}"` : ""}>
        <div class="source-thumb">
          ${selectToggle}
          ${thumb}
          ${badgeText ? `<span class="source-badge kind-${esc(source.kind)}"><i></i>${badgeText}</span>` : ""}
          ${source.status === "ready" ? `<span class="duration-badge">${formatClock(source.duration)}</span>` : ""}
          ${playButton}
          <div class="source-actions">
            <button class="card-icon-btn" type="button" data-action="delete-source" data-id="${esc(source.id)}" title="删除素材" aria-label="删除素材">${ICONS.trash}</button>
          </div>
          ${importingOverlay}
          ${failedOverlay}
        </div>
        <div class="source-info">
          <div class="source-title" title="${esc(source.title)}">${esc(source.title)}</div>
          <div class="source-meta"><span>${esc(metaLeft)}</span><span class="uploader" title="${esc(metaRight)}">${esc(metaRight)}</span></div>
          ${categoryControl}
          ${errorBlock}
        </div>
      </article>`;
  }

  function emptySourceHtml() {
    const demoButton = state.stats.demo_available
      ? '<button class="btn btn-primary btn-sm" type="button" data-action="load-demo">载入示例</button>'
      : "";
    return `
      <div class="empty-state">
        <div class="empty-art empty-art-add"><i></i><i></i><i></i><b><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></b></div>
        <h3>还没有素材</h3>
        <p>粘贴链接、导入原片或载入示例。</p>
        <div class="empty-actions">
          ${demoButton}
          <button class="btn btn-ghost btn-sm" type="button" data-action="focus-url">粘贴链接</button>
        </div>
      </div>`;
  }

  function libraryVisibleSources() {
    const filter = ui.libraryCategoryFilter || "all";
    if (filter === "all") return state.sources;
    if (filter === "uncategorized") return state.sources.filter((source) => !source.category_id);
    return state.sources.filter((source) => source.category_id === filter);
  }

  function syncStudioSourceFold() {
    const count = state.sources.length;
    if (!ui.studioSourcesInitialized) {
      ui.studioSourcesInitialized = true;
      ui.studioSourcesSeen = count;
      ui.studioSourcesExpanded = count <= STUDIO_SOURCE_FOLD_THRESHOLD;
    } else if (count > ui.studioSourcesSeen) {
      ui.studioSourcesExpanded = true;
    }
    ui.studioSourcesSeen = count;
    const head = $("#studioSourceFoldHead");
    const body = $("#studioSourceList");
    const button = $("#studioSourceFoldBtn");
    if (!head || !body || !button) return;
    if (!count) {
      head.hidden = true;
      body.hidden = false;
      ui.studioSourcesExpanded = false;
      return;
    }
    head.hidden = false;
    body.hidden = !ui.studioSourcesExpanded;
    button.setAttribute("aria-expanded", ui.studioSourcesExpanded ? "true" : "false");
    button.setAttribute("aria-label", ui.studioSourcesExpanded ? "收起素材列表" : "展开素材列表");
    button.title = ui.studioSourcesExpanded ? "收起素材列表" : "展开素材列表";
    const label = $("#studioSourceFoldLabel");
    const countNode = $("#studioSourceFoldCount");
    if (label) label.textContent = ui.studioSourcesExpanded ? "收起" : "展开";
    if (countNode) countNode.textContent = String(count);
  }

  function toggleStudioSources() {
    if (!state?.sources?.length) return;
    ui.studioSourcesExpanded = !ui.studioSourcesExpanded;
    syncStudioSourceFold();
  }

  function renderSources() {
    if (activeCategorySelect) closeCategorySelect();
    $("#sourceGridStudio").innerHTML = state.sources.map((source) => sourceCard(source, false)).join("");
    const librarySources = libraryVisibleSources();
    $("#sourceGridLibrary").innerHTML = librarySources.map((source) => sourceCard(source, true)).join("");
    $("#sourceEmptyStudio").innerHTML = state.sources.length ? "" : emptySourceHtml();
    if (!state.sources.length) {
      $("#sourceEmptyLibrary").innerHTML = emptySourceHtml();
    } else if (!librarySources.length) {
      $("#sourceEmptyLibrary").innerHTML = `
        <div class="empty-state empty-state-compact">
          <h3>该分类暂无素材</h3>
          <p>切换分类或给素材分类。</p>
          <div class="empty-actions"><button class="btn btn-ghost btn-sm" type="button" data-action="filter-library" data-category="all">查看全部</button></div>
        </div>`;
    } else {
      $("#sourceEmptyLibrary").innerHTML = "";
    }
    syncStudioSourceFold();
    renderLibraryBatchBar();
  }

  function discoveryCard(entry, index) {
    const videoId = String(entry.video_id || "");
    const saved = entry.library_status === "ready" || entry.library_status === "importing";
    const failed = entry.library_status === "failed";
    const selected = ui.discoverySelected.has(videoId);
    const duration = Number(entry.duration || 0);
    const meta = [
      duration > 0 ? formatClock(duration) : "",
      entry.uploader ? `@${entry.uploader}` : "",
      entry.category_name || "",
    ].filter(Boolean).join(" · ");
    let status = "";
    if (entry.library_status === "ready") status = '<span class="discovery-status ready">已入库</span>';
    else if (entry.library_status === "importing") status = '<span class="discovery-status importing"><i class="mini-spinner"></i>下载中</span>';
    else if (failed) status = '<span class="discovery-status failed">失败 · 可重试</span>';
    return `
      <button type="button" class="discovery-card tone-${index % 5}${selected ? " selected" : ""}${saved ? " in-library" : ""}${failed ? " retryable" : ""}"
        data-action="toggle-discovery" data-video-id="${esc(videoId)}" aria-pressed="${selected ? "true" : "false"}"
        ${saved ? "disabled" : ""} title="${saved ? "这条视频已在素材库中" : (failed ? "点击勾选后重新保存可重试" : "点击勾选这条视频")}">
        <span class="discovery-index">#${String(index + 1).padStart(2, "0")}</span>
        <span class="discovery-art" aria-hidden="true"><i>▶</i><b>${esc(videoId.slice(-4))}</b></span>
        <span class="discovery-body">
          <strong class="discovery-id">${esc(videoId)}</strong>
          <span class="discovery-title">${esc(entry.title || "保存后读取标题")}</span>
          <span class="discovery-meta">${esc(meta || "待保存")}</span>
        </span>
        <span class="discovery-check" aria-hidden="true"><i></i></span>
        ${status}
      </button>`;
  }

  function renderDiscovery() {
    if (activeCategorySelect) closeCategorySelect();
    const panel = $("#discoveryPanel");
    if (!panel) return;
    const discovery = state.discovery;
    if (!discovery) {
      panel.hidden = true;
      panel.innerHTML = "";
      return;
    }
    panel.hidden = false;
    const entries = discovery.entries || [];
    const selectable = entries.filter((entry) => entry.library_status !== "ready" && entry.library_status !== "importing");
    const selectedCount = ui.discoverySelected.size;
    const allSelected = selectable.length > 0 && selectable.every((entry) => ui.discoverySelected.has(entry.video_id));
    const inLibrary = entries.filter((entry) => entry.library_status === "ready" || entry.library_status === "importing").length;
    const kindText = discovery.input_kind === "profile" ? "主页" : "链接 / ID";
    const saveLabel = ui.discoverySaving
      ? "正在保存…"
      : (selectedCount ? `保存 ${selectedCount} 条` : "保存所选");
    panel.innerHTML = `
      <div class="discovery-head">
        <div class="discovery-heading">
          <h3><b>${entries.length}</b> 条视频</h3>
          <p>${discovery.handle ? `@${esc(discovery.handle)}` : "当前账号"} · ${esc(kindText)}${inLibrary ? ` · 已入库 ${inLibrary}` : ""}</p>
        </div>
        <div class="discovery-head-actions">
          <span class="discovery-selected">已选 <b>${selectedCount}</b> / ${selectable.length}</span>
          <button class="btn btn-ghost btn-sm" type="button" data-action="discovery-select-all"${selectable.length ? "" : " disabled"}>${allSelected ? "取消全选" : "全选"}</button>
          <button class="btn btn-ghost btn-sm" type="button" data-action="discovery-clear"${selectedCount ? "" : " disabled"}>清空</button>
          <button class="icon-btn discovery-dismiss" type="button" data-action="dismiss-discovery" aria-label="关闭读取结果" title="关闭读取结果">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>
          </button>
        </div>
      </div>
      <div class="discovery-grid">${entries.map(discoveryCard).join("")}</div>
      <div class="discovery-savebar">
        <div class="discovery-save-copy">
          <strong>勾选后保存</strong>
          <span>仅下载勾选项，可稍后分类。</span>
        </div>
        <div class="discovery-save-actions">
          <div class="discovery-category-field"><span>分类</span>
            ${categorySelectTriggerHtml("discovery", ui.discoveryCategoryId || "", {
              id: "discoveryCategory",
              ariaLabel: "保存时使用的款式分类",
              disabled: ui.discoverySaving,
            })}
          </div>
          <button class="btn btn-ghost btn-sm" type="button" data-action="new-discovery-category"${ui.discoverySaving ? " disabled" : ""}>＋ 新建</button>
          <button class="btn btn-primary" id="discoverySaveBtn" type="button" data-action="save-discovery"${(!selectedCount || ui.discoverySaving) ? " disabled" : ""}>${saveLabel}</button>
        </div>
      </div>`;
  }

  function renderMaterialCategoryChips() {
    const wrap = $("#materialCategoryChips");
    if (!wrap) return;
    const ready = state.sources.filter((source) => source.status === "ready");
    const activeId = selectedCategories()[0] || "";
    const categories = state.categories || [];
    const uncategorized = uncategorizedReadySources();
    let html = `<button class="chip category-chip${activeId ? "" : " selected"}" type="button" role="radio" aria-checked="${activeId ? "false" : "true"}" tabindex="${activeId ? "-1" : "0"}" data-action="clear-material-categories">全部<small>${ready.length}</small></button>`;
    for (const category of categories) {
      const active = activeId === category.id;
      html += `<button class="chip category-chip${active ? " selected" : ""}" type="button" role="radio" aria-checked="${active ? "true" : "false"}" tabindex="${active ? "0" : "-1"}" data-action="select-material-category" data-category="${esc(category.id)}" style="--cat:${esc(category.color)}" title="${category.ready_count} 条可用素材">
        <i></i>${esc(category.name)}<small>${category.ready_count}</small>
      </button>`;
    }
    if (categories.length && (uncategorized.length || activeId === "uncategorized")) {
      const active = activeId === "uncategorized";
      html += `<button class="chip category-chip${active ? " selected" : ""}" type="button" role="radio" aria-checked="${active ? "true" : "false"}" tabindex="${active ? "0" : "-1"}" data-action="select-material-category" data-category="uncategorized" style="--cat:#7d8c80" title="未设置款式分类的可用素材">
        <i></i>未分类<small>${uncategorized.length}</small>
      </button>`;
    }
    wrap.innerHTML = html;
  }

  function renderLibraryCategoryChips() {
    const bar = $("#libraryCategoryBar");
    if (!bar) return;
    const sources = state.sources || [];
    const categories = state.categories || [];
    if (!sources.length && !categories.length) {
      bar.innerHTML = "";
      return;
    }
    const active = ui.libraryCategoryFilter || "all";
    const uncategorized = sources.filter((source) => !source.category_id).length;
    let html = '<div class="chips">';
    html += `<button class="chip category-chip${active === "all" ? " selected" : ""}" type="button" data-action="filter-library" data-category="all">全部<small>${sources.length}</small></button>`;
    for (const category of categories) {
      const count = sources.filter((source) => source.category_id === category.id).length;
      html += `<button class="chip category-chip${active === category.id ? " selected" : ""}" type="button" data-action="filter-library" data-category="${esc(category.id)}" style="--cat:${esc(category.color)}"><i></i>${esc(category.name)}<small>${count}</small></button>`;
    }
    if (uncategorized || active === "uncategorized") {
      html += `<button class="chip category-chip${active === "uncategorized" ? " selected" : ""}" type="button" data-action="filter-library" data-category="uncategorized" style="--cat:#7d8c80"><i></i>未分类<small>${uncategorized}</small></button>`;
    }
    bar.innerHTML = `${html}</div>`;
  }

  function renderLibraryBatchBar() {
    const bar = $("#libraryBatchBar");
    const modeButton = $("#librarySelectModeBtn");
    const visible = libraryVisibleSources();
    if (modeButton) {
      modeButton.textContent = ui.librarySelecting ? "退出批量" : "批量选择";
      modeButton.setAttribute("aria-pressed", ui.librarySelecting ? "true" : "false");
      modeButton.disabled = !ui.librarySelecting && visible.length === 0;
      modeButton.title = ui.librarySelecting
        ? "退出批量分类，已勾选的卡片会被清空"
        : (visible.length ? "进入批量选择，点击卡片即可勾选并批量修改分类" : "素材库暂无可选素材");
    }
    if (!bar) return;
    if (!ui.librarySelecting) {
      bar.hidden = true;
      bar.innerHTML = "";
      return;
    }
    const selectedCount = ui.librarySelected.size;
    const allVisibleSelected = visible.length > 0 && visible.every((source) => ui.librarySelected.has(source.id));
    bar.hidden = false;
    bar.innerHTML = `
      <div class="library-batch-info">
        <strong>已选 <b id="libraryBatchCount">${selectedCount}</b> 项</strong>
        <small>${visible.length ? "点选卡片后设置分类。" : "当前筛选无素材。"}</small>
      </div>
      <div class="library-batch-actions">
        <button class="btn btn-ghost btn-sm" type="button" data-action="library-select-all-visible"${visible.length && !ui.libraryBatchBusy ? "" : " disabled"}>${allVisibleSelected ? "取消全选" : "全选"}</button>
        <button class="btn btn-ghost btn-sm" type="button" data-action="library-clear-selection"${selectedCount && !ui.libraryBatchBusy ? "" : " disabled"}>清空</button>
        <span class="library-batch-divider" aria-hidden="true"></span>
        <div class="library-batch-target">
          <span>改为</span>
          ${categorySelectTriggerHtml("batch", ui.libraryBatchCategoryId || "", {
            id: "libraryBatchCategory",
            ariaLabel: "批量修改为",
            disabled: ui.libraryBatchBusy,
          })}
        </div>
        <button class="btn btn-ghost btn-sm" type="button" data-action="new-library-batch-category"${ui.libraryBatchBusy ? " disabled" : ""}>＋ 新建</button>
        <button class="btn btn-primary btn-sm" id="libraryBatchApplyBtn" type="button" data-action="apply-library-batch-category">应用分类</button>
      </div>`;
    syncLibraryBatchApplyState();
  }

  function syncLibraryBatchApplyState() {
    const button = $("#libraryBatchApplyBtn");
    if (!button) return;
    const count = ui.librarySelected.size;
    const choice = ui.libraryBatchCategoryId || "";
    const validChoice = choice === "__uncategorized__" || Boolean(findCategory(choice));
    button.disabled = ui.libraryBatchBusy || !count || !validChoice;
    button.textContent = ui.libraryBatchBusy ? "正在修改…" : (count ? `应用分类（${count}）` : "应用分类");
    button.title = !count ? "请先勾选要修改分类的卡片" : (!validChoice ? "请选择目标分类" : "");
    const target = $("#libraryBatchCategory");
    syncCategorySelectTrigger(target, choice || "");
  }

  function renderCategoryControls() {
    renderMaterialCategoryChips();
    renderLibraryCategoryChips();
  }

  function renderCategoryDialog() {
    if (!state) return;
    if (ui.editingCategoryId && !findCategory(ui.editingCategoryId)) {
      ui.editingCategoryId = null;
      ui.categoryColor = "";
    }
    const colors = state.limits.category_colors || ["#c8ff4d", "#65d9d0", "#ff8a66", "#b9a4ff", "#6bb8ff", "#ffd166"];
    if (!colors.includes(ui.categoryColor)) ui.categoryColor = colors[0];
    const picker = $("#categoryColorPicker");
    if (picker) {
      picker.innerHTML = colors.map((color) => `
        <button class="category-color-swatch${ui.categoryColor === color ? " selected" : ""}" type="button"
          data-action="pick-category-color" data-color="${esc(color)}" style="--swatch:${esc(color)}"
          role="radio" aria-checked="${ui.categoryColor === color ? "true" : "false"}" aria-label="分类颜色 ${esc(color)}"><i></i></button>`).join("");
    }
    const categories = state.categories || [];
    const list = $("#categoryManageList");
    if (list) {
      list.innerHTML = categories.length
        ? categories.map((category) => `
            <div class="category-manage-row${ui.editingCategoryId === category.id ? " editing" : ""}">
              <span class="category-manage-dot" style="--cat:${esc(category.color)}"></span>
              <div class="category-manage-main">
                <strong>${esc(category.name)}</strong>
                <span>${category.source_count} 素材 · ${category.ready_count} 可用</span>
              </div>
              <button class="btn btn-ghost btn-sm" type="button" data-action="edit-category" data-id="${esc(category.id)}">编辑</button>
              <button class="btn btn-danger btn-sm" type="button" data-action="delete-category" data-id="${esc(category.id)}">删除</button>
            </div>`).join("")
        : '<div class="category-manage-empty"><strong>还没有分类</strong><span>在上方新建即可。</span></div>';
    }
    const count = $("#categoryManageCount");
    if (count) count.textContent = `${categories.length} 个`;
    const submit = $("#categorySubmitBtn");
    if (submit) submit.textContent = ui.editingCategoryId ? "保存" : "＋ 新建";
    const cancel = $("#categoryCancelEditBtn");
    if (cancel) cancel.hidden = !ui.editingCategoryId;
  }

  function variantsForBatch(batchId) {
    return state.variants
      .filter((variant) => variant.batch_id === batchId)
      .sort((a, b) => String(a.title).localeCompare(String(b.title), "zh-CN"));
  }

  function batchStatusText(batch) {
    const c = batch.counts;
    const total = batch.variant_ids?.length || c.done + c.queued + c.running + c.failed + c.cancelled;
    if (batch.status === "running") return `生成中 ${c.done}/${total}`;
    if (batch.status === "done") return `已完成 ${c.done}/${total}`;
    if (batch.status === "partial") return `部分完成 ${c.done}/${total}`;
    if (c.cancelled && !c.done) return "已取消";
    return "未完成";
  }

  function exportButtonHtml(batch) {
    const done = Number(batch.counts?.done) || 0;
    const busy = ui.exportingBatchId === batch.id;
    const deleting = ui.deletingBatchId === batch.id;
    const exportDir = state?.app?.export_dir || "";
    const title = !done
      ? "该批次还没有可导出的成片"
      : (exportDir
        ? `导出到 ${exportDir}\\${batch.style_folder || "未分类"}\\`
        : "设置导出目录并导出到磁盘");
    return `<button class="btn btn-primary btn-sm batch-export-btn${busy ? " loading" : ""}" type="button" data-action="export-batch" data-id="${esc(batch.id)}" title="${esc(title)}" aria-label="导出该批次成片到磁盘"${busy || deleting || !done ? " disabled" : ""}>${ICONS.export}<span>${busy ? "导出中…" : "导出"}</span></button>`;
  }

  function deleteBatchButtonHtml(batch) {
    const busy = ui.deletingBatchId === batch.id;
    const exporting = ui.exportingBatchId === batch.id;
    const title = exporting ? "正在导出，请稍候再删除" : "删除该批次的缓存记录与内部成片文件";
    return `<button class="btn btn-danger btn-sm batch-delete-btn${busy ? " loading" : ""}" type="button" data-action="delete-batch" data-id="${esc(batch.id)}" title="${esc(title)}" aria-label="删除该批次缓存记录"${busy || exporting ? " disabled" : ""}>${ICONS.trash}<span>${busy ? "删除中…" : "删除"}</span></button>`;
  }

  function batchHeaderHtml(batch) {
    const actions = [];
    const categoryNames = Array.isArray(batch.settings?.category_names) ? batch.settings.category_names : [];
    const categoryText = categoryNames.length ? ` · ${categoryNames.join("、")}` : "";
    if (batch.status === "running") {
      actions.push(`<button class="btn btn-danger btn-sm" type="button" data-action="cancel-batch" data-id="${esc(batch.id)}">取消</button>`);
    } else {
      actions.push(`<button class="btn btn-soft btn-sm" type="button" data-action="rerun-batch" data-id="${esc(batch.id)}">再生成</button>`);
      actions.push(exportButtonHtml(batch));
      actions.push(deleteBatchButtonHtml(batch));
    }
    return `
      <div class="batch-head">
        <div class="batch-title-wrap">
          <h3 class="batch-title">${esc(batch.title)}</h3>
          <span class="batch-state ${esc(batch.status)}">${batchStatusText(batch)}</span>
          <span class="batch-meta">${esc(batch.preset_name)} · ${batch.target_duration}s×${batch.count}${esc(categoryText)} · ${formatDate(batch.created_at)}</span>
        </div>
        <div class="batch-actions">${actions.join("")}</div>
      </div>`;
  }

  function variantCard(variant) {
    const plan = variant.plan || {};
    const status = variant.status;
    const job = variant.job;
    const progress = Math.max(0, Math.min(100, Math.round((job?.progress || 0) * 100)));
    const stage = job?.stage || (status === "queued" ? "排队中" : (status === "running" ? "合成中" : ""));
    const title = esc(variant.title);
    const cover = variant.cover_url
      ? `<img src="${esc(variant.cover_url)}" alt="${title}" loading="lazy" decoding="async" data-action="preview-variant" data-id="${esc(variant.id)}">`
      : `<div class="variant-placeholder" data-action="preview-variant" data-id="${esc(variant.id)}"><strong>${esc(String(plan.preset_name || "M").slice(0, 1))}</strong><span>${esc(plan.preset_name || "MashCut")}</span></div>`;
    let overlay = "";
    if (status === "queued" || status === "running") {
      overlay = `
        <div class="variant-render-overlay">
          <div class="spinner" aria-hidden="true"></div>
          <strong>${esc(stage)}</strong>
          <div class="variant-progress"><i style="width:${progress}%"></i></div>
          <small>${progress}%</small>
        </div>`;
    } else if (status === "failed") {
      overlay = `<div class="variant-render-overlay"><span class="warn-mark">!</span><strong>生成失败</strong><small>查看错误或重试</small></div>`;
    } else if (status === "cancelled") {
      overlay = `<div class="variant-render-overlay"><span class="warn-mark">×</span><strong>已取消</strong></div>`;
    }
    const playButton = status === "done"
      ? `<button class="variant-play" type="button" data-action="preview-variant" data-id="${esc(variant.id)}" aria-label="预览 ${title}"></button>`
      : "";
    const durationBadge = status === "done" ? `<span class="variant-duration">${formatClock(variant.duration)}</span>` : "";
    const stateBadge = status === "done" ? "" : `<span class="variant-state-badge ${esc(status)}">${STATUS_LABELS[status] || esc(status)}</span>`;

    const metaBits = [`<span><b>${plan.shot_count || 0}</b> 镜</span>`];
    if (plan.audio_source?.title) {
      metaBits.push(`<span class="audio-match" title="随机匹配音源：${esc(plan.audio_source.title)}">♪ ${esc(plan.audio_source.title)}</span>`);
    }

    let actions = "";
    let thumbActions = "";
    let error = "";
    if (status === "done") {
      // Overlay on the thumbnail's bottom-left corner, aligned with the duration badge.
      thumbActions = `
        <div class="variant-actions thumb-actions hover-reveal">
          <button class="btn btn-soft btn-sm icon-only" type="button" data-action="download-variant" data-id="${esc(variant.id)}" title="下载 MP4" aria-label="下载 MP4">${ICONS.download}</button>
          <button class="btn btn-soft btn-sm icon-only" type="button" data-action="manifest-variant" data-id="${esc(variant.id)}" title="下载剪辑报告" aria-label="下载剪辑报告">${ICONS.report}</button>
        </div>`;
    } else if (status === "failed" || status === "cancelled") {
      if (status === "failed") error = `<div class="variant-error" title="${esc(variant.error || "")}">${esc(variant.error || "合成失败，请重试。")}</div>`;
      actions = `<button class="btn btn-soft btn-sm" type="button" data-action="delete-variant" data-id="${esc(variant.id)}">删除</button>`;
    }
    return `
      <article class="variant-card status-${esc(status)}" data-variant-id="${esc(variant.id)}">
        <div class="variant-thumb">
          ${cover}
          ${stateBadge}
          ${durationBadge}
          ${thumbActions}
          ${playButton}
          ${overlay}
        </div>
        <div class="variant-body">
          <div class="variant-title" title="${title}">${title}</div>
          <div class="variant-meta">${metaBits.join("")}</div>
          ${error}
          ${actions ? `<div class="variant-actions">${actions}</div>` : ""}
        </div>
      </article>`;
  }

  function emptyOutputsHtml() {
    return `
      <div class="empty-state">
        <div class="empty-art empty-art-play"><i></i><i></i><i></i><b><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6.5 19 12 9 17.5Z"/></svg></b></div>
        <h3>还没有成片</h3>
        <p>导入素材并生成后，可在此预览和下载。</p>
      </div>`;
  }

  function renderOutputs() {
    const latest = state.batches[0];
    const studio = $("#studioOutputs");
    const studioEmpty = $("#studioOutputsEmpty");
    if (!latest) {
      studio.innerHTML = "";
      studioEmpty.innerHTML = emptyOutputsHtml();
    } else {
      const variants = variantsForBatch(latest.id);
      studioEmpty.innerHTML = "";
      studio.innerHTML = variants.length
        ? `<div class="batch-block latest">${batchHeaderHtml(latest)}<div class="variant-grid">${variants.map(variantCard).join("")}</div></div>`
        : `<div class="empty-state"><h3>该批次成片已删除</h3><p>调整方案后再生成，或到成片库查看。</p></div>`;
    }

    const all = $("#allBatches");
    const empty = $("#outputsEmptyLibrary");
    if (!state.batches.length) {
      all.innerHTML = "";
      empty.innerHTML = emptyOutputsHtml();
      return;
    }
    empty.innerHTML = "";
    all.innerHTML = state.batches.map((batch) => {
      const variants = variantsForBatch(batch.id);
      return `
        <section class="batch-block" data-batch-id="${esc(batch.id)}">
          ${batchHeaderHtml(batch)}
          ${variants.length ? `<div class="variant-grid">${variants.map(variantCard).join("")}</div>` : `<div class="batch-empty">该批次成片已删除。</div>`}
        </section>`;
    }).join("");
  }

  // ---------- audio library ----------
  function findAudio(id) { return state?.audio_tracks.find((item) => item.id === id); }

  function audioWaveHtml(track) {
    let seed = 7;
    for (const char of String(track.id || "aud")) seed = (seed * 31 + char.charCodeAt(0)) >>> 0;
    const bars = Array.from({ length: 12 }, (_, index) => 20 + ((seed >>> (index % 24)) % 74));
    return `<div class="audio-wave" aria-hidden="true">${bars.map((height) => `<span style="height:${height}%"></span>`).join("")}</div>`;
  }

  function audioSourceLabel(track) {
    return { seed: "内置", upload: "上传", scan: "扫描", tiktok: "TikTok" }[track.source] || track.source || "音源";
  }

  function audioCard(track) {
    const playing = ui.audioPlayingId === track.id;
    const sourceClass = track.source === "tiktok" ? " source-tiktok" : "";
    const tags = [`<span class="audio-tag${sourceClass}">${esc(audioSourceLabel(track))}</span>`];
    if (track.license) tags.push(`<span class="audio-tag seed">${esc(track.license)}</span>`);
    if (track.author) tags.push(`<span class="audio-tag" title="${esc(track.author)}">${esc(track.author.length > 28 ? `${track.author.slice(0, 26)}…` : track.author)}</span>`);
    if (/^https?:\/\//i.test(String(track.source_url || ""))) {
      tags.push(`<a class="audio-tag" href="${esc(track.source_url)}" target="_blank" rel="noopener noreferrer" title="打开来源链接" aria-label="打开来源链接">↗</a>`);
    }
    return `
      <article class="audio-card" data-audio-id="${esc(track.id)}">
        <div class="audio-card-top">
          <div class="audio-art" aria-hidden="true"><span class="note">♪</span>${audioWaveHtml(track)}</div>
          <div class="audio-info">
            <div class="audio-title" title="${esc(track.title)}">${esc(track.title)}</div>
            <div class="audio-meta">${formatClock(track.duration)} · ${formatSize(track.size)}</div>
          </div>
        </div>
        <div class="audio-tags">${tags.join("")}</div>
        <div class="audio-actions">
          <button class="btn audio-toggle ${playing ? "btn-primary" : "btn-soft"} btn-sm" type="button" data-action="play-audio" data-id="${esc(track.id)}" title="${playing ? "停止" : "播放"}" aria-label="${playing ? "停止" : "播放"}">${playing ? ICONS.stop : ICONS.play}<span>${playing ? "停止" : "播放"}</span></button>
          <button class="btn btn-soft btn-sm icon-only" type="button" data-action="rename-audio" data-id="${esc(track.id)}" title="改名" aria-label="改名">${ICONS.edit}</button>
          <button class="btn btn-soft btn-sm icon-only" type="button" data-action="delete-audio" data-id="${esc(track.id)}" title="删除音源" aria-label="删除音源">${ICONS.trash}</button>
        </div>
      </article>`;
  }

  function emptyAudioHtml() {
    return `
      <div class="empty-state">
        <div class="empty-art empty-art-audio"><i></i><i></i><i></i><b><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 18V5l10-2v13"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg></b></div>
        <h3>还没有音源</h3>
        <p>粘贴 TikTok 链接或上传本地音频。</p>
        <div class="empty-actions">
          <button class="btn btn-primary btn-sm" type="button" data-action="focus-audio-url">TikTok 导入</button>
          <button class="btn btn-soft btn-sm" type="button" data-action="pick-audio">上传音源</button>
        </div>
      </div>`;
  }

  function refreshAudioButtons() {
    for (const button of $$('#audioGrid [data-action="play-audio"]')) {
      const playing = ui.audioPlayingId === button.dataset.id;
      button.innerHTML = `${playing ? ICONS.stop : ICONS.play}<span>${playing ? "停止" : "播放"}</span>`;
      button.title = playing ? "停止" : "播放";
      button.setAttribute("aria-label", button.title);
      button.classList.toggle("btn-primary", Boolean(playing));
      button.classList.toggle("btn-soft", !playing);
    }
  }

  function updateAudioUrlHint() {
    const button = $("#audioUrlImportBtn");
    if (!button || ui.importingAudioUrl || !state) return;
    button.title = !state.env.ytdlp
      ? "未检测到 yt-dlp，暂时无法从 TikTok 链接导入音源"
      : (!state.env.ffmpeg || !state.env.ffprobe ? "未检测到 ffmpeg / ffprobe，无法转码音源" : "");
  }

  function renderAudioLibrary() {
    const tracks = state.audio_tracks || [];
    const stats = state.audio_stats || { count: tracks.length, total_duration: 0, total_size: 0 };
    if (ui.audioPlayingId && !findAudio(ui.audioPlayingId)) stopAudioPreview();
    $("#audioEmpty").innerHTML = tracks.length ? "" : emptyAudioHtml();
    $("#audioGrid").innerHTML = tracks.map(audioCard).join("");
    $("#audioLibraryStats").textContent = tracks.length
      ? `${stats.count} 首 · ${formatClock(stats.total_duration || 0)} · ${formatSize(stats.total_size || 0)}`
      : "0 首";
    updateAudioUrlHint();
  }

  function stopAudioPreview() {
    const audio = $("#audioPreview");
    ui.audioPlayingId = null;
    if (audio) {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    refreshAudioButtons();
  }

  function playAudioTrack(id) {
    const track = findAudio(id);
    const audio = $("#audioPreview");
    if (!track || !audio) return;
    if (ui.audioPlayingId === id) {
      stopAudioPreview();
      return;
    }
    ui.audioPlayingId = id;
    audio.src = `${track.url}?t=${Date.now()}`;
    audio.load();
    const playing = audio.play();
    if (playing?.catch) playing.catch((error) => {
      if (error?.name === "AbortError" || ui.audioPlayingId !== id) return;
      stopAudioPreview();
      toast(`播放失败：${error.message}`, "error");
    });
    refreshAudioButtons();
  }

  function renderSettingsEnv() {
    const env = state.env;
    const versionNode = $("#settingsVersion");
    if (versionNode) {
      const version = String(state.app?.version || "").replace(/^v/i, "");
      versionNode.textContent = version ? `v${version}` : "";
      versionNode.hidden = !version;
      versionNode.title = version ? `MashCut ${version}` : "";
    }
    const row = (label, stateClass, value) => `<div class="env-row"><span>${esc(label)}</span><span class="env-value ${stateClass}"><i></i>${esc(value)}</span></div>`;
    const ffmpegValue = env.ffmpeg ? `可用 · ${shortVersion(env.ffmpeg_version || "FFmpeg")}` : "未找到";
    const ytdlpValue = env.ytdlp ? `可用 · ${shortVersion(env.ytdlp_version || "yt-dlp")}` : "未找到（仅本地）";
    $("#settingsEnv").innerHTML = [
      row("FFmpeg", env.ffmpeg ? "" : "bad", ffmpegValue),
      row("yt-dlp", env.ytdlp ? "" : "warn", ytdlpValue),
      row("编码", "", env.encoder_label || encoderLabel(env.encoder)),
      row("并行", "", `${state.app.workers} 路 · 单次合成`),
    ].join("");
    $("#settingsDataDir").textContent = state.app.data_dir || "—";
    $("#settingsOutputsDir").textContent = state.app.outputs_dir || "—";
    $("#settingsAudioDir").textContent = state.app.audio_dir || "—";
    const exportDir = state.app.export_dir || "";
    const exportNode = $("#settingsExportDir");
    if (exportNode) {
      exportNode.textContent = exportDir || "未设置 · 点击下方「设置导出目录」";
      exportNode.classList.toggle("is-unset", !exportDir);
      exportNode.title = exportDir || "";
    }
    const changeExport = $("#settingsChangeExport");
    if (changeExport) changeExport.textContent = exportDir ? "更改导出目录" : "设置导出目录";
    const openExport = $("#settingsOpenExport");
    if (openExport) openExport.disabled = !exportDir;
  }

  function updateSummary() {
    if (!state) return;
    const ready = readyForSelectedCategories();
    const selectedCategoryIds = selectedCategories();
    const handle = activeAccount()?.handle || state.settings.handle || "";
    const urlBlocked = !handle || !state.env.can_download || ui.submittingUrls;
    const urlBtn = $("#urlSubmitBtn");
    urlBtn.disabled = urlBlocked;
    urlBtn.classList.toggle("loading", ui.submittingUrls);
    urlBtn.textContent = ui.submittingUrls ? "正在读取…" : "读取视频";
    urlBtn.title = !handle
      ? "请先添加原账号"
      : (!state.env.can_download
        ? "未检测到 yt-dlp，请本地导入"
        : `留空时读取当前账号 @${handle} 的主页（https://www.tiktok.com/@${handle}）`);
    const localBtn = $("#localImportBtn");
    localBtn.disabled = ui.uploading;
    localBtn.classList.toggle("loading", ui.uploading);
    localBtn.textContent = ui.uploading ? "正在导入…" : "导入本地";
    const renderBtn = $("#renderBtn");
    const label = $("#renderBtnLabel");
    const canRender = ready.length > 0 && state.env.can_render && !ui.submitting;
    renderBtn.disabled = !canRender;
    renderBtn.classList.toggle("loading", ui.submitting);
    if (ui.submitting) label.textContent = "提交中…";
    else if (!state.env.can_render) label.textContent = "缺少 ffmpeg";
    else if (!ready.length) label.textContent = selectedCategoryIds.length ? "所选分类无素材" : "先导入素材";
    else label.textContent = `生成 ${ui.count} 条成片`;
  }

  function setView(view, scroll = true) {
    const allowed = ["studio", "library", "outputs", "audio", "guide"];
    if (!allowed.includes(view)) view = "studio";
    if (scroll && view !== "library" && ui.librarySelecting) {
      resetLibrarySelection();
      if (state) renderSources();
    }
    ui.view = view;
    writePref("view", view);
    $$(".view").forEach((section) => { section.hidden = section.id !== `view-${view}`; });
    $$(".sidebar .nav-item").forEach((item) => {
      const active = item.dataset.nav === view;
      item.classList.toggle("active", active);
      if (active) item.setAttribute("aria-current", "page"); else item.removeAttribute("aria-current");
    });
    if (scroll) window.scrollTo({ top: 0, behavior: "auto" });
  }

  // ---------- actions ----------
  function persistSettingsUi() {
    writePref("preset", ui.preset);
    writePref("target", ui.target);
    writePref("count", ui.count);
    writePref("audioMode", ui.audioMode);
  }

  function syncAfterUiChange() {
    persistSettingsUi();
    syncStaticControls();
    updateSummary();
  }

  function focusUrl() {
    setView("studio");
    window.requestAnimationFrame(() => {
      $("#sourceSection").scrollIntoView({ behavior: "smooth", block: "start" });
      window.setTimeout(() => {
        if (!$("#urlInput").disabled) $("#urlInput").focus();
        else $("#bindHandle").focus();
      }, 380);
    });
  }

  async function loadDemo() {
    if (ui.demoLoading) return;
    ui.demoLoading = true;
    try {
      const result = await api("/api/demo/load", { method: "POST" });
      if (result.added) toast(`已载入 ${result.added} 条示例素材。`);
      else if (result.skipped) toast("示例素材已在库中。", "info");
      else toast("未找到示例素材。", "error");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.demoLoading = false;
    }
  }

  async function submitUrls() {
    if (!state) return;
    if (!activeAccount() && !state.settings.handle) {
      toast("请先添加原账号。", "error");
      $("#bindHandle").focus();
      $("#bindBanner").scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    const input = $("#urlInput");
    const text = input.value.trim();
    // 留空不报错：后端会默认读取当前绑定账号自己的 TikTok 主页。
    const useDefaultProfile = !text;
    const handle = activeAccount()?.handle || state.settings.handle || "";
    if (!$("#rightsCheck").checked) {
      toast("请勾选授权确认。", "error");
      $("#rightsCheck").focus();
      return;
    }
    if (!state.env.can_download) {
      toast("未检测到 yt-dlp，请改用本地导入。", "error");
      return;
    }
    if (ui.submittingUrls) return;
    ui.submittingUrls = true;
    updateSummary();
    try {
      const result = await api("/api/discoveries", { method: "POST", body: { text, confirm: true } });
      ui.discoverySelected = new Set();
      ui.discoveryId = null;
      ui.discoveryCategoryId = "";
      input.value = "";
      await refresh({ silent: true });
      toast(useDefaultProfile
        ? `已读取当前账号 @${handle} 的 ${result.total} 条视频，请勾选保存。`
        : `读取到 ${result.total} 条，请勾选保存。`);
      window.setTimeout(() => $("#discoveryPanel")?.scrollIntoView({ behavior: "smooth", block: "start" }), 120);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.submittingUrls = false;
      updateSummary();
    }
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (!$("#rightsCheck").checked) {
      toast("请勾选授权确认。", "error");
      $("#rightsCheck").focus();
      return;
    }
    if (!state.env.can_render) {
      toast("未检测到 ffmpeg / ffprobe，请安装后重启。", "error");
      return;
    }
    if (ui.uploading) return;
    ui.uploading = true;
    updateSummary();
    let ok = 0;
    let failed = 0;
    for (const file of files) {
      try {
        const uploadHeaders = { "X-MC-Token": TOKEN, "Content-Type": "application/octet-stream" };
        const uploadScope = state?.settings?.active_account_id;
        if (uploadScope) uploadHeaders["X-MC-Account"] = uploadScope;
        const response = await fetch(`/api/sources/local?filename=${encodeURIComponent(file.name)}&confirm=1`, {
          method: "POST",
          headers: uploadHeaders,
          body: file,
        });
        let data = {};
        try { data = await response.json(); } catch (_) { /* ignore */ }
        if (!response.ok) throw new Error(data.error || `导入失败（${response.status}）`);
        ok += 1;
        toast(`已导入：${file.name}`, "info", 2400);
        await refresh({ silent: true });
      } catch (error) {
        failed += 1;
        toast(`${file.name}：${error.message}`, "error", 5200);
      }
    }
    ui.uploading = false;
    updateSummary();
    if (ok || failed) toast(`导入完成：成功 ${ok}${failed ? `，失败 ${failed}` : ""}。`, failed ? "error" : "success");
  }

  async function uploadAudioFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (!$("#audioRightsCheck").checked) {
      toast("请勾选音源授权确认。", "error");
      $("#audioRightsCheck").focus();
      return;
    }
    if (!state.env.ffmpeg || !state.env.ffprobe) {
      toast("未检测到 ffmpeg / ffprobe，无法转码。", "error");
      return;
    }
    if (ui.uploadingAudio) return;
    ui.uploadingAudio = true;
    const button = $("#audioUploadBtn");
    if (button) button.classList.add("loading");
    let ok = 0;
    let duplicate = 0;
    let failed = 0;
    for (const file of files) {
      try {
        const response = await fetch(`/api/audio/upload?filename=${encodeURIComponent(file.name)}&confirm=1`, {
          method: "POST",
          headers: { "X-MC-Token": TOKEN, "Content-Type": "application/octet-stream" },
          body: file,
        });
        let data = {};
        try { data = await response.json(); } catch (_) { /* ignore */ }
        if (!response.ok) throw new Error(data.error || `上传失败（${response.status}）`);
        if (data.duplicate) {
          duplicate += 1;
          toast(`音源已存在：${data.track.title}`, "info", 2600);
        } else {
          ok += 1;
          toast(`已入库：${data.track.title}`, "success", 2400);
        }
        await refresh({ silent: true });
      } catch (error) {
        failed += 1;
        toast(`${file.name}：${error.message}`, "error", 5200);
      }
    }
    ui.uploadingAudio = false;
    if (button) button.classList.remove("loading");
    if (ok > 0) enableAudioLibraryModeAfterImport();
    const parts = [];
    if (ok) parts.push(`成功 ${ok}`);
    if (duplicate) parts.push(`重复 ${duplicate}`);
    if (failed) parts.push(`失败 ${failed}`);
    if (parts.length) toast(`音源导入：${parts.join("，")}。`, failed ? "error" : "success");
  }

  function enableAudioLibraryModeAfterImport() {
    if (ui.audioModeExplicit) return;
    ui.audioMode = "library";
    writePref("audioMode", ui.audioMode);
    syncStaticControls();
    updateSummary();
  }

  function setAudioUrlStatus(message = "", type = "") {
    const status = $("#audioUrlStatus");
    if (!status) return;
    status.hidden = !message;
    status.textContent = message;
    status.className = `audio-url-status${type ? ` ${type}` : ""}`;
  }

  function setAudioUrlImporting(busy) {
    ui.importingAudioUrl = Boolean(busy);
    const input = $("#audioUrlInput");
    const button = $("#audioUrlImportBtn");
    const focusButton = $("#audioUrlFocusBtn");
    if (input) input.disabled = Boolean(busy);
    if (button) {
      button.disabled = Boolean(busy);
      button.classList.toggle("loading", Boolean(busy));
      button.textContent = busy ? "正在导入…" : "导入音源";
      button.setAttribute("aria-busy", busy ? "true" : "false");
    }
    if (focusButton) focusButton.disabled = Boolean(busy);
    if (!busy) updateAudioUrlHint();
  }

  function focusAudioUrl() {
    setView("audio");
    window.requestAnimationFrame(() => {
      const input = $("#audioUrlInput");
      input?.scrollIntoView({ behavior: "smooth", block: "center" });
      window.setTimeout(() => input?.focus(), 360);
    });
  }

  async function importAudioFromUrl() {
    if (!state || ui.importingAudioUrl) return;
    const input = $("#audioUrlInput");
    const raw = String(input?.value || "").trim();
    if (!raw) {
      setAudioUrlStatus("请先粘贴 TikTok 视频链接。", "error");
      toast("请先粘贴视频链接。", "error");
      input?.focus();
      return;
    }
    if (!$("#audioRightsCheck").checked) {
      setAudioUrlStatus("请先勾选音源授权确认。", "error");
      toast("请先勾选音源授权确认。", "error");
      $("#audioRightsCheck").focus();
      return;
    }
    if (!state.env.ytdlp) {
      setAudioUrlStatus("未检测到 yt-dlp，请改用本地上传。", "error");
      toast("未检测到 yt-dlp，请改用本地上传。", "error");
      return;
    }
    if (!state.env.ffmpeg || !state.env.ffprobe) {
      setAudioUrlStatus("未检测到 ffmpeg / ffprobe，无法转码。", "error");
      toast("未检测到 ffmpeg / ffprobe，无法转码。", "error");
      return;
    }
    setAudioUrlImporting(true);
    setAudioUrlStatus("正在解析并提取音轨…", "loading");
    try {
      const result = await api("/api/audio/url", {
        method: "POST",
        body: { url: raw, confirm: true },
      });
      const title = result.track?.title || "未命名音源";
      input.value = "";
      if (result.duplicate) {
        setAudioUrlStatus(`已有同一段音轨「${title}」，未重复入库。`, "info");
        toast(`音源已存在：${title}`, "info", 3200);
      } else {
        setAudioUrlStatus(`已从 TikTok 导入「${title}」，已转为 M4A。`, "success");
        toast(`已从 TikTok 导入：${title}`, "success", 3200);
        enableAudioLibraryModeAfterImport();
      }
      await refresh({ silent: true });
    } catch (error) {
      setAudioUrlStatus(error.message || "导入失败，请重试。", "error");
      toast(error.message || "导入失败，请重试。", "error", 5600);
    } finally {
      setAudioUrlImporting(false);
    }
  }

  async function scanAudioLibrary() {
    try {
      const result = await api("/api/audio/scan", { method: "POST" });
      toast(result.added ? `扫描完成：新增 ${result.added} 首。` : "扫描完成：无新音源。", "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function renameAudioTrack(id) {
    const track = findAudio(id);
    if (!track) return;
    const title = window.prompt("新名称", track.title);
    if (title === null) return;
    const clean = title.trim().slice(0, 80);
    if (!clean || clean === track.title) return;
    try {
      await api("/api/audio/rename", { method: "POST", body: { id, title: clean } });
      toast("已改名。", "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function deleteAudioTrack(id) {
    const track = findAudio(id);
    if (!track) return;
    if (!window.confirm(`删除音源「${track.title}」？\n已生成成片不受影响。`)) return;
    try {
      if (ui.audioPlayingId === id) stopAudioPreview();
      await api(`/api/audio/${encodeURIComponent(id)}`, { method: "DELETE" });
      toast("已删除。", "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function submitRender() {
    if (!state || ui.submitting) return;
    const ready = readyForSelectedCategories();
    if (!ready.length) {
      if (selectedCategories().length) toast("所选分类无素材。", "error");
      else {
        toast("请先导入素材。", "error");
        focusUrl();
      }
      return;
    }
    if (!state.env.can_render) {
      toast("未检测到 ffmpeg / ffprobe，无法生成。", "error");
      return;
    }
    ui.submitting = true;
    updateSummary();
    try {
      const result = await api("/api/render", {
        method: "POST",
        body: {
          preset: ui.preset,
          target_duration: Number(ui.target),
          count: Number(ui.count),
          title: ui.title,
          audio_mode: ui.audioMode,
          category_ids: selectedCategories(),
        },
      });
      toast(`已开始生成 ${result.variant_ids.length} 条成片。`);
      await refresh({ silent: true });
      window.setTimeout(() => $("#outputsSection").scrollIntoView({ behavior: "smooth", block: "start" }), 180);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.submitting = false;
      updateSummary();
    }
  }

  async function addAccount(raw, rawName = "", rawGroup = "") {
    const handle = String(raw || "").trim();
    if (!handle) {
      toast("请填写账号名（无需 @）。", "error");
      return false;
    }
    if (ui.savingAccount) return false;
    ui.savingAccount = true;
    updateAccountFormState();
    try {
      const result = await api("/api/accounts", {
        method: "POST",
        body: { handle, name: String(rawName || ""), group: String(rawGroup || "") },
      });
      const label = result.account.name
        ? `${result.account.name}（@${result.account.handle}）`
        : `@${result.account.handle}`;
      toast(`已添加并切换到 ${label}。`);
      await refresh({ silent: true });
      return true;
    } catch (error) {
      toast(error.message, "error");
      return false;
    } finally {
      ui.savingAccount = false;
      updateAccountFormState();
    }
  }

  async function activateAccount(id) {
    const account = findAccount(id);
    if (!account || ui.accountBusy) return;
    if (account.active) {
      closeAccountSwitcher();
      return;
    }
    ui.accountBusy = true;
    ui.switchingAccountId = id;
    renderAccountSwitcher();
    try {
      await api(`/api/accounts/${encodeURIComponent(id)}/activate`, { method: "POST" });
      closeAccountSwitcher();
      toast(`已切换到 @${account.handle}。`);
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.accountBusy = false;
      ui.switchingAccountId = null;
      renderAccountSwitcher();
    }
  }

  async function deleteAccount(id) {
    const account = findAccount(id);
    if (!account || ui.accountBusy) return;
    const content = [];
    if (account.source_count) content.push(`${account.source_count} 条素材`);
    if (account.variant_count) content.push(`${account.variant_count} 条成片`);
    if (account.category_count) content.push(`${account.category_count} 个款式分类`);
    const impact = content.length
      ? `其 ${content.join("、")} 会保留，不显示给其他账号。`
      : "账号暂无内容。";
    const message = `移除账号 @${account.handle}？\n${impact}\n重加同账号可恢复。`;
    if (!window.confirm(message)) return;
    ui.accountBusy = true;
    try {
      const result = await api(`/api/accounts/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (ui.editingAccountId === id) {
        ui.editingAccountId = null;
        ui.editingAccountName = "";
        ui.editingAccountGroup = "";
      }
      toast(result.handle
        ? `已移除 @${account.handle}，内容保留；当前 @${result.handle}。`
        : `已移除 @${account.handle}，内容保留。`, "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.accountBusy = false;
    }
  }

  function beginEditAccount(id) {
    const account = findAccount(id);
    if (!account) return;
    ui.editingAccountId = id;
    ui.editingAccountName = account.name || "";
    ui.editingAccountGroup = account.group || "";
    renderAccounts();
    window.requestAnimationFrame(() => {
      const input = $("[data-account-edit-input]");
      if (input) {
        input.focus();
        input.select();
      }
    });
  }

  function cancelEditAccount() {
    ui.editingAccountId = null;
    ui.editingAccountName = "";
    ui.editingAccountGroup = "";
    renderAccounts();
  }

  async function saveAccountEdit(id) {
    const account = findAccount(id);
    if (!account || ui.accountBusy) return;
    ui.accountBusy = true;
    try {
      const result = await api(`/api/accounts/${encodeURIComponent(id)}`, {
        method: "PUT",
        body: { name: ui.editingAccountName, group: ui.editingAccountGroup },
      });
      ui.editingAccountId = null;
      ui.editingAccountName = "";
      ui.editingAccountGroup = "";
      const saved = [];
      if (result.account.name) saved.push(`备注：${result.account.name}`);
      if (result.account.group) saved.push(`分组：${result.account.group}`);
      toast(saved.length
        ? `@${account.handle} 已更新（${saved.join("，")}）。`
        : `已清除 @${account.handle} 的备注与分组。`, "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.accountBusy = false;
    }
  }

  async function deleteSource(id) {
    const source = findSource(id);
    if (!source) return;
    if (!window.confirm(`删除素材「${source.title}」？\n本地文件将移除，已成片不受影响。`)) return;
    try {
      await api(`/api/sources/${encodeURIComponent(id)}`, { method: "DELETE" });
      toast("已删除。", "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function retrySource(id) {
    try {
      await api(`/api/sources/${encodeURIComponent(id)}/retry`, { method: "POST" });
      toast("已重新排队。");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function deleteVariant(id) {
    const variant = findVariant(id);
    if (!variant) return;
    if (!window.confirm(`删除成片「${variant.title}」？\n文件、封面和报告会一并删除。`)) return;
    try {
      await api(`/api/variants/${encodeURIComponent(id)}`, { method: "DELETE" });
      toast("已删除。", "info");
      if ($("#previewDialog").open) $("#previewDialog").close();
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function deleteBatch(id) {
    const batch = findBatch(id);
    if (!batch || ui.deletingBatchId) return;
    if (ui.exportingBatchId === id) {
      toast("正在导出，请稍候再删除。", "info");
      return;
    }
    const counts = batch.counts || {};
    const count = Number(batch.variant_ids?.length)
      || Number(counts.done || 0) + Number(counts.failed || 0) + Number(counts.cancelled || 0);
    const message = `删除批次「${batch.title}」？\n该批次的 ${count} 条成片缓存、封面、剪辑报告及导出记录会一并删除；已导出到磁盘的文件和素材库不受影响。`;
    if (!window.confirm(message)) return;
    ui.deletingBatchId = id;
    syncBatchActionButtons();
    try {
      const result = await api(`/api/batches/${encodeURIComponent(id)}`, { method: "DELETE" });
      const removed = Number(result.deleted_variants) || count;
      toast(`已删除批次「${batch.title}」及 ${removed} 条缓存成片。`, "info", 4200);
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message || "删除失败，请重试。", "error");
    } finally {
      ui.deletingBatchId = null;
      syncBatchActionButtons();
    }
  }

  async function cancelBatch(id) {
    const batch = findBatch(id);
    if (!batch) return;
    if (!window.confirm(`取消批次「${batch.title}」中尚未完成的成片？`)) return;
    try {
      const result = await api(`/api/batches/${encodeURIComponent(id)}/cancel`, { method: "POST" });
      toast(result.cancelled ? `正在取消 ${result.cancelled} 个任务…` : "没有进行中的任务。", "info");
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  async function rerunBatch(id) {
    const batch = findBatch(id);
    if (!batch) return;
    const settings = batch.settings || {};
    ui.preset = batch.preset;
    ui.target = Number(batch.target_duration) || ui.target;
    ui.count = Number(batch.count) || ui.count;
    ui.title = String(settings.title || "").slice(0, 24);
    const savedMode = settings.audio_mode || (settings.keep_audio === false ? "mute" : "original");
    ui.audioMode = ["original", "mute", "library", "mix"].includes(savedMode) ? savedMode : "original";
    if ((ui.audioMode === "library" || ui.audioMode === "mix") && !(state.audio_stats?.count)) ui.audioMode = "original";
    ui.audioModeExplicit = true;
    const requestedCategories = Array.isArray(settings.category_ids) ? settings.category_ids.map(String) : [];
    const validCategories = requestedCategories.filter((categoryId) => (
      categoryId === "uncategorized"
        ? uncategorizedReadySources().length > 0
        : Boolean(findCategory(categoryId))
    )).slice(0, 1);
    if (requestedCategories.length && !validCategories.length) {
      toast("原分类不可用，请重新选择。", "error");
      setView("studio");
      window.setTimeout(() => $("#styleSection")?.scrollIntoView({ behavior: "smooth", block: "start" }), 100);
      return;
    }
    ui.categoryIds = validCategories;
    writePref("categoryIds", JSON.stringify(validCategories));
    persistSettingsUi();
    renderCategoryControls();
    syncStaticControls();
    updateSummary();
    setView("studio");
    window.setTimeout(() => submitRender(), 60);
  }

  async function openOutputFolder() {
    try {
      await api("/api/system/open-output", { method: "POST" });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // ---------- export to a chosen disk directory ----------
  function exportDirValue() {
    return state?.app?.export_dir || "";
  }

  function exportableVariants(batchId) {
    return variantsForBatch(batchId).filter((variant) => variant.status === "done" && variant.video_url);
  }

  function exportPreviewBase(raw) {
    const text = String(raw || "").trim();
    if (!text) return "<导出目录>";
    return text.replace(/[\\/]+$/, "") || text;
  }

  function renderExportDialog() {
    const batch = ui.exportDialogBatchId ? findBatch(ui.exportDialogBatchId) : null;
    const title = $("#exportDialogTitle");
    const submit = $("#exportSubmitBtn");
    const info = $("#exportBatchInfo");
    const preview = $("#exportPreview");
    if (!title || !submit || !info || !preview) return;
    const rawDir = ($("#exportDirInput")?.value || "").trim();
    if (batch) {
      const files = exportableVariants(batch.id);
      const styleFolder = batch.style_folder || "未分类";
      const handle = batch.account_handle || activeAccount()?.handle || "";
      title.textContent = "导出成片到磁盘";
      submit.textContent = ui.exportSaving ? "正在导出…" : "保存并导出";
      submit.disabled = ui.exportSaving || !files.length;
      info.innerHTML = `
        <div class="export-chips">
          <span class="export-chip style"><small>款号</small><b>${esc(styleFolder)}</b></span>
          <span class="export-chip"><small>账户</small><b>@${esc(handle || "—")}</b></span>
          <span class="export-chip"><small>可导出</small><b>${files.length} 条</b></span>
        </div>`;
      preview.innerHTML = `
        <div class="export-preview-head"><span>将写入</span><code>${esc(exportPreviewBase(rawDir))}\\${esc(styleFolder)}\\</code></div>
        <ul class="export-file-list">${files.map((variant) => `
          <li><span class="export-file-name">${esc(variant.output_name || `${handle}_时间戳.mp4`)}</span></li>`).join("")}
        </ul>`;
    } else {
      title.textContent = "设置导出目录";
      submit.textContent = ui.exportSaving ? "正在保存…" : "保存导出目录";
      submit.disabled = ui.exportSaving;
      info.innerHTML = '<p class="export-lead">先指定一个磁盘目录。之后每个批次旁的「导出」都会直接把成片复制到这里，无需再次设置。</p>';
      preview.innerHTML = `
        <div class="export-preview-head"><span>导出结构</span><code>${esc(exportPreviewBase(rawDir))}\\款号\\</code></div>
        <ul class="export-file-list">
          <li><span class="export-file-name">tiktok账户_YYYYMMDD_HHMMSS.mp4</span></li>
        </ul>`;
    }
  }

  function openExportDialog(batchId = "") {
    if (!state) return;
    const dialog = $("#exportDialog");
    if (!dialog) return;
    ui.exportDialogBatchId = batchId || null;
    ui.exportSaving = false;
    ui.exportBrowsing = false;
    const input = $("#exportDirInput");
    if (input) input.value = exportDirValue();
    const browse = $("#exportBrowseBtn");
    if (browse) {
      browse.disabled = false;
      browse.textContent = "浏览…";
    }
    renderExportDialog();
    if (!dialog.open) dialog.showModal();
    document.body.classList.add("dialog-open");
    window.setTimeout(() => {
      if (!input) return;
      input.focus();
      try { input.select(); } catch (_) { /* selection is optional */ }
    }, 80);
  }

  function syncBatchActionButtons() {
    $$('[data-action="export-batch"]').forEach((button) => {
      const batchId = button.dataset.id || "";
      const batch = findBatch(batchId);
      const busy = ui.exportingBatchId === batchId;
      const deleting = ui.deletingBatchId === batchId;
      const done = Number(batch?.counts?.done) || 0;
      button.disabled = busy || deleting || !done;
      button.classList.toggle("loading", busy);
      const label = button.querySelector("span");
      if (label) label.textContent = busy ? "导出中…" : "导出";
    });
    $$('[data-action="delete-batch"]').forEach((button) => {
      const batchId = button.dataset.id || "";
      const busy = ui.deletingBatchId === batchId;
      const exporting = ui.exportingBatchId === batchId;
      button.disabled = busy || exporting;
      button.classList.toggle("loading", busy);
      const label = button.querySelector("span");
      if (label) label.textContent = busy ? "删除中…" : "删除";
      button.title = exporting ? "正在导出，请稍候再删除" : "删除该批次的缓存记录与内部成片文件";
    });
  }

  async function runExport(batchId) {
    if (!findBatch(batchId)) return;
    if (ui.exportingBatchId) {
      toast("正在导出，请稍候…", "info");
      return;
    }
    ui.exportingBatchId = batchId;
    syncBatchActionButtons();
    try {
      const result = await api(`/api/batches/${encodeURIComponent(batchId)}/export`, { method: "POST", body: {} });
      const skipped = Number(result.not_ready) || 0;
      toast(
        `已导出 ${result.count} 条到 ${result.directory}${skipped ? `（另有 ${skipped} 条未完成，未导出）` : ""}`,
        "success",
        5600,
      );
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message || "导出失败，请重试。", "error", 6000);
    } finally {
      ui.exportingBatchId = null;
      syncBatchActionButtons();
    }
  }

  async function exportBatch(batchId) {
    const batch = findBatch(batchId);
    if (!batch) return;
    if (!exportableVariants(batchId).length) {
      toast("该批次还没有可导出的成片。", "error");
      return;
    }
    if (!exportDirValue()) {
      openExportDialog(batchId);
      return;
    }
    await runExport(batchId);
  }

  async function submitExportForm(event) {
    event.preventDefault();
    if (ui.exportSaving) return;
    const input = $("#exportDirInput");
    const raw = (input?.value || "").trim();
    if (!raw) {
      toast("请填写导出目录的完整路径。", "error");
      input?.focus();
      return;
    }
    const batchId = ui.exportDialogBatchId;
    ui.exportSaving = true;
    renderExportDialog();
    try {
      const saved = await api("/api/settings/export-dir", { method: "POST", body: { path: raw } });
      if (state?.app) state.app.export_dir = saved.export_dir;
      ui.exportSaving = false;
      renderSettingsEnv();
      renderOutputs();
      toast(`导出目录已保存：${saved.export_dir}`, "info", 3200);
      const dialog = $("#exportDialog");
      if (dialog?.open) dialog.close();
      if (batchId) await runExport(batchId);
      else await refresh({ silent: true });
    } catch (error) {
      ui.exportSaving = false;
      renderExportDialog();
      toast(error.message || "保存导出目录失败。", "error", 5600);
      input?.focus();
    }
  }

  async function browseExportDir() {
    if (ui.exportBrowsing) return;
    ui.exportBrowsing = true;
    const button = $("#exportBrowseBtn");
    if (button) {
      button.disabled = true;
      button.textContent = "选择中…";
    }
    try {
      const initial = ($("#exportDirInput")?.value || exportDirValue()).trim();
      const result = await api("/api/system/pick-export-dir", { method: "POST", body: { initial } });
      if (result.path) {
        const input = $("#exportDirInput");
        if (input) input.value = result.path;
        renderExportDialog();
      }
    } catch (error) {
      toast(error.message || "无法打开文件夹选择框，请直接粘贴路径。", "error", 5200);
    } finally {
      ui.exportBrowsing = false;
      if (button) {
        button.disabled = false;
        button.textContent = "浏览…";
      }
    }
  }

  async function openExportFolder() {
    try {
      await api("/api/system/open-export", { method: "POST" });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // ---------- preview / settings dialogs ----------
  function timelineHtml(variant) {
    const shots = [...(variant.plan?.shots || [])].sort((a, b) => a.index - b.index);
    if (!shots.length) return '<div class="batch-empty">暂无镜头。</div>';
    return shots.map((shot) => {
      const transition = shot.transition ? (TRANSITION_LABELS[shot.transition] || shot.transition) : "结尾";
      const detail = `${Number(shot.start).toFixed(1)}s→${(Number(shot.start) + Number(shot.src_len)).toFixed(1)}s · ${Number(shot.speed).toFixed(2)}x · ${transition}`;
      return `
        <div class="timeline-shot">
          <span class="timeline-index">${String(Number(shot.index) + 1).padStart(2, "0")}</span>
          <div class="timeline-main">
            <div class="timeline-source">${esc(shot.source_title || "原片")}</div>
            <div class="timeline-detail">${esc(detail)}</div>
          </div>
          <span class="timeline-time">${formatClock(shot.timeline_start)}</span>
        </div>`;
    }).join("");
  }

  function previewDetailsHtml(variant) {
    const plan = variant.plan || {};
    const metrics = variant.metrics || {};
    const shots = plan.shots || [];
    const sourceCount = metrics.source_count ?? new Set(shots.map((shot) => shot.source_id)).size;
    const stats = [
      [String(metrics.shot_count ?? plan.shot_count ?? shots.length), "镜头"],
      [String(sourceCount), "素材"],
      [variant.render_seconds != null ? `${variant.render_seconds}s` : "—", "渲染"],
    ];
    const chips = [
      `${variant.width || 1080} × ${variant.height || 1920}`,
      `${variant.fps || 30} fps`,
      formatClock(variant.duration),
      plan.preset_name || "",
      plan.band ? `同段取片 ${Number(plan.band.start).toFixed(1)}–${Number(plan.band.end).toFixed(1)}s` : "",
      formatSize(variant.filesize),
    ].filter(Boolean);
    const audioSource = plan.audio_source;
    let audioChip = "";
    if (audioSource?.title) audioChip = `<span class="audio-chip" title="随机匹配音源">♪ ${esc(audioSource.title)}</span>`;
    else if (plan.audio_mode === "mute") audioChip = "<span>无音轨</span>";
    else if (plan.audio_mode === "original" || plan.keep_audio) audioChip = "<span>素材原声</span>";
    return `
      <div>
        <h3 class="preview-title">${esc(variant.title)}</h3>
        <div class="preview-meta">${chips.map((chip) => `<span>${esc(chip)}</span>`).join("")}${audioChip}</div>
      </div>
      <div class="preview-actions">
        <a class="btn btn-primary btn-sm" href="${esc(variant.video_url)}?download=1">${ICONS.download} 下载 MP4</a>
        <a class="btn btn-ghost btn-sm" href="${esc(variant.manifest_url)}">${ICONS.report} 剪辑报告</a>
        <button class="btn btn-danger btn-sm" type="button" data-action="delete-variant" data-id="${esc(variant.id)}">删除</button>
      </div>
      <div class="preview-stats">
        ${stats.map(([value, label]) => `<div class="preview-stat"><strong>${esc(value)}</strong><span>${esc(label)}</span></div>`).join("")}
      </div>
      <div class="preview-section">
        <h3>时间线</h3>
        ${plan.band ? `<p class="timeline-band">同段取片 · 全部 ${shots.length} 个镜头都落在原片的 ${Number(plan.band.start).toFixed(1)}–${Number(plan.band.end).toFixed(1)}s 时段内${Number(plan.band.start) >= Number(plan.band.opening_guard || 0) - 0.001 ? "，已避开开头起手段，不会把多条原片的开头拼成一条成片。" : "；素材较紧，时段已尽量避开开头。"}</p>` : ""}
        <div class="timeline">${timelineHtml(variant)}</div>
      </div>
      <div class="manifest-note">
        <strong>合规留痕</strong>：素材已授权，仅用无水印源。<br>
        ${audioSource?.title ? `配乐：${esc(audioSource.title)}${audioSource.license ? ` · ${esc(audioSource.license)}` : ""} · 已写入报告。<br>` : ""}
        签名 ${esc(metrics.edit_signature || "—")} · ${esc(encoderLabel(variant.encoder))}${metrics.render_speed ? ` · ${esc(String(metrics.render_speed))}x 实时` : ""}
      </div>`;
  }

  function sourceKindLabel(source) {
    if (source.kind === "url") return source.watermark_free ? "TikTok 无水印源" : "TikTok 素材";
    if (source.kind === "local") return "本地原片";
    if (source.kind === "demo") return "示例素材";
    return "素材";
  }

  function formatFrameRate(value) {
    const fps = Number(value) || 0;
    if (!fps) return "";
    const rounded = Math.abs(fps - Math.round(fps)) < 0.01
      ? String(Math.round(fps))
      : fps.toFixed(2).replace(/\.?0+$/, "");
    return `${rounded} fps`;
  }

  function sourcePreviewDetailsHtml(source) {
    const resolution = source.width && source.height ? `${source.width}×${source.height}` : "—";
    const fps = formatFrameRate(source.fps);
    const chips = [
      sourceKindLabel(source),
      source.has_audio ? "有原声" : "无音轨",
      source.category_name || "未分类",
      formatSize(source.filesize),
    ].filter(Boolean);
    const stats = [
      [formatClock(source.duration), "时长"],
      [resolution, "分辨率"],
      [fps || "—", "帧率"],
    ];
    const origin = source.uploader ? `@${source.uploader}` : (source.kind === "url" ? "TikTok" : "本机");
    const facts = [
      ["分类", source.category_name || "未分类"],
      ["来源", origin],
      ["授权确认", formatDate(source.rights_confirmed_at) || "—"],
      ["入库时间", formatDate(source.created_at) || "—"],
    ];
    const sourceUrl = /^https?:\/\//i.test(String(source.origin_url || "")) ? source.origin_url : "";
    return `
      <div class="preview-meta">${chips.map((chip) => `<span>${esc(chip)}</span>`).join("")}</div>
      <div class="preview-stats">
        ${stats.map(([value, label]) => `<div class="preview-stat"><strong>${esc(value)}</strong><span>${esc(label)}</span></div>`).join("")}
      </div>
      <div class="preview-section">
        <h3>素材信息</h3>
        <div class="source-preview-facts">
          ${facts.map(([label, value]) => `<div><span>${esc(label)}</span><strong title="${esc(value)}">${esc(value)}</strong></div>`).join("")}
        </div>
      </div>
      ${sourceUrl ? `<div class="preview-actions"><a class="btn btn-ghost btn-sm" href="${esc(sourceUrl)}" target="_blank" rel="noopener noreferrer">查看来源 ↗</a></div>` : ""}
      <div class="manifest-note"><strong>原片预览</strong>：仅在本机播放，不修改原文件。</div>`;
  }

  function showSourcePreviewError() {
    const errorNode = $("#sourcePreviewError");
    if (!errorNode || !ui.sourcePreviewId) return;
    const code = $("#sourcePreviewVideo")?.error?.code;
    if (code === 4) {
      errorNode.textContent = "这段素材的格式或编码暂不支持浏览器预览，原文件仍可正常参与混剪。";
    } else if (code === 3) {
      errorNode.textContent = "这段素材解码失败，原文件仍可正常参与混剪。";
    } else {
      errorNode.textContent = "素材读取中断，请关闭预览后重试。";
    }
    errorNode.hidden = false;
  }

  function openSourcePreview(id) {
    const source = findSource(id);
    if (!source || source.status !== "ready" || !source.video_url) return;
    const dialog = $("#sourcePreviewDialog");
    const video = $("#sourcePreviewVideo");
    if (!dialog || !video) return;
    stopAudioPreview();
    ui.sourcePreviewId = id;
    $("#sourcePreviewTitle").textContent = source.title;
    const errorNode = $("#sourcePreviewError");
    if (errorNode) {
      errorNode.hidden = true;
      errorNode.textContent = "";
    }
    video.pause();
    video.poster = source.thumb_url || "";
    video.src = `${source.video_url}?t=${Date.now()}`;
    video.load();
    $("#sourcePreviewDetails").innerHTML = sourcePreviewDetailsHtml(source);
    if (!dialog.open) dialog.showModal();
    document.body.classList.add("dialog-open");
    const attempt = video.play();
    if (attempt?.catch) attempt.catch(() => { /* 用户仍可用原生控件手动播放 */ });
  }

  function openPreview(id) {
    const variant = findVariant(id);
    if (!variant || variant.status !== "done" || !variant.video_url) return;
    stopAudioPreview();
    const dialog = $("#previewDialog");
    ui.previewVariantId = id;
    $("#previewTitle").textContent = variant.title;
    const video = $("#previewVideo");
    video.pause();
    video.poster = variant.cover_url || "";
    video.src = `${variant.video_url}?t=${Date.now()}`;
    video.load();
    $("#previewDetails").innerHTML = previewDetailsHtml(variant);
    if (!dialog.open) dialog.showModal();
    document.body.classList.add("dialog-open");
  }

  function openSettings() {
    if (!state) return;
    closeAccountSwitcher();
    ui.editingAccountId = null;
    ui.editingAccountName = "";
    ui.editingAccountGroup = "";
    renderSettingsEnv();
    renderAccounts(true);
    const dialog = $("#settingsDialog");
    if (!dialog.open) dialog.showModal();
    document.body.classList.add("dialog-open");
    window.setTimeout(() => {
      const input = $("#accountHandleInput");
      if (input && !input.disabled) input.focus();
    }, 80);
  }

  // ---------- discovery selection ----------
  function toggleDiscovery(videoId) {
    const entry = state?.discovery?.entries?.find((item) => item.video_id === videoId);
    if (!entry) return;
    if (entry.library_status === "ready" || entry.library_status === "importing") return;
    if (ui.discoverySelected.has(videoId)) ui.discoverySelected.delete(videoId);
    else ui.discoverySelected.add(videoId);
    renderDiscovery();
  }

  function selectAllDiscovery() {
    const discovery = state?.discovery;
    if (!discovery) return;
    const selectable = discovery.entries.filter((entry) => entry.library_status !== "ready" && entry.library_status !== "importing");
    const allSelected = selectable.length > 0 && selectable.every((entry) => ui.discoverySelected.has(entry.video_id));
    ui.discoverySelected = allSelected ? new Set() : new Set(selectable.map((entry) => entry.video_id));
    renderDiscovery();
  }

  function clearDiscoverySelection() {
    ui.discoverySelected = new Set();
    renderDiscovery();
  }

  async function saveDiscoverySelection() {
    const discovery = state?.discovery;
    if (!discovery || ui.discoverySaving) return;
    const videoIds = Array.from(ui.discoverySelected);
    if (!videoIds.length) {
      toast("请先勾选视频。", "error");
      return;
    }
    if (!$("#rightsCheck").checked) {
      toast("请勾选授权确认。", "error");
      $("#rightsCheck").focus();
      $("#importBox").scrollIntoView({ behavior: "smooth", block: "center" });
      return;
    }
    ui.discoverySaving = true;
    renderDiscovery();
    try {
      const result = await api(`/api/discoveries/${encodeURIComponent(discovery.id)}/save`, {
        method: "POST",
        body: { video_ids: videoIds, category_id: ui.discoveryCategoryId || "", confirm: true },
      });
      const parts = [];
      if (result.created?.length) parts.push(`下载 ${result.created.length} 条`);
      if (result.retried?.length) parts.push(`重试 ${result.retried.length} 条`);
      if (result.skipped?.length) parts.push(`已在库 ${result.skipped.length} 条`);
      if (result.categorized?.length) parts.push(`更新分类 ${result.categorized.length} 条`);
      toast(parts.length ? `${parts.join("，")}。` : "所选视频已处理。");
      ui.discoverySelected = new Set();
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.discoverySaving = false;
      renderDiscovery();
    }
  }

  async function dismissDiscovery() {
    const discovery = state?.discovery;
    if (!discovery || ui.discoverySaving) return;
    try {
      await api(`/api/discoveries/${encodeURIComponent(discovery.id)}`, { method: "DELETE" });
      ui.discoveryId = null;
      ui.discoverySelected = new Set();
      ui.discoveryCategoryId = "";
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
    }
  }

  // ---------- style category selection and management ----------
  function selectMaterialCategory(categoryId) {
    if (!categoryId || selectedCategories()[0] === categoryId) return;
    ui.categoryIds = [categoryId];
    writePref("categoryIds", JSON.stringify(ui.categoryIds));
    renderCategoryControls();
    updateSummary();
  }

  function clearMaterialCategories() {
    ui.categoryIds = [];
    writePref("categoryIds", "[]");
    renderCategoryControls();
    updateSummary();
  }

  function setLibraryFilter(categoryId) {
    ui.libraryCategoryFilter = categoryId || "all";
    writePref("libraryCategoryFilter", ui.libraryCategoryFilter);
    ui.librarySelected = new Set();
    renderSources();
    renderCategoryControls();
  }

  function resetLibrarySelection() {
    ui.librarySelecting = false;
    ui.librarySelected = new Set();
    ui.libraryBatchCategoryId = "";
  }

  function toggleLibrarySelectionMode() {
    if (ui.libraryBatchBusy) return;
    if (ui.librarySelecting) {
      resetLibrarySelection();
    } else {
      ui.librarySelecting = true;
      ui.librarySelected = new Set();
      ui.libraryBatchCategoryId = "";
    }
    renderSources();
  }

  function toggleLibrarySelection(sourceId) {
    if (!ui.librarySelecting || ui.libraryBatchBusy) return;
    if (!findSource(sourceId)) return;
    if (ui.librarySelected.has(sourceId)) ui.librarySelected.delete(sourceId);
    else ui.librarySelected.add(sourceId);
    renderSources();
  }

  function toggleLibrarySelectAllVisible() {
    if (!ui.librarySelecting || ui.libraryBatchBusy) return;
    const visible = libraryVisibleSources();
    if (!visible.length) return;
    const allSelected = visible.every((source) => ui.librarySelected.has(source.id));
    if (allSelected) visible.forEach((source) => ui.librarySelected.delete(source.id));
    else visible.forEach((source) => ui.librarySelected.add(source.id));
    renderSources();
  }

  function clearLibrarySelection() {
    if (ui.libraryBatchBusy || !ui.librarySelected.size) return;
    ui.librarySelected = new Set();
    renderSources();
  }

  async function applyLibraryBatchCategory() {
    if (!state || ui.libraryBatchBusy) return;
    const sourceIds = Array.from(ui.librarySelected).filter((sourceId) => Boolean(findSource(sourceId)));
    if (!sourceIds.length) {
      toast("请先勾选素材。", "error");
      return;
    }
    const choice = ui.libraryBatchCategoryId || "";
    if (!choice) {
      toast("请选择目标分类。", "error");
      $("#libraryBatchCategory")?.focus();
      return;
    }
    if (choice !== "__uncategorized__" && !findCategory(choice)) {
      toast("分类不存在，请重选。", "error");
      return;
    }
    const categoryId = choice === "__uncategorized__" ? "" : choice;
    const category = categoryId ? findCategory(categoryId) : null;
    const scope = state.settings.active_account_id || "";
    ui.libraryBatchBusy = true;
    ui.libraryCategoryBusy = true;
    renderSources();
    try {
      const result = await api("/api/sources/category", {
        method: "PUT",
        body: { source_ids: sourceIds, category_id: categoryId },
      });
      if ((state?.settings?.active_account_id || "") !== scope) return;
      const updated = Number(result.updated) || sourceIds.length;
      const changed = Number(result.changed) || 0;
      const targetName = category ? `「${category.name}」` : "「未分类」";
      if (changed > 0) {
        const skipped = updated - changed;
        toast(`已将 ${changed} 条${categoryId ? "归入" : "移回"}${targetName}${skipped > 0 ? `，${skipped} 条未变` : ""}。`);
      } else {
        toast(`${updated} 条已在${targetName}。`, "info");
      }
      resetLibrarySelection();
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
      await refresh({ silent: true });
    } finally {
      ui.libraryBatchBusy = false;
      ui.libraryCategoryBusy = false;
      if (state) renderSources();
    }
  }

  async function changeSourceCategory(sourceId, categoryId) {
    if (ui.libraryCategoryBusy) return;
    const source = findSource(sourceId);
    if (!source) return;
    ui.libraryCategoryBusy = true;
    renderSources();
    try {
      await api(`/api/sources/${encodeURIComponent(sourceId)}/category`, {
        method: "PUT",
        body: { category_id: categoryId || "" },
      });
      const category = categoryId ? findCategory(categoryId) : null;
      toast(category ? `已归入「${category.name}」。` : "已移回未分类。", "info", 2600);
      await refresh({ silent: true });
    } catch (error) {
      toast(error.message, "error");
      renderSources();
      renderCategoryControls();
    } finally {
      ui.libraryCategoryBusy = false;
      if (state) renderSources();
    }
  }

  function resetCategoryForm() {
    if (!state) return;
    const colors = state.limits.category_colors || ["#c8ff4d"];
    ui.editingCategoryId = null;
    ui.categoryColor = colors[(state.categories?.length || 0) % colors.length] || colors[0];
    const input = $("#categoryNameInput");
    if (input) input.value = "";
  }

  function beginCategoryEdit(categoryId) {
    const category = findCategory(categoryId);
    if (!category) {
      toast("分类不存在，请刷新重试。", "error");
      return false;
    }
    ui.editingCategoryId = category.id;
    ui.categoryColor = category.color;
    const input = $("#categoryNameInput");
    if (input) {
      input.value = category.name;
      input.focus();
      input.select();
    }
    renderCategoryDialog();
    return true;
  }

  function openCategoryDialog(editId = "", returnTo = "") {
    if (!state) return;
    ui.categoryReturn = returnTo || "";
    if (editId) beginCategoryEdit(editId);
    else resetCategoryForm();
    renderCategoryDialog();
    const dialog = $("#categoryDialog");
    if (!dialog.open) dialog.showModal();
    document.body.classList.add("dialog-open");
    window.setTimeout(() => {
      const input = $("#categoryNameInput");
      if (input) input.focus();
    }, 80);
  }

  function cancelCategoryEdit() {
    resetCategoryForm();
    renderCategoryDialog();
    window.setTimeout(() => $("#categoryNameInput")?.focus(), 40);
  }

  async function submitCategoryForm(event) {
    event.preventDefault();
    if (!state || ui.categoryBusy) return;
    const input = $("#categoryNameInput");
    const name = String(input?.value || "").trim();
    if (!name) {
      toast("请填写分类名称。", "error");
      input?.focus();
      return;
    }
    const editingId = ui.editingCategoryId;
    const button = $("#categorySubmitBtn");
    ui.categoryBusy = true;
    if (button) button.disabled = true;
    try {
      const result = editingId
        ? await api(`/api/categories/${encodeURIComponent(editingId)}`, {
            method: "PUT",
            body: { name, color: ui.categoryColor || "" },
          })
        : await api("/api/categories", {
            method: "POST",
            body: { name, color: ui.categoryColor || "" },
          });
      const category = result.category;
      const wasEditing = Boolean(editingId);
      const returnTo = ui.categoryReturn;
      if (returnTo === "discovery") ui.discoveryCategoryId = category.id;
      if (returnTo === "library-batch") ui.libraryBatchCategoryId = category.id;
      toast(wasEditing ? `已更新「${category.name}」。` : `已新建「${category.name}」。`);
      resetCategoryForm();
      await refresh({ silent: true });
      if (returnTo === "discovery" || returnTo === "library-batch") {
        const dialog = $("#categoryDialog");
        if (dialog?.open) dialog.close();
      } else {
        renderCategoryDialog();
        window.setTimeout(() => $("#categoryNameInput")?.focus(), 60);
      }
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.categoryBusy = false;
      if (button) button.disabled = false;
    }
  }

  function pickCategoryColor(color) {
    if (!color) return;
    ui.categoryColor = color;
    renderCategoryDialog();
  }

  async function deleteCategory(categoryId) {
    const category = findCategory(categoryId);
    if (!category || ui.categoryBusy) return;
    const count = Number(category.source_count || 0);
    const message = count
      ? `删除分类「${category.name}」？\n${count} 条素材将移回未分类。`
      : `删除分类「${category.name}」？`;
    if (!window.confirm(message)) return;
    ui.categoryBusy = true;
    try {
      const result = await api(`/api/categories/${encodeURIComponent(categoryId)}`, { method: "DELETE" });
      if (ui.editingCategoryId === categoryId) resetCategoryForm();
      if (ui.discoveryCategoryId === categoryId) ui.discoveryCategoryId = "";
      if (ui.libraryBatchCategoryId === categoryId) ui.libraryBatchCategoryId = "";
      toast(result.detached ? `分类已删除，${result.detached} 条移回未分类。` : "已删除分类。", "info");
      await refresh({ silent: true });
      renderCategoryDialog();
    } catch (error) {
      toast(error.message, "error");
    } finally {
      ui.categoryBusy = false;
    }
  }

  // ---------- event wiring ----------
  function bindEvents() {
    document.addEventListener("click", async (event) => {
      if (
        ui.accountSwitcherOpen
        && !event.target.closest("#accountSwitcher")
        && !event.target.closest("#accountBtn")
        && !event.target.closest('[data-action="toggle-account-switcher"]')
        && !event.target.closest("#categorySelectMenu")
      ) {
        closeAccountSwitcher();
      }
      const nav = event.target.closest("[data-nav]");
      if (nav) {
        setView(nav.dataset.nav);
        return;
      }
      const close = event.target.closest("[data-close-dialog]");
      if (close) {
        close.closest("dialog")?.close();
        return;
      }
      const selectCard = event.target.closest("#sourceGridLibrary .source-card.selectable");
      if (selectCard && !event.target.closest("button, select, a, input, label")) {
        toggleLibrarySelection(selectCard.dataset.sourceId || "");
        return;
      }
      const target = event.target.closest("[data-action]");
      if (!target) return;
      const action = target.dataset.action;
      const id = target.dataset.id || "";
      try {
        switch (action) {
          case "select-preset":
            ui.preset = target.dataset.preset || ui.preset;
            syncAfterUiChange();
            break;
          case "set-target":
            ui.target = Number(target.dataset.target) || ui.target;
            syncAfterUiChange();
            break;
          case "toggle-discovery":
            toggleDiscovery(target.dataset.videoId || "");
            break;
          case "discovery-select-all":
            selectAllDiscovery();
            break;
          case "discovery-clear":
            clearDiscoverySelection();
            break;
          case "save-discovery":
            await saveDiscoverySelection();
            break;
          case "dismiss-discovery":
            await dismissDiscovery();
            break;
          case "clear-material-categories":
            clearMaterialCategories();
            break;
          case "select-material-category":
            selectMaterialCategory(target.dataset.category || "");
            break;
          case "filter-library":
            setLibraryFilter(target.dataset.category || "all");
            break;
          case "toggle-library-select-mode":
            toggleLibrarySelectionMode();
            break;
          case "toggle-library-select":
            toggleLibrarySelection(id);
            break;
          case "library-select-all-visible":
            toggleLibrarySelectAllVisible();
            break;
          case "library-clear-selection":
            clearLibrarySelection();
            break;
          case "new-library-batch-category":
            openCategoryDialog("", "library-batch");
            break;
          case "apply-library-batch-category":
            await applyLibraryBatchCategory();
            break;
          case "open-category-dialog":
            openCategoryDialog();
            break;
          case "new-discovery-category":
            openCategoryDialog("", "discovery");
            break;
          case "pick-category-color":
            pickCategoryColor(target.dataset.color || "");
            break;
          case "edit-category":
            beginCategoryEdit(id);
            break;
          case "delete-category":
            await deleteCategory(id);
            break;
          case "load-demo":
            await loadDemo();
            break;
          case "focus-url":
            focusUrl();
            break;
          case "toggle-studio-sources":
            toggleStudioSources();
            break;
          case "delete-source":
            await deleteSource(id);
            break;
          case "retry-source":
            await retrySource(id);
            break;
          case "play-source":
            openSourcePreview(id);
            break;
          case "preview-variant":
            openPreview(id);
            break;
          case "download-variant": {
            const variant = findVariant(id);
            if (variant?.video_url) window.location.href = `${variant.video_url}?download=1`;
            break;
          }
          case "manifest-variant": {
            const variant = findVariant(id);
            if (variant?.manifest_url) window.location.href = variant.manifest_url;
            break;
          }
          case "delete-variant":
            await deleteVariant(id);
            break;
          case "cancel-batch":
            await cancelBatch(id);
            break;
          case "rerun-batch":
            await rerunBatch(id);
            break;
          case "export-batch":
            await exportBatch(id);
            break;
          case "delete-batch":
            await deleteBatch(id);
            break;
          case "play-audio":
            playAudioTrack(id);
            break;
          case "rename-audio":
            await renameAudioTrack(id);
            break;
          case "delete-audio":
            await deleteAudioTrack(id);
            break;
          case "pick-audio":
            pickAudio();
            break;
          case "focus-audio-url":
            focusAudioUrl();
            break;
          case "open-accounts":
            openSettings();
            break;
          case "open-settings":
            openSettings();
            break;
          case "clear-switcher-search":
            clearSwitcherSearch();
            break;
          case "toggle-account-switcher":
            toggleAccountSwitcher(target);
            break;
          case "switch-account":
            await activateAccount(id);
            break;
          case "activate-account":
            await activateAccount(id);
            break;
          case "delete-account":
            await deleteAccount(id);
            break;
          case "edit-account":
            beginEditAccount(id);
            break;
          case "save-account-edit":
            await saveAccountEdit(id);
            break;
          case "cancel-account-edit":
            cancelEditAccount();
            break;
          default:
            break;
        }
      } catch (error) {
        console.error(error);
        toast(error.message || "操作失败。", "error");
      }
    });

    $("#categoryForm").addEventListener("submit", submitCategoryForm);
    $("#categoryCancelEditBtn").addEventListener("click", cancelCategoryEdit);

    $("#bindForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const ok = await addAccount($("#bindHandle").value);
      if (ok) $("#bindHandle").value = "";
    });
    $("#accountBtn").addEventListener("click", () => {
      if (state) toggleAccountSwitcher($("#accountBtn"));
    });
    $("#accountAddForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      const handleInput = $("#accountHandleInput");
      const nameInput = $("#accountNameInput");
      const groupInput = $("#accountGroupInput");
      const ok = await addAccount(handleInput.value, nameInput.value, groupInput?.value || "");
      if (ok) {
        handleInput.value = "";
        nameInput.value = "";
        if (groupInput) groupInput.value = "";
        handleInput.focus();
      }
    });
    $("#accountList").addEventListener("input", (event) => {
      if (event.target.matches("[data-account-edit-input]")) {
        ui.editingAccountName = event.target.value;
      } else if (event.target.matches("[data-account-edit-group-input]")) {
        ui.editingAccountGroup = event.target.value;
      }
    });
    $("#accountList").addEventListener("keydown", async (event) => {
      if (!event.target.matches("[data-account-edit-input], [data-account-edit-group-input]")) return;
      if (event.key === "Enter") {
        event.preventDefault();
        await saveAccountEdit(ui.editingAccountId);
      } else if (event.key === "Escape") {
        event.preventDefault();
        cancelEditAccount();
      }
    });
    const switcherSearch = $("#switcherSearchInput");
    switcherSearch.addEventListener("input", () => {
      ui.accountSwitcherQuery = switcherSearch.value.slice(0, 80);
      renderAccountSwitcher();
    });
    switcherSearch.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && ui.accountSwitcherQuery) {
        event.preventDefault();
        event.stopPropagation();
        clearSwitcherSearch();
        return;
      }
      if (event.key !== "ArrowDown") return;
      const rows = $$(".switcher-row:not(:disabled)", $("#accountSwitcherList"));
      if (!rows.length) return;
      event.preventDefault();
      rows[0].focus({ preventScroll: true });
    });
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || !ui.accountSwitcherOpen || event.defaultPrevented) return;
      closeAccountSwitcher();
      $("#accountBtn")?.focus({ preventScroll: true });
    });
    $("#accountSwitcher").addEventListener("keydown", (event) => {
      if (event.target.closest("input, textarea, [data-category-select]")) return;
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const rows = $$(".switcher-row:not(:disabled)", $("#accountSwitcherList"));
      if (!rows.length) return;
      event.preventDefault();
      const current = rows.indexOf(document.activeElement);
      let next = current;
      if (event.key === "Home") next = 0;
      else if (event.key === "End") next = rows.length - 1;
      else if (event.key === "ArrowDown") next = (current + 1 + rows.length) % rows.length;
      else next = (current - 1 + rows.length) % rows.length;
      rows[next].focus();
    });
    window.addEventListener("resize", () => {
      if (ui.audioModeOpen) closeAudioModeMenu();
      if (activeCategorySelect) closeCategorySelect();
      if (ui.accountSwitcherOpen) positionAccountSwitcher();
    });
    window.addEventListener("scroll", (event) => {
      if (ui.audioModeOpen) closeAudioModeMenu();
      if (activeCategorySelect) {
        const categoryMenu = $("#categorySelectMenu");
        if (!(categoryMenu && event.target instanceof Node && categoryMenu.contains(event.target))) {
          closeCategorySelect();
        }
      }
      if (!ui.accountSwitcherOpen) return;
      const menu = $("#accountSwitcher");
      const customMenu = $("#categorySelectMenu");
      if (menu && event.target instanceof Node
        && (menu.contains(event.target) || customMenu?.contains(event.target))) return;
      closeAccountSwitcher();
    }, true);
    $("#heroAddBtn").addEventListener("click", focusUrl);
    $("#heroDemoBtn").addEventListener("click", loadDemo);
    $("#urlSubmitBtn").addEventListener("click", submitUrls);
    $("#renderBtn").addEventListener("click", submitRender);
    $("#openOutputBtn").addEventListener("click", openOutputFolder);
    $("#openOutputBtn2").addEventListener("click", openOutputFolder);
    $("#settingsOpenOutput").addEventListener("click", openOutputFolder);
    $("#settingsOpenExport").addEventListener("click", openExportFolder);
    $("#settingsChangeExport").addEventListener("click", () => {
      const settings = $("#settingsDialog");
      if (settings?.open) settings.close();
      openExportDialog();
    });
    $("#exportForm").addEventListener("submit", submitExportForm);
    $("#exportBrowseBtn").addEventListener("click", browseExportDir);
    $("#exportDirInput").addEventListener("input", () => {
      if (!ui.exportSaving) renderExportDialog();
    });

    $("#localImportBtn").addEventListener("click", () => {
      if (!$("#rightsCheck").checked) {
        toast("请勾选授权确认。", "error");
        $("#rightsCheck").focus();
        return;
      }
      $("#fileInput").click();
    });
    $("#fileInput").addEventListener("change", async (event) => {
      const files = event.target.files;
      await uploadFiles(files);
      event.target.value = "";
    });

    const pickAudio = () => {
      if (!$("#audioRightsCheck").checked) {
        toast("请勾选音源授权确认。", "error");
        $("#audioRightsCheck").focus();
        return;
      }
      $("#audioFileInput").click();
    };
    $("#audioUploadBtn")?.addEventListener("click", pickAudio);
    $("#audioPickBtn").addEventListener("click", pickAudio);
    $("#audioFileInput").addEventListener("change", async (event) => {
      const files = event.target.files;
      await uploadAudioFiles(files);
      event.target.value = "";
    });
    $("#audioUrlForm").addEventListener("submit", async (event) => {
      event.preventDefault();
      await importAudioFromUrl();
    });
    $("#audioUrlInput").addEventListener("input", () => {
      if (!ui.importingAudioUrl) setAudioUrlStatus();
    });
    $("#audioUrlFocusBtn")?.addEventListener("click", focusAudioUrl);
    $("#audioScanBtn").addEventListener("click", scanAudioLibrary);
    const audioImportBox = $("#audioImportBox");
    let audioDragDepth = 0;
    audioImportBox.addEventListener("dragenter", (event) => {
      event.preventDefault();
      audioDragDepth += 1;
      audioImportBox.classList.add("drag-over");
    });
    audioImportBox.addEventListener("dragover", (event) => { event.preventDefault(); });
    audioImportBox.addEventListener("dragleave", () => {
      audioDragDepth = Math.max(0, audioDragDepth - 1);
      if (!audioDragDepth) audioImportBox.classList.remove("drag-over");
    });
    audioImportBox.addEventListener("drop", async (event) => {
      event.preventDefault();
      audioDragDepth = 0;
      audioImportBox.classList.remove("drag-over");
      if (event.dataTransfer?.files?.length) await uploadAudioFiles(event.dataTransfer.files);
    });
    const audioPreview = $("#audioPreview");
    audioPreview.addEventListener("ended", () => {
      ui.audioPlayingId = null;
      refreshAudioButtons();
    });
    audioPreview.addEventListener("error", () => {
      if (!ui.audioPlayingId) return;
      stopAudioPreview();
      toast("播放失败，请重试。", "error");
    });
    $("#sourcePreviewVideo").addEventListener("error", showSourcePreviewError);

    $("#countMinus").addEventListener("click", () => {
      ui.count = Math.max(1, ui.count - 1);
      syncAfterUiChange();
    });
    $("#countPlus").addEventListener("click", () => {
      ui.count = Math.min(state?.limits.max_count || 6, ui.count + 1);
      syncAfterUiChange();
    });
    $("#materialCategoryChips").addEventListener("keydown", (event) => {
      if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(event.key)) return;
      const radios = $$('[role="radio"]', $("#materialCategoryChips"));
      if (!radios.length) return;
      event.preventDefault();
      let index = radios.indexOf(event.target.closest('[role="radio"]'));
      if (event.key === "Home") index = 0;
      else if (event.key === "End") index = radios.length - 1;
      else {
        const step = event.key === "ArrowLeft" || event.key === "ArrowUp" ? -1 : 1;
        index = (Math.max(0, index) + step + radios.length) % radios.length;
      }
      radios[index].click();
      window.requestAnimationFrame(() => $("#materialCategoryChips [tabindex='0']")?.focus());
    });
    const audioModeBtn = $("#audioModeBtn");
    const audioModeMenu = $("#audioModeMenu");
    audioModeBtn.addEventListener("click", () => {
      if (ui.audioModeOpen) closeAudioModeMenu();
      else openAudioModeMenu();
    });
    audioModeBtn.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (!ui.audioModeOpen) openAudioModeMenu({ focusLast: event.key === "ArrowUp" });
      } else if (event.key === "Escape" && ui.audioModeOpen) {
        event.preventDefault();
        closeAudioModeMenu({ focusTrigger: true });
      }
    });
    audioModeMenu.addEventListener("click", (event) => {
      const option = event.target.closest('[role="option"]');
      if (!option || option.disabled || !AUDIO_MODE_LABELS[option.dataset.value]) return;
      ui.audioMode = option.dataset.value;
      ui.audioModeExplicit = true;
      syncAfterUiChange();
      closeAudioModeMenu({ focusTrigger: true });
    });
    audioModeMenu.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        focusAudioModeOption(event.key === "ArrowDown" ? 1 : -1);
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        const options = audioModeOptions().filter((option) => !option.disabled);
        const target = event.key === "Home" ? options[0] : options[options.length - 1];
        target?.focus({ preventScroll: true });
      } else if (event.key === "Escape") {
        event.preventDefault();
        closeAudioModeMenu({ focusTrigger: true });
      } else if (event.key === "Tab") {
        closeAudioModeMenu();
      }
    });
    document.addEventListener("click", (event) => {
      if (ui.audioModeOpen && !event.target.closest(".audio-picker")) closeAudioModeMenu();
    });
    const categoryMenu = $("#categorySelectMenu");
    categoryMenu.addEventListener("click", async (event) => {
      event.stopPropagation();
      const option = event.target.closest('[role="option"]');
      if (!option) return;
      await selectCategoryOption(option);
    });
    categoryMenu.addEventListener("keydown", (event) => {
      if (!activeCategorySelect) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        moveCategorySelectFocus(event.key === "ArrowDown" ? 1 : -1);
      } else if (event.key === "Home" || event.key === "End") {
        event.preventDefault();
        const options = $$('#categorySelectMenu [role="option"]').filter((option) => !option.disabled);
        const target = event.key === "Home" ? options[0] : options[options.length - 1];
        target?.focus({ preventScroll: true });
      } else if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        const option = event.target.closest('[role="option"]');
        if (option) selectCategoryOption(option);
      } else if (event.key === "Escape") {
        event.preventDefault();
        closeCategorySelect({ focusTrigger: true });
      } else if (event.key === "Tab") {
        closeCategorySelect({ focusTrigger: true });
      }
    });
    document.addEventListener("click", (event) => {
      if (!(event.target instanceof Element)) return;
      const trigger = event.target.closest("[data-category-select]");
      if (trigger) {
        if (activeCategorySelect?.trigger === trigger) closeCategorySelect({ focusTrigger: true });
        else openCategorySelectMenu(trigger);
        return;
      }
      if (activeCategorySelect && !event.target.closest("#categorySelectMenu")) closeCategorySelect();
    });
    document.addEventListener("keydown", (event) => {
      if (!(event.target instanceof Element)) return;
      const trigger = event.target.closest("[data-category-select]");
      if (!trigger) return;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        if (activeCategorySelect?.trigger === trigger) {
          const options = $$('#categorySelectMenu [role="option"]').filter((option) => !option.disabled);
          const target = event.key === "ArrowDown" ? options[0] : options[options.length - 1];
          target?.focus({ preventScroll: true });
        } else {
          openCategorySelectMenu(trigger, { focusLast: event.key === "ArrowUp" });
        }
      } else if (event.key === "Escape" && activeCategorySelect?.trigger === trigger) {
        event.preventDefault();
        closeCategorySelect({ focusTrigger: true });
      }
    });
    $("#urlInput").addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") submitUrls();
    });

    const importBox = $("#importBox");
    let dragDepth = 0;
    importBox.addEventListener("dragenter", (event) => {
      event.preventDefault();
      dragDepth += 1;
      importBox.classList.add("drag-over");
    });
    importBox.addEventListener("dragover", (event) => { event.preventDefault(); });
    importBox.addEventListener("dragleave", () => {
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) importBox.classList.remove("drag-over");
    });
    importBox.addEventListener("drop", async (event) => {
      event.preventDefault();
      dragDepth = 0;
      importBox.classList.remove("drag-over");
      if (event.dataTransfer?.files?.length) await uploadFiles(event.dataTransfer.files);
    });

    for (const dialog of $$("dialog.dialog")) {
      dialog.addEventListener("click", (event) => {
        if (event.target !== dialog) return;
        const rect = dialog.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) {
          dialog.close();
        }
      });
      dialog.addEventListener("close", () => {
        if (dialog.id === "previewDialog") {
          const video = $("#previewVideo");
          video.pause();
          video.removeAttribute("src");
          video.load();
          ui.previewVariantId = null;
        }
        if (dialog.id === "sourcePreviewDialog") {
          ui.sourcePreviewId = null;
          const video = $("#sourcePreviewVideo");
          video.pause();
          video.removeAttribute("src");
          video.load();
          const errorNode = $("#sourcePreviewError");
          if (errorNode) {
            errorNode.hidden = true;
            errorNode.textContent = "";
          }
        }
        if (dialog.id === "settingsDialog") {
          ui.editingAccountId = null;
          ui.editingAccountName = "";
          ui.editingAccountGroup = "";
        }
        if (dialog.id === "exportDialog") {
          ui.exportDialogBatchId = null;
          ui.exportSaving = false;
          ui.exportBrowsing = false;
        }
        if (dialog.id === "categoryDialog") {
          ui.editingCategoryId = null;
          ui.categoryReturn = "";
          ui.categoryColor = "";
        }
        document.body.classList.toggle("dialog-open", $$("dialog.dialog[open]").length > 0);
      });
    }
  }

  function renderInitialControls() {
  }

  async function init() {
    bindEvents();
    renderInitialControls();
    setView(ui.view, false);
    try {
      await refresh({ silent: false });
    } catch (_) { /* refresh already reports */ }
    window.setTimeout(() => $("#loadingScreen").classList.add("hide"), 180);
  }

  init();
})();
