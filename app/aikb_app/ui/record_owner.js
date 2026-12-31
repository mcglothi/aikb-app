/* Owner actions for format 3 only. */
const recordField = id => document.getElementById(id);
const recordApi = () => window.pywebview.api;
let recordPageRequest = 0;
let recordNextPage = null;
let recordSearchTimer;

function recordButton(label, action, id) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "btn";
  button.textContent = label;
  if (id) button.id = id;
  return recordWire(button, action);
}

function recordWire(button, action) {
  const id = button.id;
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await action(); }
    catch (e) { announce("Could not complete the action. Refresh and try again.", "err"); }
    finally {
      button.disabled = false;
      if (document.activeElement === document.body) {
        (recordField(id) || (button.isConnected ? button : recordField("record-search")))?.focus();
      }
    }
  });
  return button;
}

function recordLabel(element, about) {
  element.setAttribute("aria-label", element.textContent + ": " + about);
  return element;
}

function recordButtons(...buttons) {
  const group = document.createElement("div");
  group.className = "btn-row";
  group.append(...buttons);
  return group;
}

function recordText(host, text) {
  const line = document.createElement("div");
  line.textContent = text;
  host.appendChild(line);
  return line;
}

let recordScopeNames = {};  // the owner's own names for scopes

function recordScope(scope) {
  if (Object.hasOwn(recordScopeNames, scope || "")) return recordScopeNames[scope];
  const [parent, ...rest] = (scope || "").split("/");
  if (rest.length && Object.hasOwn(recordScopeNames, parent)) return recordScopeNames[parent] + " / " + recordScope(rest.join("/"));
  return (scope || "").split("/").map(part =>
    part.charAt(0).toUpperCase() + part.slice(1)).join(" / ");
}

function recordDate(date) {
  return date ? new Date(date).toLocaleString([], {dateStyle: "medium", timeStyle: "short"}) : "Date unavailable";
}

let recordAnswered = null;  // settles the question on the screen, with its own answer only
function recordConfirm(title, text, label) {
  const dialog = recordField("record-dialog");
  recordAnswered?.();  // its "close" may still be on the way
  const previous = document.activeElement;
  recordField("record-dialog-title").textContent = title;
  recordField("record-dialog-text").textContent = text;
  recordField("record-dialog-confirm").textContent = label;
  dialog.returnValue = "cancel";
  return new Promise(resolve => {
    const closed = () => {
      if (dialog.open) return;  // the late "close" of the question before this one
      recordAnswered();
      // The page may have been drawn again behind the question
      (previous?.isConnected || !previous?.id ? previous : document.getElementById(previous.id))?.focus();
    };
    recordAnswered = () => {
      recordAnswered = null;
      dialog.removeEventListener("close", closed);
      resolve(dialog.returnValue === "confirm");
    };
    dialog.addEventListener("close", closed);
    dialog.showModal();
  });
}

/** The checks' own words, in plain ones. */
function recordReason(reason) {
  const hint = /^Advisory sensitivity hint\(s\): (.*) — review carefully/.exec(reason);
  return hint ? "Mentions “" + hint[1].split(", ").join("”, “") + "”. Check that it holds no password or key." : reason;
}

function recordAffected(result) {
  return [
    ...Object.values(result.affected || {}).filter(([before, after]) => before !== after).map(([before, after]) =>
      (before ?? "(no memory)") + " → " + (after ?? "(no memory)")),
    ...Object.values(result.affected_topics || {}).map(([before, after]) => "Topic: " + (before || "No topic") + " → " + (after || "No topic")),
  ].join("\n");
}

async function recordMayKeep(text, topic) {
  const preview = await recordApi().record_screen(text, false, topic);
  const verdict = preview.items?.[0];
  if (!verdict || verdict.status === "blocked") {
    announce(preview.message || "This looks like a password, key or hidden instruction, so AIKB did not save it.", "warn");
    return false;
  }
  return verdict.status !== "warn" || await recordConfirm("Review before saving", verdict.reasons.map(recordReason).join("\n"), "Save");
}

