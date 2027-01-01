"""Serve the generated desktop UI with disposable format 3 data (no pywebview needed)."""
import argparse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from aikb_app import archive, harnesses, inbox, memory_store, note_memories
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.service import AikbM1Service
from aikb_app.storage.records import candidate, encode, new_id, read

UI = APP / "aikb_app" / "ui"
BRIDGE = """
<script>
window.pywebview = {api: new Proxy({}, {
  get: (overrides, method) => overrides[method] || (async (...args) => {
    const response = await fetch("/api", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({method, args})
    });
    if (!response.ok) throw new Error("Demo bridge error");
    return response.json();
  })
})};
window.addEventListener("load", () => window.dispatchEvent(new Event("pywebviewready")));
</script>
"""
METHODS = {
    "folder_show", "folder_prepare", "folder_run", "folder_cancel", "folder_close",
    "messages_mark", "messages_archive_many", "messages_delete_many",
    "messages_summary", "messages_overview", "messages_list", "messages_send", "messages_read", "messages_archive", "messages_unarchive",
    "history_switch", "history_overview", "history_read", "history_search", "history_delete", "history_delete_all",
    "assistant_mailboxes", "set_assistant_mailbox", "meld_overview", "meld_delete", "set_assistant_meld", "meld_live_sessions", "set_assistant_live",
    "whats_new", "restart_hints", "restart_dismiss", "harness_permission",
    "harness_places", "harness_list", "harness_preview", "harness_connect", "harness_disconnect", "harness_check", "harness_line", "told_apps", "told_look", "told_save", "harness_other", "harness_remove_old",
    "guides_look", "guides_change", "guides_put_back",
    "get_overview", "set_preferences", "set_assistant_access", "disconnect_assistant",
    "set_capture_paused", "record_overview", "record_history", "record_confirm_source", "record_screen",
    "record_add", "record_replace", "record_choices", "record_settle", "record_delete", "record_preview_undo", "record_undo",
    "record_retry", "record_discard", "record_inbox_decide", "record_new", "record_seen", "set_assistant_auto_save", "mcp_test_call",
    "record_select_memories", "record_delete_many", "record_move_many", "record_edit_labels", "scope_add", "scope_rename", "scope_remove", "record_inbox_decide_many",
    "note_list", "note_read", "note_show_file",
    "note_memory_queue", "note_memory_put_back", "note_keep_documents", "note_memory_group", "note_memory_decide",
    "note_memory_groups", "note_memory_decide_many", "note_memory_skip_many",
    "feedback_list", "feedback_add", "feedback_edit", "feedback_remove", "feedback_draft", "feedback_open_draft",
    "updates_look", "files_changed", "search_model_choice", "file_keep", "file_put_back", "memory_show_file", "updates_due", "set_app_setting", "set_window_preference", "updates_open", "feedback_open", "export_run", "export_show", "backup_create", "backup_check", "backup_restore_prepare", "backup_restore_run",
    "updates_install", "updates_install_state", "updates_install_cancel", "updates_install_restart",
    "repository_check", "share_with_organization",
    "sync_overview", "sync_group_files", "sync_save_groups", "sync_never", "sync_never_list", "sync_again",
    "auto_sync_state", "auto_sync_set",
    "backup_restore_cancel", "sync_committed", "convert_preview", "convert_run", "convert_cancel", "open_finished_folder",
    "verify_remote_url", "evaluate_git_push_safety", "preview_migration", "apply_migration",
    "restore_migration_recovery", "preview_support_bundle", "export_support_bundle",
}


