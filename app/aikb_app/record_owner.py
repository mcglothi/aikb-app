"""Window-only owner actions for record workspaces."""
import re
import sqlite3
from functools import wraps

from aikb_app import app_settings, first_steps, inbox, memory_store as memories, session_history
from aikb_app.m1.screening import INJECTION_PATTERNS, SECRET_PATTERNS
from aikb_app.storage.records import SCOPE, TOPIC_ERROR, new_id
from aikb_app.storage.ledger import HistoryLost


def error_message(exc):
    if isinstance(exc, memories.SaveUncertain):
        return str(exc)
    if isinstance(exc, memories.Unavailable):
        return memories.WORDS.get(str(exc), "Memory storage is unavailable.")
    if isinstance(exc, memories.ReviewRequired):
        return "This memory has versions that disagree. Refresh and choose what to keep."
    code = memories.storage_error(exc)
    if code != "save_unavailable":
        return memories.WORDS[code]
    if isinstance(exc, PermissionError):
        return "AIKB cannot access memory storage. Check folder permissions."
    if str(exc) in ("Memory changed since preview; refresh and try again", "Unknown memory",
                    "Memory is not available for replacement"):
        return "This memory has changed or is no longer available. Refresh and try again."
    if isinstance(exc, HistoryLost):
        return "Memory history needs repair."
    if str(exc) in (TOPIC_ERROR, "Choose a topic for this memory."):
        return str(exc)
    if isinstance(exc, ValueError):
        return "This change is no longer available or cannot be applied. Refresh and try again."
    return "Memory storage could not be accessed. Check the folder and unfinished saves."


OWNER_ERRORS = (memories.SaveUncertain, ValueError, OSError, KeyError, IndexError,
                StopIteration, TypeError, sqlite3.Error)


def owner_action(method):
    @wraps(method)
    def action(self, *args, **kwargs):
        if not self.workspace_dir.is_dir():
            return {"status": "error", "message": memories.WORDS["records_folder_unavailable"]}
        if not memories.is_format3(self.workspace_dir):
            return {"status": "error", "message": "This AIKB uses the older storage. Upgrade it first."}
        try:
            return method(self, *args, **kwargs)
        except OWNER_ERRORS as exc:
            return {"status": "error", "message": error_message(exc)}
    return action


def input_lines(text, paste):
    if not paste:
        return [text.strip()] if text.strip() else []
    return [body for line in text.splitlines()
            if (body := re.sub(r"^([-*•]|\d+[.)])\s+", "", line.strip()).strip())
            and not line.strip().startswith(("#", ">", "---"))]


def _readers_by_scope(service, scopes):
    """Assistants whose current non-paused grant permits reading each scope through AIKB search.

    "work/*" stands for a project that does not exist yet and that no grant names; projects that a grant
    names are listed even before they exist, so the window can say who will read one before it is created.
    """
    grants = memories.read_grants(service)
    scopes = {*scopes, "work/*", *(f"work/{name}" for grant in grants.values() if memories._valid_grant(grant) for name in grant.get("projects") or [])}
    return {
        s: sorted(
            aid for aid, grant in grants.items()
            if s in memories.permitted_scopes(grant, {s})
        )
        for s in sorted(scopes)
    }


def _local_git_remote_state(root, remote="origin"):
    """Read-only local Git remote check (never contacts the network)."""
    import subprocess
    from aikb_app import filelock, platform_dirs
    setup = platform_dirs.git_setup()
    if not setup.get("available"):
        return {"git_available": False, "has_repo": False, "has_remote": False, "remote": remote}
    if not (root / ".git").exists():
        return {"git_available": True, "has_repo": False, "has_remote": False, "remote": remote}
    git = filelock.git_executable()
    if not git:
        return {"git_available": False, "has_repo": True, "has_remote": False, "remote": remote}
    try:
        res = subprocess.run(
            [git, "remote", "get-url", "--all", remote],
            cwd=root, capture_output=True, text=True, timeout=5,
        )
        has_remote = res.returncode == 0 and bool(res.stdout.strip())
        return {"git_available": True, "has_repo": True, "has_remote": has_remote, "remote": remote}
    except (OSError, subprocess.SubprocessError):
        return {"git_available": True, "has_repo": True, "has_remote": False, "remote": remote}


