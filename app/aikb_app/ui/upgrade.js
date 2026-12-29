/* Upgrading a 1.x folder, joining another computer's upgrade, finishing one that was cut short, and going back. */
(() => {
  "use strict";
  const back = location.search === "?back";
  const page = document.getElementById("upgrade");
  const api = () => window.pywebview.api;

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (k === "on") node.addEventListener("click", v);
      else if (k === "cls") node.className = v;
      else node.setAttribute(k, v);
    }
    node.append(...children.filter((c) => c !== null));
    return node;
  }

  function show(title, lead, ...rest) {
    page.replaceChildren(el("h1", {}, title), el("p", { cls: "lead" }, lead), ...rest.filter(Boolean));
    page.setAttribute("aria-busy", "false");
    page.scrollTop = 0;
    page.focus();
  }

  function working(title, lead) {
    show(title, lead, el("div", { cls: "working", role: "progressbar", "aria-label": title }));
    page.setAttribute("aria-busy", "true");
  }

  const button = (text, on, cls = "") => el("button", { type: "button", cls: "btn " + cls, on }, text);
  const row = (...buttons) => el("div", { cls: "btn-row" }, ...buttons.filter(Boolean));
  const list = (tag, items) => el(tag, {}, ...items.filter(Boolean).map((i) => el("li", {}, ...[].concat(i))));
  const code = (text) => el("code", {}, text);
  const many = (n, one, more) => (n === 1 ? one : more.replace("#", n));
  const open = () => { location.href = "window.html"; };

  function files(title, paths, backup) {
    return el("details", {}, el("summary", {}, title), list("ul", paths.map((p) => code(p))), el("p", {}, "Backup folder: ", code(backup)));
  }

  function plan(found) {
    const joining = found.status === "ready_to_join";
    const following = found.status === "ready_to_follow_back";
    const where = found.remote ? "your repository" : null;
    const notices = [
      found.commits_to_upload ? many(found.commits_to_upload,
        "1 earlier change on this computer is not in your repository yet. It will be uploaded too.",
        "# earlier changes on this computer are not in your repository yet. They will be uploaded too.") : null,
      found.unsaved_elsewhere ? many(found.unsaved_elsewhere,
        "1 file has changes that are not saved in Git. AIKB leaves it exactly as it is.",
        "# files have changes that are not saved in Git. AIKB leaves them exactly as they are.") : null,
      found.unreviewed ? many(found.unreviewed,
        "1 suggestion from 1.x was never reviewed. It stays in this folder, but 2.0 does not show it. To keep it, review it in 1.x first.",
        "# suggestions from 1.x were never reviewed. They stay in this folder, but 2.0 does not show them. To keep some, review them in 1.x first.") : null,
    ].filter(Boolean);
    const steps = back
      ? ["Backs up your whole AIKB, with its history, on this computer.",
         "Saves your 2.0 memories as a text file in the same place, because 1.x cannot show them.",
         following ? "Takes the change your other computer made, so this folder is on 1.x too." : where ? "Uploads one change that returns your repository to 1.x, then updates this folder." : "Returns this folder to 1.x."]
      : ["Backs up your whole AIKB, with its history, on this computer.",
         joining ? "Takes the upgrade your other computer made, so both use the same AIKB."
           : where ? "Uploads one change to your repository. If that fails, nothing here changes." : "Adds what 2.0 needs to this folder.",
         joining ? null : where ? "Updates this folder." : null];
    const others = back || joining || !where ? null : el("div", { cls: "card" },
      el("h2", {}, "Your other computers"),
      el("p", { cls: "muted" }, "They keep working. Once they sync, AIKB 1.x there can still read and search your notes and exchange " +
        "messages between agents, but it can no longer change notes. Install AIKB 2.0 on each one when it suits you."));
    show(back ? "Go back to AIKB 1.x" : joining ? "Join your upgraded AIKB" : "Upgrade your AIKB",
      back ? "Your notes stay, including everything you wrote since the upgrade."
        : where ? "Your notes, your folder and your private repository stay the same." : "Your notes and your folder stay the same.",
      el("div", { cls: "card" }, el("h2", {}, "What AIKB does"), list("ol", steps)),
      found.warning ? el("p", { cls: "warn" }, found.warning) : null,
      others,
      ...notices.map((n) => el("p", { cls: "banner" }, n)),
      found.files.length ? files(many(found.files.length, "1 file changes", "# files change"), found.files, found.backup_folder) : null,
      row(button(back ? "Go back to 1.x" : joining ? "Join" : "Upgrade", () => start(found.confirmation), "go"),
        back ? button("Cancel", open) : null),
      el("p", { cls: "muted" }, back ? "You can upgrade again later. Memories in the text file are not added back by themselves."
        : "You can go back to 1.x later. To stay on 1.x for now, just close this window."));
  }

  function done(result) {
    const kept = [
      result.backup ? el("p", { cls: "muted" }, "Backup: ", code(result.backup)) : null,
      result.export ? el("p", { cls: "muted" }, "Your 2.0 memories as text: ", code(result.export)) : null,
    ];
    if (result.status === "went_back") {
      show("You are back on AIKB 1.x", "Your notes are as you left them. You can close this window.",
        el("div", { cls: "card" }, el("h2", {}, "Next"),
          list("ul", [result.instructions ? "AIKB put the instructions for your assistants back as they were (" + many(result.instructions, "1 file", "# files") + ")." : null,
            (result.instructions_left || []).length ? "AIKB could not put these back: " + result.instructions_left.join(", ") + ". You changed them in the same place, or they cannot be read. Look at them before you use 1.x again." : null,
            "Restart your assistants, so they use the 1.x tools again. If AIKB removed the 1.x search from one, add it again there.",
            result.remote ? "On other computers with 2.0, open AIKB, then Sync and backup, and go back there too." : null])),
        ...kept);
      return;
    }
    show(result.status === "joined" ? "This computer has joined" : "Your AIKB is upgraded",
      "Your notes are ready. One thing is left: connecting your assistants.",
      el("div", { cls: "card" }, el("h2", {}, "Next"),
        list("ol", ["Open AIKB and go to Assistants.",
          "Connect each assistant you use, and choose what it may see.",
          "Look at what is left from 1.x. AIKB shows it there, and takes it out when you say so.", "Restart those assistants."])),
      ...kept,
      row(button("Open AIKB", open, "go")));
  }

  function whoCanRead(found) {
    const agree = el("input", { type: "checkbox", id: "agree" });
    const go = button("Use this shared repository", async () => {
      working("Checking…", "Nothing changes until you say so.");
      const kept = await ask(() => api().share_with_organization(found.organization));
      if (kept.status === "ok") look();
      else problem(kept);
    }, "danger");
    go.disabled = true;
    agree.addEventListener("change", () => { go.disabled = !agree.checked; });
    show("Everyone at " + found.organization + " may be able to read this", "Nothing was uploaded or changed.",
      el("div", { cls: "warn big", role: "alert" }, found.message),
      el("div", { cls: "card" }, el("h2", {}, "If this AIKB is only for you"),
        list("ol", ["Create a new private repository under your own account, not under " + found.organization + ".",
          "Point this folder at it and upload your notes.", "Come back here and check again."]),
        el("p", { cls: "muted" }, "Notes that are already in the shared repository stay there until someone deletes it.")),
      el("div", { cls: "card" }, el("h2", {}, "If your team shares this AIKB"),
        el("label", { cls: "check-inline" }, agree, " I understand that everyone at " + found.organization + " may be able to read everything in it.")),
      row(button("Check again", look, "go"), go, back ? button("Cancel", open) : null));
  }

  // Goes on by itself once Apple's installer is done, while this page is still the one on the screen.
  async function whenGitIsThere(told) {
    do await new Promise((go) => setTimeout(go, 3000)); while (told.isConnected && !await api().git_ready().catch(() => false));
    if (told.isConnected) look();
  }

  function problem(found) {
    const told = el("p", { cls: "muted", role: "status" });
    if (found.install) whenGitIsThere(told);
    show(back ? "AIKB cannot go back yet" : "AIKB cannot upgrade yet", found.message,
      found.files && found.files.length ? el("div", { cls: "card" }, list("ul", found.files.map((p) => code(p)))) : null,
      row(found.install ? button("Install Git", async () => { told.textContent = (await ask(() => api().install_git())).message; }, "go") : null,
        button("Check again", look, found.install ? "" : "go"), back ? button("Cancel", open) : null),
      told, found.folder ? el("p", { cls: "muted" }, "Folder: ", code(found.folder)) : null);
  }

  function unfinished(found) {
    show("Finish what was started", found.message,
      found.files && found.files.length ? el("div", { cls: "card" }, list("ul", found.files.map((p) => code(p)))) : null,
      row(button("Finish", finish, "go")));
  }

  function next(result, resuming) {
    if (["upgraded", "joined", "went_back"].includes(result.status)) done(result);
    else if (result.status === "already") open();
    else if (["unfinished", "unsure"].includes(result.status) || resuming && result.status === "offline") unfinished(result);
    else if (result.organization) whoCanRead(result);
    else problem(result);
  }

  async function ask(work) {
    try {
      return await work();
    } catch (error) {
      return { status: "error", message: "AIKB did not answer. Close this window and open AIKB again." };
    }
  }

  async function start(confirmation) {
    working(back ? "Going back…" : "Upgrading…", "This usually takes less than a minute. If it is interrupted, AIKB finishes it the next time you open it.");
    next(await ask(() => api().upgrade_start(confirmation, back)));
  }

  async function finish() {
    working("Finishing…", "AIKB is picking up where it stopped.");
    next(await ask(() => api().upgrade_finish()), true);
  }

  async function look() {
    working("Looking at your AIKB…", "Nothing changes until you say so.");
    const found = await ask(() => api().upgrade_look(back));
    if (found.confirmation) plan(found);
    else next(found);
    window.__aikbPreviewReady = true;
  }

  if (window.pywebview && window.pywebview.api) look();
  else window.addEventListener("pywebviewready", look, { once: true });
})();