async function recordUndo(revision) {
  let preview = await recordApi().record_preview_undo(revision);
  while (preview.status === "ok" || preview.status === "confirmation_required") {
    if ((preview.needs_confirmation || preview.status === "confirmation_required") &&
        !await recordConfirm("Undo this change?", "This may affect later changes.\n" + recordAffected(preview), "Undo")) return;
    const result = await recordApi().record_undo(revision, preview.confirmation);
    if (result.status === "confirmation_required") { preview = result; continue; }
    if (result.status === "ok") {
      const message = "Change undone" + (Object.keys(result.affected || {}).length ? " · " + recordAffected(result) : "");
      await recordChanges({status: "ok", changes: [{message, revision: result.undoable ? result.revision : null}]});
    } else announce(result.message || result.status, "warn");
    return;
  }
  announce(preview.status === "already_undone" ? "Already undone" : preview.message || "Undo unavailable", "warn");
}

async function recordChanges(result) {
  const host = recordField("record-changes");
  host.replaceChildren();
  for (const change of result.changes || []) {
    const line = recordText(host, change.message + " ");
    if (change.revision) line.appendChild(recordLabel(recordButton("Undo", () => recordUndo(change.revision)), change.message));
  }
  if (result.message) recordText(host, result.message);
  announce(result.message || (result.changes || []).map(c => c.message).join(". ") || "Change finished",
    result.status === "ok" ? "ok" : "err");
  if (result.status === "ok" || result.status === "changed" || result.changes?.length) await loadRecordPage();
}

async function recordAdd(text, paste) {
  const scopeField = recordField("record-scope");
  let scope = scopeField.value;
  if (scope === "new") {
    const project = recordField("record-project").value.trim().toLowerCase().replace(/\s+/g, "-");
    if (!/^[a-z0-9][a-z0-9_-]{0,58}$/.test(project)) {
      announce("Enter a project name using letters, numbers, spaces or hyphens.", "warn");
      recordField("record-project").focus();
      return;
    }
    scope = "work/" + project;
  }
  const preview = await recordApi().record_screen(text, paste);
  if (preview.status !== "ok") { announce(preview.message, "warn"); return; }
  if (!preview.items.length) { announce("Enter a memory first.", "warn"); return; }
  const flagged = preview.items.filter(item => item.status !== "clean");
  if (flagged.length) {
    const summary = flagged.map(item => item.text + "\n" + item.reasons.join("\n")).join("\n\n");
    if (!await recordConfirm("Review before saving", summary + "\nBlocked text will be skipped.", "Save")) return;
  }
  const result = await recordApi().record_add(text, scope, paste, true);
  if (result.status === "ok") {
    recordField(paste ? "record-paste" : "record-text").value = "";
    if (scopeField.value === "new") {
      scopeField.add(new Option(recordScope(scope), scope));
      scopeField.value = scope;
      recordField("record-project-fields").hidden = true;
    }
  }
  await recordChanges(result);
}

function recordOptions(scopes) {
  for (const [id, first, last] of [["record-scope", [], [["new", "New work project…"]]],
    ["record-filter-scope", [["", "All scopes"]], []]]) {
    const field = recordField(id);
    const value = field.value;
    field.replaceChildren();
    for (const [key, label] of [...first, ...[...new Set(["personal", "work", ...scopes])]
      .map(s => [s, recordScope(s)]), ...last]) field.add(new Option(label, key));
    if ([...field.options].some(option => option.value === value)) field.value = value;
  }
}

function recordEdit(row, memory, edit, store = (text, topic) => recordApi().record_replace(memory.memory, text, memory.tips, true, topic), decide = null) {
  const form = document.createElement("form");
  const label = document.createElement("label");
  label.textContent = "New text";
  const input = document.createElement("textarea");
  input.value = memory.value ?? "";
  input.id = "record-edit-text-" + memory.memory;
  label.htmlFor = input.id;
  const topic = document.createElement("input");
  topic.type = "text";
  topic.maxLength = 60;
  topic.placeholder = "Topic (optional)";
  topic.setAttribute("aria-label", "Topic (optional)");
  topic.value = memory.topic || "";
  form.append(label, input, topic);
  const cancel = recordButton("Cancel", () => { form.remove(); edit.hidden = false; edit.focus(); });
  const save = recordButton("Save", async () => {
    const text = input.value.trim();
    if (!text) { announce("Enter the new memory text.", "warn"); input.focus(); return; }
    if (decide) { await decide(text, topic.value.trim()); return; }  // it screens the text and asks for itself
    if (!await recordMayKeep(text, topic.value.trim())) { input.focus(); return; }
    await recordChanges(await store(text, topic.value.trim()));
    (recordField(edit.id) || recordField("record-search")).focus();
  });
  form.addEventListener("submit", event => { event.preventDefault(); save.click(); });
  form.append(recordButtons(save, cancel));
  row.append(form);
  edit.hidden = true;
  input.focus();
}

