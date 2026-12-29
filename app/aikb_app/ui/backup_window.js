/* Format 3 backup, check, and restore UI. Reuses helpers from record_owner.js. */

function backupCountLabel(n, one, many) {
  return n + " " + (n === 1 ? one : many);
}

function backupBanner(host, kind, text) {
  const banner = document.createElement("div");
  banner.className = "banner " + kind;
  banner.textContent = text;
  host.appendChild(banner);
}

function backupList(host, heading, lines) {
  if (!lines.length) return;
  const title = recordText(host, heading);
  title.style.fontWeight = "600";
  title.style.marginTop = "8px";
  for (const line of lines) recordText(host, "• " + line);
}

function backupLeftOutLines(items) {
  return (items || []).map(item => item.path + " — " + (item.reason_text || item.reason));
}

function setBackupBusy(busy, message) {
  for (const id of ["backup-now", "backup-check", "backup-restore", "export-run"]) {
    const btn = recordField(id);
    if (btn) btn.disabled = busy;
  }
  if (busy && message) {
    const host = recordField("record-backup-result");
    host.replaceChildren();
    recordText(host, message);
  }
}

function renderBackupCreateResult(res) {
  const host = recordField("record-backup-result");
  host.replaceChildren();
  if (res.status === "cancelled") {
    recordText(host, "Backup cancelled.");
    announce("Backup cancelled.");
    return;
  }
  if (res.status === "error") {
    backupBanner(host, "err", res.message || "Backup could not be created.");
    announce(res.message || "Backup could not be created.", "err");
    return;
  }
  const complete = res.status === "ok" && res.complete;
  if (complete) {
    backupBanner(host, "ok", "Backup saved and checked.");
    announce("Backup saved and checked.", "ok");
  } else {
    backupBanner(host, "warn", "Backup is incomplete — some files were left out.");
    announce("Backup is incomplete. Some files were left out.", "warn");
  }
  recordText(host, "Saved to: " + res.archive_path);
  recordText(host, "Included: " + backupCountLabel(res.notes_count, "note", "notes") +
    " and " + backupCountLabel(res.records_count, "memory", "memories") + ".");
  recordText(host, complete
    ? "AIKB read the backup again after writing it. Everything is there."
    : "AIKB read the backup again after writing it. The files listed below are not in it.");
  backupList(host, "Left out of this backup:", backupLeftOutLines(res.left_out));
}

function renderBackupCheckResult(res) {
  const host = recordField("record-backup-result");
  host.replaceChildren();
  if (res.status === "cancelled") {
    recordText(host, "Backup check cancelled.");
    announce("Backup check cancelled.");
    return;
  }
  if (res.status === "error") {
    backupBanner(host, "err", res.message || "Backup could not be checked.");
    announce(res.message || "Backup could not be checked.", "err");
    return;
  }
  if (res.intact && res.complete) {
    backupBanner(host, "ok", "Backup is intact.");
    announce("Backup is intact.", "ok");
  } else if (res.intact) {
    backupBanner(host, "warn", "The backup is not damaged, but some files were already left out when it was made.");
    announce("The backup is not damaged, but some files were already left out when it was made.", "warn");
  } else if (res.can_restore) {
    backupBanner(host, "warn", "Backup has damaged files.");
    announce("Backup has damaged files.", "warn");
  } else {
    backupBanner(host, "err", "This backup is damaged and cannot be restored. Try an older one.");
    announce("Backup is not intact.", "err");
  }
  recordText(host, "File: " + res.archive_path);
  recordText(host, "Created: " + recordDate(res.created_at));
  recordText(host, "Contents: " + backupCountLabel(res.notes_count, "note", "notes") +
    " and " + backupCountLabel(res.records_count, "memory", "memories") + ".");
  backupList(host, "Damaged notes:", res.damaged_notes || []);
  backupList(host, "Damaged memory records:", res.damaged_records || []);
  const otherProblems = (res.problems || [])
    .filter(p => p.code !== "damaged_note" && p.code !== "damaged_record")
    .map(p => p.message);
  backupList(host, "Problems found:", otherProblems);
  backupList(host, "Left out when this backup was created:", backupLeftOutLines(res.left_out));
}

