"""Unified AIKB 2.0 Preview Desktop UI entrypoint (pywebview, zero open ports)."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from aikb_app.backend import Aikb2PreviewBackend
from aikb_app import better_search, legacy_markdown, memory_store, semantic
from aikb_app.folder_change import guard_bridge
from aikb_app.upgrade_owner import starts_with_upgrade


@guard_bridge
class Aikb2JsBridge:
    """Narrow allowlisted JS-to-Python bridge (no shell, no arbitrary FS writes)."""

    def __init__(self, backend: Aikb2PreviewBackend) -> None:
        self._b = backend
        backend.m1.note_warmup = legacy_markdown.NoteWarmup(backend.m1)

    def record_screen(self, text, paste=False, topic=None):
        return self._b.record_screen(text, paste, topic)

    def record_add(self, text, scope=None, paste=False, confirmed=False, topic=None, scopes=None, tags=None):
        return self._b.record_add(text, scope, paste, confirmed, topic, scopes, tags)

    def record_replace(self, memory, text, expected, confirmed=False, topic=None):
        return self._b.record_replace(memory, text, expected, confirmed, topic)

    def record_overview(self, query="", scope="", show_deleted=False, after=None, sort="newest", tag=""):
        return self._b.record_overview(query, scope, show_deleted, after, sort, tag)

    def record_history(self, memory):
        return self._b.record_history(memory)

    def record_confirm_source(self, memory, expected, revision):
        return self._b.record_confirm_source(memory, expected, revision)

    def record_new(self):
        return self._b.record_new()

    def record_seen(self, ids=None):
        return self._b.record_seen(ids)

    def set_assistant_auto_save(self, assistant_id, enabled):
        return self._b.set_assistant_auto_save(assistant_id, enabled)

    def record_put_back(self):
        return self._b.record_put_back()

    def record_inbox_decide(self, pid, action, text=None, seen=None, confirmed=None, topic=None, scopes=None, tags=None):
        return self._b.record_inbox_decide(pid, action, text, seen, confirmed, topic, scopes, tags)

    def record_choices(self, memory):
        return self._b.record_choices(memory)

    def record_preview_settle(self, memory, text, scope, expected, confirmed=False, topic=None):
        return self._b.record_preview_settle(memory, text, scope, expected, confirmed, topic)

    def record_settle(self, memory, text, scope, expected, confirmed=False, topic=None, confirmation=None):
        return self._b.record_settle(memory, text, scope, expected, confirmed, topic, confirmation)

    def record_select_memories(self, query="", scope="", show_deleted=False, tag=""):
        return self._b.record_select_memories(query, scope, show_deleted, tag)

    def record_set_tags(self, memory, expected, add=(), remove=()):
        return self._b.record_set_tags(memory, expected, add, remove)

    def record_set_tags_many(self, rows, add=(), remove=()):
        return self._b.record_set_tags_many(rows, add, remove)

    def record_edit_labels(self, rows, changes, confirmation=None, save=False):
        return self._b.record_edit_labels(rows, changes, confirmation, save)

    def scope_add(self, name):
        return self._b.scope_add(name)

    def scope_rename(self, scope, name):
        return self._b.scope_rename(scope, name)

    def scope_remove(self, scope):
        return self._b.scope_remove(scope)

    def record_preview_scopes(self, memory, expected, scopes):
        return self._b.record_preview_scopes(memory, expected, scopes)

    def record_preview_scopes_many(self, rows, scopes):
        return self._b.record_preview_scopes_many(rows, scopes)

    def record_set_scopes(self, memory, expected, scopes, confirmation):
        return self._b.record_set_scopes(memory, expected, scopes, confirmation)

    def record_set_scopes_many(self, rows, scopes, confirmation):
        return self._b.record_set_scopes_many(rows, scopes, confirmation)

    def record_delete_many(self, rows):
        return self._b.record_delete_many(rows)

    def record_move_many(self, rows, scope):
        return self._b.record_move_many(rows, scope)

    def record_inbox_decide_many(self, rows, action):
        return self._b.record_inbox_decide_many(rows, action)

    def record_delete(self, memory, expected):
        return self._b.record_delete(memory, expected)

    def record_preview_undo(self, revision):
        return self._b.record_preview_undo(revision)

    def record_undo(self, revision, confirmation):
        return self._b.record_undo(revision, confirmation)

    def record_retry(self, pending_id, confirmed=False):
        return self._b.record_retry(pending_id, confirmed)

    def record_discard(self, pending_id):
        return self._b.record_discard(pending_id)

    def restart_hints(self):
        return self._b.restart_hints()

    def restart_dismiss(self, rows):
        return self._b.restart_dismiss(rows)

    def harness_permission(self, wanted, token, place=None):
        return self._b.harness_permission(wanted, token, place)

    def harness_places(self):
        return self._b.harness_places()

    def harness_list(self, place=None):
        return self._b.harness_list(place)

    def harness_preview(self, harness_id, place=None):
        return self._b.harness_preview(harness_id, place)

    def harness_connect(self, harness_id, token, place=None):
        return self._b.harness_connect(harness_id, token, place)

    def harness_disconnect(self, harness_id, place=None):
        return self._b.harness_disconnect(harness_id, place)

    def harness_check(self, harness_id, place=None):
        return self._b.harness_check(harness_id, place)

    def harness_line(self, harness_id, wanted, place=None):
        return self._b.harness_line(harness_id, wanted, place)

    def told_apps(self, place=None):
        return self._b.told_apps(place)

    def told_look(self, harness_id, place=None):
        return self._b.told_look(harness_id, place)

    def told_save(self, which, text, place=None):
        return self._b.told_save(which, text, place)

    def harness_remove_old(self, harness_id, shown, place=None):
        return self._b.harness_remove_old(harness_id, shown, place)

    def harness_other(self, name, place=None):
        return self._b.harness_other(name, place)

    def guides_look(self, place=None):
        return self._b.guides_look(place)

    def guides_change(self, guide, token, place=None, stay=()):
        return self._b.guides_change(guide, token, place, stay)

    def guides_put_back(self, guide, place=None):
        return self._b.guides_put_back(guide, place)

    def folder_show(self):
        return self._b.folder_show()

    def folder_prepare(self, choice):
        return self._b.folder_prepare(choice)

    def folder_run(self, change_id):
        return self._b.folder_run(change_id)

    def folder_cancel(self, change_id):
        return self._b.folder_cancel(change_id)

    def folder_close(self):
        return self._b.folder_close()

    def backup_create(self):
        return self._b.backup_create()

    def backup_check(self):
        return self._b.backup_check()

    def export_run(self):
        return self._b.export_run()

    def export_show(self):
        return self._b.export_show()

    def backup_restore_prepare(self):
        return self._b.backup_restore_prepare()

    def backup_restore_run(self, restore_id, accept_damage=False):
        return self._b.backup_restore_run(restore_id, accept_damage)

    def backup_restore_cancel(self, restore_id=""):
        return self._b.backup_restore_cancel(restore_id)

    def open_finished_folder(self):
        return self._b.open_finished_folder()

    def convert_preview(self):
        return self._b.convert_preview()

    def convert_run(self, convert_id, renames=None):
        return self._b.convert_run(convert_id, renames)

    def convert_cancel(self, convert_id=""):
        return self._b.convert_cancel(convert_id)

    def upgrade_look(self, back=False):
        return self._b.upgrade_look(back)

    def upgrade_start(self, confirmation, back=False):
        return self._b.upgrade_start(confirmation, back)

    def upgrade_finish(self):
        return self._b.upgrade_finish()

    def github_account(self):
        return self._b.github_account()

    def github_create(self, name, login):
        return self._b.github_create(name, login)

    def remote_connect(self, url, login, shared_with):
        return self._b.remote_connect(url, login, shared_with)

    def github_signin(self, step):
        return self._b.github_signin(step)

    def install_git(self):
        return self._b.install_git()

    def git_ready(self):
        return self._b.git_ready()

    def note_list(self, query="", folder=None, guides=False, after=None, sort="name", folded=None, mode="todo"):
        return self._b.note_list(query, folder, guides, after, sort, folded, mode)

    def note_memory_queue(self, paths=None, folder=None):
        return self._b.note_memory_queue(paths, folder)

    def note_keep_documents(self, folder):
        return self._b.note_keep_documents(folder)

    def note_memory_put_back(self, paths):
        return self._b.note_memory_put_back(paths)

    def note_memory_group(self, id):
        return self._b.note_memory_group(id)

    def note_memory_decide(self, id, action, selection=None):
        return self._b.note_memory_decide(id, action, selection)

    def note_memory_groups(self):
        return self._b.note_memory_groups()

    def note_memory_decide_many(self, groups):
        return self._b.note_memory_decide_many(groups)

    def note_memory_skip_many(self, ids):
        return self._b.note_memory_skip_many(ids)

    def note_read(self, path):
        return self._b.note_read(path)

    def note_show_file(self, path):
        return self._b.note_show_file(path)

    def repository_check(self):
        return self._b.repository_check()

    def notes_look(self):
        return self._b.notes_look()

    def first_steps(self, choice):
        return self._b.first_steps(choice)

    def search_model_choice(self, choice):
        return self._b.search_model_choice(choice)

    def set_app_setting(self, name, value, sure=False):
        return self._b.set_app_setting(name, value, sure)

    def set_window_preference(self, name, value):
        return self._b.set_window_preference(name, value)

    def support_show(self):
        return self._b.support_show()

    def updates_look(self):
        return self._b.updates_look()

    def files_changed(self):
        return self._b.files_changed()

    def file_keep(self, file, seen, confirmed=False):
        return self._b.file_keep(file, seen, confirmed)

    def file_put_back(self, file, seen):
        return self._b.file_put_back(file, seen)

    def memory_show_file(self, memory, file=None):
        return self._b.memory_show_file(memory, file)

    def updates_due(self):
        return self._b.updates_due()

    def updates_open(self):
        return self._b.updates_open()

    def updates_install(self):
        return self._b.updates_install()

    def updates_install_state(self):
        return self._b.updates_install_state()

    def updates_install_cancel(self):
        return self._b.updates_install_cancel()

    def updates_install_restart(self):
        return self._b.updates_install_restart()

    def feedback_open(self, kind):
        return self._b.feedback_open(kind)

    def feedback_list(self):
        return self._b.feedback_list()

    def feedback_add(self, text, kind, where):
        return self._b.feedback_add(text, kind, where)

    def feedback_edit(self, original, text, kind, where):
        return self._b.feedback_edit(original, text, kind, where)

    def feedback_remove(self, originals):
        return self._b.feedback_remove(originals)

    def feedback_draft(self, notes):
        return self._b.feedback_draft(notes)

    def feedback_open_draft(self, kind, title, body):
        return self._b.feedback_open_draft(kind, title, body)

    def history_switch(self, on):
        return self._b.history_switch(on)

    def history_overview(self, app="", folder="", start=0):
        return self._b.history_overview(app, folder, start)

    def history_read(self, key, at=0, version=None):
        return self._b.history_read(key, at, version)

    def history_search(self, text, after=None):
        return self._b.history_search(text, after)

    def history_delete(self, session):
        return self._b.history_delete(session)

    def history_delete_all(self):
        return self._b.history_delete_all()

    def meld_overview(self):
        return self._b.meld_overview()

    def meld_live_sessions(self):
        return self._b.meld_live_sessions()

    def meld_delete(self, entry_id):
        return self._b.meld_delete(entry_id)

    def set_assistant_meld(self, assistant_id, enabled):
        return self._b.set_assistant_meld(assistant_id, enabled)

    def set_assistant_live(self, assistant_id, enabled):
        return self._b.set_assistant_live(assistant_id, enabled)

    def messages_summary(self):
        return self._b.messages_summary()

    def assistant_mailboxes(self):
        return self._b.assistant_mailboxes()

    def set_assistant_mailbox(self, assistant_id, mailbox=""):
        return self._b.set_assistant_mailbox(assistant_id, mailbox)

    def messages_overview(self):
        return self._b.messages_overview()

    def messages_list(self, box="owner", limit=100, offset=0, sort="newest"):
        return self._b.messages_list(box, limit, offset, sort)

    def messages_send(self, to_agent, summary, body="", confirmed=False):
        return self._b.messages_send(to_agent, summary, body, confirmed)

    def messages_read(self, msg_id):
        return self._b.messages_read(msg_id)

    def messages_archive(self, box, msg_id):
        return self._b.messages_archive(box, msg_id)

    def messages_mark(self, box, ids, read):
        return self._b.messages_mark(box, ids, read)

    def messages_archive_many(self, box, ids):
        return self._b.messages_archive_many(box, ids)

    def messages_delete_many(self, ids, box="archive"):
        return self._b.messages_delete_many(ids, box)

    def messages_unarchive(self, undo_token):
        return self._b.messages_unarchive(undo_token)

    def assistants_used(self):
        return self._b.assistants_used()

    def whats_new(self):
        return self._b.whats_new()

    def notes_save(self, chosen):
        return self._b.notes_save(chosen)

    def sync_overview(self, remote="origin"):
        return self._b.sync_overview(remote)

    def sync_group_files(self, id, offset=0, limit=200):
        return self._b.sync_group_files(id, offset, limit)

    def sync_save_groups(self, ids, seen, sure=()):
        return self._b.sync_save_groups(ids, seen, sure)

    def sync_never(self, paths=(), group_ids=(), seen=None):
        return self._b.sync_never(paths, group_ids, seen)

    def sync_never_list(self):
        return self._b.sync_never_list()

    def sync_again(self, patterns):
        return self._b.sync_again(patterns)

    def auto_sync_state(self):
        return self._b.auto_sync_state()

    def auto_sync_set(self, schedule, notes, send_backlog=False, sure=False):
        return self._b.auto_sync_set(schedule, notes, send_backlog, sure)

    def share_with_organization(self, organization, remote="origin"):
        return self._b.share_with_organization(organization, remote)

    def search_model_status(self) -> dict[str, str]:
        return better_search.status()

    def download_search_model(self) -> dict[str, str]:
        return semantic.download_model()

    def get_overview(self) -> dict[str, Any]:
        return self._b.get_overview()

    def set_preferences(
        self,
        theme: str | None = None,
        guidance_level: int | None = None,
        starting_point: str | None = None,
        variant: str | None = None,
        single_key_shortcuts: bool | None = None,
    ) -> dict[str, Any]:
        return self._b.set_preferences(
            theme=theme,
            guidance_level=guidance_level,
            starting_point=starting_point,
            variant=variant,
            single_key_shortcuts=single_key_shortcuts,
        )

    def preview_sample(self, domain: str = "personal") -> dict[str, Any]:
        return self._b.preview_sample(domain=domain)

    def preview_typed(
        self,
        value: str,
        domain: str = "personal",
        project: str | None = None,
        predicate: str = "general.preference",
    ) -> dict[str, Any]:
        return self._b.preview_typed(value, domain=domain, project=project, predicate=predicate)

    def preview_paste(self, raw_text: str, domain: str = "personal", project: str | None = None) -> dict[str, Any]:
        return self._b.preview_paste(raw_text, domain=domain, project=project)

    def apply_preview(self, preview_id: str, decisions: dict[str, str]) -> dict[str, Any]:
        return self._b.apply_preview(preview_id, decisions)

    def cancel_preview(self, preview_id: str) -> dict[str, Any]:
        return self._b.cancel_preview(preview_id)

    def set_assistant_access(self, assistant_id: str, mode: str, domains: list[str], projects: list[str] | None = None) -> dict[str, Any]:
        return self._b.set_assistant_access(assistant_id, mode, domains, projects)

    def disconnect_assistant(self, assistant_id: str) -> dict[str, Any]:
        return self._b.disconnect_assistant(assistant_id)

    def set_capture_paused(self, paused: bool) -> dict[str, Any]:
        return self._b.set_capture_paused(paused)

    def mcp_test_call(self, assistant_id: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._b.mcp_test_call(assistant_id, tool, arguments)

    def correct_memory(self, claim_id: str, new_value: str) -> dict[str, Any]:
        return self._b.correct_memory(claim_id, new_value)

    def undo_receipt(self, receipt_id: str) -> dict[str, Any]:
        return self._b.undo_receipt(receipt_id)

    def read_canonical_file(self, rel_path: str) -> dict[str, Any]:
        return self._b.read_canonical_file(rel_path)

    def preview_migration(self) -> dict[str, Any]:
        return self._b.preview_migration()

    def apply_migration(self, preview_id: str) -> dict[str, Any]:
        return self._b.apply_migration(preview_id)

    def restore_migration_recovery(self) -> dict[str, Any]:
        return self._b.restore_migration_recovery()

    def export_portable_backup(self, label: str = "aikb-backup") -> dict[str, Any]:
        return self._b.export_portable_backup(label=label)

    def restore_portable_backup_to_sandbox(self, archive_name: str) -> dict[str, Any]:
        return self._b.restore_portable_backup_to_sandbox(archive_name)

    def verify_remote_url(self, provider: str, url: str) -> dict[str, Any]:
        return self._b.verify_remote_url(provider, url)

    def sync_committed(self, remote_name: str = "origin", push: bool = False, legacy_clients_ready: bool = False, keep_both: bool = False) -> dict[str, Any]:
        return self._b.sync_committed(remote_name, push, legacy_clients_ready, keep_both)

    def evaluate_git_push_safety(self, remote_name: str = "origin") -> dict[str, Any]:
        return self._b.evaluate_git_push_safety(remote_name)

    def preview_support_bundle(self) -> dict[str, Any]:
        return self._b.preview_support_bundle()

    def export_support_bundle(self) -> dict[str, Any]:
        return self._b.export_support_bundle()


def _ui_path(workspace_dir: Path | None = None) -> Path:
    if workspace_dir is None:
        name = "index.html"
    elif starts_with_upgrade(workspace_dir):
        name = "upgrade.html"
    else:
        name = "window.html" if memory_store.is_format3(workspace_dir) else "index.html"
    return Path(__file__).resolve().parent / "ui" / name


def launch_desktop(
    backend: Aikb2PreviewBackend,
    *,
    width: int = 1280,
    height: int = 860,
    measure_ready: bool = False,
) -> int:
    t0 = time.perf_counter()
    import webview

    bridge = Aikb2JsBridge(backend)

    window = webview.create_window(
        title="AIKB",
        url=_ui_path(backend.workspace_dir).as_uri(),
        js_api=bridge,
        width=width,
        height=height,
        background_color="#05080e",
        resizable=True,
    )
    backend.attach_backup_window(window, auto_sync=not measure_ready)

    ready_ok = False

    def _on_loaded(win: webview.Window) -> None:
        nonlocal ready_ok
        deadline = time.perf_counter() + 10.0
        last_error = ""
        while time.perf_counter() < deadline:
            try:
                if win.evaluate_js("Boolean(window.__aikbPreviewReady)") is True:
                    ready_ok = True
                    break
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"[:200]
            time.sleep(0.02)
        if not ready_ok:
            print(f"Error: readiness timed out {last_error}".rstrip(), file=sys.stderr, flush=True)
            win.destroy()
            return
        if measure_ready:
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            print(
                json.dumps(
                    {
                        "first_interactive_ms": elapsed,
                        "os": platform.system(),
                        "variant": backend.variant,
                    }
                ),
                flush=True,
            )
            win.destroy()

    start_kwargs: dict[str, Any] = {}
    if platform.system() == "Linux":
        start_kwargs["gui"] = "gtk"
    try:
        if measure_ready:
            webview.start(_on_loaded, window, **start_kwargs)
            return 0 if ready_ok else 1
        webview.start(**start_kwargs)
        return 0
    finally:
        backend.close_backup_work()
        backend.m1.note_warmup.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="AIKB 2.0 Unified Preview Desktop UI")
    p.add_argument("--workspace", default=None)
    p.add_argument("--staging", default=None)
    p.add_argument("--state", default=None)
    p.add_argument("--variant", default="B", choices=("A", "B"))
    p.add_argument("--scenario", default="interactive")
    p.add_argument("--measure-ready", action="store_true")
    args = p.parse_args(argv)

    tmp_ctx = None
    if args.workspace and args.staging and args.state:
        ws, st, sd = Path(args.workspace), Path(args.staging), Path(args.state)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="aikb-2.0-preview-")
        root = Path(tmp_ctx.name)
        ws, st, sd = root / "workspace", root / "staging", root / "state"

    try:
        backend = Aikb2PreviewBackend(ws, st, sd, variant=args.variant, scenario_label=args.scenario)
        return launch_desktop(backend, measure_ready=args.measure_ready)
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