async function recordChoose(host, memory) {
  const result = await recordApi().record_choices(memory.memory);
  host.replaceChildren();
  if (result.status !== "ok") { recordText(host, result.message); return; }
  const settle = (text, scope, topic) => recordApi().record_settle(memory.memory, text, scope, result.tips, true, topic);
  const scopes = new Set(result.choices.map(choice => choice.scope));
  for (const choice of result.choices) {
    const line = recordText(host, "");
    line.style.marginTop = "12px";
    recordText(line, choice.text ?? "Deleted").style.color = "var(--fg)";
    if (choice.topic) recordText(line, choice.topic);
    recordText(line, (scopes.size > 1 ? recordScope(choice.scope) + " · " : "") + recordDate(choice.date));
    line.append(recordButtons(choice.text == null
      ? recordButton("Keep it deleted", async () => recordChanges(await recordApi().record_delete(memory.memory, result.tips)))
      : recordLabel(recordButton("Keep this", async () => {
          if (await recordMayKeep(choice.text, choice.topic || "")) await recordChanges(await settle(choice.text, choice.scope, choice.topic || ""));
        }), choice.text)));
  }
  const other = recordButton("Write another", () => recordEdit(host, memory, other,
    (text, topic) => settle(text, result.choices.find(c => c.text != null)?.scope ?? result.choices[0].scope, topic)), "record-other-" + memory.memory);
  const buttons = [other];
  if (result.choices.every(choice => choice.text != null))
    buttons.push(recordButton("Delete", async () => recordChanges(await recordApi().record_delete(memory.memory, result.tips))));
  host.append(recordButtons(...buttons));
}

function renderRecordHistory(host, detail) {
  const history = detail.history;
  const byRevision = new Map(history.map(h => [h.revision, h]));
  // Parent links order changes made within the same second.
  const ordered = [], seen = new Set();
  function visit(h) {
    if (!h || seen.has(h.revision)) return;
    seen.add(h.revision);
    for (const parent of h.entry.parents || []) visit(byRevision.get(parent));
    ordered.push(h);
  }
  [...history].sort((a, b) => (a.record.created_at || "").localeCompare(b.record.created_at || "")).forEach(visit);
  for (const h of ordered.reverse()) {
    const earlier = (h.entry.parents || []).map(p => byRevision.get(p)?.entry.value).filter(v => v != null);
    const label = h.label;
    const line = recordText(host, label + " · " + recordDate(h.record.created_at) +
      (h.active && !h.dismissed ? "" : " · Inactive"));
    if (earlier.length && h.entry.kind !== "add") recordText(line, "Previous: " + earlier.join(" / "));
    if (h.entry.value != null) recordText(line, h.entry.value);
    if (h.entry.topic) recordText(line, h.entry.topic);
    if (h.can_undo) {
      line.appendChild(recordLabel(recordButton("Undo", () => recordUndo(h.revision)), label + " " + (h.entry.value ?? "")));
    }
  }
}