function renderBackupRestoreResult(res) {
  const host = recordField("record-backup-result");
  host.replaceChildren();
  if (res.status === "cancelled") {
    recordText(host, "Restore cancelled.");
    announce("Restore cancelled.");
    return;
  }
  if (res.status === "error") {
    backupBanner(host, "err", res.message || "Restore could not finish.");
    backupList(host, "Problems found:", (res.problems || []).map(p => p.message));
    announce(res.message || "Restore could not finish.", "err");
    return;
  }
  if (res.status !== "ok") {  // damaged after it was looked at: AIKB asks again before it leaves anything out
    const said = "Nothing was restored. The backup has been damaged since AIKB looked at it. Choose Restore a backup again to see what is left.";
    backupBanner(host, "err", said);
    backupList(host, "Damaged notes:", res.damaged_notes || []);
    backupList(host, "Damaged memory records:", res.damaged_records || []);
    announce(said, "err");
    return;
  }
  const skipped = [...(res.skipped_notes || []).map(n => "Note: " + n),
    ...(res.damaged_records || []).map(r => "Memory record: " + r)];
  const partial = skipped.length > 0 || !res.complete;
  backupBanner(host, partial ? "warn" : "ok",
    skipped.length ? "Restored everything that was not damaged."
      : res.complete ? "Backup restored." : "Backup restored (some files were left out when it was created).");
  announce(skipped.length ? "Restored everything that was not damaged." : "Backup restored.",
    partial ? "warn" : "ok");
  recordText(host, "Restored to: " + res.destination);
  recordText(host, "Restored: " + backupCountLabel(res.notes_restored, "note", "notes") +
    " and " + backupCountLabel(res.records_restored, "memory", "memories") + ".");
  backupList(host, "Renamed files:", (res.renamed || []).map(r => r.old + " → " + r.new));
  backupList(host, "Skipped damaged items:", skipped);
  backupList(host, "Left out when this backup was created:", backupLeftOutLines(res.left_out));
  offerToOpen(host);
}

function offerToOpen(host) {
  const button = recordButton("Open this folder from now on", async () => {
    button.disabled = true;
    let res;
    try {
      res = await recordApi().open_finished_folder();
    } catch (e) {
      res = {status: "error", message: "Could not switch to that folder. Try again."};
    }
    const ok = res.status === "ok";
    button.disabled = ok;
    answer.textContent = res.message;
    announce(res.message, ok ? "ok" : "err");
  });
  host.append(recordButtons(button));
  const answer = recordText(host, "");
}

async function runBackupAction(busyMessage, work) {
  setBackupBusy(true, busyMessage);
  try {
    await work();
  } catch (e) {
    const host = recordField("record-backup-result");
    host.replaceChildren();
    backupBanner(host, "err", "That did not finish. Your AIKB was not changed. Try again.");
    announce("That did not finish. Your AIKB was not changed. Try again.", "err");
  } finally {
    setBackupBusy(false);
  }
}

async function runBackupCreate() {
  await runBackupAction("Creating and checking backup…", async () => {
    renderBackupCreateResult(await recordApi().backup_create());
  });
}

async function runBackupCheck() {
  await runBackupAction("Checking backup…", async () => {
    renderBackupCheckResult(await recordApi().backup_check());
  });
}

