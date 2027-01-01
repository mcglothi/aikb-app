/* AIKB 2.0 Focus Window — Format 3 UI
 * Reuses helpers from record_owner.js and backup_window.js.
 * Security rule: NEVER insert memory, suggestion, scope, assistant, or API text via innerHTML.
 * Always use textContent.
 */
(function () {
  "use strict";

  const ICONS = {
    menu: [["path", { d: "M4 6h16M4 12h16M4 18h16" }]],
    pin: [["path", { d: "M9 4h6l-1 6 3 3H7l3-3zM12 13v7" }]],
    inbox: [["path", { d: "M3 13l3-8h12l3 8v6H3zM3 13h5l2 3h4l2-3h5" }]],
    msg: [["path", { d: "M4 6h16v12H4zM4 7l8 6 8-6" }]],
    meld: [["circle", { cx: "9", cy: "12", r: "6" }], ["circle", { cx: "15", cy: "12", r: "6" }]],
    past: [["circle", { cx: "12", cy: "12", r: "8.5" }], ["path", { d: "M12 7v5l3.5 2" }]],
    mem: [["path", { d: "M5 4h14v16H5zM9 8h6M9 12h6" }]],
    note: [["path", { d: "M3 6h7l2 2h9v11H3zM7 12h10M7 15h6" }]],
    bot: [["rect", { x: "4", y: "8", width: "16", height: "11", rx: "3" }], ["path", { d: "M12 8V4M9 13v1M15 13v1" }]],
    sync: [["path", { d: "M20 11a8 8 0 0 0-14-5L3 9M4 13a8 8 0 0 0 14 5l3-3M3 4v5h5M21 20v-5h-5" }]],
    set: [["path", { d: "M4 7h10M18 7h2M4 17h2M10 17h10" }], ["circle", { cx: "16", cy: "7", r: "2" }], ["circle", { cx: "8", cy: "17", r: "2" }]],
    feedback: [["path", { d: "M4 4h16v12H9l-5 4zM8 8h8M8 12h5" }]],
    help: [["circle", { cx: "12", cy: "12", r: "9" }], ["path", { d: "M9.5 9.5a2.5 2.5 0 0 1 4.8.8c0 1.6-2.3 2-2.3 3.4M12 17h.01" }]],
    chevron: [["path", { d: "M9 5l7 7-7 7" }]],
    back: [["path", { d: "M15 5l-7 7 7 7" }]],
    wide: [["path", { d: "M8 8l-4 4 4 4M16 8l4 4-4 4M4 12h16" }]],
    plus: [["path", { d: "M12 5v14M5 12h14" }]],
    refresh: [["path", { d: "M20 12a8 8 0 1 1-2.3-5.6L20 9M20 4v5h-5" }]],
    down: [["path", { d: "M12 4v11M7 11l5 5 5-5M5 20h14" }]],
  };

  function iconSvg(name) {
    const NS = "http://www.w3.org/2000/svg";
    const s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 24 24");
    s.setAttribute("aria-hidden", "true");
    for (const [tag, attrs] of ICONS[name] || []) {
      const node = document.createElementNS(NS, tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      s.appendChild(node);
    }
    return s;
  }

  /** The browser's own append and replaceChildren write the word "null" for a part that is left out. */
  const kept = (nodes) => nodes.filter((n) => n !== null && n !== undefined && n !== false);
  function put(node, ...nodes) { node.append(...kept(nodes)); }
  function fill(node, ...nodes) { node.replaceChildren(...kept(nodes)); }

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    if (props) {
      for (const [k, v] of Object.entries(props)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === "on") node.addEventListener("click", v);
        else if (k === "cls") node.className = v;
        else if (k === "text") node.textContent = v;
        else if (k in node && typeof v !== "string") node[k] = v;
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child === null || child === undefined || child === false) continue;
      if (typeof child === "string") node.appendChild(document.createTextNode(child));
      else node.appendChild(child);
    }
    return node;
  }

  function $(id) {
    return document.getElementById(id);
  }

  // Application state
  const macKeys = /Mac/.test(navigator.platform);
  const SAVE_KEYS = macKeys ? "⌘↵" : "Ctrl ↵";
  let STATE = null;
  let records = {
    status: "ok",
    inbox: [],
    memories: [],
    unfinished: [],
    rejections: [],
    scopes: [],
    readers: {},
    warnings: {},
    active_count: 0,
    needs_review: 0,
    next_page: null,
  };
  let view = "mem"; // "inbox" | "mem" | "note" | "bot" | "sync" | "set" | "help"
  let inboxAt = 0;
  let savedSelected = null;
  let memorySelected = null;
  let inboxSelected = null;
  let inboxReturn = null;
  const inboxLater = new Set();
  let memoryListKey = "";
  const memoryKey = () => JSON.stringify([searchQuery, scopeFilter, showDeleted, sorts.mem.value, tagFilter]);
  let listAt = 0;
  let openMemory = null; // memory object currently open in reader/editor
  let noteList = { notes: [], found: 0, next: null, total: 0, guides: 0, folders: [] };
  let noteGuides = null; // files that came with 1.x, when they are shown
  let noteQuery = "", noteFolder = null, noteAt = 0, noteAsk = 0;
  let foldedNotes = new Set();
  let foldAllNotes = false, foldWorkspace;
  let openNote = null; // the note that is read
  let editing = false;
  let settlingCustom = null; // {memory, scope, tips, start}: writing what settles a disagreement, from one version or from nothing
  let adding = false;
  let addPasteMode = false;
  let addScopeValue = "personal";
  let addProjectValue = "";
  let scopeFilter = "";
  let tagFilter = "";
  let searchQuery = "";
  let showDeleted = false;
  let pinned = false;
  let wide = false;
  let shownFact = ""; // "" | "who" | "src" | "scope" | "hist"
  let singleKeyShortcuts = true;
  // Every action the person can put on a key, and what each preset gives it. "mod" is Cmd on a Mac, Ctrl elsewhere.
  const KEY_ACTIONS = [
    ["next", "Next in the list"], ["prev", "Previous in the list"], ["open", "Open"], ["search", "Search"], ["add", "Add a memory"],
    ["edit", "Edit"], ["labels", "Tags and scopes"], ["undo", "Undo the last change"],
    ["approve", "Inbox: approve"], ["reject", "Inbox: reject"], ["later", "Inbox: later"],
    ["back", "Back"], ["forward", "Forward"],
  ];
  const HISTORY_KEYS = macKeys ? { back: "mod+[", forward: "mod+]" } : { back: "alt+arrowleft", forward: "alt+arrowright" };
  const KEY_PRESETS = {
    aikb: ["AIKB", { next: "j", prev: "k", open: "enter", search: "/", add: "n", edit: "e", labels: "t", undo: "z", approve: "a", reject: "r", later: "l", ...HISTORY_KEYS }],
    vim: ["Vim", { next: "j", prev: "k", open: "enter", search: "/", add: "o", edit: "i", labels: "t", undo: "u", approve: "a", reject: "x", later: "l", back: "ctrl+o", forward: "ctrl+i" }],
    vscode: ["VS Code", { next: "arrowdown", prev: "arrowup", open: "enter", search: "mod+f", add: "mod+n", edit: "f2", labels: "mod+t", undo: "mod+z", approve: "a", reject: "r", later: "l", back: macKeys ? "ctrl+-" : "alt+arrowleft", forward: macKeys ? "ctrl+shift+_" : "alt+arrowright" }],
    nano: ["nano", { next: "ctrl+n", prev: "ctrl+p", open: "enter", search: "ctrl+w", add: "ctrl+o", edit: "ctrl+r", labels: "ctrl+t", undo: "alt+u", approve: "a", reject: "r", later: "l", ...HISTORY_KEYS }],
    emacs: ["Emacs", { next: "ctrl+n", prev: "ctrl+p", open: "enter", search: "ctrl+s", add: "ctrl+o", edit: "ctrl+e", labels: "ctrl+t", undo: "ctrl+/", approve: "a", reject: "r", later: "l", ...HISTORY_KEYS }],
  };
  // Copy, paste, quit and the like keep their usual meaning. Esc always goes back, Tab moves on.
  const RESERVED_KEYS = new Set([...["a", "c", "v", "x", "q", "enter", "tab", "space", ...(macKeys ? ["h", "m", "w", ","] : [])].map(k => "mod+" + k), "escape", "tab", "space", "backspace", "delete", "shift+tab"].map(plainCombo));
  let keyPreset = "aikb", ownKeys = {}, keyOf = {}, actionOf = new Map();

  function plainCombo(combo) {
    return combo && combo.replace(/^mod\+/, macKeys ? "cmd+" : "ctrl+");
  }

  /** What was pressed, such as "ctrl+w" or "j". Empty for a modifier on its own. */
  function comboOf(e) {
    let key = e.key === " " ? "space" : (e.key || "").toLowerCase();
    if (!key || ["shift", "control", "alt", "meta", "dead", "process", "capslock", "altgraph"].includes(key) && !(key === "dead" && e.altKey)) return "";
    if (e.altKey && /^(Key|Digit)/.test(e.code || "")) key = e.code.replace(/^(Key|Digit)/, "").toLowerCase();  // Option types a special letter on a Mac
    const named = key.length > 1 || e.ctrlKey || e.metaKey || e.altKey;
    return (e.ctrlKey ? "ctrl+" : "") + (e.altKey ? "alt+" : "") + (e.shiftKey && named ? "shift+" : "") + (e.metaKey ? "cmd+" : "") + key;
  }

  function comboWords(combo) {
    if (!combo) return "";
    const names = macKeys ? { ctrl: "⌃", alt: "⌥", shift: "⇧", cmd: "⌘" } : { ctrl: "Ctrl", alt: "Alt", shift: "Shift", cmd: "Win" };
    const keys = { arrowdown: "↓", arrowup: "↑", arrowleft: "←", arrowright: "→", enter: "Enter", space: "Space" };
    const parts = combo === "+" ? ["+"] : combo.endsWith("++") ? [...combo.slice(0, -2).split("+"), "+"] : combo.split("+");
    const last = parts.pop();
    return [...parts.map(p => names[p] || p), keys[last] || (last.length === 1 ? last.toUpperCase() : last.charAt(0).toUpperCase() + last.slice(1))].join(macKeys ? "" : "+");
  }

  const presetKey = action => plainCombo((KEY_PRESETS[keyPreset] || KEY_PRESETS.aikb)[1][action]);

  function useKeys(saved) {
    const [preset, own] = Array.isArray(saved) && saved[1] && typeof saved[1] === "object" ? saved : ["aikb", {}];
    keyPreset = Object.hasOwn(KEY_PRESETS, preset) ? preset : "aikb";
    ownKeys = { ...own };
    keyOf = {};
    actionOf = new Map();
    for (const [action] of KEY_ACTIONS) {
      const combo = Object.hasOwn(ownKeys, action) ? ownKeys[action] : presetKey(action);
      keyOf[action] = combo && !actionOf.has(combo) && !RESERVED_KEYS.has(combo) ? combo : null;
      if (keyOf[action]) actionOf.set(combo, action);
    }
  }
  useKeys();
  let busy = false;
  let loadingMore = false;
  let totalMemories = 0;
  let lastUndoRevision = null;
  let lastUndoKind = null; // "approve" | "edit" | "delete" | "add" | "reject" | "undo"
  let toastTimer = null;
  let srAnnounceSeq = 0;
  let searchTimer = null;
  let pageReqId = 0;
  let historyCache = new Map(); // memoryId -> detail
  let choicesCache = new Map(); // memoryId -> choices result
  let drafts = new Map(); // key -> draft object
  let draftStorageKey = "aikb_drafts:default";
  let modelStatus = { status: "unavailable", message: "Checking local model…" };
  let mcpOutput = "Run a test call to see exactly what this assistant can access.";
  let syncOutput = "";
  let harnesses = null; // apps on this computer, or null until asked
  let harnessOpen = null; // what the open panel shows
  let harnessPlaces = null; // Linux systems in WSL, on Windows
  let guides = null; // files with instructions of 1.x, or null until asked
  let guidesFirst = false; // above the apps while there is something to do, decided once for each visit
  let chosen = false; // the person went to a screen, so AIKB does not pick the first one any more
  const accessDrafts = new Map(); // access choices that are not saved yet
  const accessOpen = new Map();
  let testQuery = "metric";
  let otherAssistants = false; // whether the ones that are not connected are shown
  let guidesDetails = false; // whether the files and lines are shown, for those who want to choose themselves
  let guideOpen = ""; // the one whose lines are shown
  let harnessPlace = ""; // the one whose apps are shown, or "" for this computer
  let lastSyncSummary = "";
  let lastSyncAt = null;
  let remoteOutput = "Enter a remote URL to validate without uploading anything.";
  let supportOutput = "Nothing yet.";
  let supportReady = false; // a report that is safe to share was made
  let mailboxes = { available: false, boxes: [], suggested: {} };
  let msgMeta = { available: false, owner_unread: 0, boxes: [] };
  let msgBox = "";
  let msgList = { items: [], total: 0, unread: 0, damaged: 0, has_more: false, label: "" };
  const datesFirst = [["newest", "Newest first"], ["oldest", "Oldest first"]];
  const sorts = {
    mem: listSort("memory", [...datesFirst, ["az", "A to Z"], ["scope", "Scope"]]),
    note: listSort("note", [["name", "Name"], ["newest", "Newest change"], ["oldest", "Oldest change"]]),
    inbox: listSort("inbox", [...datesFirst, ["assistant", "Assistant"]]),
    msg: listSort("message", [...datesFirst, ["sender", "Sender"], ["subject", "Subject"]]),
  };
  let msgSelected = null;
  let msgAt = 0;
  let openMsg = null;
  let composingMsg = false;
  let msgDraft = null;  // {to, other, subject, body} while a message is not sent
  let msgReqId = 0;
  // The history of sessions: the list, the search, and the session that is open
  const past = { list: null, app: "", folder: "", typed: "", words: "", found: [], after: null, problems: 0, open: null, ask: 0, look: 0, read: 0 };
  let meld = null; // what assistants are doing and reported, or null until asked
  let meldReqId = 0;
  let meldLive = null; // sessions of Claude Code and Codex on this computer, or null until read

  const menuEl = $("menu");
  const mainEl = $("main");
  const toastEl = $("toast");
  const srAnnounceEl = $("sr-announce");

  let windowPreferences = {}, windowPreferenceWrite = Promise.resolve();

  function writeWindowPreference(name, value) {
    windowPreferences[name] = value;
    windowPreferenceWrite = windowPreferenceWrite.then(async () => {
      const result = await recordApi().set_window_preference(name, value);
      if (result.status !== "ok") showToast(result.message, "warn");
    }).catch(() => showToast("AIKB could not remember this window preference.", "warn"));
  }

  function loadDraftsFromStorage(workspaceId) {
    draftStorageKey = "aikb_drafts:" + (workspaceId || "default");
    try {
      const raw = window.sessionStorage && window.sessionStorage.getItem(draftStorageKey);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        for (const [k, v] of Object.entries(parsed)) {
          if (v && typeof v === "object" && !drafts.has(k)) drafts.set(k, v);
        }
      }
    } catch (_) {}
  }

  function persistDrafts() {
    try {
      if (!window.sessionStorage) return;
      const obj = {};
      for (const [k, v] of drafts.entries()) obj[k] = v;
      window.sessionStorage.setItem(draftStorageKey, JSON.stringify(obj));
    } catch (_) {}
  }

  function getDraft(key) {
    return drafts.get(key) || null;
  }

  function setDraft(key, data) {
    drafts.set(key, { ...data, key });
    persistDrafts();
  }

  function clearDraft(key) {
    if (drafts.delete(key)) persistDrafts();
  }

  // Each version that was started from keeps its own unsaved edit.
  const settleKey = (s) => "settle:" + s.memory + ":" + JSON.stringify([s.scope, s.start || "", ...(s.topic ? [s.topic] : [])]);
  const sameTips = (a, b) => JSON.stringify(a || []) === JSON.stringify(b || []);

  function clearSettleDrafts(memory) {
    for (const key of [...drafts.keys()]) if (key.startsWith("settle:" + memory + ":")) clearDraft(key);
  }

  function isDisputedMemory(m) {
    return m.value === null && !m.deleted && (m.reasons || []).some(c => ["disputed", "rejected", "missing_parent"].includes(c));
  }

  // The versions as they are now. A sync can change them while the memory is open: then they are read again.
  function choicesFor(memory) {
    const cached = choicesCache.get(memory.memory);
    if (cached && sameTips(cached.readFor, memory.tips)) return cached.reading ? null : cached;
    const readFor = memory.tips;
    const mine = { reading: true, readFor };
    choicesCache.set(memory.memory, mine);
    recordApi().record_choices(memory.memory).catch(() => null).then(res => {
      if (choicesCache.get(memory.memory) !== mine) return;
      choicesCache.set(memory.memory, { ...(res || { status: "error", message: "The versions could not be read. Try again." }), readFor });
      if (openMemory && openMemory.memory === memory.memory) draw();
    });
    return null;
  }

  // The unsaved edits that settle this memory and, when asked, the ordinary one.
  const unsavedFor = (m, ordinary) => [...drafts.keys()].filter(key =>
    key.startsWith("settle:" + m.memory + ":") || (ordinary && key === "mem:" + m.memory));

  // A memory with an unsaved edit is not in the list any more: it was deleted, or the search leaves it out.
  async function leftTheList(memory) {
    if (!unsavedFor(memory, true).length) return;
    const now = await recordApi().record_choices(memory.memory).catch(() => null);
    if (now && now.status === "ok" && now.choices.every(c => c.text == null)) settledMeanwhile({ ...memory, value: null, deleted: true });
    else showToast("What you wrote is kept. Find the memory in the list and open it to go on.", "warn");
  }

  // Settled somewhere else before what was typed here was saved: that becomes an unsaved edit of what is there
  // now or, when the memory was deleted, an unsaved new memory. Nothing that was typed is dropped.
  function settledMeanwhile(m) {
    const mine = settlingCustom && settlingCustom.memory === m.memory ? settleKey(settlingCustom) : "";
    const typed = unsavedFor(m, m.deleted).map(getDraft).sort((a, b) => (b.key === mine) - (a.key === mine));
    if (mine) settlingCustom = null;
    if (mine || (m.deleted && openMemory && openMemory.memory === m.memory)) editing = false;
    if (!typed.length) return;
    clearSettleDrafts(m.memory);
    if (m.deleted) clearDraft("mem:" + m.memory);
    const key = m.deleted ? "add" : "mem:" + m.memory;
    const before = getDraft(key);
    const text = [...typed, before].filter(d => d && d.text).map(d => d.text).join("\n\n");
    const topic = [...typed, before].map(d => d && d.topic).find(Boolean) || "";
    if (m.deleted) {
      setDraft(key, { ...(before || { kind: "add", scope: m.scope }), text, topic });
      showToast("This memory was deleted somewhere else. What you wrote waits under Add.", "warn");
      if (adding) draw();  // the open box would write over it
    } else {
      setDraft(key, { kind: "mem", id: m.memory, text, topic, scope: m.scope, baseText: typed[0].baseText, baseVersion: typed[0].baseVersion });
      if (mine && m.value !== null) editing = true;
    }
  }

  function listSort(name, options) {
    const key = "aikb-" + name + "-sort";
    let value = options[0][0];
    try {
      const saved = localStorage.getItem(key);
      if (options.some(([id]) => id === saved)) value = saved;
    } catch (_) {}
    return { key, options, value };
  }

  function sortControl(list, change) {
    const config = sorts[list];
    const id = list + "-sort";
    const select = el("select", { id, cls: "field-select", "data-focus": id },
      ...config.options.map(([value, text]) => el("option", { value, text })));
    select.value = config.value;
    select.addEventListener("change", () => {
      const before = config.value;
      config.value = select.value;
      try { localStorage.setItem(config.key, config.value); } catch (_) {}
      change(before);
    });
    return el("label", { cls: "msg-sort", htmlFor: id }, "Sort", select);
  }

  function inboxRows(sort = sorts.inbox.value, defer = true) {
    const time = (a, b) => (a.at || "").localeCompare(b.at || "");
    const order = [...(records.inbox || [])].sort((a, b) =>
      (sort === "assistant" ? assistantName(a.assistant || "").localeCompare(assistantName(b.assistant || "")) : 0) ||
      (sort === "oldest" ? time(a, b) : time(b, a)) || a.id.localeCompare(b.id));
    if (!defer || !inboxLater.size) return order;
    const byId = new Map(order.map(row => [row.id, row]));
    return [...order.filter(row => !inboxLater.has(row.id)), ...[...inboxLater].map(id => byId.get(id)).filter(Boolean)];
  }

  let rowMenu, rowMenuOrigin, deferredDraw;
  function closeRowMenu(restore = true) {
    if (!rowMenu) return;
    rowMenu.remove();
    rowMenu = null;
    if (restore && rowMenuOrigin.isConnected) rowMenuOrigin.focus({ preventScroll: true });
    const pending = deferredDraw;
    deferredDraw = null;
    if (pending) queueMicrotask(() => { if (!rowMenu && !document.querySelector("dialog[open]")) pending(); });
  }

  function rowActions(row, single, selection, id, trigger = row) {
    trigger.setAttribute("aria-haspopup", "menu");
    function open(event, keyboard) {
      if (event.target.closest("textarea, select, input:not([type=checkbox]), [contenteditable]") ||
          document.querySelector("dialog[open]") || busy) return;
      const group = selection?.actionsFor(id);
      const actions = (group?.actions || single()).filter(Boolean);
      if (!actions.length) return;
      event.preventDefault();
      event.stopPropagation();
      closeRowMenu(false);
      rowMenuOrigin = keyboard ? event.target : trigger;
      const label = group ? group.count + " selected" : "Row actions";
      const buttons = actions.map(([text, action]) => el("button", {
        type: "button", role: "menuitem", tabindex: "-1",
        on: () => { closeRowMenu(); action(); },
      }, text));
      rowMenu = el("div", { cls: "row-menu", role: "menu", "aria-label": label },
        group ? el("div", { cls: "row-menu-count", role: "presentation", text: label }) : null, ...buttons);
      rowMenu.addEventListener("keydown", e => {
        if (e.key === "Escape" || e.key === "Tab") {
          if (e.key === "Escape") e.preventDefault();
          e.stopPropagation();
          closeRowMenu();
          return;
        }
        const current = buttons.indexOf(document.activeElement);
        const offsets = { ArrowDown: (current + 1) % buttons.length,
          ArrowUp: (current + buttons.length - 1) % buttons.length, Home: 0, End: buttons.length - 1 };
        e.stopPropagation();
        if (!Object.hasOwn(offsets, e.key)) return;
        e.preventDefault();
        buttons[offsets[e.key]].focus();
      });
      document.body.appendChild(rowMenu);
      const anchor = trigger.getBoundingClientRect();
      const x = keyboard ? anchor.left : event.clientX;
      const y = keyboard ? anchor.bottom : event.clientY;
      rowMenu.style.left = Math.max(4, Math.min(x, innerWidth - rowMenu.offsetWidth - 4)) + "px";
      rowMenu.style.top = Math.max(4, Math.min(y, innerHeight - rowMenu.offsetHeight - 4)) + "px";
      buttons[0].focus({ preventScroll: true });
    }
    row.addEventListener("contextmenu", event => open(event, false));
    row.addEventListener("keydown", event => {
      if (event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) open(event, true);
    });
    return row;
  }

  window.addEventListener("pointerdown", e => { if (rowMenu && !rowMenu.contains(e.target)) closeRowMenu(); }, true);
  window.addEventListener("scroll", e => {
    if (rowMenu && !rowMenu.contains(e.target)) closeRowMenu();
    if (e.target === menuEl) hideMenuTip();
  }, true);
  window.addEventListener("resize", () => { closeRowMenu(); hideMenuTip(); });

  const newSelection = () => ({ rows: new Map(), anchor: null });

  function selectionControls(state, rows, actions, done, selectAll = () => rows, prefix = "", current = () => true) {
    state.done = done;
    const visible = new Map(rows);
    const boxes = new Map();
    const count = el("span", { id: prefix ? prefix + "-selected-count" : null, "aria-live": "polite" });
    const buttons = actions.map(([label, action]) => whenFree(el("button", {
      cls: "btn", type: "button", on: () => action([...state.rows.values()]),
    }, label), () => state.rows.size > 0 && current()));
    let selecting = false;
    const all = whenFree(el("button", { cls: "btn", type: "button", "data-focus": prefix ? prefix + "-select-all" : null,
      on: async () => {
        selecting = true;
        updateAvailability(all);
        try {
          const selected = await selectAll();
          if (selected) {
            state.rows = new Map(selected.map(([id, row]) => [id, state.rows.get(id) ?? visible.get(id) ?? row]));
            state.anchor = null;
            sync();
          }
        } finally {
          selecting = false;
          updateAvailability(all);
        }
      },
    }, "Select all"), () => !selecting);
    const bar = el("div", { cls: "msg-selection " + prefix + "-selection", role: "group", "aria-label": "Selection" },
      count, all, ...buttons,
      el("button", { cls: "btn", type: "button", "data-focus": prefix ? prefix + "-done" : null, on: done }, "Done"));

    function sync() {
      count.textContent = state.rows.size + " selected";
      buttons.forEach(updateAvailability);
      for (const [id, input] of boxes) input.checked = state.rows.has(id);
    }

    function checkbox(id, label) {
      const input = el("input", {
        cls: "msg-check", type: "checkbox", value: id, disabled: !id, checked: state.rows.has(id),
        "aria-label": "Select " + label,
        on: event => {
          const ids = [...visible.keys()];
          const anchor = ids.indexOf(state.anchor);
          const at = ids.indexOf(id);
          const range = event.shiftKey && anchor >= 0
            ? ids.slice(Math.min(at, anchor), Math.max(at, anchor) + 1) : [id];
          for (const key of range) {
            if (!key) continue;
            if (input.checked) {
              if (!state.rows.has(key)) state.rows.set(key, visible.get(key));
            } else state.rows.delete(key);
          }
          state.anchor = id;
          sync();
        },
      });
      if (id) boxes.set(id, input);
      return input;
    }

    sync();
    const actionsFor = id => {
      if (!current() || !state.rows.has(id)) return null;
      return { count: state.rows.size, actions: actions.map(([label, action]) => [label, () => {
        if (current()) action([...state.rows.values()]);
      }]) };
    };
    return { bar, checkbox, actionsFor, sync };
  }

  function currentDraftKey() {
    if (adding) return "add";
    if (!editing) return null;
    if (view === "inbox") {
      const p = inboxRows()[inboxAt];
      return p ? "inbox:" + p.id : null;
    }
    if (view === "mem" && settlingCustom) return settleKey(settlingCustom);
    if (view === "mem" && openMemory) return "mem:" + openMemory.memory;
    return null;
  }

  function activeDraftForLeave() {
    const key = currentDraftKey();
    if (!key) return null;
    const d = getDraft(key);
    if (!d) return null;
    if (key === "add" && !d.text && !d.topic) return null;
    return d;
  }

  function resumeDraft(draft) {
    if (!draft) return;
    if (draft.kind === "add") {
      view = "mem";
      openMemory = null;
      editing = false;
      settlingCustom = null;
      adding = true;
      if (draft.scope) addScopeValue = draft.scope;
      if (draft.project !== undefined) addProjectValue = draft.project;
      if (draft.pasteMode !== undefined) addPasteMode = Boolean(draft.pasteMode);
      draw();
      return;
    }
    if (draft.kind === "inbox") {
      const idx = inboxRows().findIndex(p => p.id === draft.id);
      if (idx >= 0) {
        view = "inbox";
        inboxAt = idx;
        openMemory = null;
        adding = false;
        settlingCustom = null;
        editing = true;
        shownFact = "";
        draw();
      } else {
        showToast("That suggestion is no longer in your inbox.", "warn");
      }
      return;
    }
    if (draft.kind === "mem" || draft.kind === "settle") {
      const idx = (records.memories || []).findIndex(m => m.memory === draft.id);
      if (idx >= 0) {
        view = "mem";
        openMemory = records.memories[idx];
        listAt = idx;
        adding = false;
        editing = true;
        shownFact = "";
        if (draft.kind === "settle") {
          settlingCustom = {
            memory: draft.id,
            scope: draft.scope || openMemory.scope,
            tips: draft.baseVersion || [],  // what was on the screen then; newer versions count once they are shown
            start: draft.baseText || "",
            topic: draft.baseTopic || "",  // of the version it started from: part of the name this edit is kept under
          };
        } else {
          settlingCustom = null;
        }
        draw();
      } else {
        leftTheList({ memory: draft.id, scope: draft.scope });
      }
    }
  }

  function showDraftKeptToast(draft) {
    if (!draft) return;
    showToast("Not saved. Your edit is kept.", "warn", null, {
      label: "Continue editing",
      onClick: () => resumeDraft(draft),
    });
  }

  function unsentMessage() {
    return composingMsg && msgDraft && Boolean(msgDraft.subject.trim() || msgDraft.body.trim() || msgDraft.other.trim());
  }

  function leaveEditAndRun(fn) {
    const kept = activeDraftForLeave();
    const unsent = unsentMessage() ? msgDraft : null;
    if (composingMsg && !unsent) msgDraft = null;
    fn();
    if (kept) showDraftKeptToast(kept);
    else if (unsent) {
      showToast("Not sent. Your message is kept.", "warn", null, {
        label: "Continue writing",
        onClick: () => leaveEditAndRun(() => {
          view = "msg"; openMsg = null; openMemory = null; editing = false; adding = false; composingMsg = true;
          msgDraft = unsent;
          draw();
        }),
      });
    }
  }

  function draftChangedUnderneath(draft, currentText, currentVersionToken) {
    if (!draft) return false;
    if (draft.baseText !== undefined && (currentText ?? "") !== draft.baseText) return true;
    if (draft.baseVersion !== undefined && currentVersionToken !== undefined &&
        JSON.stringify(currentVersionToken) !== JSON.stringify(draft.baseVersion)) return true;
    return false;
  }

  function renderDraftControls(container, draft, currentText, currentVersionToken, entityLabel, onStartOver) {
    if (!draft) return;
    const changed = draftChangedUnderneath(draft, currentText, currentVersionToken);
    if (changed) {
      container.appendChild(el("div", { cls: "conflict-box", "data-testid": "draft-conflict" },
        el("div", {
          cls: "conflict-label",
          text: "This " + entityLabel + " changed while you were editing. Your unsaved edit is kept below.",
        }),
        el("p", { cls: "conflict-text", text: settlingCustom ? "Look at the versions below your text before you save." : "Current saved version: " + (currentText || "(empty)") })
      ));
    }
    container.appendChild(el("div", { cls: "draft-bar", "data-testid": "draft-banner" },
      el("span", { text: "Unsaved edit" }),
      el("button", {
        cls: "btn sm",
        type: "button",
        on: onStartOver,
      }, "Start over")
    ));
  }

  function assistantName(id) {
    const names = (STATE && STATE.harness_names) || {}; // the table in harnesses.py
    return id ? (Object.prototype.hasOwnProperty.call(names, id) ? names[id] : id) : "";
  }

  // The person's switch for messages, and which mailbox is this assistant's
  function drawMailbox(aid, friendly, grant) {
    const now = grant.mailbox || "";
    const suggested = mailboxes.suggested[aid] || "";
    const taken = Object.entries(((STATE && STATE.workspace) || {}).grants || {}).filter(([id, g]) => id !== aid && g.mailbox).map(([, g]) => g.mailbox);
    const names = [...new Set([now, suggested, ...mailboxes.boxes])].filter(n => n && !taken.includes(n)).sort();
    const on = el("input", { type: "checkbox", checked: Boolean(now), "aria-label": friendly + " can use messages" });
    const sel = el("select", { cls: "field-select", "aria-label": friendly + " mailbox" });
    for (const n of names) {
      const opt = new Option(n, n);
      if (n === (now || suggested)) opt.selected = true;
      sel.add(opt);
    }
    async function save() {
      const res = await recordApi().set_assistant_mailbox(aid, on.checked ? sel.value : "");
      if (res.status !== "ok") {
        showToast(res.message || "The setting was not changed. Try again.", "warn");
      } else {
        showToast(res.mailbox ? friendly + " can use messages, as " + res.mailbox + "." : friendly + " can no longer use messages.", "ok");
      }
      await refreshOverview(false);
    }
    on.addEventListener("change", save);
    sel.addEventListener("change", () => { if (on.checked) save(); });
    return el("div", { cls: "btn-row mailbox-row" },
      el("label", { cls: "check-inline" }, on, "Messages"),
      el("span", { cls: "muted", text: "Mailbox" }), sel);
  }

  // The person's switch for Mind Meld
  function drawMeldSwitch(aid, friendly, grant) {
    const on = el("input", { type: "checkbox", checked: grant.mind_meld !== false, "aria-label": friendly + " takes part in Mind Meld" });
    on.addEventListener("change", async () => {
      const res = await recordApi().set_assistant_meld(aid, on.checked);
      meldLive = null; // read again with the new choice, also if a look is under way
      meldReqId++;
      if (view === "meld") loadMeld();
      if (res.status !== "ok") showToast(res.message || "The setting was not changed. Try again.", "warn");
      else showToast(friendly + (res.mind_meld ? " takes part in Mind Meld." : " no longer takes part in Mind Meld."), "ok");
      await refreshOverview(false);
    });
    const live = el("input", { type: "checkbox", checked: grant.live === true, disabled: grant.mind_meld === false, "aria-label": friendly + " may see what other sessions are doing" });
    live.addEventListener("change", async () => {
      if (live.checked && !await recordConfirm("Show other sessions to " + friendly + "?",
        friendly + " can then read the last request, the last answer and the names of changed files from Claude Code and Codex sessions on this computer, from any project. That text goes to the company behind the model it uses. AIKB holds back what looks like a password or key, but it can miss some.", "Allow")) {
        live.checked = false;
        return;
      }
      const res = await recordApi().set_assistant_live(aid, live.checked);
      if (res.status !== "ok") showToast(res.message || "The setting was not changed. Try again.", "warn");
      else showToast(friendly + (res.live ? " can see what other sessions are doing." : " can no longer see what other sessions are doing."), "ok");
      await refreshOverview(false);
    });
    return el("div", { cls: "btn-row mailbox-row" }, el("label", { cls: "check-inline" }, on, "Mind Meld"),
      el("label", { cls: "check-inline" }, live, "See what other sessions are doing"));
  }

  function drawAutoSave(aid, grant) {
    const on = el("input", { type: "checkbox", checked: grant.auto_save === true });
    on.addEventListener("change", async () => {
      const enabled = on.checked;
      on.disabled = true;
      try {
        if (enabled && !await recordConfirm("Save memories without asking?",
          "It can save something wrong, or something planted in a web page it read, and your other assistants will trust it. Anything that looks like a password, and the repeats and conflicts AIKB notices, still wait in your Inbox. It can miss some that are worded differently.",
          "Turn it on")) {
          on.checked = false;
          return;
        }
        const res = await recordApi().set_assistant_auto_save(aid, enabled);
        if (res.status !== "ok") throw new Error(res.message);
        await refreshOverview(false);
      } catch (error) {
        on.checked = grant.auto_save === true;
        showToast(error.message || "The setting could not be changed.", "warn");
      } finally {
        on.disabled = false;
      }
    });
    on.setAttribute("aria-describedby", "auto-save-note-" + aid);
    return el("div", null,
      el("label", { cls: "check-inline" }, on, "Save its memories without asking me"),
      el("small", { cls: "muted", id: "auto-save-note-" + aid, text: "Repeats and conflicts that AIKB notices still wait in the Inbox." }));
  }

  function domainLabel(domain) {
    return domain === "legacy-root" ? "Notes in your AIKB folder" : recordScope(domain);
  }

  function shortDate(iso) {
    if (!iso) return "Date unavailable";
    const d = new Date(iso);
    if (isNaN(d.getTime())) return "Date unavailable";
    const now = new Date();
    if (d.getFullYear() === now.getFullYear() &&
        d.getMonth() === now.getMonth() &&
        d.getDate() === now.getDate()) {
      return "Today";
    }
    if (d.getFullYear() === now.getFullYear()) {
      return d.toLocaleDateString([], { month: "short", day: "numeric" });
    }
    return d.toLocaleDateString([], { month: "short", day: "numeric", year: "numeric" });
  }

  function formatAffected(result) {
    const lines = [];
    for (const [before, after] of Object.values((result && result.affected) || {})) {
      if (before === after) continue;
      if (before != null && after == null) {
        lines.push("Removed: " + before);
      } else if (before == null && after != null) {
        lines.push("Restored: " + after);
      } else if (before != null && after != null) {
        lines.push("Changed from \"" + before + "\" to \"" + after + "\"");
      }
    }
    for (const [before, after] of Object.values(result?.affected_topics || {})) {
      lines.push("Topic: " + (before || "No topic") + " → " + (after || "No topic"));
    }
    return lines.join("\n");
  }

  function scopeDotClass(scope) {
    if (scope === "personal") return "dot dot-personal";
    if (scope === "work") return "dot dot-work";
    let h = 0;
    for (let i = 0; i < (scope || "").length; i++) h = (h * 31 + scope.charCodeAt(i)) >>> 0;
    return "dot dot-p" + (h % 4);
  }

  function formatReaders(list) {
    if (!list || !list.length) return "";
    const names = list.map(assistantName);
    if (names.length === 1) return names[0];
    if (names.length === 2) return names[0] + " and " + names[1];
    return names.slice(0, -1).join(", ") + ", and " + names[names.length - 1];
  }

  const UNCHECKED = "AIKB could not check who can read this";

  /** The assistants that can read a scope, or null when that is not known. Never say "Only you" for null. */
  function readersForScope(scope) {
    return (records.readers && records.readers[scope]) || null;
  }

  /** Anyone who can read one of the scopes can read the memory. */
  function readersForScopes(scopes, readersFor = readersForScope) {
    const lists = scopes.map(readersFor);
    return lists.some(list => !list) ? null : [...new Set(lists.flat())];
  }

  function showToast(msg, kind, undoRev, actionBtnSpec, undoKind) {
    if (undoRev !== undefined) {
      lastUndoRevision = undoRev || null;
      lastUndoKind = undoRev ? (undoKind || null) : null;
    } else if (kind === "err") {
      lastUndoRevision = null;
      lastUndoKind = null;
    }
    toastEl.hidden = false;
    toastEl.className = kind || "";
    const parts = [el("span", { text: msg })];
    if (actionBtnSpec && actionBtnSpec.label && actionBtnSpec.onClick) {
      parts.push(el("button", {
        cls: "btn sm",
        type: "button",
        on: () => {
          if (!actionBtnSpec.keepOpen) toastEl.hidden = true;
          actionBtnSpec.onClick();
        },
      }, actionBtnSpec.label));
    }
    if (undoRev) {
      const revKind = undoKind || null;
      const undoBtn = el("button", {
        cls: "btn sm",
        type: "button",
        on: () => runUndo(undoRev, revKind),
      }, "Undo", keyHint("undo"));
      parts.push(undoBtn);
    }
    fill(toastEl, ...parts);
    announceToReader(msg);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, (undoRev || actionBtnSpec) ? 8000 : 5000);
  }

  function announceToReader(msg) {
    if (srAnnounceEl && msg) {
      const seq = ++srAnnounceSeq;
      srAnnounceEl.textContent = "";
      requestAnimationFrame(() => {
        if (seq === srAnnounceSeq) srAnnounceEl.textContent = msg;
      });
    }
  }

  // Global announce() used by backup_window.js and record_owner.js
  window.announce = function announce(msg, kind) {
    showToast(msg, kind || "");
  };

  function applyTheme(name) {
    const valid = ["dark", "light", "high-contrast-dark", "high-contrast-light", "high-contrast"];
    const theme = valid.includes(name) ? name : "dark";
    document.documentElement.dataset.theme = theme;
  }

  const scopesOf = m => m.scopes || (m.scope ? [m.scope] : []);

  function allKnownScopes() {
    const set = new Set(["personal", "work"]);
    for (const s of records.scopes || []) set.add(s);
    for (const m of records.memories || []) for (const s of scopesOf(m)) set.add(s);
    for (const p of records.inbox || []) if (!p.unreadable && p.scope) set.add(p.scope);
    return [...set];
  }

  function isDeepView() {
    if (view === "inbox" && (records.inbox || []).length > 0) return true;
    if (view === "mem" && (openMemory !== null || adding)) return true;
    if (view === "note" && openNote !== null) return true;
    if (view === "msg" && (openMsg !== null || composingMsg)) return true;
    return false;
  }

  function syncMenuSlim() {
    document.body.classList.toggle("slim", !pinned && (isDeepView() || window.innerWidth < 920));
  }

  const windowTrail = [];
  let trailAt = -1, searchEntry = false, navigationVersion = 0;

  function windowLocation() {
    const location = { view, key: [view], draft: currentDraftKey(), settlingCustom };
    if (view === "mem") {
      Object.assign(location, { scopeFilter, tagFilter, searchQuery, showDeleted, openMemory, adding });
      location.key.push(scopeFilter, tagFilter, searchQuery, showDeleted, openMemory?.memory, adding);
    } else if (view === "note") {
      Object.assign(location, { noteQuery, noteFolder, openNote, noteAt });
      location.key.push(noteQuery, noteFolder, openNote?.path);
    } else if (view === "msg") {
      Object.assign(location, { msgBox, openMsg, composingMsg, draftMessage: composingMsg ? msgDraft : null });
      location.key.push(msgBox, openMsg?.id || openMsg?.ts_utc, composingMsg);
    } else if (view === "inbox") {
      location.inboxId = inboxRows()[inboxAt]?.id;
      location.key.push(location.inboxId);
    } else if (view === "past") {
      location.past = { typed: past.typed, app: past.app, folder: past.folder, open: past.open };
      location.key.push(past.typed, past.app, past.folder, past.open?.key, past.open?.from);
    } else if (view === "bot") {
      Object.assign(location, { told, harnessOpen, harnessPlace, guideOpen });
      location.key.push(told ? told.now || "all" : null, harnessOpen?.id, harnessPlace, guideOpen);
    }
    location.key = JSON.stringify(location.key);
    return location;
  }

  function rememberLocation(searching = false, replace = false) {
    const next = windowLocation();
    if (windowTrail[trailAt]?.key === next.key || replace) {
      windowTrail[trailAt] = next;
      return;
    }
    if (!searching || !searchEntry) trailAt++;
    windowTrail.splice(trailAt, windowTrail.length, next);
    if (windowTrail.length > 100) { windowTrail.shift(); trailAt--; }
    searchEntry = searching;
  }

  function stopNavigationReads() {
    navigationVersion++;
    clearTimeout(searchTimer);
    noteAsk++;
    pageReqId++;
    msgReqId++;
    meldReqId++;
    past.read++;
    past.ask++;
    past.look++;
    past.searching = false;
    loadingMore = false;
  }

  async function travelWindow(delta) {
    if (busy || folderRestart || updateRestarting || document.querySelector("dialog[open]")) return;
    closeRowMenu();
    rememberLocation();
    const next = windowTrail[trailAt + delta];
    if (!next) return;
    hideMenuTip();
    const unsaved = activeDraftForLeave() || unsentMessage() || (view === "bot" && told && toldDrafts.has(told.now || ""));
    if (unsaved && !await recordConfirm("Leave this edit?", "Your unsaved text will be kept so you can continue later.", "Leave")) return;
    leaveEditAndRun(() => {
      stopNavigationReads();
      chosen = true;
      trailAt += delta;
      searchEntry = false;
      view = next.view;
      told = null;
      scopeFilter = next.scopeFilter || "";
      tagFilter = next.tagFilter || "";
      adding = Boolean(next.adding);
      editing = !adding && Boolean(next.draft && getDraft(next.draft));
      settlingCustom = editing ? next.settlingCustom : null;
      shownFact = "";
      savedSelected = memorySelected = inboxSelected = msgSelected = null;
      openMemory = next.openMemory ? (records.memories || []).find(m => m.memory === next.openMemory.memory) || next.openMemory : null;
      openNote = next.openNote || null;
      openMsg = next.openMsg || null;
      composingMsg = Boolean(next.composingMsg);
      if (composingMsg) msgDraft = next.draftMessage;
      if (view === "mem") {
        searchQuery = next.searchQuery;
        showDeleted = next.showDeleted;
        if (!openMemory && !adding) loadMemories(false);
      } else if (view === "note") {
        noteQuery = next.noteQuery;
        noteFolder = next.noteFolder;
        noteAt = next.noteAt;
        if (noteList.asked !== notesKey()) {
          noteList = { ...noteList, notes: [], next: null };
          if (!openNote) loadNotes(false);
        }
      } else if (view === "msg") {
        changeMessageBox(next.msgBox);
        if (!openMsg && !composingMsg) loadMessagesView(false);
      } else if (view === "inbox") {
        inboxAt = Math.max(0, inboxRows().findIndex(p => p.id === next.inboxId));
      } else if (view === "past") {
        const sameSearch = past.typed === next.past.typed && past.app === next.past.app && past.folder === next.past.folder;
        if (!sameSearch) Object.assign(past, { list: null, found: [], after: null });
        Object.assign(past, next.past, { words: next.past.typed.trim(), searching: false });
      } else if (view === "bot") {
        ({ told, harnessOpen, harnessPlace, guideOpen } = next);
      }
      rememberLocation(false, true);
      draw(openNote || openMemory || openMsg || (view === "past" && past.open) ? "back" : undefined);
      if (view === "past" && !past.open) past.words ? searchPast() : loadPast(false);
      if (view === "meld") loadMeld();
      if (view === "feedback") loadFeedback();
      if (view === "bot" && !harnesses) loadHarnesses();
    });
  }

  function goView(nextView, nextScope, chooseAccess, notePath, nextTag) {
    if (trailAt < 0) rememberLocation();
    searchEntry = false;
    stopNavigationReads();
    leaveEditAndRun(() => {
      chosen = true;
      if (nextView === "feedback" && view !== nextView && !feedbackDraft.text) {
        feedbackDraft.where = feedbackScreens[view] || "";
      }
      view = nextView; told = null;
      scopeFilter = nextScope || "";
      tagFilter = nextTag || "";
      openMemory = null;
      openMsg = null;
      openNote = null;
      composingMsg = false;
      msgAt = 0;
      savedSelected = memorySelected = inboxSelected = msgSelected = null;
      editing = false;
      settlingCustom = null;
      adding = false;
      shownFact = "";
      listAt = 0;
      menuEl.classList.remove("open");
      if (view === "mem") {
        draw();
        loadMemories(false);
      } else if (view === "msg") {
        draw();
        loadMessagesView(false);
      } else if (view === "meld") {
        draw();
        loadMeld();
      } else if (view === "past") {
        past.open = null;
        past.read++;
        draw();
        past.words ? searchPast() : loadPast(false);
      } else if (view === "note") {
        noteAt = 0;
        draw();
        if (notePath) readNote({ path: notePath });
        else loadNotes(false);
      } else {
        draw();
        if (view === "feedback") loadFeedback();
        if (view === "bot") {
          harnessOpen = guides = null;
          guideOpen = "";
          loadHarnesses().then(() => {
            if (chooseAccess && view === "bot" && !told) openFirstAccess();
          });
        }
      }
    });
  }

  // --------------------------------------------------------------------------
  // Menu
  // --------------------------------------------------------------------------

  const sectionHints = {
    inbox: "Review the memories your assistants suggest saving.",
    msg: "Read and send messages between you and your assistants.",
    meld: "See what your assistants are working on and what they’ve reported.",
    past: "Search past sessions AIKB keeps from your assistants.",
    mem: "See the short facts your assistants remember.",
    note: "Longer text files your assistants can search. Memories are the short facts they remember.",
    bot: "Connect your assistants and choose what each can read or save.",
    sync: "Keep your AIKB up to date across computers and make backups.",
    set: "Choose how AIKB looks and works on this computer.",
    feedback: "Write and review feedback about AIKB.",
    help: "Find help, check for updates, or get in touch with support.",
  };
  const menuTip = el("div", { cls: "window-tooltip", id: "section-tooltip", role: "tooltip", hidden: true });
  document.body.appendChild(menuTip);
  let tipTimer, tipTarget;

  function hideMenuTip() {
    clearTimeout(tipTimer);
    menuTip.hidden = true;
    tipTarget = null;
  }

  function scheduleMenuTip(button, text) {
    hideMenuTip();
    tipTarget = button;
    menuTip.textContent = text;
    tipTimer = setTimeout(() => {
      if (tipTarget !== button || !button.isConnected) return;
      menuTip.hidden = false;
      const bounds = button.getBoundingClientRect();
      menuTip.style.left = menuEl.getBoundingClientRect().right + 8 + "px";
      menuTip.style.top = Math.max(4, Math.min(bounds.top, innerHeight - menuTip.offsetHeight - 4)) + "px";
    }, 380);
  }

  function sectionHint() {
    const text = sectionHints[view];
    const key = "hide-hint:" + view;
    if (!text || windowPreferences[key]) return null;
    return el("div", { cls: "section-hint" }, el("span", { text }),
      el("button", { cls: "btn sm", type: "button", "aria-label": "Hide this section hint", on: event => {
        writeWindowPreference(key, true);
        event.currentTarget.parentElement.remove();
        mainEl.focus({ preventScroll: true });
      } }, "Hide"));
  }

  function menuItem(icon, label, count, targetView, extra, hint) {
    const active = view === targetView && !scopeFilter && !tagFilter;
    const button = el("button", {
      cls: "mi",
      type: "button",
      "aria-current": active ? "page" : null,
      "data-menu-view": targetView,
      title: label,
      on: () => goView(targetView, ""),
      ...extra,
    },
      iconSvg(icon),
      el("b", { text: label }),
      count > 0 && !(targetView === "note" && hint) ? el("i", { text: String(count) }) : null,  // no room for both beside the name
      hint ? el("i", { text: hint }) : null,
      (targetView === "inbox" || targetView === "msg") && count > 0 || targetView === "note" && hint ? el("span", { cls: "pip", "aria-hidden": "true" }) : null
    );
    const text = sectionHints[targetView];
    const description = el("span", { hidden: true, id: "section-description-" + targetView, text });
    button.setAttribute("aria-label", label + (count ? " (" + count + ")" : "") + (hint ? ", " + hint : ""));
    button.setAttribute("aria-describedby", description.id);
    button.appendChild(description);
    const title = button.title;
    button.addEventListener("mouseenter", () => { button.title = ""; scheduleMenuTip(button, text); });
    button.addEventListener("mouseleave", () => {
      button.title = title;
      if (document.activeElement !== button) hideMenuTip();
    });
    button.addEventListener("focus", () => scheduleMenuTip(button, text));
    button.addEventListener("blur", () => { if (tipTarget === button) hideMenuTip(); });
    return button;
  }

  function drawMenu() {
    hideMenuTip();
    const inboxCount = (records.inbox || []).length;
    const savedCount = (records.new || []).length;
    const memCount = records.active_count || 0;
    const scopes = allKnownScopes();

    const items = [
      el("button", {
        cls: "mi brand",
        type: "button",
        "aria-pressed": String(pinned),
        title: pinned ? "Let the menu fold away" : "Keep the menu open",
        on: () => { pinned = !pinned; draw(); },
      },
        iconSvg(pinned ? "pin" : "menu"),
        el("b", { text: "AIKB" }),
        el("i", { text: pinned ? "Pinned" : "Pin" })
      ),
      menuItem("inbox", "Inbox", inboxCount, "inbox",
        savedCount ? { title: "Inbox · " + savedCount + " saved without asking" } : null,
        savedCount ? savedCount + " saved" : ""),
      msgMeta.available ? menuItem("msg", "Messages", msgMeta.owner_unread || 0, "msg") : null,
      msgMeta.available ? menuItem("meld", "Mind Meld", 0, "meld") : null,
      (records.settings || {}).keep_history || records.history_kept ? menuItem("past", "History", 0, "past") : null,
      menuItem("mem", "Memories", memCount, "mem"),
      noteList.total || noteList.guides || noteList.message || records.note_reviews || view === "note" ? menuItem("note", "Notes", noteList.total, "note",
        records.note_reviews ? { title: "Notes · suggestions from " + records.note_reviews + (records.note_reviews === 1 ? " note" : " notes") + " to review" } : null,
        records.note_reviews ? records.note_reviews + " to review" : "") : null,
      menuItem("bot", "Assistants", 0, "bot"),
      menuItem("sync", "Sync and backup", 0, "sync",
        syncBehind ? { title: "AIKB has not synced for more than a day." } : null,
        syncBehind ? "Sync overdue" : ""),
      el("div", { cls: "menu-gap" }),
      el("div", { cls: "menu-section-label menu-section-row" }, "Scopes",
        whenFree(el("button", { cls: "ic", type: "button", title: "Add a scope", "aria-label": "Add a scope", "data-focus": "scope-add", on: () => addScope() }, iconSvg("plus")))),
      ...scopes.map(s => rowActions(el("button", {
        cls: "mi",
        type: "button",
        "aria-current": (view === "mem" && scopeFilter === s) ? "page" : null,
        title: recordScope(s),
        on: () => goView("mem", s),
      },
        el("span", { cls: scopeDotClass(s), "aria-hidden": "true" }),
        el("b", { text: recordScope(s) })
      ), () => scopeActions(s))),
      (records.tags || []).length ? el("div", { cls: "menu-section-label", text: "Tags" }) : null,
      ...[...(records.tags || [])].sort((a, b) => b.count - a.count || a.tag.localeCompare(b.tag)).slice(0, MENU_TAGS).map(t => el("button", {
        cls: "mi mi-tag", type: "button", title: t.tag,
        "aria-current": view === "mem" && sameTag(tagFilter, t.tag) ? "page" : null,
        on: () => goView("mem", "", null, null, t.tag),
      }, el("span", { cls: "tag-mark", "aria-hidden": "true", text: "#" }), el("b", { text: t.tag }), el("i", { text: String(t.count) }))),
      el("div", { cls: "sp" }),
      newerVersion ? el("button", { cls: "mi", type: "button", id: "menu-update", title: "AIKB " + newerVersion + " is out", "aria-label": "New version: AIKB " + newerVersion + " is out", on: () => goView("help", "") },
        iconSvg("down"), el("b", { text: "New version" }), el("span", { cls: "pip", "aria-hidden": "true" })) : null,
      menuItem("set", "Settings", 0, "set"),
      menuItem("feedback", "Feedback", feedbackNotes.length, "feedback"),
      menuItem("help", "Help and support", 0, "help"),
    ];
    fill(menuEl, ...items);
  }

  // --------------------------------------------------------------------------
  // Shared Controls
  // --------------------------------------------------------------------------

  let keysOpen = false;
  let takingKey = null;  // the action that waits for its new key

  const keyList = actions => actions.filter(a => keyOf[a]).map(a => comboWords(keyOf[a]) + " " + KEY_ACTIONS.find(([id]) => id === a)[1].replace(/^Inbox: ./, w => w.slice(-1).toUpperCase())).join(" · ");

  function shortcutSettings() {
    const preset = el("select", { id: "setting-key-preset", cls: "field-select", "data-focus": "setting-key-preset", "aria-label": "Shortcut preset" },
      ...Object.entries(KEY_PRESETS).map(([id, [name]]) => el("option", { value: id, text: name })));
    preset.value = keyPreset;
    const save = (id, own) => {
      useKeys([id, own]);
      writeWindowPreference("shortcuts", [keyPreset, ownKeys]);
    };
    preset.addEventListener("change", async () => {
      if (Object.keys(ownKeys).length && !await recordConfirm("Use the " + KEY_PRESETS[preset.value][0] + " keys?", "The keys you chose yourself are replaced.", "Use them")) {
        preset.value = keyPreset;
        return;
      }
      save(preset.value, {});
      draw("setting-key-preset");
    });
    const said = el("p", { cls: "muted", id: "key-said", role: "status" });
    const rows = KEY_ACTIONS.map(([action, words]) => {
      const button = el("button", { cls: "btn sm", type: "button", "data-key-action": action, "data-focus": "key-" + action,
        "aria-label": words + ": " + (comboWords(keyOf[action]) || "no key") + ". Change" }, comboWords(keyOf[action]) || "None");
      const stop = () => { takingKey = null; draw("key-" + action); };
      button.addEventListener("click", () => {
        takingKey = action;
        button.textContent = "Press a key…";
        said.textContent = "Esc keeps the old key. Backspace takes it away.";
      });
      button.addEventListener("blur", () => { if (takingKey === action) { takingKey = null; button.textContent = comboWords(keyOf[action]) || "None"; said.textContent = ""; } });
      button.addEventListener("keydown", async e => {
        if (takingKey !== action) return;
        if (e.key === "Tab") return;
        e.preventDefault();
        e.stopPropagation();
        const combo = comboOf(e);
        if (!combo || e.repeat) return;
        if (combo === "escape") return stop();
        if (combo !== "backspace") {
          const other = actionOf.get(combo);
          if (RESERVED_KEYS.has(combo) || (combo === "enter" && action !== "open")) { said.textContent = comboWords(combo) + " already does something else on your computer. Press another key."; return; }
          if (other && other !== action) { said.textContent = comboWords(combo) + " is used for “" + KEY_ACTIONS.find(([id]) => id === other)[1] + "”. Press another key."; return; }
        }
        const own = { ...ownKeys, [action]: combo === "backspace" ? null : combo };
        if (own[action] === presetKey(action)) delete own[action];
        takingKey = null;
        save(keyPreset, own);
        draw("key-" + action);
      });
      return el("div", { cls: "key-row" }, el("span", { text: words }), button);
    });
    const details = el("details", { cls: "key-details", id: "key-details" }, el("summary", { text: "Change single keys" }), el("div", { cls: "key-grid" }, ...rows), said,
      Object.keys(ownKeys).length ? el("button", { cls: "btn sm", type: "button", on: () => { save(keyPreset, {}); draw("setting-key-preset"); } }, "Back to the " + KEY_PRESETS[keyPreset][0] + " keys") : null);
    details.open = keysOpen;
    details.addEventListener("toggle", () => { keysOpen = details.open; });
    return el("div", { cls: "setting-row setting-keys" },
      el("div", { cls: "setting-info" },
        el("div", { cls: "setting-title", text: "Keyboard shortcuts" }),
        el("div", { cls: "setting-desc", text: "Start from the keys you know, then change any of them." })),
      el("div", {}, preset),
      details);
  }

  function keyHint(k) {
    if (!k) return null;
    const combo = Object.hasOwn(keyOf, k) ? keyOf[k] : k;
    if (!combo || (combo.length === 1 && !singleKeyShortcuts)) return null;
    return el("kbd", { text: combo === k ? k : comboWords(combo) });
  }

  let waiting = new Set(), waitingFocus = null;
  const availableWhenFree = new WeakMap();

  function startAction() {
    busy = true;
    waitingFocus = document.activeElement;
    for (const button of document.querySelectorAll("button")) {
      if (availableWhenFree.has(button)) updateAvailability(button);
    }
  }

  function release() {
    busy = false;
    for (const button of waiting) updateAvailability(button);
    if (waitingFocus?.isConnected && document.activeElement === document.body) waitingFocus.focus({ preventScroll: true });
    waiting.clear();
    waitingFocus = null;
  }

  function updateAvailability(button) {
    if (busy) waiting.add(button);
    button.disabled = busy || !availableWhenFree.get(button)();
  }

  function actionBtn(label, k, onClick, variant, extra, available) {
    const button = el("button", {
      cls: "btn" + (variant ? " " + variant : ""),
      type: "button",
      on: onClick,
      ...(extra || {}),
    }, label, keyHint(k));
    return extra && "disabled" in extra ? button : whenFree(button, available);
  }

  function whenFree(button, available = () => true) {
    availableWhenFree.set(button, available);
    updateAvailability(button);
    return button;
  }

  function wideToggleBtn() {
    return el("button", {
      cls: "ic hide",
      type: "button",
      title: wide ? "Use a comfortable reading width" : "Use the full width",
      "aria-pressed": String(wide),
      on: () => { wide = !wide; draw(); },
    }, iconSvg("wide"), wide ? "Narrower text" : "Full width");
  }

  // --------------------------------------------------------------------------
  // API Helpers (format 3)
  // --------------------------------------------------------------------------

  let overviewTurn = 0, overviewShown = 0;

  let overviewKeeps = false, overviewRun = null;

  /** Ends when the newest answer is on the screen, also for the caller of an older one. */
  function refreshOverview(keepSelection, focusTarget) {
    if (keepSelection) overviewKeeps = true;
    return overviewRun = readOverview(focusTarget);
  }

  async function readOverview(focusTarget) {
    for (const [memory, read] of choicesCache) if (read.status === "error") choicesCache.delete(memory);
    const turn = ++overviewTurn;
    const now = await recordApi().get_overview();
    if (turn < overviewShown) return overviewRun;  // an answer older than the one already here is out of date
    overviewShown = turn;
    STATE = now;
    const workspaceId = STATE.workspace?.workspace_id;
    if (workspaceId) loadDraftsFromStorage(workspaceId);
    if (foldWorkspace !== workspaceId) {
      noteReview = null;
      noteSelection = null;
      noteMode = "todo";
      foldWorkspace = workspaceId;
      windowPreferences = STATE.workspace?.window_preferences || {};
      useKeys(windowPreferences.shortcuts);
      const folded = windowPreferences["notes-fold"];
      const [all, exceptions] = Array.isArray(folded) && Array.isArray(folded[1]) ? folded : [false, []];
      foldAllNotes = all;
      foldedNotes = new Set(exceptions);
    }
    const prefs = STATE.prefs || {};
    applyTheme(prefs.theme || "dark");
    singleKeyShortcuts = prefs.single_key_shortcuts !== false;
    if (STATE.workspace && STATE.workspace.records && !searchQuery && !scopeFilter && !tagFilter && !showDeleted && sorts.mem.value === "newest") {
      pageReqId++;  // a list that was asked for earlier no longer counts
      records = STATE.workspace.records;
      recordScopeNames = records.scope_names || {};
      memoryListKey = memoryKey();
      if (typeof records.total_memories === "number") {
        totalMemories = records.total_memories;
      } else {
        totalMemories = (records.memories || []).length;
      }
    } else {
      await loadMemories(false, true);
    }
    if (overviewKeeps && openMemory) {
      const was = openMemory;
      openMemory = (records.memories || []).find(m => m.memory === openMemory.memory) || null;
      if (!openMemory) { settlingCustom = null; if (view === "mem") editing = false; leftTheList(was); }
    }
    overviewKeeps = false;
    const inboxLen = (records.inbox || []).length;
    if (inboxAt >= inboxLen) inboxAt = Math.max(0, inboxLen - 1);
    if (recordApi() && typeof recordApi().messages_summary === "function") {
      try {
        const ms = await recordApi().messages_summary();
        if (ms && ms.status === "ok") {
          msgMeta.available = Boolean(ms.available);
          msgMeta.owner_unread = ms.owner_unread || 0;
        }
        if (msgMeta.available) {
          const known = await recordApi().assistant_mailboxes();
          if (known && known.status === "ok") mailboxes = known;
        }
      } catch (_) {
        // Keep previous state on transient error
      }
    }
    draw(focusTarget);
  }

  // Reads everything first, then changes the data and the page in one step, or neither. Never stops a read someone asked for.
  async function readQuietly() {
    if (overviewTurn !== overviewShown || (view === "mem" && memoryListKey !== memoryKey())) return false;  // a read is on its way
    const api = recordApi(), key = memoryKey(), at = [overviewTurn, pageReqId, navigationVersion].join();
    const now = await api.get_overview();
    const plain = !searchQuery && !scopeFilter && !tagFilter && !showDeleted && sorts.mem.value === "newest";
    const list = plain ? now.workspace?.records : await api.record_overview(searchQuery, scopeFilter, showDeleted, null, sorts.mem.value, tagFilter);
    const mail = await api.messages_summary().catch(() => null);
    if (!list || !calm() || key !== memoryKey() || at !== [overviewTurn, pageReqId, navigationVersion].join() ||
      now.workspace.workspace_id !== STATE?.workspace?.workspace_id) return false;
    const front = inboxRows()[inboxAt]?.id;
    pageReqId++;  // an older answer no longer counts
    STATE = now;
    records = list;
    memoryListKey = key;
    recordScopeNames = records.scope_names || {};
    totalMemories = typeof records.total_memories === "number" ? records.total_memories : (records.memories || []).length;
    if (mail?.status === "ok") msgMeta.owner_unread = mail.owner_unread || 0;
    const rows = inboxRows(), still = rows.findIndex(p => p.id === front);
    inboxAt = still >= 0 ? still : Math.max(0, Math.min(inboxAt, rows.length - 1));
    if (view === "inbox" && rows[inboxAt]?.id !== front) draw();  // another suggestion: no button keeps the focus, or Enter could approve it unread
    else if (view === "inbox" || view === "mem") keepPlace(drawAsTyped);
    else drawMenuInPlace();
    return true;
  }

  // Nothing is being written, chosen, read closely or saved, so the page may be drawn again under the person's hands
  function calm() {
    const at = document.activeElement, chosenText = window.getSelection();
    return !busy && !loadingMore && !rowMenu && !editing && !adding && !composingMsg && !openMemory && !openNote && !noteReview &&
      !savedSelected && !memorySelected && !inboxSelected && !msgSelected && !noteSelection &&
      !(view === "feedback" && (feedbackEdit || feedbackReview || feedbackSelected.size)) &&
      !document.querySelector("dialog[open]") && !mainEl.querySelector(".label-editor:not([hidden])") &&
      !(chosenText && !chosenText.isCollapsed && mainEl.contains(chosenText.anchorNode)) &&
      !(mainEl.contains(at) && /^(INPUT|SELECT|TEXTAREA)$/.test(at.tagName) && !["q", "note-q"].includes(at.id));
  }

  function drawAsTyped() {
    if (["q", "note-q"].includes(document.activeElement?.id)) drawAroundCursor();
    else drawInPlace();
  }

  function keepPlace(redraw) {
    const top = mainEl.querySelector(".body")?.scrollTop || 0;
    const open = [...mainEl.querySelectorAll("details[open] > summary")].map(s => s.textContent);
    redraw();
    for (const s of mainEl.querySelectorAll("details > summary")) if (open.includes(s.textContent)) s.parentNode.open = true;
    if (mainEl.querySelector(".body")) mainEl.querySelector(".body").scrollTop = top;
  }

  // What an assistant or a sync saved while the window was open
  let seenMark = null, catching = false, syncBehind = false;
  async function catchUp() {
    if (catching) return;
    catching = true;
    try {
      const res = await recordApi().whats_new().catch(() => null);
      if (res?.status !== "ok") return;
      if (syncBehind !== res.sync_behind) {
        syncBehind = res.sync_behind;
        drawMenuInPlace();
      }
      if (res.mark === seenMark || !calm()) return;
      if (view === "mem" && records.paged) return;  // more pages are open
      if (!await readQuietly()) return;
      if (view === "note" && !await loadNotesQuietly()) return;
      seenMark = res.mark;
    } catch (_) {
      // The next look tries again
    } finally {
      catching = false;
    }
  }

  async function watchNews() {
    await Promise.all([catchUp(), loadFeedback(), view === "sync" && !syncing ? readSyncOverview() : null]);
    setTimeout(watchNews, 3000);
  }

  async function loadMemories(append, skipDraw) {
    const req = ++pageReqId;
    const key = memoryKey();
    if (append && memoryListKey !== key) append = false;
    if (append) loadingMore = true;
    try {
      const res = await recordApi().record_overview(
        searchQuery,
        scopeFilter,
        showDeleted,
        append ? records.next_page : null,
        sorts.mem.value,
        tagFilter
      );
      if (req !== pageReqId || key !== memoryKey()) return;
      memoryListKey = key;
      if (append) {
        records = {
          ...res,
          paged: true,
          memories: [...(records.memories || []), ...(res.memories || [])],
          rejections: [...(records.rejections || []), ...(res.rejections || [])],
        };
        recordScopeNames = records.scope_names || {};
        if ((records.memories || []).length > totalMemories) {
          totalMemories = records.memories.length;
        }
      } else {
        records = res;
        recordScopeNames = records.scope_names || {};
        if (typeof res.total_memories === "number") {
          totalMemories = res.total_memories;
        } else {
          totalMemories = (res.memories || []).length;
        }
      }
      if (openMemory) {
        const was = openMemory;
        openMemory = (records.memories || []).find(m => m.memory === openMemory.memory) || null;
      if (!openMemory) { settlingCustom = null; if (view === "mem") editing = false; leftTheList(was); }
      }
      const inboxLen = (records.inbox || []).length;
      if (inboxAt >= inboxLen) inboxAt = Math.max(0, inboxLen - 1);
      if (skipDraw) return;
      // The list can arrive late, when someone already went on: a button or row keeps the focus too.
      if (view === "mem" && adding && $("add-who")) {  // the list is not on screen, so what is being written stays untouched
        drawMenuInPlace();
        $("add-who").dispatchEvent(new Event("readers"));
      }
      else if (/^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement?.tagName)) drawAroundCursor();
      else drawInPlace();
    } finally {
      if (append) loadingMore = false;
    }
  }

  // Asks when a text looks like a password or key. False when it must not be saved.
  function topicInput(id, value) {
    const input = el("input", { id, cls: "field-input", type: "text", maxlength: "60", placeholder: "Such as home address", "aria-describedby": id + "-help" });
    input.value = value || "";
    return input;
  }

  function topicField(input) {
    return el("div", { cls: "topic-field" },
      el("label", { cls: "field-label", for: input.id, text: "Topic (optional)" }), input,
      el("p", { cls: "muted", id: input.id + "-help", text: "What this is about, in a few words. It helps your assistants find it." }));
  }

  async function mayKeep(text, topic = "") {
    const preview = await recordApi().record_screen(text, false, topic || "");
    const verdict = (preview.items || [])[0];
    if (!verdict || verdict.status === "blocked") {
      showToast(preview.message || "This looks like a password, key or hidden instruction, so AIKB did not save it.", "err");
      return false;
    }
    return verdict.status !== "warn" || await recordConfirm("Review before saving", verdict.reasons.map(recordReason).join("\n"), "Save");
  }

  async function undoRevision(revision, kind) {
    let preview = await recordApi().record_preview_undo(revision);
    while (preview.status === "ok" || preview.status === "confirmation_required") {
      if (preview.needs_confirmation || preview.status === "confirmation_required") {
        const who = accessWords(preview, Object.keys(preview.changes || {}).length > 1);
        const summary = [formatAffected(preview), who].filter(Boolean).join("\n");
        if (kind === "labels" && !summary && preview.status === "ok") {
          const result = await recordApi().record_undo(revision, preview.confirmation);
          if (result.status !== "confirmation_required") return result;
          preview = result;
          continue;
        }
        if (!await recordConfirm("Undo this change?",
          (preview.warning || "This may affect later changes.") + (summary ? "\n" + summary : ""), "Undo")) return null;
      }
      const result = await recordApi().record_undo(revision, preview.confirmation);
      if (result.status !== "confirmation_required") return result;
      preview = result;
    }
    return preview;
  }

  let undoWaits = false;
  async function runUndo(revision, undoKind) {
    if (!revision || undoWaits || document.querySelector("dialog[open]")) return;
    const kind = undoKind || (revision === lastUndoRevision ? lastUndoKind : null);
    undoWaits = true;  // Undo is offered while the list still refreshes
    while (busy) await new Promise(done => setTimeout(done, 50));
    undoWaits = false;
    startAction();
    try {
      const res = await undoRevision(revision, kind);
      if (!res) return;
      if (res.status === "ok") {
        historyCache.clear();
        choicesCache.clear();
        const entries = Object.values(res.affected || {});
        const removedOnly = entries.length > 0 && entries.every(([b, a]) => b != null && a == null);
        const restoredOnly = entries.length > 0 && entries.every(([b, a]) => b == null && a != null);
        let msg;
        if (kind === "approve" || (removedOnly && view === "inbox")) {
          msg = res.undoable
            ? "Approval undone. The memory was removed. Undo brings it back."
            : "Approval undone. The memory was removed.";
        } else if (restoredOnly) {
          msg = "Memory restored.";
        } else {
          const affected = formatAffected(res);
          msg = "Change undone." + (affected ? " " + affected : "");
        }
        showToast(msg, "ok", res.undoable ? res.revision : null, null, "undo");
        await refreshOverview(true);
        if (kind === "note-memories") await loadNotes(false);
      } else {
        showToast(res.status === "already_undone" ? "Already undone." : res.message || "Undo unavailable.", "warn");
      }
    } catch (e) {
      showToast("Could not undo that change. Refresh and try again.", "err");
    } finally {
      release();
      draw(noteReview?.groups && view === "note" && !openNote ? "note-review-all" : "primary");
    }
  }

  // --------------------------------------------------------------------------
  // Inbox Decision Logic (strictly matches record_owner.js + BUILD.md rules)
  // --------------------------------------------------------------------------

  async function decideInbox(proposal, action, editedText, topic = null) {
    if (!proposal || busy) return;
    if (action === "discard") {
      const ok = await recordConfirm(
        "Discard this suggestion?",
        "Its file is damaged and cannot be shown.",
        "Discard"
      );
      if (!ok) return;
    }
    const labels = action === "approve" && chosenLabels("inbox:" + proposal.id);
    if (labels && !labels.scopes.length) return showToast(scopeRequired, "warn");
    const scopes = labels && (labels.scopes.length !== 1 || labels.scopes[0] !== proposal.scope) ? labels.scopes : null;
    const tags = labels ? tagsForSave(labels) : [];
    let redraw = false;
    startAction();
    try {
      if (action === "later") {
        const res = await recordApi().record_inbox_decide(proposal.id, "later");
        if (res.status !== "ok") {
          showToast(res.message || "The suggestion is still at the front. Try again.", "err");
          return;
        }
        inboxLater.delete(proposal.id);
        inboxLater.add(proposal.id);
        editing = false;
        shownFact = "";
        showToast("Moved to the end of your inbox.", "");
        redraw = true;
        return;
      }

      const callDecide = confirmed => recordApi().record_inbox_decide(
        proposal.id,
        action,
        editedText === undefined ? null : editedText,
        proposal.seen || null,
        confirmed, topic, scopes, tags.length ? tags : null
      );

      let res = await callDecide(null);
      if (res.status === "confirm") {
        const ok = await recordConfirm(
          action === "reject" ? "Review before rejecting" : "Review before saving",
          (res.reasons || []).map(recordReason).join("\n"),
          action === "reject" ? "Reject" : "Approve"
        );
        if (!ok) return;
        res = await callDecide(res.reasons);
      }

      if (res.status === "changed") {
        showToast(res.message || "This suggestion changed. Review it again.", "warn");
        shownFact = "";
        await refreshOverview(false, "primary");
        return;
      }

      if (res.status !== "ok") {
        showToast(res.message || "Could not complete that decision.", "err");
        return;
      }

      clearDraft("inbox:" + proposal.id);
      clearDraft(labelDraftKey("inbox:" + proposal.id));
      redraw = true;
      editing = false;
      shownFact = "";
      historyCache.clear();
      const firstChange = (res.changes || [])[0];
      const undoRev = firstChange && firstChange.revision ? firstChange.revision : null;
      const defaultMsg = action === "approve"
        ? "Saved to " + (scopes || [proposal.scope]).map(recordScope).join(" + ")
        : action === "reject" ? "Rejected" : "Discarded";
      showToast((firstChange && firstChange.message) || defaultMsg, "ok", undoRev, null, action);

      await refreshOverview(false);

      for (const match of res.delete_matches || []) {
        const ok = await recordConfirm(
          "Delete saved memory too?",
          match.text + "\nOlder copies stay in the history and in backups.",
          "Delete"
        );
        if (ok) {
          const delRes = await recordApi().record_delete(match.memory, match.tips);
          if (delRes.status === "ok") {
            const delChange = (delRes.changes || [])[0];
            showToast("Deleted saved memory. Older copies stay in the history and in backups.", "ok", delChange && delChange.revision);
            await refreshOverview(false);
          } else {
            showToast(delRes.message || "Could not delete saved memory.", "err");
          }
        }
      }
    } catch (e) {
      showToast("Could not complete that action. Refresh and try again.", "err");
    } finally {
      release();
      if (redraw) draw("primary");
    }
  }

  // --------------------------------------------------------------------------
  // Memory Actions (Edit, Delete, Add/Paste, Settle, Unfinished)
  // --------------------------------------------------------------------------

  async function saveEditor() {
    const input = $("editor-input");
    if (!input || busy) return;
    const text = input.value.trim();
    const topic = $("editor-topic")?.value.trim() ?? "";
    if (!text) {
      showToast("Enter the memory text first.", "warn");
      input.focus();
      return;
    }

    if (view === "inbox") {
      const proposal = inboxRows()[inboxAt];
      if (proposal) await decideInbox(proposal, "approve", text, topic);
      return;
    }

    if (settlingCustom) {
      startAction();
      try {
        if (!await mayKeep(text, topic)) return input.focus();
        const res = await settle(settlingCustom.memory, text, settlingCustom.scopes || [settlingCustom.scope], settlingCustom.tips, topic);
        if (!res) return input.focus();
        if (res.status !== "ok") {
          showToast(res.message || "AIKB could not confirm that this was saved. Look at your list before you try again.", "err");
          await refreshOverview(true);
          return;
        }
        clearSettleDrafts(settlingCustom.memory);
        editing = false;
        settlingCustom = null;
        historyCache.clear();
        choicesCache.clear();
        showToast("Your choice was saved.", "ok");
        await refreshOverview(true);
      } finally {
        release();
        draw();
      }
      return;
    }

    if (!openMemory) return;
    startAction();
    try {
      if (!await mayKeep(text, topic)) return input.focus();
      const res = await recordApi().record_replace(openMemory.memory, text, openMemory.tips, true, topic);
      if (res.status !== "ok") {
        showToast(res.message || "AIKB could not confirm that this was saved. Look at your list before you try again. Your text is still in the box.", "err");
        await refreshOverview(true);
        return;
      }
      clearDraft("mem:" + openMemory.memory);
      editing = false;
      historyCache.clear();
      const ch = (res.changes || [])[0];
      showToast("Saved changes.", "ok", ch && ch.revision);
      await refreshOverview(true);
    } catch (e) {
      showToast("Could not save changes. Refresh and try again.", "err");
    } finally {
      release();
      draw();
    }
  }

  async function deleteMemory(memory) {
    if (!memory || busy) return;
    const ok = await recordConfirm(
      "Delete memory?",
      (memory.value || memory.text || "") + "\n\nOlder copies stay in the history and in backups.",
      "Delete"
    );
    if (!ok) return;
    startAction();
    try {
      const res = await recordApi().record_delete(memory.memory, memory.tips);
      if (res.status !== "ok") {
        showToast(res.message || "AIKB could not confirm that this was deleted. Look at your list before you try again.", "err");
        return;
      }
      openMemory = null;
      editing = false;
      shownFact = "";
      historyCache.clear();
      const ch = (res.changes || [])[0];
      showToast("Deleted. Older copies stay in the history and in backups.", "ok", ch && ch.revision);
      await refreshOverview(false, "list-row");
    } catch (e) {
      showToast("AIKB could not confirm that this was deleted. Look at your list before you try again.", "err");
    } finally {
      release();
      draw("list-row");
    }
  }

  async function saveNewMemory() {
    if (busy) return;
    const textEl = $("add-text");
    const scopeEl = $("add-scope");
    if (!textEl || !scopeEl) return;
    const text = textEl.value;
    const labels = chosenLabels("add");
    const selected = labels?.scopes || [scopeEl.value];
    if (!selected.length) return;
    let projectScope;
    if (selected.includes("new")) {
      const projEl = $("add-project");
      const project = projectSlug(projEl ? projEl.value : "");
      if (!/^[a-z0-9][a-z0-9_-]{0,58}$/.test(project)) {
        showToast("Enter a project name using letters, numbers, spaces, or hyphens.", "warn");
        if (projEl) projEl.focus();
        return;
      }
      projectScope = "work/" + project;
    }
    const scopes = [...new Set(selected.map(scope => scope === "new" ? projectScope : scope))];
    const tags = labels ? tagsForSave(labels) : [];
    const scope = scopes[0];

    startAction();
    try {
      const topic = addPasteMode ? "" : $("add-topic")?.value.trim() ?? "";
      const preview = await recordApi().record_screen(text, addPasteMode, topic);
      if (preview.status !== "ok") {
        showToast(preview.message || "This looks like a password, key or hidden instruction, so AIKB did not save it.", "err");
        return;
      }
      if (!preview.items || !preview.items.length) {
        showToast("Enter a memory first.", "warn");
        textEl.focus();
        return;
      }
      const flagged = preview.items.filter(item => item.status !== "clean");
      if (flagged.length) {
        const summary = flagged.map(item => item.text + "\n" + item.reasons.map(recordReason).join("\n")).join("\n\n");
        const ok = await recordConfirm("Review before saving", summary + (flagged.some(item => item.status === "blocked") ? "\n\nBlocked text will be skipped." : ""), "Save");
        if (!ok) return;
      }
      const res = await recordApi().record_add(text, scope, addPasteMode, true, topic,
        scopes.length > 1 ? scopes : null, tags.length ? tags : null);
      if (res.status !== "ok" && !(res.changes && res.changes.length)) {
        showToast(res.message || "AIKB could not confirm that this was saved. Look at your list before you try again.", "err");
        return;
      }
      if (res.status === "ok") {
        clearDraft("add");
        clearDraft(labelDraftKey("add"));
        addProjectValue = "";
        adding = false;
        addScopeValue = scope;
      }
      const ch = (res.changes || []).find(c => c.revision);
      const summaryMsg = res.message || (res.changes || []).map(c => c.message).join(". ") || "Saved.";
      showToast(summaryMsg, res.status === "ok" ? "ok" : "warn", ch && ch.revision);
      if (res.status === "ok") await refreshOverview(false, "add-btn");
      else await loadMemories(false);
    } catch (e) {
      showToast("AIKB could not confirm that this was saved. Look at your list before you try again.", "err");
    } finally {
      release();
    }
  }

  // --------------------------------------------------------------------------
  // Quiet Facts Line & Expandable Details
  // --------------------------------------------------------------------------

  function toggleFact(key, memoryId) {
    shownFact = shownFact === key ? "" : key;
    draw();
    if (shownFact === "hist" && memoryId && !historyCache.has(memoryId)) {
      recordApi().record_history(memoryId).then(detail => {
        historyCache.set(memoryId, detail);
        if (shownFact === "hist") draw();
      }).catch(() => {
        historyCache.set(memoryId, { status: "error", message: "The history could not be read. Try again." });
        if (shownFact === "hist") draw();
      });
    }
  }

  function renderFactsLine(container, opts) {
    const { whoPrefix, sourceLabel, sourceDetail, dateLabel, memoryId } = opts;
    const scopes = opts.scopes || [opts.scope];
    const scopeWords = scopes.map(recordScope).join(" + ");
    const readers = readersForScopes(scopes);
    const whoText = !readers ? UNCHECKED : readers.length
      ? formatReaders(readers) + " " + whoPrefix
      : "Only you " + whoPrefix;

    const factBtn = (key, label) => el("button", {
      type: "button",
      "aria-expanded": String(shownFact === key),
      on: () => toggleFact(key, memoryId),
    }, label);

    const row = el("div", { cls: "facts" },
      factBtn("who", whoText),
      sourceLabel ? factBtn("src", sourceLabel) : null,
      factBtn("scope", scopeWords),
      memoryId ? factBtn("hist", "History") : null
    );
    container.appendChild(row);

    if (!shownFact) return;

    const more = el("div", { cls: "more" });
    if (shownFact === "who") {
      more.appendChild(el("p", {
        text: !readers ? UNCHECKED + ". See Assistants for what each one is allowed to read." : readers.length
          ? "Through AIKB search: " + readers.map(assistantName).join(", ") + "."
          : "Only you. No assistant currently has access to " + scopeWords + ".",
      }));
      more.appendChild(el("p", {
        text: "This covers AIKB's own search only. An assistant with access to your files can read them anyway.",
      }));
    } else if (shownFact === "src") {
      more.appendChild(el("p", { text: sourceDetail || sourceLabel }));
      if (dateLabel) more.appendChild(el("p", { text: dateLabel }));
    } else if (shownFact === "scope") {
      more.appendChild(el("p", { text: scopes.length > 1 ? "In " + scopes.length + " scopes: " + scopes.map(recordScope).join(", ") + ". An assistant that can read any of them can read this." : "Scope: " + scopeWords + "." }));
    } else if (shownFact === "hist" && memoryId) {
      const detail = historyCache.get(memoryId);
      if (!detail) {
        more.appendChild(el("p", { text: "Loading history…" }));
      } else if (detail.status !== "ok") {
        more.appendChild(el("p", { text: detail.message || "The history could not be read. Try again." }));
      } else {
        const history = detail.history || [];
        const byRev = new Map(history.map(h => [h.revision, h]));
        const ordered = [];
        const seen = new Set();
        function visit(h) {
          if (!h || seen.has(h.revision)) return;
          seen.add(h.revision);
          for (const p of h.entry.parents || []) visit(byRev.get(p));
          ordered.push(h);
        }
        [...history].sort((a, b) => (a.record.created_at || "").localeCompare(b.record.created_at || "")).forEach(visit);
        for (const h of ordered.reverse()) {
          const item = el("div", { cls: "hist-item" });
          const inactive = h.active && !h.dismissed ? "" : " · Inactive";
          item.appendChild(el("div", {
            cls: "hist-meta",
            text: h.label + " · " + recordDate(h.record.created_at) + inactive +
              (h.revision === detail.auto_saved_revision ? " · " + assistantName(detail.assistant) : ""),
          }));
          const earlier = (h.entry.parents || []).map(p => byRev.get(p)?.entry.value).filter(v => v != null);
          if (earlier.length && h.entry.kind !== "add") {
            item.appendChild(el("div", { cls: "hist-prev", text: "Previous: " + earlier.join(" / ") }));
          }
          if (h.entry.value != null) {
            item.appendChild(el("div", { cls: "hist-val", text: h.entry.value }));
            if (h.entry.topic) item.appendChild(el("div", { cls: "muted", text: "Topic: " + h.entry.topic }));
          }
          if (h.can_undo) {
            item.appendChild(el("button", {
              cls: "btn sm",
              type: "button",
              "aria-label": "Undo " + h.label + " " + (h.entry.value || ""),
              on: () => runUndo(h.revision),
            }, "Undo"));
          }
          more.appendChild(item);
        }
        if (!ordered.length) more.appendChild(el("p", { text: "No history entries." }));
      }
    }
    container.appendChild(more);
  }

  // --------------------------------------------------------------------------
  // View: Inbox
  // --------------------------------------------------------------------------

  async function changeSaved(action, rows) {
    if (busy || !rows.length) return;
    startAction();
    try {
      const api = recordApi();
      if (action === "Keep") {
        const res = await api.record_seen(rows.map(row => row.memory));
        if (res.status !== "ok") throw new Error(res.message);
      } else {
        if (action === "Remove" && !await recordConfirm("Remove " + rows.length +
          (rows.length === 1 ? " memory?" : " memories?"), "Your assistants will no longer see them.", "Remove")) return;
        let message = "";
        for (const row of rows) {
          const detail = await api.record_history(row.memory);
          if (detail.status !== "ok" || detail.tips.length !== 1 ||
              detail.tips[0] !== detail.auto_saved_revision) {
            message = "A memory changed. Check the list again.";
            continue;
          }
          if (action === "Edit") {
            if (view !== "inbox") return;
            view = "mem";
            scopeFilter = "";
            searchQuery = "";
            showDeleted = false;
            openMemory = { ...row, date: row.at, value: detail.value, tips: detail.tips, reasons: detail.reasons };
            editing = true;
            shownFact = "";
            return;
          }
          const res = await api.record_delete(row.memory, detail.tips);
          if (res.status !== "ok") message = res.message || "A memory could not be removed.";
        }
        if (message) showToast(message, "warn");
      }
      savedSelected = null;
      historyCache.clear();
      await refreshOverview(false);
    } catch (error) {
      showToast(error.message || "Check the list and try again.", "warn");
    } finally {
      release();
      draw();
    }
  }

  function drawSaved() {
    const rows = records.new || [];
    if (!rows.length) return null;
    const button = (label, on) => actionBtn(label, "", on, "sm");
    const visible = rows.map(row => [row.memory, row]);
    if (savedSelected) {
      const present = new Set(visible.map(([id]) => id));
      for (const id of savedSelected.rows.keys()) if (!present.has(id)) savedSelected.rows.delete(id);
    }
    const selection = savedSelected && selectionControls(savedSelected, visible,
      [["Keep", rows => changeSaved("Keep", rows)], ["Remove", rows => changeSaved("Remove", rows)]],
      () => { savedSelected = null; draw("saved-select"); }, undefined, "saved");
    const section = el("section", { cls: "card saved-review" },
      el("h2", { text: "Saved without asking" }),
      selection ? selection.bar : el("button", { cls: "btn sm", type: "button", "data-focus": "saved-select",
        on: () => { savedSelected = newSelection(); draw("saved-select-all"); } }, "Select"));
    for (const row of rows) {
      const input = selection?.checkbox(row.memory, row.text);
      const savedActions = ["Keep", "Edit", "Remove"].map(action => [action, () => changeSaved(action, [row])]);
      const item = el("div", { cls: "item-box", tabindex: input ? null : "0" },
        el("p", { cls: "saved-text" }, input, row.text),
        el("p", { cls: "muted", text: [assistantName(row.assistant), recordScope(row.scope), recordDate(row.at)].join(" · ") }),
        !savedSelected ? el("div", { cls: "btn-row" },
          ...savedActions.map(([label, run]) => button(label, run))) : null);
      section.append(rowActions(item, () => [copyTextAction(row.text), ...savedActions], selection, row.memory, input || item));
    }
    return section;
  }

  function closeInboxSelection() {
    const at = inboxRows().findIndex(row => row.id === inboxReturn);
    if (at >= 0) inboxAt = at;
    inboxSelected = null;
    draw("inbox-select");
  }

  async function changeInbox(action, rows) {
    if (busy) return;
    const changed = action === "approve" ? rows.filter(changedProposal).length : 0;
    const left = changed ? " " + changed + (changed === 1 ? " has changes of yours. Open it to approve it." : " have changes of yours. Open them to approve them.") : "";
    if (changed) rows = rows.filter(row => !changedProposal(row));
    if (!rows.length) return showToast(left.trim(), "warn");
    startAction();
    try {
      const result = await recordApi().record_inbox_decide_many(rows.map(({id, seen}) => ({id, seen})), action);
      if (result.status !== "ok") throw new Error(result.message);
      inboxSelected = newSelection();
      historyCache.clear();
      showToast(result.count + (action === "approve" ? " approved." : " rejected.") +
        (result.closer ? " " + result.closer + (result.closer === 1 ? " needs" : " need") + " a closer look." : "") +
        (result.skipped ? " " + result.skipped + " skipped." : "") + left, "ok", null);
      await refreshOverview(false, "inbox-done");
      const still = new Set((records.inbox || []).map(row => row.id));
      for (const { id } of rows) if (!still.has(id)) {
        clearDraft("inbox:" + id);
        clearDraft(labelDraftKey("inbox:" + id));
      }
    } catch (error) {
      showToast(error.message || "Could not review suggestions.", "warn");
    } finally {
      release();
    }
  }

  function drawInbox() {
    const inbox = inboxRows();
    const sort = sortControl("inbox", before => {
      const id = inboxRows(before)[inboxAt]?.id;
      inboxAt = Math.max(0, inboxRows().findIndex(row => row.id === id));
      if (inboxSelected) inboxSelected.anchor = null;
      draw("inbox-sort");
    });
    const refresh = el("button", { cls: "ic", type: "button", title: "Refresh",
      on: () => refreshOverview(false) }, iconSvg("refresh"), "Refresh");
    function proposalActions(proposal, at) {
      function open(edit = false) {
        inboxAt = at;
        inboxSelected = savedSelected = null;
        editing = edit;
        shownFact = "";
        draw(edit ? undefined : "primary");
      }
      return proposal.unreadable ? [["Discard", () => decideInbox(proposal, "discard")]] : [
        ["Open", () => open()], copyTextAction(proposal.text),
        chosenLabels("inbox:" + proposal.id)?.scopes.length === 0 || (inboxSelected && changedProposal(proposal)) ? null : ["Approve", () => decideInbox(proposal, "approve")],
        ["Edit", () => open(true)], ["Reject", () => decideInbox(proposal, "reject")],
        ["Later", () => decideInbox(proposal, "later")],
      ];
    }
    if (inboxSelected) {
      const rows = inboxRows(sorts.inbox.value, false).filter(row => !row.unreadable);
      const present = new Set(rows.map(row => row.id));
      for (const id of inboxSelected.rows.keys()) if (!present.has(id)) inboxSelected.rows.delete(id);
      const selection = selectionControls(inboxSelected, rows.map(row => [row.id, row]),
        [["Approve", rows => changeInbox("approve", rows)], ["Reject", rows => changeInbox("reject", rows)]],
        closeInboxSelection, undefined, "inbox");
      return [
        el("div", { cls: "top" }, el("h1", { text: "Inbox" }), el("div", { cls: "sp" }), sort, refresh),
        el("div", { cls: "body" }, selection.bar,
          ...rows.map(row => {
            const check = selection.checkbox(row.id, row.text);
            const item = el("div", { cls: "row row-static" }, check, el("span", { cls: "row-text", text: row.text }),
              el("small", { text: [assistantName(row.assistant), recordScope(row.scope), recordDate(row.at)].join(" · ") }));
            return rowActions(item, () => proposalActions(row, inbox.findIndex(p => p.id === row.id)), selection, row.id, check);
          }),
          !rows.length ? el("p", { cls: "muted", text: "No suggestions to select." }) : null, drawSaved()),
      ];
    }
    if (!inbox.length) {
      return [
        el("div", { cls: "top" },
          el("h1", { text: "Inbox" }),
          el("div", { cls: "sp" }),
          sort, refresh
        ),
        el("div", { cls: "body" },
          el("div", { cls: (records.new || []).length ? "read" : "empty" },
            el("div", { cls: "empty-inner" },
              el("p", { text: "Nothing is waiting for you." }),
              el("button", { cls: "btn", type: "button", "data-focus": "primary", on: () => goView("mem", "") }, "Browse memories")
            )
          ), drawSaved()
        ),
      ];
    }

    if (inboxAt >= inbox.length) inboxAt = inbox.length - 1;
    const proposal = inbox[inboxAt];

    const top = el("div", { cls: "top" },
      el("h1", { text: "Inbox" }),
      el("span", { cls: "g", text: (inboxAt + 1) + " of " + inbox.length }),
      el("div", { cls: "sp" }),
      sort, refresh,
      !editing ? el("button", { cls: "btn sm", type: "button", "data-focus": "inbox-select", on: () => {
        inboxReturn = proposal.id;
        inboxSelected = newSelection();
        draw("inbox-select-all");
      } }, "Select") : null,
      wideToggleBtn(),
      el("button", {
        cls: "ic",
        type: "button",
        disabled: inboxAt <= 0,
        on: () => step(-1),
      }, "Previous", keyHint("prev")),
      el("button", {
        cls: "ic",
        type: "button",
        disabled: inboxAt >= inbox.length - 1,
        on: () => step(1),
      }, "Next", keyHint("next"))
    );

    const readBox = el("div", { cls: "read" });
    if (proposal.unreadable) {
      readBox.appendChild(el("div", {
        cls: "warn",
        text: "A suggestion could not be read. Its file is damaged and cannot be shown.",
      }));
    } else {
      if (proposal.source) readBox.appendChild(el("p", { cls: "muted", text: "From: " + proposal.source.note }));
      if (proposal.rejected) {
        readBox.appendChild(el("div", { cls: "warn", text: "You rejected this before." }));
      }
      for (const w of proposal.screening || []) {
        readBox.appendChild(el("div", { cls: "warn", text: w }));
      }

      if (proposal.similarity_unavailable) {
        readBox.appendChild(el("div", { cls: "warn", text: "AIKB could not finish checking for similar memories." }));
      }
      if (proposal.similar_text) {
        readBox.appendChild(el("div", { cls: "item-box inbox-similar" },
          el("strong", { text: "Similar saved memory" }),
          el("p", { cls: "say", text: proposal.similar_text })));
      }

      if (editing) {
        const draftKey = "inbox:" + proposal.id;
        const draft = getDraft(draftKey);
        renderDraftControls(
          readBox,
          draft,
          proposal.text || "",
          proposal.seen || null,
          "suggestion",
          () => {
            clearDraft(draftKey);
            clearDraft(labelDraftKey(draftKey));
            draw();
          }
        );
        const ta = el("textarea", {
          id: "editor-input",
          cls: "say",
          "aria-label": "Suggestion text",
        });
        ta.value = draft ? draft.text : (proposal.text || "");
        const label = topicInput("editor-topic", draft?.topic ?? proposal.topic);
        const saveDraft = () => {
          const existing = getDraft(draftKey);
          const baseText = existing ? existing.baseText : (proposal.text || "");
          const baseVersion = existing ? existing.baseVersion : (proposal.seen || null);
          setDraft(draftKey, {
            kind: "inbox",
            id: proposal.id,
            text: ta.value,
            topic: label.value,
            baseText,
            baseVersion,
          });
        };
        ta.addEventListener("input", saveDraft);
        label.addEventListener("input", saveDraft);
        readBox.append(ta, topicField(label));
        setTimeout(() => {
          ta.focus();
          ta.setSelectionRange(ta.value.length, ta.value.length);
        }, 0);
      } else {
        readBox.appendChild(el("p", { cls: "say", text: proposal.text || "" }));
        if (proposal.topic) readBox.appendChild(el("p", { cls: "muted", text: "Topic: " + proposal.topic }));
      }
    }

    const body = el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "inbox" }, readBox, editing ? null : drawSaved());

    let act, approve;
    if (proposal.unreadable) {
      act = el("div", { cls: "act" },
        actionBtn("Discard", "", () => decideInbox(proposal, "discard"), "no", { "data-focus": "primary" })
      );
    } else if (editing) {
      act = el("div", { cls: "act" },
        approve = actionBtn("Approve this version", SAVE_KEYS, saveEditor, "go"),
        actionBtn("Cancel", "Esc", () => leaveEditAndRun(() => { editing = false; draw("edit"); }), "", { disabled: false })
      );
    } else {
      act = el("div", { cls: "act" },
        approve = actionBtn("Approve", "approve", () => decideInbox(proposal, "approve"), "go", { "data-focus": "primary" }),
        actionBtn("Edit", "edit", () => { editing = true; shownFact = ""; draw(); }, "", { "data-focus": "edit" }),
        actionBtn("Reject", "reject", () => decideInbox(proposal, "reject"), "no"),
        el("div", { cls: "sp" }),
        actionBtn("Later", "later", () => decideInbox(proposal, "later"))
      );
    }

    if (approve) {
      const facts = el("div");
      const who = el("p", { cls: "muted", id: "inbox-label-who" });
      const update = scopes => {
        facts.replaceChildren();
        if (!editing && scopes.length) renderFactsLine(facts, {
          scopes,
          whoPrefix: "can read this if approved",
          sourceLabel: assistantName(proposal.assistant),
          sourceDetail: "Suggested by " + assistantName(proposal.assistant) + ".",
        });
        who.textContent = !scopes.length ? scopeRequired : editing || scopes.length > 1
          ? saveReaders(readersForScopes(scopes)) + (scopes.length > 1 ? " Your other computers follow their own access settings." : "") : "";
        who.hidden = !who.textContent;
        if (who.isConnected) announceToReader(who.textContent);
      };
      const labels = composeLabels("inbox:" + proposal.id, proposal.scope, approve, update);
      approve.setAttribute("aria-describedby", who.id);
      readBox.append(facts, labels.panel, who);
      update(labels.selectedScopes());
    }

    if (!editing) {
      readBox.tabIndex = 0;
      readBox.setAttribute("aria-label", "Current suggestion");
      rowActions(readBox, () => proposalActions(proposal, inboxAt).filter(action => action?.[0] !== "Open"));
    }
    return [top, body, act];
  }

  // --------------------------------------------------------------------------
  // View: Memories (full-width list, OR one memory open, OR full-size add)
  // --------------------------------------------------------------------------

  // [name, how it begins, how it goes on after what the person types]
  const STARTERS = [
    ["A preference", "I prefer ", ""],
    ["A decision and why", "We chose ", " because "],
    ["How something works", "To ", ", first "],
  ];

  function projectSlug(name) {
    return name.trim().toLowerCase().replace(/\s+/g, "-");
  }

  function addExample(scope) {
    if (addPasteMode) {
      return "One memory on each line, for example:\n" + (scope === "personal"
        ? "I prefer short answers.\nMy sister Ana is allergic to nuts."
        : "We deploy on Tuesdays.\nInvoices go out on the 1st.");
    }
    return scope === "personal"
      ? "For example: I prefer short answers with the reason first."
      : "For example: We deploy on Tuesdays, never on Fridays, because support is thin at weekends.";
  }

  let stayOnSwitch = false;

  function drawAddMemory() {
    const draft = getDraft("add");
    if (draft) {
      if (draft.scope) addScopeValue = draft.scope;
      if (draft.project !== undefined) addProjectValue = draft.project;
      if (draft.pasteMode !== undefined) addPasteMode = Boolean(draft.pasteMode);
    }

    const scopes = allKnownScopes();
    const scopeSel = el("select", { id: "add-scope", cls: "field-select", "aria-label": "Where it belongs" });
    for (const s of scopes) scopeSel.add(new Option(recordScope(s), s));
    scopeSel.add(new Option("New work project…", "new"));
    if ([...scopeSel.options].some(o => o.value === addScopeValue)) scopeSel.value = addScopeValue;
    else if (scopeFilter && [...scopeSel.options].some(o => o.value === scopeFilter)) scopeSel.value = scopeFilter;

    const projInput = el("input", {
      id: "add-project",
      cls: "field-input",
      type: "text",
      placeholder: "Project name (e.g. Apollo)",
      "aria-label": "New work project name",
      hidden: scopeSel.value !== "new",
    });
    projInput.value = addProjectValue;

    const ta = el("textarea", {
      id: "add-text",
      cls: "say",
      "aria-label": addPasteMode ? "Paste memories, one per line" : "Memory text",
      "aria-describedby": "add-who",
    });
    ta.value = draft ? draft.text : "";
    const label = topicInput("add-topic", draft?.topic);
    label.hidden = addPasteMode;

    function syncAddDraft() {
      if (!ta.value.trim() && !label.value.trim()) return clearDraft("add");  // nothing written, nothing to lose
      setDraft("add", {
        kind: "add",
        text: ta.value,
        topic: label.value,
        scope: scopeSel.value,
        project: projInput.value,
        pasteMode: addPasteMode,
      });
    }

    let previousScope = scopeSel.value;
    scopeSel.addEventListener("change", () => {
      addScopeValue = scopeSel.value;
      const previous = labels.scopes.boxes.get(previousScope);
      if (previous) previous.input.checked = false;
      labels.scopes.boxes.get(scopeSel.value).input.checked = true;
      previousScope = scopeSel.value;
      if (chosenLabels("add")) labels.changed();
      else {
        updateAvailability(save);
        syncHelp();
      }
      if (ta.value || label.value || getDraft("add")) syncAddDraft();
      if (scopeSel.value === "new") projInput.focus();
    });
    projInput.addEventListener("input", () => {
      addProjectValue = projInput.value;
      syncHelp();
      if (ta.value || label.value || getDraft("add")) syncAddDraft();
    });
    ta.addEventListener("input", () => { syncAddDraft(); syncHelp(); });
    label.addEventListener("input", syncAddDraft);

    const modes = el("div", { cls: "switch", role: "group", "aria-label": "How many memories" },
      ...[["One", false], ["Several", true]].map(([label, several]) => el("button", {
        type: "button",
        "aria-pressed": String(addPasteMode === several),
        on: (e) => {
          if (addPasteMode === several) return;
          addPasteMode = several;
          if (ta.value || label.value || getDraft("add")) syncAddDraft();
          stayOnSwitch = e.detail === 0;  // from the keyboard: so the change is announced
          draw();
        },
      }, label)));

    const who = el("p", { id: "add-who", cls: "muted", "aria-live": "polite" });
    const help = el("div", { id: "add-help", cls: "add-help" },
      addPasteMode ? null : el("div", { cls: "btn-row" }, ...STARTERS.map(([label, before, after]) => el("button", {
        cls: "btn sm",
        type: "button",
        on: () => {
          ta.value = before + after;
          ta.focus();
          ta.setSelectionRange(before.length, before.length);
          syncAddDraft();
          syncHelp();
        },
      }, label))),
      el("p", { cls: "muted", text: "One idea per memory works best. Add the why if it matters." }));

    // Help is for an empty page. It goes when the writing starts.
    function syncHelp() {
      const scopes = labels.selectedScopes();
      if (!scopes.includes(scopeSel.value)) scopeSel.value = scopes[0] || "";
      previousScope = scopeSel.value;
      also.textContent = scopes.filter(s => s !== scopeSel.value).map(s => "+ " + (s === "new" ? "New work project" : recordScope(s))).join(" ");
      const project = "work/" + projectSlug(projInput.value);
      projInput.hidden = !scopes.includes("new");
      const readers = readersForScopes(scopes,
        s => s === "new" ? readersForScope(project) || readersForScope("work/*") : readersForScope(s));
      ta.placeholder = addExample(scopeSel.value);
      ta.classList.toggle("short", !ta.value);
      help.hidden = Boolean(ta.value);
      const banner = document.querySelector("[data-testid=draft-banner]");
      if (banner && ta.isConnected) banner.hidden = !ta.value.trim();
      who.textContent = scopes.length ? saveReaders(readers) : scopeRequired;
      if (scopes.length > 1) who.textContent += " Your other computers follow their own access settings.";
    }
    who.addEventListener("readers", syncHelp);

    const focusSwitch = stayOnSwitch;
    stayOnSwitch = false;
    setTimeout(() => {
      if (focusSwitch) return modes.querySelector("[aria-pressed=true]").focus();
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }, 0);

    const also = el("span", { id: "add-also" });
    const save = actionBtn("Save", SAVE_KEYS, saveNewMemory, "go", { "aria-describedby": who.id });
    const labels = composeLabels("add", scopeSel.value, save, syncHelp, ["new"]);
    syncHelp();

    const top = el("div", { cls: "top" },
      el("button", {
        cls: "ic",
        type: "button",
        on: () => leaveEditAndRun(() => { adding = false; draw("add-btn"); }),
      }, iconSvg("back"), scopeFilter ? recordScope(scopeFilter) : "Memories", el("kbd", { cls: "hide", text: "Esc" })),
      el("span", { cls: "g", text: addPasteMode ? "New memories" : "New memory" }),
      el("div", { cls: "sp" }),
      wideToggleBtn(),
      actionBtn("Cancel", "", () => leaveEditAndRun(() => { adding = false; draw("add-btn"); }), "", { disabled: false }),
      save
    );

    const readBox = el("div", { cls: "read" });
    if (draft) {
      readBox.appendChild(el("div", { cls: "draft-bar", "data-testid": "draft-banner" },
        el("span", { text: "Unsaved edit" }),
        el("button", {
          cls: "btn sm",
          type: "button",
          on: () => {
            clearDraft("add");
            clearDraft(labelDraftKey("add"));
            addProjectValue = "";
            draw();
          },
        }, "Start over")
      ));
    }
    readBox.appendChild(el("div", { cls: "compose-bar" },
      el("label", { for: "add-scope", text: "Where it belongs" }),
      scopeSel,
      also,
      projInput,
      who,
      el("div", { cls: "sp" }),
      modes
    ));
    readBox.append(ta, topicField(label));
    readBox.append(help, labels.panel);

    return [top, el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "add" }, readBox)];
  }

  function buildDiffNodes(text, otherTexts) {
    if (!text) return [document.createTextNode("Deleted")];
    const peers = (otherTexts || []).filter(t => typeof t === "string" && t.length > 0);
    if (!peers.length) return [document.createTextNode(text)];
    // Tokenize into words and whitespace; highlight words not in the LCS with every peer
    const tokens = text.match(/\S+|\s+/g) || [text];
    const words = [];
    const wordPos = [];
    tokens.forEach((tok, idx) => {
      if (/\S/.test(tok)) {
        words.push(tok);
        wordPos.push(idx);
      }
    });
    const commonWordIdx = new Set(words.map((_, i) => i));
    for (const peer of peers) {
      const peerWords = (peer.match(/\S+/g) || []);
      const m = words.length;
      const n = peerWords.length;
      const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
      for (let i = m - 1; i >= 0; i--) {
        for (let j = n - 1; j >= 0; j--) {
          if (words[i].toLowerCase() === peerWords[j].toLowerCase()) {
            dp[i][j] = dp[i + 1][j + 1] + 1;
          } else {
            dp[i][j] = dp[i + 1][j] >= dp[i][j + 1] ? dp[i + 1][j] : dp[i][j + 1];
          }
        }
      }
      const inLcs = new Set();
      let i = 0, j = 0;
      while (i < m && j < n) {
        if (words[i].toLowerCase() === peerWords[j].toLowerCase()) {
          inLcs.add(i);
          i++;
          j++;
        } else if (dp[i + 1][j] >= dp[i][j + 1]) {
          i++;
        } else {
          j++;
        }
      }
      for (const wi of [...commonWordIdx]) {
        if (!inLcs.has(wi)) commonWordIdx.delete(wi);
      }
    }
    const diffTokenIndices = new Set();
    wordPos.forEach((tokIdx, wi) => {
      if (!commonWordIdx.has(wi)) diffTokenIndices.add(tokIdx);
    });
    const nodes = [];
    tokens.forEach((tok, idx) => {
      if (diffTokenIndices.has(idx)) {
        nodes.push(el("mark", { cls: "diff-word", text: tok }));
      } else {
        nodes.push(document.createTextNode(tok));
      }
    });
    return nodes;
  }

  /** Save the chosen version. Asks first when it changes who can read the memory. */
  async function settle(memory, text, scopes, tips, topic) {
    const send = confirmation => recordApi().record_settle(memory, text, scopes.length > 1 ? scopes : scopes[0], tips, true, topic, confirmation);
    let res = await send(null);
    while (res.status === "confirmation_required") {
      if (!await recordConfirm("Keep this version?", accessWords(res, false) || "It is in " + scopes.map(recordScope).join(" + ") + ".", "Keep it")) return null;
      res = await send(res.confirmation);
    }
    return res;
  }

  function renderDisputedSection(container, memory) {
    const cached = choicesFor(memory);
    if (!cached) {
      container.appendChild(el("p", { cls: "muted", text: "Loading the versions…" }));
      return;
    }
    if (cached.status !== "ok") {
      container.appendChild(el("div", { cls: "warn", text: cached.message || "The versions could not be read. Try again." }));
      return;
    }

    const choices = cached.choices || [];
    const inScopes = c => scopesOf(c).map(recordScope).join(" + ");
    const multiScope = new Set(choices.map(inScopes)).size > 1;
    const spoken = c => c.text + (c.topic ? ", " + c.topic : "") + (multiScope ? ", " + inScopes(c) : "");
    const grid = el("div", { cls: "choices-grid" });
    choices.forEach((choice, idx) => {
      const otherTexts = choices
        .filter((_, j) => j !== idx)
        .map(c => c.text)
        .filter(t => t != null);
      const textEl = el("div", { cls: "choice-text" }, ...buildDiffNodes(choice.text, otherTexts));
      const card = el("div", { cls: "choice-card" },
        el("div", {},
          textEl,
          choices.some(c => c.topic) ? el("div", { cls: "muted", text: choice.topic ? "Topic: " + choice.topic : "No topic" }) : null,
          el("div", {
            cls: "choice-meta",
            text: (multiScope ? inScopes(choice) + " · " : "") + recordDate(choice.date),
          })
        ),
        el("div", { cls: "btn-row" },
          choice.text == null
            ? el("button", {
                cls: "btn no",
                type: "button",
                on: async () => {
                  const res = await recordApi().record_delete(memory.memory, cached.tips);
                  if (res.status === "ok") {
                    choicesCache.clear();
                    clearSettleDrafts(memory.memory);
                    historyCache.clear();
                    showToast("Kept deleted.", "ok");
                    await refreshOverview(true);
                  } else showToast(res.message || "AIKB could not confirm that this was deleted. Look at your list before you try again.", "err");
                },
              }, "Keep it deleted")
            : el("button", {
                cls: "btn",
                type: "button",
                "aria-label": "Keep this: " + spoken(choice),
                on: async () => {
                  if (!await mayKeep(choice.text, choice.topic)) return;
                  const res = await settle(memory.memory, choice.text, scopesOf(choice), cached.tips, choice.topic || "");
                  if (!res) return;
                  if (res.status === "ok") {
                    choicesCache.clear();
                    clearSettleDrafts(memory.memory);
                    historyCache.clear();
                    showToast("Kept this version.", "ok");
                    await refreshOverview(true);
                  } else showToast(res.message || "AIKB could not confirm that this was saved. Look at your list before you try again.", "err");
                },
              }, "Keep this"),
          choice.text == null ? null : el("button", {
            cls: "btn",
            type: "button",
            "aria-label": "Edit: " + spoken(choice),
            on: () => {
              settlingCustom = { memory: memory.memory, scope: choice.scope, scopes: scopesOf(choice), tips: cached.tips, start: choice.text, topic: choice.topic };
              editing = true;
              draw();
            },
          }, "Edit")
        )
      );
      grid.appendChild(card);
    });
    container.appendChild(grid);

    const fallback = choices.find(c => c.text != null) || choices[0] || memory;
    const extraBtns = [
      el("button", {
        cls: "btn",
        type: "button",
        on: () => {
          settlingCustom = { memory: memory.memory, scope: fallback.scope || memory.scope, scopes: scopesOf(fallback), tips: cached.tips, start: "" };
          editing = true;
          draw();
        },
      }, "Write another"),
    ];
    if (choices.every(c => c.text != null)) {
      extraBtns.push(el("button", {
        cls: "btn no",
        type: "button",
        on: async () => {
          const res = await recordApi().record_delete(memory.memory, cached.tips);
          if (res.status === "ok") {
            choicesCache.clear();
                    clearSettleDrafts(memory.memory);
            historyCache.clear();
            showToast("Deleted. Older copies stay in the history and in backups.", "ok");
            await refreshOverview(true);
          } else showToast(res.message || "AIKB could not confirm that this was deleted. Look at your list before you try again.", "err");
        },
      }, "Delete"));
    }
    container.appendChild(el("div", { cls: "btn-row" }, ...extraBtns));
  }

  function editMemory() {
    editing = true;
    shownFact = "";
    draw();
  }

  function drawOpenMemory() {
    const list = records.memories || [];
    const idx = list.findIndex(m => m.memory === openMemory.memory);
    const m = openMemory;
    const isDisputed = isDisputedMemory(m);
    if (settlingCustom && settlingCustom.memory !== m.memory) settlingCustom = null;
    if (!isDisputed && (settlingCustom || (m.deleted && editing) || unsavedFor(m, m.deleted).length)) settledMeanwhile(m);

    const topRight = editing
      ? [
          actionBtn("Cancel", "", () => leaveEditAndRun(() => { editing = false; settlingCustom = null; draw("edit"); }), "", { disabled: false }),
          actionBtn("Save", SAVE_KEYS, saveEditor, "go"),
        ]
      : [
          !m.deleted ? actionBtn(showFileLabel(), "", () => showMemoryFile(m.memory), "", { "data-focus": "show-file" }) : null,
          !m.deleted && m.value !== null ? actionBtn("Tags and scopes", "labels", () => editLabels([{ memory: m.memory, expected: m.tips }]), "", { "data-focus": "labels" }) : null,
          m.value !== null ? actionBtn("Edit", "edit", editMemory, "", { "data-focus": "edit" }) : null,
          m.value !== null ? actionBtn("Delete", "", () => deleteMemory(m), "no") : null,
        ];

    const top = el("div", { cls: "top" },
      el("button", {
        cls: "ic",
        type: "button",
        "data-focus": "back",
        on: () => leaveEditAndRun(() => {
          openMemory = null;
          editing = false;
          settlingCustom = null;
          shownFact = "";
          if (idx >= 0) listAt = idx;
          draw("list-row");
        }),
      }, iconSvg("back"), tagFilter ? "#" + tagFilter : scopeFilter ? recordScope(scopeFilter) : "All memories", el("kbd", { cls: "hide", text: "Esc" })),
      idx >= 0 ? el("span", { cls: "g", text: (idx + 1) + " of " + Math.max(totalMemories, list.length) }) : null,
      el("div", { cls: "sp" }),
      wideToggleBtn(),
      ...topRight
    );

    const readBox = el("div", { cls: "read" });
    const changed = editing ? null : outsideCard(outside.files.filter((row) => row.memory === m.memory), 0);
    if (changed) readBox.appendChild(changed);
    for (const code of m.reasons || []) {
      if (code === "disputed" && editing) continue;  // it is being settled right here
      const msg = code === "disputed" ? "These versions disagree. Keep one, or edit one until it is right."
        : (records.warnings && records.warnings[code]) || code;
      readBox.appendChild(el("div", { cls: "warn", text: msg }));
      if (code === "missing_file") readBox.appendChild(el("div", { cls: "btn-row" }, el("button", { cls: "btn go", type: "button", on: async (event) => {
        const pressed = event.currentTarget;
        pressed.disabled = true;
        const res = await recordApi().record_put_back().catch(() => ({ message: "AIKB could not put it back. Try again." }));
        showToast(res.message, res.status === "ok" && res.count ? "ok" : "warn");
        pressed.disabled = false;
        if (res.status === "ok") await refreshOverview(true);
      } }, "Put it back")));
    }

    if (!editing && m.source) {
      readBox.appendChild(el("p", { cls: "muted", text: "From: " + m.source.note }));
      if (m.source_status === "changed") {
        readBox.appendChild(el("div", { cls: "warn", text: "Its note changed. Check it again." }));
      } else if (m.source_status === "missing") {
        readBox.appendChild(el("div", { cls: "warn", text: "The original is no longer there." }));
      }
      readBox.appendChild(el("div", { cls: "btn-row" },
        actionBtn("Open note", "", () => goView("note", "", null, m.source.note)),
        m.source_status === "changed" ? actionBtn("Still right", "", async (event) => {
          event.currentTarget.disabled = true;
          const result = await recordApi().record_confirm_source(m.memory, m.tips, m.source_revision)
            .catch(() => ({ message: "AIKB could not save this. Try again." }));
          if (result.status === "ok") {
            historyCache.delete(m.memory);
            showToast("Saved.", "ok", result.changes[0].revision);
          } else {
            showToast(result.message, "err");
          }
          await refreshOverview(true);
        }, "go") : null));
    }

    if (editing) {
      const isSettle = Boolean(settlingCustom);
      const versions = isSettle ? choicesFor(m) : null;
      if (versions && versions.status === "ok") settlingCustom.tips = versions.tips;  // the ones shown below
      const baseline = isSettle ? settlingCustom.tips : m.tips || [];
      const start = isSettle ? settlingCustom.start || "" : (m.value ?? "");
      const draftKey = isSettle ? settleKey(settlingCustom) : "mem:" + m.memory;
      const draft = getDraft(draftKey);
      renderDraftControls(
        readBox,
        draft,
        start,
        baseline,
        "memory",
        () => {
          clearDraft(draftKey);
          draw();
        }
      );
      const ta = el("textarea", {
        id: "editor-input",
        cls: isSettle ? "say settling" : "say",
        "aria-label": "Memory text",
      });
      ta.value = draft ? draft.text : start;
      const label = topicInput("editor-topic", draft?.topic ?? (isSettle ? settlingCustom.topic : m.topic));
      const saveDraft = () => {
        const existing = getDraft(draftKey);
        const baseText = existing ? existing.baseText : start;
        const baseVersion = existing ? existing.baseVersion : baseline;
        setDraft(draftKey, {
          kind: isSettle ? "settle" : "mem",
          id: m.memory,
          text: ta.value,
          topic: label.value,
          baseTopic: isSettle ? settlingCustom.topic || "" : undefined,
          baseText,
          baseVersion,
          scope: isSettle ? settlingCustom.scope : m.scope,
        });
      };
      ta.addEventListener("input", saveDraft);
      label.addEventListener("input", saveDraft);
      readBox.append(ta, topicField(label));
      if (isSettle) {
        // The words of the other versions stay in sight, to copy from.
        const all = (versions && versions.choices) || [];
        const others = all.filter(c => !(settlingCustom.start && c.text === start && String(scopesOf(c)) === String(scopesOf(settlingCustom)) && c.topic === settlingCustom.topic));
        const inScopes = c => scopesOf(c).map(recordScope).join(" + ");
        const manyScopes = new Set(all.map(inScopes)).size > 1;
        if (manyScopes) readBox.appendChild(el("p", { cls: "muted", text: "Saves in " + inScopes(settlingCustom) + "." }));
        if (others.length) {
          readBox.appendChild(el("div", { cls: "other-versions" },
            el("p", { cls: "muted", text: (others.length === all.length ? "The versions that disagree" : others.length > 1 ? "The other versions" : "The other version") +
              ". What you save replaces " + (all.length > 2 ? "them all." : "both.") }),
            ...others.map(c => el("div", { cls: "choice-card choice-text" },
              c.text == null ? el("span", { cls: "g", text: "Deleted" }) : c.text,
              all.some(o => o.topic) ? el("small", { cls: "g", text: c.topic ? "Topic: " + c.topic : "No topic" }) : null,
              manyScopes ? el("small", { cls: "g", text: inScopes(c) }) : null))));
        }
      }
      setTimeout(() => {
        ta.focus();
        ta.setSelectionRange(ta.value.length, ta.value.length);
      }, 0);
    } else if (isDisputed) {
      if (!(m.reasons || []).length) {
        readBox.appendChild(el("div", { cls: "warn", text: "This memory has versions that disagree. Choose what to keep." }));
      }
      renderDisputedSection(readBox, m);
      renderFactsLine(readBox, {
        scopes: scopesOf(m),
        whoPrefix: "can read this",
        sourceLabel: recordDate(m.date) + " · Needs review",
        sourceDetail: "Last updated " + recordDate(m.date) + ".",
        memoryId: m.memory,
      });
    } else {
      readBox.appendChild(el("p", { cls: "say", text: m.text ?? "Memory needs review" }));
      if (m.topic) readBox.appendChild(el("p", { cls: "muted", text: "Topic: " + m.topic }));
      if ((m.tags || []).length) readBox.appendChild(el("div", { cls: "tag-row" }, ...tagChips(m.tags)));
      const statusSuffix = m.deleted ? " · Deleted" : (m.value === null ? " · Needs review" : "");
      renderFactsLine(readBox, {
        scopes: scopesOf(m),
        whoPrefix: "can read this",
        sourceLabel: recordDate(m.date) + statusSuffix,
        sourceDetail: "Recorded " + recordDate(m.date) + (m.deleted ? " (deleted)." : "."),
        memoryId: m.memory,
      });
    }

    return [top, el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "memory" }, readBox)];
  }

  // --------------------------------------------------------------------------
  // Tags and scopes: one editor for one memory or many, and the owner's own scopes
  // --------------------------------------------------------------------------

  const MENU_TAGS = 12;
  const sameTag = (a, b) => (a || "").normalize("NFC").toLowerCase() === (b || "").normalize("NFC").toLowerCase();

  /** Who starts or stops being able to read, in words. Empty when nobody does. */
  function accessWords(preview, many) {
    const lines = [];
    for (const [id, { gains, losses }] of Object.entries(preview.assistants || {})) {
      if (gains) lines.push(assistantName(id) + " will be able to read " + (many ? gains + " of these." : "this."));
      if (losses) lines.push(assistantName(id) + " will no longer be able to read " + (many ? losses + " of these." : "this."));
    }
    return lines.join("\n");
  }

  /** A question with one text box. Resolves to the text, or null. */
  async function askText(title, text, label, value, button) {
    const input = el("input", { cls: "field-input", type: "text", maxlength: "40", autocomplete: "off" });
    input.value = value || "";
    const field = el("label", { cls: "dialog-field" }, label, input);
    const confirm = $("record-dialog-confirm");
    const check = () => { confirm.disabled = !input.value.trim(); };
    input.addEventListener("input", check);
    input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); confirm.click(); } });
    $("record-dialog-text").after(field);
    check();
    try {
      const answer = recordConfirm(title, text, button);
      input.focus();
      input.select();
      return await answer ? input.value.trim() : null;
    } finally {
      field.remove();
      confirm.disabled = false;
    }
  }

  async function changeScope(call, words, focusTarget) {
    if (busy) return null;
    startAction();
    try {
      const res = await call().catch(() => null);
      if (res?.status !== "ok") {
        showToast(res?.message || "AIKB could not save this. Try again.", "warn");
        return null;
      }
      showToast(words, "ok");
      await refreshOverview(true, focusTarget);
      return res;
    } finally {
      release();
    }
  }

  async function addScope() {
    if (busy) return;
    const name = await askText("Add a scope", "A scope decides who can read what is in it. No assistant can read a new scope until you allow it under Assistants.", "Name", "", "Add");
    if (name) await changeScope(() => recordApi().scope_add(name), name + " added.", "scope-add");
  }

  async function renameScope(scope) {
    if (busy) return;
    const name = await askText("Rename " + recordScope(scope), "Only the name you see changes. Its memories and who can read them stay the same.", "Name", recordScope(scope).split(" / ").pop(), "Rename");
    if (name) await changeScope(() => recordApi().scope_rename(scope, name), "Renamed to " + name + ".", "scope-rename");
  }

  async function removeScope(scope) {
    const name = recordScope(scope);
    if (await changeScope(() => recordApi().scope_remove(scope), name + " removed.") && scopeFilter === scope) goView("mem", "");
  }

  function scopeActions(scope) {
    return [
      ["Rename…", () => renameScope(scope)],
      (records.own_scopes || []).includes(scope) && ["Remove", () => removeScope(scope)],
    ];
  }

  /** Boxes that are on, off or on for some, starting from how many of the memories have each. */
  function labelBoxes(total) {
    const boxes = new Map();
    const box = el("div", { cls: "label-boxes" });
    function add(key, words, count, dot, changed) {
      const input = el("input", { type: "checkbox", value: key, checked: count === total });
      input.indeterminate = count > 0 && count < total;
      input.addEventListener("change", changed);
      boxes.set(key, { input, count });
      box.appendChild(el("label", { cls: "label-box" }, input, dot ? el("span", { cls: scopeDotClass(dot), "aria-hidden": "true" }) : null,
        words, input.indeterminate ? el("small", { text: count + " of " + total }) : null));
      return input;
    }
    const picked = () => {
      const on = [], off = [];
      for (const [key, { input, count }] of boxes) {
        if (input.indeterminate) continue;
        if (input.checked && count < total) on.push(key);
        if (!input.checked && count) off.push(key);
      }
      return [on, off];
    };
    return { box, boxes, add, picked };
  }

  function labelEditor(total, tagCounts, scopeCounts, changed, confirm, heading, extraScopes = []) {
    const tags = labelBoxes(total), scopes = labelBoxes(total);
    const tagInput = el("input", { cls: "field-input", type: "text", maxlength: "40", autocomplete: "off", list: "tag-list", placeholder: "Add a tag", "aria-label": "Add a tag" });
    const typedTag = () => {
      const label = tagInput.value.trim();
      return [...tags.boxes.keys()].find(key => sameTag(key, label)) || label;
    };
    tagInput.addEventListener("keydown", e => {
      if (e.isComposing || e.ctrlKey || e.metaKey || (e.key !== "Enter" && e.key !== ",")) return;
      e.preventDefault();
      const label = typedTag();
      if (!label) {
        if (e.key === "Enter" && !confirm.disabled) confirm.click();
        return;
      }
      tagInput.value = "";
      const input = tags.boxes.get(label)?.input || tags.add(label, label, 0, null, () => changed());
      input.indeterminate = false;
      input.checked = true;
      changed();
    });
    tagInput.addEventListener("input", () => changed(true));
    for (const { tag, count } of tagCounts) tags.add(tag, tag, count, null, () => changed());
    for (const scope of new Set([...allKnownScopes(), ...Object.keys(scopeCounts), ...extraScopes])) {
      scopes.add(scope, scope === "new" ? "New work project" : recordScope(scope), scopeCounts[scope] || 0,
        scope === "new" ? null : scope, () => changed());
    }

    const form = el("div", { cls: "label-editor" }, heading,
      el("h3", { text: "Tags" }), el("p", { cls: "muted", text: "For finding things again. Assistants don’t see them." }), tags.box, tagInput,
      el("datalist", { id: "tag-list" }, ...(records.tags || []).map(t => el("option", { value: t.tag }))),
      el("h3", { text: "Scopes" }), el("p", { cls: "muted", text: "They decide which assistants can read " + (total > 1 ? "these." : "this.") }), scopes.box);
    return { form, tags, scopes, tagInput, typedTag };
  }

  const labelDraftKey = key => "labels:" + key;

  /** What was chosen for a memory not saved yet. A scope removed since then no longer counts. */
  function chosenLabels(key) {
    const draft = getDraft(labelDraftKey(key));
    if (!draft) return null;
    const known = allKnownScopes();
    return { ...draft, scopes: draft.scopes.filter(scope => scope === "new" || known.includes(scope)) };
  }

  function startAdding() {
    adding = true;
    if (!getDraft("add")) clearDraft(labelDraftKey("add"));  // nothing was written, so its scopes and tags go too
  }

  /** Whether the person changed this suggestion without approving it yet. */
  function changedProposal(proposal) {
    const labels = chosenLabels("inbox:" + proposal.id);
    return Boolean(getDraft("inbox:" + proposal.id) || (labels &&
      (labels.scopes.length !== 1 || labels.scopes[0] !== proposal.scope || tagsForSave(labels).length)));
  }

  const scopeRequired = "Choose at least one scope.";

  function composeLabels(key, defaultScope, save, update, extraScopes = []) {
    const draft = chosenLabels(key);
    const tags = draft?.tags || [];
    const tagCounts = [...new Set([...tags, ...(records.tags || []).map(({ tag }) => tag)
      .filter(tag => !tags.some(kept => sameTag(kept, tag)))])].map(tag => ({ tag, count: Number(tags.includes(tag)) }));
    const counts = Object.fromEntries((draft?.scopes || [defaultScope]).map(scope => [scope, 1]));
    const picked = boxes => [...boxes].filter(([, { input }]) => input.checked).map(([key]) => key);
    const selectedScopes = () => picked(editor.scopes.boxes);
    const changed = () => {
      setDraft(labelDraftKey(key), {
        scopes: selectedScopes(), tags: picked(editor.tags.boxes), typed: editor.tagInput.value, open: !editor.form.hidden,
      });
      updateAvailability(save);
      summarize();
      update(selectedScopes());
    };
    const now = el("span", { cls: "muted", id: "compose-labels-now" });
    const summarize = () => {
      const scopes = selectedScopes(), tags = tagsForSave({ tags: picked(editor.tags.boxes), typed: editor.tagInput.value });
      now.textContent = scopes.length > 1 || tags.length
        ? [scopes.map(scope => scope === "new" ? "New work project" : recordScope(scope)).join(" + "), ...tags].filter(Boolean).join(" · ") : "";
    };
    const editor = labelEditor(1, tagCounts, counts, changed, save, null, extraScopes);
    editor.tagInput.value = draft?.typed || "";
    editor.form.id = "compose-labels";
    editor.form.hidden = !draft?.open;
    const toggle = actionBtn("Tags and more scopes", "", () => {
      editor.form.hidden = !editor.form.hidden;
      toggle.setAttribute("aria-expanded", String(!editor.form.hidden));
      changed();
    }, "sm", { "aria-controls": editor.form.id, "aria-expanded": String(!editor.form.hidden), "data-focus": "compose-labels-toggle" });
    whenFree(save, () => selectedScopes().length > 0);
    summarize();
    return { ...editor, selectedScopes, changed, panel: el("div", {}, el("div", { cls: "label-toggle" }, toggle, now), editor.form) };
  }

  function tagsForSave(labels) {
    const tags = labels.tags.slice();
    const typed = labels.typed.trim();
    if (typed && !tags.some(tag => sameTag(tag, typed))) tags.push(typed);
    return tags;
  }

  function saveReaders(readers) {
    return !readers ? UNCHECKED + "." : (readers.length ? formatReaders(readers) : "Only you") + " can read this once it is saved.";
  }

  async function editLabels(rows) {
    if (busy || !rows.length) return;
    startAction();
    const many = rows.length > 1;
    const back = memorySelected ? "mem-select" : "list-row";
    const api = recordApi();
    let form = null;
    const confirm = $("record-dialog-confirm");
    try {
      const start = await api.record_edit_labels(rows, {}).catch(() => null);
      if (start?.status !== "ok") throw new Error(start?.message);
      const counts = {};
      for (const { before } of Object.values(start.changes)) for (const s of before) counts[s] = (counts[s] || 0) + 1;
      const description = $("record-dialog-text");
      let ask = 0, preview = null;

      const changes = () => {
        const [tags_add, tags_remove] = tags.picked();
        const [scopes_add, scopes_remove] = scopes.picked();
        const typed = typedTag();
        if (typed) {
          const known = tags.boxes.has(typed) ? typed : null;
          if (tags_remove.includes(known)) tags_remove.splice(tags_remove.indexOf(known), 1);
          if (!tags_add.some(tag => sameTag(tag, typed)) && !(known && tags.boxes.get(known).count === rows.length)) tags_add.push(known || typed);
        }
        return { tags_add, tags_remove, scopes_add, scopes_remove };
      };
      async function look(typing) {
        const now = changes();
        const mine = ++ask;
        confirm.disabled = true;
        preview = null;
        if (!Object.values(now).some(list => list.length)) {
          description.textContent = "";
          return;
        }
        if (typing) await new Promise(done => setTimeout(done, 200));
        if (mine !== ask) return;
        const res = await api.record_edit_labels(rows, now).catch(() => null);
        if (mine !== ask) return;
        preview = res?.status === "ok" ? res : null;
        confirm.disabled = !preview;
        const who = preview && accessWords(preview, many);
        description.textContent = !preview ? res?.message || "AIKB could not check this. Try again."
          : who ? who + "\nYour other computers follow their own access settings." : preview.moved ? "Who can read " + (many ? "these" : "this") + " stays the same." : "";
      }

      const one = !many && [openMemory, ...(records.memories || [])].find(m => m?.memory === rows[0].memory);
      const editor = labelEditor(rows.length, start.tags, counts, look, confirm,
        one ? el("p", { cls: "label-of", text: one.text || "" }) : null);
      const { tags, scopes, tagInput, typedTag } = editor;
      form = editor.form;
      description.before(form);
      let title = many ? "Tags and scopes for " + rows.length + " memories" : "Tags and scopes";
      while (true) {
        const answer = recordConfirm(title, preview ? description.textContent : "", "Save");
        if (!preview) look();
        tagInput.focus();
        const agreed = await answer;
        ask++;  // a look that is still on its way must not touch the next question
        if (!agreed) return;
        const wanted = changes();
        const result = await api.record_edit_labels(rows, wanted, preview?.confirmation, true).catch(() => null);
        if (result?.status === "confirmation_required") {
          preview = result;
          title = "Who can read this has changed. Check again.";
          description.textContent = accessWords(result, many);
          confirm.disabled = false;
          continue;
        }
        if (result?.status !== "ok") {  // what was chosen stays, to change it and try again
          preview = null;
          title = result?.message || "AIKB could not save this. Try again.";
          continue;
        }
        memorySelected = null;
        historyCache.clear();
        choicesCache.clear();
        showToast((many ? result.count + " changed." : result.count ? "Saved." : "Nothing to change.") +
          (result.skipped ? " " + result.skipped + " skipped: the same text is already there, or you rejected it there." : ""),
          result.skipped ? "warn" : "ok", result.revision, null, "labels");
        form.remove();
        await refreshOverview(Boolean(openMemory), openMemory ? "labels" : back);
        return;
      }
    } catch (error) {
      showToast(error.message || "Could not change these memories.", "warn");
    } finally {
      form?.remove();
      confirm.disabled = false;
      release();
      if (openMemory && document.activeElement === document.body) draw("labels");
    }
  }

  function tagChips(tags) {
    return (tags || []).map(tag => el("button", { cls: "tag-chip", type: "button", title: "Show everything tagged " + tag,
      on: () => goView("mem", "", null, null, tag) }, "#" + tag));
  }

  function closeMemorySelection() {
    memorySelected = null;
    draw("mem-select");
  }

  async function selectMatchingMemories() {
    const key = memoryKey();
    const state = memorySelected;
    const result = await recordApi().record_select_memories(searchQuery, scopeFilter, showDeleted, tagFilter).catch(() => null);
    if (key !== memoryKey() || state !== memorySelected) return null;
    if (result?.status === "ok") return result.rows.map(row => [row.memory, row]);
    showToast(result?.message || "Could not select these memories.", "warn");
    return null;
  }

  async function undoMemoryGroup(revisions) {
    while (busy) await new Promise(done => setTimeout(done, 50));  // Undo is offered while the list still refreshes
    startAction();
    let count = 0;
    try {
      for (const revision of revisions) {
        const res = await undoRevision(revision).catch(() => null);
        if (res?.status === "ok") count++;
      }
      historyCache.clear();
      choicesCache.clear();
      const skipped = revisions.length - count;
      showToast(count + " put back." + (skipped ? " " + skipped + " skipped." : ""), skipped ? "warn" : "ok", null);
      await refreshOverview(false);
    } finally {
      release();
    }
  }

  async function removeMemories(rows) {
    if (busy || !rows.length) return;
    startAction();
    try {
      if (!await recordConfirm("Remove " + rows.length + (rows.length === 1 ? " memory?" : " memories?"),
        "Older versions stay in the history.", "Remove")) return;
      const result = await recordApi().record_delete_many(rows);
      if (result.status !== "ok") throw new Error(result.message);
      memorySelected = null;
      historyCache.clear();
      choicesCache.clear();
      showToast(result.count + " removed." + (result.skipped ? " " + result.skipped + " skipped." : ""), "ok", null,
        result.count ? { label: "Undo", onClick: () => undoMemoryGroup(result.revisions) } : null);
      await refreshOverview(false, "mem-select");
    } catch (error) {
      showToast(error.message || "Could not change these memories.", "warn");
    } finally {
      release();
    }
  }

  function drawMemoriesList() {
    const searchInput = el("input", {
      id: "q",
      cls: "search-input",
      type: "search",
      placeholder: "Search memories",
      "aria-label": "Search memories",
    });
    searchInput.value = searchQuery;
    searchInput.addEventListener("input", () => {
      searchQuery = searchInput.value;
      rememberLocation(true);
      if (memorySelected) {
        memorySelected = null;
        document.querySelector(".mem-selection")?.remove();
        document.querySelectorAll(".memory-check").forEach(check => check.remove());
      }
      listAt = 0;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { searchEntry = false; loadMemories(false); }, 180);
    });

    const deletedToggle = el("button", {
      cls: "ic hide",
      type: "button",
      "aria-pressed": String(showDeleted),
      on: () => {
        showDeleted = !showDeleted;
        memorySelected = null;
        listAt = 0;
        loadMemories(false);
      },
    }, showDeleted ? "Showing deleted" : "Show deleted");

    const top = el("div", { cls: "top" },
      el("h1", { text: tagFilter ? "#" + tagFilter : scopeFilter ? recordScope(scopeFilter) : "Memories" }),
      scopeFilter ? whenFree(el("button", { cls: "ic", type: "button", title: "Rename this scope", "aria-label": "Rename this scope", "data-focus": "scope-rename", on: () => renameScope(scopeFilter) }, "Rename")) : null,
      !searchQuery && !showDeleted && memoryListKey === memoryKey() && !(records.memories || []).length && (records.own_scopes || []).includes(scopeFilter)
        ? whenFree(el("button", { cls: "ic", type: "button", title: "Remove this empty scope", "data-focus": "scope-remove", on: () => removeScope(scopeFilter) }, "Remove")) : null,
      searchInput,
      el("div", { cls: "sp" }),
      sortControl("mem", () => {
        if (memorySelected) memorySelected.anchor = null;
        listAt = 0;
        loadMemories(false).then(() => $("mem-sort")?.focus());
      }),
      deletedToggle,
      !memorySelected && totalMemories ? el("button", {
        cls: "btn sm", type: "button", "data-focus": "mem-select",
        on: () => {
          if (memoryListKey !== memoryKey()) return;
          memorySelected = newSelection();
          draw("mem-select-all");
        },
      }, "Select") : null,
      el("button", {
        cls: "btn sm go",
        type: "button",
        "data-focus": "add-btn",
        on: () => {
          startAdding();
          addScopeValue = scopeFilter || "personal";
          draw();
        },
      }, iconSvg("plus"), "Add"),
      el("button", {
        cls: "ic",
        type: "button",
        title: "Refresh",
        on: () => refreshOverview(false),
      }, iconSvg("refresh"))
    );

    const body = el("div", { cls: "body" }, restartBox());

    const cloud = STATE && STATE.cloud_sync;
    if (cloud && cloud.detected) {
      body.appendChild(el("div", {
        cls: "banner warn",
        text: "Cloud-synced folder detected (" + (cloud.provider || "unknown") + "): automatic Git publishing is suspended to avoid sync conflicts.",
      }));
    }

    if (records.message && records.status !== "ok") {
      body.appendChild(el("div", { cls: "banner err", text: records.message }));
    }

    const unfinished = records.unfinished || [];
    if (unfinished.length) {
      body.appendChild(el("div", { cls: "list-section-head", text: "Unfinished saves (" + unfinished.length + ")" }));
      for (const item of unfinished) {
        const row = el("div", { cls: "row row-static" },
          el("span", { cls: "row-text", text: (item.text || item.kind || "Unreadable save") + " — " + (item.message || item.why || "") }),
          el("span", { cls: scopeDotClass(item.scope), "aria-hidden": "true" }),
          el("small", { cls: "hide", text: recordScope(item.scope) }),
          el("div", { cls: "row-actions" },
            el("button", {
              cls: "btn sm",
              type: "button",
              on: async () => {
                const text = (item.text || "").trim();
                if ((text || item.topic) && !await mayKeep(text || item.topic, text ? item.topic : "")) return;
                const res = await recordApi().record_retry(item.id, Boolean(text || item.topic));
                showToast(res.status === "ok" ? "Save finished." : (res.message || "Retry failed."), res.status === "ok" ? "ok" : "err");
                await refreshOverview(false);
              },
            }, "Save again"),
            el("button", {
              cls: "btn sm no",
              type: "button",
              on: async () => {
                const ok = await recordConfirm("Discard unfinished save?", item.text || "Unfinished save", "Discard");
                if (!ok) return;
                const res = await recordApi().record_discard(item.id);
                showToast(res.status === "ok" ? "Discarded unfinished save." : (res.message || "Discard failed."), res.status === "ok" ? "ok" : "err");
                await refreshOverview(false);
              },
            }, "Discard")
          )
        );
        body.appendChild(row);
      }
    }

    const plain = !searchQuery && !scopeFilter && !tagFilter && !showDeleted;
    const changedFiles = plain ? outsideCard(outside.files, outside.more) : null;
    if (changedFiles) body.appendChild(changedFiles);
    const note = plain ? searchNote() : null;
    if (note) body.appendChild(note);
    const steps = plain ? firstSteps() || updateQuestion() : null;
    if (steps) body.appendChild(steps);

    const memories = memoryListKey === memoryKey() ? records.memories || [] : [];
    const selection = memorySelected && selectionControls(memorySelected,
      memories.map(m => [m.memory, { memory: m.memory, expected: m.tips }]),
      [["Remove", removeMemories], ["Tags and scopes…", editLabels]],
      closeMemorySelection, selectMatchingMemories, "mem");
    if (selection) body.appendChild(selection.bar);
    if (plain && !memories.length && noteList.total) body.appendChild(notesAreHere());
    if (memories.length) {
      memories.forEach((m, i) => {
        const statusPill = m.deleted
          ? el("span", { cls: "pill", text: "Deleted" })
          : (m.value === null ? el("span", { cls: "pill warn", text: "Needs review" }) : null);
        const sourcePill = m.source_status === "changed"
          ? el("span", { cls: "pill warn", text: "Its note changed. Check it again." })
          : m.source_status === "missing" ? el("span", { cls: "pill", text: "The original is no longer there." }) : null;
        const open = (edit = false) => {
          openMemory = m;
          listAt = i;
          editing = false;
          shownFact = "";
          if (edit) editMemory();
          else draw("primary");
        };
        const row = el(selection ? "div" : "button", {
          cls: "row" + (selection ? " row-static" : i === listAt ? " on" : ""),
          type: selection ? null : "button",
          on: selection ? null : () => open(),
        },
          el("span", { cls: "row-text", text: m.topic ? m.topic + " · " + (m.text ?? "Memory needs review") : m.text ?? "Memory needs review" }),
          statusPill, sourcePill,
          ...(m.tags || []).slice(0, 2).map(tag => el("span", { cls: "row-tag hide", text: "#" + tag })),
          (m.tags || []).length > 2 ? el("span", { cls: "row-tag hide", text: "+" + (m.tags.length - 2), title: m.tags.slice(2).join(", ") }) : null,
          ...scopesOf(m).map(s => el("span", { cls: scopeDotClass(s), "aria-hidden": "true" })),
          el("small", { cls: "hide", text: scopesOf(m).map(recordScope).join(" + ") }),
          el("small", { text: shortDate(m.date), title: recordDate(m.date) })
        );
        row.dataset.memory = m.memory;
        row.dataset.at = i;
        if (selection) {
          const input = selection.checkbox(m.memory, m.text || "memory");
          input.classList.add("memory-check");
          row.prepend(input);
        }
        body.appendChild(rowActions(row, () => [
          ["Open", () => open()], copyTextAction(m.value ?? m.text),
          !m.deleted && [showFileLabel(), () => showMemoryFile(m.memory)],
          m.value !== null && ["Edit", () => open(true)],
          !m.deleted && m.value !== null && ["Tags and scopes…", () => editLabels([{ memory: m.memory, expected: m.tips }])],
          m.value !== null && ["Delete", () => deleteMemory(m)],
        ], selection, m.memory, row.querySelector("input") || row));
      });
    } else if (!unfinished.length && !steps) {
      body.appendChild(el("div", { cls: "empty" },
        el("div", { cls: "empty-inner" },
          el("p", { text: searchQuery || scopeFilter || tagFilter ? (searchQuery || !(records.own_scopes || []).includes(scopeFilter) ? "No memory matches." : "Nothing in " + recordScope(scopeFilter) + " yet.") : "No memories saved yet." }),
          el("button", {
            cls: "btn go",
            type: "button",
            on: () => { startAdding(); addScopeValue = scopeFilter || "personal"; draw(); },
          }, searchQuery || scopeFilter || tagFilter ? "Add a memory" : "Add your first memory")
        )
      ));
    }

    const rejections = records.rejections || [];
    if (rejections.length) {
      body.appendChild(el("div", { cls: "list-section-head", text: "Rejected suggestions (" + rejections.length + ")" }));
      for (const rej of rejections) {
        body.appendChild(el("div", { cls: "row row-static" },
          el("span", { cls: "row-text", text: rej.text || "Rejected suggestion" }),
          el("small", { text: shortDate(rej.date), title: recordDate(rej.date) }),
          el("div", { cls: "row-actions" },
            el("button", {
              cls: "btn sm",
              type: "button",
              on: () => runUndo(rej.revision),
            }, "Undo rejection")
          )
        ));
      }
    }

    if (records.next_page != null) {
      body.appendChild(el("div", { cls: "list-footer" },
        el("button", {
          id: "record-more",
          cls: "btn",
          type: "button",
          on: () => loadMemories(true),
        }, "Show more")
      ));
    }

    return [top, body];
  }

  // --------------------------------------------------------------------------
  // View: Notes, the person's own files. AIKB shows them and changes nothing in them.
  // --------------------------------------------------------------------------

  function notesAreHere() {
    return el("section", { cls: "steps", id: "notes-are-here", "aria-label": "Your notes" },
      el("div", { cls: "steps-head" }, el("h2", { text: noteList.total === 1 ? "Your note is here" : "Your " + noteList.total.toLocaleString() + " notes are here" })),
      el("p", { cls: "muted", text: "They are under Notes. This screen is for memories: single facts that you or your assistants save from now on." }),
      el("div", { cls: "btn-row" }, el("button", { cls: "btn go sm", type: "button", on: () => goView("note", "") }, "Open Notes")));
  }

  const folderLabel = (name) => name ? recordScope(name) : "In the AIKB folder";

  let noteMode = "todo", noteSelection = null, noteReview = null;
  const noteEdits = new Map();  // reviews with changes that are not saved yet
  const notesKey = () => JSON.stringify([noteQuery, noteFolder, sorts.note.value, foldAllNotes, [...foldedNotes], noteMode]);
  const isFolded = name => foldAllNotes !== foldedNotes.has(name);

  function foldNotes(name, focusTarget) {
    if (typeof name === "boolean") {
      foldAllNotes = name;
      foldedNotes.clear();
    } else if (!foldedNotes.delete(name)) foldedNotes.add(name);
    writeWindowPreference("notes-fold", [foldAllNotes, [...foldedNotes]]);
    const top = mainEl.querySelector(".body").scrollTop;
    draw(focusTarget);
    mainEl.querySelector(".body").scrollTop = top;
    loadNotes(false, focusTarget);
  }

  async function loadNotes(append, focusTarget) {
    const mine = ++noteAsk;
    const asked = notesKey();
    noteSelection?.sync?.();
    if (append && noteList.asked !== asked) append = false;  // other words or another folder since the rows on the screen
    const res = await recordApi().note_list(noteQuery, noteFolder, false, append ? noteList.next : null, sorts.note.value,
      foldAllNotes ? { except: [...foldedNotes] } : [...foldedNotes], noteQuery.trim() ? "all" : noteMode)
      .catch(() => ({ status: "error", message: "AIKB could not read your notes. Try again." }));
    if (mine !== noteAsk || asked !== notesKey()) {
      // The person went on before the first list came. The menu still has to know that there are notes.
      if (noteList.asked === undefined) {
        noteList = res.status === "ok" ? { ...noteList, total: res.total, guides: res.guides, message: undefined } : { ...noteList, message: res.message };
        drawMenuInPlace();
      }
      return;
    }
    if (res.status !== "ok") noteList = { ...noteList, message: res.message };
    else noteList = { ...res, asked, notes: append ? [...noteList.notes, ...res.notes] : res.notes };
    if (!append) { noteAt = 0; noteGuides = null; }
    if (view !== "note" || openNote) return drawMenuInPlace();
    if (rowMenu) { draw(); return; }
    if (focusTarget) {
      const body = mainEl.querySelector(".body");
      const top = body?.scrollTop || 0;
      const held = mainEl.contains(document.activeElement) && document.activeElement.dataset.focus === focusTarget;
      draw(held ? focusTarget : undefined);
      mainEl.querySelector(".body").scrollTop = top;
      return;
    }
    const q = $("note-q");
    const typing = q && document.activeElement === q;
    if (document.activeElement && document.activeElement.id === "note-folder") { draw(); if ($("note-folder")) $("note-folder").focus(); return; }
    if (!typing) return drawInPlace();
    draw();
    $("note-q").focus();
  }

  // Returns false when it has to be tried again
  async function loadNotesQuietly() {
    const mine = noteAsk, asked = notesKey();
    if (noteList.asked !== asked) return false;  // another list is on its way
    const res = await recordApi().note_list(noteQuery, noteFolder, false, null, sorts.note.value,
      foldAllNotes ? { except: [...foldedNotes] } : [...foldedNotes], noteQuery.trim() ? "all" : noteMode).catch(() => null);
    if (mine !== noteAsk || asked !== notesKey() || view !== "note" || res?.status !== "ok" || !calm()) return false;
    const at = noteList.notes[noteAt]?.path;
    noteList = noteGuides || (noteList.notes.length > res.notes.length && noteList.notes.length > 100)
      ? { ...noteList, conversion: res.conversion }  // more is open below: only the box on top is new
      : { ...res, asked };
    noteAt = Math.max(0, noteList.notes.findIndex(n => n.path === at));
    keepPlace(drawAsTyped);
    return true;
  }

  async function readNote(row, at) {
    clearTimeout(searchTimer);  // a search that waits would take this click's place
    const mine = ++noteAsk;
    const res = await recordApi().note_read(row.path).catch(() => ({ status: "error", message: "AIKB could not open this note. Try again." }));
    if (mine !== noteAsk || view !== "note") return;
    if (res.status !== "ok") {
      showToast(res.message, "err");
      return loadNotes(false);  // the list is out of date, or a search was waiting
    }
    openNote = { ...res, listed: at !== undefined };
    if (at !== undefined) noteAt = at;
    draw("back");
    mainEl.querySelector(".body").scrollTop = 0;
  }

  async function showNoteFile(path) {
    const res = await recordApi().note_show_file(path).catch(() => ({ status: "error", message: "AIKB could not show the file." }));
    showToast(res.message, res.status === "ok" ? "ok" : "err");
  }

  async function noteAction(call, done, refused) {
    if (busy) return;
    startAction();
    try {
      const res = await call();
      if (res.status === "ok") return await done(res);
      if (refused) refused(res);
      showToast(res.message || "AIKB could not complete that action.", "warn");
    } catch (_) {
      showToast("AIKB could not complete that action. Refresh and try again.", "warn");
    } finally {
      release();
    }
  }

  function turnNotes(paths, folder = null) {
    return noteAction(() => recordApi().note_memory_queue(paths, folder), async res => {
      noteSelection = null;
      if (view === "note") openNote = null;
      showToast(res.count ? res.count + (res.count === 1 ? " note chosen." : " notes chosen.") :
        "No additional notes could be chosen.", res.count ? "ok" : "warn");
      await loadNotes(false);
    });
  }

  function keepNoteFolder(name) {
    return noteAction(() => recordApi().note_keep_documents(name), async () => {
      noteReview = null;
      await loadNotes(false);
    });
  }

  async function openNoteReview(id) {
    const navigation = navigationVersion;
    return noteAction(() => recordApi().note_memory_group(id), res => {
      if (navigation !== navigationVersion || view !== "note" || openNote) return;
      noteReview = withNoteEdits(res);
      draw("note-review");
    });
  }

  async function decideNoteReview(review, action) {
    return noteAction(() => {
      const selection = review.rows.flatMap((row, index) => row.checked ? [{
        index, position: row.position, text: row.text, topic: row.topic, confirmation: row.status === "warn" ? row.reasons : null,
      }] : []);
      return recordApi().note_memory_decide(review.id, action, selection);
    }, async res => {
      noteReview = null;
      noteEdits.delete(review.id);
      if (res.revision) {
        showToast(res.count ? res.count + (res.count === 1 ? " memory saved." : " memories saved.") :
          "This group was saved.", "ok", res.revision, null, "note-memories");
        historyCache.clear();
        await refreshOverview(false);
      } else showToast("Note skipped.", "ok");
      await loadNotes(false);
    }, res => {
      if (res.status !== "review") return;
      for (const { index, ...issue } of res.issues) Object.assign(review.rows[index], issue, { checked: false });
      if (noteReview === review) draw("note-review");
    });
  }

  function withNoteEdits(group) {
    const kept = new Map((noteEdits.get(group.id)?.rows || []).map(row => [row.position, row]));
    return { ...group, rows: (group.rows || []).map(row => {
      const mine = kept.get(row.position);
      if (mine?.edited) return { ...row, text: mine.text, topic: mine.topic, checked: mine.checked, edited: true,
        confirmation: mine.confirmation, problem: mine.problem };
      return { ...row, checked: row.status === "clean" ? mine?.checked ?? !row.left :
        row.status === "warn" && Boolean(mine?.checked), problem: mine?.problem };
    }) };
  }

  function openNoteReviewAll() {
    const navigation = navigationVersion;
    return noteAction(() => recordApi().note_memory_groups(), res => {
      if (navigation !== navigationVersion || view !== "note" || openNote) return;
      noteReview = { groups: res.groups.map(withNoteEdits) };
      draw("note-review-all");
    });
  }

  function noteReviewFocus() {
    const count = noteList.conversion?.review_count;
    return noteReview?.groups ? "note-review-all" : count > 1 ? "review-all" : count ? "review-next" : "notes-heading";
  }

  async function decideNoteReviewAll(review, skip) {
    const ids = review.groups.map(group => group.id);
    const total = review.groups.reduce((sum, group) => sum + group.rows.length, 0);
    if (skip && !await recordConfirm("Skip the rest?",
      "You will throw away " + total + (total === 1 ? " suggestion. " : " suggestions. ") + "Your notes stay.", "Skip the rest")) return;
    const navigation = navigationVersion;
    await noteAction(() => skip ? recordApi().note_memory_skip_many(ids) :
      recordApi().note_memory_decide_many(review.groups.map(group => ({
        id: group.id, count: group.rows.length,
        selection: group.rows.flatMap((row, index) => !group.changed && row.checked ? [{
          index, text: row.text, topic: row.topic, confirmation: row.confirmation ?? (row.status === "warn" ? row.reasons : null),
        }] : []),
        edited: group.rows.flatMap((row, index) => row.edited ? [index] : []),
      }))), async res => {
      const result = await recordApi().note_memory_groups().catch(() => null);
      const reviewed = new Set(ids);
      const left = result?.groups?.filter(group => reviewed.has(group.id));
      const byNote = new Map();
      for (const issue of res.problems) {
        if (!byNote.has(issue.id)) byNote.set(issue.id, new Map());
        byNote.get(issue.id).set(issue.index, issue);
      }
      const saved = res.count ? res.count + (res.count === 1 ? " memory saved from " : " memories saved from ") +
        res.notes + (res.notes === 1 ? " note." : " notes.") : res.revision ? "Your memories were saved." : "";
      if (res.revision) {
        historyCache.clear();
        showToast(saved, "ok", res.revision, null, "note-memories");
        await refreshOverview(false);
      } else {
        showToast(skip && !res.problems.length ? "Suggestions skipped." :
          left?.length ? "You still have suggestions to review." : "No memories saved.", "ok");
      }
      if (left) {
        const waiting = new Map(left.map(group => [group.id, group]));
        for (const group of review.groups) {
          const positions = new Set(waiting.get(group.id)?.rows?.map(row => row.position));
          const issues = byNote.get(group.id) || new Map();
          if (noteEdits.has(group.id) || issues.size) {
            const rows = group.rows.filter((row, index) => {
              const issue = issues.get(index);
              if (issue) Object.assign(row, { checked: false, confirmation: issue.confirmation,
                problem: issue.confirmation?.map(recordReason).join(" ") || issue.message });
              if (!issues.has(undefined)) row.checked = false;
              return positions.has(row.position) && (row.edited || issue);
            });
            if (rows.length) noteEdits.set(group.id, { rows });
            else noteEdits.delete(group.id);
          }
        }
        if (noteReview === review) {
          noteReview = left.length ? { groups: left.map(group => ({
            ...withNoteEdits(group),
            message: byNote.get(group.id)?.get(undefined)?.message || group.message,
          })), show: review.show, message: "You still have suggestions to review." } : null;
        }
      } else if (noteReview === review) noteReview = null;
      await loadNotes(false);
      if (view === "note" && !openNote && navigation === navigationVersion) {
        draw(noteReviewFocus());
      }
    });
  }

  function drawNoteReviewAll(review) {
    const count = el("div", { role: "status" });
    const controls = [];
    let ticked = 0, total = 0;
    const save = actionBtn("Save selected", "", () => decideNoteReviewAll(review, false), "go", null, () => ticked > 0);
    const flagged = (row) => row.status === "warn" || Boolean(row.problem);
    const warned = review.groups.flatMap(group => group.rows).filter(flagged).length;
    function update() {
      const risky = review.groups.flatMap(group => group.rows).filter(row => row.checked && flagged(row)).length;
      count.textContent = ticked + " of " + total + " selected" + (risky ? ", " + risky + " with a warning" : "");
      updateAvailability(save);
    }
    function tickAll(value, safeOnly) {
      for (const group of controls) group.tick(value, safeOnly);
      update();
    }
    // Rows stay where they are while the person selects. They are sorted out again at the next choice here.
    const show = el("select", { id: "note-review-show", cls: "field-select", "aria-label": "Show" },
      ...[["all", "Show all"], ["left", "Show not selected"], ...(warned ? [["warned", "Show with a warning"]] : [])].map(([value, text]) => new Option(text, value)));
    show.value = [...show.options].some(option => option.value === review.show) ? review.show : "all";
    show.addEventListener("change", () => { review.show = show.value; filter(); });
    const nothing = el("p", { cls: "muted", role: "status", hidden: true, text: "Nothing to show here. Choose “Show all” to see the others." });
    const bulk = {
      safe: actionBtn("Select all safe ones", "", () => tickAll(true, true)),
      all: actionBtn("Select all", "", () => tickAll(true, false)),
      none: actionBtn("Clear all", "", () => tickAll(false, false)),
    };
    bulk.safe.hidden = !warned;
    function filter() {
      let shown = 0;
      for (const group of controls) shown += group.filter(show.value);
      nothing.hidden = show.value === "all" || shown > 0;
      bulk.all.textContent = show.value === "all" ? "Select all" : "Select all shown";
      bulk.safe.textContent = show.value === "all" ? "Select all safe ones" : "Select safe ones shown";
      bulk.none.textContent = show.value === "all" ? "Clear all" : "Clear all shown";
    }
    const panel = el("section", { cls: "steps", id: "note-review-all", "aria-labelledby": "note-review-all-title" },
      el("div", { cls: "note-review-bar" },
        el("h2", { id: "note-review-all-title", text: "Review all", tabindex: "-1", "data-focus": "note-review-all" }),
        count,
        el("div", { cls: "btn-row" },
          show, bulk.safe, bulk.all, bulk.none, save,
          actionBtn("Skip the rest", "", () => decideNoteReviewAll(review, true)),
          actionBtn("Back to notes", "", () => { noteReview = null; draw(noteReviewFocus()); }))));
    if (review.message) panel.append(el("p", { text: review.message }));
    panel.append(nothing);
    for (const group of review.groups) {
      const rows = [];
      controls.push({
        tick(value, safeOnly) {
          for (const row of rows) if (!row.box.hidden && !row.check.disabled && (!safeOnly || row.safe())) row.set(value);
        },
        filter(kind) {
          for (const row of rows) row.box.hidden = kind === "left" ? row.check.checked : kind === "warned" && !row.flagged();
          const shown = rows.filter(row => !row.box.hidden).length;
          section.hidden = kind !== "all" && !shown;
          return shown;
        },
      });
      const section = el("section", { cls: "note-review-group" },
        el("h3", {}, actionBtn(group.path, "", () => readNote({ path: group.path }))));
      if (group.message || group.changed || group.interrupted || group.revision || !group.rows.length) {
        section.append(el("p", { cls: "muted", text: group.message || (group.changed ?
          "The note or the assistant’s access changed." : group.interrupted ? "The save was interrupted. Check your choices." :
          group.revision ? "These memories were saved." : "No memories were suggested.") }));
      }
      group.rows.forEach((row, index) => {
        const check = el("input", { type: "checkbox", checked: !group.changed && row.checked,
          disabled: group.changed || !row.edited && ["blocked", "duplicate"].includes(row.status),
          "aria-label": "Save memory " + (index + 1) + " from " + group.path,
          on: () => { set(check.checked); update(); } });
        if (check.checked) ticked++;
        total++;
        let counted = check.checked;
        function set(value) {
          if (value !== counted || row.checked !== value) {
            ticked += Number(value) - Number(counted);
            counted = row.checked = value;
            noteEdits.set(group.id, group);
          }
          check.checked = value;
        }
        const reason = el("p", { cls: flagged(row) ? "note-warning" : "muted", text: row.problem || [...row.reasons.map(recordReason), row.duplicate].filter(Boolean).join(" ") });
        const summary = el("label", { cls: "note-review-text" }, check,
          el("span", {}, row.text || "Blocked suggestion", row.topic ? el("small", { cls: "muted", text: row.topic }) : null));
        const editor = el("div", { cls: "note-review-edit" });
        const editButton = actionBtn("Edit", "", () => edit(true), "", {
          "aria-label": "Edit memory " + (index + 1) + " from " + group.path,
        }, () => !group.changed && row.editable);
        function edit(focus) {
          if (editor.childElementCount) return editor.querySelector("textarea").focus();
          const text = el("textarea", { cls: "field-textarea", rows: 2, maxlength: 1000, "aria-label": "Memory " + (index + 1) });
          const topic = el("input", { cls: "field-input", type: "text", maxlength: 60, "aria-label": "Topic " + (index + 1) });
          text.value = row.text;
          topic.value = row.topic;
          function change() {
            Object.assign(row, { text: text.value, topic: topic.value, edited: true, confirmation: undefined, problem: undefined });
            noteEdits.set(group.id, group);
            check.disabled = !row.text.trim() || !row.topic.trim();
            if (check.disabled) set(false);
            reason.textContent = "";
            reason.className = "muted";
            update();
          }
          text.addEventListener("input", change);
          topic.addEventListener("input", change);
          summary.lastChild.hidden = true;
          editButton.hidden = true;
          editor.append(text, topic);
          if (focus) text.focus();
        }
        if (row.edited) edit(false);
        const box = el("div", { cls: "note-review-row" }, summary, editButton, editor, reason);
        section.append(box);
        rows.push({ box, check, set, flagged: () => flagged(row), safe: () => row.status === "clean" && !row.edited && !row.problem });
      });
      panel.append(section);
    }
    filter();
    update();
    return panel;
  }

  function drawNoteConversion() {
    const info = noteList.conversion;
    if (!info || !(info.waiting || info.review_count || info.nothing.length)) return null;
    const review = info.review[0];
    const prompt = el("details", { cls: "card-details" }, el("summary", { text: "Show the prompt" }),
      el("pre", { cls: "code-out", text: info.request }));
    const copy = copyButton(info.request, "Copy the prompt") || actionBtn("Copy the prompt", "", () => {
      prompt.open = true;
      const range = document.createRange();
      range.selectNodeContents(prompt.querySelector("pre"));
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
    });
    const names = Object.entries(assistantWorkspace().grants || {}).filter(([, g]) => g.mode === "read-write" && !g.paused && hasAccess(g)).map(([id]) => assistantName(id));
    const step = (n, title, ...body) => el("li", { cls: "now" },
      el("div", { cls: "step-title" }, el("span", { cls: "step-mark", "aria-hidden": "true", text: String(n) }), title), ...body);
    return el("section", { cls: "steps", id: "note-conversion", "aria-label": "Turn into memories" },
      el("div", { cls: "steps-head" }, el("h2", { text: "Turn into memories" })),
      STATE?.workspace?.capture_paused ? el("p", { cls: "warn", text: "Capturing is paused." }) : null,
      info.waiting ? el("p", { text: info.waiting + (info.waiting === 1 ? " note waiting" : " notes waiting") +
        ". One of your AI assistants reads what you chose and suggests short memories from it. Nothing is saved until you have looked at them." }) : null,
      info.waiting ? el("ol", {},
        info.hidden.length ? el("li", { cls: "now" },
          el("p", { cls: "banner warn", text: (info.hidden.length === 1 ? "One of these notes has" : info.hidden.length + " of these notes have") +
            " text that looks like a password or key. AIKB leaves it out of what the assistant gets, but it cannot recognize every one. If a note should not leave this computer, skip it." }),
          el("details", { cls: "card-details" }, el("summary", { text: info.hidden.length === 1 ? "Show the note" : "Show the notes" }),
            ...info.hidden.map(path => el("div", { cls: "btn-row" }, el("span", { text: path }),
              actionBtn("Skip this note", "", () => decideNoteReview({ id: info.pending[path], path, rows: [] }, "skip"), "", { "aria-label": "Skip this note: " + path }))))) : null,
        step(1, "Copy the prompt", el("p", { cls: "muted", text: "A prompt is a message for an AI assistant. AIKB wrote this one for you." }),
          el("div", { cls: "btn-row" }, copy), prompt),
        step(2, "Paste it into a chat with your assistant, and send it", el("p", { cls: "muted", text: names.length
          ? "Use " + new Intl.ListFormat("en", { type: "disjunction" }).format(names) + ". It needs access to the scope these notes are in."
          : "None of your assistants may suggest memories yet. Give one Read and suggest access first." }),
          names.length ? null : el("div", { cls: "btn-row" }, actionBtn("Choose access", "", () => goView("bot", "", true)))),
        step(3, "Come back here to choose what to keep", el("p", { cls: "muted", text: "The suggestions show up on this page." }))) : null,
      info.waiting ? el("p", { cls: "muted", text: "AIKB itself sends nothing. The company behind your assistant will see the text of the notes you chose, unless it uses a model on your own computer." }) : null,
      info.reading.length ? el("details", { cls: "card-details" }, el("summary", { text: "Notes handed to an assistant" }),
        ...info.reading.map(job => el("div", { cls: "btn-row" }, el("span", { text: job.path }),
          actionBtn("Skip this note", "", () => decideNoteReview({ ...job, rows: [] }, "skip"))))) : null,
      review ? el("div", { cls: "btn-row" },
        el("span", { text: info.review_count + (info.review_count === 1 ? " note ready for review." : " notes ready for review.") }),
        info.review_count > 1 ? actionBtn("Review all", "", openNoteReviewAll, "go", { "data-focus": "review-all" }) : null,
        actionBtn("Review next note", "", () => openNoteReview(review.id), info.review_count > 1 ? "" : "go",
          { "data-focus": "review-next" })) : null,
      info.nothing.length ? el("details", { cls: "card-details", id: "notes-nothing" },
        el("summary", { text: info.nothing.length + (info.nothing.length === 1 ? " note had nothing to save" : " notes had nothing to save") }),
        el("p", { cls: "muted", text: "Your assistant found nothing worth keeping in " + (info.nothing.length === 1 ? "it" : "them") + ", so AIKB counts " +
          (info.nothing.length === 1 ? "it" : "them") + " as done. Put a note back to choose it again." }),
        info.nothing.length > 1 ? el("div", { cls: "btn-row" }, actionBtn("Put all back", "", () => putNotesBack(info.nothing))) : null,
        ...info.nothing.map(path => el("div", { cls: "btn-row" }, el("span", { text: path }),
          actionBtn("Put back", "", () => putNotesBack([path]), "", { "aria-label": "Put back: " + path })))) : null);
  }

  function putNotesBack(paths) {
    return noteAction(() => recordApi().note_memory_put_back(paths), async () => {
      showToast(paths.length === 1 ? "The note is to do again." : paths.length + " notes are to do again.", "ok");
      await loadNotes(false, "notes-heading");
    });
  }

  function drawNoteReview(review) {
    const save = actionBtn("Save selected", "", () => decideNoteReview(review, "save"), "go", null,
      () => !review.changed && review.rows.some(row => row.checked));
    const update = () => updateAvailability(save);
    const title = el("h2", { text: review.path });
    const panel = el("section", { cls: "steps", id: "note-review", "aria-label": "Review note memories", tabindex: "-1",
      "data-focus": "note-review" }, title,
      el("div", { cls: "btn-row" }, actionBtn("Open note", "", () => readNote({ path: review.path })),
        actionBtn("Back to notes", "", () => { noteReview = null; draw("review-next"); })));
    if (review.revision) {
      panel.append(el("p", { text: "All the selected memories were saved." }),
        el("div", { cls: "btn-row" },
          actionBtn("Undo", "", async () => {
            await decideNoteReview(review, "skip");
            if (lastUndoRevision === review.revision) await runUndo(review.revision, "note-memories");
          }),
          actionBtn("Done", "", () => decideNoteReview(review, "skip"), "go")));
      return panel;
    }
    if (review.changed) panel.append(el("p", { cls: "warn", text: "The note or the assistant’s access changed. Skip this review and choose the note again." }));
    if (review.interrupted) panel.append(el("p", { cls: "warn", text: "The save was interrupted. Review your choices before saving again." }));
    if (!review.rows.length) panel.append(el("p", { text: "The assistant found no memories to suggest." }));
    review.rows.forEach((row, index) => {
      const reason = el("p", { cls: row.status === "warn" ? "note-warning" : "muted", text: [...row.reasons.map(recordReason), row.duplicate].filter(Boolean).join(" ") });
      const check = el("input", { type: "checkbox", checked: row.checked, disabled: !row.edited && (row.status === "blocked" || row.status === "duplicate"),
        "aria-label": "Save memory " + (index + 1), on: () => { row.checked = check.checked; noteEdits.set(review.id, review); update(); } });
      const text = el("textarea", { cls: "field-textarea", rows: 2, maxlength: 1000, "aria-label": "Memory " + (index + 1) });
      const topic = el("input", { cls: "field-input", type: "text", maxlength: 60, placeholder: "Topic (optional)", "aria-label": "Topic " + (index + 1) });
      text.value = row.text;
      topic.value = row.topic;
      function edit() {
        row.text = text.value;
        row.topic = topic.value;
        row.edited = true;
        noteEdits.set(review.id, review);
        check.disabled = false;
        check.checked = row.checked = Boolean(row.text.trim());
        update();
      }
      text.addEventListener("input", edit);
      topic.addEventListener("input", edit);
      panel.append(el("div", { cls: "note-memory-row" },
        el("label", { cls: "check-inline" }, check, row.heading || "Memory " + (index + 1)),
        row.text || row.heading ? text : null, row.text || row.heading ? topic : null, reason.textContent ? reason : null));
    });
    panel.append(el("div", { cls: "btn-row" }, save, actionBtn("Skip this note", "", () => decideNoteReview(review, "skip"))));
    return panel;
  }

  function noteRow(n, i, selection) {
    const open = () => readNote(n, i);
    const eligible = i !== undefined && ["todo", "changed"].includes(n.conversion) && !n.queued;
    const row = el("button", { cls: "row" + (i !== undefined && i === noteAt ? " on" : ""), type: "button", on: open },
      el("span", { cls: "row-text" }, n.title, el("span", { cls: "note-where", text: n.path })),
      el("small", { text: n.queued ? "Waiting" : n.conversion === "changed" ? "Note changed · Check again" : n.changed }));
    if (i !== undefined) row.dataset.at = i;
    const check = selection && selection.checkbox(eligible ? n.path : null, n.title);
    return rowActions(check ? el("div", { cls: "msg-select-row" }, el("label", {}, check), row) : row, () => [
      ["Open", open],
      eligible ? ["Turn into memories", () => turnNotes([n.path])] : null,
      n.queue_id ? ["Remove from queue", () => decideNoteReview({ id: n.queue_id, rows: [] }, "skip")] : null,
      copyTextAction(async () => {
        const result = await recordApi().note_read(n.path);
        if (result.status !== "ok" || result.message) throw new Error(result.message);
        return result.text;
      }),
      [showFileLabel(), () => showNoteFile(n.path)],
    ], selection, n.path, check || row);
  }

  function drawNotes() {
    if (openNote) return drawOpenNote();
    const q = el("input", { id: "note-q", cls: "search-input", type: "search", placeholder: "Search notes", "aria-label": "Search notes" });
    q.value = noteQuery;
    q.addEventListener("input", () => {
      noteQuery = q.value;
      noteSelection?.sync?.();
      rememberLocation(true);
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { searchEntry = false; loadNotes(false); }, 220);
    });
    const folders = el("select", { id: "note-folder", cls: "field-select", "aria-label": "Folder" });
    folders.addEventListener("change", () => {
      noteFolder = folders.value === "*" ? null : folders.value.slice(1);
      rememberLocation();
      loadNotes(false);
    });
    folders.add(new Option("All folders", "*", false, noteFolder === null));
    for (const f of noteList.folders) folders.add(new Option(folderLabel(f.name) + " (" + f.count + ")", "/" + f.name, false, noteFolder === f.name));
    const top = el("div", { cls: "top" }, el("h1", { text: "Notes", tabindex: "-1", "data-focus": "notes-heading" }), q, noteList.folders.length > 1 ? folders : null, el("div", { cls: "sp" }),
      sortControl("note", () => loadNotes(false, "note-sort")),
      el("button", { cls: "ic", type: "button", title: "Refresh", on: () => loadNotes(false) }, iconSvg("refresh")));

    const body = el("div", { cls: "body" });
    if (noteList.message) body.appendChild(el("div", { cls: "banner err", text: noteList.message }));
    if (noteReview) {
      body.appendChild(noteReview.groups ? drawNoteReviewAll(noteReview) : drawNoteReview(noteReview));
      return [top, body];
    }
    const conversion = drawNoteConversion();
    if (conversion) body.appendChild(conversion);
    const from1x = STATE && STATE.workspace && STATE.workspace.from_1x;
    if (from1x && !noteQuery && noteFolder === null && noteList.total) {
      const left = Object.values(noteList.progress || {}).reduce((count, folder) => count + folder.todo, 0);
      body.appendChild(el("p", { cls: "muted note-intro",
        text: "AIKB 1.x notes · " + left.toLocaleString() + " left to do" }));
    }
    const searching = Boolean(noteQuery.trim());
    const currentNotes = () => noteList.asked === notesKey();
    const selectable = noteList.notes.filter(n => (searching || !isFolded(n.folder)) &&
      (noteFolder === null || n.folder === noteFolder) && ["todo", "changed"].includes(n.conversion) && !n.queued);
    if (noteSelection) {
      const visible = new Set(selectable.map(n => n.path));
      for (const path of noteSelection.rows.keys()) if (!visible.has(path)) noteSelection.rows.delete(path);
      if (!visible.has(noteSelection.anchor)) noteSelection.anchor = null;
    }
    const selection = noteSelection && selectionControls(noteSelection, selectable.map(n => [n.path, n.path]),
      [["Turn into memories", paths => turnNotes(paths)]], () => { noteSelection = null; draw("note-select"); }, undefined, "note", currentNotes);
    if (selection) noteSelection.sync = selection.sync;
    if (selection) body.appendChild(selection.bar);
    if (!selection && noteList.folders.length) body.appendChild(el("div", { cls: "btn-row note-tools" },
      searching ? null : actionBtn(noteMode === "todo" ? "Show all notes and documents" : "Show to do", "", () => {
        noteMode = noteMode === "todo" ? "all" : "todo";
        loadNotes(false);
      }),
      selectable.length ? actionBtn("Select notes", "", () => { noteSelection = newSelection(); draw("note-select-all"); }, "", { "data-focus": "note-select" }) : null));
    const byFolder = new Map();
    noteList.notes.forEach((n, i) => {
      if (!byFolder.has(n.folder)) byFolder.set(n.folder, []);
      byFolder.get(n.folder).push([n, i]);
    });
    const shown = noteList.folders.filter(f => searching ? byFolder.has(f.name) : noteFolder === null || noteFolder === f.name);
    if (!searching && shown.length) body.appendChild(el("div", { cls: "note-fold-controls" },
      ...[[true, "Fold all"], [false, "Open all"]].map(([fold, label]) => el("button", {
        cls: "btn sm", type: "button", "data-focus": label, on: () => foldNotes(fold, label),
      }, label))));
    for (const folder of shown) {
      const f = { ...folder, ...noteList.progress?.[folder.name] };
      const expanded = searching || !isFolded(f.name);
      const focus = "note-folder:" + f.name;
      const label = [el("span", { cls: scopeDotClass(f.name), "aria-hidden": "true" }), el("span", { text: folderLabel(f.name) }),
        el("small", { text: f.kept ? f.count.toLocaleString() + " documents" :
          f.done.toLocaleString() + " of " + f.count.toLocaleString() + " notes done" })];
      const heading = searching ? el("div", { cls: "list-section-head" }, ...label)
        : el("button", { cls: "list-section-head", type: "button", "aria-expanded": String(expanded),
          "data-focus": focus, on: () => foldNotes(f.name, focus) },
          el("span", { cls: "folder-arrow" }, iconSvg("chevron")), ...label);
      const actions = () => [
        !f.kept && f.todo && !f.closed ? ["Turn into memories", () => turnNotes(null, f.name)] : null,
        !f.kept ? ["Keep as documents", () => keepNoteFolder(f.name)] : null,
      ];
      const menu = !f.kept ? el("button", { cls: "btn sm", type: "button", "aria-label": "Actions for " + folderLabel(f.name),
        on: event => event.currentTarget.dispatchEvent(new KeyboardEvent("keydown", { key: "ContextMenu", bubbles: true })) }, "Actions") : null;
      const head = el("div", { cls: "note-folder-head" }, heading, menu);
      if (menu) rowActions(head, actions, null, null, menu);
      const section = el("section", { cls: "note-folder-group" }, head);
      if (expanded) {
        if (f.closed) section.appendChild(el("p", { cls: "muted note-intro", text:
          "Assistants cannot search this folder because of its name. Use only letters without accents, digits, - and _ in the name to change that." }));
        for (const [n, i] of byFolder.get(f.name) || []) section.appendChild(noteRow(n, i, selection));
      }
      body.appendChild(section);
    }
    if (noteList.next != null && noteList.asked === notesKey()) body.appendChild(el("div", { cls: "list-footer" },
      el("button", { cls: "btn", id: "note-more", type: "button", on: () => loadNotes(true) }, "Show more"),
      el("span", { cls: "muted", text: noteList.notes.length + " of " + noteList.found.toLocaleString() })));
    if (!shown.length && !noteList.message) body.appendChild(el("div", { cls: "empty" }, el("div", { cls: "empty-inner" },
      el("p", { text: searching || noteFolder !== null ? "No note matches." : "No notes yet. Text files ending in .md that you put in the personal or work folder of your AIKB show up here." }))));
    if (noteList.guides && !noteQuery && noteFolder === null && noteList.next == null) {
      const count = noteList.guides === 1 ? "1 guide or instruction file" : noteList.guides + " guides and instruction files";
      const others = el("details", { cls: "card-details note-guides", open: Boolean(noteGuides) }, el("summary", { text: count }),
        el("p", { cls: "muted", text: "Files for assistants, README files, and the folders docs and example." }), ...(noteGuides || []).map((n) => noteRow(n)));
      others.addEventListener("toggle", async () => {
        if (!others.open || noteGuides) return;
        const navigation = navigationVersion;
        let all = [], next = null;
        do {
          const res = await recordApi().note_list("", null, true, next, sorts.note.value).catch(() => null);
          if (navigation !== navigationVersion || !others.isConnected) return;
          if (!res || res.status !== "ok") break;
          all = all.concat(res.notes);
          next = res.next;
        } while (next != null);
        noteGuides = all;
        if (others.isConnected) others.append(...all.map((n) => noteRow(n)));
      });
      body.appendChild(others);
    }
    return [top, body];
  }

  function drawOpenNote() {
    const n = openNote;
    const row = noteList.notes.find(row => row.path === n.path) || n;
    const eligible = !n.message && row && ["todo", "changed"].includes(row.conversion) && !row.queued;
    const top = el("div", { cls: "top" },
      el("button", { cls: "ic", type: "button", "data-focus": "back", on: closeNote }, iconSvg("back"), "All notes", el("kbd", { cls: "hide", text: "Esc" })),
      el("div", { cls: "sp" }), wideToggleBtn(),
      eligible ? actionBtn("Turn into memories", "", () => turnNotes([n.path])) : null,
      actionBtn(showFileLabel(), "", () => showNoteFile(n.path), "", { "data-focus": "show-file" }));
    const read = el("div", { cls: "read note-read" },
      el("p", { cls: "muted", text: n.path + (n.changed ? " · " + n.changed : "") }),
      n.message ? el("div", { cls: "warn", text: n.message }) : null,
      n.hidden ? el("div", { cls: "warn", text: "Assistants do not see all of this note. AIKB keeps parts from them that look like a password or like an order to an assistant." }) : null);
    // Plain text with its headings made bigger. Nothing in a note is ever run or loaded.
    let block = [], code = false;
    const flush = () => { const text = block.join("\n").replace(/^\n+|\s+$/g, ""); if (text) read.appendChild(el("div", { cls: "note-text", text })); block = []; };
    for (const line of n.text.split(/\r?\n/)) {
      if (/^\s*(```|~~~)/.test(line)) code = !code;
      const head = code ? null : /^(#{1,6})\s+(.+?)\s*#*$/.exec(line);
      if (!head) { block.push(line); continue; }
      flush();
      read.appendChild(el(head[1].length === 1 ? "h2" : "h3", { text: head[2] }));
    }
    flush();
    return [top, el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "note" }, read)];
  }

  function closeNote() {
    noteAsk++;  // the next note, if it was still being read, stays closed
    openNote = null;
    draw(noteReview?.groups ? "note-review-all" : "list-row");
    if (noteList.asked !== notesKey()) loadNotes(false);
  }

  // --------------------------------------------------------------------------
  // First steps of a new AIKB: each one is ticked by what is really there
  // --------------------------------------------------------------------------

  const FIRST_QUESTION = "Search AIKB: what do you know about me?";
  let restartWaiting = [];
  let restartRead = 0;

  // Newer versions. AIKB looks by itself only after the person chose how often.
  const UPDATE_CHOICES = [["daily", "Every day"], ["weekly", "Every week"], ["monthly", "Every month"], ["off", "Only when I ask"]];
  let newerVersion = "", updateAsk = 0, canInstall = false;
  let updateAnswer = "", updateLooking = false;
  let updateJob = {}, updateVersion = "", updateStarting = false, updateCancelling = false, updateRestarting = false;
  let updateStateAsked = false, updateCancelTurn = 0, updateInUse = [], updateTimer = 0;

  function updateWording() {
    for (const words of document.querySelectorAll("[data-update-wording]")) {
      words.textContent = canInstall ? "Nothing is installed until you click Update now." : words.dataset.updateWording;
    }
  }

  function updateWordingNode(tag, cls, fallback) {
    return el(tag, { cls, "data-update-wording": fallback,
      text: canInstall ? "Nothing is installed until you click Update now." : fallback });
  }

  function setNewer(version) {
    if (version === newerVersion) return;
    newerVersion = version;
    drawMenuInPlace();
  }

  function drawMenuInPlace() {
    const held = menuEl.contains(document.activeElement) ? (document.activeElement.dataset.menuView || document.activeElement.title) : null;
    drawMenu();
    if (held === null) return;
    const buttons = [...menuEl.querySelectorAll("button")];
    (buttons.find((b) => (b.dataset.menuView || b.title) === held) || buttons[buttons.length - 1]).focus();
  }

  async function lookForUpdate() {
    if (updateLooking) return;
    const mine = ++updateAsk;
    const res = await recordApi().updates_due().catch(() => null);
    if (mine !== updateAsk || !res) return;  // a later choice or click counts, not this answer
    if (typeof res.can_install === "boolean") {
      canInstall = res.can_install;
      updateWording();
    }
    if (res.status !== "off") {
      updateAnswer = "";
      setNewer(res.status === "new" ? res.version : "");
    }
    showUpdate();
  }

  const updateRunning = () => updateJob.step === "download" || updateJob.step === "check";
  const updateRetry = () => updateJob.step === "error" || updateJob.step === "cancelled";
  const offeredUpdate = () => newerVersion || (updateRetry() ? updateVersion : "");
  const hasMessageText = draft => draft && Boolean(draft.subject.trim() || draft.body.trim() || draft.other.trim());

  function unsavedUpdateChanges() {
    return drafts.size || toldDrafts.size || noteEdits.size || accessDrafts.size ||
      hasMessageText(msgDraft) || windowTrail.some(place => hasMessageText(place.draftMessage));
  }

  function updateInterrupted() {
    return busy || syncing || undoWaits || folderRestart ||
      document.querySelector("dialog[open], #connect-card[aria-busy=true], .row-menu");
  }

  async function restartUpdate(automatic) {
    if (updateRestarting || updateJob.step !== "ready") return;
    if (updateInterrupted()) {
      if (!automatic) showToast("AIKB is still working on something. Try again in a moment.", "err");
      return;
    }
    const unsaved = unsavedUpdateChanges();
    if (unsaved && (automatic || !await recordConfirm("Restart AIKB?",
      "Your unsaved text and changes will be lost.", "Restart AIKB"))) return;
    if (updateRestarting || updateInterrupted()) return;
    const focused = document.activeElement;
    clearTimeout(updateTimer);
    updateInUse = [];
    updateRestarting = true;
    mainEl.inert = menuEl.inert = true;
    showUpdate();
    const res = await recordApi().updates_install_restart().catch(() => null);
    if (res?.status === "ok") return;
    updateRestarting = false;
    mainEl.inert = menuEl.inert = false;
    updateJob.message = res?.message || "AIKB could not restart. Try again.";
    showUpdate();
    focused?.focus({ preventScroll: true });
    if (!$("updates-answer")) showToast(updateJob.message, "err");
  }

  async function pollUpdate() {
    if (updateCancelling) {
      setTimeout(pollUpdate, 500);
      return;
    }
    const cancelTurn = updateCancelTurn;
    const res = await recordApi().updates_install_state().catch(() => null);
    if (!res || res.status === "error" || updateCancelling || cancelTurn !== updateCancelTurn) {
      setTimeout(pollUpdate, 500);
      return;
    }
    const previousStep = updateJob.step;
    updateJob = res.step ? res : { step: "error", message: "AIKB could not find the update. Try again." };
    if (updateJob.step === "ready") updateJob.message = "";
    updateInUse = res.in_use || [];
    showUpdate();
    if (!$("updates-answer") && previousStep !== updateJob.step) {
      if (updateInUse.length) showToast(updateWords(), "ok");
      else announceToReader(updateWords());
    }
    if (updateRunning()) setTimeout(pollUpdate, 500);
    else if (updateInUse.length) {
      clearTimeout(updateTimer);
      updateTimer = setTimeout(pollUpdate, 3000);
    }
    else if (updateJob.step === "ready") restartUpdate(true);
  }

  // The button says "Update now anyway" while assistants are at work. Otherwise they may have started since the last look.
  function restartClicked() {
    if (updateInUse.length) return restartUpdate(false);
    return recordApi().updates_install_state().catch(() => null).then(res => {
      if (updateJob.step !== "ready") return;
      if (!res?.in_use?.length) return restartUpdate(false);
      updateInUse = res.in_use;
      updateJob.message = "";
      showUpdate();
      clearTimeout(updateTimer);
      updateTimer = setTimeout(pollUpdate, 3000);
    });
  }

  async function installUpdate() {
    const version = offeredUpdate();
    if (!canInstall || !version || updateLooking || updateStarting || updateRunning() || updateJob.step === "ready") return;
    updateStarting = true;
    updateVersion = version;
    updateJob = {};
    showUpdate();
    const res = await recordApi().updates_install().catch(() => null);
    updateStarting = false;
    updateJob = res?.status === "ok" ? { step: "download" } :
      { step: "error", message: res?.message || "AIKB could not start the update. Try again." };
    showUpdate();
    if (updateRunning()) pollUpdate();
  }

  async function cancelUpdate() {
    const ready = updateJob.step === "ready";
    if (updateCancelling || updateRestarting || !ready && !updateRunning()) return;
    clearTimeout(updateTimer);
    updateInUse = [];
    updateCancelling = true;
    updateCancelTurn++;
    showUpdate();
    const res = await recordApi().updates_install_cancel().catch(() => null);
    updateCancelling = false;
    if (ready && res?.status === "ok") updateJob = { step: "cancelled", message: "The update was cancelled." };
    showUpdate();
    if (res?.status !== "ok") showToast(res?.message || "AIKB could not cancel the update.", "err");
  }

  async function loadUpdateResult() {
    if (updateStateAsked) return;
    updateStateAsked = true;
    const res = await recordApi().updates_install_state().catch(() => null);
    const version = STATE?.version;
    if (res?.result === "updated") showToast("AIKB was updated to " + version +
      ". Restart Claude, Codex and your other assistants so they use it too.", "ok");
    if (res?.result === "failed") showToast("AIKB could not install the update. You still have " + version + ".", "err");
  }

  function updateWords() {
    switch (updateJob.step) {
      case "download": return "Downloading AIKB " + updateVersion;
      case "check": return "Checking the download";
      case "ready": return updateJob.message || (updateInUse.length ? new Intl.ListFormat("en").format(updateInUse) +
        (updateInUse.length > 1 ? " are using AIKB right now. AIKB updates when they are finished."
          : " is using AIKB right now. AIKB updates when it is finished.") : /Win/.test(navigator.platform)
        ? "AIKB will close and reopen. The update can take about a minute."
        : "The update is ready. AIKB closes and opens again.");
      case "error":
      case "cancelled": return updateJob.message;
    }
    if (updateStarting) return "Starting the download…";
    if (updateLooking) return "Asking GitHub…";
    return updateAnswer || (newerVersion ? "AIKB " + newerVersion + " is out." : "");
  }

  function showUpdate(card = $("updates-controls")) {
    if (!card) return;
    const part = id => card.querySelector("#updates-" + id);
    const step = updateJob.step;
    const running = updateRunning(), downloading = step === "download";
    const ready = step === "ready", retry = updateRetry();
    const offer = Boolean(offeredUpdate()) && !updateLooking && !updateStarting && !running && !ready;
    const words = updateWords();
    const answer = part("answer");
    answer.classList.toggle("sr-only", downloading);
    if (answer.textContent !== words) answer.textContent = words;
    part("look").disabled = updateLooking || updateStarting || running || ready;
    part("install").hidden = !offer || !canInstall;
    const open = part("open");
    open.hidden = !offer;
    open.classList.toggle("go", !canInstall);
    open.textContent = canInstall && !retry ? "What's new" : "Open the download page";
    part("cancel").hidden = !running && !ready;
    part("cancel").disabled = updateCancelling || updateRestarting;
    part("restart").hidden = !ready;
    part("restart").disabled = updateRestarting;
    part("restart").textContent = updateInUse.length ? "Update now anyway" : "Restart AIKB";
    const progress = part("progress");
    progress.hidden = !running;
    const label = part("progress-label");
    label.hidden = !downloading;
    const mb = bytes => Math.round((bytes || 0) / 1_000_000);
    if (downloading) label.textContent = words + ": " + mb(updateJob.done) +
      (updateJob.total > 0 ? " of " + mb(updateJob.total) : "") + " MB";
    if (downloading && updateJob.total > 0) {
      progress.max = updateJob.total;
      progress.value = updateJob.done;
    } else progress.removeAttribute("value");
  }

  function drawUpdate() {
    const button = (id, text, on, primary) => el("button", {
      cls: primary ? "btn go" : "btn", type: "button", id: "updates-" + id, on,
    }, text);
    const card = el("div", { id: "updates-controls" },
      el("div", { cls: "btn-row" },
        button("look", "Check for a newer version", async () => {
          updateAsk++;
          updateJob = {};
          updateLooking = true;
          showUpdate();
          const res = await recordApi().updates_look().catch(() => ({ message: "AIKB could not check. Try again." }));
          if (typeof res.can_install === "boolean") {
            canInstall = res.can_install;
            updateWording();
          }
          if (res.status === "new" || res.status === "current") setNewer(res.version || "");
          updateAnswer = res.message;
          updateLooking = false;
          showUpdate();
          if (view === "help") $("updates-look")?.focus();
        }),
        button("install", "Update now", installUpdate, true),
        button("open", "Open the download page", async () => {
          const res = await recordApi().updates_open();
          if (res.status !== "ok") {
            if (updateJob.step) showToast(res.message, "err");
            else {
              updateAnswer = res.message;
              showUpdate();
            }
          }
        }),
        button("cancel", "Cancel", cancelUpdate),
        button("restart", "Restart AIKB", restartClicked, true)),
      el("p", { cls: "muted", id: "updates-answer", role: "status", "aria-live": "polite" }),
      el("label", { cls: "muted", id: "updates-progress-label", for: "updates-progress" }),
      " ", el("progress", { id: "updates-progress", "aria-labelledby": "updates-answer" }));
    showUpdate(card);
    return card;
  }

  // Memory files that were changed outside AIKB
  let outside = { files: [], more: 0 };

  let filesAsk = 0;

  async function lookAtFiles() {
    const mine = ++filesAsk;
    const res = await recordApi().files_changed().catch(() => null);
    if (mine !== filesAsk || !res || res.status !== "ok" || JSON.stringify([res.files, res.more]) === JSON.stringify([outside.files, outside.more])) return;
    outside = res;
    if (view === "mem" && !editing && !adding && !busy) drawInPlace();
  }

  // Draw again without moving the keyboard focus. Someone who is typing or choosing sees it with the next change instead.
  // The buttons of the card never get the focus this way: it may be about another change now, and Enter would accept it.
  function drawAroundCursor() {
    const at = document.activeElement;
    const typed = mainEl.contains(at) && at.id && /^(INPUT|TEXTAREA)$/.test(at.tagName) ? [at.id, at.value, at.selectionStart, at.selectionEnd] : null;
    const ticked = at.classList.contains("memory-check") ? at.closest(".row")?.dataset.memory : null;
    draw();
    if (ticked) [...mainEl.querySelectorAll(".row")].find(row => row.dataset.memory === ticked)?.querySelector(".memory-check")?.focus({ preventScroll: true });
    const box = typed && $(typed[0]);
    if (!box || box.value !== typed[1]) return;
    box.focus({ preventScroll: true });
    if (typed[2] !== null) box.setSelectionRange(typed[2], typed[3]);
  }

  function drawInPlace() {
    const at = document.activeElement;
    drawMenuInPlace();
    if (!mainEl.contains(at)) return draw(undefined, true);
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(at.tagName)) return;
    const name = (b) => b.dataset.focus || b.id || b.textContent;
    const like = () => at.classList.contains("row") ? [...mainEl.querySelectorAll(".row")]
      : [...mainEl.querySelectorAll("button, a, summary")].filter((b) => !b.closest(".outside") && name(b) === name(at));
    const place = like().indexOf(at);
    draw(undefined, true);
    const node = like()[place];
    if (node) {
      if (waiting.has(node)) waitingFocus = node;
      node.focus({ preventScroll: true });
    } else restoreFocus(openMemory ? "edit" : "list-row");
  }

  async function settleFile(row, keep) {
    if (busy) return;
    startAction();
    filesAsk++;  // an answer from before this click no longer counts
    try {
      if (keep && !await mayKeep(row.after, row.after_topic)) return;
      const api = recordApi();
      const res = await (keep ? api.file_keep(row.file, row.seen, true) : api.file_put_back(row.file, row.seen));
      showToast(res.message, res.status === "ok" ? "ok" : "err");
      filesAsk++;
      outside = await api.files_changed();
      if (outside.status !== "ok") outside = { files: [], more: 0 };
    } catch (_) {
      showToast("AIKB could not do that. Try again.", "err");
    } finally {
      release();
    }
    await refreshOverview(true, openMemory ? "edit" : "list-row");
  }

  function outsideCard(files, more) {
    if (!files.length) return null;
    const showFile = (row) => row.memory ? el("button", { cls: "btn sm", type: "button", on: () => showMemoryFile(row.memory, row.file) }, showFileLabel()) : null;
    return el("section", { cls: "steps outside", id: "outside-card", "aria-label": "Changed outside AIKB" },
      el("div", { cls: "steps-head" }, el("h2", { text: "Changed outside AIKB" })),
      ...files.map((row) => el("div", { cls: "outside-row" },
        ...(row.kind === "text" ? [
          el("p", { cls: "muted", text: "Saved text" }), el("p", { text: row.before }),
          row.before_topic ? el("p", { cls: "muted", text: row.before_topic }) : null,
          el("p", { cls: "muted", text: "Now in the file" }), el("p", { text: row.after }),
          row.after_topic ? el("p", { cls: "muted", text: row.after_topic }) : null,
          el("div", { cls: "btn-row" },
            el("button", { cls: "btn go sm", type: "button", on: () => settleFile(row, true) }, "Keep the change"),
            el("button", { cls: "btn sm", type: "button", on: () => settleFile(row, false) }, "Put the saved text back"))
        ] : [
          row.before ? el("p", { text: row.before }) : null,
          el("p", { cls: "muted", text: row.kind === "older"
            ? "This file holds an earlier version of the memory, so a change in it has no effect."
            : row.kind === "disputed" ? "Versions of this memory disagree. Settle that first: open the memory and choose or edit a version."
            : row.kind === "withheld" ? "AIKB is not using this memory now, for example because you rejected it. So it cannot take over a change in its file."
            : "AIKB cannot use this change. Only the words of the memory can be changed in the file, and quotes in it need a \\ before them. You can also edit the memory here." }),
          el("div", { cls: "btn-row" },
            el("button", { cls: "btn sm", type: "button", on: () => settleFile(row, false) }, "Put the saved text back"),
            row.kind === "unclear" ? showFile(row) : null)
        ]))),
      more ? el("p", { cls: "muted", text: "And " + more + " more." }) : null);
  }

  function showFileLabel() {
    const p = navigator.platform || "";
    return /^Mac/.test(p) ? "Show in Finder" : /^Win/.test(p) ? "Show in Explorer" : "Show in folder";
  }

  async function showMemoryFile(memory, file = null) {
    const res = await recordApi().memory_show_file(memory, file).catch(() => ({ status: "error", message: "AIKB could not show the file." }));
    showToast(res.message, res.status === "ok" ? "ok" : "err");
  }

  // The search model, when it was asked for during setup, arrives while AIKB is already in use.
  async function watchModel(first) {
    const before = modelStatus.status;
    try { modelStatus = first || await recordApi().search_model_status(); }
    catch (_) { modelStatus = { status: "unavailable", message: "Local model status is unavailable." }; }
    if (modelStatus.status === "downloading") setTimeout(watchModel, 3000);
    if (modelStatus.status === before && !first) return;
    if (before === "downloading" && modelStatus.status === "installed") {
      showToast("Your assistants now also find memories when they ask in other words.", "ok");
      const note = view === "mem" && document.getElementById("search-note");
      if (note) { note.textContent = "Better search is ready."; return; }  // taking the line away would move the page under the person's mouse
    }
    if (view === "set" || (view === "mem" && !openMemory && !adding)) drawInPlace();
  }

  function searchNote() {
    if (modelStatus.status === "downloading") return el("p", { cls: "muted search-note", id: "search-note", role: "status", text: "Better search is on its way. You can keep working." });
    if (!modelStatus.asked) return null;
    const choose = async (choice) => watchModel(await recordApi().search_model_choice(choice));
    return el("section", { cls: "steps", id: "search-note", "aria-label": "Better search" },
      el("div", { cls: "steps-head" }, el("h2", { text: "Better search did not finish downloading" })),
      el("p", { cls: "muted", text: "AIKB works without it, but finds only the words you type. Check your connection and free space." }),
      el("div", { cls: "btn-row" },
        el("button", { cls: "btn go sm", type: "button", on: () => choose("again") }, "Try again"),
        el("button", { cls: "btn sm", type: "button", on: () => choose("later") }, "Not now")));
  }

  function updateSelect(id, value) {
    const sel = el("select", { id, cls: "field-select", "aria-label": "How often AIKB looks for a new version" });
    if (value === "ask") sel.add(new Option("Not chosen yet", "ask", false, true));
    for (const [val, label] of UPDATE_CHOICES) sel.add(new Option(label, val, false, val === value));
    return sel;
  }

  function updateQuestion() {
    if (((records.settings || {}).update_check || "ask") !== "ask") return null;
    const sel = updateSelect("update-often", "daily");
    return el("section", { cls: "steps", id: "update-question", "aria-label": "New versions" },
      el("div", { cls: "steps-head" }, el("h2", { text: "Look for new versions?" })),
      el("p", { cls: "muted" }, "AIKB asks GitHub and tells you when one is out. GitHub sees your internet address, and nothing about your files. ",
        updateWordingNode("span", "", "AIKB never installs anything by itself.")),
      el("div", { cls: "btn-row" }, sel, el("button", { cls: "btn go", type: "button", id: "update-save", on: async () => {
        const res = await recordApi().set_app_setting("update_check", sel.value);
        if (res.status !== "ok") return showToast(res.message, "err");
        showToast("Saved. You can change this in Settings.", "ok");
        await refreshOverview(false, "add-btn");
        lookForUpdate();
      } }, "Save")));
  }

  function firstSteps() {
    const open = records.first_steps;
    if (!open) return null;
    const grants = ((STATE && STATE.workspace) || {}).grants || {};
    const used = records.last_used || {};
    if (!harnesses) recordApi().harness_list(harnessPlace || null).then((res) => {
      if (harnesses) return;
      harnesses = res.harnesses || [];
      if (view === "mem" && !openMemory && !adding) draw();
    }).catch(() => {});
    const connected = [...new Set([...(harnesses || []).filter(h => h.state === "connected").map(h => h.id), ...Object.keys(used)])];
    const readers = Object.keys(grants).filter(id => ["read-only", "read-write"].includes(grants[id].mode) && !grants[id].paused && (grants[id].domains || []).length);
    const ready = connected.filter(id => readers.includes(id));
    const found = Object.keys(used).find(id => used[id].found);
    const empty = !found && Object.keys(used)[0];
    const app = assistantName(ready[0] || connected[0] || "") || "your assistant";
    const go = (text, on, main) => el("button", { cls: "btn sm" + (main ? " go" : ""), type: "button", on }, text);
    const remote = (records.git_remote || {}).has_remote;
    const steps = [
      { done: (records.active_count || 0) > 0, title: "Save something your assistants should know",
        help: "One thing is enough, such as how you like answers written.",
        buttons: () => [go("Add a memory", () => { startAdding(); addScopeValue = "personal"; draw(); }, true)] },
      { done: connected.length > 0, title: "Connect an app",
        help: "AIKB finds the apps on this computer that your assistants run in, such as Claude Code or Codex.",
        buttons: () => [go("Choose an app", () => goView("bot", ""), true)] },
      { done: Boolean(ready.length || found), title: "Choose what it may read",
        help: "Connecting gives no access. You decide what " + app + " can see.",
        buttons: () => [go("Choose access", () => goView("bot", "", true), true)] },
      { done: Boolean(found), title: "Ask it something",
        help: empty ? assistantName(empty) + " searched AIKB but found nothing. Check that it may read the place where you saved your memory."
          : "Close and reopen " + app + ", start a new chat and paste this. The step is checked off when it finds your memory.",
        extra: () => el("pre", { cls: "code-out", text: FIRST_QUESTION }),
        buttons: () => [copyButton(FIRST_QUESTION, "Copy the question"), empty ? go("Choose access", () => goView("bot", "", true)) : null] },
      { done: Boolean(remote || open.local), title: remote ? "Connected to your repository" : "Keep a second copy",
        help: "A private repository keeps your memories safe if this computer breaks, and brings them to your other computers.",
        buttons: () => [go("Connect a repository", () => { connectOpen = true; goView("sync", ""); }, true),
          go("Keep it on this computer for now", async () => { await recordApi().first_steps("local"); await refreshOverview(false); })] },
    ];
    const left = steps.filter(s => !s.done), next = left[0];
    const close = async () => { await recordApi().first_steps("close"); await refreshOverview(false, "list-row"); };
    return el("section", { cls: "steps", id: "first-steps", "aria-label": "Getting started",
      "data-wait-search": next?.title === "Ask it something" ? "yes" : null },
      el("div", { cls: "steps-head" },
        el("h2", { text: left.length ? "Getting started" : "You are set up" }),
        el("span", { cls: "muted", text: (steps.length - left.length) + " of " + steps.length }),
        el("span", { cls: "sp" }),
        el("button", { cls: "btn sm", type: "button", on: close }, left.length ? "Hide this" : "Done")),
      found ? el("p", { cls: "steps-won", role: "status", text: assistantName(found) + " found your memory. Every app you connect can use the same ones." }) : null,
      el("ol", {}, ...steps.map((s) => el("li", { cls: s.done ? "done" : s === next ? "now" : "", "aria-current": s === next ? "step" : null },
        el("div", { cls: "step-title" }, el("span", { cls: "step-mark", "aria-hidden": "true", text: s.done ? "✓" : "" }), s.title,
          s.done ? el("span", { cls: "sr-only", text: " (done)" }) : null),
        s === next ? el("p", { cls: "muted", text: s.help }) : null,
        s === next && s.extra ? s.extra() : null,
        s === next ? el("div", { cls: "btn-row" }, ...s.buttons()) : null)))
    );
  }

  // --------------------------------------------------------------------------
  // View: Assistants
  // --------------------------------------------------------------------------

  function restartBox(harness) {
    const box = el("div", { "data-restart": harness || "", "aria-live": "polite" });
    showRestart(box);
    return box;
  }

  function showRestart(box) {
    const id = box.dataset.restart;
    const rows = restartWaiting.filter(row => !id || row.id === id && (row.place || "") === harnessPlace);
    const key = JSON.stringify(rows);
    if (key === box.dataset.waiting) return;
    box.dataset.waiting = key;
    const focused = box.contains(document.activeElement);
    if (!rows.length) {
      fill(box);
      if (focused) (id ? box.closest("[data-harness]")?.querySelector("button") : $("q"))?.focus();
      return;
    }
    const names = [...new Set(rows.map(row => row.name))].sort();
    const title = "Restart " + new Intl.ListFormat("en").format(names) + " to finish";
    fill(box, el("div", { cls: "banner" },
      el("strong", { text: title }),
      el("p", { text: "It loads AIKB when it starts. Quit it completely and open it again; closing the window is not always enough. In a terminal, end the session and start a new one." }),
      el("button", { cls: "btn sm", type: "button", "aria-label": "I restarted it. " + title, on: async () => {
        const mine = ++restartRead;
        const res = await recordApi().restart_dismiss(rows).catch(() => null);
        if (res?.status !== "ok") return showToast(res?.message || "AIKB could not save that. Try again.", "err");
        if (mine === restartRead) updateRestart(res);
        else loadRestart();
      } }, "I restarted it")));
    if (focused) box.querySelector("button").focus();
  }

  function updateRestart(res) {
    restartWaiting = res.waiting;
    document.querySelectorAll("[data-restart]").forEach(showRestart);
  }

  async function loadRestart() {
    const mine = ++restartRead;
    const res = await recordApi().restart_hints().catch(() => null);
    if (mine === restartRead && res?.status === "ok") updateRestart(res);
  }

  async function watchAssistants() {
    try {
      const hint = document.querySelector("[data-restart]") ? loadRestart() : null;
      if (document.querySelector('[data-wait-search="yes"]')) {
        const res = await recordApi().assistants_used().catch(() => null);
        if (res && JSON.stringify(res.used) !== JSON.stringify(records.last_used)) {
          records.last_used = res.used;
          if (view === "mem" && !openMemory && !adding && !busy) draw();
        }
      }
      await hint;
    } finally {
      setTimeout(watchAssistants, 3000);
    }
  }

  let harnessTrouble = "";
  function connectedApps() {
    return (harnesses || []).filter(h => h.state === "connected").map(h => h.id).sort();
  }

  async function loadHarnesses() {
    const place = harnessPlace;
    if (!harnessPlaces) harnessPlaces = ((await recordApi().harness_places()) || {}).places || [];
    const asked = guides === null;
    const [res, old] = await Promise.all([recordApi().harness_list(place || null), recordApi().guides_look(place || null)]);
    if (place !== harnessPlace) return;  // another one was chosen while this one started
    harnesses = res.harnesses || [];
    guides = old.files || [];
    if (asked) guidesFirst = guides.some(f => f.changes.length);
    harnessTrouble = res.status === "ok" ? "" : res.message;
    if (view !== "bot" || told) return;
    redrawHarnesses(true);
  }

  function assistantFocus() {
    const active = document.activeElement;
    if (!active?.closest("#harnesses, #who-sees, #old-guides, #assistant-test")) return () => {};
    const owner = active.closest("[id], [data-assistant], [data-harness], [data-guide]");
    const key = ["id", "data-assistant", "data-harness", "data-guide"].find(key => owner.hasAttribute(key));
    const selector = "[" + key + '="' + CSS.escape(owner.getAttribute(key)) + '"]';
    const label = node => node.getAttribute("aria-label") || (node.matches("input") ? node.closest("label")?.textContent : node.textContent);
    const name = label(active);
    const input = active.matches('input[type="text"]');
    return () => {
      if (active.isConnected) return;
      const parent = document.querySelector(selector);
      if (!parent) return;
      const candidates = [...parent.querySelectorAll(active.localName)];
      const next = owner === active ? parent : candidates.find(node => label(node) === name)
        || (active.matches("summary") ? candidates[0] : null);
      if (!next || next.closest("[hidden]")) return;
      for (let detail = next.parentElement.closest("details"); detail; detail = detail.parentElement.closest("details")) {
        if (detail.firstElementChild !== next) detail.open = true;
      }
      if (input) {
        next.value = active.value;
        next.setSelectionRange(active.selectionStart, active.selectionEnd, active.selectionDirection);
      }
      next.focus({ preventScroll: true });
    };
  }

  function redrawHarnesses(reloadGuides = false) {
    const restore = assistantFocus();
    const card = $("harnesses");
    const otherName = $("harness-other")?.value;
    const moreOpen = $("harness-more")?.open;
    const connected = connectedApps().join(" ");
    const other = $("who-sees");
    const editing = harnessOffersAccess(harnessOpen) ? harnessOpen.id : "";
    const moveAccess = other.dataset.connected !== connected || other.dataset.editing !== editing;
    if (moveAccess) other.replaceChildren();
    card.replaceWith(drawHarnesses());
    if (moveAccess) {
      other.replaceWith(drawOtherAssistants());
      updateTestAssistants($("test-assistant"), $("assistant-test"));
    }
    if ($("harness-other") && otherName !== undefined) $("harness-other").value = otherName;
    if (moreOpen && $("harness-more")) $("harness-more").open = true;
    if (reloadGuides) {
      $("old-guides").remove();
      $("harnesses")[guidesFirst ? "before" : "after"](drawGuides());
    }
    restore();
  }

  // Instructions of AIKB 1.x that do not work any more ----------------------

  async function loadGuides() {
    const place = harnessPlace;
    const res = await recordApi().guides_look(place || null);
    if (place !== harnessPlace) return;
    guides = res.files || [];
    if (view === "bot" && $("old-guides")) $("old-guides").replaceWith(drawGuides());
  }

  function plural(count, one, many) { return count + " " + (count === 1 ? one : many); }

  function drawGuides() {
    const files = guides || [], own = files.filter(f => f.id.startsWith("aikb:"));
    const rows = files.filter(f => !own.includes(f)).map(f => ({ id: f.id, name: f.name, where: f.file, files: [f] }));
    if (own.length) rows.push({ id: "aikb", name: "Your AIKB", where: "Files in it that your assistants read at the start", files: own });
    const count = (list) => list.reduce((n, c) => n + c.text.split("\n").filter(l => l.trim()).length, 0);
    const sure = files.filter(f => !f.elsewhere && f.changes.some(c => !c.mixed)), changed = files.filter(f => f.changed);
    const unsure = count(files.flatMap(f => f.changes.filter(c => c.mixed || f.elsewhere)));
    const button = (text, on, cls, extra) => el("button", { cls: "btn " + (cls || ""), type: "button", on, ...extra }, text);
    const review = button(guidesDetails ? "Hide the details" : "Review the details", () => {
      guidesDetails = !guidesDetails;
      $("old-guides").replaceWith(drawGuides());
      $("guides-review").focus();
    }, "", { id: "guides-review", "aria-expanded": String(guidesDetails) });
    const card = el("div", { cls: "card", id: "old-guides", hidden: !rows.length },
      el("h2", { text: sure.length ? "Update your assistants' instructions" : "Your assistants' instructions are up to date" }),
      el("p", { cls: "muted", text: sure.length
        ? "AIKB 1.x gave your assistants instructions, and some of them stopped working with the upgrade. AIKB can remove just those lines for you. Everything else stays, and you can put them back."
        : changed.length ? "AIKB removed the instructions that stopped working with the upgrade. You can put them back."
          : "Nothing in them stopped working with the upgrade." }),
      unsure ? el("p", { cls: "muted", text: (unsure === 1 ? "1 line" : unsure + " lines") + " may hold something of your own or belong to another AIKB, so AIKB leaves " + (unsure === 1 ? "it" : "them") + " alone. You can look at " + (unsure === 1 ? "it" : "them") + " in the details." }) : null,
      el("div", { cls: "btn-row" },
        sure.length ? button("Use the suggested changes", () => guidesDo((f, place) => recordApi().guides_change(f.id, f.token, place, f.changes.filter(c => c.mixed).flatMap(c => c.rows)),
          sure, n => "Updated the instructions in " + plural(n, "file", "files") + ". Restart your assistants so they read them again."), "go", { id: "guides-apply" }) : null,
        changed.length ? button("Put the lines back", () => guidesDo((f, place) => recordApi().guides_put_back(f.id, place), changed, n => "Put the lines back in " + plural(n, "file", "files") + "."), "", { id: "guides-undo" }) : null,
        review));
    if (guidesDetails) for (const row of rows) card.appendChild(guideRow(row));
    return card;
  }

  async function guidesDo(call, files, done) {
    if (busy) return;
    startAction();
    const place = harnessPlace || null;
    let count = 0, res = null;
    try {
      for (const f of files) {
        res = await call(f, place);
        if (res.status !== "ok") break;
        count += 1;
      }
      if (res && res.status !== "ok") showToast((count ? done(count) + " Then AIKB stopped. " : "") + res.message, "err");
      else showToast(files.length === 1 ? res.message : done(count), "ok");
      guideOpen = "";
      await loadGuides();
      loadRestart();  // not awaited: a click must not wait for it
      const next = document.querySelector("#old-guides button");
      if (next) next.focus();
    } finally {
      release();
    }
  }

  function guideRow(row) {
    const left = row.files.filter(f => f.changes.length), changed = row.files.filter(f => f.changed);
    const lines = left.reduce((sum, f) => sum + f.changes.reduce((n, c) => n + c.text.split("\n").filter(l => l.trim()).length, 0), 0);
    const open = guideOpen === row.id;
    const show = id => {
      guideOpen = id;
      $("old-guides").replaceWith(drawGuides());
      const next = document.querySelector('[data-guide="' + row.id + '"] button');
      if (next) next.focus();
    };
    const button = (text, on, cls) => el("button", { cls: "btn sm " + (cls || ""), type: "button", "aria-label": text + ": " + row.name, on }, text);
    const back = () => guidesDo((f, place) => recordApi().guides_put_back(f.id, place), changed, n => "Put the lines back in " + plural(n, "file", "files") + ".");
    return el("div", { cls: "item-box", "data-guide": row.id },
      el("div", { cls: "item-head" },
        el("strong", { text: row.name }),
        el("span", { cls: "pill " + (left.length ? "warn" : "ok"), text: left.length ? plural(lines, "old line", "old lines") : "Up to date" }),
        el("span", { cls: "sp" }),
        changed.length && !open ? button("Put back", back) : null,
        !open ? button(left.length ? "Look at them" : "What changed", () => show(row.id)) : null),
      el("p", { cls: "muted under-field", text: row.where }),
      open ? guidePanel(row, left, changed, () => show("")) : null);
  }

  function guidePanel(row, files, changed, close) {
    const picks = []; // [file, the change, its box]
    const go = el("button", { cls: "btn sm go", type: "button", on: () => {
      const stay = f => picks.filter(p => p[0] === f && !p[2].checked).flatMap(p => p[1].rows);
      guidesDo((f, place) => recordApi().guides_change(f.id, f.token, place, stay(f)), files.filter(f => picks.some(p => p[0] === f && p[2].checked)),
        n => "Took the old lines out of " + plural(n, "file", "files") + ". Sync lists them, so your other computers get them too.");
    } }, "Take these lines out");
    const count = () => { go.disabled = !picks.some(p => p[2].checked); };
    const pick = (f, c) => {
      const box = el("input", { type: "checkbox", "aria-label": "Take out from line " + c.line });
      box.checked = !c.mixed && !f.elsewhere;
      box.addEventListener("change", count);
      picks.push([f, c, box]);
      return el("label", { cls: "guide-pick" }, box, el("pre", { cls: "code-out gone", text: c.text }));
    };
    const elsewhere = files.map(f => f.elsewhere).find(Boolean);
    const others = files.filter(f => f.others.length);
    const app = (harnesses || []).find(h => h.id + "-instructions" === row.id && h.state !== "connected");
    const from = f => files.length > 1 || row.id === "aikb" ? el("h3", { cls: "mono", text: f.name }) : null;
    const panel = el("div", { cls: "harness-panel" },
      elsewhere ? el("div", { cls: "banner warn", text: "These instructions are for the AIKB in " + elsewhere + ", which still runs on 1.x. Only change them if you no longer use that one." }) : null,
      app ? el("p", { text: app.name + " is not connected to this AIKB yet. Connect it below too, or it has nothing in place of these lines." }) : null,
      ...files.flatMap(f => [from(f), ...f.changes.map((c, i) => el("div", { cls: "guide-change" },
        i && f.changes[i - 1].why === c.why ? null : el("p", { cls: "muted", text: c.why }),
        c.mixed ? el("p", { cls: "muted", text: "This may say something of your own too, so it stays unless you choose it." }) : null,
        pick(f, c)))]),
      ...changed.filter(f => f.taken).map(f => el("details", { cls: "card-details" },
        el("summary", { text: "Lines AIKB took out" + (files.length + changed.length > 2 || row.id === "aikb" ? " of " + f.name : "") }),
        el("pre", { cls: "code-out", text: f.taken }))),
      others.length ? el("details", { cls: "card-details" },
        el("summary", { text: "Lines AIKB leaves as they are" }),
        el("p", { cls: "muted", text: "These still work, or say other things too. An assistant that opens AIKB's files itself sees all of them, whatever access you choose below. Change these lines yourself if you don't want that." }),
        ...others.flatMap(f => [from(f), el("pre", { cls: "code-out", text: f.others.map(o => o.line + "  " + o.text).join("\n") })])) : null,
      el("div", { cls: "btn-row" },
        files.length ? go : null,
        el("button", { cls: "btn sm", type: "button", on: close }, "Close")));
    count();
    return panel;
  }

  async function harnessDo(call, focusId) {
    if (busy) return;
    startAction();
    const panel = harnessOpen, place = harnessPlace;
    try {
      let res;
      try {
        res = await call();
      } catch (_) {
        res = { status: "error", message: "AIKB could not finish this change. Try again." };
      }
      showToast(res.message, res.partial ? "warn" : res.status === "ok" ? "ok" : "err");
      if (harnessOpen === panel && place === harnessPlace) {
        if (res.status === "ok") harnessOpen = null;
        else if (panel) { // refresh the preview token and keep the choices
          const now = await recordApi().harness_preview(panel.id, place || null);
          if (harnessOpen === panel && place === harnessPlace) {
            if (now.status === "ok") harnessOpen = { ...now, choices: panel.choices };
          }
        }
      }
      if (res.accessChanged) await refreshOverview(false);
      await loadHarnesses();
      loadRestart();  // not awaited: a click must not wait for it
      const row = focusId && document.querySelector('[data-harness="' + focusId + '"]');
      if (row && document.activeElement === document.body) {
        (row.querySelector(".harness-access-choice select") || row.querySelector(".harness-access > summary")
          || row.querySelector("button"))?.focus();
      }
    } finally {
      release();
    }
  }

  async function openHarness(id) {
    const navigation = navigationVersion;
    const place = harnessPlace;
    const res = await recordApi().harness_preview(id, place || null);
    if (navigation !== navigationVersion || view !== "bot" || place !== harnessPlace) return;
    if (res.status !== "ok") return showToast(res.message, "err");
    harnessOpen = res;
    redrawHarnesses();
    const panel = document.querySelector('[data-harness="' + id + '"] .harness-panel');
    const first = panel?.querySelector("select") || panel?.querySelector("button");
    if (first) first.focus();
  }

  function copyTextAction(text, label = "Copy text") {
    if (!text || !navigator.clipboard) return null;
    return [label, async () => {
      try {
        if (typeof text === "function" && typeof ClipboardItem === "function") {
          // Start the write while the click is active, even if reading the note takes time.
          await navigator.clipboard.write([new ClipboardItem({
            "text/plain": text().then(value => new Blob([value], { type: "text/plain" })),
          })]);
        } else {
          await navigator.clipboard.writeText(typeof text === "function" ? await text() : text);
        }
        showToast("Copied.", "ok");
      } catch (_) {
        showToast("Select the text and copy it.", "warn");
      }
    }];
  }

  function copyButton(text, label) {
    const action = copyTextAction(text, label);
    return action ? el("button", { cls: "btn sm", type: "button", on: action[1] }, action[0]) : null;
  }

  async function setupStep(call, failure, failures) {
    try {
      if ((await call()).status === "ok") return true;
    } catch (_) {
      // Keep going after an independent setup step fails.
    }
    failures.push(failure);
    return false;
  }

  function harnessOffersAccess(p) {
    return p?.can_connect && (p.state !== "connected" || p.reconnect);
  }

  function harnessPanel(p) {
    const replaces = p.replaces && (p.foreign
      ? p.name + " already has something called aikb that this AIKB did not add. Connecting replaces it."
      : p.name + " points to another copy of AIKB. Connecting updates it.");
    const add = harnessOffersAccess(p);
    const grant = assistantWorkspace().grants?.[p.id];
    const choices = p.choices ??= { access: grant?.mode && grant.mode !== "none" ? grant : { mode: "read-write" }, permission: true, line: true };
    const access = add && accessFields(p.id, choices.access, () => {
      choices.access = { mode: access.mode(), domains: access.chosen() };
    });
    const rule = add && p.permission;
    const line = add && p.line;
    const check = rule && el("input", { type: "checkbox", checked: choices.permission });
    const tell = line && el("input", { type: "checkbox", checked: choices.line });
    const permissionPreview = rule && el("div", { hidden: !choices.permission },
      el("p", { cls: "muted", text: "Permission in " + rule.file }),
      el("pre", { cls: "code-out", text: rule.text }), permissionNote(rule));
    const linePreview = line && el("div", { hidden: !choices.line },
      el("p", { cls: "muted", text: "One line at the end of " + line.file }), el("pre", { cls: "code-out", text: line.text }));
    if (check) check.addEventListener("change", () => {
      choices.permission = check.checked;
      permissionPreview.hidden = !check.checked;
    });
    if (tell) tell.addEventListener("change", () => {
      choices.line = tell.checked;
      linePreview.hidden = !tell.checked;
    });
    const snippet = el("pre", { cls: "code-out", text: p.snippet });
    async function connect() {
      const place = harnessPlace || null;
      const mode = access.mode(), chosen = access.chosen();
      const allow = check?.checked, instruct = tell?.checked;
      choices.access = { mode, domains: chosen };
      if (check) choices.permission = allow;
      if (tell) choices.line = instruct;
      const api = recordApi();
      const res = await api.harness_connect(p.id, {
        connection: p.token, permission: allow ? rule.token || "" : null, defer_permission: true,
      }, place);
      if (res.status !== "ok") return res;
      accessOpen.delete(p.id);
      accessDrafts.delete(p.id);
      const failures = [];
      let accessChanged = false;
      if (mode === "none" || !chosen.length) {
        if (grant?.mode && grant.mode !== "none") accessChanged = await setupStep(() => api.disconnect_assistant(p.id),
          "AIKB could not remove its access.", failures);
      } else if (accessKey(mode, chosen) !== accessKey(grant?.mode, grant?.domains)) {
        accessChanged = await setupStep(() => api.set_assistant_access(p.id, mode, chosen, grant?.projects ?? null),
          "AIKB could not save its access.", failures);
        if (!accessChanged) accessDrafts.set(p.id, { was: accessKey(grant?.mode, grant?.domains), mode, domains: chosen });
      }
      const permissionFailure = "AIKB could not save its permission.";
      if (res.permission_failed) failures.push(res.permission_message || permissionFailure);
      else if (allow && res.permission_token != null) await setupStep(
        () => api.harness_permission({ id: p.id, enable: true }, res.permission_token, place), permissionFailure, failures);
      if (instruct) await setupStep(() => api.harness_line(p.id, true, place), "AIKB could not add its instruction line.", failures);
      if (res.words_failed) failures.push("AIKB could not add your own words to its instructions.");
      return { status: "ok", accessChanged, partial: failures.length > 0,
        message: [p.name + " is connected. Restart it to finish.", ...failures].join(" ") };
    }
    const addLabel = (p.reconnect ? "Reconnect " : p.foreign ? "Replace in " : "Add to ") + p.name;
    const go = add && whenFree(el("button", {
      cls: "btn sm go", type: "button",
      on: () => {
        if (busy) return;
        p.connecting = true;
        go.textContent = "Connecting…";
        close.disabled = true;
        return harnessDo(async () => {
          try {
            return await connect();
          } finally {
            p.connecting = close.disabled = false;
            updateAvailability(go);
            go.textContent = addLabel;
          }
        }, p.id);
      },
    }, p.connecting ? "Connecting…" : addLabel), () => !p.connecting);
    const close = el("button", { cls: "btn sm", type: "button", disabled: p.connecting, on: () => {
      harnessOpen = null;
      redrawHarnesses();
      document.querySelector('[data-harness="' + p.id + '"] .item-head button')?.focus();
    } }, "Close");
    return el("div", { cls: "harness-panel" },
      p.message ? el("div", { cls: "banner warn", text: p.message }) : null,
      replaces ? el("div", { cls: "banner warn", text: replaces }) : null,
      p.note ? el("p", { cls: "muted", text: p.note }) : null,
      add ? null : el("p", { cls: "muted", text: "Add this to " + p.file + ", next to what is there." }),
      access ? el("div", { cls: "harness-access-choice" },
        el("h3", { text: "What may " + p.name + " see?" }),
        !hasAccess(grant || {}) ? el("p", { cls: "muted", text: "Select what it may see. You can change this later." }) : null,
        el("div", { cls: "btn-row" }, ...access.fields)) : null,
      check ? el("label", { cls: "check-inline" }, check, " Let " + p.name + " use AIKB without asking each time") : null,
      check ? el("p", { cls: "muted", text: permissionScope }) : null,
      tell ? el("label", { cls: "check-inline" }, tell, " Tell " + p.name + " to look in AIKB when it matters") : null,
      tell ? el("p", { cls: "muted", text: "Without this, " + p.name + " often answers without looking." }) : null,
      add ? el("details", { cls: "card-details" },
        el("summary", { text: "Show what changes" }),
        el("p", { cls: "muted", text: "Your other settings stay the same. The connection goes in " + p.file }),
        snippet, copyButton(p.snippet, "Copy settings"), permissionPreview, linePreview) : snippet,
      el("div", { cls: "btn-row" }, go, !add ? copyButton(p.snippet, "Copy settings") : null, close)
    );
  }

  // Some apps decide whether to use AIKB before they read what AIKB tells them
  function harnessLine(h, button) {
    const line = h.line, set = wanted => harnessDo(() => recordApi().harness_line(h.id, wanted, harnessPlace || null), h.id);
    if (line.state === "changed") return el("p", { cls: "muted under-field", text: "Its instructions mention AIKB in your own words." });
    if (line.state === "added") return el("details", { cls: "card-details harness-line" },
      el("summary", { text: "Told to look in AIKB when it matters" }),
      el("p", { cls: "muted", text: "AIKB added this line to " + line.file + ". " + ((line.also || []).length ? line.also.join(" and ") + " reads the same file, so taking the line out changes both." : "Removing this connection takes it out again.") }),
      el("pre", { cls: "code-out", text: line.text }),
      el("div", { cls: "btn-row" }, button("Take the line out", () => set(false))));
    return el("div", { cls: "harness-line" },
      el("strong", { text: "One more step for " + h.name }),
      el("p", { cls: "muted", text: "It often answers without looking in your AIKB. This line in its own instructions fixes that. " + (line.state === "unreadable"
        ? "AIKB cannot read " + line.file + ", so open that file in a text editor and paste the line at the end." : "AIKB adds it at the end of " + line.file + " and changes nothing else.") }),
      el("pre", { cls: "code-out", text: line.text }),
      el("div", { cls: "btn-row" }, line.state === "unreadable" ? null : button("Add this line", () => set(true), "go"), copyButton(line.text, "Copy the line")));
  }

  const permissionScope = "What it may see is still your choice, and suggested memories still follow your Inbox settings.";

  function permissionNote(rule) {
    const text = {
      blocked: "Your settings already ask about or block AIKB.",
      choice: "You already chose an AIKB permission in this file.",
      manual: "Add this line under the AIKB server in Codex’s settings.",
      unreadable: "AIKB cannot read this file safely.",
    }[rule.state];
    return text || rule.note ? el("p", { cls: "muted", text: [text, rule.note].filter(Boolean).join(" ") }) : null;
  }

  function harnessPermission(h, button) {
    const rule = h.permission;
    if (!rule) {
      if (["opencode", "pi"].includes(h.id)) return null;
      const text = {
        "claude-desktop": "When Claude asks about AIKB, choose Always allow.",
        "copilot-cli": "When Copilot asks about AIKB, choose the option that remembers it. It remembers it for each folder.",
      }[h.id] || "If " + h.name + " asks before using AIKB, choose its option to always allow it.";
      return el("p", { cls: "muted under-field", text });
    }
    const set = enable => harnessDo(() => recordApi().harness_permission({ id: h.id, enable }, rule.token || null, harnessPlace || null), h.id);
    if (rule.state === "on") return el("details", { cls: "card-details harness-line" },
      el("summary", { text: h.name + " can use AIKB without asking" }),
      permissionNote(rule),
      rule.removable ? el("div", { cls: "btn-row" }, button("Ask again", () => set(false)))
        : el("p", { cls: "muted", text: "You already allowed AIKB in " + rule.file + "." }));
    return el("div", { cls: "harness-line" },
      el("strong", { text: h.name + " may ask before using AIKB" }),
      el("p", { cls: "muted", text: "Permission in " + rule.file + ". " + permissionScope }),
      permissionNote(rule),
      el("pre", { cls: "code-out", text: rule.text }),
      el("div", { cls: "btn-row" }, rule.state === "off" ? button("Stop asking for AIKB", () => set(true), "go") : null,
        rule.removable ? button("Ask again", () => set(false)) : null, copyButton(rule.text, "Copy the line")));
  }

  function harnessAccess(h) {
    const grant = assistantWorkspace().grants?.[h.id] || {};
    const empty = !hasAccess(grant);
    const box = accessBox(h.id);
    let open = accessDrafts.has(h.id) || (accessOpen.get(h.id) ?? empty);
    const details = el("details", { cls: "card-details harness-access", open, "data-no-access": empty ? "yes" : null },
      el("summary", { text: "What it may see: " + accessBadge(grant) }),
      empty ? el("p", { cls: "banner warn", text: h.name + " cannot read your memories or notes yet." }) : null,
      box);
    details.addEventListener("toggle", () => {
      if (!details.isConnected || open === details.open) return;
      open = details.open;
      accessOpen.set(h.id, open);
    });
    return details;
  }

  function openFirstAccess() {
    const details = document.querySelector('#harnesses [data-no-access="yes"]');
    if (!details) return;
    accessOpen.set(details.querySelector("[data-assistant]").dataset.assistant, true);
    details.open = true;
    details.scrollIntoView({ block: "start" });
    details.querySelector("select").focus({ preventScroll: true });
  }

  function harnessRow(h) {
    const [kind, label] = {
      connected: ["ok", "Connected"],
      different: ["warn", "Needs an update"],
      unreadable: ["", "Add it yourself"],
      not_found: ["", "Not found"],
    }[h.state] || ["", "Not connected"];
    const button = (text, on, cls) => el("button", { cls: "btn sm " + (cls || ""), type: "button", "aria-label": text + " " + h.name, on }, text);
    const on = h.state === "connected";
    const open = harnessOpen && harnessOpen.id === h.id;
    const line = h.line && harnessLine(h, button);
    const permission = on && harnessPermission(h, button);
    const finish = on && hasAccess(assistantWorkspace().grants?.[h.id] || {})
      && h.permission?.state === "off" && h.line?.state === "missing";
    const finishSetup = () => harnessDo(async () => {
      const api = recordApi(), place = harnessPlace || null, failures = [];
      await setupStep(() => api.harness_permission({ id: h.id, enable: true }, h.permission.token, place),
        "AIKB could not save its permission.", failures);
      await setupStep(() => api.harness_line(h.id, true, place), "AIKB could not add its instruction line.", failures);
      return { status: "ok", partial: failures.length > 0,
        message: [h.name + " is connected. Restart it to finish.", ...failures].join(" ") };
    }, h.id);
    return el("div", { cls: "item-box", "data-harness": h.id },
      el("div", { cls: "item-head" },
        el("strong", { text: h.name }),
        el("span", { cls: "pill " + kind, text: label }),
        el("span", { cls: "sp" }),
        on && lastSearchText(h.id),
        open || !on ? null : button("Test", () => harnessDo(() => recordApi().harness_check(h.id, harnessPlace || null), h.id)),
        open || !on || !h.can_connect ? null : button("Remove", () => harnessDo(() => recordApi().harness_disconnect(h.id, harnessPlace || null), h.id), "no"),
        !open && h.reconnect && h.can_connect ? button("Reconnect", () => openHarness(h.id)) : null,
        open || on ? null : button(h.can_connect ? "Connect" : "Show settings", () => openHarness(h.id))
      ),
      restartBox(h.id),
      on && !(open && harnessOffersAccess(harnessOpen)) ? harnessAccess(h) : null,
      h.old_search ? el("div", { cls: "banner warn old-search" },
        el("span", { text: "The 1.x search (" + h.old_search + ") is still connected here. It stops answering once an app has access, which looks like AIKB is broken." }),
        button("Remove it", () => harnessDo(() => recordApi().harness_remove_old(h.id, h.old_search, harnessPlace || null), h.id))) : null,
      finish ? el("div", { cls: "harness-line" },
        button("Finish setup", finishSetup, "go"),
        el("p", { cls: "muted", text: "Lets " + h.name + " use AIKB without asking each time, and adds one line to "
          + h.line.file + " so it looks in AIKB when it matters." }),
        el("details", { cls: "card-details" }, el("summary", { text: "Setup details" }), line, permission)) : line,
      finish ? null : permission,
      h.id === "antigravity" && on && !open ? el("div", { cls: "harness-line" },
        el("p", { cls: "muted", text: "AIKB sets permission for the Antigravity command-line app. In the Antigravity app: Settings, Permissions, MCP tools, Add, Allow, and paste aikb/*" }),
        copyButton("aikb/*", "Copy aikb/*")) : null,
      open ? harnessPanel(harnessOpen) : null
    );
  }

  function drawHarnesses() {
    const card = el("div", { cls: "card", id: "harnesses" },
      el("h2", { text: "Apps on this computer" }),
      el("p", { cls: "muted", text: "Connect the apps your assistants run in, and choose what each one may see." })
    );
    if ((harnessPlaces || []).length) {
      const pick = el("select", { id: "harness-place", cls: "field-select", "aria-label": "Where the apps are" });
      pick.add(new Option("Windows", ""));
      for (const name of harnessPlaces) pick.add(new Option("WSL: " + name, name));
      pick.value = harnessPlace;
      pick.addEventListener("change", () => {
        harnessPlace = pick.value;
        harnesses = harnessOpen = guides = null;
        redrawHarnesses(true);
        $("harness-place").focus();
        loadHarnesses();
      });
      card.appendChild(el("div", { cls: "btn-row" }, el("label", { cls: "field-label", for: "harness-place", text: "Show the apps in" }), pick));
      if (harnessPlace) card.appendChild(el("p", { cls: "muted under-field", text: "Apps in WSL use this same AIKB on Windows. An app that is on both sides has the same access on both." }));
    }
    if (!harnesses) {
      card.appendChild(el("p", { cls: "muted", role: "status", text: harnessPlace ? "Starting WSL and looking for apps…" : "Looking for apps…" }));
      return card;
    }
    if (harnessTrouble) card.appendChild(el("div", { cls: "banner warn", text: harnessTrouble }));
    const here = harnesses.filter(h => h.state !== "not_found");
    const asking = here.filter(h => h.state === "connected" && h.permission && h.permission.state === "off");
    const old = here.filter(h => h.old_search), oldApps = new Intl.ListFormat("en").format(old.map(h => h.name));
    if (old.length > 1) card.appendChild(el("div", { cls: "banner warn", id: "old-search-all" },
      el("span", { text: "The search of AIKB 1.x is still connected in " + oldApps + ". It no longer answers there." }),
      el("button", { cls: "btn sm", type: "button", on: () => harnessDo(async () => {
        const left = [];
        for (const h of old) {
          const res = await recordApi().harness_remove_old(h.id, h.old_search, harnessPlace || null).catch(() => ({}));
          if (res.status !== "ok") left.push(res.message || h.name + " did not change.");
        }
        return left.length ? { status: "ok", partial: true, message: left.join(" ") }
          : { status: "ok", message: "Removed the 1.x search from " + oldApps + ". Restart them." };
      }) }, "Remove it from all of them")));
    if (asking.length > 1) card.appendChild(el("div", { cls: "btn-row" }, el("button", {
      cls: "btn sm", type: "button",
      on: () => harnessDo(() => recordApi().harness_permission(
        asking.map(h => ({ id: h.id, token: h.permission.token || null })), null, harnessPlace || null)),
    }, "Stop asking for AIKB in all connected apps")));
    for (const h of here) card.appendChild(harnessRow(h));
    if (!here.length && !harnessTrouble) put(card, el("p", { text: "AIKB found no assistant apps " + (harnessPlace ? "there" : "on this computer") + " yet. Install one, such as Claude Code or Codex, and look again." }),
      el("div", { cls: "btn-row" }, el("button", { cls: "btn sm", id: "harness-again", type: "button", on: async () => {
        await loadHarnesses();
        if ($("harness-again")) { $("harness-again").focus(); showToast("Still no app that AIKB knows.", "warn"); }
      } }, "Look again")));

    const name = el("input", { id: "harness-other", cls: "field-input", type: "text", placeholder: "e.g. my-agent", "aria-label": "Name of the other app" });
    const out = el("div", {});
    const missing = harnesses.filter(h => h.state === "not_found");
    card.appendChild(el("details", { id: "harness-more", cls: "card-details", open: Boolean(harnessOpen && missing.some(h => h.id === harnessOpen.id)) },
      el("summary", { text: "Another app" }),
      el("p", { cls: "muted", text: "Any app that supports MCP servers works. Give it a name, then paste the settings into it." }),
      el("div", { cls: "btn-row" }, name, el("button", {
        cls: "btn sm",
        type: "button",
        on: async () => {
          const res = await recordApi().harness_other(name.value, harnessPlace || null);
          if (res.status !== "ok") return showToast(res.message, "err");
          fill(out,
            el("p", { cls: "muted", text: "Command:" }), el("pre", { cls: "code-out", text: res.command }),
            el("p", { cls: "muted", text: "Or as settings. Some apps use another word for mcpServers:" }), el("pre", { cls: "code-out", text: res.snippet }),
            el("div", { cls: "btn-row" }, copyButton(res.command, "Copy command"), copyButton(res.snippet, "Copy settings"),
              el("button", { cls: "btn sm", type: "button", on: async () => {
                const grants = ((STATE && STATE.workspace) || {}).grants || {};
                if (!Object.prototype.hasOwnProperty.call(grants, res.id)) await recordApi().set_assistant_access(res.id, "none", [], null);
                await refreshOverview(false);
                const box = document.querySelector('[data-assistant="' + res.id + '"] select');
                if (box) box.focus();
              } }, "Choose its access"))
          );
        },
      }, "Show settings")),
      out,
      missing.length ? el("h3", { text: "Apps AIKB knows but did not find" }) : null,
      ...missing.map(harnessRow)
    ));
    put(card, accessHelp(true));
    return card;
  }

  // What each assistant is told, and when. told is null, or {apps, all, most, now, app}
  let told = null;
  const toldDrafts = new Map(); // "" or an app: words typed and not saved yet

  const toldRetries = new Set();

  async function openTold(id) {
    const navigation = navigationVersion;
    const place = harnessPlace || null;
    const [list, app] = await Promise.all([recordApi().told_apps(place), id ? recordApi().told_look(id, place) : null]);
    if (navigation !== navigationVersion || view !== "bot") return;
    const bad = [list, app].find(r => r && r.status !== "ok");
    if (bad) return showToast(bad.message, "err");
    const again = told && told.now === id;  // after saving: keep the place, and the keyboard near it
    const top = again ? mainEl.querySelector(".body").scrollTop : 0;
    told = { ...list, now: id, app };
    draw();
    mainEl.querySelector(".body").scrollTop = top;
    const next = (again && $("told-words")) || document.querySelector('.told-tabs [aria-selected="true"]');
    if (next) next.focus({ preventScroll: next.id === "told-words" });
  }

  function toldWords(which, saved, label, hint, needsSave) {
    const retryKey = JSON.stringify([harnessPlace || null, which]);
    const box = el("textarea", { cls: "field-textarea", id: "told-words", "aria-label": label });
    box.value = toldDrafts.has(which) ? toldDrafts.get(which) : saved;
    const left = el("span", { cls: "muted" });
    const save = actionBtn("Save", "", async () => {
      if (busy) return;
      startAction();
      try {
        const res = await recordApi().told_save(which, box.value, harnessPlace || null);
        showToast(res.message, res.status !== "ok" ? "err" : res.part ? "warn" : "ok");
        if (res.status !== "ok") return;
        toldDrafts.delete(which);
        if (res.part) toldRetries.add(retryKey); else toldRetries.delete(retryKey);
        await openTold(which);
        loadRestart();  // not awaited: a click must not wait for it
      } finally {
        release();
      }
    }, "sm go", null, () => box.value.length <= told.most &&
      (box.value !== saved || needsSave || toldRetries.has(retryKey)));
    const count = () => {
      left.textContent = box.value.length + " of " + told.most + " letters";
      updateAvailability(save);
      if (box.value === saved) toldDrafts.delete(which); else toldDrafts.set(which, box.value);
    };
    box.addEventListener("input", count);
    count();
    return el("div", { cls: "item-box" },
      el("div", { cls: "item-head" }, el("strong", { text: label }), el("span", { cls: "sp" }), left),
      box, el("div", { cls: "btn-row" }, save, el("span", { cls: "muted", text: hint })));
  }

  const letters = n => n.toLocaleString("en-US") + " letters";
  const toldPlace = a => ({
    none: "AIKB does not know an instruction file for it. Put your words in its own settings.",
    unreadable: "AIKB cannot change " + a.file + ". Put your words there yourself.",
    different: a.file + " has other words now. Saving replaces them.",
    missing: "Your words are not in " + a.file + " any more. Save them again to put them back.",
    same: a.file,
  }[a.state] + ((a.also || []).length ? " " + a.also.join(" and ") +
    (a.also.length === 1 ? " reads" : " read") + " the same file even without an AIKB connection." : ""));

  function toldStep(n, when, title, size, ...body) {
    return el("li", { cls: "told-step" }, el("span", { cls: "told-no", "aria-hidden": "true", text: String(n) }),
      el("div", {}, el("div", { cls: "told-head" }, el("div", {}, el("p", { cls: "told-when", text: when }), el("h2", { text: title })), el("span", { cls: "muted", text: size })), ...body));
  }

  function toldAll() {
    const has = Boolean(told.all), pill = { same: ["ok", has ? "Added" : "Ready"], none: ["", "Add it yourself"], unreadable: ["warn", "Add it yourself"] };
    return [
      toldWords("", told.all, "For all your assistants", "Goes into each app's own instructions, so it is there in every chat. Only you can change it here, never an assistant.",
        told.apps.some(a => a.state === "missing" || a.state === "different")),
      el("div", { cls: "card" }, el("h2", { text: "Who gets it" }),
        told.apps.length ? null : el("p", { cls: "muted", text: "No app is connected yet. The ones you connect later get your words too." }),
        ...told.apps.map(a => {
          const [kind, label] = pill[a.state] || ["warn", "Save again"];
          return el("div", { cls: "item-box" }, el("div", { cls: "item-head" }, el("strong", { text: a.name }), el("span", { cls: "pill " + kind, text: label })), el("p", { cls: "muted under-field", text: toldPlace(a) }));
        }))
    ];
  }

  function toldApp() {
    const a = told.app, steps = [];
    const said = el("pre", { cls: "code-out" }, a.first ? el("mark", { text: a.text.slice(0, a.first) }) : null, a.first ? a.text.slice(a.first) : a.text);
    const note = el("p", { cls: "muted", text: a.first ? a.name + " reads the highlighted part first, and the rest once it opens AIKB."
      : a.late ? a.name + " reads this only after it decided to use AIKB." : "AIKB sends this when a chat starts. " + a.name + " decides when to read it." });
    const ownLabel = (a.also?.length ? "Words for " : "Only for ") + a.name;
    const own = a.state === "none" ? el("p", { cls: "muted", text: toldPlace(a) })
      : toldWords(a.id, a.own, ownLabel, toldPlace(a), a.state === "missing" || a.state === "different");
    const all = a.all && a.state !== "none" ? el("div", {}, el("p", { cls: "muted", text: "For all your assistants:" }), el("pre", { cls: "code-out", text: a.all })) : null;
    const button = (text, on, cls) => el("button", { cls: "btn sm " + (cls || ""), type: "button", on }, text);
    const h = { id: a.id, name: a.name, line: a.line };
    const line = a.line ? harnessLine(h, (text, on, cls) => button(text, async () => { await on(); await openTold(a.id); }, cls)) : null;
    const size = (a.state === "none" ? 0 : a.all.length + a.own.length) + (a.line && a.line.state === "added" ? a.line.text.length : 0);
    steps.push(["In every chat", "Your own words", letters(size), all, own, line]);
    steps.push([a.late ? "When it decides to use AIKB" : "When a chat starts", "AIKB's instructions", letters(a.text.length), note, said]);
    steps.push(["When it needs a tool", "How to use AIKB", letters(a.tools.reduce((n, t) => n + t.size, 0)),
      el("details", { cls: "told-tools" }, el("summary", { text: a.tools.length + " tools. Read what they say" }),
        ...a.tools.map(t => el("div", {}, el("strong", { cls: "mono", text: t.name }), el("span", { cls: "muted", text: " " + letters(t.size) }), el("p", { text: t.text }))))]);
    steps.push(["When it searches", "Only the closest pieces", "about 1,700 letters in our tests",
      el("p", { cls: "muted", text: "Usually the 5 closest memories and pieces of notes, 10 at most. Everything else in your AIKB stays where it is." })]);
    return [el("ol", { cls: "told-steps" }, ...steps.map((s, i) => toldStep(i + 1, ...s)))];
  }

  function drawTold() {
    const tab = (id, name) => el("button", { type: "button", role: "tab", "aria-selected": String(told.now === id), on: () => openTold(id) }, name);
    return [
      el("div", { cls: "top" },
        el("button", { cls: "btn sm", id: "told-back", type: "button", on: () => { told = null; draw(); $("told-open").focus(); } }, "Back"),
        el("h1", { text: "What your assistants are told" })),
      el("div", { cls: "body" }, el("div", { cls: "page told" },
        el("p", { cls: "muted", text: "Each one gets a little at a time, so your chats stay short." }),
        el("div", { cls: "told-tabs", role: "tablist", "aria-label": "Assistant" }, tab("", "All assistants"), ...told.apps.map(a => tab(a.id, a.name))),
        ...(told.app ? toldApp() : toldAll())))
    ];
  }

  function assistantWorkspace() {
    return STATE?.workspace || {};
  }

  function accessKey(mode = "none", domains = []) {
    return mode + "\0" + [...domains].sort().join("\0");
  }

  function hasAccess(grant) {
    return Boolean(grant.mode && grant.mode !== "none" && grant.domains?.length);
  }

  function accessBadge(grant) {
    if (!grant.mode || grant.mode === "none") return "No access";
    const mode = grant.mode === "read-only" ? "Read only" : "Read and suggest";
    return mode + (grant.domains?.length ? " (" + grant.domains.map(domainLabel).join(", ") + ")" : " (nothing chosen)");
  }

  function accessFields(aid, selection, onChange) {
    const friendly = assistantName(aid);
    const domains = assistantWorkspace().available_domains || ["personal", "work"];
    const sel = el("select", { cls: "field-select", "aria-label": friendly + " access mode" });
    for (const [val, label] of [
      ["none", "No access"],
      ["read-only", "Read only"],
      ["read-write", "Read and suggest"],
    ]) {
      const opt = new Option(label, val);
      if (selection.mode === val) opt.selected = true;
      sel.add(opt);
    }

    const scopeChecks = domains.map(d => {
      const cb = el("input", { type: "checkbox", checked: (selection.domains || []).includes(d) });
      const lbl = el("label", { cls: "check-inline" }, cb, domainLabel(d));
      return { domain: d, cb, lbl };
    });

    const allBtn = el("button", { cls: "btn sm", type: "button", on: () => {
      const every = scopeChecks.every(x => x.cb.checked);
      for (const x of scopeChecks) x.cb.checked = !every;
      changed();
    } });

    const mode = () => sel.value;
    const chosen = () => scopeChecks.filter(x => x.cb.checked).map(x => x.domain);
    function update() {
      for (const x of scopeChecks) x.lbl.hidden = sel.value === "none";
      allBtn.hidden = sel.value === "none" || scopeChecks.length < 2;
      allBtn.textContent = scopeChecks.every(x => x.cb.checked) ? "Clear all" : "Select all";
      allBtn.setAttribute("aria-label", allBtn.textContent + " for " + friendly);
    }
    const changed = () => { update(); onChange(); };
    sel.addEventListener("change", changed);
    for (const x of scopeChecks) x.cb.addEventListener("change", changed);
    update();
    return { mode, chosen, fields: [sel, ...scopeChecks.map(x => x.lbl), allBtn] };
  }

  function lastSearchText(aid) {
    const last = Object.hasOwn(records.last_used || {}, aid) ? records.last_used[aid] : null;
    return last && el("span", { cls: "muted last-search", text: "Last search: " + shortDate(last.at) + (last.found ? "" : ", nothing found") });
  }

  function accessBox(aid) {
    const g = assistantWorkspace().grants?.[aid] || {};
    const friendly = assistantName(aid);
    const isConnected = g.mode && g.mode !== "none";
    const origMode = g.mode || "none";
    const was = accessKey(origMode, g.domains);
    if ((accessDrafts.get(aid) || { was }).was !== was) accessDrafts.delete(aid);  // the access was changed elsewhere since
    const draft = accessDrafts.get(aid);

    const access = accessFields(aid, draft || { ...g, mode: origMode }, updateSaveVisibility);
    const saveBtn = el("button", {
      cls: "btn sm go",
      type: "button",
      hidden: true,
      on: async () => {
        const res = await recordApi().set_assistant_access(aid, access.mode(), access.chosen(), g.projects ?? null);
        if (res.status !== "ok") {
          showToast(res.reason || res.message || "The access was not changed. Try again.", "warn");
          return;
        }
        accessDrafts.delete(aid);
        showToast("Updated access for " + friendly + ".", "ok");
        await refreshOverview(false);
      },
    }, "Save access");

    const autoSave = g.mode === "read-write" ? drawAutoSave(aid, g) : null;
    function updateSaveVisibility() {
      if (autoSave) autoSave.hidden = access.mode() !== "read-write";
      const domains = access.chosen();
      const changed = accessKey(access.mode(), domains) !== was;
      saveBtn.hidden = !changed;
      if (changed) accessDrafts.set(aid, { was, mode: access.mode(), domains });
      else accessDrafts.delete(aid);
    }
    updateSaveVisibility();

    const box = el("div", { cls: "item-box", "data-assistant": aid },
      el("div", { cls: "item-head" },
        el("strong", { text: friendly }),
        el("span", { cls: "pill " + (!hasAccess(g) ? "warn" : "ok"), text: accessBadge(g) }),
        el("span", { cls: "sp" }),
        lastSearchText(aid)
      ),
      el("div", { cls: "btn-row" },
        ...access.fields,
        saveBtn,
        isConnected ? el("button", {
          cls: "btn sm no",
          type: "button",
          on: async () => {
            const res = await recordApi().disconnect_assistant(aid);
            accessDrafts.delete(aid);
            showToast(res.disclosure || ("Removed access for " + friendly + "."), "warn");
            await refreshOverview(false);
          },
        }, "Remove access") : null
      )
    );
    if (autoSave) box.append(autoSave);
    if (isConnected && mailboxes.available) box.append(drawMailbox(aid, friendly, g), drawMeldSwitch(aid, friendly, g));
    return box;
  }

  function assistantGroups() {
    const connected = connectedApps();
    const grants = assistantWorkspace().grants || {};
    const builtIn = STATE?.harness_names || {};
    const ids = [...new Set([...Object.keys(grants), ...connected, ...Object.keys(builtIn), ...Object.keys(records.last_used || {})])].sort();
    const inUse = ids.filter(aid => connected.includes(aid) || (grants[aid]?.mode && grants[aid].mode !== "none")
      || Object.hasOwn(records.last_used || {}, aid) || !Object.hasOwn(builtIn, aid));
    return { connected, inUse, unused: ids.filter(aid => !inUse.includes(aid)) };
  }

  function drawOtherAssistants() {
    const { connected, inUse, unused } = assistantGroups();
    const editing = harnessOffersAccess(harnessOpen) ? harnessOpen.id : "";
    const other = inUse.filter(aid => !connected.includes(aid) && aid !== editing);
    const unconnected = unused.filter(aid => aid !== editing);
    const problem = assistantWorkspace().grant_problem;
    const card = el("div", { cls: "card", id: "who-sees", "data-connected": connected.join(" "), "data-editing": editing,
      hidden: !other.length && !unconnected.length && !problem },
      el("h2", { text: "Other assistants" }),
      problem ? el("div", { cls: "banner warn", text: problem }) : null,
      ...other.map(accessBox));
    if (unconnected.length) {
      const details = el("details", { id: "other-assistants", cls: "card-details", open: otherAssistants },
        el("summary", { text: "Assistants that are not connected" }),
        el("p", { cls: "muted", text: "For an app that you connected by hand. A choice here has no effect until the app is connected." }),
        ...unconnected.map(accessBox));
      details.addEventListener("toggle", () => { if (details.isConnected) otherAssistants = details.open; });
      card.appendChild(details);
    }
    put(card, accessHelp(false));
    return card;
  }

  function accessHelp(inApps) {
    if (!mailboxes.available) return null;
    const withSwitches = Object.entries(assistantWorkspace().grants || {})
      .filter(([, grant]) => grant.mode && grant.mode !== "none");
    const here = connectedApps();
    if (!withSwitches.length || inApps !== withSwitches.some(([aid]) => here.includes(aid))) return null;
    return el("details", { cls: "card-details" },
      el("summary", { text: "What do Messages and Mind Meld do?" }),
      el("p", { cls: "muted", text: "With messages on, an assistant can read its own mailbox and the shared one, and write to other assistants and to you. A message can mention anything its sender knows, so an assistant may learn things here that its access above leaves out. Restart the assistant after you change this." }),
      el("p", { cls: "muted", text: "With Mind Meld on, an assistant sees which assistants have a session open, and reads their progress reports from the scopes it can read. With Read and suggest it also writes reports itself. These are saved without asking you, and are kept apart from your memories." }),
      el("p", { cls: "muted", text: "With See what other sessions are doing on, an assistant can also read the last request, the last answer and the names of changed files from Claude Code and Codex sessions on this computer. It is off until you allow it." }));
  }

  function updateTestAssistants(select, card) {
    const { inUse } = assistantGroups();
    const previous = select.value;
    select.replaceChildren(...inUse.map(aid => new Option(assistantName(aid), aid)));
    if (inUse.includes(previous)) select.value = previous;
    card.hidden = !inUse.length;
  }

  function drawAssistants() {
    const ws = assistantWorkspace();

    const top = el("div", { cls: "top" },
      el("h1", { text: "Assistants" }),
      el("div", { cls: "sp" }),
      el("button", { cls: "btn sm", id: "told-open", type: "button", on: () => openTold("") }, "What they're told"),
      el("button", {
        cls: "btn sm",
        type: "button",
        on: async () => {
          const next = !ws.capture_paused;
          await recordApi().set_capture_paused(next);
          showToast(next ? "Memory suggestions paused." : "Memory suggestions resumed.", "warn");
          await refreshOverview(false);
        },
      }, ws.capture_paused ? "Resume suggestions" : "Pause suggestions")
    );

    const page = el("div", { cls: "page" }, ...(guidesFirst ? [drawGuides(), drawHarnesses()] : [drawHarnesses(), drawGuides()]));

    page.appendChild(drawOtherAssistants());

    // Try a search as an assistant
    const testAidSel = el("select", { id: "test-assistant", cls: "field-select", "aria-label": "Assistant to test" });
    const testQueryInput = el("input", {
      id: "test-query",
      cls: "field-input",
      type: "text",
      value: testQuery,
      placeholder: "e.g. metric",
      "aria-label": "Search query",
    });
    testQueryInput.addEventListener("input", () => { testQuery = testQueryInput.value; });
    const outPre = el("pre", { id: "mcp-test-output", cls: "code-out", text: mcpOutput });

    const testCard = el("div", { cls: "card", id: "assistant-test" },
      el("h2", { text: "Check what an assistant can see" }),
      el("p", { cls: "muted", text: "Run a real search using that assistant's current grant." }),
      el("div", { cls: "field-grid" },
        el("div", {}, el("label", { cls: "field-label", for: "test-assistant", text: "Assistant" }), testAidSel),
        el("div", {}, el("label", { cls: "field-label", for: "test-query", text: "Search query" }), testQueryInput)
      ),
      el("div", { cls: "btn-row" },
        el("button", {
          cls: "btn go",
          type: "button",
          on: async () => {
            const aid = testAidSel.value;
            const res = await recordApi().mcp_test_call(aid, "aikb_search", { query: testQueryInput.value });
            mcpOutput = res.text || JSON.stringify(res, null, 2);
            outPre.textContent = mcpOutput;
            showToast(res.is_error ? "Access denied for " + assistantName(aid) + "." : "Search completed for " + assistantName(aid) + ".", res.is_error ? "warn" : "ok");
          },
        }, "Search as this assistant"),
        el("button", {
          cls: "btn",
          type: "button",
          on: async () => {
            const aid = testAidSel.value;
            const res = await recordApi().mcp_test_call(aid, "aikb_access_status", {});
            mcpOutput = res.text || JSON.stringify(res, null, 2);
            outPre.textContent = mcpOutput;
          },
        }, "Show this assistant's access")
      ),
      outPre
    );
    updateTestAssistants(testAidSel, testCard);
    const previousAssistant = $("test-assistant")?.value;
    if ([...testAidSel.options].some(option => option.value === previousAssistant)) testAidSel.value = previousAssistant;
    page.appendChild(testCard);

    return [top, el("div", { cls: "body" }, page)];
  }

  // --------------------------------------------------------------------------
  // View: Sync and backup
  // --------------------------------------------------------------------------

  let connectOpen = false;
  let syncing = false;

  function connectCard() {
    const gr = records.git_remote || {};
    const out = el("p", { cls: "connect-note", id: "connect-note", role: "status", "aria-live": "polite" });
    const box = el("div", { id: "connect-steps" });
    const card = el("div", { cls: "card", id: "connect-card" });
    const say = (text, bad) => { out.textContent = text || ""; out.classList.toggle("bad", Boolean(bad)); };
    let working = 0;  // one action at a time; Cancel is the exception
    const button = (text, on, main, always) => el("button", { cls: "btn" + (main ? " go" : ""), type: "button", on: async () => {
      if (working && !always) return;
      working += 1;
      card.setAttribute("aria-busy", "true");
      try { await on(); } catch (e) { say("That did not work. Your memories are safe on this computer. Try again.", true); }
      working -= 1;
      if (!working) card.removeAttribute("aria-busy");
    } }, text);

    async function connected(res) {
      if (!res.connected) return say(res.message, true);
      const turned = await recordApi().auto_sync_set("15min", "send", false, true).catch(() => null);  // the card said so
      if (turned?.consent) autoSync = turned;
      const fine = res.status === "synced";
      syncOutput = recordSyncText(res);
      lastSyncSummary = fine ? "Finished." : "Could not finish.";
      lastSyncAt = new Date();
      connectOpen = false;
      showToast(fine ? "Connected. Your memories are in your private repository." : "Connected, but not everything was uploaded. See the messages below.", fine ? "ok" : "warn");
      await refreshOverview(false);
      draw();
    }

    function address(logins) {
      const url = el("input", { id: "connect-url", cls: "field-input", type: "text", placeholder: "https://github.com/you/aikb", autocomplete: "off", spellcheck: "false" });
      return el("details", { cls: "card-details", id: "connect-address" },
        el("summary", { text: "I already have a repository, or I use Forgejo or another server" }),
        el("div", { cls: "details-body" },
          el("label", { cls: "field-label", for: "connect-url", text: "Address of your private repository" }), url,
          el("p", { cls: "muted", text: "AIKB looks inside first. It uses the repository only if it is private and is empty or already holds this AIKB." }),
          el("div", { cls: "btn-row" }, button("Connect", async () => {
            say("Checking the repository…");
            const login = logins && logins.value || null, target = url.value;  // what was asked about is what is connected
            let res = await recordApi().remote_connect(target, login, null);
            if (res.organization) {
              if (!await recordConfirm("Everyone at " + res.organization + " may be able to read this", res.message + " Nothing was uploaded.", "Our team shares this AIKB"))
                return say("Not connected. Nothing was uploaded.");
              res = await recordApi().remote_connect(target, login, res.organization);
            }
            await connected(res);
          }))));
    }

    async function signIn() {
      let state = await recordApi().github_signin("start");
      const steps = [...box.childNodes];
      const cancel = button("Cancel", async () => { await recordApi().github_signin("cancel"); }, false, true);
      if (state.status === "waiting") fill(box, out, el("div", { cls: "btn-row" }, cancel));
      while (state.status === "waiting" && card.isConnected) {
        if (out.textContent !== state.message) say(state.message);
        await new Promise((done) => setTimeout(done, 1000));
        state = await recordApi().github_signin("look");
      }
      if (!card.isConnected) return void await recordApi().github_signin("cancel");
      if (state.status === "signed_in") return steps_();
      fill(box, ...steps);
      say(state.message, state.status !== "cancelled");
    }

    async function steps_() {
      say("Looking for your GitHub sign-in…");
      fill(box, out);
      const res = await recordApi().github_account();
      say(res.status === "offline" ? res.message : "", true);
      if (res.status !== "ok") {
        fill(box,
          el("p", { text: "Sign in on GitHub's own page in your browser. AIKB never sees your password." }),
          el("div", { cls: "btn-row" }, button("Sign in to GitHub", signIn, true)),
          out,
          el("p", { cls: "muted", text: "Using GitHub Desktop? You still sign in once here. No account? GitHub's page lets you make a free one." }),
          address(null));
        return;
      }
      const who = el("select", { id: "connect-login", cls: "field-select" }, ...res.logins.map((name) => new Option(name, name)));
      const name = el("input", { id: "connect-name", cls: "field-input", type: "text", value: "aikb", autocomplete: "off", spellcheck: "false" });
      const where = el("p", { cls: "muted", id: "connect-where" });
      const show = () => { where.textContent = "Creates " + who.value + "/" + (name.value.trim() || "…") + " under your own account. Only you, and people you invite, can open it."; };
      who.addEventListener("change", show);
      name.addEventListener("input", show);
      show();
      fill(box,
        el("div", { cls: "field-grid" },
          el("div", {}, el("label", { cls: "field-label", for: "connect-login", text: "GitHub account" }), who),
          el("div", {}, el("label", { cls: "field-label", for: "connect-name", text: "Name for the repository" }), name)),
        where,
        el("div", { cls: "btn-row" },
          button("Create a private repository", async () => {
            say("Creating your repository and uploading…");
            await connected(await recordApi().github_create(name.value.trim(), who.value));
          }, true),
          button("Use another account", signIn)),
        out,
        address(who));
    }

    put(card, el("h2", { text: "Only on this computer" }),
      el("p", { cls: "muted", text: "There is one copy of your memories, and it is here. A private repository keeps a second copy and brings them to your other computers. AIKB then syncs by itself every 15 minutes while it is open, and you can change that here. You can do this at any time." }));
    if (gr.git_available === false) {
      const mac = STATE && STATE.git_setup && STATE.git_setup.system === "Darwin";
      put(card, el("p", { text: mac ? "This needs Git, which Apple provides for free." : ((STATE && STATE.git_setup && STATE.git_setup.guidance) || "This needs Git.") }),
        el("div", { cls: "btn-row" },
          mac ? button("Install Git", async () => { say((await recordApi().install_git()).message); }, true) : null,
          button("Check again", async () => {
            await refreshOverview(false);
            if ((records.git_remote || {}).git_available === false) say("Git is not here yet.", true); else draw();
          })), out);
      if (mac) whenGitIsThere();
      return card;
    }
    if (connectOpen) {
      put(card, box);
      setTimeout(() => steps_().catch(() => say("GitHub could not be checked. Try again.", true)), 0);
    } else {
      put(card, el("div", { cls: "btn-row" }, button("Connect to GitHub", async () => { connectOpen = true; draw(); }, true)), out);
    }
    return card;
  }

  // Apple's installer takes a while. Goes on by itself when it is done, if this screen is still there.
  let gitWait = 0;
  async function whenGitIsThere() {
    const mine = ++gitWait;
    do await new Promise((go) => setTimeout(go, 3000)); while (mine === gitWait && view === "sync" && !await recordApi().git_ready().catch(() => false));
    const now = mine === gitWait && view === "sync" ? await recordApi().record_overview(searchQuery, scopeFilter, showDeleted).catch(() => null) : null;
    if (!now || !now.git_remote || mine !== gitWait || view !== "sync") return;
    records.git_remote = now.git_remote;
    draw();
  }

  const syncSections = [
    ["Needs your decision", ["secret", "unchecked", "unknown_folder"]],
    ["Ready to sync", ["ready"]],
    ["Only on this computer", ["tool_files", "too_large", "git_only"]],
    ["Deleted here", ["removed"]],
  ];
  const syncReasons = {
    secret: "May contain a password or key.",
    unchecked: "AIKB could not check this file for passwords.",
    unknown_folder: "Not notes. Should they be in your private copy too?",
    ready: "Ready to send to your private copy.",
    tool_files: "Downloaded or generated program files.",
    too_large: "Too large to sync.",
    git_only: "AIKB cannot sync these changes from this window.",
    removed: "Deleted on this computer.",
    unreadable: "AIKB could not read this file.",
  };

  let syncOverview = null, readingSync = false, autoSync = null;
  const autoSchedules = [["15min", "Every 15 minutes"], ["hour", "Every hour"], ["day", "Every day"], ["off", "Only when I select Sync now"]];
  let syncUpload = true, syncRemote = "origin", checkedSyncRemote = null;
  let autoDraft = {}, shownSyncGroups = null;
  let syncSkipped = [], neverOpen = false, neverPage = 0;
  let neverList = null;
  const syncSelections = new Map(), syncFilePages = new Map();
  const filePageSize = 200;
  const fileCount = (n) => n.toLocaleString() + (n === 1 ? " file" : " files");
  const canSaveGroup = (g) => !["git_only", "too_large"].includes(g.reason) &&
    !(g.reason === "secret" && syncOverview.refuse);
  const canNeverGroup = (g) => g.changes.new > 0;
  const selectedSyncGroups = () => drawnSyncGroups.filter(g => syncSelections.get(g.id));
  let drawnSyncGroups = [];

  // Only what the answer changes: a sign-in or an address in the card above must stay as it is.
  function showSyncOverview() {
    if (view !== "sync" || !$("sync-groups")) return;
    $("sync-state-line").textContent = syncStateLine();
    mainEl.querySelector(".sync-places")?.replaceWith(drawSyncPlaces());
    const card = $("auto-sync");
    const status = $("auto-sync-status");
    if (status && autoSync && card.dataset.schedule === autoSync.schedule && card.dataset.consent === String(autoSync.consent)) {
      if (status.dataset.state !== JSON.stringify(autoSync) && !status.contains(document.activeElement)) status.replaceWith(drawAutoSyncStatus());
    } else if (!card?.contains(document.activeElement)) {
      card?.replaceWith(drawAutoSync());
    }
    const groups = $("sync-groups");
    const snapshot = JSON.stringify(syncOverview);
    if ((groups.dataset.reading || shownSyncGroups !== snapshot) &&
        !groups.contains(document.activeElement) && !document.querySelector("dialog[open]")) {
      groups.replaceWith(drawSyncGroups());
      shownSyncGroups = snapshot;
    }
    $("btn-sync").disabled = !(records.git_remote || {}).has_remote || syncing || syncOverview?.status !== "ok";
  }

  async function readSyncOverview(redraw = true) {
    if (readingSync) return;
    const remote = syncRemote;
    readingSync = true;
    try {
      [syncOverview, autoSync] = await Promise.all([recordApi().sync_overview(remote), recordApi().auto_sync_state().catch(() => null)]);
      checkedSyncRemote = remote;
      if (syncOverview.status === "ok") {
        const ids = new Set(syncOverview.groups.map(g => g.id));
        for (const id of syncSelections.keys()) if (!ids.has(id)) syncSelections.delete(id);
        for (const id of syncFilePages.keys()) if (!ids.has(id)) syncFilePages.delete(id);
        for (const group of syncOverview.groups) {
          if (!syncSelections.has(group.id)) syncSelections.set(group.id, group.reason === "ready" && !syncOverview.first);
        }
      }
      neverList = null;
    } catch {
      syncOverview = { status: "error", message: "AIKB could not check which notes are waiting." };
    } finally {
      readingSync = false;
      if (redraw) showSyncOverview();
    }
  }

  function syncStateLine() {
    if (!(records.git_remote || {}).has_remote) return "Your memories are only on this computer.";
    if (readingSync || syncOverview?.status !== "ok") return "AIKB has a connected copy.";
    const waiting = syncOverview.groups.filter(g => g.kind === "note");
    const here = waiting.filter(g => g.reason !== "removed").reduce((count, g) => count + g.count, syncOverview.left_out);
    if (syncOverview.safe && checkedSyncRemote === syncRemote) {
      return "Your memories and notes are safe in your private copy.";
    }
    if (here) return here.toLocaleString() + (here === 1 ? " note has" : " notes have") + " changes that are only on this computer.";
    if (waiting.length) return "Some notes were deleted here.";
    if (syncOverview.left_out) return syncOverview.left_out.toLocaleString() + (syncOverview.left_out === 1 ? " note is" : " notes are") + " left out of the sync.";
    if (syncOverview.never_count) return "Some files are set to stay on this computer.";
    return "AIKB found no notes waiting to sync.";
  }

  function skippedWords(items) {
    return items.map(item => item.path + " — " + (item.message || syncReasons[item.reason] || "AIKB could not use this file.")).join("\n");
  }

  function syncResultWords(saved, skipped) {
    return (saved ? fileCount(saved) + " saved for sync." : "No files saved.") +
      (skipped.length ? " " + fileCount(skipped.length) + " skipped. See Files skipped." : "");
  }

  async function saveSyncGroups(groups) {
    const risks = groups.filter(g => ["secret", "unchecked"].includes(g.reason));
    if (risks.length && !await recordConfirm("Sync these files anyway?",
      risks.map(g => syncGroupTitle(g) + " · " + fileCount(g.count) + ". " + syncReasons[g.reason]).join("\n") +
      "\n\nAnyone with access to your private copy could read them.", "Sync anyway")) return null;
    const ids = groups.map(g => g.id);
    const res = await recordApi().sync_save_groups(ids, Object.fromEntries(groups.map(group => [group.id, group.seen])));
    if (res.status !== "ok") {
      showToast(res.message || (res.status === "notes_changed" ? "The files changed. Look at the updated groups." : "AIKB could not save those files."), "warn");
      return null;
    }
    let saved = res.saved;
    syncSkipped = res.skipped;
    if (res.retry_seen) {
      const risks = res.skipped.filter(item => ["secret", "unchecked"].includes(item.reason));
      if (await recordConfirm("Sync the skipped files anyway?",
        skippedWords(risks) + "\n\nAnyone with access to your private copy could read them.", "Sync anyway")) {
        const again = await recordApi().sync_save_groups(Object.keys(res.retry_seen), res.retry_seen, risks.map(item => item.path));
        if (again.status !== "ok") {
          showToast(syncResultWords(saved, syncSkipped) + " " + (again.message || "AIKB could not save the skipped files."), "warn");
          return null;
        }
        saved += again.saved;
        syncSkipped = again.skipped;
      }
    }
    return syncResultWords(saved, syncSkipped);
  }

  async function runSyncAction(action) {
    while (readingSync && !syncing) await new Promise(resolve => setTimeout(resolve, 50));
    if (syncing) return;
    const focus = document.activeElement;
    syncing = true;
    const actions = [...mainEl.querySelectorAll("#sync-groups button, #btn-sync")].filter(button => !button.disabled);
    actions.forEach(button => button.disabled = true);
    try {
      const result = await action();
      await readSyncOverview(false);
      return result;
    } catch {
      showToast("AIKB could not finish that action. Try again.", "err");
      await readSyncOverview(false);
    } finally {
      syncing = false;
      actions.forEach(button => button.disabled = false);
      if (view === "sync") {
        if ((records.git_remote || {}).has_remote) draw();
        else showSyncOverview();
        const next = focus.id && $(focus.id);
        if (next && !next.disabled) next.focus({ preventScroll: true });
        else (mainEl.querySelector("#btn-sync:not(:disabled)") || $("sync-groups")).focus({ preventScroll: true });
      }
    }
  }

  async function syncAgain(patterns, undo = false) {
    if (undo) {
      while (syncing || readingSync) await new Promise(resolve => setTimeout(resolve, 50));
    }
    return runSyncAction(async () => {
      const retry = undo ? { label: "Undo", keepOpen: true, onClick: () => syncAgain(patterns, true) } : null;
      const res = await recordApi().sync_again(patterns).catch(() => ({}));
      showToast(res.status === "ok" ? "These files can be selected for sync again." :
        res.message || "AIKB could not change the Never sync list.", res.status === "ok" ? "ok" : "warn",
        null, res.status === "ok" ? null : retry);
    });
  }

  async function neverSyncGroups(groups) {
    const shown = Object.fromEntries(groups.map(group => [group.id, group.seen]));
    const res = await runSyncAction(async () => {
      const result = await recordApi().sync_never([], groups.map(g => g.id), shown);
      if (result.status === "ok") syncSkipped = result.skipped;
      return result;
    });
    if (!res) return;
    if (res.status !== "ok") return showToast(res.message || "AIKB could not change the Never sync list.", "warn");
    const undo = res.patterns.length ? { label: "Undo", keepOpen: true, onClick: () => syncAgain(res.patterns, true) } : null;
    const message = undo ? "Never sync choice saved on this computer." : "No Never sync choices were added.";
    showToast(message + (res.skipped.length ? " See Files skipped." : ""), res.skipped.length || !undo ? "warn" : "ok", null, undo);
  }

  function uploadSyncGroups(groups) {
    return runSyncAction(async () => {
      const message = await saveSyncGroups(groups);
      if (message) await syncNow(message);
    });
  }

  function syncGroupTitle(group) {
    return group.title || "Top folder";
  }

  function drawSyncGroup(group, updateBulk) {
    const id = group.id;
    const box = el("input", { type: "checkbox", checked: syncSelections.get(id),
      "data-sync-group": id, "aria-label": "Select " + syncGroupTitle(group) + ", " + fileCount(group.count) + " " + syncReasons[group.reason] });
    box.addEventListener("change", () => { syncSelections.set(id, box.checked); updateBulk(); });
    const list = el("div", { cls: "sync-files", "aria-live": "polite" });
    const files = el("details", { cls: "sync-file-details", open: syncFilePages.has(id) },
      el("summary", { text: "Show files", "data-focus": id + "-files" }), list);
    async function load(offset, moveFocus) {
      syncFilePages.set(id, offset);
      fill(list, el("p", { cls: "muted", text: "Reading files…" }));
      const res = await recordApi().sync_group_files(id, offset, filePageSize).catch(() => ({}));
      if (res.status !== "ok") {
        return fill(list, el("p", { text: res.message || "AIKB could not read this list." }),
          actionBtn("Try again", "", () => load(offset, true)));
      }
      if (offset && offset >= res.total) return load(0, moveFocus);
      const range = el("p", { tabindex: "-1", cls: "muted",
        text: res.total ? (offset + 1).toLocaleString() + "–" + (offset + res.files.length).toLocaleString() + " of " + fileCount(res.total) :
          "This group changed. Open Sync and backup again to see the latest groups." });
      fill(list, range, el("ul", {}, ...res.files.map(path => el("li", { text: path }))),
        el("div", { cls: "btn-row" },
          offset ? actionBtn("Previous files", "", () => load(offset - filePageSize, true), "sm") : null,
          offset + filePageSize < res.total ? actionBtn("Next files", "", () => load(offset + filePageSize, true), "sm") : null));
      if (moveFocus) range.focus();
    }
    // A restored open attribute can also queue a toggle event.
    let opened = files.open;
    files.addEventListener("toggle", () => {
      if (opened === files.open) return;
      opened = files.open;
      if (opened) load(0, false);
      else syncFilePages.delete(id);
    });
    if (opened) load(syncFilePages.get(id), false);

    const save = (label) => actionBtn(label, "", () => uploadSyncGroups([group]), "", { disabled: syncing || !(records.git_remote || {}).has_remote });
    const never = (label) => canNeverGroup(group) ? actionBtn(label, "", () => neverSyncGroups([group]), "", { disabled: syncing }) : null;
    const reviewFirst = group.reason === "secret" || group.reason === "unchecked";
    const allNamed = group.count <= group.sample.length;  // the row already says everything the list would
    const inside = (path) => group.title && path.startsWith(group.title + "/") ? path.slice(group.title.length + 1) : path;
    const names = group.reason === "tool_files" ? "" : group.sample.map(inside).join(", ") + (allNamed ? "" : " and more");
    const alone = ["ready", "removed"].includes(group.reason);  // their section says it once for all of them
    return el("div", { cls: "sync-group" },
      el("div", { cls: "sync-row" },
        el("label", { cls: "check-inline" }, box,
          el("span", { cls: "sync-what" },
            el("strong", { text: syncGroupTitle(group) }),
            el("span", { cls: "muted", text: fileCount(group.count) + (group.bytes < 1048576 ? "" :
              " · " + (group.bytes / 1048576).toLocaleString(undefined, { maximumFractionDigits: 0 }) + " MB") }),
            el("span", { cls: "sync-why" }, alone ? null : el("span", { text: syncReasons[group.reason] + " " }),
              el("span", { cls: "muted", text: names })))),
        el("div", { cls: "btn-row" },
          group.reason === "tool_files" ? never("Never sync this folder") : null,
          group.reason === "unknown_folder" ? save("Sync") : null,
          group.reason !== "tool_files" ? never("Never sync") : null,
          reviewFirst && canSaveGroup(group) ? save("Sync anyway") : null)),
      allNamed ? null : files);
  }

  async function setAutoSync(schedule, notes) {
    const res = await recordApi().auto_sync_set(schedule, notes, false, true).catch(() => ({}));
    const fine = ["ok", "paused", "behind"].includes(res.status);
    if (fine) { autoSync = res; autoDraft = {}; }
    showToast(!fine ? res.message || "AIKB could not change this. Try again." :
      schedule === "off" ? "AIKB syncs only when you select Sync now." : "Automatic sync is on.", fine ? "ok" : "warn");
    $("auto-sync")?.replaceWith(drawAutoSync());
    return fine;
  }

  function drawAutoSync() {
    const card = el("section", { cls: "card", id: "auto-sync" }, el("h2", { text: "When AIKB syncs" }));
    if (!autoSync) return put(card, el("p", { cls: "muted", text: "Checking…" })), card;
    card.dataset.schedule = autoSync.schedule;
    card.dataset.consent = String(autoSync.consent);
    const on = autoSync.consent && autoSync.schedule !== "off";
    const pick = (id, choices, value) => {
      const field = el("select", { id, cls: "field-select" }, ...choices.map(([key, text]) => new Option(text, key)));
      field.value = value;
      return field;
    };
    const when = pick("auto-sync-when", on || autoSync.schedule === "off" && autoSync.consent ? autoSchedules : autoSchedules.slice(0, 3), autoDraft.schedule || autoSync.schedule);
    const notes = pick("auto-sync-notes", [["send", "Send new and changed notes"], ["ask", "Leave notes for me to select"]], autoDraft.notes || autoSync.notes);
    if (!autoSync.consent) {
      put(card, el("p", { text: "AIKB can sync by itself, so your private copy and your other computers stay up to date." }));
      for (const field of [when, notes]) field.addEventListener("change", () => {
        autoDraft = { schedule: when.value, notes: notes.value };
      });
    }
    else for (const field of [when, notes]) field.addEventListener("change", async () => {
      if (!await setAutoSync(when.value, notes.value)) $("auto-sync")?.replaceWith(drawAutoSync());
    });
    put(card, el("div", { cls: "field-grid" },
      el("div", {}, el("label", { cls: "field-label", for: "auto-sync-when", text: "How often" }), when),
      el("div", {}, el("label", { cls: "field-label", for: "auto-sync-notes", text: "Notes" }), notes)));
    put(card, drawAutoSyncStatus());
    put(card, el("p", { cls: "muted", text: "This works while AIKB is open. AIKB checks each time that your copy is still private. It leaves these for you: files that may contain a password, files that are not notes, many deleted notes at once, and notes changed on two computers. Notes that are waiting when you turn it on also stay until you send them." }));
    if (!autoSync.consent) put(card, el("div", { cls: "btn-row" }, actionBtn("Turn on automatic sync", "", () => setAutoSync(when.value, notes.value), "go", { id: "auto-sync-on" })));
    return card;
  }

  function drawAutoSyncStatus() {
    const status = el("div", { id: "auto-sync-status" });
    status.dataset.state = JSON.stringify(autoSync);
    if (!autoSync.consent || autoSync.schedule === "off") return status;
    const at = (seconds) => new Date(seconds * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
    if (autoSync.paused_reason) put(status, el("p", { cls: "banner warn", role: "status",
      text: "Automatic sync is paused. " + (autoSync.waits[0]?.message || "Select Sync now to see why.") }),
      autoSync.paused_reason === "changed" ? actionBtn("Use automatic sync here", "", () =>
        setAutoSync($("auto-sync-when").value, $("auto-sync-notes").value)) : null);
    else if (autoSync.behind) put(status, el("p", { cls: "banner warn", role: "status",
      text: "AIKB has not synced for more than a day. Select Sync now to see why." }));
    const held = autoSync.paused_reason ? autoSync.waits : autoSync.waits.filter(w => ["secret", "many_removed"].includes(w.reason));
    for (const wait of held) {
      if (!wait.paths.length) continue;
      if (wait.paths.length > 5) {
        put(status, el("details", { cls: "card-details" },
          el("summary", { text: wait.message + " " + fileCount(wait.count) }),
          el("ul", {}, ...wait.paths.map(path => el("li", { text: path })))));
      } else {
        put(status, el("p", { text: wait.message + " " + wait.paths.join(", ") + (wait.count > wait.paths.length ? " and more" : "") }));
      }
    }
    put(status, el("p", { cls: "muted", text: [autoSync.last_success ? "Last automatic sync: " + at(autoSync.last_success) + "." : "",
      autoSync.next_run && !autoSync.paused_reason ? "Next: " + at(autoSync.next_run) + "." : ""].filter(Boolean).join(" ") }));
    return status;
  }

  // Where things are, in words that need no knowledge of Git.
  function drawSyncPlaces() {
    const ready = !readingSync && syncOverview?.status === "ok";
    const waiting = ready ? syncOverview.groups.filter(g => g.kind === "note").reduce((count, g) => count + g.count, 0) : 0;
    const place = (title, text) => el("div", { cls: "sync-place" }, el("strong", { text: title }), el("span", { cls: "muted", text }));
    const many = (n, word) => n.toLocaleString() + " " + word + (n === 1 ? "" : "s");
    return el("div", { cls: "sync-places" },
      place("This computer", (records.active_count || 0).toLocaleString() + (records.active_count === 1 ? " memory" : " memories") +
        (noteList.total ? " and " + many(noteList.total, "note") : "")),
      place("Your private copy", !ready ? "Checking…" : waiting ? many(waiting, "note change") + " not there yet" : "No note changes waiting"),
      place("Your other computers", "Get changes at their next sync"));
  }

  function drawNeverSynced() {
    const body = el("div", { cls: "details-body" });
    const details = el("details", { cls: "card-details", id: "sync-never-list", open: neverOpen },
      el("summary", { text: "Never synced on this computer", "data-focus": "sync-never-summary" }), body);
    let loading = false;
    async function showList() {
      if (loading) return;
      if (!neverList) {
        loading = true;
        fill(body, el("p", { text: "Reading the Never sync list…" }));
        const res = await recordApi().sync_never_list().catch(() => ({}));
        loading = false;
        if (!body.isConnected) return;
        if (res.status !== "ok") return fill(body, el("p", { text: res.message || "AIKB could not read this list." }),
          actionBtn("Try again", "", showList));
        neverList = res.patterns;
      }
      neverPage = Math.min(neverPage, Math.max(0, Math.ceil(neverList.length / filePageSize) - 1));
      const start = neverPage * filePageSize;
      fill(body, ...neverList.slice(start, start + filePageSize).map(pattern => el("div", { cls: "sync-never-entry" },
          el("span", { text: pattern.replace(/^\//, "").replace(/\\(.)/g, "$1") }),
          actionBtn("Sync again", "", () => syncAgain([pattern]), "sm", { disabled: syncing }))),
        el("div", { cls: "btn-row" },
          start ? actionBtn("Previous entries", "", () => { neverPage--; showList(); details.firstChild.focus(); }, "sm") : null,
          start + filePageSize < neverList.length ? actionBtn("Next entries", "", () => { neverPage++; showList(); details.firstChild.focus(); }, "sm") : null));
    }
    details.addEventListener("toggle", () => {
      neverOpen = details.open;
      if (neverOpen) showList();
    });
    return details;
  }

  function drawSyncGroups() {
    const panel = el("div", { id: "sync-groups", tabindex: "-1" });
    if (readingSync || !syncOverview) {
      panel.dataset.reading = "yes";
      put(panel, el("p", { cls: "muted", role: "status", text: "Checking which notes and files are waiting…" }));
      return panel;
    }
    if (syncSkipped.length) put(panel, el("div", { cls: "card" },
      el("h2", { text: "Files skipped" }), el("pre", { cls: "sync-skipped", text: skippedWords(syncSkipped) })));
    if (syncOverview.status !== "ok") {
      drawnSyncGroups = [];
      put(panel, el("p", { role: "status", text: syncOverview.message || "AIKB could not check which notes are waiting." }),
        actionBtn("Try again", "", readSyncOverview));
      return panel;
    }

    const boxes = [];
    const save = actionBtn("Sync selected", "", () => uploadSyncGroups(selectedSyncGroups().filter(canSaveGroup)));
    const never = actionBtn("Never sync selected", "", () => neverSyncGroups(selectedSyncGroups().filter(canNeverGroup)));
    const all = actionBtn("Select all", "", () => {
      const select = boxes.some(box => !box.checked);
      for (const box of boxes) {
        box.checked = select;
        syncSelections.set(box.dataset.syncGroup, select);
      }
      updateBulk();
    });
    function updateBulk() {
      const selected = selectedSyncGroups();
      save.disabled = syncing || !(records.git_remote || {}).has_remote || !selected.some(canSaveGroup);
      never.disabled = syncing || !selected.some(canNeverGroup);
      all.disabled = syncing;
      all.textContent = selected.length === boxes.length ? "Clear selection" : "Select all";
    }
    drawnSyncGroups = syncOverview.groups.map(group => ({ ...group, seen: syncOverview.seen[group.id] }));
    if (drawnSyncGroups.length) put(panel,
      syncOverview.first ? el("p", { cls: "banner warn", text: "Some notes may have been waiting here for a while. Select the groups you want to sync." }) : null,
      el("div", { cls: "btn-row sync-bulk" }, all, save, never));
    for (const [title, reasons] of syncSections) {
      const groups = drawnSyncGroups.filter(group => reasons.includes(group.reason));
      if (!groups.length && !(title === "Only on this computer" && (syncOverview.never_rules || syncOverview.left_out))) continue;
      const card = el("section", { cls: "card sync-section" }, el("h2", { text: title }),
        title === "Ready to sync" ? el("p", { cls: "muted", text: "New and changed notes. Sync now sends the selected ones." }) :
          title === "Deleted here" ? el("p", { cls: "muted", text: "Select them to delete them on your other computers too. Older versions stay in your history." }) : null);
      for (const group of groups) {
        const row = drawSyncGroup(group, updateBulk);
        boxes.push(row.querySelector("input"));
        put(card, row);
      }
      if (title === "Only on this computer" && syncOverview.left_out) {
        put(card, el("p", { text: syncOverview.left_out.toLocaleString() + (syncOverview.left_out === 1 ? " note stays" : " notes stay") +
          " here because of a rule in the file .gitignore. Assistants can still find " + (syncOverview.left_out === 1 ? "it." : "them.") }),
          el("p", { cls: "muted", text: syncOverview.left_out_sample.join(", ") }));
      }
      if (title === "Only on this computer" && syncOverview.never_rules) {
        put(card, el("p", { cls: "muted", text: syncOverview.never_count ?
          fileCount(syncOverview.never_count) + " stay here because you chose Never sync." :
          "Your Never sync choices are kept on this computer." }), drawNeverSynced());
      }
      put(panel, card);
    }
    updateBulk();
    return panel;
  }

  async function syncNow(saved = "", upload = syncUpload) {
    const remote = syncRemote;
    const showOutput = () => {
      const place = $("sync-output");
      if (place) { place.hidden = false; place.textContent = syncOutput; }
    };
    syncOutput = "Syncing…";
    showOutput();
    try {
      let res = await recordApi().sync_committed(remote, upload, false);
      if (res.organization && await recordConfirm(
        "Everyone at " + res.organization + " may be able to read this",
        res.message + " Nothing was uploaded.", "Our team shares this AIKB")) {
        const kept = await recordApi().share_with_organization(res.organization, remote);
        res = kept.status === "ok" ? await recordApi().sync_committed(remote, upload, false) : kept;
      }
      if (res.status === "notes_conflict" && await recordConfirm("The same note was changed on two computers",
        res.files.join("\n") + "\n\nAIKB can keep both. Yours stays as it is, and the other version is saved beside it, so you can compare them and delete one.", "Keep both"))
        res = await recordApi().sync_committed(remote, upload, false, true);
      syncOutput = recordSyncText(res);
      const success = ["ok", "synced"].includes(res.status);
      lastSyncSummary = success ? "Finished." : "Could not finish.";
      showOutput();
      showToast([saved, success ? "Sync finished." : (res.message || "Sync could not finish.")].filter(Boolean).join(" "),
        success && !syncSkipped.length ? "ok" : "warn");
      await refreshOverview(false);
    } catch {
      syncOutput = "Sync could not finish. Try again.";
      lastSyncSummary = "Could not finish.";
      showOutput();
      showToast([saved, syncOutput].filter(Boolean).join(" "), "err");
    } finally {
      lastSyncAt = new Date();
    }
  }

  function drawSync() {
    const prefs = (STATE && STATE.prefs) || {};
    const gitGuidance = (STATE && STATE.git_setup && STATE.git_setup.guidance) || "";

    const top = el("div", { cls: "top" },
      el("h1", { text: "Sync and backup" })
    );

    const page = el("div", { cls: "page" });

    const connected = Boolean((records.git_remote || {}).has_remote);
    if (!$("sync-groups") && !readingSync && !syncing) readSyncOverview();
    const ready = !readingSync && syncOverview?.status === "ok";
    const syncButton = actionBtn("Sync now", "", () => runSyncAction(async () => {
      const upload = syncUpload;
      const groups = selectedSyncGroups().filter(g => g.kind === "note" && ["ready", "removed"].includes(g.reason));
      if (upload && groups.length) {
        const message = await saveSyncGroups(groups);
        if (message === null) return;
        await syncNow(message, upload);
      } else await syncNow("", upload);
    }), "go", { id: "btn-sync", disabled: !connected || syncing || !ready });
    page.appendChild(el("div", { cls: "sync-status-line" },
      el("span", { id: "sync-state-line", text: syncStateLine() }),
      el("span", { cls: "muted", text: lastSyncAt ? "Last sync: " + lastSyncAt.toLocaleString() + " · " + lastSyncSummary : "Not synced since AIKB was opened." }),
      syncButton));

    if (STATE?.cloud_sync?.detected) page.appendChild(el("p", { cls: "banner warn",
      text: "This folder is inside a cloud folder such as OneDrive or iCloud, so AIKB does not upload from it." }));
    if (!connected) page.appendChild(connectCard());
    if (connected) page.appendChild(drawSyncPlaces());
    const offer = autoSync && !autoSync.consent;  // the question comes first, the schedule after what waits
    if (connected && offer) page.appendChild(drawAutoSync());
    page.appendChild(drawSyncGroups());
    if (connected && !offer) page.appendChild(drawAutoSync());

    // Git Sync
    const remoteName = el("input", { id: "sync-remote-name", cls: "field-input", type: "text", value: syncRemote });
    remoteName.addEventListener("change", () => { syncRemote = remoteName.value; $("sync-state-line").textContent = syncStateLine(); if (!syncing) readSyncOverview(); });
    const syncPush = el("input", { id: "sync-push", type: "checkbox", checked: syncUpload });
    syncPush.addEventListener("change", () => { syncUpload = syncPush.checked; });
    const syncOut = el("pre", { id: "sync-output", cls: "code-out", text: syncOutput, hidden: !syncOutput });

    const checkOut = el("p", { cls: "connect-note", role: "status", "aria-live": "polite" });
    if ((records.git_remote || {}).has_remote) page.appendChild(el("div", { cls: "card", id: "connect-card" },
      el("h2", { text: "Your private copy" }),
      el("p", {
        cls: "muted",
        text: "Your other computers get changes at their next sync. You see above what is waiting.",
      }),
      el("div", { cls: "btn-row" },
        el("label", { cls: "check-inline" }, syncPush, "Upload my changes too, if AIKB can confirm that the repository is private")
      ),
      el("div", { cls: "btn-row" },
        el("button", {
          cls: "btn",
          type: "button",
          on: async () => {
            checkOut.textContent = "Checking…";
            const res = await recordApi().repository_check();
            checkOut.textContent = res.message;
            checkOut.classList.toggle("bad", res.status !== "ok");
          },
        }, "Check who can read it")
      ),
      checkOut,
      syncOut
    ));

    // Backup & Restore (reuses backup_window.js via #record-backup-actions & #record-backup-result)
    page.appendChild(el("div", { cls: "card" },
      el("h2", { text: "Backup and restore" }),
      el("p", { cls: "muted", text: "Backups hold your notes and memories in readable form. Keep them somewhere private." }),
      el("div", { id: "record-backup-actions", cls: "btn-row" }),
      el("div", { id: "record-backup-result" })
    ));

    page.appendChild(el("div", { cls: "card" },
      el("h2", { text: "Export" }),
      el("p", { cls: "muted", text: "A folder with all your notes and memories that you can read without AIKB, or take to another tool. Nothing here changes. To move to another computer, use a backup." }),
      el("div", { id: "export-actions", cls: "btn-row" }),
      el("div", { id: "export-result" })
    ));

    // Closed "Git setup and checks" section: remote checks, Git guidance level, and 1.x tools
    const providerSel = el("select", { id: "remote-provider", cls: "field-select" });
    for (const [v, l] of [
      ["github", "GitHub"],
      ["forgejo", "Forgejo (self-hosted)"],
      ["gitea", "Gitea (self-hosted)"],
      ["gitlab", "GitLab"],
      ["custom", "Custom Git SSH/HTTPS"],
    ]) providerSel.add(new Option(l, v));
    const remoteUrl = el("input", {
      id: "remote-url",
      cls: "field-input",
      type: "text",
      placeholder: "https://git.example/you/aikb.git",
    });
    const remoteOut = el("pre", { id: "remote-output", cls: "code-out", text: remoteOutput });

    const levels = [
      [1, "1 · New to Git"],
      [2, "2 · Basic"],
      [3, "3 · Comfortable"],
      [4, "4 · Expert"],
    ];

    const setupDetails = el("details", { cls: "card-details", id: "git-setup-details" },
      el("summary", { text: "Git setup and checks" }),
      el("div", { cls: "details-body" },
        el("div", { cls: "subsection" },
          el("label", { cls: "field-label", for: "sync-remote-name", text: "Name of the Git remote" }),
          remoteName,
          el("h3", { text: "Check the repository" }),
          el("p", { cls: "muted", text: "Shows the details of the check that AIKB does before it uploads." }),
          el("div", { cls: "btn-row" },
            el("button", {
              cls: "btn",
              type: "button",
              on: async () => {
                const res = await recordApi().evaluate_git_push_safety(remoteName.value);
                remoteOutput = JSON.stringify(res, null, 2);
                remoteOut.textContent = remoteOutput;
              },
            }, "Check the repository")
          ),
          el("h3", { text: "Check an address" }),
          el("div", { cls: "field-grid" },
            el("div", {}, el("label", { cls: "field-label", for: "remote-provider", text: "Provider" }), providerSel),
            el("div", {}, el("label", { cls: "field-label", for: "remote-url", text: "Remote URL" }), remoteUrl)
          ),
          el("div", { cls: "btn-row" },
            el("button", {
              cls: "btn",
              type: "button",
              on: async () => {
                const res = await recordApi().verify_remote_url(providerSel.value, remoteUrl.value);
                remoteOutput = JSON.stringify(res, null, 2);
                remoteOut.textContent = remoteOutput;
              },
            }, "Check this address")
          ),
          remoteOut
        ),
        el("div", { cls: "subsection" },
          el("h3", { text: "Git guidance level" }),
          gitGuidance ? el("p", { cls: "muted", text: gitGuidance }) : null,
          el("div", { cls: "btn-row" },
            ...levels.map(([lvl, label]) => el("button", {
              cls: "btn sm" + (prefs.guidance_level === lvl ? " go" : ""),
              type: "button",
              on: async () => {
                await recordApi().set_preferences(null, lvl, null, null, null);
                showToast("Saved Git guidance level " + lvl + ".", "ok");
                await refreshOverview(false);
              },
            }, label))
          )
        ),
        STATE.workspace.from_1x ? el("div", { cls: "subsection" },
          el("h3", { text: "Go back to AIKB 1.x" }),
          el("p", { cls: "muted", text: "Your notes stay, and instructions that AIKB changed for your assistants are put back. You see what will happen first, and nothing changes until you confirm." }),
          el("div", { cls: "btn-row" },
            el("button", { cls: "btn", type: "button", id: "go-back", on: () => { location.href = "upgrade.html?back"; } }, "See what happens"))
        ) : null,
        STATE.workspace.last_1x ? el("div", { cls: "subsection" },
          el("h3", { text: "Your last 1.x version" }),
          el("p", { cls: "muted", text: "If you ever need the old version itself, it is this saved version in your history. If you use Sync, it is there too, for example on GitHub." }),
          el("div", { cls: "btn-row" }, el("code", { id: "last-1x", text: STATE.workspace.last_1x }), copyButton(STATE.workspace.last_1x, "Copy"))
        ) : null
      )
    );
    page.appendChild(setupDetails);

    setTimeout(() => {
      if (typeof wireBackupEvents === "function") wireBackupEvents();
    }, 0);

    return [top, el("div", { cls: "body" }, page)];
  }

  // --------------------------------------------------------------------------
  // View: Settings (ONLY what works today)
  // --------------------------------------------------------------------------

  let folderRestart = null;

  async function changeFolder() {
    const move = el("input", {type: "radio", name: "folder-choice", checked: true});
    const use = el("input", {type: "radio", name: "folder-choice"});
    const choices = el("div", {},
      el("p", {}, el("label", {}, move, " Move my AIKB to another place")),
      el("p", {}, el("label", {}, use, " Use a different AIKB folder")));
    $("record-dialog-text").before(choices);
    try {
      if (!await recordConfirm("Change your AIKB folder", "To move your AIKB, pick the folder it should go inside. AIKB keeps its name.", "Choose folder…")) return;
    } finally {
      choices.remove();
    }
    const preview = await recordApi().folder_prepare(move.checked ? "move" : "use");
    if (preview.status !== "ready") {
      if (preview.status !== "cancelled") showToast(preview.message, "err");
      return;
    }
    const label = move.checked ? "Move it" : "Use this folder";
    if (!await recordConfirm("Check the folder", preview.text, label)) {
      await recordApi().folder_cancel(preview.change_id);
      return;
    }
    showToast("Changing your AIKB folder…");
    clearTimeout(toastTimer);  // it stays until the move ends
    let result;
    try {
      result = await recordApi().folder_run(preview.change_id);
    } finally {
      toastEl.hidden = true;
    }
    if (result.status !== "ok") {
      showToast(result.message, "err");
      return;
    }
    folderRestart = result;
    draw();
    $("close-aikb").focus();
  }

  function folderCard() {
    return el("div", {cls: "card", id: "your-aikb-folder", tabIndex: -1},
      el("h2", {text: "Your AIKB folder"}),
      el("p", {cls: "kv-val", text: STATE?.workspace?.workspace_dir || ""}),
      el("div", {cls: "btn-row"},
        el("button", {cls: "btn", type: "button", on: async () => {
          const result = await recordApi().folder_show();
          if (result.status !== "ok") showToast(result.message, "err");
        }}, "Show folder"),
        el("button", {cls: "btn", type: "button", id: "change-folder", on: changeFolder}, "Change…")));
  }

  function drawSettings() {
    const prefs = (STATE && STATE.prefs) || {};
    const currentTheme = prefs.theme || document.documentElement.dataset.theme || "dark";

    const top = el("div", { cls: "top" },
      el("h1", { text: "Settings" })
    );

    const themeSel = el("select", { id: "theme-select", cls: "field-select", "aria-label": "Appearance theme" });
    for (const [val, label] of [
      ["dark", "Dark"],
      ["light", "Light"],
      ["high-contrast-dark", "High-contrast dark"],
      ["high-contrast-light", "High-contrast light"],
    ]) {
      const opt = new Option(label, val);
      if (currentTheme === val) opt.selected = true;
      themeSel.add(opt);
    }
    themeSel.addEventListener("change", async () => {
      applyTheme(themeSel.value);
      await recordApi().set_preferences(themeSel.value, null, null, null, null);
      showToast("Theme changed to " + themeSel.selectedOptions[0].textContent + ".", "ok");
      await refreshOverview(false);
    });

    const shortcutCheck = el("input", {
      id: "setting-shortcuts",
      type: "checkbox",
      checked: singleKeyShortcuts,
      "aria-label": "Enable single-key shortcuts",
    });
    shortcutCheck.addEventListener("change", async () => {
      singleKeyShortcuts = shortcutCheck.checked;
      await recordApi().set_preferences(null, null, null, null, singleKeyShortcuts);
      showToast(singleKeyShortcuts ? "Single-key shortcuts enabled." : "Single-key shortcuts turned off.", "ok");
      draw();
    });

    const modelBtn = el("button", {
      id: "btn-model-download",
      cls: "btn sm",
      type: "button",
      disabled: ["unavailable", "downloading"].includes(modelStatus.status),
      on: async () => {
        modelBtn.disabled = true;
        modelStatus = { status: "downloading", message: "Downloading and verifying the local search model…" };
        draw();
        try {
          modelStatus = await recordApi().download_search_model();
        } catch (e) {
          modelStatus = { status: "error", message: "Download could not finish. Try again." };
        }
        draw();
      },
    }, modelStatus.status === "installed" ? "Re-download search model" : "Download search model");

    const settings = records.settings || {};
    const change = async (name, value) => {
      let res = await recordApi().set_app_setting(name, value);
      if (res.status === "confirm") {
        if (!await recordConfirm("Turn off the password check?", res.message, "Turn it off")) return draw();
        res = await recordApi().set_app_setting(name, value, true);
      }
      if (res.status !== "ok") showToast(res.message, "err");
      await refreshOverview(false);
      const again = $("setting-" + name);
      if (again) again.focus();
    };
    const advanced = el("input", { id: "setting-advanced", type: "checkbox", checked: Boolean(settings.advanced), "aria-label": "Show advanced settings" });
    advanced.addEventListener("change", () => change("advanced", advanced.checked));
    const keepPast = el("input", { id: "setting-keep_history", type: "checkbox", checked: Boolean(settings.keep_history), "aria-label": "Keep a history of what my assistants did" });
    keepPast.addEventListener("change", async () => {
      await switchPast(keepPast.checked);
      if ($("setting-keep_history")) $("setting-keep_history").focus();
    });
    const secretSel = el("select", { id: "setting-secret_check", cls: "field-select", "aria-label": "When text looks like a password or key" });
    for (const [val, label] of [["ask", "Ask me"], ["refuse", "Refuse"], ["off", "Off"]]) secretSel.add(new Option(label, val, false, settings.secret_check === val));
    secretSel.addEventListener("change", () => change("secret_check", secretSel.value));
    const updateSel = updateSelect("setting-update_check", settings.update_check || "ask");
    updateSel.addEventListener("change", async () => {
      const often = updateSel.value;
      updateAsk++;  // an answer that is still on its way belongs to the old choice
      await change("update_check", often);
      if (often === "off") setNewer("");
      lookForUpdate();
    });
    const SECRET_HELP = {
      ask: "AIKB warns you, and you decide. Assistants cannot suggest such text.",
      refuse: "Nobody can save such text, and notes that contain it are not synced.",
      off: "Passwords are saved and synced like any other text. A search still leaves out parts of notes that look like one.",
    };

    const page = el("div", { cls: "page" },
      folderCard(),
      el("div", { cls: "card" },
        el("h2", { text: "Preferences" }),
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "Appearance" }),
            el("div", { cls: "setting-desc", text: "Dark, light, or high contrast." })
          ),
          el("div", {}, themeSel)
        ),
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "Single-key shortcuts" }),
            el("div", { cls: "setting-desc", text: "Let a letter or sign on its own do something outside text fields." })
          ),
          el("label", { cls: "check-inline" }, shortcutCheck, singleKeyShortcuts ? "On" : "Off")
        ),
        shortcutSettings(),
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "Search by meaning" }),
            el("div", { id: "model-download-status", cls: "setting-desc", text: modelStatus.message || "" })
          ),
          modelBtn
        ),
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "Look for new versions" }),
            el("div", { cls: "setting-desc" }, "AIKB tells you when one is out. ",
              updateWordingNode("span", "", "It never installs anything by itself."))
          ),
          el("div", {}, updateSel)
        ),
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "Keep a history of what my assistants did" }),
            el("div", { cls: "setting-desc", text: PAST_ABOUT })
          ),
          el("label", { cls: "check-inline" }, keepPast, settings.keep_history ? "On" : "Off")
        ),
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "Advanced settings" }),
            el("div", { cls: "setting-desc", text: "Change how AIKB protects you. The normal settings suit most people." })
          ),
          el("label", { cls: "check-inline" }, advanced, settings.advanced ? "Shown" : "Hidden")
        )
      ),
      settings.advanced || settings.secret_check === "off" ? el("div", { cls: "card", id: "advanced-card" },
        el("h2", { text: "Advanced" }),
        settings.secret_check === "off" ? el("div", { cls: "banner warn", text: "The password check is off." }) : null,
        el("div", { cls: "setting-row" },
          el("div", { cls: "setting-info" },
            el("div", { cls: "setting-title", text: "When text looks like a password or key" }),
            el("div", { cls: "setting-desc", text: SECRET_HELP[settings.secret_check] || "" })
          ),
          el("div", {}, secretSel)
        )
      ) : null,
      el("div", { cls: "card" },
        el("h2", { text: "Privacy and network use" }),
        el("p", {
          cls: "muted",
          text: "AIKB has no account and sends no usage data. On this computer only, it notes when each app last searched, never what it asked. It only uses the network when you sync with your own repository, check that a repository is private, check for a newer version (when you click, or as often as you chose), or download the optional local search model from Hugging Face.",
        })
      )
    );

    return [top, el("div", { cls: "body" }, page)];
  }

  const feedbackScreens = {
    mem: "Memories", note: "Notes", inbox: "Inbox", msg: "Messages", meld: "Mind Meld",
    past: "History", bot: "Assistants", sync: "Sync and backup", set: "Settings", help: "Help and support",
  };
  const feedbackDraft = { text: "", kind: "problem", where: "" };
  const feedbackSelected = new Set();
  let feedbackNotes = [], feedbackError = "", feedbackTurn = 0, feedbackEditing = false;
  let feedbackEdit = null, feedbackReview = null;

  function setFeedbackList(res) {
    const error = res.status === "ok" ? "" : res.message;
    const changed = error !== feedbackError ||
      (res.notes && JSON.stringify(res.notes) !== JSON.stringify(feedbackNotes));
    feedbackError = error;
    if (res.notes) {
      feedbackNotes = res.notes;
      const ids = new Set(res.notes.map(note => note.id));
      for (const id of feedbackSelected) if (!ids.has(id)) feedbackSelected.delete(id);
    }
    return changed;
  }

  async function loadFeedback() {
    if (feedbackEditing || (view === "feedback" && !calm())) return;
    const turn = ++feedbackTurn;
    const res = await recordApi()?.feedback_list?.().catch(() => null);
    if (!res || turn !== feedbackTurn || (view === "feedback" && !calm())) return;
    if (setFeedbackList(res)) {
      if (view === "feedback") keepPlace(drawInPlace);
      else drawMenuInPlace();
    }
  }

  async function feedbackAction(work, done, reload = false, focus) {
    if (busy) return;
    const navigation = navigationVersion;
    startAction();
    feedbackEditing = true;
    feedbackTurn++;
    try {
      const res = await work();
      if (res.status !== "ok") { showToast(res.message, "err"); return; }
      done(res);
      if (reload) setFeedbackList(await recordApi().feedback_list());
      if (view === "feedback" && navigation === navigationVersion) {
        keepPlace(() => {
          if (focus) draw(focus);
          else if (mainEl.contains(document.activeElement) &&
            /^(INPUT|SELECT|TEXTAREA)$/.test(document.activeElement.tagName)) drawAroundCursor();
          else drawInPlace();
        });
      } else drawMenuInPlace();
    } catch (_) {
      showToast("AIKB could not use the feedback list.", "err");
    } finally {
      feedbackEditing = false;
      release();
    }
  }

  function feedbackForm(draft, original) {
    const box = el("textarea", { cls: "field-input feedback-box", rows: 4, placeholder: original ? null : "e.g. I could not find where to change a scope", id: original ? "feedback-edit" : "feedback-text",
      "aria-label": original ? "Edit feedback" : "Feedback text", "data-focus": original ? "feedback-edit" : "feedback-text" });
    const kind = el("select", { cls: "field-select", "aria-label": "Feedback type" }, el("option", { value: "problem" }, "Problem"),
      el("option", { value: "idea" }, "Idea"));
    box.value = draft.text;
    kind.value = draft.kind;
    box.addEventListener("input", () => { draft.text = box.value; });
    kind.addEventListener("change", () => { draft.kind = kind.value; });
    const about = draft.where ? el("span", {}, "About: " + draft.where, " ",
      actionBtn("Remove", "", () => { draft.where = ""; draw(original ? "feedback-edit" : "feedback-text"); },
        "sm", { "aria-label": "Remove screen name" })) : null;
    return el("div", {}, box, el("div", { cls: "btn-row" }, kind, about,
      actionBtn(original ? "Save changes" : "Add to the list", "", () => {
        const api = recordApi(), values = [draft.text, draft.kind, draft.where];
        feedbackAction(() => original ? api.feedback_edit(original, ...values) : api.feedback_add(...values),
          () => {
            if (original) feedbackEdit = null;
            else if (draft.text === values[0]) draft.text = "";
          }, true, original ? undefined : "feedback-text");
      }, "go"),
      original ? actionBtn("Cancel", "", () => { feedbackEdit = null; draw(); }) : null));
  }

  function feedbackReviewCard() {
    const review = feedbackReview;
    const title = el("input", { cls: "field-input", type: "text", id: "feedback-title" });
    const box = el("textarea", { cls: "field-input feedback-box", rows: 12, id: "feedback-review", "aria-label": "Issue text",
      "data-focus": "feedback-review" });
    title.value = review.title;
    box.value = review.text;
    const revised = () => {
      review.title = title.value;
      review.text = box.value;
      review.asked = false;
      if (sent) sent.hidden = true;
    };
    title.addEventListener("input", revised);
    box.addEventListener("input", revised);
    const sent = el("div", { hidden: !review.asked },
      el("p", { text: "Did you send it?" }),
      el("div", { cls: "btn-row" },
        actionBtn("Yes, take them off the list", "", () => feedbackAction(
          () => recordApi().feedback_remove(review.notes),
          res => {
            feedbackReview = null;
            feedbackSelected.clear();
            if (res.kept_changed) showToast("A note changed and stayed on the list.", "warn");
          }, true)),
        actionBtn("Not yet", "", () => { review.asked = false; draw("feedback-review"); })));
    const copied = () => {
      review.asked = true;
      sent.hidden = false;
      return Promise.resolve(box.value);
    };
    return el("div", { cls: "card" },
      el("h2", { text: "Review your feedback" }),
      el("p", { text: "Anyone can read this on GitHub. Check it for anything private." }),
      el("label", { cls: "field-label", for: "feedback-title", text: "Title" }), title,
      el("label", { cls: "field-label", for: "feedback-review", text: "Text" }), box,
      review.prefilled ? null : el("p", { text: "Paste the title and text into the GitHub form." }),
      el("div", { cls: "btn-row" },
        actionBtn("Open on GitHub", "", () => {
          const [heading, body] = [title.value, box.value];
          feedbackAction(() => recordApi().feedback_open_draft(review.kind, heading, body), res => {
            review.prefilled = res.prefilled;
            review.asked = review.title === heading && review.text === body;
          });
        }, "go"),
        copyButton(copied, "Copy the text") || actionBtn("Copy the text", "", () => {
          copied();
          box.select();
          showToast("Use your copy shortcut to copy the selected text.", "warn");
        }),
        actionBtn("Back to the list", "", () => { feedbackReview = null; draw(); })),
      sent);
  }

  function drawFeedback() {
    const top = el("div", { cls: "top" }, el("h1", { text: "Feedback" }));
    if (feedbackReview) return [top, el("div", { cls: "body" },
      el("div", { cls: "page" }, feedbackReviewCard()))];

    const selected = () => feedbackNotes.filter(note => feedbackSelected.has(note.id));
    const send = actionBtn("Send selected", "", () => {
      const notes = selected();
      feedbackAction(() => recordApi().feedback_draft(notes),
        res => { feedbackReview = { ...res, notes }; }, false, "feedback-review");
    }, "go", {}, () => feedbackSelected.size > 0);
    const selectAll = el("input", { type: "checkbox", id: "feedback-all", disabled: !feedbackNotes.length });
    const checks = [];
    const updateSelection = () => {
      selectAll.checked = Boolean(feedbackNotes.length && selected().length === feedbackNotes.length);
      selectAll.indeterminate = !selectAll.checked && feedbackSelected.size > 0;
      updateAvailability(send);
    };
    selectAll.addEventListener("change", () => {
      feedbackSelected.clear();
      for (const [note, check] of checks) {
        check.checked = selectAll.checked;
        if (check.checked) feedbackSelected.add(note.id);
      }
      updateSelection();
    });
    const rows = feedbackNotes.map((note, i) => {
      const check = el("input", { type: "checkbox", "aria-label": "Select note " + (i + 1) });
      check.checked = feedbackSelected.has(note.id);
      check.addEventListener("change", () => {
        if (check.checked) feedbackSelected.add(note.id);
        else feedbackSelected.delete(note.id);
        updateSelection();
      });
      checks.push([note, check]);
      return el("div", { cls: "card feedback-item" },
        el("div", { cls: "btn-row" }, check,
          el("span", { text: (note.kind === "problem" ? "Problem" : "Idea") + " · " +
            (note.by ? assistantName(note.by) : "You") + (note.where ? " · " + note.where : "") }),
          el("span", { cls: "grow" }),
          actionBtn("Edit", "", () => { feedbackEdit = { original: note, draft: { ...note } }; draw("feedback-edit"); }, "sm"),
          actionBtn("Remove", "", () => feedbackAction(() => recordApi().feedback_remove([note]), res => {
            if (res.kept_changed) showToast("This note changed and stayed on the list.", "warn");
            if (feedbackEdit?.original.id === note.id) feedbackEdit = null;
          }, true), "sm")),
        feedbackEdit?.original.id === note.id ? feedbackForm(feedbackEdit.draft, feedbackEdit.original) :
          el("div", { cls: "feedback-note", text: note.text }));
    });
    updateSelection();
    const list = el("div", {}, el("h2", { text: "Feedback list" }),
      feedbackError ? el("p", { role: "status", text: feedbackError }) : null,
      feedbackNotes.length ? el("div", { cls: "btn-row" }, el("label", {}, selectAll, " Select all"), send) :
        el("p", { text: "No feedback notes yet." }), ...rows);
    return [top, el("div", { cls: "body" },
      el("div", { cls: "page" }, el("div", { cls: "card" },
        el("p", { cls: "muted", text: "Write down what bothers you or what you miss, when you notice it. You can also tell a connected assistant, and it adds that to this list. The list stays on this computer until you send something." }),
        feedbackForm(feedbackDraft)), list))];
  }

  // --------------------------------------------------------------------------
  // View: Help and support
  // --------------------------------------------------------------------------

  function drawHelp() {
    const ws = (STATE && STATE.workspace) || {};
    const top = el("div", { cls: "top" },
      el("h1", { text: "Help and support" })
    );

    const supOut = el("pre", { id: "support-output", cls: "code-out", text: supportOutput });
    const details = el("details", { cls: "card-details" }, el("summary", { text: "Details" }), supOut);
    const showReport = el("button", { cls: "btn", type: "button", id: "support-show", hidden: !supportReady, on: async () => {
      const res = await recordApi().support_show();
      if (res.status !== "ok") showToast(res.message, "err");
    } }, "Show the file");

    const feedback = (kind, label) => el("button", { cls: "btn", type: "button", on: async () => {
      const res = await recordApi().feedback_open(kind);
      if (res.status !== "ok") showToast(res.message, "err");
    } }, label);

    const page = el("div", { cls: "page" },
      el("div", { cls: "card" },
        el("h2", { text: "Your AIKB" }),
        el("div", { cls: "kv-list" },
          el("div", { cls: "kv-key", text: "Folder" }),
          el("div", { cls: "kv-val" }, ws.workspace_dir || "", " ",
            el("a", {href: "#your-aikb-folder", on: e => {
              e.preventDefault();
              goView("set");
              $("your-aikb-folder")?.focus();
            }}, "Folder settings")),
          el("div", { cls: "kv-key", text: "Its ID" }),
          el("div", { cls: "kv-val", text: ws.workspace_id || "" }),
          el("div", { cls: "kv-key", text: "Memories" }),
          el("div", { cls: "kv-val", text: String(records.active_count || 0) + (records.needs_review ? " (" + records.needs_review + " to review)" : "") }),
          el("div", { cls: "kv-key", text: "History" }),
          el("div", { cls: "kv-val", text: ws.history_healthy ? "OK" : "Needs attention" }),
          el("div", { cls: "kv-key", text: "Assistant suggestions" }),
          el("div", { cls: "kv-val", text: ws.capture_paused ? "Paused" : "Active" }),
          el("div", { cls: "kv-key", text: "Version" }),
          el("div", { cls: "kv-val", text: (STATE && STATE.version) || "" })
        ),
        drawUpdate()
      ),
      el("div", { cls: "card" },
        el("h2", { text: "Send feedback" }),
        el("p", { cls: "muted", text: "Opens a form on GitHub in your browser. For a problem, the link gives GitHub your AIKB version and kind of computer. Nothing is posted until you submit the form. After that anyone can read it, so leave out anything private. You need a GitHub account." }),
        el("div", { cls: "btn-row" }, feedback("problem", "Report a problem"), feedback("idea", "Suggest an idea"))
      ),
      el("div", { cls: "card" },
        el("h2", { text: "Report about your setup" }),
        el("p", { cls: "muted", text: "AIKB can write a small file with its version, your system and what it checked. It holds none of your memories, notes or sign-ins. It does list your assistants and the scopes they may see. Nothing is sent: you decide who gets it. You can attach the file to the form above." }),
        el("div", { cls: "btn-row" },
          el("button", { cls: "btn go", type: "button", on: async () => {
            const res = await recordApi().export_support_bundle();
            const fine = res.status === "ok" && (res.verified || {}).safe_to_share;
            supportOutput = JSON.stringify(Object.assign({}, res, res.archive_path ? { archive_path: res.archive_path.split(/[\\/]/).pop() } : {}), null, 2);  // the folder names the person
            supOut.textContent = supportOutput;
            showToast(fine ? "Report made. It holds no memories, notes or sign-ins." : "AIKB could not make a report that is safe to share.", fine ? "ok" : "err");
            supportReady = fine;
            showReport.hidden = !fine;
          } }, "Make a report"),
          showReport,
          el("button", { cls: "btn", type: "button", on: async () => {
            supportOutput = JSON.stringify(await recordApi().preview_support_bundle(), null, 2);
            supOut.textContent = supportOutput;
            details.open = true;
          } }, "See what goes in")
        ),
        details
      ),
      el("div", { cls: "card" },
        el("h2", { text: "Keyboard shortcuts" }),
        el("div", { cls: "kv-list" },
          el("div", { cls: "kv-key", text: "Inbox" }),
          el("div", { cls: "kv-val", text: keyList(["approve", "edit", "reject", "later", "next", "prev", "undo"]) }),
          el("div", { cls: "kv-key", text: "Memories" }),
          el("div", { cls: "kv-val", text: keyList(["search", "next", "prev", "open", "add", "edit", "labels"]) + " · Esc Back · " + SAVE_KEYS + " Save" }),
          el("div", { cls: "kv-key", text: "Everywhere" }),
          el("div", { cls: "kv-val", text: keyList(["back", "forward"]) + ". Choose your own keys in Settings." })
        )
      )
    );

    return [top, el("div", { cls: "body" }, page)];
  }

  // --------------------------------------------------------------------------
  // View: Messages (_runtime/im/)
  // --------------------------------------------------------------------------

  function clearMessageSelection() {
    msgSelected = null;
  }

  function leaveMessageSelection() {
    clearMessageSelection();
    draw("msg-select");
  }

  function changeMessageBox(box) {
    if (msgBox === box) return;
    msgBox = box;
    msgList = { items: [], ids: [], total: 0 };
    msgAt = 0;
    clearMessageSelection();
  }

  async function changeMessages(action, ids) {
    if (busy) return;
    const api = recordApi();
    const box = msgBox;
    const count = ids === null ? msgList.total : ids.length;
    if (!count) return;
    startAction();
    try {
      if (action === "delete" && !await recordConfirm(
        "Remove for good?",
        "Remove " + count + (count === 1 ? " message" : " messages") + " for good? Copies stay in the history and in backups.",
        "Remove for good"
      )) return;
      const res = action === "archive" ? await api.messages_archive_many(box, ids)
        : action === "delete" ? await api.messages_delete_many(ids, box)
        : await api.messages_mark(box, ids, action === "read");
      if (!res || res.status !== "ok") {
        showToast((res && res.message) || "Could not change messages.", "err");
        return;
      }
      if (action === "archive" || action === "delete") {
        if (box === msgBox) clearMessageSelection();
        showToast(res.count + (action === "archive" ? " archived" : " removed"), "ok", undefined,
          res.undo_token ? { label: "Undo", onClick: () => undoArchiveMessage(res.undo_token) } : null);
      }
      await loadMessagesView(false, msgSelected ? "msg-done" : undefined);
    } catch (_) {
      showToast("Could not change messages.", "err");
    } finally {
      release();
    }
  }

  async function loadMessagesView(append, focusTarget) {
    const api = recordApi();
    if (!api || typeof api.messages_overview !== "function") return;
    const req = ++msgReqId;
    try {
      const ov = await api.messages_overview();
      if (req !== msgReqId) return;
      if (!ov || ov.status !== "ok") {
        showToast((ov && ov.message) || "Could not load messages.", "err");
        return;
      }
      msgMeta = {
        available: Boolean(ov.available),
        owner_unread: ov.owner_unread || 0,
        boxes: ov.boxes || [],
      };
      if (!msgMeta.available) {
        msgList = { items: [], total: 0, unread: 0, damaged: 0, has_more: false, label: "" };
        clearMessageSelection();
        openMsg = null;
        draw(focusTarget);
        return;
      }
      const boxKeys = msgMeta.boxes.map(b => b.key);
      if (!msgBox || !boxKeys.includes(msgBox)) {
        changeMessageBox(boxKeys.includes("owner") ? "owner" : (boxKeys[0] || "broadcast"));
        if (view === "msg") rememberLocation(false, true);
      }
      const loaded = msgList.items.length;
      const limit = append ? loaded + 100 : msgSelected ? Math.max(100, loaded) : 100;
      const res = await api.messages_list(msgBox, Math.min(limit, 500), 0, sorts.msg.value);
      if (req !== msgReqId) return;
      if (!res || res.status !== "ok") {
        showToast((res && res.message) || "Could not load messages.", "err");
        return;
      }
      while (res.has_more && res.items.length < limit) {
        const page = await api.messages_list(msgBox, Math.min(500, limit - res.items.length), res.items.length, sorts.msg.value);
        if (req !== msgReqId) return;
        if (page?.status !== "ok" || !page.items.length) break;
        res.items.push(...page.items);
        res.has_more = page.has_more;
      }
      msgList = res;
      if (msgSelected?.rows.size) {
        const present = new Set(res.ids || []);
        for (const id of msgSelected.rows.keys()) if (!present.has(id)) msgSelected.rows.delete(id);
        if (!present.has(msgSelected.anchor)) msgSelected.anchor = null;
      }
      msgAt = Math.min(msgAt, Math.max(0, res.items.length - 1));
      if (openMsg) {
        openMsg = (msgList.items || []).find(m => m.id === openMsg.id) || openMsg;
      }
      const focused = document.activeElement;
      draw(focusTarget || focused?.dataset.focus);
      if (!focusTarget && focused?.classList.contains("msg-check")) {
        [...document.querySelectorAll(".msg-check")].find(input => input.value === focused.value)?.focus();
      }
    } catch (_) {
      if (req === msgReqId) showToast("Could not load messages.", "err");
    }
  }

  async function sendNewMessage() {
    if (busy) return;
    const toSel = $("msg-to");
    const toOther = $("msg-to-other");
    const subjEl = $("msg-subject");
    const bodyEl = $("msg-body");
    if (!toSel || !subjEl || !bodyEl) return;
    const toVal = toSel.value === "__other__" ? (toOther ? toOther.value.trim() : "") : toSel.value;
    const subject = subjEl.value.trim();
    const body = bodyEl.value;
    if (!toVal) {
      showToast("Choose who to message.", "err");
      (toSel.value === "__other__" && toOther ? toOther : toSel).focus();
      return;
    }
    if (!subject) {
      showToast("Write a subject first.", "err");
      subjEl.focus();
      return;
    }
    startAction();
    try {
      let res = await recordApi().messages_send(toVal, subject, body, false);
      if (res && res.status === "confirm") {
        const ok = await recordConfirm(
          "Review before sending",
          (res.reasons || [res.message]).map(recordReason).join("\n"),
          "Send"
        );
        if (!ok) return;
        res = await recordApi().messages_send(toVal, subject, body, true);
      }
      if (!res || res.status !== "ok") {
        showToast((res && res.message) || "Could not send message.", "err");
        return;
      }
      composingMsg = false;
      msgDraft = null;
      changeMessageBox(res.box || msgBox);
      showToast("Message sent.", "ok");
      await loadMessagesView(false, "primary");
    } catch (_) {
      showToast("Could not send message.", "err");
    } finally {
      release();
    }
  }

  async function archiveMessage(target) {
    if (!target || target.archived || busy) return;
    startAction();
    try {
      const res = await recordApi().messages_archive(target.box, target.id);
      if (!res || res.status !== "ok") {
        showToast((res && res.message) || "Could not archive message.", "err");
        return;
      }
      if (openMsg === target) openMsg = null;
      const undoToken = res.undo_token;
      showToast("Message archived.", "ok", undefined, undoToken ? {
        label: "Undo",
        onClick: () => undoArchiveMessage(undoToken),
      } : null);
      await loadMessagesView(false, "list-row");
    } catch (_) {
      showToast("Could not archive message.", "err");
    } finally {
      release();
    }
  }

  async function undoArchiveMessage(token) {
    if (!token) return;
    while (busy) await new Promise(r => setTimeout(r, 50));  // the list may still be loading: the click counts
    startAction();
    try {
      const res = await recordApi().messages_unarchive(token);
      if (!res || res.status !== "ok") {
        showToast((res && res.message) || "Could not restore message.", "err");
        return;
      }
      showToast("Message restored.", "ok");
      await loadMessagesView(false);
    } catch (_) {
      showToast("Could not restore message.", "err");
    } finally {
      release();
    }
  }

  function drawComposeMessage() {
    const agentBoxes = (msgMeta.boxes || []).filter(b => b.kind === "inbox" && b.key !== "owner");
    const toSel = el("select", { id: "msg-to", cls: "field-select", "aria-label": "To" });
    const open = msgDraft && !msgDraft.to && !msgDraft.other;  // handed over from a report: nobody is chosen yet
    if (open) toSel.add(new Option("Choose who gets it", ""));
    for (const b of agentBoxes) {
      toSel.add(new Option(b.label, b.label));
    }
    toSel.add(new Option("Everyone", "broadcast"));
    toSel.add(new Option("Other agent…", "__other__"));

    const currentBoxObj = (msgMeta.boxes || []).find(b => b.key === msgBox);
    const known = name => [...toSel.options].some(o => o.value === name);
    const startTo = msgDraft ? msgDraft.to : currentBoxObj && currentBoxObj.label;
    toSel.value = open ? "" : known(startTo) ? startTo : startTo && msgDraft ? "__other__" : agentBoxes.length ? agentBoxes[0].label : "broadcast";

    const toOther = el("input", {
      id: "msg-to-other",
      cls: "field-input",
      type: "text",
      placeholder: "Agent name",
      "aria-label": "Agent name",
      hidden: toSel.value !== "__other__",
      value: msgDraft ? msgDraft.other || (known(startTo) ? "" : startTo || "") : "",
    });
    toSel.addEventListener("change", () => {
      toOther.hidden = toSel.value !== "__other__";
      if (!toOther.hidden) toOther.focus();
    });

    const subjInput = el("input", {
      id: "msg-subject",
      cls: "field-input",
      type: "text",
      placeholder: "Short summary",
      "aria-label": "Subject",
    });
    const bodyTa = el("textarea", {
      id: "msg-body",
      cls: "say short",
      placeholder: "Write your message",
      "aria-label": "Message text",
    });

    subjInput.value = msgDraft ? msgDraft.subject : "";
    bodyTa.value = msgDraft ? msgDraft.body : "";
    const keep = () => { msgDraft = { to: toSel.value, other: toOther.value, subject: subjInput.value, body: bodyTa.value }; };
    for (const field of [toSel, toOther, subjInput, bodyTa]) field.addEventListener("input", keep);
    setTimeout(() => { (subjInput.value ? bodyTa : subjInput).focus(); }, 0);

    const top = el("div", { cls: "top" },
      el("button", {
        cls: "ic",
        type: "button",
        "data-focus": "back",
        on: () => leaveEditAndRun(() => { composingMsg = false; draw("primary"); }),
      }, iconSvg("back"), "Messages", el("kbd", { cls: "hide", text: "Esc" })),
      el("span", { cls: "g", text: "New message" }),
      el("div", { cls: "sp" }),
      actionBtn("Cancel", "", () => leaveEditAndRun(() => { composingMsg = false; draw("primary"); }), "", { disabled: false }),
      actionBtn("Send", SAVE_KEYS, sendNewMessage, "go")
    );

    const readBox = el("div", { cls: "read" },
      el("div", { cls: "compose-bar" },
        el("label", { for: "msg-to", text: "To" }),
        toSel,
        toOther,
        el("span", { cls: "muted", text: "They see it as sent by \u201cOwner\u201d." })
      ),
      el("label", { cls: "field-label", for: "msg-subject", text: "Subject" }),
      subjInput,
      el("label", { cls: "field-label", for: "msg-body", text: "Message" }),
      bodyTa
    );

    return [top, el("div", { cls: "body" }, readBox)];
  }

  function openMessage(m) {
    openMsg = m;
    if (m.box === "owner" && m.unread && !m.archived && m.id) {
      m.unread = false;
      msgList.unread = Math.max(0, (msgList.unread || 0) - 1);
      msgMeta.owner_unread = Math.max(0, (msgMeta.owner_unread || 0) - 1);
      for (const b of msgMeta.boxes) if (b.key === "owner") b.unread = msgMeta.owner_unread;
      Promise.resolve(recordApi().messages_read(m.id)).catch(() => {});
    }
    draw("back");
  }

  function replyTo(m) {
    const subject = m.summary || "";
    msgDraft = { to: m.from, other: "", subject: /^re:/i.test(subject) ? subject : "Re: " + subject, body: "" };
    openMsg = null;
    composingMsg = true;
    draw();
  }

  function drawOpenMessage() {
    const m = openMsg;
    const boxObj = (msgMeta.boxes || []).find(b => b.key === msgBox);
    const backLabel = (boxObj && boxObj.label) || "Messages";
    const metaParts = [
      "From " + (m.from === "Owner" ? "you" : m.from || "Unknown"),
      "To " + (m.to === "broadcast" ? "everyone" : m.to === "Owner" ? "you" : (m.to || backLabel)),
    ];
    if (m.ts_utc) metaParts.push(recordDate(m.ts_utc));
    if (m.severity && m.severity !== "info") metaParts.push(m.severity);
    if (m.repo) metaParts.push(m.repo);
    if (m.scope) metaParts.push(m.scope);

    const top = el("div", { cls: "top" },
      el("button", {
        cls: "ic",
        type: "button",
        "data-focus": "back",
        on: () => { openMsg = null; draw("list-row"); },
      }, iconSvg("back"), backLabel, el("kbd", { cls: "hide", text: "Esc" })),
      el("span", { cls: "g", text: m.from || "" }),
      el("div", { cls: "sp" }),
      wideToggleBtn(),
      m.from && m.from !== "Owner" ? actionBtn("Reply", "", () => replyTo(m)) : null,
      !m.archived ? actionBtn("Archive", "", () => archiveMessage(m), "", { "data-focus": "primary" }) : null
    );

    const readBox = el("div", { cls: "read" },
      el("h2", { cls: "msg-subject", text: m.summary || "(No subject)" }),
      el("div", { cls: "msg-meta" },
        el("span", { cls: "muted", text: metaParts.join(" · ") }),
        m.unread ? el("span", { cls: "pill ok", text: "Not read yet" }) : null
      ),
      el("div", { cls: "say msg-body", text: m.body || "" }),
      m.cut ? el("p", { cls: "muted", text: "This message is very long. AIKB shows only the beginning." }) : null,
      (m.links && m.links.length)
        ? el("div", { cls: "card msg-links" },
            el("div", { cls: "setting-title", text: "Links" }),
            ...m.links.map(lnk => el("div", { cls: "setting-desc msg-link-line", text: lnk }))
          )
        : null
    );

    return [top, el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "msg" }, readBox)];
  }

  function drawMessagesList() {
    const boxes = msgMeta.boxes || [];
    const items = msgList.items || [];
    const activeBox = boxes.find(b => b.key === msgBox);
    const countLabel = activeBox && activeBox.kind === "archive"
      ? String(msgList.total || 0) + " archived"
      : (msgList.unread > 0
          ? String(msgList.unread) + " unread"
          : String(msgList.total || 0) + (msgList.total === 1 ? " message" : " messages"));

    const sort = sortControl("msg", () => {
      if (msgSelected) msgSelected.anchor = null;
      loadMessagesView(false, "msg-sort");
    });

    const top = el("div", { cls: "top msg-top" },
      el("h1", { text: "Messages" }),
      msgMeta.available ? el("span", { cls: "g", text: countLabel }) : null,
      el("div", { cls: "sp" }),
      msgMeta.available ? sort : null,
      !msgSelected && msgBox === "owner" && msgList.unread > 0
        ? el("button", { cls: "btn", type: "button", on: () => changeMessages("read", null) }, "Mark all as read") : null,
      msgMeta.available && !msgSelected ? el("button", {
        cls: "btn", type: "button", "data-focus": "msg-select", disabled: !msgList.total,
        on: () => { msgSelected = newSelection(); draw("msg-select-all"); },
      }, "Select") : null,
      el("button", {
        cls: "ic",
        type: "button",
        title: "Check for new messages",
        on: () => loadMessagesView(false),
      }, iconSvg("refresh"), el("span", { cls: "hide", text: "Refresh" })),
      el("button", {
        cls: "btn go",
        type: "button",
        "data-focus": "primary",
        on: () => { composingMsg = true; draw(); },
      }, iconSvg("plus"), "New message")
    );

    if (!msgMeta.available) {
      return [top, el("div", { cls: "body" },
        el("div", { cls: "empty" },
          el("div", { cls: "empty-inner" },
            el("p", { text: "No messages folder was found in this AIKB." })
          )
        )
      )];
    }

    const boxNav = el("nav", { cls: "msg-boxes", "aria-label": "Inboxes" },
      ...boxes.map(b => {
        const badge = b.kind === "archive" ? b.total : b.unread;
        return el("button", {
          cls: "msg-box-btn" + (b.key === msgBox ? " on" : ""),
          type: "button",
          "aria-current": b.key === msgBox ? "true" : null,
          on: () => {
            if (msgBox === b.key) return;
            changeMessageBox(b.key);
            openMsg = null;
            draw();
            loadMessagesView(false);
          },
        },
          el("span", { cls: "msg-box-name", text: b.label }),
          badge > 0 ? el("span", { cls: "pill" + (b.kind !== "archive" ? " ok" : ""), text: String(badge) }) : null
        );
      })
    );

    const paneChildren = [];
    const selection = msgSelected && selectionControls(msgSelected, items.filter(m => m.id).map(m => [m.id, m.id]),
      [
        ...(msgBox === "owner" ? [["Mark read", ids => changeMessages("read", ids)], ["Mark unread", ids => changeMessages("unread", ids)]] : []),
        msgBox === "archive" ? ["Remove for good", ids => changeMessages("delete", ids)] : ["Archive", ids => changeMessages("archive", ids)],
      ], leaveMessageSelection, () => (msgList.ids || []).map(id => [id, id]), "msg");
    if (selection) paneChildren.push(selection.bar);
    if (msgList.damaged > 0) {
      paneChildren.push(el("div", {
        cls: "banner warn msg-damaged",
        text: msgList.damaged === 1
          ? "1 damaged line could not be read and was left in the file."
          : String(msgList.damaged) + " damaged lines could not be read and were left in the file.",
      }));
    }

    if (!items.length) {
      paneChildren.push(el("div", { cls: "empty" },
        el("div", { cls: "empty-inner" },
          el("p", { text: "No messages here." })
        )
      ));
    } else {
      items.forEach((m, i) => {
        const row = el("button", {
          cls: "row" + (i === msgAt ? " on" : "") + (m.unread ? " msg-unread" : ""),
          type: "button",
          on: () => {
            msgAt = i;
            openMessage(m);
          },
        },
          m.unread ? el("span", { cls: "msg-dot", "aria-hidden": "true" }) : el("span", { cls: "msg-dot-pad", "aria-hidden": "true" }),
          m.unread ? el("span", { cls: "sr-only", text: "Unread. " }) : null,
          el("span", { cls: "msg-from", text: m.from === "Owner" ? "You" : m.from || "Unknown" }),
          el("span", { cls: "row-text", text: m.summary || "(No subject)" }),
          el("small", { text: m.ts_utc ? recordDate(m.ts_utc) : "" })
        );
        const check = selection?.checkbox(m.id, m.summary || "message");
        const item = check ? el("div", { cls: "msg-select-row" }, el("label", {}, check), row) : row;
        paneChildren.push(rowActions(item, () => [
          ["Open", () => row.click()], copyTextAction(m.body),
          m.from && m.from !== "Owner" && ["Reply", () => replyTo(m)],
          !m.archived ? ["Archive", () => archiveMessage(m)] : m.id && ["Remove for good", () => changeMessages("delete", [m.id])],
        ], selection, m.id, row));
      });
      if (msgList.has_more) {
        paneChildren.push(el("div", { cls: "list-footer" },
          el("button", {
            cls: "btn",
            type: "button",
            on: () => loadMessagesView(true),
          }, "Show more"),
          el("span", { cls: "muted", text: "Showing " + items.length + " of " + msgList.total })
        ));
      }
    }

    const layout = el("div", { cls: "msg-layout" },
      boxNav,
      el("div", { cls: "msg-pane", role: "region", "aria-label": (activeBox && activeBox.label) || "Messages" }, ...paneChildren)
    );

    return [top, el("div", { cls: "body msg-body-wrap" }, layout)];
  }

  function drawMessages() {
    if (composingMsg) return drawComposeMessage();
    if (openMsg) return drawOpenMessage();
    return drawMessagesList();
  }

  // --------------------------------------------------------------------------
  // View: Mind Meld (_runtime/meld/)
  // --------------------------------------------------------------------------

  async function loadMeld(focusTarget) {
    const req = ++meldReqId;
    let got = null;
    try { got = await recordApi().meld_overview(); } catch (_) {}
    if (req !== meldReqId || view !== "meld") return;
    if (got && got.status === "ok") meld = got;
    else showToast((got && got.message) || "Could not load Mind Meld. Try again.", "err");
    drawMeldAgain(focusTarget);
    let live = null;
    try { live = await recordApi().meld_live_sessions(); } catch (_) {}
    if (req !== meldReqId || view !== "meld" || !live || live.status !== "ok") return;
    const changed = JSON.stringify(live.live_sessions) !== JSON.stringify(meldLive);
    meldLive = live.live_sessions;
    if (changed) drawMeldAgain();
  }

  // While the page is on the screen it follows the sessions. A slow look, with many long sessions, makes the next one wait longer.
  let meldDrawn = 0;
  async function watchMeld() {
    const free = () => view === "meld" && meld && !document.hidden && calm();
    let took = 0;
    if (free()) {
      const req = meldReqId, start = Date.now();
      const [now, live] = await Promise.all([recordApi().meld_overview(), recordApi().meld_live_sessions()]).catch(() => []);
      took = Date.now() - start;
      if (now?.status === "ok" && live?.status === "ok" && req === meldReqId && free()) {
        const changed = JSON.stringify([now, live.live_sessions]) !== JSON.stringify([meld, meldLive]);
        meld = now;
        meldLive = live.live_sessions;
        if (changed || Date.now() - meldDrawn > 60000) drawMeldAgain();  // each minute, for "5 min ago"
      }
    }
    setTimeout(watchMeld, Math.max(4000, took * 10));
  }

  // The window looks again by itself, so what is open stays open, and the keyboard stays where it was.
  function drawMeldAgain(focusTarget) {
    meldDrawn = Date.now();
    const open = new Set([...mainEl.querySelectorAll("details[open][data-key]")].map(d => d.dataset.key));
    const at = focusTarget || !mainEl.contains(document.activeElement) ? null : document.activeElement;
    const box = at && at.closest("[data-key]");
    const all = b => [...b.querySelectorAll("button, summary")];
    const nth = box ? all(box).indexOf(at) : -1;
    const top = mainEl.querySelector(".body") ? mainEl.querySelector(".body").scrollTop : 0;
    draw(focusTarget || (at && !box ? "primary" : undefined));
    const keyed = [...mainEl.querySelectorAll("[data-key]")];
    for (const d of keyed) if (d.tagName === "DETAILS" && open.has(d.dataset.key)) d.open = true;
    if (mainEl.querySelector(".body")) mainEl.querySelector(".body").scrollTop = top;
    if (box) {
      const again = keyed.find(d => d.dataset.key === box.dataset.key);
      if (again && all(again)[nth]) all(again)[nth].focus();
      else restoreFocus("primary");
    }
  }

  function ago(iso) {
    const min = Math.floor((Date.now() - new Date(iso)) / 60000);
    if (!(min >= 1)) return "just now";
    if (min < 60) return min + " min ago";
    if (min < 24 * 60) return Math.floor(min / 60) + (min < 120 ? " hour ago" : " hours ago");
    return recordDate(iso);
  }

  const MELD_STATE = { working: ["Working", " ok"], blocked: ["Blocked", " warn"], "wrapped up": ["Wrapped up", ""] };

  function meldPill(state) {
    const [label, kind] = MELD_STATE[state] || [state, ""];
    return el("span", { cls: "pill" + kind, text: label });
  }

  async function deleteReport(r) {
    if (!await recordConfirm("Delete this report?", "Assistants no longer see it. If you use Sync, it stays in the history of your repository and in backups.", "Delete")) return;
    const res = await recordApi().meld_delete(r.id);
    if (res.status !== "ok") showToast(res.message || "The report was not deleted. Try again.", "err");
    await loadMeld("primary");
  }

  function meldReport(r) {
    const part = (label, text) => text ? el("div", { cls: "meld-part" }, el("span", { cls: "muted", text: label }), el("p", { text })) : null;
    return el("div", { cls: "meld-report", "data-key": "report " + r.id },
      el("p", { cls: "meld-line", text: r.summary }),
      part("Open", r.open),
      part("Next step", r.next_step),
      el("div", { cls: "meld-foot" },
        el("span", { cls: scopeDotClass(r.scope), "aria-hidden": "true" }),
        el("span", { cls: "muted", text: recordScope(r.scope) }),
        el("div", { cls: "sp" }),
        r.next_step ? el("button", {
          cls: "btn", type: "button",
          on: () => {
            const line = "Next step: " + r.summary;
            msgDraft = { to: "", other: "", subject: line.length > 200 ? line.slice(0, 199) + "\u2026" : line,
              body: r.next_step + (r.open ? "\n\nOpen: " + r.open : "") + "\n\nFrom the report of " + assistantName(r.assistant) + ", " + recordDate(r.ts_utc) + "." };
            view = "msg"; openMsg = null; composingMsg = true;
            draw();
          },
        }, "Hand over\u2026") : null,
        el("button", { cls: "btn", type: "button", "aria-label": "Delete this report", on: () => deleteReport(r) }, "Delete")
      )
    );
  }

  function meldLiveText(x) {
    const part = (label, text) => text ? el("div", { cls: "meld-part" }, el("span", { cls: "muted", text: label }), el("p", { cls: "meld-said", text })) : null;
    if (x.problem) return el("p", { cls: "muted meld-none", text: x.problem + "." });
    return el("div", {},
      part("Last request", x.request),
      part("Last answer", x.answer),
      part(x.files && x.files.length === 1 ? "Changed file" : "Changed files", (x.files || []).join("\n"))
    );
  }

  function meldHead(assistant, details, pill, when) {
    return el("div", { cls: "meld-head" },
      el("h2", { text: assistantName(assistant) }),
      pill,
      el("div", { cls: "sp" }),
      el("span", { cls: "muted", text: [...details, when].filter(Boolean).join(" \u00b7 ") })
    );
  }

  function drawMeld() {
    const top = el("div", { cls: "top" },
      el("h1", { text: "Mind Meld" }),
      el("span", { cls: "pill ok", title: "This page updates by itself while it is open", text: "Live" }),
      el("div", { cls: "sp" }),
      el("button", { cls: "ic", type: "button", "data-focus": "primary", title: "Look again", on: () => loadMeld("primary") },
        iconSvg("refresh"), el("span", { cls: "hide", text: "Refresh" }))
    );
    if (!meld) return [top, el("div", { cls: "body" }, el("div", { cls: "empty" }, el("p", { text: "Loading\u2026" })))];

    const reports = new Map(); // of each session, the newest first
    for (const r of meld.entries) reports.set(r.session, [...(reports.get(r.session) || []), r]);
    const here = new Map(meld.sessions.map(s => [s.session, s]));
    const day = Date.now() - 24 * 3600 * 1000;
    const now = [], earlier = [];
    // A session of AIKB and a session file share no number, so they are never shown as one: it could put the words of one under
    // the report of another. An open session that says nothing is left out where its file may be shown already, just as recent.
    const hour = Date.now() - 3600 * 1000;
    const live = meldLive || [];
    const files = [...live];
    for (const s of meld.sessions) {
      const list = reports.get(s.session) || [];
      const file = list.length ? -1 : files.findIndex(x => x.app === s.assistant && x.folder && x.folder === s.folder
        && new Date(x.last_activity) > hour && new Date(x.last_activity) >= new Date(s.since));
      if (file >= 0) files.splice(file, 1); // one file stands for one session
      else now.push({ s, list, at: s.last_used });
    }
    const quiet = [];
    for (const x of live) {
      if (new Date(x.last_activity) > hour) now.push({ x, list: [], at: x.last_activity });
      else quiet.push(x);
    }
    for (const [id, list] of reports) {
      if (here.has(id)) continue;
      const elsewhere = list[0].computer !== meld.computer;
      (elsewhere && list[0].state !== "wrapped up" && new Date(list[0].ts_utc) > day ? now : earlier).push({ list, elsewhere, at: list[0].ts_utc });
    }
    const newest = (a, b) => (a.at < b.at ? 1 : -1);
    now.sort(newest); earlier.sort(newest);

    const page = el("div", { cls: "page" });
    if (now.length) {
      page.appendChild(el("div", { cls: "meld-label", text: "Now" }));
      for (const { s, x, list, elsewhere, at } of now) {
        const first = list[0];
        const who = s ? s.assistant : x ? x.app : first.assistant;
        const folder = s ? s.folder : x ? x.folder : "";
        page.appendChild(el("section", { cls: "card meld-card", "aria-label": assistantName(who) },
          meldHead(who, [folder ? "in " + folder : "", elsewhere ? "Another computer, as of the last sync" : ""],
            first ? meldPill(first.state) : el("span", { cls: "pill", text: s ? "Session open" : "Last hour" }), ago(first ? first.ts_utc : at)),
          first ? meldReport(first) : x ? meldLiveText(x) : el("p", { cls: "muted meld-none", text: "No report yet. Ask it to report its progress to AIKB." }),
          list.length > 1 ? el("details", { "data-key": "more " + first.session }, el("summary", { text: list.length === 2 ? "1 earlier report" : (list.length - 1) + " earlier reports" }),
            ...list.slice(1).map(r => el("div", {}, meldHead(r.assistant, [], meldPill(r.state), ago(r.ts_utc)), meldReport(r)))) : null
        ));
      }
    }
    if (quiet.length) {
      page.appendChild(el("div", { cls: "meld-label", text: "Sessions of the last 24 hours on this computer" }));
      page.appendChild(el("div", { cls: "card meld-earlier" }, ...quiet.map(x => el("details", { "data-key": "file " + x.app + " " + x.key },
        el("summary", {},
          el("span", { cls: "msg-from", text: assistantName(x.app) }),
          el("span", { cls: "row-text", text: x.request || x.answer || x.problem || "" }),
          x.folder ? el("span", { cls: "pill", text: x.folder }) : null,
          el("small", { text: ago(x.last_activity) })),
        meldLiveText(x)))));
    }
    if (earlier.length) {
      page.appendChild(el("div", { cls: "meld-label", text: "Earlier reports" }));
      page.appendChild(el("div", { cls: "card meld-earlier" }, ...earlier.flatMap(({ list, elsewhere }) => list.map(r => el("details", { "data-key": "earlier " + r.id },
        el("summary", {},
          el("span", { cls: "msg-from", text: assistantName(r.assistant) }),
          el("span", { cls: "row-text", text: r.summary }),
          meldPill(r.state),
          el("small", { text: ago(r.ts_utc) })),
        elsewhere ? el("p", { cls: "muted", text: "From another computer." }) : null,
        meldReport(r))))));
    }
    if (!now.length && !earlier.length && !quiet.length) {
      page.appendChild(el("p", { cls: "meld-line", text: "AIKB sees no open sessions, and there are no reports yet." }));
    }
    page.appendChild(el("div", { cls: "meld-help" },
      el("p", { cls: "muted", text: "Say this to any connected assistant:" }),
      ...[["Mind meld with Codex", "reads what Codex reported"], ["Where did we leave off?", "finds the last reports"], ["Let\u2019s wrap up", "leaves a report: done, open, next step"]]
        .map(([say, does]) => el("div", { cls: "meld-say" }, el("b", { text: "\u201c" + say + "\u201d" }), el("span", { cls: "muted", text: does }))),
      meld.total > meld.entries.length ? el("p", { cls: "muted", text: "The newest " + meld.entries.length + " of " + meld.total + " reports are shown." }) : null
    ));
    return [top, el("div", { cls: "body" }, page)];
  }

  // --------------------------------------------------------------------------
  // View: History, the copy of what assistants did on this computer
  // --------------------------------------------------------------------------

  const PAST_ABOUT = "AIKB copies the sessions of Claude Code and Codex on this computer: what you asked, what they answered, every command and what came back. The copy is compressed and stays on this computer. Sessions can contain passwords and private files that an assistant read. Assistants cannot open this history through AIKB.";
  const pastFailed = () => ({ status: "error", message: "AIKB cannot read the history now. Try again." });

  function fileSize(bytes) {
    if (bytes < 1e6) return Math.max(1, Math.round(bytes / 1e3)) + " KB";
    return bytes < 1e9 ? Math.round(bytes / 1e6) + " MB" : (bytes / 1e9).toFixed(1) + " GB";
  }

  async function loadPast(append, focusTarget) {
    const mine = ++past.ask;
    const got = await recordApi().history_overview(past.app, past.folder, append && past.list ? past.list.next : 0).catch(pastFailed);
    if (mine !== past.ask || view !== "past") return;
    if (got.status !== "ok") { showToast(got.message, "err"); past.failed = true; }
    else {
      past.failed = false;
      past.list = append ? { ...got, sessions: [...past.list.sessions, ...got.sessions.filter((s) => !past.list.sessions.some((t) => t.id === s.id))] } : got;
    }
    clearTimeout(past.timer);
    if (got.copying) past.timer = setTimeout(() => { if (view === "past" && !past.open && !past.words && past.list.sessions.length <= 100) loadPast(false); }, 3000);
    if (past.open || past.words) return;
    drawPastAgain(focusTarget);
  }

  // Drawn again while the person may be typing or reading the list
  function drawPastAgain(focusTarget) {
    const at = document.activeElement, typing = at && at.id === "past-q" ? [at.selectionStart, at.selectionEnd] : null;
    const id = at && mainEl.contains(at) ? at.id : "";
    const top = mainEl.querySelector(".body") ? mainEl.querySelector(".body").scrollTop : 0;
    draw(focusTarget);
    if (focusTarget) return;
    mainEl.querySelector(".body").scrollTop = top;
    if (id && $(id)) $(id).focus();
    if (typing) $("past-q").setSelectionRange(...typing);
  }

  async function searchPast() {
    const mine = ++past.look;
    past.found = [];
    past.problems = 0;
    past.after = null;
    if (past.words.length < 2) { past.searching = false; drawPastAgain(); return loadPast(false); }
    await goOnSearching(mine);
  }

  async function goOnSearching(mine) {
    const enough = past.found.length + 20;
    past.searching = true;
    do {
      drawPastAgain();
      const got = await recordApi().history_search(past.words, past.after).catch(pastFailed);
      if (mine !== past.look || view !== "past") return;
      if (got.status !== "ok") { showToast(got.message, "err"); past.after = null; break; }
      past.found.push(...got.matches.filter((f) => !past.found.some((g) => g.session.id === f.session.id)));
      past.problems += got.problems;
      past.after = got.next;
      past.done = got.total ? Math.round(100 * got.done / got.total) : 100;
      if (past.open) { past.searching = false; return; }
    } while (past.after && past.found.length < enough);
    past.searching = false;
    drawPastAgain();
  }

  async function openPast(session, at, part) {
    part = part || session.parts[0];
    const key = part.key;
    const mine = ++past.read;
    const got = await recordApi().history_read(key, at || 0, part.version).catch(pastFailed);
    if (mine !== past.read || view !== "past") return;
    if (got.status === "gone") { showToast(got.message, "err"); past.open = null; return loadPast(false, "primary"); }
    const first = !past.open;
    if (first) past.top = mainEl.querySelector(".body") ? mainEl.querySelector(".body").scrollTop : 0;
    past.open = { session, part, key, version: got.version, from: at || 0, items: got.items || [], next: got.next, message: got.status === "ok" ? "" : got.message, done: got.done };
    draw(first ? "back" : undefined);
    mainEl.querySelector(".body").scrollTop = 0;
    if (!first && $("past-part")) $("past-part").focus();
  }

  async function morePast(button) {
    const open = past.open, mine = ++past.read;
    button.disabled = true;
    const got = await recordApi().history_read(open.key, open.next, open.version).catch(pastFailed);
    if (mine !== past.read || past.open !== open || view !== "past") return;
    const box = $("past-items"), more = (got.items || []).map(pastItem);
    open.items.push(...(got.items || []));
    if (got.status === "ok") Object.assign(open, { next: got.next, done: got.done });
    else { open.next = null; open.message = got.message; }
    box.append(...more);
    $("past-end").replaceWith(pastEnd());
    const to = more[0] && more[0].querySelector("summary") || $("past-more") || mainEl.querySelector('[data-focus="back"]');
    if (more[0] && more[0].scrollIntoView) more[0].scrollIntoView({ block: "start" });
    to.focus({ preventScroll: true });
  }

  function closePast() {
    past.read++;
    past.open = null;
    draw();
    mainEl.querySelector(".body").scrollTop = past.top || 0;
    const row = past.row && $("past-row-" + past.row);
    if (row) row.focus({ preventScroll: true });
    if (past.words && past.after && past.found.length < 20) goOnSearching(++past.look);
    if (!past.words) loadPast(false);
  }

  async function deletePast(session) {
    const again = past.list && past.list.on ? " It is not copied again." : "";
    if (!await recordConfirm("Delete this session?", "It is removed from the history of AIKB." + again + " The app that made it may still have its own copy.", "Delete")) return;
    const res = await recordApi().history_delete(session.id).catch(pastFailed);
    if (res.status !== "ok") return showToast(res.message, "err");
    past.found = past.found.filter((f) => f.session.id !== session.id);
    past.look++;  // a search that still runs may bring it back
    past.searching = false;
    showToast("The session is deleted.", "ok");
    if (view !== "past") return;
    if (past.open && past.open.session.id === session.id) { past.open = null; past.read++; }
    if (past.open) return;
    if (past.words) draw("primary");
    await loadPast(false, "primary");
  }

  async function deleteAllPast() {
    if (!await recordConfirm("Delete the whole history?", "Every copied session is removed from AIKB, also those that the apps themselves no longer have. AIKB stops keeping a history until you turn it on again. This cannot be undone.", "Delete all")) return;
    const res = await recordApi().history_delete_all().catch(pastFailed);
    if (res.status !== "ok") showToast(res.message, "err");
    else showToast("The history is deleted.", "ok");
    past.words = ""; past.found = []; past.app = past.folder = ""; past.list = null; past.look++;
    await refreshOverview(false);
    if (view === "past") await loadPast(false, "primary");
  }

  async function switchPast(on) {
    const res = await recordApi().history_switch(on).catch(pastFailed);
    if (res.status !== "ok") showToast(res.message, "err");
    await refreshOverview(false);
    if (view === "past") await loadPast(false, "primary");
  }

  const PAST_KIND = { person: "You", assistant: "", thinking: "Thinking", tool: "Used", output: "Result", files: "Changed files", app: "Added by the app" };

  function pastItem(x) {
    const cut = x.left ? el("p", { cls: "muted", text: x.left.toLocaleString() + " more letters are kept but not shown." }) : null;
    if (x.kind === "person" || x.kind === "assistant") {
      return el("section", { cls: "past-said" + (x.kind === "person" ? " mine" : "") },
        el("div", { cls: "past-who" }, el("b", { text: PAST_KIND[x.kind] || assistantName(past.open.session.app) }), x.when ? el("small", { text: recordDate(x.when) }) : null),
        el("p", { text: x.text }), cut);
    }
    const line = x.text.trim().split("\n", 1)[0].slice(0, 200);
    return el("details", { cls: "past-did" },
      el("summary", {}, el("b", { text: PAST_KIND[x.kind] + (x.tool ? " " + x.tool : "") }), el("span", { cls: "row-text", text: line })),
      el("pre", { text: x.text, tabindex: "0" }), cut);
  }

  function pastEnd() {
    const open = past.open;
    return el("div", { id: "past-end", cls: "past-end" },
      open.message ? el("div", { cls: "banner warn", text: open.message }) : null,
      open.next != null ? el("button", { cls: "btn", id: "past-more", type: "button", on: (e) => morePast(e.currentTarget) }, "Show more") : null,
      open.next != null ? el("span", { cls: "muted", text: open.done + "% of the session" }) : open.message ? null : el("span", { cls: "muted", text: "End of the session" }));
  }

  function drawOpenPast() {
    const open = past.open, s = open.session;
    const top = el("div", { cls: "top" },
      el("button", { cls: "ic", type: "button", "data-focus": "back", "aria-label": "Back to the history", title: "Back (Esc)", on: closePast }, iconSvg("back")),
      el("h1", { text: s.title || "Session" }), el("div", { cls: "sp" }), wideToggleBtn(),
      el("button", { cls: "btn", type: "button", id: "past-delete", on: () => deletePast(s) }, "Delete"));
    let part = null;
    if (s.parts.length > 1) {
      part = el("select", { id: "past-part", cls: "field-select", "aria-label": "Part of this session" });
      s.parts.forEach((p, i) => part.add(new Option((p.label || "The conversation") + (p.earlier ? " (before its app rewrote it)" : ""), String(i), false, p.key === open.key && p.version === open.version)));
      part.addEventListener("change", () => openPast(s, 0, s.parts[Number(part.value)]));
    }
    const page = el("div", { cls: "read past-read" + (wide ? " wide" : "") },
      el("div", { cls: "past-about" },
        el("span", { cls: "muted", text: [assistantName(s.app), s.folder, recordDate(s.changed * 1000), fileSize(s.size)].filter(Boolean).join("  ·  ") }), part),
      open.from ? el("div", { cls: "btn-row" }, el("button", { cls: "btn sm", id: "past-begin", type: "button", on: () => openPast(s, 0, open.part) }, "Read from the beginning")) : null,
      el("div", { id: "past-items" }, ...open.items.map(pastItem)),
      pastEnd());
    return [top, el("div", { cls: "body" }, page)];
  }

  function pastRow(s, text, when, f) {
    return el("button", { cls: "row", type: "button", id: "past-row-" + s.id, on: () => { past.row = s.id; f ? openPast(s, f.at, s.parts.find((p) => p.key === f.key && p.version === f.version)) : openPast(s); } },
      el("span", { cls: "msg-from", text: assistantName(s.app) }),
      el("span", { cls: "row-text", text }),
      s.place ? el("span", { cls: "pill", text: s.place }) : null,
      el("small", { text: when }));
  }

  function pastDay(seconds) {
    const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
    const then = new Date(seconds * 1000), days = Math.round((day(new Date()) - day(then)) / 864e5);
    return days <= 0 ? "Today" : days === 1 ? "Yesterday" : then.toLocaleDateString([], { dateStyle: "long" });
  }

  function drawPast() {
    if (past.open) return drawOpenPast();
    const list = past.list;
    const refresh = el("button", { cls: "ic", type: "button", title: "Refresh", id: "past-refresh", on: () => past.words ? searchPast() : loadPast(false) }, iconSvg("refresh"));
    if (!list) return [el("div", { cls: "top" }, el("h1", { text: "History" }), el("div", { cls: "sp" }), refresh),
      el("div", { cls: "body" }, el("div", { cls: "page" }, el("p", { cls: "muted", role: "status", text: past.failed ? "AIKB cannot read the history now." : "Reading the history…" })))];
    if (!list.total && !list.on) return [el("div", { cls: "top" }, el("h1", { text: "History" })),
      el("div", { cls: "body" }, el("div", { cls: "page" }, el("div", { cls: "card" }, el("h2", { text: "Keep a history of what my assistants did" }), el("p", { cls: "muted", text: PAST_ABOUT }),
        el("div", { cls: "btn-row" }, el("button", { cls: "btn go", id: "past-on", type: "button", "data-focus": "primary", on: () => switchPast(true) }, "Turn on")))))];

    const q = el("input", { id: "past-q", cls: "search-input", type: "search", placeholder: "Search every session", "aria-label": "Search every session" });
    q.value = past.typed;
    q.addEventListener("input", () => {
      past.typed = q.value;
      rememberLocation(true);
      clearTimeout(searchTimer);
      past.look++;  // what still runs belongs to the old words
      searchTimer = setTimeout(() => {
        searchEntry = false;
        past.words = past.typed.trim();
        if (view === "past" && !past.open) searchPast();
      }, 450);
    });
    const choice = (id, label, all, values, name, now, pick) => {
      const box = el("select", { id, cls: "field-select", "aria-label": label });
      box.add(new Option(all, "", false, !now));
      for (const v of values) box.add(new Option(name(v), v, false, v === now));
      box.addEventListener("change", () => { pick(box.value); loadPast(false); });
      return box;
    };
    const short = (f) => f.replace(/[/\\]+$/, "").split(/[/\\]/).pop();
    const twice = (f) => list.folders.filter((g) => short(g) === short(f)).length > 1;
    const top = el("div", { cls: "top" }, el("h1", { text: "History" }), q,
      !past.words && list.apps.length > 1 ? choice("past-app", "App", "All apps", list.apps, assistantName, past.app, (v) => { past.app = v; }) : null,
      !past.words && list.folders.length > 1 ? choice("past-folder", "Folder", "All folders", list.folders, (f) => twice(f) ? f : short(f), past.folder, (v) => { past.folder = v; }) : null,
      el("div", { cls: "sp" }), refresh);
    const body = el("div", { cls: "body" });

    if (past.words.length >= 2) {
      past.found.forEach((f) => body.appendChild(pastRow(f.session, f.excerpt, recordDate(f.when || f.session.changed * 1000), f)));
      const say = past.searching ? "Searching… " + (past.done || 0) + "% done" : past.after ? "" : past.found.length ? "" : "No session has these words.";
      body.appendChild(el("div", { cls: "list-footer" },
        !past.searching && past.after ? el("button", { cls: "btn", id: "past-on-search", type: "button", on: () => goOnSearching(++past.look) }, "Search on") : null,
        el("span", { cls: "muted", role: "status", text: say }),
        past.problems && !past.searching ? el("span", { cls: "muted", text: past.problems === 1 ? "One file could not be read." : past.problems + " files could not be read." }) : null));
      return [top, body];
    }

    const last = list.last || {};
    if (list.on && last.status === "full") body.appendChild(el("div", { cls: "banner warn", text: "AIKB stopped copying because this computer has less than 2 GB of free space. Everything copied so far is safe." }));
    if (!list.on) body.appendChild(el("div", { cls: "banner" }, "AIKB is not adding to this history. ", el("button", { cls: "btn sm", id: "past-on", type: "button", on: () => switchPast(true) }, "Turn on")));
    body.appendChild(el("p", { cls: "muted note-intro", id: "past-state", text: [
      list.total === 1 ? "1 session" : list.total.toLocaleString() + " sessions", fileSize(list.size),
      list.copying ? "copying now…" : list.on && last.at ? "last copied " + ago(last.at) : "",
      last.problems ? (last.problems === 1 ? "1 file" : last.problems + " files") + " could not be copied" : ""].filter(Boolean).join("  ·  ") }));
    let day = "";
    list.sessions.forEach((s) => {
      if (pastDay(s.changed) !== day) { day = pastDay(s.changed); body.appendChild(el("div", { cls: "list-section-head", text: day })); }
      body.appendChild(pastRow(s, s.title || "Session", new Date(s.changed * 1000).toLocaleTimeString([], { timeStyle: "short" })));
    });
    if (!list.sessions.length) body.appendChild(el("div", { cls: "empty" }, el("div", { cls: "empty-inner" }, el("p", { text: list.total ? "No session matches." :
      list.copying ? "Copying your sessions. They show up here one by one." : "No sessions yet. A session is copied when it has been quiet for 15 minutes, or when a lot was added to it." }))));
    if (list.next != null) body.appendChild(el("div", { cls: "list-footer" },
      el("button", { cls: "btn", id: "past-rows", type: "button", on: () => loadPast(true) }, "Show more"),
      el("span", { cls: "muted", text: list.sessions.length + " of " + list.matching.toLocaleString() })));
    if (list.total) body.appendChild(el("details", { cls: "card-details past-all" }, el("summary", { text: "About this history" }),
      el("p", { cls: "muted", text: PAST_ABOUT }),
      /Win/.test(navigator.platform) ? el("p", { cls: "muted", text: "Sessions of assistants that run inside WSL are not copied." }) : null,
      el("div", { cls: "btn-row" },
        list.on ? el("button", { cls: "btn", type: "button", id: "past-off", on: () => switchPast(false) }, "Stop adding to it") : null,
        el("button", { cls: "btn", type: "button", id: "past-delete-all", on: deleteAllPast }, "Delete all\u2026"))));
    return [top, body];
  }

  // --------------------------------------------------------------------------
  // Navigation & Keyboard
  // --------------------------------------------------------------------------

  /** Moves the mark to another row that is on the screen, without drawing thousands of rows again. */
  function markRow(at) {
    const row = mainEl.querySelector('button.row[data-at="' + at + '"]');
    if (!row) return false;
    for (const one of mainEl.querySelectorAll(".row.on")) one.classList.remove("on");
    row.classList.add("on");
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "nearest" });
    return true;
  }

  async function step(delta) {
    const navigation = navigationVersion;
    if (view === "inbox") {
      if (inboxSelected) return;
      const len = (records.inbox || []).length;
      if (!len) return;
      const next = Math.max(0, Math.min(len - 1, inboxAt + delta));
      if (next === inboxAt) return;
      leaveEditAndRun(() => {
        inboxAt = next;
        editing = false;
        shownFact = "";
        draw();
      });
      return;
    }
    if (view === "mem") {
      if (memorySelected || memoryListKey !== memoryKey()) return;
      let list = records.memories || [];
      if (!list.length) return;
      if (openMemory) {
        const idx = list.findIndex(m => m.memory === openMemory.memory);
        const target = (idx < 0 ? 0 : idx) + delta;
        if (target >= list.length && records.next_page != null && !loadingMore) {
          await loadMemories(true, true);
          if (navigation !== navigationVersion) return;
          list = records.memories || [];
        }
        const nextIdx = Math.max(0, Math.min(list.length - 1, target));
        if (nextIdx === idx) return;
        leaveEditAndRun(() => {
          openMemory = list[nextIdx];
          listAt = nextIdx;
          editing = false;
          settlingCustom = null;
          shownFact = "";
          draw("primary");
        });
      } else {
        const target = listAt + delta;
        if (target >= list.length && records.next_page != null && !loadingMore) {
          await loadMemories(true, true);
          if (navigation !== navigationVersion) return;
          list = records.memories || [];
        }
        listAt = Math.max(0, Math.min(list.length - 1, target));
        if (!markRow(listAt)) draw("list-row");
      }
      return;
    }
    if (view === "note") {
      if (noteReview && !openNote) return;
      if (noteList.asked !== notesKey()) return;
      if (openNote && !openNote.listed) return;  // a guide, which is not one of the rows
      let list = noteList.notes;
      if (noteAt + delta >= list.length && noteList.next != null) {
        const open = openNote;
        await loadNotes(true);
        if (navigation !== navigationVersion || view !== "note" || openNote !== open) return;
        list = noteList.notes;
      }
      const at = Math.max(0, Math.min(list.length - 1, noteAt + delta));
      if (!list.length || (at === noteAt && openNote)) return;
      if (openNote) return readNote(list[at], at);
      noteAt = at;
      if (!markRow(at)) draw("list-row");
      return;
    }
    if (view === "msg" && !composingMsg) {
      const list = msgList.items || [];
      if (!list.length) return;
      if (openMsg) {
        const idx = list.findIndex(m => m.id === openMsg.id);
        const nextIdx = Math.max(0, Math.min(list.length - 1, (idx < 0 ? 0 : idx) + delta));
        if (nextIdx === idx) return;
        msgAt = nextIdx;
        openMessage(list[nextIdx]);
      } else {
        msgAt = Math.max(0, Math.min(list.length - 1, msgAt + delta));
        draw("list-row");
      }
    }
  }

  function restoreFocus(target) {
    if (!target) return;
    let node = null;
    if (target === "list-row") {
      node = mainEl.querySelector(".row.on") ||
        mainEl.querySelector('[data-focus="add-btn"]') ||
        mainEl.querySelector("#q, #note-q");
    } else if (target === "edit") {
      node = mainEl.querySelector('[data-focus="edit"]') ||
        mainEl.querySelector('[data-focus="primary"]') ||
        mainEl.querySelector('[data-focus="back"]');
    } else if (target === "add-btn") {
      node = mainEl.querySelector('[data-focus="add-btn"]') ||
        mainEl.querySelector(".row.on") ||
        mainEl.querySelector("#q");
    } else if (target === "back") {
      node = mainEl.querySelector('[data-focus="back"]');
    } else if (target === "primary") {
      node = mainEl.querySelector('[data-focus="primary"]') ||
        mainEl.querySelector('[data-focus="edit"]') ||
        mainEl.querySelector(".choice-card button") ||
        mainEl.querySelector('[data-focus="back"]') ||
        mainEl.querySelector(".row.on") ||
        mainEl.querySelector('[data-focus="add-btn"]');
    }
    node ||= document.querySelector('[data-focus="' + CSS.escape(target) + '"]');
    if (waiting.has(node)) waitingFocus = node;
    if (node && typeof node.focus === "function") {
      try {
        node.focus({ preventScroll: false });
      } catch (_) {
        node.focus();
      }
      if (node.classList && node.classList.contains("row") && node.scrollIntoView) {
        node.scrollIntoView({ block: "nearest" });
      }
    }
  }

  function draw(focusTarget, keepMenu) {
    if (folderRestart) {
      menuEl.inert = true;
      if (!$("close-aikb")) fill(mainEl, el("div", {cls: "body"}, el("div", {cls: "page"},
        el("div", {cls: "card"},
          el("h2", {text: "Your AIKB folder changed"}),
          el("p", {text: folderRestart.path}),
          el("p", {text: folderRestart.message}),
          el("p", {text: "If you start AIKB or an assistant with a --workspace setting, change it there too."}),
          el("button", {cls: "btn go", id: "close-aikb", type: "button", on: () => recordApi().folder_close()}, "Close AIKB")))));
      return;
    }
    if (rowMenu) {
      const originalBody = mainEl.firstChild;
      deferredDraw = () => { if (mainEl.firstChild === originalBody) drawInPlace(); };
      return;
    }
    if (trailAt >= 0) rememberLocation();
    syncMenuSlim();
    if (!keepMenu) {
      if (menuEl.contains(document.activeElement) && document.activeElement.matches(":focus-visible")) drawMenuInPlace();
      else drawMenu();
    }
    let nodes;
    if (view === "inbox") nodes = drawInbox();
    else if (view === "msg") nodes = drawMessages();
    else if (view === "mem" && adding) nodes = drawAddMemory();
    else if (view === "mem" && openMemory) nodes = drawOpenMemory();
    else if (view === "mem") nodes = drawMemoriesList();
    else if (view === "meld") nodes = drawMeld();
    else if (view === "past") nodes = drawPast();
    else if (view === "note") nodes = drawNotes();
    else if (view === "bot") nodes = told ? drawTold() : drawAssistants();
    else if (view === "sync") nodes = drawSync();
    else if (view === "set") nodes = drawSettings();
    else if (view === "feedback") nodes = drawFeedback();
    else nodes = drawHelp();
    const restore = !focusTarget && view === "bot" && !told ? assistantFocus() : null;
    const [top, ...contents] = nodes;
    fill(mainEl, top, sectionHint(), ...contents);
    if (restore) restore();
    if (focusTarget) restoreFocus(focusTarget);
  }

  // Hover / focus menu reveal
  let hoverTimer = null;
  menuEl.addEventListener("mouseenter", () => {
    hoverTimer = setTimeout(() => menuEl.classList.add("open"), 90);
  });
  menuEl.addEventListener("mouseleave", () => {
    clearTimeout(hoverTimer);
    menuEl.classList.remove("open");
  });
  menuEl.addEventListener("focusin", e => {
    if (e.target && e.target.matches && e.target.matches(":focus-visible")) {
      menuEl.classList.add("open");
    }
  });
  menuEl.addEventListener("focusout", e => {
    if (!menuEl.contains(e.relatedTarget)) menuEl.classList.remove("open");
  });

  window.addEventListener("resize", () => {
    if (!editing && !adding && !composingMsg) syncMenuSlim();
  });

  window.addEventListener("focus", () => {
    if (view === "sync" && !syncing) readSyncOverview();  // files may have changed in another program
    if (view === "msg" && !composingMsg && !busy) loadMessagesView(false);
    if (view === "meld" && !busy) loadMeld();
    if (view === "note" && calm()) loadNotesQuietly();  // back from a text editor, perhaps
    catchUp();
    if (view === "mem" && !busy) lookAtFiles();  // back from a text editor, perhaps
  });

  function mouseHistory(event) {
    if (event.button !== 3 && event.button !== 4) return;
    event.preventDefault();
    if (event.type === "mouseup") travelWindow(event.button === 3 ? -1 : 1);
  }
  window.addEventListener("mousedown", mouseHistory);
  window.addEventListener("mouseup", mouseHistory);
  window.addEventListener("auxclick", mouseHistory);

  let wheelAt = -Infinity, wheelDistance = 0, wheelHandled = false, wheelBlocked = false;
  window.addEventListener("wheel", event => {
    if (!macKeys || event.ctrlKey || event.shiftKey) return;
    const now = performance.now();
    if (now - wheelAt > 220) {
      wheelDistance = 0;
      wheelHandled = wheelBlocked = false;
    }
    wheelAt = now;
    if (!wheelDistance && Math.abs(event.deltaY) >= Math.abs(event.deltaX)) wheelBlocked = true;
    if (document.querySelector("dialog[open], .row-menu") || (event.target instanceof Element && event.target.closest("input, textarea, select, [contenteditable]")) ||
        event.composedPath().some(node => node instanceof Element && node.scrollWidth > node.clientWidth &&
          /^(auto|scroll|overlay)$/.test(getComputedStyle(node).overflowX))) wheelBlocked = true;
    if (wheelBlocked || !event.deltaX) return;
    event.preventDefault();
    if (wheelHandled) return;
    wheelDistance += event.deltaX * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? innerWidth : 1);
    if (Math.abs(wheelDistance) < 70) return;
    wheelHandled = true;
    travelWindow(wheelDistance < 0 ? -1 : 1);
  }, { passive: false });

  function isReading() {
    return Boolean(editing || adding || composingMsg || (view === "mem" && openMemory) || (view === "note" && (openNote || noteReview)) || (view === "msg" && openMsg));
  }

  /** The memory of the row with the focus, else of the marked one. Null while the list is still on its way. */
  function rowMemory(target) {
    if (memoryListKey !== memoryKey()) return null;
    const id = target.closest?.(".row")?.dataset.memory;
    return id ? records.memories.find(m => m.memory === id) : (records.memories || [])[listAt];
  }

  const typingIn = target => Boolean(target && (/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) || target.isContentEditable));

  window.addEventListener("keydown", e => {
    if (folderRestart || updateRestarting) return;
    const dialog = $("record-dialog");
    if (dialog && dialog.open) return;
    if (takingKey) return;
    const combo = comboOf(e);
    const action = actionOf.get(combo);
    if ((action === "back" || action === "forward") && (typingIn(e.target) ? /^(cmd\+|alt\+arrow)/.test(combo) && !(macKeys && combo.startsWith("alt+")) : combo.length > 1 || singleKeyShortcuts)) {
      e.preventDefault();
      if (!e.repeat) travelWindow(action === "back" ? -1 : 1);
      return;
    }

    if (e.key === "Escape" && tipTarget) { hideMenuTip(); if (menuEl.contains(e.target)) return; }

    if (e.key === "Escape") {
      const selection = view === "inbox" ? (savedSelected || inboxSelected)
        : view === "mem" ? memorySelected : view === "msg" ? msgSelected : null;
      if (selection?.done && !editing && !adding && !openMemory && !openMsg && !composingMsg) {
        e.preventDefault();
        selection.done();
        return;
      }
      if (editing) {
        leaveEditAndRun(() => {
          editing = false;
          settlingCustom = null;
          draw("edit");
        });
      } else if (adding) {
        leaveEditAndRun(() => {
          adding = false;
          draw("add-btn");
        });
      } else if (openMemory) {
        openMemory = null;
        shownFact = "";
        draw("list-row");
      } else if (view === "past" && past.open) {
        closePast();
      } else if (openNote) {
        closeNote();
      } else if (composingMsg) {
        leaveEditAndRun(() => { composingMsg = false; draw("primary"); });
      } else if (openMsg) {
        openMsg = null;
        draw("list-row");
      }
      return;
    }

    if ((editing || adding || composingMsg) && e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
      e.preventDefault();
      if (composingMsg) sendNewMessage();
      else if (adding) saveNewMemory();
      else saveEditor();
      return;
    }

    if (!action || typingIn(e.target)) return;
    if (!singleKeyShortcuts && combo.length === 1) return;
    if (view === "inbox" && inboxSelected && action !== "undo") return;
    // Arrows scroll a text that is open; only a list moves with them.
    if (/^arrow/.test(combo) && (!["inbox", "mem", "note", "msg"].includes(view) || isReading() || (view === "mem" && memorySelected))) return;
    if (combo.length > 1 && combo !== "enter") e.preventDefault();  // no page search, new window or scrolling on top of it
    if (action === "search" && ((view === "mem" && !openMemory && !adding) || (view === "note" && !openNote) || (view === "past" && !past.open))) {
      e.preventDefault();
      const q = $("q") || $("note-q") || $("past-q");
      if (q) q.focus();
      return;
    }
    if (action === "next") {
      step(1);
    } else if (action === "prev") {
      step(-1);
    } else if (action === "undo") {
      if (lastUndoRevision) runUndo(lastUndoRevision);
    } else if (action === "add") {
      if (view !== "mem" || openMemory || adding || memorySelected) return;
      e.preventDefault();
      startAdding();
      addScopeValue = scopeFilter || "personal";
      draw();
    } else if (action === "labels") {
      const m = view === "mem" && !adding && !editing && !memorySelected ? openMemory || rowMemory(e.target) : null;
      if (!m || m.deleted || m.value === null) return;
      e.preventDefault();
      editLabels([{ memory: m.memory, expected: m.tips }]);
    } else if (action === "edit") {
      if (view === "inbox") {
        const p = inboxRows()[inboxAt];
        if (p && !p.unreadable) {
          e.preventDefault();
          editing = true;
          shownFact = "";
          draw();
        }
      } else if (view === "mem" && openMemory && openMemory.value !== null) {
        e.preventDefault();
        editing = true;
        shownFact = "";
        draw();
      }
    } else if (action === "open" && view === "mem" && !openMemory && !adding && !memorySelected && e.target === document.body) {
      const m = rowMemory(e.target);
      if (m) {
        openMemory = m;
        shownFact = "";
        draw("primary");
      }
    } else if (action === "open" && view === "note" && !openNote && !noteReview && e.target === document.body) {
      if (noteList.asked === notesKey() && noteList.notes[noteAt]) readNote(noteList.notes[noteAt], noteAt);
    } else if (action === "open" && view === "msg" && !openMsg && !composingMsg && e.target === document.body) {
      const m = (msgList.items || [])[msgAt];
      if (m) openMessage(m);
    } else if (view === "inbox" && !editing) {
      const p = inboxRows()[inboxAt];
      if (!p || p.unreadable) return;
      if (action === "approve") decideInbox(p, "approve");
      else if (action === "reject") decideInbox(p, "reject");
      else if (action === "later") decideInbox(p, "later");
    }
  });

  // Boot on pywebviewready
  window.addEventListener("pywebviewready", async () => {
    try {
      seenMark = (await recordApi().whats_new().catch(() => null))?.mark;
      await Promise.all([refreshOverview(false), loadRestart(), loadFeedback()]);
      // Open on Inbox when something waits, on Notes when that is all there is, as after an upgrade, else on Memories
      const waits = (records.inbox || []).length > 0;
      if (!waits && !(records.memories || []).length && !records.first_steps) await loadNotes(false);
      else loadNotes(false);
      if (!chosen) view = waits ? "inbox" : !(records.memories || []).length && !(records.unfinished || []).length && noteList.total ? "note" : "mem";
      if (chosen) drawMenuInPlace();  // what the person opened stays as it is
      else { rememberLocation(); draw(); }
      lookAtFiles();
      loadUpdateResult();
      lookForUpdate();
      setInterval(lookForUpdate, 3600000);  // AIKB stays open for days; most of these reach nobody
      watchModel();
      watchAssistants();
      setTimeout(watchNews, 3000);
      watchMeld();
    } finally {
      window.__aikbPreviewReady = true;
    }
  });
})();