function renderRecordRow(host, memory, result) {
  const row = document.createElement("div");
  row.className = "item-row";
  recordText(row, memory.text ?? "Memory needs review").style.cssText = "color: var(--fg); font-size: 15px";
  if (memory.topic) recordText(row, memory.topic);
  recordText(row, recordScope(memory.scope) + " · " + recordDate(memory.date) +
    (memory.deleted ? " · Deleted" : memory.value === null ? " · Needs review" : ""));
  for (const code of memory.reasons) recordText(row, result.warnings?.[code] || code);
  if (memory.value !== null) {
    const edit = recordButton("Edit", () => recordEdit(row, memory, edit), "record-edit-" + memory.memory);
    row.append(recordButtons(recordLabel(edit, memory.value), recordLabel(recordButton("Delete", async () => {
      if (await recordConfirm("Delete memory?", memory.value + "\nOlder copies stay in the history and in backups.", "Delete"))
        await recordChanges(await recordApi().record_delete(memory.memory, memory.tips));
    }, "record-delete-" + memory.memory), memory.value)));
  }
  if (memory.value === null && !memory.deleted &&
      memory.reasons.some(code => ["disputed", "rejected", "missing_parent"].includes(code))) {
    const choices = document.createElement("div");
    const choose = recordButton("Choose", () => recordChoose(choices, memory), "record-choose-" + memory.memory);
    choices.append(recordButtons(choose));
    row.append(choices);
  }
  const history = document.createElement("details");
  const heading = document.createElement("summary");
  heading.textContent = "History";
  heading.id = "record-history-" + memory.memory;
  recordLabel(heading, memory.text ?? "memory that needs review");
  history.appendChild(heading);
  const body = recordText(history, "");
  history.addEventListener("toggle", async () => {
    if (!history.open || body.dataset.loaded) return;
    body.dataset.loaded = "yes";
    body.textContent = "Loading history…";
    try {
      const detail = await recordApi().record_history(memory.memory);
      body.textContent = "";
      if (detail.status === "ok") renderRecordHistory(body, detail);
      else { recordText(body, detail.message); delete body.dataset.loaded; }
    } catch (e) { body.textContent = "Could not load history."; delete body.dataset.loaded; }
  });
  row.appendChild(history);
  host.appendChild(row);
}

async function recordInboxDecision(proposal, action, text = null, topic = null) {
  const decide = confirmed => recordApi().record_inbox_decide(proposal.id, action, text, proposal.seen, confirmed, topic);
  let result = await decide(null);
  if (result.status === "confirm") {
    if (!await recordConfirm("Review before saving", result.reasons.join("\n"), "Approve")) return;
    result = await decide(result.reasons);
  }
  await recordChanges(result);
  for (const memory of result.delete_matches || []) {
    if (await recordConfirm("Delete saved memory too?", memory.text +
        "\nOlder copies stay in the history and in backups.", "Delete"))
      await recordChanges(await recordApi().record_delete(memory.memory, memory.tips));
  }
}

function renderInbox(host, proposals) {
  const title = document.createElement("h3");
  title.textContent = "Waiting for you (" + proposals.length + ")";
  host.append(title);
  for (const proposal of proposals) {
    const row = document.createElement("div");
    row.className = "item-row";
    if (proposal.unreadable) {
      recordText(row, "A suggestion could not be read.");
      row.append(recordButtons(recordButton("Discard", async () => {
        if (await recordConfirm("Discard this suggestion?", "Its file is damaged and cannot be shown.", "Discard"))
          await recordInboxDecision(proposal, "discard");
      })));
      host.append(row);
      continue;
    }
    recordText(row, proposal.text).style.color = "var(--fg)";
    if (proposal.topic) recordText(row, proposal.topic);
    recordText(row, proposal.assistant + " · " + recordScope(proposal.scope));
    if (proposal.rejected) recordText(row, "You rejected this before");
    for (const warning of proposal.screening) recordText(row, warning);
    const edit = recordButton("Edit", () => recordEdit(row, {memory: proposal.id, value: proposal.text, topic: proposal.topic}, edit,
      null, (text, topic) => recordInboxDecision(proposal, "approve", text, topic)));
    row.append(recordButtons(
      recordButton("Approve", () => recordInboxDecision(proposal, "approve")),
      edit,
      recordButton("Reject", () => recordInboxDecision(proposal, "reject")),
      recordButton("Later", async () => {
        await recordApi().record_inbox_decide(proposal.id, "later");
        row.hidden = true;
      })));
    host.append(row);
  }
}