class DemoUpdates:
    """Updater replies with no access to GitHub, the downloader, or the helper."""

    methods = {name for name in METHODS if name.startswith("updates_")}
    version = "9.0.0"

    def __init__(self, *, can_install=False, newer=False, result=None, advance=False):
        self.can_install = can_install
        self.newer = newer
        self.result = result
        self.advance = advance
        self.job = {}
        self.restart_error = None
        self.restarted = Event()
        self.calls = []
        self.in_use = []

    def answer(self, method):
        self.calls.append(method)
        if method == "updates_due":
            return (dict(status="new", version=self.version, can_install=self.can_install)
                    if self.newer else dict(status="off", can_install=self.can_install))
        if method == "updates_look":
            how = ("AIKB can download it, close, and open again by itself." if self.can_install
                   else "Download it and install it over this one.")
            return dict(status="new", version=self.version, can_install=self.can_install,
                        message=f"AIKB {self.version} is out. {how} Your AIKB folder stays as it is.")
        if method == "updates_install":
            self.job = dict(step="download", done=34_000_000, total=120_000_000)
        if method == "updates_install_state":
            state = self.job.copy() if self.job else dict(step=None, result=self.result)
            if self.advance and state["step"] == "download":
                if state["done"] < 120_000_000:
                    self.job["done"] = min(state["done"] + 22_000_000, 120_000_000)
                else:
                    self.job = dict(step="check")
            elif self.advance and state["step"] == "check":
                self.job = dict(step="ready")
            if state["step"] == "ready":
                state["in_use"] = list(self.in_use)
            return state
        if method == "updates_install_cancel":
            self.job = dict(step="cancelled", message="The update was cancelled.")
        if method == "updates_install_restart":
            self.restarted.set()
            if self.restart_error:
                return dict(status="error", message=self.restart_error)
        return dict(status="ok")