def _held(texts, confirmed):
    """texts: words, or (words, topic). Why these words are not saved now, or None. A yes counts only for what looks like a password, and only when the person chose to be asked."""
    pairs = [text if isinstance(text, tuple) else (text, "") for text in texts]
    found = {app_settings.judge_memory(text or "", topic or "").status for text, topic in pairs if text or topic}
    if "blocked" in found:
        return dict(status="blocked", message="This looks like a password, key or hidden instruction, so AIKB did not save it.")
    if "warn" in found and confirmed is not True:
        return dict(status="blocked", message="This looks like a password or key. AIKB saves it only after you say so.")
    return None


class RecordOwner:
    @owner_action
    def record_overview(self, query="", scope="", show_deleted=False, after=None, sort="newest"):
        root = self.workspace_dir
        pending = memories.unfinished(root)
        for item in pending:
            item["message"] = memories.WORDS.get(item["why"], item["why"])
        try:
            proposals, new = inbox.review(self.m1)
            overview = memories.owner_memories(root, query, scope, show_deleted, after, sort)
            all_scopes = (
                {"personal", "work"}
                | set(overview.get("scopes", []))
                | {m["scope"] for m in overview.get("memories", []) if m.get("scope")}
                | {p["scope"] for p in proposals if not p.get("unreadable") and p.get("scope")}
            )
            return dict(status="ok", unfinished=pending, inbox=proposals, new=new,
                        readers=_readers_by_scope(self.m1, all_scopes),
                        git_remote=_local_git_remote_state(root), first_steps=first_steps.look(root), settings=app_settings.read(), history_kept=session_history.any_kept(), last_used=first_steps.last_used(root),
                        **overview)
        except OWNER_ERRORS as exc:
            return dict(status="error", message=error_message(exc), memories=[], rejections=[],
                        unfinished=pending, scopes=[], readers={}, total_memories=0,
                        git_remote=_local_git_remote_state(root),
                        active_count=0, needs_review=0, next_page=None)

    @owner_action
    def record_inbox_decide(self, pid, action, text=None, seen=None, confirmed=None, topic=None):
        return inbox.decide(self.m1, pid, action, text, seen, confirmed, topic)

    @owner_action
    def record_inbox_decide_many(self, rows, action):
        return inbox.decide_many(self.m1, rows, action)

    @owner_action
    def record_select_memories(self, query="", scope="", show_deleted=False):
        return memories.select_memories(self.workspace_dir, query, scope, show_deleted)

    @owner_action
    def record_delete_many(self, rows):
        return memories.change_many(self.workspace_dir, rows)

    @owner_action
    def record_move_many(self, rows, scope):
        if not isinstance(scope, str) or not SCOPE.fullmatch(scope):
            raise ValueError("Invalid scope")
        return memories.change_many(self.workspace_dir, rows, scope)

    @owner_action
    def set_assistant_auto_save(self, assistant_id, enabled):
        return self.m1.set_assistant_auto_save(assistant_id, enabled)

    def record_new(self):
        return inbox.review(self.m1)[1]

    @owner_action
    def record_seen(self, ids=None):
        return inbox.seen(self.m1, ids)

    @owner_action
    def record_put_back(self):
        count = memories.put_back(self.workspace_dir)
        return dict(status="ok", count=count, message="AIKB put it back." if count else
                    "AIKB has no copy of its own to put back. A backup may still have one.")

    @owner_action
    def record_history(self, memory):
        detail = memories.details(self.workspace_dir, memory)
        if detail is None:
            return dict(status="error", message="This memory is no longer available.")
        history = detail["history"]
        undone = {h["record"]["basis"]["reason"][5:] for h in history
                  if h["active"] and not h["dismissed"] and
                  h["record"]["basis"].get("reason", "").startswith("undo ")}
        labels = {"add": "Added", "replace": "Edited", "resolve": "Edited", "delete": "Deleted",
                  "reject": "Rejection", "retract": "Deleted", "dismiss": "Restored"}
        for h in history:
            kind = h["entry"]["kind"]
            restored = kind in ("replace", "resolve") and h["record"]["basis"].get("reason", "").startswith("undo ")
            h["label"] = "Restored" if restored else labels.get(kind, "Changed")
            h["can_undo"] = bool(h["active"] and not h["dismissed"] and
                                 h["revision"] not in undone and any(h["undo"].values())
                                 and memories.can_undo(h, history))
        source = inbox.saved_source(memories.local_dir(self.workspace_dir), memory)
        if source:
            detail.update(assistant=source["assistant"], auto_saved_revision=source["revision"])
        return dict(status="ok", **detail)

    @owner_action
    def record_screen(self, text, paste=False, topic=None):
        lines = input_lines(text, paste)
        screens = [app_settings.judge_memory(line, topic or "") for line in lines]
        # A multiline credential can escape a per-line scan. A private key
        # header also means the following lines may contain key material.
        if paste and any(name == "private_key_block" or "\n" in match.group()
                         for name, pattern in ([] if app_settings.read()["secret_check"] == "off" else SECRET_PATTERNS) + INJECTION_PATTERNS
                         for match in pattern.finditer(text)):
            return dict(status="blocked", message="This looks like a password, key or hidden instruction, so AIKB did not save it.")
        return dict(status="ok", items=[dict(text=s.sanitized_preview, status=s.status, reasons=s.reasons)
                                       for s in screens])

    @owner_action
    def stage_record_input(self, text, scope, paste=False):
        if not SCOPE.fullmatch(scope):
            return dict(status="error", display_message="Invalid scope.")
        preview = self.record_screen(text, paste)
        if preview["status"] != "ok" or not preview["items"]:
            return dict(status="blocked", display_message=preview.get("message", "No memories supplied."))
        items = [dict(revision_key=new_id(), value=item["text"], scope=scope,
                      screening=dict(status=item["status"], reasons=item["reasons"]),
                      approvable=item["status"] != "blocked", reconcile_status="new",
                      predicate="", target_file=scope) for item in preview["items"]]
        preview_id = new_id()
        if not hasattr(self, "_record_previews"):
            self._record_previews = {}
        self._record_previews[preview_id] = items
        return dict(status="ok", preview_id=preview_id, items=items,
                    counts=dict(total=len(items), blocked=sum(not i["approvable"] for i in items)))

    def apply_record_input(self, preview_id, decisions):
        items = self._record_previews.pop(preview_id)
        changes = []
        failed = False
        for item in items:
            if item["approvable"] and decisions.get(item["revision_key"]) == "accept":
                result = self.record_add(item["value"], item["scope"], confirmed=True)
                failed |= result["status"] != "ok"
                changes.extend(result.get("changes", [dict(message=result.get("message", "Save failed"))]))
        return dict(status="error" if failed else "ok", changes=changes)

    @owner_action
    def record_add(self, text, scope, paste=False, confirmed=False, topic=None):
        fields = memories.topic_fields(topic)
        if not SCOPE.fullmatch(scope):
            return dict(status="error", message="Invalid scope.")
        preview = self.record_screen(text, paste, topic)
        if preview["status"] != "ok":
            return preview
        changes = []
        failed = False
        for line, verdict in zip(input_lines(text, paste), preview["items"]):
            if verdict["status"] == "blocked" or verdict["status"] == "warn" and confirmed is not True:
                failed = True
                changes.append(dict(message="Blocked or unconfirmed text was skipped."))
                continue
            try:
                result = memories.add(self.workspace_dir, scope, line, with_revision=True, **fields)
            except OWNER_ERRORS as exc:
                failed = True
                changes.append(dict(message=error_message(exc)))
                continue
            if result == memories.ALREADY_HAVE:
                changes.append(dict(message=result))
            else:
                mid, revision = result
                changes.append(dict(message=f"Added {line}", memory=mid, revision=revision))
        return dict(status="error" if failed else "ok", changes=changes)

    @owner_action
    def record_replace(self, memory, text, expected, confirmed=False, topic=None):
        text = text.strip()
        detail = memories.details(self.workspace_dir, memory)
        if not detail or detail["tips"] != expected:
            raise ValueError("Memory changed since preview; refresh and try again")
        held = _held([(text, detail.get("topic") if topic is None else topic)], confirmed)
        if held:
            return held
        before = detail["value"]
        mid, revision = memories.replace(self.workspace_dir, memory, text, expected=expected, with_revision=True, topic=topic)
        return dict(status="ok", changes=[dict(message=f"Changed {before} to {text}" if before != text else "Saved changes", memory=mid, revision=revision)])

    @owner_action
    def record_choices(self, memory):
        """What each side of a conflict says. A side without text deleted the memory."""
        detail = memories.details(self.workspace_dir, memory)
        if detail is None:
            return dict(status="error", message="This memory is no longer available.")
        choices = []
        for h in sorted((h for h in detail["history"] if h["revision"] in detail["tips"]),
                        key=lambda h: h["record"].get("created_at") or "", reverse=True):
            choice = dict(topic=h["entry"].get("topic", ""), text=h["entry"].get("value"), scope=h["entry"].get("scope"), date=h["record"].get("created_at"))
            if all((c["text"], c["scope"], c["topic"]) != (choice["text"], choice["scope"], choice["topic"]) for c in choices):
                choices.append(choice)
        return dict(status="ok", choices=choices, tips=detail["tips"])

    @owner_action
    def record_settle(self, memory, text, scope, expected, confirmed=False, topic=None):
        choices = self.record_choices(memory)
        if choices["status"] != "ok":
            return choices
        text = text.strip() if (text, scope) not in {(c["text"], c["scope"]) for c in choices["choices"]} else text
        if topic is None:
            labels = {c["topic"] for c in choices["choices"] if (c["text"], c["scope"]) == (text, scope)}
            if len(labels) > 1:
                raise ValueError("Choose a topic for this memory.")
            topic = next(iter(labels), "")
        held = _held([(text, topic)], confirmed)
        if held:
            return held
        memories.settle(self.workspace_dir, memory, text, scope, expected=expected, topic=topic)
        return dict(status="ok", changes=[dict(message=f"Kept {text}", memory=memory)])

    @owner_action
    def record_delete(self, memory, expected):
        detail = memories.details(self.workspace_dir, memory)
        if not detail or detail["tips"] != expected:
            raise ValueError("Memory changed since preview; refresh and try again")
        before = detail["value"]
        revision = memories.delete(self.workspace_dir, memory, expected=expected)
        return dict(status="ok", changes=[dict(message=f"Deleted {before}", memory=memory, revision=revision)])

    @owner_action
    def record_preview_undo(self, revision):
        preview = memories.preview_undo(self.workspace_dir, revision)
        texts, topics, back = preview.get("affected") or {}, preview.get("affected_topics") or {}, []
        for memory in {*texts, *topics}:
            now = memories.details(self.workspace_dir, memory) or {}
            text, topic = (pair[memory][1] if memory in pair else now.get(name) for pair, name in ((texts, "value"), (topics, "topic")))
            if text and (text != now.get("value") or topic != now.get("topic")):
                back.append((text, topic))
        held = _held(back, True)
        if held:
            return held
        return dict(preview, needs_confirmation=True, warning=app_settings.WARNING) if _held(back, False) else preview

    @owner_action
    def record_undo(self, revision, confirmation):
        preview = self.record_preview_undo(revision)  # the window asked first if this brings back what looks like a password
        if preview["status"] == "blocked" or "warning" in preview and confirmation is None:
            return dict(preview, status="blocked" if preview["status"] == "blocked" else "confirmation_required")
        return memories.undo(self.workspace_dir, revision, confirmation=confirmation)

    @owner_action
    def record_retry(self, pending_id, confirmed=False):
        held = _held([(one.get("text"), one.get("topic")) for one in memories.unfinished(self.workspace_dir) if one["id"] == pending_id], confirmed)
        if held:
            return held
        result = memories.retry_unfinished(self.workspace_dir, pending_id)
        return dict(status="ok") if result["status"] == "already_finished" else result

    @owner_action
    def record_discard(self, pending_id):
        if not isinstance(pending_id, str) or not pending_id:
            return dict(status="error", message="Select an unfinished save.")
        memories.discard_unfinished(self.workspace_dir, pending_id)
        return dict(status="ok")