function renderRecordPage(result, append = false) {
  const host = recordField("memories-list");
  recordField("record-more")?.remove();
  if (!append) {
    host.replaceChildren();
    recordOptions(result.scopes || []);
    if (result.inbox) renderInbox(host, result.inbox);
    if (result.message) recordText(host, result.message);
    for (const pending of result.unfinished || []) {
      const row = recordText(host, "Unfinished save · " + (pending.text ?? pending.kind ?? "Unreadable save") +
        " · " + recordScope(pending.scope));
      recordText(row, pending.message || pending.why);
      row.className = "item-row";
      row.append(recordButtons(recordButton("Save again", async () => {
        const res = await recordApi().record_retry(pending.id);
        await recordChanges({...res, changes: res.status === "ok" ? [{message: "Save finished"}] : []});
      }), recordButton("Discard", async () => {
        if (await recordConfirm("Discard unfinished save?", pending.text || "Unfinished save", "Discard"))
          await recordChanges(await recordApi().record_discard(pending.id));
      })));
    }
  }
  for (const memory of result.memories || []) renderRecordRow(host, memory, result);
  for (const rejection of result.rejections || []) {
    const row = recordText(host, "Rejection · " + recordDate(rejection.date) +
      (rejection.text ? " · " + rejection.text : ""));
    row.appendChild(recordLabel(recordButton("Undo rejection", () => recordUndo(rejection.revision)), rejection.text || recordDate(rejection.date)));
  }
  const badge = recordField("badge-ws");
  if (result.status === "ok") {
    badge.textContent = result.active_count + (result.active_count === 1 ? " memory" : " memories") +
      (result.needs_review ? " · " + result.needs_review + " to review" : " · History OK");
    badge.className = result.needs_review ? "badge warn" : "badge ok";
  }
  recordNextPage = result.next_page;
  if (recordNextPage != null) host.appendChild(recordButton("Show more", () => loadRecordPage(true), "record-more"));
  if (!host.children.length) recordText(host, "No matching memories.");
}

async function loadRecordPage(append = false, announceResults = false) {
  const request = ++recordPageRequest;
  const result = await recordApi().record_overview(recordField("record-search").value,
    recordField("record-filter-scope").value, recordField("record-deleted").checked, append ? recordNextPage : null);
  if (request !== recordPageRequest) return;
  renderRecordPage(result, append);
  if (append || announceResults) announce(result.message ||
    (result.memories || []).length + " memories loaded.", result.status === "ok" ? "ok" : "err");
}

function renderRecordMemories(ws) {
  ++recordPageRequest;
  if (recordField("record-search").value || recordField("record-filter-scope").value || recordField("record-deleted").checked) {
    loadRecordPage();
  } else renderRecordPage(ws.records);
}

function wireRecordEvents() {
  recordWire(recordField("record-add"), () => recordAdd(recordField("record-text").value, false));
  recordWire(recordField("record-add-paste"), () => recordAdd(recordField("record-paste").value, true));
  recordField("record-scope").addEventListener("change", () => {
    recordField("record-project-fields").hidden = recordField("record-scope").value !== "new";
    if (recordField("record-scope").value === "new") recordField("record-project").focus();
  });
  recordField("record-search").addEventListener("input", () => {
    clearTimeout(recordSearchTimer);
    ++recordPageRequest;
    recordSearchTimer = setTimeout(() => loadRecordPage(false, true), 200);
  });
  for (const id of ["record-filter-scope", "record-deleted"])
    recordField(id).addEventListener("change", () => loadRecordPage(false, true));
}

function recordSyncText(result) {
  const count = (n, what) => `${n} ${n === 1 ? "change" : "changes"} ${what}.`;
  const lines = [result.message || "Sync could not finish. Your memories are safe on this computer. Try again."];
  if (result.files) lines.push(`Files: ${result.files.join(", ")}`);
  for (const [path, copy] of Object.entries(result.kept || {})) lines.push(`Kept both versions of ${path}. The one from your other computer is ${copy}`);
  if (result.received) lines.push(count(result.received, "received"));
  if (result.pushed && result.saved) lines.push(count(result.saved, "uploaded"));
  if (result.unfinished) lines.push(`${result.unfinished} unfinished ${result.unfinished === 1 ? "save is" : "saves are"} not synced. See the Memories tab.`);
  if (result.complete === false) lines.push("Some memories need your attention. Open Memories to see them.");
  if (result.warning) lines.push(result.warning);
  return lines.join("\n");
}