async function runBackupRestore() {
  await runBackupAction("Checking backup for restore…", async () => {
    const prep = await recordApi().backup_restore_prepare();
    if (prep.status !== "ready" && prep.status !== "damaged") {
      renderBackupRestoreResult(prep);
      return;
    }
    const summaryLines = [
      "Backup: " + prep.backup_path,
      "Created: " + recordDate(prep.created_at),
      "Contents: " + backupCountLabel(prep.notes_count, "note", "notes") +
        " and " + backupCountLabel(prep.records_count, "memory", "memories"),
      "Restore into: " + prep.target_path,
    ];
    if (!prep.complete) summaryLines.push("Some files were already left out when this backup was made.");
    if (prep.left_out && prep.left_out.length) {
      summaryLines.push("Left out when created: " + prep.left_out.length + " file(s).");
    }
    if (prep.status === "damaged") {
      summaryLines.push("Problems: " + (prep.damaged_notes.length + prep.damaged_records.length) +
        " damaged item(s) found.");
    }
    if (!await recordConfirm("Restore this backup?", summaryLines.join("\n"), "Restore")) {
      await recordApi().backup_restore_cancel(prep.restore_id);
      renderBackupRestoreResult({status: "cancelled"});
      return;
    }
    let acceptDamage = false;
    if (prep.status === "damaged") {
      const damaged = [
        ...(prep.damaged_notes || []).map(n => "Note: " + n),
        ...(prep.damaged_records || []).map(r => "Memory record: " + r),
      ];
      const msg = "These items are damaged and cannot be restored:\n" +
        damaged.join("\n") + "\n\nRestore the remaining intact files?";
      if (!await recordConfirm("Restore intact files from damaged backup?", msg, "Restore intact files")) {
        await recordApi().backup_restore_cancel(prep.restore_id);
        renderBackupRestoreResult({status: "cancelled"});
        return;
      }
      acceptDamage = true;
    }
    setBackupBusy(true, "Restoring backup…");
    renderBackupRestoreResult(await recordApi().backup_restore_run(prep.restore_id, acceptDamage));
  });
}

function renderExportResult(res) {
  const host = recordField("export-result");
  if (!host) return;
  host.replaceChildren();
  if (res.status !== "ok") {
    const text = res.status === "cancelled" ? "Export cancelled." : res.message || "The export could not be made.";
    if (res.status === "cancelled") recordText(host, text);
    else backupBanner(host, "err", text);
    announce(text, res.status === "cancelled" ? undefined : "err");
    return;
  }
  const left = res.missing.length + res.left_out.length;
  const text = left ? "Exported, but some things are missing." : "Exported.";
  backupBanner(host, left ? "warn" : "ok", text);
  announce(text, left ? "warn" : "ok");
  recordText(host, "Saved to: " + res.folder);
  recordText(host, "Included: " + backupCountLabel(res.notes, "note or other file", "notes and other files") +
    " and " + backupCountLabel(res.memories, "memory", "memories") + ".");
  backupList(host, "About your memories:", res.missing);
  backupList(host, "Left out:", backupLeftOutLines(res.left_out));
  host.append(recordButton("Show the folder", async () => {
    const shown = await recordApi().export_show();
    if (shown.status !== "ok") announce(shown.message, "err");
  }, "export-show"));
}

async function runExport() {
  setBackupBusy(true);
  const host = recordField("export-result");
  host.replaceChildren();
  recordText(host, "Exporting…");
  try {
    renderExportResult(await recordApi().export_run());
  } catch (error) {
    renderExportResult({status: "error"});
  } finally {
    setBackupBusy(false);
  }
}

function wireBackupEvents() {
  const out = recordField("export-actions");
  if (out) out.replaceChildren(recordButton("Export everything", runExport, "export-run"));
  const host = recordField("record-backup-actions");
  if (host) {
    host.replaceChildren();
    const createBtn = recordButton("Back up now", runBackupCreate, "backup-now");
    createBtn.classList.add("primary");
    host.append(
      createBtn,
      recordButton("Check a backup", runBackupCheck, "backup-check"),
      recordButton("Restore a backup", runBackupRestore, "backup-restore"),
    );
  }
  const convHost = recordField("convert-copy-actions");
  if (convHost) {
    convHost.replaceChildren();
    const chooseBtn = recordButton("Choose new folder & preview", runConvertPreview, "convert-choose");
    chooseBtn.classList.add("primary");
    convHost.append(chooseBtn);
  }
}

function setConvertBusy(busy, message) {
  for (const id of ["convert-choose", "convert-confirm", "convert-cancel"]) {
    const btn = recordField(id);
    if (btn) btn.disabled = busy;
  }
  if (busy && message) {
    const host = recordField("convert-copy-result");
    if (host) {
      host.replaceChildren();
      recordText(host, message);
    }
  }
}