def populate(root):
    store = memory_store.create_workspace(root)
    workspace = store.make(dict(kind="reject", candidate=new_id()))["workspace"]
    now = datetime.now(timezone.utc).replace(microsecond=0)
    scopes = ["personal", "work", "work/apollo", "work/orion"]
    subjects = [
        "Prefer tea with breakfast", "Use metric measurements in recipes",
        "Send the weekly update on Friday", "Book the quiet meeting room",
        "Read notes before a design review", "Take a walk after lunch",
        "Use dark mode for the editor", "Review invoices on Monday",
        "Keep spare batteries in the desk", "Bring a notebook to planning",
        "Prefer train travel when practical", "Schedule focus time in the morning",
        "Use descriptive names in tests", "Keep meeting notes in the shared folder",
        "Check the release checklist", "Plant basil in spring",
    ]
    ids = []
    for i in range(60):
        scope = scopes[i % len(scopes)]
        text = subjects[i % len(subjects)] + (f" (reminder {i + 1})" if i >= len(subjects) else "")
        entry = dict(kind="add", memory=new_id(), scope=scope, value=text,
                     candidate=candidate(workspace, scope, text))
        date = (now - timedelta(minutes=60 - i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        store.save(store.make(entry, created_at=date))
        ids.append(entry)
    memory_store.replace(root, ids[0]["memory"], "Prefer coffee with breakfast")
    memory_store.replace(root, ids[2]["memory"], "Send the weekly update on Thursday")
    memory_store.delete(root, ids[4]["memory"])
    deleted = memory_store.delete(root, ids[6]["memory"])
    memory_store.undo(root, deleted)
    for key in (ids[8]["candidate"], candidate(workspace, "work", "Unknown rejected suggestion")):
        store.save(store.make(dict(kind="reject", candidate=key),
                              created_at=now.strftime("%Y-%m-%dT%H:%M:%SZ")))
    # Two devices changed the same memory before they synced.
    sides = [store.make(dict(kind="replace", memory=ids[9]["memory"], scope=ids[9]["scope"], value=value,
                             candidate=ids[9]["candidate"], parents=store.tip(ids[9]["memory"])),
                        created_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"))
             for value in ("Bring a laptop to planning", "Bring the printed agenda to planning")]
    for side in sides:
        raw = encode(side)
        (root / "_records" / read("", raw, workspace).name).write_bytes(raw)
    pending = store.make(dict(kind="add", memory=new_id(), scope="work/apollo",
                              value="Confirm the next project review date"))
    path = memory_store.local_dir(root) / f"prepared-{pending['nonce']}.json"
    path.write_text(json.dumps(pending), encoding="utf-8")
    path.with_suffix(".reason").write_text("save_unavailable", encoding="utf-8")
    (root / "personal").mkdir(exist_ok=True)
    (root / "personal" / "recipes.md").write_text("# Recipes\n- Use metric measurements.\n", encoding="utf-8")
    (root / "work").mkdir(exist_ok=True)
    (root / "work" / "weekly.md").write_text("# Weekly Notes\n- Send update on Thursday.\n", encoding="utf-8")


def sync_group_fixture(id, reason, *, title="work", kind="note", count=1, sample=None):
    """A grouped bridge answer for the window's synthetic sync scenarios."""
    return dict(id=id, title=title, kind=kind, reason=reason, count=count,
                bytes=0 if reason == "removed" else count * 80,
                sample=sample or [f"{title}/example.md"],
                changes=dict(new=count if reason != "removed" else 0,
                             edited=0, removed=count if reason == "removed" else 0))


def populate_old(root, staging):
    """A format 2 workspace, for trying "Convert a copy"."""
    service = AikbM1Service(root, staging)
    def add(preview, decision="accept"):
        service.apply_preview(preview["preview_id"], {
            item["revision_key"]: decision for item in preview["items"] if item["approvable"]})
    add(service.preview_typed("Prefer tea with breakfast", domain="personal"))
    add(service.preview_typed("vim", domain="personal", predicate="editor"))
    add(service.preview_paste("- Run the tests before shipping\n- Formatter: black\n", domain="work"))
    add(service.preview_typed("Use JSON responses", domain="work", project="v2.0.api", predicate="api.style"))
    add(service.preview_typed("Use tabs", domain="work", predicate="indent.style"), "reject")
    (root / "personal" / "recipes.md").write_text("# Recipes\n- Use metric measurements.\n", encoding="utf-8")


def attach_demo_backup_dialogs(backend, temp):
    backups = temp / "demo-backups"
    backups.mkdir(exist_ok=True)
    restores = temp / "demo-restores"
    restores.mkdir(exist_ok=True)
    seed = backups / "AIKB-backup-sample.zip"
    if memory_store.is_format3(backend.workspace_dir):
        archive.create(backend.workspace_dir, seed)
    state = {"latest": seed, "save_count": 0, "restore_count": 0}

    def demo_dialogs(kind, *, save_filename="", file_types=()):
        if kind == "save":
            state["save_count"] += 1
            name = save_filename or f"AIKB-backup-{state['save_count']}.zip"
            dest = backups / name
            if dest.exists():
                dest = backups / f"{dest.stem}-{state['save_count']}{dest.suffix}"
            state["latest"] = dest
            return str(dest)
        if kind == "open":
            return str(state["latest"])
        if kind == "folder":
            state["restore_count"] += 1
            folder = restores / f"restored-{state['restore_count']}"
            folder.mkdir(exist_ok=True)
            return str(folder)
        return None

    backend.set_backup_dialogs(demo_dialogs)


def populate_inbox_and_grants(backend):
    backend.set_assistant_access("claude-code", "read-write", ["personal", "work"], None)
    backend.set_assistant_access("codex", "read-write", ["work"], None)
    inbox.propose(backend.m1, "claude-code", "work", "Prefer small, reviewable pull requests under 300 lines.")
    inbox.propose(backend.m1, "codex", "work/apollo", "Run the smoke tests before opening a pull request.")
    inbox.propose(backend.m1, "claude-code", "personal", "Always book aisle seats on morning flights.")


def populate_note_memories(backend):
    path = "work/release-notes.md"
    (backend.workspace_dir / path).write_text(
        "# Release routine\nRun the smoke suite before each release.\n"
        "Review token rotation once a quarter.\n", encoding="utf-8")
    service = backend.m1
    note_memories.enqueue(service, [path])
    request = note_memories._state(memory_store._store(backend.workspace_dir))["request"]
    note = note_memories.next_note(service, "codex", request)
    section = note["sections"][0]["section"]
    note_memories.submit(service, "codex", note["id"], [
        dict(text="Run the smoke suite before each release.", topic="release checks", section=section),
        dict(text="Review token rotation once a quarter.", topic="rotation schedule", section=section),
    ])


def attach_demo_home(backend, temp):
    """Harness settings in a throwaway home, never the real ones."""
    home = temp / "home"
    (home / ".cursor").mkdir(parents=True)
    (home / ".cursor/mcp.json").write_text('{"mcpServers": {}}')
    (home / ".config/opencode").mkdir(parents=True)
    (home / ".config/opencode/opencode.json").write_text('{"theme": "dark"}')
    backend.computer = harnesses.Computer(home)
    return home


def serve(bridge, port, *, format3=True):
    updates = DemoUpdates(can_install=True, newer=True, advance=True)
    updates.restart_error = "The demo does not restart AIKB."
    static_files = {
        "/record_owner.js": ("record_owner.js", "text/javascript; charset=utf-8"),
        "/backup_window.js": ("backup_window.js", "text/javascript; charset=utf-8"),
        "/window.js": ("window.js", "text/javascript; charset=utf-8"),
        "/look.css": ("look.css", "text/css; charset=utf-8"),
        "/window.css": ("window.css", "text/css; charset=utf-8"),
    }

    class Handler(BaseHTTPRequestHandler):
        def send_content(self, content, mime):
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html", "/window.html"):
                target = "window.html" if (path == "/window.html" or (path == "/" and format3)) else "index.html"
                page = (UI / target).read_text(encoding="utf-8")
                page = page.replace("</body>", BRIDGE + "</body>")
                self.send_content(page.encode(), "text/html; charset=utf-8")
            elif path in static_files:
                fname, mime = static_files[path]
                self.send_content((UI / fname).read_bytes(), mime)
            else:
                self.send_error(404)

        def do_POST(self):
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (self.path != "/api" or self.headers.get("Origin") != origin
                    or self.headers.get("Content-Type") != "application/json"):
                self.send_error(403)
                return
            try:
                length = int(self.headers["Content-Length"])
                if not 0 < length <= 1_000_000:
                    raise ValueError("Invalid request size")
                request = json.loads(self.rfile.read(length))
                method = request["method"]
                if method == "search_model_status":
                    result = {"status": "unavailable", "message": "Search model disabled in the demo."}
                elif method in updates.methods:
                    result = updates.answer(method)
                elif method in METHODS:
                    result = getattr(bridge, method)(*request["args"])
                else:
                    result = {"status": "error", "message": "Unavailable in the demo."}
                self.send_content(json.dumps(result).encode(), "application/json")
            except (ValueError, KeyError, TypeError):
                self.send_error(400)

    with HTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Open http://127.0.0.1:{server.server_port}/ and select Memories. Ctrl-C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--old", action="store_true", help="show a format 2 workspace, to try converting it")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="aikb-window-demo-") as directory:
        temp = Path(directory)
        os.environ["AIKB_APP_HOME"] = str(temp / "app-data")
        root = temp / "workspace"
        if args.old:
            populate_old(root, temp / "old-staging")
        else:
            populate(root)
        remote = temp / "remote.git"
        for command in (["init", "-q", "-b", "main", str(root)], ["init", "-q", "--bare", "-b", "main", str(remote)],
                        ["-C", str(root), "remote", "add", "origin", str(remote)]):
            subprocess.run(["git", *command], check=True)
        backend = Aikb2PreviewBackend(root, temp / "staging", temp / "state")
        if not args.old:
            populate_inbox_and_grants(backend)
            populate_note_memories(backend)
        attach_demo_home(backend, temp)
        attach_demo_backup_dialogs(backend, temp)
        serve(Aikb2JsBridge(backend), args.port, format3=not args.old)


if __name__ == "__main__":
    main()
