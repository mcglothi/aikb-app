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
    help: [["circle", { cx: "12", cy: "12", r: "9" }], ["path", { d: "M9.5 9.5a2.5 2.5 0 0 1 4.8.8c0 1.6-2.3 2-2.3 3.4M12 17h.01" }]],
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
  const SAVE_KEYS = /Mac/.test(navigator.platform) ? "⌘↵" : "Ctrl ↵";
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
  const memoryKey = () => JSON.stringify([searchQuery, scopeFilter, showDeleted, sorts.mem.value]);
  let listAt = 0;
  let openMemory = null; // memory object currently open in reader/editor
  let noteList = { notes: [], found: 0, next: null, total: 0, guides: 0, folders: [] };
  let noteGuides = null; // files that came with 1.x, when they are shown
  let noteQuery = "", noteFolder = null, noteAt = 0, noteAsk = 0;
  let openNote = null; // the note that is read
  let editing = false;
  let settlingCustom = null; // {memory, scope, tips, start}: writing what settles a disagreement, from one version or from nothing
  let adding = false;
  let addPasteMode = false;
  let addScopeValue = "personal";
  let addProjectValue = "";
  let scopeFilter = "";
  let searchQuery = "";
  let showDeleted = false;
  let pinned = false;
  let wide = false;
  let shownFact = ""; // "" | "who" | "src" | "scope" | "hist"
  let singleKeyShortcuts = true;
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
  let testQuery = "metric";
  let otherAssistants = false; // whether the ones that are not connected are shown
  let guidesDetails = false; // whether the files and lines are shown, for those who want to choose themselves
  let guideOpen = ""; // the one whose lines are shown
  let harnessPlace = ""; // the one whose apps are shown, or "" for this computer
  let lastSyncSummary = "";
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

  const newSelection = () => ({ rows: new Map(), anchor: null });

  function selectionControls(state, rows, actions, done, selectAll = () => rows, prefix = "") {
    state.done = done;
    const visible = new Map(rows);
    const boxes = new Map();
    const count = el("span", { id: prefix ? prefix + "-selected-count" : null, "aria-live": "polite" });
    const buttons = actions.map(([label, action]) => el("button", {
      cls: "btn", type: "button", on: () => action([...state.rows.values()]),
    }, label));
    const all = el("button", { cls: "btn", type: "button", "data-focus": prefix ? prefix + "-select-all" : null,
      on: async () => {
        all.disabled = true;
        try {
          const selected = await selectAll();
          if (selected) {
            state.rows = new Map(selected.map(([id, row]) => [id, state.rows.get(id) ?? visible.get(id) ?? row]));
            state.anchor = null;
            sync();
          }
        } finally {
          all.disabled = false;
        }
      },
    }, "Select all");
    const bar = el("div", { cls: "msg-selection " + prefix + "-selection", role: "group", "aria-label": "Selection" },
      count, all, ...buttons,
      el("button", { cls: "btn", type: "button", "data-focus": prefix ? prefix + "-done" : null, on: done }, "Done"));

    function sync() {
      count.textContent = state.rows.size + " selected";
      buttons.forEach(button => { button.disabled = !state.rows.size; });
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
    return { bar, checkbox };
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
    if (key === "add" && !d.text) return null;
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

  function leaveEditAndRun(fn) {
    const kept = activeDraftForLeave();
    const unsent = composingMsg && msgDraft && Boolean(msgDraft.subject.trim() || msgDraft.body.trim());
    if (composingMsg && !unsent) msgDraft = null;
    fn();
    if (kept) showDraftKeptToast(kept);
    else if (unsent) {
      showToast("Not sent. Your message is kept.", "warn", null, {
        label: "Continue writing",
        onClick: () => leaveEditAndRun(() => {
          view = "msg"; openMsg = null; openMemory = null; editing = false; adding = false; composingMsg = true;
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
          toastEl.hidden = true;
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
      }, "Undo", singleKeyShortcuts ? el("kbd", { text: "Z" }) : null);
      parts.push(undoBtn);
    }
    fill(toastEl, ...parts);
    if (srAnnounceEl && msg) {
      const seq = ++srAnnounceSeq;
      srAnnounceEl.textContent = "";
      requestAnimationFrame(() => {
        if (seq === srAnnounceSeq) srAnnounceEl.textContent = msg;
      });
    }
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      toastEl.hidden = true;
    }, (undoRev || actionBtnSpec) ? 8000 : 5000);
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

  function allKnownScopes() {
    const set = new Set(["personal", "work"]);
    for (const s of records.scopes || []) set.add(s);
    for (const m of records.memories || []) if (m.scope) set.add(m.scope);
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

  function goView(nextView, nextScope) {
    leaveEditAndRun(() => {
      chosen = true;
      view = nextView; told = null;
      scopeFilter = nextScope || "";
      openMemory = null;
      openMsg = null;
      openNote = null;
      composingMsg = false;
      msgAt = 0;
      savedSelected = memorySelected = inboxSelected = null;
      editing = false;
      settlingCustom = null;
      adding = false;
      shownFact = "";
      listAt = 0;
      menuEl.classList.remove("open");
      if (view === "mem") {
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
        loadNotes(false);
      } else {
        draw();
        if (view === "bot") {
          harnessOpen = guides = null;
          guideOpen = "";
          loadHarnesses();
        }
      }
    });
  }

  // --------------------------------------------------------------------------
  // Menu
  // --------------------------------------------------------------------------

  function menuItem(icon, label, count, targetView, extra, hint) {
    const active = view === targetView && !scopeFilter;
    return el("button", {
      cls: "mi",
      type: "button",
      "aria-current": active ? "page" : null,
      title: label,
      on: () => goView(targetView, ""),
      ...extra,
    },
      iconSvg(icon),
      el("b", { text: label }),
      count > 0 ? el("i", { text: String(count) }) : null,
      hint ? el("i", { text: hint }) : null,
      (targetView === "inbox" || targetView === "msg") && count > 0 ? el("span", { cls: "pip", "aria-hidden": "true" }) : null
    );
  }

  function drawMenu() {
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
      menuItem("note", "Notes", noteList.total, "note"),
      menuItem("bot", "Assistants", 0, "bot"),
      menuItem("sync", "Sync and backup", 0, "sync"),
      el("div", { cls: "menu-gap" }),
      el("div", { cls: "menu-section-label", text: "Scopes" }),
      ...scopes.map(s => el("button", {
        cls: "mi",
        type: "button",
        "aria-current": (view === "mem" && scopeFilter === s) ? "page" : null,
        title: recordScope(s),
        on: () => goView("mem", s),
      },
        el("span", { cls: scopeDotClass(s), "aria-hidden": "true" }),
        el("b", { text: recordScope(s) })
      )),
      el("div", { cls: "sp" }),
      newerVersion ? el("button", { cls: "mi", type: "button", id: "menu-update", title: "AIKB " + newerVersion + " is out", "aria-label": "New version: AIKB " + newerVersion + " is out", on: () => goView("help", "") },
        iconSvg("down"), el("b", { text: "New version" }), el("span", { cls: "pip", "aria-hidden": "true" })) : null,
      menuItem("set", "Settings", 0, "set"),
      menuItem("help", "Help and support", 0, "help"),
    ];
    fill(menuEl, ...items);
  }

  // --------------------------------------------------------------------------
  // Shared Controls
  // --------------------------------------------------------------------------

  function keyHint(k) {
    if (!k) return null;
    if (k.length === 1 && !singleKeyShortcuts) return null;
    return el("kbd", { text: k });
  }

  function actionBtn(label, k, onClick, variant, extra) {
    return el("button", {
      cls: "btn" + (variant ? " " + variant : ""),
      type: "button",
      disabled: busy,
      on: onClick,
      ...(extra || {}),
    }, label, keyHint(k));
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

  async function refreshOverview(keepSelection, focusTarget) {
    for (const [memory, read] of choicesCache) if (read.status === "error") choicesCache.delete(memory);
    const turn = ++overviewTurn;
    const now = await recordApi().get_overview();
    if (turn > overviewShown) {  // an answer older than the one already here is out of date
      overviewShown = turn;
      STATE = now;
    }
    if (STATE.workspace && STATE.workspace.workspace_id) {
      loadDraftsFromStorage(STATE.workspace.workspace_id);
    }
    const prefs = STATE.prefs || {};
    applyTheme(prefs.theme || "dark");
    singleKeyShortcuts = prefs.single_key_shortcuts !== false;
    if (STATE.workspace && STATE.workspace.records && !searchQuery && !scopeFilter && !showDeleted && sorts.mem.value === "newest") {
      records = STATE.workspace.records;
      memoryListKey = memoryKey();
      if (typeof records.total_memories === "number") {
        totalMemories = records.total_memories;
      } else {
        totalMemories = (records.memories || []).length;
      }
    } else {
      await loadMemories(false, true);
    }
    if (keepSelection && openMemory) {
      const was = openMemory;
      openMemory = (records.memories || []).find(m => m.memory === openMemory.memory) || null;
      if (!openMemory) { settlingCustom = null; if (view === "mem") editing = false; leftTheList(was); }
    }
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
        sorts.mem.value
      );
      if (req !== pageReqId || key !== memoryKey()) return;
      memoryListKey = key;
      if (append) {
        records = {
          ...res,
          memories: [...(records.memories || []), ...(res.memories || [])],
          rejections: [...(records.rejections || []), ...(res.rejections || [])],
        };
        if ((records.memories || []).length > totalMemories) {
          totalMemories = records.memories.length;
        }
      } else {
        records = res;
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
      if (openMemory && !editing) drawInPlace();  // opened while the list was still loading
      else draw();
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
    return verdict.status !== "warn" || await recordConfirm("Review before saving", verdict.reasons.join("\n"), "Save");
  }

  async function undoRevision(revision) {
    let preview = await recordApi().record_preview_undo(revision);
    while (preview.status === "ok" || preview.status === "confirmation_required") {
      if (preview.needs_confirmation || preview.status === "confirmation_required") {
        const summary = formatAffected(preview);
        if (!await recordConfirm("Undo this change?",
          (preview.warning || "This may affect later changes.") + (summary ? "\n" + summary : ""), "Undo")) return null;
      }
      const result = await recordApi().record_undo(revision, preview.confirmation);
      if (result.status !== "confirmation_required") return result;
      preview = result;
    }
    return preview;
  }

  async function runUndo(revision, undoKind) {
    if (!revision || busy) return;
    const kind = undoKind || (revision === lastUndoRevision ? lastUndoKind : null);
    busy = true;
    try {
      const res = await undoRevision(revision);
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
      } else {
        showToast(res.status === "already_undone" ? "Already undone." : res.message || "Undo unavailable.", "warn");
      }
    } catch (e) {
      showToast("Could not undo that change. Refresh and try again.", "err");
    } finally {
      busy = false;
      draw("primary");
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
    busy = true;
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
        return;
      }

      const callDecide = confirmed => recordApi().record_inbox_decide(
        proposal.id,
        action,
        editedText === undefined ? null : editedText,
        proposal.seen || null,
        confirmed, topic
      );

      let res = await callDecide(null);
      if (res.status === "confirm") {
        const ok = await recordConfirm(
          action === "reject" ? "Review before rejecting" : "Review before saving",
          (res.reasons || []).join("\n"),
          action === "reject" ? "Reject" : "Approve"
        );
        if (!ok) return;
        res = await callDecide(res.reasons);
      }

      if (res.status === "changed") {
        showToast(res.message || "This suggestion changed. Review it again.", "warn");
        shownFact = "";
        await refreshOverview(false);
        return;
      }

      if (res.status !== "ok") {
        showToast(res.message || "Could not complete that decision.", "err");
        return;
      }

      // Only after API confirmed status === "ok"
      clearDraft("inbox:" + proposal.id);
      editing = false;
      shownFact = "";
      historyCache.clear();
      const firstChange = (res.changes || [])[0];
      const undoRev = firstChange && firstChange.revision ? firstChange.revision : null;
      const defaultMsg = action === "approve"
        ? "Saved to " + recordScope(proposal.scope)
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
      busy = false;
      draw("primary");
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
      busy = true;
      try {
        if (!await mayKeep(text, topic)) return input.focus();
        const res = await recordApi().record_settle(
          settlingCustom.memory, text, settlingCustom.scope, settlingCustom.tips, true, topic
        );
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
        busy = false;
        draw();
      }
      return;
    }

    if (!openMemory) return;
    busy = true;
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
      busy = false;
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
    busy = true;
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
      busy = false;
      draw("list-row");
    }
  }

  async function saveNewMemory() {
    if (busy) return;
    const textEl = $("add-text");
    const scopeEl = $("add-scope");
    if (!textEl || !scopeEl) return;
    const text = textEl.value;
    let scope = scopeEl.value;
    if (scope === "new") {
      const projEl = $("add-project");
      const project = projectSlug(projEl ? projEl.value : "");
      if (!/^[a-z0-9][a-z0-9_-]{0,58}$/.test(project)) {
        showToast("Enter a project name using letters, numbers, spaces, or hyphens.", "warn");
        if (projEl) projEl.focus();
        return;
      }
      scope = "work/" + project;
    }

    busy = true;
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
        const summary = flagged.map(item => item.text + "\n" + item.reasons.join("\n")).join("\n\n");
        const ok = await recordConfirm("Review before saving", summary + (flagged.some(item => item.status === "blocked") ? "\n\nBlocked text will be skipped." : ""), "Save");
        if (!ok) return;
      }
      const res = await recordApi().record_add(text, scope, addPasteMode, true, topic);
      if (res.status !== "ok" && !(res.changes && res.changes.length)) {
        showToast(res.message || "AIKB could not confirm that this was saved. Look at your list before you try again.", "err");
        return;
      }
      if (res.status === "ok") {
        clearDraft("add");
        addProjectValue = "";
      }
      adding = false;
      addScopeValue = scope;
      const ch = (res.changes || []).find(c => c.revision);
      const summaryMsg = res.message || (res.changes || []).map(c => c.message).join(". ") || "Saved.";
      showToast(summaryMsg, res.status === "ok" ? "ok" : "warn", ch && ch.revision);
      await refreshOverview(false);
    } catch (e) {
      showToast("AIKB could not confirm that this was saved. Look at your list before you try again.", "err");
    } finally {
      busy = false;
      draw();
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
    const { scope, whoPrefix, sourceLabel, sourceDetail, dateLabel, memoryId } = opts;
    const readers = readersForScope(scope);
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
      factBtn("scope", recordScope(scope)),
      memoryId ? factBtn("hist", "History") : null
    );
    container.appendChild(row);

    if (!shownFact) return;

    const more = el("div", { cls: "more" });
    if (shownFact === "who") {
      more.appendChild(el("p", {
        text: !readers ? UNCHECKED + ". See Assistants for what each one is allowed to read." : readers.length
          ? "Through AIKB search: " + readers.map(assistantName).join(", ") + "."
          : "Only you. No assistant currently has access to " + recordScope(scope) + ".",
      }));
      more.appendChild(el("p", {
        text: "This covers AIKB's own search only. An assistant with access to your files can read them anyway.",
      }));
    } else if (shownFact === "src") {
      more.appendChild(el("p", { text: sourceDetail || sourceLabel }));
      if (dateLabel) more.appendChild(el("p", { text: dateLabel }));
    } else if (shownFact === "scope") {
      more.appendChild(el("p", { text: "Scope: " + recordScope(scope) + " (" + scope + ")." }));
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
    busy = true;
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
      busy = false;
      draw();
    }
  }

  function drawSaved() {
    const rows = records.new || [];
    if (!rows.length) return null;
    const button = (label, on) => el("button", { cls: "btn sm", type: "button", on }, label);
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
      section.append(el("div", { cls: "item-box" },
        el("p", { cls: "saved-text" }, input, row.text),
        el("p", { cls: "muted", text: [assistantName(row.assistant), recordScope(row.scope), recordDate(row.at)].join(" · ") }),
        !savedSelected ? el("div", { cls: "btn-row" },
          ...["Keep", "Edit", "Remove"].map(action => button(action, () => changeSaved(action, [row])))) : null));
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
    busy = true;
    try {
      const result = await recordApi().record_inbox_decide_many(rows.map(({id, seen}) => ({id, seen})), action);
      if (result.status !== "ok") throw new Error(result.message);
      inboxSelected = newSelection();
      historyCache.clear();
      showToast(result.count + (action === "approve" ? " approved." : " rejected.") +
        (result.closer ? " " + result.closer + (result.closer === 1 ? " needs" : " need") + " a closer look." : "") +
        (result.skipped ? " " + result.skipped + " skipped." : ""), "ok", null);
      await refreshOverview(false, "inbox-done");
    } catch (error) {
      showToast(error.message || "Could not review suggestions.", "warn");
    } finally {
      busy = false;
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
          ...rows.map(row => el("div", { cls: "row row-static" },
            selection.checkbox(row.id, row.text), el("span", { cls: "row-text", text: row.text }),
            el("small", { text: [assistantName(row.assistant), recordScope(row.scope), recordDate(row.at)].join(" · ") }))),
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
      }, "Previous", keyHint("K")),
      el("button", {
        cls: "ic",
        type: "button",
        disabled: inboxAt >= inbox.length - 1,
        on: () => step(1),
      }, "Next", keyHint("J"))
    );

    const readBox = el("div", { cls: "read" });
    if (proposal.unreadable) {
      readBox.appendChild(el("div", {
        cls: "warn",
        text: "A suggestion could not be read. Its file is damaged and cannot be shown.",
      }));
    } else {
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
        renderFactsLine(readBox, {
          scope: proposal.scope,
          whoPrefix: "can read this if approved",
          sourceLabel: assistantName(proposal.assistant),
          sourceDetail: "Suggested by " + assistantName(proposal.assistant) + ".",
        });
      }
    }

    const body = el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "inbox" }, readBox, editing ? null : drawSaved());

    let act;
    if (proposal.unreadable) {
      act = el("div", { cls: "act" },
        actionBtn("Discard", "", () => decideInbox(proposal, "discard"), "no", { "data-focus": "primary" })
      );
    } else if (editing) {
      act = el("div", { cls: "act" },
        actionBtn("Approve this version", SAVE_KEYS, saveEditor, "go"),
        actionBtn("Cancel", "Esc", () => leaveEditAndRun(() => { editing = false; draw("edit"); }))
      );
    } else {
      act = el("div", { cls: "act" },
        actionBtn("Approve", "A", () => decideInbox(proposal, "approve"), "go", { "data-focus": "primary" }),
        actionBtn("Edit", "E", () => { editing = true; shownFact = ""; draw(); }, "", { "data-focus": "edit" }),
        actionBtn("Reject", "R", () => decideInbox(proposal, "reject"), "no"),
        el("div", { cls: "sp" }),
        actionBtn("Later", "L", () => decideInbox(proposal, "later"))
      );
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

    scopeSel.addEventListener("change", () => {
      addScopeValue = scopeSel.value;
      syncHelp();
      projInput.hidden = scopeSel.value !== "new";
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
      const scope = scopeSel.value;
      const project = "work/" + projectSlug(projInput.value);
      const readers = scope !== "new" ? readersForScope(scope) : readersForScope(project) || readersForScope("work/*");
      ta.placeholder = addExample(scope);
      ta.classList.toggle("short", !ta.value);
      help.hidden = Boolean(ta.value);
      const banner = document.querySelector("[data-testid=draft-banner]");
      if (banner && ta.isConnected) banner.hidden = !ta.value.trim();
      who.textContent = !readers ? UNCHECKED + "." : (readers.length ? formatReaders(readers) : "Only you") + " can read this once it is saved.";
    }
    syncHelp();

    const focusSwitch = stayOnSwitch;
    stayOnSwitch = false;
    setTimeout(() => {
      if (focusSwitch) return modes.querySelector("[aria-pressed=true]").focus();
      ta.focus();
      ta.setSelectionRange(ta.value.length, ta.value.length);
    }, 0);

    const top = el("div", { cls: "top" },
      el("button", {
        cls: "ic",
        type: "button",
        on: () => leaveEditAndRun(() => { adding = false; draw("add-btn"); }),
      }, iconSvg("back"), scopeFilter ? recordScope(scopeFilter) : "Memories", el("kbd", { cls: "hide", text: "Esc" })),
      el("span", { cls: "g", text: addPasteMode ? "New memories" : "New memory" }),
      el("div", { cls: "sp" }),
      wideToggleBtn(),
      actionBtn("Cancel", "", () => leaveEditAndRun(() => { adding = false; draw("add-btn"); })),
      actionBtn("Save", SAVE_KEYS, saveNewMemory, "go")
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
            addProjectValue = "";
            draw();
          },
        }, "Start over")
      ));
    }
    readBox.appendChild(el("div", { cls: "compose-bar" },
      el("label", { for: "add-scope", text: "Where it belongs" }),
      scopeSel,
      projInput,
      who,
      el("div", { cls: "sp" }),
      modes
    ));
    readBox.append(ta, topicField(label));
    readBox.appendChild(help);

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
    const multiScope = new Set(choices.map(c => c.scope)).size > 1;
    const spoken = c => c.text + (c.topic ? ", " + c.topic : "") + (multiScope ? ", " + recordScope(c.scope) : "");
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
            text: (multiScope ? recordScope(choice.scope) + " · " : "") + recordDate(choice.date),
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
                  const res = await recordApi().record_settle(memory.memory, choice.text, choice.scope, cached.tips, true, choice.topic || "");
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
              settlingCustom = { memory: memory.memory, scope: choice.scope, tips: cached.tips, start: choice.text, topic: choice.topic };
              editing = true;
              draw();
            },
          }, "Edit")
        )
      );
      grid.appendChild(card);
    });
    container.appendChild(grid);

    const fallbackScope = (choices.find(c => c.text != null) || choices[0] || {}).scope || memory.scope;
    const extraBtns = [
      el("button", {
        cls: "btn",
        type: "button",
        on: () => {
          settlingCustom = { memory: memory.memory, scope: fallbackScope, tips: cached.tips, start: "" };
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

  function drawOpenMemory() {
    const list = records.memories || [];
    const idx = list.findIndex(m => m.memory === openMemory.memory);
    const m = openMemory;
    const isDisputed = isDisputedMemory(m);
    if (settlingCustom && settlingCustom.memory !== m.memory) settlingCustom = null;
    if (!isDisputed && (settlingCustom || (m.deleted && editing) || unsavedFor(m, m.deleted).length)) settledMeanwhile(m);

    const topRight = editing
      ? [
          actionBtn("Cancel", "", () => leaveEditAndRun(() => { editing = false; settlingCustom = null; draw("edit"); })),
          actionBtn("Save", SAVE_KEYS, saveEditor, "go"),
        ]
      : [
          !m.deleted ? actionBtn(showFileLabel(), "", () => showMemoryFile(m.memory), "", { "data-focus": "show-file" }) : null,
          m.value !== null ? actionBtn("Edit", "E", () => { editing = true; shownFact = ""; draw(); }, "", { "data-focus": "edit" }) : null,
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
      }, iconSvg("back"), scopeFilter ? recordScope(scopeFilter) : "All memories", el("kbd", { cls: "hide", text: "Esc" })),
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
        const others = all.filter(c => !(settlingCustom.start && c.text === start && c.scope === settlingCustom.scope && c.topic === settlingCustom.topic));
        const manyScopes = new Set(all.map(c => c.scope)).size > 1;
        if (manyScopes) readBox.appendChild(el("p", { cls: "muted", text: "Saves in " + recordScope(settlingCustom.scope) + "." }));
        if (others.length) {
          readBox.appendChild(el("div", { cls: "other-versions" },
            el("p", { cls: "muted", text: (others.length === all.length ? "The versions that disagree" : others.length > 1 ? "The other versions" : "The other version") +
              ". What you save replaces " + (all.length > 2 ? "them all." : "both.") }),
            ...others.map(c => el("div", { cls: "choice-card choice-text" },
              c.text == null ? el("span", { cls: "g", text: "Deleted" }) : c.text,
              all.some(o => o.topic) ? el("small", { cls: "g", text: c.topic ? "Topic: " + c.topic : "No topic" }) : null,
              manyScopes ? el("small", { cls: "g", text: recordScope(c.scope) }) : null))));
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
        scope: m.scope,
        whoPrefix: "can read this",
        sourceLabel: recordDate(m.date) + " · Needs review",
        sourceDetail: "Last updated " + recordDate(m.date) + ".",
        memoryId: m.memory,
      });
    } else {
      readBox.appendChild(el("p", { cls: "say", text: m.text ?? "Memory needs review" }));
      if (m.topic) readBox.appendChild(el("p", { cls: "muted", text: "Topic: " + m.topic }));
      const statusSuffix = m.deleted ? " · Deleted" : (m.value === null ? " · Needs review" : "");
      renderFactsLine(readBox, {
        scope: m.scope,
        whoPrefix: "can read this",
        sourceLabel: recordDate(m.date) + statusSuffix,
        sourceDetail: "Recorded " + recordDate(m.date) + (m.deleted ? " (deleted)." : "."),
        memoryId: m.memory,
      });
    }

    return [top, el("div", { cls: "body" + (wide ? " wide" : ""), "data-reading-area": "memory" }, readBox)];
  }

  function closeMemorySelection() {
    memorySelected = null;
    draw("mem-select");
  }

  async function selectMatchingMemories() {
    const key = memoryKey();
    const state = memorySelected;
    const result = await recordApi().record_select_memories(searchQuery, scopeFilter, showDeleted).catch(() => null);
    if (key !== memoryKey() || state !== memorySelected) return null;
    if (result?.status === "ok") return result.rows.map(row => [row.memory, row]);
    showToast(result?.message || "Could not select these memories.", "warn");
    return null;
  }

  async function moveDestination(rows) {
    const scopes = Object.keys(records.readers || {}).filter(scope => scope !== "work/*");
    if (!scopes.length) return null;
    const select = el("select", { cls: "field-select" },
      ...scopes.map(scope => el("option", { value: scope, text: recordScope(scope) })));
    if (scopeFilter && select.value === scopeFilter && scopes.length > 1) select.selectedIndex = 1;
    const label = el("label", { cls: "msg-sort" }, "New scope", select);
    const description = $("record-dialog-text");
    const explain = () => {
      const names = records.readers[select.value].map(assistantName);
      return recordScope(select.value) + ". " + (names.length ? "Can read: " + names.join(", ") + "." : "No assistants can read this scope.");
    };
    select.addEventListener("change", () => { description.textContent = explain(); });
    description.before(label);
    try {
      return await recordConfirm("Move " + rows.length + (rows.length === 1 ? " memory?" : " memories?"),
        explain(), "Move") ? select.value : null;
    } finally {
      label.remove();
    }
  }

  async function undoMemoryGroup(revisions) {
    while (busy) await new Promise(done => setTimeout(done, 50));  // Undo is offered while the list still refreshes
    busy = true;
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
      busy = false;
    }
  }

  async function changeMemories(action, rows) {
    if (busy || !rows.length) return;
    busy = true;
    try {
      const api = recordApi();
      let result;
      if (action === "Move") {
        const scope = await moveDestination(rows);
        if (!scope) return;
        result = await api.record_move_many(rows, scope);
      } else {
        if (!await recordConfirm("Remove " + rows.length + (rows.length === 1 ? " memory?" : " memories?"),
          "Older versions stay in the history.", "Remove")) return;
        result = await api.record_delete_many(rows);
      }
      if (result.status !== "ok") throw new Error(result.message);
      memorySelected = null;
      historyCache.clear();
      choicesCache.clear();
      showToast(result.count + (action === "Move" ? " moved." : " removed.") +
        (result.skipped ? " " + result.skipped + " skipped." : ""), "ok", null,
        result.count ? { label: "Undo", onClick: () => undoMemoryGroup(result.revisions) } : null);
      await refreshOverview(false, "mem-select");
    } catch (error) {
      showToast(error.message || "Could not change these memories.", "warn");
    } finally {
      busy = false;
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
      if (memorySelected) {
        memorySelected = null;
        document.querySelector(".mem-selection")?.remove();
        document.querySelectorAll(".memory-check").forEach(check => check.remove());
      }
      listAt = 0;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadMemories(false), 180);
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
      el("h1", { text: scopeFilter ? recordScope(scopeFilter) : "Memories" }),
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
          adding = true;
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

    const body = el("div", { cls: "body" });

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
                const res = await recordApi().record_retry(item.id, true);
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

    const plain = !searchQuery && !scopeFilter && !showDeleted;
    const changedFiles = plain ? outsideCard(outside.files, outside.more) : null;
    if (changedFiles) body.appendChild(changedFiles);
    const note = plain ? searchNote() : null;
    if (note) body.appendChild(note);
    const steps = plain ? firstSteps() || updateQuestion() : null;
    if (steps) body.appendChild(steps);

    const memories = records.memories || [];
    const selection = memorySelected && selectionControls(memorySelected,
      memories.map(m => [m.memory, { memory: m.memory, expected: m.tips }]),
      [["Remove", rows => changeMemories("Remove", rows)], ["Move to…", rows => changeMemories("Move", rows)]],
      closeMemorySelection, selectMatchingMemories, "mem");
    if (selection) body.appendChild(selection.bar);
    if (plain && !memories.length && noteList.total) body.appendChild(notesAreHere());
    if (memories.length) {
      memories.forEach((m, i) => {
        const statusPill = m.deleted
          ? el("span", { cls: "pill", text: "Deleted" })
          : (m.value === null ? el("span", { cls: "pill warn", text: "Needs review" }) : null);
        const row = el(selection ? "div" : "button", {
          cls: "row" + (selection ? " row-static" : i === listAt ? " on" : ""),
          type: selection ? null : "button",
          on: selection ? null : () => {
            openMemory = m;
            listAt = i;
            editing = false;
            shownFact = "";
            draw("primary");
          },
        },
          el("span", { cls: "row-text", text: m.topic ? m.topic + " · " + (m.text ?? "Memory needs review") : m.text ?? "Memory needs review" }),
          statusPill,
          el("span", { cls: scopeDotClass(m.scope), "aria-hidden": "true" }),
          el("small", { cls: "hide", text: recordScope(m.scope) }),
          el("small", { text: shortDate(m.date), title: recordDate(m.date) })
        );
        if (selection) {
          const input = selection.checkbox(m.memory, m.text || "memory");
          input.classList.add("memory-check");
          row.prepend(input);
        }
        body.appendChild(row);
      });
    } else if (!unfinished.length && !steps) {
      body.appendChild(el("div", { cls: "empty" },
        el("div", { cls: "empty-inner" },
          el("p", { text: searchQuery || scopeFilter ? "No memory matches." : "No memories saved yet." }),
          el("button", {
            cls: "btn go",
            type: "button",
            on: () => { adding = true; addScopeValue = scopeFilter || "personal"; draw(); },
          }, searchQuery || scopeFilter ? "Add a memory" : "Add your first memory")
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

  async function loadNotes(append, focusTarget) {
    const mine = ++noteAsk;
    const asked = JSON.stringify([noteQuery, noteFolder, sorts.note.value]);
    if (append && noteList.asked !== asked) append = false;  // other words or another folder since the rows on the screen
    const res = await recordApi().note_list(noteQuery, noteFolder, false, append ? noteList.next : null, sorts.note.value)
      .catch(() => ({ status: "error", message: "AIKB could not read your notes. Try again." }));
    if (mine !== noteAsk) return;
    if (res.status !== "ok") noteList = { ...noteList, message: res.message };
    else noteList = { ...res, asked, notes: append ? [...noteList.notes, ...res.notes] : res.notes };
    if (!append) { noteAt = 0; noteGuides = null; }
    if (view !== "note" || openNote) return drawMenuInPlace();
    if (focusTarget) return draw(focusTarget);
    const q = $("note-q");
    const typing = q && document.activeElement === q ? [q.selectionStart, q.selectionEnd] : null;
    if (document.activeElement && document.activeElement.id === "note-folder") { draw(); if ($("note-folder")) $("note-folder").focus(); return; }
    if (!typing) return drawInPlace();
    draw();
    $("note-q").focus();
    $("note-q").setSelectionRange(...typing);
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

  function noteRow(n, i) {
    return el("button", { cls: "row" + (i !== undefined && i === noteAt ? " on" : ""), type: "button", on: () => readNote(n, i) },
      el("span", { cls: "row-text" }, n.title, el("span", { cls: "note-where", text: n.path })),
      el("small", { text: n.changed }));
  }

  function drawNotes() {
    if (openNote) return drawOpenNote();
    const q = el("input", { id: "note-q", cls: "search-input", type: "search", placeholder: "Search notes", "aria-label": "Search notes" });
    q.value = noteQuery;
    q.addEventListener("input", () => {
      noteQuery = q.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadNotes(false), 220);
    });
    const folders = el("select", { id: "note-folder", cls: "field-select", "aria-label": "Folder" });
    folders.addEventListener("change", () => {
      noteFolder = folders.value === "*" ? null : folders.value.slice(1);
      loadNotes(false);
    });
    folders.add(new Option("All folders", "*", false, noteFolder === null));
    for (const f of noteList.folders) folders.add(new Option(folderLabel(f.name) + " (" + f.count + ")", "/" + f.name, false, noteFolder === f.name));
    const top = el("div", { cls: "top" }, el("h1", { text: "Notes" }), q, noteList.folders.length > 1 ? folders : null, el("div", { cls: "sp" }),
      sortControl("note", () => loadNotes(false, "note-sort")),
      el("button", { cls: "ic", type: "button", title: "Refresh", on: () => loadNotes(false) }, iconSvg("refresh")));

    const body = el("div", { cls: "body" });
    if (noteList.message) body.appendChild(el("div", { cls: "banner err", text: noteList.message }));
    const from1x = STATE && STATE.workspace && STATE.workspace.from_1x;
    if (!noteQuery && noteFolder === null && noteList.total) body.appendChild(el("p", { cls: "muted note-intro", text:
      (from1x ? "Your notes from before the upgrade are here. " : "") + "These are text files in your AIKB folder. Assistants can search the folders you allow." }));
    let folder = null;
    noteList.notes.forEach((n, i) => {
      if (sorts.note.value === "name" && n.folder !== folder) body.appendChild(el("div", { cls: "list-section-head", text: folderLabel(n.folder) }));
      if (sorts.note.value === "name" && n.folder !== folder && (noteList.folders.find((f) => f.name === n.folder) || {}).closed) body.appendChild(el("p", { cls: "muted note-intro", text:
        "Assistants cannot search this folder because of its name. Use only letters without accents, digits, - and _ in the name to change that." }));
      folder = n.folder;
      body.appendChild(noteRow(n, i));
    });
    if (noteList.next != null) body.appendChild(el("div", { cls: "list-footer" },
      el("button", { cls: "btn", id: "note-more", type: "button", on: () => loadNotes(true) }, "Show more"),
      el("span", { cls: "muted", text: noteList.notes.length + " of " + noteList.found.toLocaleString() })));
    if (!noteList.notes.length && !noteList.message) body.appendChild(el("div", { cls: "empty" }, el("div", { cls: "empty-inner" },
      el("p", { text: noteQuery || noteFolder !== null ? "No note matches." : "No notes yet. Text files ending in .md that you put in the personal or work folder of your AIKB show up here." }))));
    if (noteList.guides && !noteQuery && noteFolder === null && noteList.next == null) {
      const count = noteList.guides === 1 ? "1 guide or instruction file" : noteList.guides + " guides and instruction files";
      const others = el("details", { cls: "card-details note-guides", open: Boolean(noteGuides) }, el("summary", { text: count }),
        el("p", { cls: "muted", text: "Files for assistants, README files, and the folders docs and example." }), ...(noteGuides || []).map((n) => noteRow(n)));
      others.addEventListener("toggle", async () => {
        if (!others.open || noteGuides) return;
        let all = [], next = null;
        do {
          const res = await recordApi().note_list("", null, true, next, sorts.note.value).catch(() => null);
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
    const top = el("div", { cls: "top" },
      el("button", { cls: "ic", type: "button", "data-focus": "back", on: closeNote }, iconSvg("back"), "All notes", el("kbd", { cls: "hide", text: "Esc" })),
      el("div", { cls: "sp" }), wideToggleBtn(),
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
    draw("list-row");
    if (noteList.asked !== noteQuery + "\n" + noteFolder) loadNotes(false);
  }

  // --------------------------------------------------------------------------
  // First steps of a new AIKB: each one is ticked by what is really there
  // --------------------------------------------------------------------------

  const FIRST_QUESTION = "Search AIKB: what do you know about me?";
  let stepsTimer = 0;

  // Newer versions. AIKB looks by itself only after the person chose how often.
  const UPDATE_CHOICES = [["daily", "Every day"], ["weekly", "Every week"], ["monthly", "Every month"], ["off", "Only when I ask"]];
  let newerVersion = "", updateAsk = 0;

  function setNewer(version) {
    if (version === newerVersion) return;
    newerVersion = version;
    drawMenuInPlace();
  }

  function drawMenuInPlace() {
    const held = menuEl.contains(document.activeElement) ? document.activeElement.title : null;
    drawMenu();
    if (held === null) return;
    const buttons = [...menuEl.querySelectorAll("button")];
    (buttons.find((b) => b.title === held) || buttons[buttons.length - 1]).focus();
  }

  async function lookForUpdate() {
    const mine = ++updateAsk;
    const res = await recordApi().updates_due().catch(() => null);
    if (mine !== updateAsk || !res || res.status === "off") return;  // a later choice or click counts, not this answer
    setNewer(res.status === "new" ? res.version : "");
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
    if (node) node.focus({ preventScroll: true });
    else restoreFocus(openMemory ? "edit" : "list-row");
  }

  async function settleFile(row, keep) {
    if (busy) return;
    busy = true;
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
      busy = false;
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
      el("p", { cls: "muted", text: "AIKB asks GitHub and tells you when one is out. GitHub sees your internet address, and nothing about your files. AIKB never installs anything by itself." }),
      el("div", { cls: "btn-row" }, sel, el("button", { cls: "btn go", type: "button", id: "update-save", on: async () => {
        const res = await recordApi().set_app_setting("update_check", sel.value);
        if (res.status !== "ok") return showToast(res.message, "err");
        showToast("Saved. You can change this in Settings.", "ok");
        await refreshOverview(false, "add-btn");
        lookForUpdate();
      } }, "Save")));
  }

  function firstSteps() {
    clearTimeout(stepsTimer);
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
        buttons: () => [go("Add a memory", () => { adding = true; addScopeValue = "personal"; draw(); }, true)] },
      { done: connected.length > 0, title: "Connect an app",
        help: "AIKB finds the apps on this computer that your assistants run in, such as Claude Code or Codex.",
        buttons: () => [go("Choose an app", () => goView("bot", ""), true)] },
      { done: Boolean(ready.length || found), title: "Choose what it may read",
        help: "Connecting gives no access. You decide what " + app + " can see.",
        buttons: () => [go("Choose access", () => goView("bot", ""), true)] },
      { done: Boolean(found), title: "Ask it something",
        help: empty ? assistantName(empty) + " searched AIKB but found nothing. Check that it may read the place where you saved your memory."
          : "Close and reopen " + app + ", start a new chat and paste this. The step is ticked when it finds your memory.",
        extra: () => el("pre", { cls: "code-out", text: FIRST_QUESTION }),
        buttons: () => [copyButton(FIRST_QUESTION, "Copy the question"), empty ? go("Choose access", () => goView("bot", "")) : null] },
      { done: Boolean(remote || open.local), title: remote ? "Connected to your repository" : "Keep a second copy",
        help: "A private repository keeps your memories safe if this computer breaks, and brings them to your other computers.",
        buttons: () => [go("Connect a repository", () => { connectOpen = true; goView("sync", ""); }, true),
          go("Keep it on this computer for now", async () => { await recordApi().first_steps("local"); await refreshOverview(false); })] },
    ];
    const left = steps.filter(s => !s.done), next = left[0];
    const close = async () => { await recordApi().first_steps("close"); await refreshOverview(false, "list-row"); };
    // Only while waiting for the assistant's first search, and only for that news.
    if (next && next.title === "Ask it something") stepsTimer = setTimeout(async function look() {
      if (view !== "mem" || openMemory || adding) return;
      const res = await recordApi().assistants_used().catch(() => null);
      if (res && JSON.stringify(res.used) !== JSON.stringify(records.last_used)) { records.last_used = res.used; draw(); }
      else stepsTimer = setTimeout(look, 3000);
    }, 3000);
    return el("section", { cls: "steps", id: "first-steps", "aria-label": "Getting started" },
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
    if ($("none-connected")) $("none-connected").hidden = false;
    const choosing = (document.activeElement || {}).id === "harness-place";
    // Only the list of apps where that is enough, so what the person types below stays
    if ($("who-sees").dataset.connected === connectedApps().join(" ")) {
      $("harnesses").replaceWith(drawHarnesses());
      $("old-guides").remove();
      $("harnesses")[guidesFirst ? "before" : "after"](drawGuides());
    } else {
      const at = document.activeElement || {}, spot = at.id === "test-query" ? [at.selectionStart, at.selectionEnd] : null;
      draw();
      if (spot && $("test-query")) { $("test-query").focus(); $("test-query").setSelectionRange(...spot); }
    }
    if (choosing && $("harness-place")) $("harness-place").focus();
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
    busy = true;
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
      const next = document.querySelector("#old-guides button");
      if (next) next.focus();
    } finally {
      busy = false;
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
    busy = true;
    try {
      const res = await call();
      showToast(res.message, res.status === "ok" ? "ok" : "err");
      if (res.status === "ok") harnessOpen = null;
      else if (harnessOpen) { // show the settings as they are now
        const now = await recordApi().harness_preview(harnessOpen.id, harnessPlace || null);
        harnessOpen = now.status === "ok" ? now : null;
      }
      await loadHarnesses();
      const row = focusId && document.querySelector('[data-harness="' + focusId + '"] button');
      if (row) row.focus();
    } finally {
      busy = false;
    }
  }

  async function openHarness(id) {
    const place = harnessPlace;
    const res = await recordApi().harness_preview(id, place || null);
    if (view !== "bot" || place !== harnessPlace) return;  // looking somewhere else by now
    if (res.status !== "ok") return showToast(res.message, "err");
    harnessOpen = res;
    $("harnesses").replaceWith(drawHarnesses());
    const first = document.querySelector('[data-harness="' + id + '"] .harness-panel button');
    if (first) first.focus();
  }

  function copyButton(text, label) {
    return navigator.clipboard ? el("button", {
      cls: "btn sm",
      type: "button",
      on: () => navigator.clipboard.writeText(text).then(() => showToast("Copied.", "ok"), () => showToast("Select the text and copy it.", "warn")),
    }, label) : null;
  }

  function harnessPanel(p) {
    const replaces = p.replaces && (p.foreign
      ? p.name + " already has something called aikb that this AIKB did not add. Connecting replaces it."
      : p.name + " points to another copy of AIKB. Connecting updates it.");
    const add = p.can_connect && p.state !== "connected";
    return el("div", { cls: "harness-panel" },
      p.message ? el("div", { cls: "banner warn", text: p.message }) : null,
      replaces ? el("div", { cls: "banner warn", text: replaces }) : null,
      p.note ? el("p", { cls: "muted", text: p.note }) : null,
      el("p", { cls: "muted", text: (add ? "AIKB will add this to " : "Add this to ") + p.file + (add ? ". Your other settings stay the same." : ", next to what is there.") }),
      el("pre", { cls: "code-out", text: p.snippet }),
      el("div", { cls: "btn-row" },
        add ? el("button", {
          cls: "btn sm go",
          type: "button",
          on: () => harnessDo(() => recordApi().harness_connect(p.id, p.token, harnessPlace || null), p.id),
        }, (p.foreign ? "Replace in " : "Add to ") + p.name) : null,
        copyButton(p.snippet, "Copy settings"),
        el("button", { cls: "btn sm", type: "button", on: () => { harnessOpen = null; $("harnesses").replaceWith(drawHarnesses()); } }, "Close")
      )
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

  // Connected, but nothing it may read yet: easy to miss, because that choice is further down the page
  function harnessAccess(h) {
    const g = (((STATE && STATE.workspace) || {}).grants || {})[h.id] || {};
    if (g.mode && g.mode !== "none" && (g.domains || []).length) return null;
    return el("div", { cls: "banner warn harness-access" },
      el("span", { text: h.name + " cannot read your memories or notes yet." }),
      el("button", { cls: "btn sm go", type: "button", "aria-label": "Choose what it may see: " + h.name, on: () => {
        const box = document.querySelector('#who-sees [data-assistant="' + CSS.escape(h.id) + '"]');
        if (!box) return;
        box.scrollIntoView({ block: "center" });
        box.querySelector("select").focus({ preventScroll: true });
      } }, "Choose what it may see"));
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
    return el("div", { cls: "item-box", "data-harness": h.id },
      el("div", { cls: "item-head" },
        el("strong", { text: h.name }),
        el("span", { cls: "pill " + kind, text: label }),
        el("span", { cls: "sp" }),
        open || !on ? null : button("Test", () => harnessDo(() => recordApi().harness_check(h.id, harnessPlace || null), h.id)),
        open || !on || !h.can_connect ? null : button("Remove", () => harnessDo(() => recordApi().harness_disconnect(h.id, harnessPlace || null), h.id), "no"),
        open || on ? null : button(h.can_connect ? "Connect" : "Show settings", () => openHarness(h.id))
      ),
      h.old_search ? el("div", { cls: "banner warn old-search" },
        el("span", { text: "The 1.x search (" + h.old_search + ") is still connected here. It stops answering once an app has access, which looks like AIKB is broken." }),
        button("Remove it", () => harnessDo(() => recordApi().harness_remove_old(h.id, h.old_search, harnessPlace || null), h.id))) : null,
      on ? harnessAccess(h) : null,
      h.line ? harnessLine(h, button) : null,
      open ? harnessPanel(harnessOpen) : null
    );
  }

  function drawHarnesses() {
    const card = el("div", { cls: "card", id: "harnesses" },
      el("h2", { text: "Apps on this computer" }),
      el("p", { cls: "muted", text: "Connect the apps your assistants run in. Connecting gives no access: you choose that below." })
    );
    if ((harnessPlaces || []).length) {
      const pick = el("select", { id: "harness-place", cls: "field-select", "aria-label": "Where the apps are" });
      pick.add(new Option("Windows", ""));
      for (const name of harnessPlaces) pick.add(new Option("WSL: " + name, name));
      pick.value = harnessPlace;
      pick.addEventListener("change", () => {
        harnessPlace = pick.value;
        harnesses = harnessOpen = guides = null;
        $("harnesses").replaceWith(drawHarnesses());
        $("old-guides").replaceWith(drawGuides());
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
    return card;
  }

  // What each assistant is told, and when. told is null, or {apps, all, most, now, app}
  let told = null;
  const toldDrafts = new Map(); // "" or an app: words typed and not saved yet

  const toldRetries = new Set();

  async function openTold(id) {
    const place = harnessPlace || null;
    const [list, app] = await Promise.all([recordApi().told_apps(place), id ? recordApi().told_look(id, place) : null]);
    if (view !== "bot") return;
    const bad = [list, app].find(r => r && r.status !== "ok");
    if (bad) return showToast(bad.message, "err");
    told = { ...list, now: id, app };
    draw();
    const tab = document.querySelector('.told-tabs [aria-selected="true"]');
    if (tab) tab.focus();
  }

  function toldWords(which, saved, label, hint, needsSave) {
    const retryKey = JSON.stringify([harnessPlace || null, which]);
    const box = el("textarea", { cls: "field-textarea", id: "told-words", "aria-label": label });
    box.value = toldDrafts.has(which) ? toldDrafts.get(which) : saved;
    const left = el("span", { cls: "muted" }), save = el("button", { cls: "btn sm go", type: "button", on: async () => {
      if (busy) return;
      busy = true;
      try {
        const res = await recordApi().told_save(which, box.value, harnessPlace || null);
        showToast(res.message, res.status !== "ok" ? "err" : res.part ? "warn" : "ok");
        if (res.status !== "ok") return;
        toldDrafts.delete(which);
        if (res.part) toldRetries.add(retryKey); else toldRetries.delete(retryKey);
        await openTold(which);
      } finally {
        busy = false;
      }
    } }, "Save");
    const count = () => {
      left.textContent = box.value.length + " of " + told.most + " letters";
      save.disabled = box.value.length > told.most || (box.value === saved && !needsSave && !toldRetries.has(retryKey));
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
      el("div", { cls: "page told" },
        el("p", { cls: "muted", text: "Each one gets a little at a time, so your chats stay short." }),
        el("div", { cls: "told-tabs", role: "tablist", "aria-label": "Assistant" }, tab("", "All assistants"), ...told.apps.map(a => tab(a.id, a.name))),
        ...(told.app ? toldApp() : toldAll()))
    ];
  }

  function drawAssistants() {
    const ws = (STATE && STATE.workspace) || {};
    const grants = ws.grants || {};
    const domains = ws.available_domains || ["personal", "work"];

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

    // What each assistant may see
    const connected = connectedApps();
    const grantsCard = el("div", { cls: "card", id: "who-sees", "data-connected": connected.join(" ") },
      el("h2", { text: "What each assistant can see" }),
      el("p", {
        cls: "muted",
        text: "Every assistant starts with no access. Removing access stops AIKB search immediately while keeping your files intact.",
      })
    );
    if (ws.grant_problem) {
      grantsCard.appendChild(el("div", { cls: "banner warn", text: ws.grant_problem }));
    }

    // Only the ones in use. An app that is merely known would look like one that was found.
    const builtIn = (STATE && STATE.harness_names) || {};
    const assistantIds = [...new Set([...Object.keys(grants), ...connected, ...Object.keys(builtIn)])].sort();
    const inUse = aid => connected.includes(aid) || (grants[aid] && grants[aid].mode && grants[aid].mode !== "none") || Object.hasOwn(records.last_used || {}, aid) || !Object.hasOwn(builtIn, aid);
    const others = el("details", { id: "other-assistants", cls: "card-details", open: otherAssistants }, el("summary", { text: "Assistants that are not connected" }),
      el("p", { cls: "muted", text: "For an app that you connected by hand. A choice here has no effect until the app is connected." }));
    others.addEventListener("toggle", () => { if (others.isConnected) otherAssistants = others.open; });
    if (!assistantIds.some(inUse)) grantsCard.appendChild(el("p", { id: "none-connected", hidden: !harnesses, text: "No assistant is connected yet. Connect an app above, then choose here what it may see." }));
    for (const aid of assistantIds) {
      const g = grants[aid] || {};
      const friendly = assistantName(aid);
      const isConnected = g.mode && g.mode !== "none";
      const origMode = g.mode || "none";
      const origDomainsKey = [...(g.domains || [])].sort().join("\0");
      const was = origMode + "\0" + origDomainsKey;
      if ((accessDrafts.get(aid) || { was }).was !== was) accessDrafts.delete(aid);  // the access was changed elsewhere since
      const draft = accessDrafts.get(aid);

      const sel = el("select", { cls: "field-select", "aria-label": friendly + " access mode" });
      for (const [val, label] of [
        ["none", "No access"],
        ["read-only", "Read only"],
        ["read-write", "Read and suggest"],
      ]) {
        const opt = new Option(label, val);
        if ((draft || { mode: origMode }).mode === val) opt.selected = true;
        sel.add(opt);
      }

      const scopeChecks = domains.map(d => {
        const cb = el("input", { type: "checkbox", checked: ((draft || g).domains || []).includes(d) });
        const lbl = el("label", { cls: "check-inline" }, cb, domainLabel(d));
        return { domain: d, cb, lbl };
      });

      const lastSearch = Object.hasOwn(records.last_used || {}, aid) ? records.last_used[aid] : null;
      const saveBtn = el("button", {
        cls: "btn sm go",
        type: "button",
        hidden: true,
        on: async () => {
          const chosen = scopeChecks.filter(x => x.cb.checked).map(x => x.domain);
          const res = await recordApi().set_assistant_access(aid, sel.value, chosen, g.projects ?? null);
          if (res.status !== "ok") {
            showToast(res.reason || res.message || "The access was not changed. Try again.", "warn");
            return;
          }
          accessDrafts.delete(aid);
          showToast("Updated access for " + friendly + ".", "ok");
          await refreshOverview(false);
        },
      }, "Save access");

      const allBtn = el("button", { cls: "btn sm", type: "button", on: () => {
        const every = scopeChecks.every(x => x.cb.checked);
        for (const x of scopeChecks) x.cb.checked = !every;
        updateSaveVisibility();
      } });

      const autoSave = g.mode === "read-write" ? drawAutoSave(aid, g) : null;
      function updateSaveVisibility() {
        if (autoSave) autoSave.hidden = sel.value !== "read-write";
        for (const x of scopeChecks) x.lbl.hidden = sel.value === "none";
        allBtn.hidden = sel.value === "none" || scopeChecks.length < 2;
        allBtn.textContent = scopeChecks.every(x => x.cb.checked) ? "Clear all" : "Select all";
        allBtn.setAttribute("aria-label", allBtn.textContent + " for " + friendly);
        const chosenKey = scopeChecks.filter(x => x.cb.checked).map(x => x.domain).sort().join("\0");
        const changed = sel.value !== origMode || chosenKey !== origDomainsKey;
        saveBtn.hidden = !changed;
        if (changed) accessDrafts.set(aid, { was, mode: sel.value, domains: scopeChecks.filter(x => x.cb.checked).map(x => x.domain) });
        else accessDrafts.delete(aid);
      }

      sel.addEventListener("change", updateSaveVisibility);
      for (const x of scopeChecks) x.cb.addEventListener("change", updateSaveVisibility);
      updateSaveVisibility();

      const badgeText = !isConnected
        ? "No access"
        : (g.mode === "read-only" ? "Read only" : "Read and suggest") +
          ((g.domains || []).length ? " (" + g.domains.map(domainLabel).join(", ") + ")" : " (nothing chosen)");

      const box = el("div", { cls: "item-box", "data-assistant": aid },
        el("div", { cls: "item-head" },
          el("strong", { text: friendly }),
          el("span", { cls: "pill " + (!isConnected || !(g.domains || []).length ? "warn" : "ok"), text: badgeText }),
          el("span", { cls: "sp" }),
          lastSearch ? el("span", { cls: "muted last-search", text: "Last search: " + shortDate(lastSearch.at) + (lastSearch.found ? "" : ", nothing found") }) : null
        ),
        el("div", { cls: "btn-row" },
          sel,
          ...scopeChecks.map(x => x.lbl),
          allBtn,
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
      (inUse(aid) ? grantsCard : others).appendChild(box);
    }
    if (assistantIds.some(aid => !inUse(aid))) grantsCard.appendChild(others);
    page.appendChild(grantsCard);

    if (mailboxes.available && assistantIds.some(aid => grants[aid] && grants[aid].mode && grants[aid].mode !== "none")) {
      grantsCard.appendChild(el("p", {
        cls: "muted",
        text: "With messages on, an assistant can read its own mailbox and the shared one, and write to other assistants and to you. A message can mention anything its sender knows, so an assistant may learn things here that its access above leaves out. Restart the assistant after you change this.",
      }));
      grantsCard.appendChild(el("p", {
        cls: "muted",
        text: "With Mind Meld on, an assistant sees which assistants have a session open, and reads their progress reports from the scopes it can read. With Read and suggest it also writes reports itself. These are saved without asking you, and are kept apart from your memories.",
      }));
      grantsCard.appendChild(el("p", {
        cls: "muted",
        text: "With See what other sessions are doing on, an assistant can also read the last request, the last answer and the names of changed files from Claude Code and Codex sessions on this computer. It is off until you allow it.",
      }));
    }

    // Try a search as an assistant
    const testAidSel = el("select", { id: "test-assistant", cls: "field-select", "aria-label": "Assistant to test" });
    const testable = assistantIds.filter(inUse);
    for (const aid of testable) {
      testAidSel.add(new Option(assistantName(aid), aid));
    }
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

    if (testable.length) page.appendChild(el("div", { cls: "card" },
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
    ));

    return [top, el("div", { cls: "body" }, page)];
  }

  // --------------------------------------------------------------------------
  // View: Sync and backup
  // --------------------------------------------------------------------------

  function syncStateLine() {
    const gr = records.git_remote || {};
    const gitAvail = gr.git_available !== undefined ? gr.git_available : Boolean(STATE && STATE.git_setup && STATE.git_setup.available);
    const parts = [];
    if (!gitAvail) {
      parts.push("Your memories are only on this computer. Backups work without Git.");
    } else if (!gr.has_repo) {
      parts.push("Your memories are only on this computer.");
    } else if (!gr.has_remote) {
      parts.push("Your memories are only on this computer.");
    } else {
      parts.push("Connected to your repository.");
    }
    if (STATE && STATE.cloud_sync && STATE.cloud_sync.detected) {
      parts.push("This folder is inside a cloud folder such as OneDrive or iCloud, so AIKB does not upload from it.");
    }
    if (lastSyncSummary) {
      parts.push("Last sync: " + lastSyncSummary);
    }
    return parts.join(" ");
  }

  // Connect this AIKB to a private repository. Nothing is asked of GitHub until the person clicks.
  let connectOpen = false;
  let syncing = false;
  const notesAsk = el("div", { id: "notes-ask" });  // one for good: an open question is still there after a look at another screen
  const setSyncing = (on) => {
    syncing = on;
    const pressed = document.getElementById("btn-sync");  // the screen may have been drawn again since
    if (pressed) pressed.disabled = on;
  };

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
      const fine = res.status === "synced";
      syncOutput = recordSyncText(res);
      lastSyncSummary = res.message || "";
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
            const login = logins && logins.value || null;
            let res = await recordApi().remote_connect(url.value, login, null);
            if (res.organization) {
              if (!await recordConfirm("Everyone at " + res.organization + " may be able to read this", res.message + " Nothing was uploaded.", "Our team shares this AIKB"))
                return say("Not connected. Nothing was uploaded.");
              res = await recordApi().remote_connect(url.value, login, res.organization);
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
      el("p", { cls: "muted", text: "There is one copy of your memories, and it is here. A private repository keeps a second copy and brings them to your other computers. You can do this at any time." }));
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

  // The person's own changed notes, shown before a sync. Resolves to true to go on, false to stop.
  function askAboutNotes(place, res) {
    const CHANGES = { new: "new", edited: "edited", removed: "removed" };
    const PROBLEMS = { secret: "may contain a password or key", large: "too large to check for passwords" };
    const boxes = [];
    const row = (one) => {
      const box = el("input", { type: "checkbox", checked: one.kind === "note" && !one.problem, disabled: Boolean(one.problem && res.refuse) });
      boxes.push([box, one]);
      return el("label", { cls: "note-row" }, box, el("span", { cls: "note-path", text: one.path }),
        el("span", { cls: "muted", text: CHANGES[one.change] }),
        one.problem ? el("span", { cls: "note-problem", text: PROBLEMS[one.problem] }) : null);
    };
    const notes = res.files.filter((one) => one.kind === "note"), others = res.files.filter((one) => one.kind !== "note");
    return new Promise((resolve) => {
      const out = el("p", { cls: "connect-note", role: "status", "aria-live": "polite" });
      const save = el("button", { cls: "btn go", type: "button", on: async () => {
        const chosen = boxes.filter(([box]) => box.checked).map(([, one]) => ({ path: one.path, blob: one.blob }));
        save.disabled = true;
        const done = await recordApi().notes_save(chosen).catch(() => ({ message: "That did not work. Your notes are as they were." }));
        if (done.status === "ok") { place.replaceChildren(); return resolve(true); }
        const again = done.status === "notes_changed" ? await recordApi().notes_look().catch(() => ({})) : {};
        if (again.status === "ok") {  // the message comes with the new list, so the old one cannot be pressed again
          resolve(askAboutNotes(place, again));
          return place.prepend(el("p", { cls: "connect-note bad", role: "status", text: done.message }));
        }
        save.disabled = false;
        out.textContent = done.message;
        out.classList.add("bad");
      } });
      const count = () => {
        const n = boxes.filter(([box]) => box.checked).length;
        save.textContent = n ? "Save " + n + (n === 1 ? " file" : " files") + " and sync" : "Sync without these";
      };
      fill(place, el("div", { cls: "notes-ask", role: "group", "aria-label": "Your changed notes" },
        el("h3", { text: notes.length ? "Sync your changed notes too?" : "Sync your changed files too?" }),
        el("p", { cls: "muted", text: "The files you tick are saved and go to your repository, and from there to your other computers. The rest stay only here." }),
        el("div", { cls: "note-list" }, ...notes.map(row)),
        others.length ? el("details", { cls: "card-details", open: !notes.length }, el("summary", { text: others.length + (others.length === 1 ? " other file" : " other files") }),
          el("div", { cls: "details-body note-list" }, ...others.map(row))) : null,
        res.more ? el("p", { cls: "muted", text: "There are " + res.more + " more. They are listed the next time you sync." }) : null,
        res.left.length ? el("p", { cls: "muted", text: "Not listed, because only Git can finish them: " + res.left.slice(0, 5).join(", ") + (res.left.length > 5 ? " and " + (res.left.length - 5) + " more" : "") }) : null,
        el("div", { cls: "btn-row" }, save, el("button", { cls: "btn", type: "button", on: () => { place.replaceChildren(); resolve(false); } }, "Cancel")), out));
      for (const [box] of boxes) box.addEventListener("change", count);
      count();
      save.focus();
    });
  }

  function drawSync() {
    const prefs = (STATE && STATE.prefs) || {};
    const gitGuidance = (STATE && STATE.git_setup && STATE.git_setup.guidance) || "";

    const top = el("div", { cls: "top" },
      el("h1", { text: "Sync and backup" })
    );

    const page = el("div", { cls: "page" });

    // Current state in one line
    page.appendChild(el("div", { cls: "sync-status-line", id: "sync-state-line", text: syncStateLine() }));

    if (!(records.git_remote || {}).has_remote) page.appendChild(connectCard());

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

    // Git Sync
    const remoteName = el("input", { id: "sync-remote-name", cls: "field-input", type: "text", value: "origin" });
    const syncPush = el("input", { id: "sync-push", type: "checkbox", checked: true });
    const syncOut = el("pre", { id: "sync-output", cls: "code-out", text: syncOutput, hidden: !syncOutput });

    const checkOut = el("p", { cls: "connect-note", role: "status", "aria-live": "polite" });
    const showOutput = () => {
      const place = document.getElementById("sync-output");  // the screen may have been drawn again since
      if (place) { place.hidden = false; place.textContent = syncOutput; }
    };
    if ((records.git_remote || {}).has_remote) page.appendChild(el("div", { cls: "card", id: "connect-card" },
      el("h2", { text: "Your repository" }),
      el("p", {
        cls: "muted",
        text: "Your other computers get your memories from here. Sync brings in what changed there and uploads what changed here, and the messages between your agents too. AIKB shows your own changed notes before it uploads them.",
      }),
      el("div", { cls: "btn-row" },
        el("label", { cls: "check-inline" }, syncPush, "Upload my changes too, if AIKB can confirm that the repository is private")
      ),
      el("div", { cls: "btn-row" },
        el("button", {
          id: "btn-sync",
          disabled: syncing,
          cls: "btn go",
          type: "button",
          on: async () => {
            if (syncing || notesAsk.childElementCount) return;
            setSyncing(true);
            const upload = syncPush.checked;
            try {
            if (upload) {
              const changed = await recordApi().notes_look().catch(() => ({}));
              if ((changed.files || []).length && !await askAboutNotes(notesAsk, changed)) return;
            }
            syncOutput = "Syncing…";
            showOutput();
              let res = await recordApi().sync_committed(remoteName.value, upload, false);
              if (res.organization && await recordConfirm(
                "Everyone at " + res.organization + " may be able to read this",
                res.message + " Nothing was uploaded.", "Our team shares this AIKB")) {
                const kept = await recordApi().share_with_organization(res.organization, remoteName.value);
                res = kept.status === "ok" ? await recordApi().sync_committed(remoteName.value, upload, false) : kept;
              }
              if (res.status === "notes_conflict" && await recordConfirm("The same note was changed on two computers",
                res.files.join("\n") + "\n\nAIKB can keep both. Yours stays as it is, and the other version is saved beside it, so you can compare them and delete one.", "Keep both"))
                res = await recordApi().sync_committed(remoteName.value, upload, false, true);
              syncOutput = recordSyncText(res);
              lastSyncSummary = res.status === "ok"
                ? (res.message || "Succeeded.")
                : (res.message || "Could not finish.");
              showOutput();
              showToast(res.status === "ok" ? "Sync finished." : (res.message || "Sync could not finish."), res.status === "ok" ? "ok" : "warn");
              await refreshOverview(false);
            } catch (e) {
              syncOutput = "Sync could not finish. Your memories are safe on this computer. Try again.";
              lastSyncSummary = "Could not finish.";
              showOutput();
              showToast(syncOutput, "err");
            }
            finally { setSyncing(false); }
          },
        }, "Sync now"),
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
      notesAsk,
      syncOut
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
          el("p", { cls: "muted", text: "If you ever need the old version itself, it is this commit in your repository. If you use Sync, it is there too, for example on GitHub." }),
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
            el("div", { cls: "setting-desc", text: "Use A, E, R, L, J, K, Z, and / outside text fields." })
          ),
          el("label", { cls: "check-inline" }, shortcutCheck, singleKeyShortcuts ? "On" : "Off")
        ),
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
            el("div", { cls: "setting-desc", text: "AIKB tells you when one is out. It never installs anything by itself." })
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

    const newer = el("p", { cls: "muted", id: "updates-answer", role: "status", "aria-live": "polite", text: newerVersion ? "AIKB " + newerVersion + " is out." : "" });
    const getNew = el("button", { cls: "btn go", type: "button", id: "updates-open", hidden: !newerVersion, on: async () => {
      const res = await recordApi().updates_open();
      if (res.status !== "ok") newer.textContent = res.message;
    } }, "Open the download page");

    const feedback = (kind, label) => el("button", { cls: "btn", type: "button", on: async () => {
      const res = await recordApi().feedback_open(kind);
      if (res.status !== "ok") showToast(res.message, "err");
    } }, label);

    const page = el("div", { cls: "page" },
      el("div", { cls: "card" },
        el("h2", { text: "Your AIKB" }),
        el("div", { cls: "kv-list" },
          el("div", { cls: "kv-key", text: "Folder" }),
          el("div", { cls: "kv-val", text: ws.workspace_dir || "" }),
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
        el("div", { cls: "btn-row" }, el("button", { cls: "btn", type: "button", id: "updates-look", on: async (e) => {
          const button = e.currentTarget;
          button.disabled = true;
          newer.textContent = "Asking GitHub…";
          getNew.hidden = true;
          const res = await recordApi().updates_look().catch(() => ({ message: "AIKB could not check. Try again." }));
          newer.textContent = res.message;
          getNew.hidden = res.status !== "new" && !(newerVersion && res.status !== "current");
          if (res.status === "new" || res.status === "current") { updateAsk++; setNewer(res.version || ""); }
          button.disabled = false;
          button.focus();
        } }, "Check for a newer version"), getNew),
        newer
      ),
      el("div", { cls: "card" },
        el("h2", { text: "Send feedback" }),
        el("p", { cls: "muted", text: "Opens a form on GitHub in your browser. For a problem, the link gives GitHub your AIKB version and kind of computer. Nothing is posted until you submit the form. After that anyone can read it, so leave out anything private. You need a GitHub account." }),
        el("div", { cls: "btn-row" }, feedback("problem", "Report a problem"), feedback("idea", "Suggest an idea"))
      ),
      el("div", { cls: "card" },
        el("h2", { text: "Report about your setup" }),
        el("p", { cls: "muted", text: "AIKB can write a small file with its version, your system and what it checked. It holds none of your memories, notes or sign-ins. Nothing is sent: you decide who gets it. You can paste it into the form above." }),
        el("div", { cls: "btn-row" },
          el("button", { cls: "btn go", type: "button", on: async () => {
            const res = await recordApi().export_support_bundle();
            const fine = res.status === "ok" && (res.verified || {}).safe_to_share;
            supportOutput = JSON.stringify(res, null, 2);
            supOut.textContent = supportOutput;
            showToast(fine ? "Report made. AIKB checked that it holds nothing private." : "AIKB could not make a report that is safe to share.", fine ? "ok" : "err");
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
          el("div", { cls: "kv-val", text: "A Approve · E Edit · R Reject · L Later · J Next · K Previous · Z Undo" }),
          el("div", { cls: "kv-key", text: "Memories" }),
          el("div", { cls: "kv-val", text: "/ Search · J/K Move · Enter Open · E Edit · Esc Back · " + SAVE_KEYS + " Save" })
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

  async function changeMessages(action, all = false) {
    if (busy) return;
    const api = recordApi();
    const box = msgBox;
    const ids = all ? null : [...msgSelected.rows.keys()];
    const count = ids === null ? msgList.total : ids.length;
    if (!count) return;
    busy = true;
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
      busy = false;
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
    busy = true;
    try {
      let res = await recordApi().messages_send(toVal, subject, body, false);
      if (res && res.status === "confirm") {
        const ok = await recordConfirm(
          "Review before sending",
          (res.reasons || [res.message]).join("\n"),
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
      busy = false;
    }
  }

  async function archiveOpenMessage() {
    if (!openMsg || openMsg.archived || busy) return;
    busy = true;
    const target = openMsg;
    try {
      const res = await recordApi().messages_archive(target.box, target.id);
      if (!res || res.status !== "ok") {
        showToast((res && res.message) || "Could not archive message.", "err");
        return;
      }
      openMsg = null;
      const undoToken = res.undo_token;
      showToast("Message archived.", "ok", undefined, undoToken ? {
        label: "Undo",
        onClick: () => undoArchiveMessage(undoToken),
      } : null);
      await loadMessagesView(false, "list-row");
    } catch (_) {
      showToast("Could not archive message.", "err");
    } finally {
      busy = false;
    }
  }

  async function undoArchiveMessage(token) {
    if (!token) return;
    while (busy) await new Promise(r => setTimeout(r, 50));  // the list may still be loading: the click counts
    busy = true;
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
      busy = false;
    }
  }

  function drawComposeMessage() {
    const agentBoxes = (msgMeta.boxes || []).filter(b => b.kind === "inbox" && b.key !== "owner");
    const toSel = el("select", { id: "msg-to", cls: "field-select", "aria-label": "To" });
    for (const b of agentBoxes) {
      toSel.add(new Option(b.label, b.label));
    }
    toSel.add(new Option("Everyone", "broadcast"));
    toSel.add(new Option("Other agent…", "__other__"));

    const currentBoxObj = (msgMeta.boxes || []).find(b => b.key === msgBox);
    const known = name => [...toSel.options].some(o => o.value === name);
    const startTo = msgDraft ? msgDraft.to : currentBoxObj && currentBoxObj.label;
    toSel.value = known(startTo) ? startTo : startTo && msgDraft ? "__other__" : agentBoxes.length ? agentBoxes[0].label : "broadcast";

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
      actionBtn("Cancel", "", () => leaveEditAndRun(() => { composingMsg = false; draw("primary"); })),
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
      !m.archived ? actionBtn("Archive", "", archiveOpenMessage, "", { "data-focus": "primary" }) : null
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
        ? el("button", { cls: "btn", type: "button", on: () => changeMessages("read", true) }, "Mark all as read") : null,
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
        ...(msgBox === "owner" ? [["Mark read", () => changeMessages("read")], ["Mark unread", () => changeMessages("unread")]] : []),
        msgBox === "archive" ? ["Remove for good", () => changeMessages("delete")] : ["Archive", () => changeMessages("archive")],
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
        if (selection) {
          paneChildren.push(el("div", { cls: "msg-select-row" },
            el("label", {}, selection.checkbox(m.id, m.summary || "message")), row));
        } else {
          paneChildren.push(row);
        }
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

  // The window looks again by itself, so what is open stays open, and the keyboard stays where it was.
  function drawMeldAgain(focusTarget) {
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
      clearTimeout(searchTimer);
      past.look++;  // what still runs belongs to the old words
      searchTimer = setTimeout(() => { past.words = past.typed.trim(); if (view === "past" && !past.open) searchPast(); }, 450);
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

  async function step(delta) {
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
      if (memorySelected) return;
      let list = records.memories || [];
      if (!list.length) return;
      if (openMemory) {
        const idx = list.findIndex(m => m.memory === openMemory.memory);
        const target = (idx < 0 ? 0 : idx) + delta;
        if (target >= list.length && records.next_page != null && !loadingMore) {
          await loadMemories(true, true);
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
          list = records.memories || [];
        }
        listAt = Math.max(0, Math.min(list.length - 1, target));
        draw("list-row");
      }
      return;
    }
    if (view === "note") {
      if (openNote && !openNote.listed) return;  // a guide, which is not one of the rows
      let list = noteList.notes;
      if (noteAt + delta >= list.length && noteList.next != null) {
        const open = openNote;
        await loadNotes(true);
        if (view !== "note" || openNote !== open) return;
        list = noteList.notes;
      }
      const at = Math.max(0, Math.min(list.length - 1, noteAt + delta));
      if (!list.length || (at === noteAt && openNote)) return;
      if (openNote) return readNote(list[at], at);
      noteAt = at;
      draw("list-row");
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
    node ||= mainEl.querySelector('[data-focus="' + CSS.escape(target) + '"]');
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
    syncMenuSlim();
    if (!keepMenu) drawMenu();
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
    else nodes = drawHelp();
    fill(mainEl, ...nodes);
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
    if (view === "msg" && !composingMsg && !busy) loadMessagesView(false);
    if (view === "meld" && !busy) loadMeld();
    if (view === "note" && !openNote && noteList.next == null && !noteGuides) loadNotes(false);  // back from a text editor, perhaps
    if (view === "mem" && !busy) lookAtFiles();  // back from a text editor, perhaps
  });

  window.addEventListener("keydown", e => {
    const dialog = $("record-dialog");
    if (dialog && dialog.open) return;

    const tag = e.target && e.target.tagName;
    const typing = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (e.target && e.target.isContentEditable);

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

    if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
    if (!singleKeyShortcuts) return;

    const k = e.key.toLowerCase();
    if (view === "inbox" && inboxSelected && ["a", "e", "r", "l", "j", "k"].includes(k)) return;
    if (k === "/" && ((view === "mem" && !openMemory && !adding) || (view === "note" && !openNote) || (view === "past" && !past.open))) {
      e.preventDefault();
      const q = $("q") || $("note-q") || $("past-q");
      if (q) q.focus();
      return;
    }
    if (k === "j") {
      step(1);
    } else if (k === "k") {
      step(-1);
    } else if (k === "z" && lastUndoRevision) {
      runUndo(lastUndoRevision);
    } else if (k === "e") {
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
    } else if (k === "enter" && view === "mem" && !openMemory && !adding && !memorySelected && e.target === document.body) {
      const m = (records.memories || [])[listAt];
      if (m) {
        openMemory = m;
        shownFact = "";
        draw("primary");
      }
    } else if (k === "enter" && view === "note" && !openNote && e.target === document.body) {
      if (noteList.notes[noteAt]) readNote(noteList.notes[noteAt], noteAt);
    } else if (k === "enter" && view === "msg" && !openMsg && !composingMsg && e.target === document.body) {
      const m = (msgList.items || [])[msgAt];
      if (m) openMessage(m);
    } else if (view === "inbox" && !editing) {
      const p = inboxRows()[inboxAt];
      if (!p || p.unreadable) return;
      if (k === "a") decideInbox(p, "approve");
      else if (k === "r") decideInbox(p, "reject");
      else if (k === "l") decideInbox(p, "later");
    }
  });

  // Boot on pywebviewready
  window.addEventListener("pywebviewready", async () => {
    try {
      await refreshOverview(false);
      // Open on Inbox when something waits, on Notes when that is all there is, as after an upgrade, else on Memories
      const waits = (records.inbox || []).length > 0;
      if (!waits && !(records.memories || []).length && !records.first_steps) await loadNotes(false);
      else loadNotes(false);
      if (!chosen) view = waits ? "inbox" : !(records.memories || []).length && !(records.unfinished || []).length && noteList.total ? "note" : "mem";
      if (chosen) drawMenuInPlace();  // what the person opened stays as it is
      else draw();
      lookAtFiles();
      lookForUpdate();
      setInterval(lookForUpdate, 3600000);  // AIKB stays open for days; most of these reach nobody
      watchModel();
    } finally {
      window.__aikbPreviewReady = true;
    }
  });
})();
