(() => {
  "use strict";
  const api = () => window.pywebview.api;
  const page = document.getElementById("upgrade");

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === undefined || v === null || v === false) continue;
      if (k === "on") node.addEventListener("click", v);
      else if (k === "cls") node.className = v;
      else if (k === "text") node.textContent = v;
      else if (k in node && typeof v !== "string") node[k] = v;
      else node.setAttribute(k, String(v));
    }
    for (const child of children) if (child) node.append(child);
    return node;
  }

  // Why a copy from WSL has to wait, and what to do about it.
  const RENAME = "Windows cannot hold these names. Rename them in WSL.";
  const GIT_SHAPE = "This AIKB keeps part of its Git history somewhere else, so a copy would not be whole. Clone it into a new folder in WSL, and choose that folder here.";
  const WSL_PROBLEMS = {
    symlink: ["These are links to other files or folders", "Replace each link with the real file, or remove it."],
    special_file: ["These are not ordinary files", "Remove them. They usually belong to a program that is still running."],
    reserved_name: ["Windows keeps these names for itself", "Rename them in WSL."],
    invalid_char: ["These names have a character that Windows does not allow, such as : or ?", "Rename them in WSL."],
    trailing_dot_or_space: ["These names end with a dot or a space", RENAME],
    name_not_unicode: ["These names have characters that cannot be read", RENAME],
    path_too_long: ["These names are too long together with their folders", "Choose a shorter Windows folder above, or shorten the names in WSL."],
    case_collision: ["These names differ only in capital letters, which Windows takes for the same name", "Rename one of each pair in WSL."],
    git_filters: ["Git changes these files when it saves them, for example with Git LFS or git-crypt", "AIKB cannot copy such files yet. Nothing was changed. Please report it under Help and support."],
    git_link_file: ["Another Git repository, or a link to one, is inside this folder", GIT_SHAPE],
    git_alternates: ["Part of the Git history is in another folder", GIT_SHAPE],
    git_linked_worktree: ["This is one of several working folders of the same Git repository", GIT_SHAPE],
    git_submodules: ["Another Git repository is inside this one", GIT_SHAPE],
    git_config_external: ["The Git settings of this folder point to another place", GIT_SHAPE],
    git_busy: ["Git is working in this folder, or was interrupted", "Close the apps that use this AIKB, wait a minute, then check again."],
    git_needed_to_check_skipped: ["AIKB needs Git to know whether these folders matter", "Install AIKB again, or install Git for Windows."],
    reserved_by_importer: ["This file is left from a copy that was interrupted", "Remove it in WSL, then check again."],
    not_enough_space: ["There is not enough free space on the Windows disk", "Free some space, or choose a folder on another disk."],
  };
  // What does not stop a copy. Anything else stays as it is.
  function wslWarning(text) {
    if (/^git_not_found/.test(text)) return "";  // said below, with what to do
    const n = parseInt(text, 10), one = n === 1;
    if (/tracked file/.test(text)) return n + (one ? " file was" : " files were") + " deleted, but the deletion is not saved in Git. It stays that way in the copy.";
    if (/executable bits/.test(text)) return n + (one ? " file is" : " files are") + " marked as a program in Linux. Windows does not keep that mark, and AIKB does not need it.";
    return text;
  }

  const msg = el("p", { id: "msg", cls: "bad", role: "status", "aria-live": "polite" });
  const say = (text) => { msg.textContent = text || ""; };
  let working = false, leaving = false, better = null;

  // One action at a time. Cancel is the exception.
  function button(text, on, props, always) {
    return el("button", { cls: "btn", type: "button", ...props, on: async () => {
      if (working && !always) return;
      const mine = !working;
      working = true;
      page.setAttribute("aria-busy", "true");
      say("");
      try {
        if (better) await api().better_search(better.checked);
        await on();
      } catch (error) { say("That did not work. Nothing was changed. Try again."); }
      if (mine && !leaving) { working = false; page.removeAttribute("aria-busy"); }
    } }, text);
  }

  async function use(path, create) {
    const res = await api().use_workspace(path, Boolean(create));
    leaving = res.status === "ok";
    if (!leaving) say(res.message || "That folder cannot be used.");
  }

  // ------------------------------------------------------------ from another computer
  function fromRepository(info) {
    const note = el("p", { cls: "note", role: "status", "aria-live": "polite" });
    const tell = (text, bad) => { note.textContent = text || ""; note.classList.toggle("bad", Boolean(bad)); };
    const box = el("div", { id: "copies" });
    const target = el("input", { id: "copy-destination", cls: "field-input", type: "text", spellcheck: "false" });
    target.value = info.default;
    const url = el("input", { id: "copy-url", cls: "field-input", type: "text", placeholder: "https://github.com/you/aikb", autocomplete: "off", spellcheck: "false" });

    // Git is missing: open Apple's installer where there is one, then go on with what the person wanted.
    const typed = () => target.value + "\n" + url.value;
    function needGit(res, again, wanted) {
      box.replaceChildren(el("div", { cls: "btn-row" },
        res.install ? button("Install Git", async () => { tell((await api().install_git()).message); }, { cls: "btn go" }) : null,
        button("Check again", again)));
      tell(res.message, true);
      if (!res.install) return;
      // Goes on by itself once Apple's installer is done, unless the person did something else
      const mine = box.firstChild;
      const same = () => mine.isConnected && !mine.dataset.done && box.offsetParent && typed() === wanted;
      mine.querySelectorAll("button").forEach((b) => { if (b.textContent === "Check again") b.addEventListener("click", () => { mine.dataset.done = "yes"; }); });
      (async () => {
        do await new Promise((go) => setTimeout(go, 3000)); while (same() && !await api().git_ready().catch(() => false));
        if (same()) { mine.dataset.done = "yes"; again(); }
      })();
    }

    async function get(address, login) {
      const asked = typed();
      tell("Getting your AIKB. A large one can take a few minutes. Keep this window open.");
      const res = await api().get_copy(address, target.value, login || null);
      leaving = res.status === "ok";
      if (res.status === "no_git") return needGit(res, () => get(login ? address : url.value, login), asked);  // the address may have been changed since
      if (!leaving) tell(res.message, true);
    }

    async function signIn() {
      let state = await api().github_signin("start");
      const cancel = button("Cancel", async () => { await api().github_signin("cancel"); }, {}, true);
      box.replaceChildren(el("div", { cls: "btn-row" }, cancel));
      while (state.status === "waiting") {
        tell(state.message);
        await new Promise((done) => setTimeout(done, 1500));
        state = await api().github_signin("look");
      }
      if (state.status === "signed_in") return look();
      box.replaceChildren(el("div", { cls: "btn-row" }, button("Sign in to GitHub", signIn, { cls: "btn go" })));
      tell(state.message, state.status !== "cancelled");
    }

    async function look() {
      const asked = typed();
      tell("Looking for your AIKB on GitHub…");
      const res = await api().find_copies().catch(() => ({ status: "error", message: "AIKB could not look on GitHub. Try again." }));
      if (res.status === "no_git") return needGit(res, look, asked);
      if (res.status === "sign_in") {
        box.replaceChildren(el("div", { cls: "btn-row" }, button("Sign in to GitHub", signIn, { cls: "btn go" })));
        return tell("Sign in to GitHub first. Your browser opens, and AIKB never sees your password.");
      }
      if (res.status !== "ok") return tell(res.message, true);
      box.replaceChildren(
        ...res.copies.map((copy) => el("div", { cls: "btn-row" },
          button("Get " + copy.name, () => get(copy.url, copy.login), { cls: "btn go" }),
          copy.kind === "1" ? el("span", { cls: "muted", text: "Version 1.x. You can upgrade it next." }) : null)),
        el("div", { cls: "btn-row" }, button("Use another GitHub account", signIn, { cls: "btn sm" })));
      tell(res.copies.length ? "" : "Signed in as " + res.logins.join(" and ") + ", but none of the private repositories there holds an AIKB.");
    }

    return el("section", { cls: "choice", id: "copy-card" }, el("details", {},
      el("summary", {}, el("h2", { text: "I already use AIKB on another computer" })),
      el("p", { text: "Get your AIKB from its private repository. Both computers then share the same memories." }),
      el("label", { for: "copy-destination", text: "Put it in this folder" }), target,
      el("div", { cls: "btn-row" }, button("Find it on GitHub", look, { cls: "btn go", id: "copy-find" })), box,
      el("details", { cls: "card-details" }, el("summary", { text: "It is on Forgejo or another server, or I know the address" }),
        el("label", { for: "copy-url", text: "Address of your repository" }), url,
        el("div", { cls: "btn-row" }, button("Get it", () => get(url.value, null)))),
      note));
  }

  // ------------------------------------------------------------ from WSL
  function fromWsl(info) {
    const out = el("p", { id: "wsl-output", cls: "note", role: "status", "aria-live": "polite" });
    const results = el("div", { id: "wsl-results" });
    const source = el("input", { id: "wsl-source", cls: "field-input", type: "text", placeholder: "\\\\wsl.localhost\\Ubuntu\\home\\you\\code\\AIKB", spellcheck: "false" });
    const target = el("input", { id: "wsl-destination", cls: "field-input", type: "text", spellcheck: "false" });
    target.value = info.default;
    const sure = el("input", { id: "wsl-confirm", type: "checkbox" });
    const copy = button("Copy it and open", async () => {
      if (!sure.checked) { out.textContent = "Close the apps that use the old AIKB, then check the box."; return; }
      copy.disabled = true;
      out.textContent = "Copying and checking your files. Keep this window open.";
      const res = await api().import_wsl(source.value, target.value, document.querySelector("input[name=wsl-mode]:checked").value, true);
      leaving = res.status === "ok";
      if (!leaving) show(res);
    }, { cls: "btn go", id: "wsl-import", disabled: true });
    const reset = () => { copy.disabled = true; out.textContent = ""; };
    source.addEventListener("input", reset);
    target.addEventListener("input", reset);

    function show(res) {
      if (res.message) { out.textContent = res.message; return; }
      const problems = Object.entries(res.problems || {}).map(([name, data]) => {
        const [what, then] = WSL_PROBLEMS[name] || ["AIKB does not know how to copy this", "Nothing was changed. Please report it under Help and support."];
        const shown = name === "not_enough_space" ? ["It needs about " + (Math.ceil(Number(data.examples[0]) / 1048576) + 64) + " MB, with some room to spare."] : data.examples.slice(0, 8);
        const more = name === "not_enough_space" ? 0 : data.count - shown.length;
        return "\n" + what + ":\n" + shown.map(x => "  " + x).join("\n") + (more > 0 ? "\n  and " + more + " more" : "") + "\n" + then;
      });
      out.textContent = [res.status === "ok" ? "Everything can be copied." : "This cannot be copied yet. Fix what is listed here, then check again. Nothing was changed.",
        res.files !== undefined ? res.files + " files, " + Math.ceil(res.bytes / 1048576) + " MB" : "", ...(res.warnings || []).map(wslWarning), ...problems].filter(Boolean).join("\n");
      if (res.git_repo && !res.git_available) out.textContent += "\nAIKB found no Git on this computer, and needs it to copy the history. Install AIKB again, or install Git for Windows from https://git-scm.com/download/win.";
    }

    return el("section", { cls: "choice", id: "wsl-card" }, el("details", {},
      el("summary", {}, el("h2", { text: "My AIKB is in WSL, the Linux part of this computer" })),
      el("p", { text: "AIKB copies it to a Windows folder, with its whole history. The original stays where it is." }),
      el("div", { cls: "btn-row" }, button("Find it", async () => {
        out.textContent = "Looking in WSL…";
        const res = await api().find_wsl_workspaces();
        results.replaceChildren();
        if (res.status !== "ok") { out.textContent = res.message || "WSL does not answer. Start it once, then try again."; return; }
        for (const one of res.candidates) results.append(el("div", { cls: "btn-row" }, button(one.distro + ": " + one.linux_path, async () => {
          source.value = one.path;
          reset();
          await check();
        }, { cls: "btn sm" })));
        out.textContent = res.candidates.length ? "Choose the one you use." : "AIKB found none in the usual folders. Enter its address below.";
      }, { id: "wsl-find" })), results,
      el("label", { for: "wsl-source", text: "Folder in WSL" }), source,
      el("label", { for: "wsl-destination", text: "New Windows folder" }), target,
      el("fieldset", {}, el("legend", { text: "Which one will you use from now on?" }),
        el("label", { cls: "pick" }, el("input", { type: "radio", name: "wsl-mode", value: "single", checked: true }), "The Windows one, also for assistants that run in WSL (recommended)"),
        el("label", { cls: "pick" }, el("input", { type: "radio", name: "wsl-mode", value: "separate" }), "Both, kept in step through a private repository")),
      el("label", { cls: "pick" }, sure, "I have closed the apps that use the old AIKB"),
      el("div", { cls: "btn-row" }, button("Check first", () => check(), { id: "wsl-preflight" }), copy),
      out));

    async function check() {
      copy.disabled = true;
      out.textContent = "Checking the files…";
      const res = await api().wsl_preflight(source.value, target.value);
      show(res);
      copy.disabled = res.status !== "ok" || (res.git_repo && !res.git_available);
    }
  }

  async function start() {
    const info = await api().info();
    if (info.search_mb) {
      better = el("input", { type: "checkbox", id: "better-search", checked: true, "aria-describedby": "better-search-help" });
      better.addEventListener("change", () => api().better_search(better.checked));
    }
    const fresh = el("div", {});
    page.replaceChildren(...[
      el("h1", { text: "Welcome to AIKB" }),
      info.missing && el("section", {cls: "choice"}, el("p", {text: info.missing}),
        el("p", {text: "If it is on a drive that isn't connected, connect it and try again"}),
        button("Try again", async () => {
          const res = await api().retry_workspace();
          leaving = res.status === "ok";
          if (!leaving) say(res.message);
        }, {id: "retry-folder"}),
        button("Find my folder…", async () => {
          const res = await api().choose_folder();
          if (res.status === "ok") await use(res.path, false);
        }, {id: "find-folder", cls: "btn go"})),
      el("p", { cls: "lead", text: "One memory for all your AI assistants, in plain files that stay yours." }),
      better && el("section", { cls: "extra" }, el("label", { cls: "pick" }, better, "Let assistants find memories even when the words differ (" + info.search_mb + " MB, recommended)"),
        el("p", { id: "better-search-help", text: "AIKB downloads a search model once, from Hugging Face, while you work. It runs on this computer, and your memories stay here. You can also add it later in Settings." })),
      ...info.candidates.map((one) => el("section", { cls: "choice found" }, el("h2", { text: "Your AIKB is already here" }),
        el("p", { text: one.path }),
        button("Open it", () => use(one.path, false), { cls: "btn go" }),
        el("p", { cls: "note", text: "If it is version 1.x, AIKB shows what an upgrade changes before it changes anything." }))),
      !info.missing && el("section", { cls: "choice" }, el("h2", { text: "I am new to AIKB" }), el("p", { id: "defpath", text: "Your memories go in this folder: " + info.default }),
        button("Create my AIKB", () => use(info.default, true), { id: "create", cls: info.candidates.length ? "btn" : "btn go" })),
      fromRepository(info),
      info.os === "Windows" ? fromWsl(info) : null,
      !info.missing && el("section", { cls: "choice" }, el("details", {}, el("summary", {}, el("h2", { text: "Choose the folder myself" })),
        el("p", { text: "An empty folder for a new AIKB, or a folder that already holds one." }),
        button("Choose a folder…", async () => {
          const res = await api().choose_folder();
          if (res.status === "ok") await use(res.path, false);
        }, { id: "pick" }))),
      info.missing && el("section", {cls: "choice"}, el("h2", {text: "Start fresh"}),
        button("Choose a folder for a new AIKB…", async () => {
          const res = await api().choose_folder();
          if (res.status !== "ok") return;
          const confirm = button("Start a new AIKB", () => use(res.path, true), {cls: "btn go"});
          fresh.replaceChildren(el("p", {text: "Start a new AIKB in " + res.path + "?"}), confirm,
            button("Cancel", () => {
              fresh.replaceChildren();
              document.getElementById("start-fresh").focus();
            }));
          confirm.focus();
        }, {id: "start-fresh"}), fresh),
      msg].filter(Boolean));
    (document.getElementById("find-folder") || page.querySelector(".found button") || document.getElementById("create")).focus();
    window.__aikbWelcomeReady = true;
  }

  if (window.pywebview && window.pywebview.api) start();
  else window.addEventListener("pywebviewready", start, { once: true });
})();