function renderConvertResult(res) {
  const host = recordField("convert-copy-result");
  host.replaceChildren();
  if (res.status === "cancelled") {
    recordText(host, "Conversion cancelled.");
    announce("Conversion cancelled.");
    return;
  }
  if (res.status === "error") {
    backupBanner(host, "err", res.message || "Conversion could not finish.");
    announce(res.message || "Conversion could not finish.", "err");
    return;
  }
  backupBanner(host, "ok", "Converted copy is ready.");
  announce("Converted copy is ready.", "ok");
  recordText(host, "New folder: " + res.destination);
  recordText(host, "Imported: " + backupCountLabel(res.memories_imported, "memory", "memories") +
    " across " + backupCountLabel(res.record_files, "record file", "record files") +
    ", and copied " + backupCountLabel(res.notes_copied, "note", "notes") + ".");
  offerToOpen(host);
  if (res.way_back) {
    const back = recordText(host, res.way_back);
    back.style.marginTop = "8px";
  }
  backupList(host, "Renamed files:", (res.renamed_files || []).map(r => r.old + " → " + r.new));
  backupList(host, "Stayed in the old folder:", (res.stays_behind || []).map(s =>
    (s.path || s.scope ? (s.path || s.scope) + " — " : "") + s.reason));
}

function renderConvertPreview(prep) {
  const host = recordField("convert-copy-result");
  host.replaceChildren();
  if (prep.status !== "ready") {
    renderConvertResult(prep);
    return;
  }
  recordText(host, "New folder: " + prep.new_workspace);
  recordText(host, "Will import " + backupCountLabel((prep.memories || []).length, "memory", "memories") +
    " and copy " + backupCountLabel((prep.notes || []).length, "note", "notes") + ".");
  const memLines = (prep.memories || []).map(m => {
    const tag = m.pasted ? " (pasted)" : m.proposed ? " (proposed)" : "";
    return "[" + m.scope + "] " + m.text + tag;
  });
  backupList(host, "Memories to create:", memLines);
  backupList(host, "Notes to copy:", prep.notes || []);
  backupList(host, "Stays behind in the old folder:", (prep.stays_behind || []).map(s =>
    (s.path || s.scope ? (s.path || s.scope) + " — " : "") + s.reason));

  const renameInputs = new Map();
  if ((prep.renames_needed || []).length) {
    const heading = recordText(host, "Projects that need a new name:");
    heading.style.fontWeight = "600";
    heading.style.marginTop = "10px";
    for (const item of prep.renames_needed) {
      const wrap = document.createElement("div");
      wrap.className = "item-row";
      const label = document.createElement("label");
      const inputId = "convert-rename-" + item.old_scope.replace(/[^a-zA-Z0-9_-]/g, "_");
      label.htmlFor = inputId;
      label.textContent = item.old_scope + " (" + item.reason + ")";
      const input = document.createElement("input");
      input.type = "text";
      input.id = inputId;
      input.value = item.suggested || "";
      wrap.append(label, input);
      host.appendChild(wrap);
      renameInputs.set(item.old_scope, input);
    }
  }

  const confirmBtn = recordButton("Convert a copy", async () => {
    const renames = {};
    for (const [oldScope, input] of renameInputs.entries()) renames[oldScope] = input.value.trim();
    const msg = "The new folder will be:\n" + prep.new_workspace +
      "\n\nYour old folder will not be changed and remains your way back.";
    if (!await recordConfirm("Convert a copy?", msg, "Convert")) return;
    setConvertBusy(true, "Converting a copy…");
    try {
      const res = await recordApi().convert_run(prep.convert_id, renames);
      if (res.status === "error" && res.code !== "workspace_changed" && renameInputs.size) {
        renderConvertPreview(prep);
        backupBanner(host, "err", res.message || "Check the project names and try again.");
        announce(res.message || "Check the project names and try again.", "err");
      } else {
        renderConvertResult(res);
      }
    } finally {
      setConvertBusy(false);
    }
  }, "convert-confirm");
  confirmBtn.classList.add("primary");

  const cancelBtn = recordButton("Cancel", async () => {
    await recordApi().convert_cancel(prep.convert_id);
    renderConvertResult({status: "cancelled"});
  }, "convert-cancel");

  host.append(recordButtons(confirmBtn, cancelBtn));
}

async function runConvertPreview() {
  setConvertBusy(true, "Previewing conversion…");
  try {
    renderConvertPreview(await recordApi().convert_preview());
  } catch (e) {
    renderConvertResult({status: "error", message: "AIKB could not look at that folder. Nothing was changed. Try again."});
  } finally {
    setConvertBusy(false);
  }
}
