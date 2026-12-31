"""Device-local proposals for the owner's review."""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from functools import wraps

from aikb_app import legacy_markdown, memory_similarity, memory_sources, memory_store as memories, platform_dirs
from aikb_app.app_settings import judge_memory
from aikb_app.storage.records import ID, SCOPE, candidate, candidate_fields, candidates_of, new_id, read, encode, scopes_of, topic_fields
from aikb_app.storage.ledger import sync_dir, unify

LIMIT = 20
REJECTED = "You rejected this before"
OPENING, CLOSING = "\"'“‘«([ ", ".,;:!?…\"'”’»)] "


def old_format_waiting(pending, assistant):
    """How many of this assistant's suggestions wait in a workspace from before format 3."""
    count = 0
    for path in pending.glob("*.json"):
        try:
            count += json.loads(path.read_bytes()).get("connection") == "assistant-" + assistant
        except (OSError, ValueError, AttributeError, RecursionError):
            pass
    return count


def grant_lock(method):
    @wraps(method)
    def locked(self, *args, _save=True, **kwargs):
        require = platform_dirs.require_save if _save else platform_dirs.require_workspace
        if not self.workspace_dir.is_dir():
            require(self.workspace_dir)
        if not (getattr(self, "records_workspace", False) or memories.is_format3(self.workspace_dir)):
            require(self.workspace_dir)
            return method(self, *args, **kwargs)
        local = memories.local_dir(self.workspace_dir)
        local.mkdir(parents=True, exist_ok=True)
        with memories._app_lock(local, wait=True):
            require(self.workspace_dir)
            return method(self, *args, **kwargs)
    return locked


def set_assistant_auto_save(service, assistant, enabled):
    data = service._load_grants()
    grant = data.get("assistants", {}).get(assistant)
    if (not memories.is_format3(service.workspace_dir) or service.grant_problem
            or not memories._valid_grant(grant) or grant["mode"] != "read-write"
            or type(enabled) is not bool):
        return dict(status="error", message="Give this assistant Read and suggest access first.")
    grant["auto_save"] = enabled
    service._save_grants(data)
    return dict(status="ok", auto_save=enabled)


def _can_suggest(grant, scope):
    return grant.get("mode") == "read-write" and scope in memories.permitted_scopes(grant, {scope})


def _files(store):
    folder = store.local / "inbox"
    folder.mkdir(exist_ok=True)
    for stale in folder.glob("*.tmp"):
        stale.unlink(missing_ok=True)
    return sorted(p for p in folder.glob("*.json") if ID.fullmatch(p.stem))


def _read(path):
    """A proposal, or ValueError when the file is damaged."""
    try:
        proposal = json.loads(path.read_bytes())
    except RecursionError:
        raise ValueError("Unreadable suggestion") from None
    if not (isinstance(proposal, dict) and proposal.get("id") == path.stem
            and all(isinstance(proposal.get(k), str) for k in ("assistant", "scope", "text"))
            and SCOPE.fullmatch(proposal["scope"]) and isinstance(proposal.get("prepared", {}), dict)):
        raise ValueError("Unreadable suggestion")
    topic_fields(proposal.get("topic"))
    return proposal


def _by(path, assistant):
    try:
        return _read(path)["assistant"] == assistant
    except (OSError, ValueError):
        return False  # the owner sees it as unreadable; it must not stop new suggestions


def _write(path, proposal, step=lambda phase: None):
    temp = path.with_suffix(".tmp")
    try:
        memories.write_file(temp, json.dumps(proposal, ensure_ascii=False).encode("utf-8"))
        step("prepare_flushed")
        memories._replace(temp, path)
        step("prepare_placed")
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


def propose(service, assistant, scope, text, topic=None, *, source=None, step=lambda phase: None):
    try:
        fields = topic_fields(topic)
    except ValueError:
        return "Not accepted: enter a short topic (one to six words, up to 60 characters).", True
    verdict = judge_memory(text, topic or "", owner=False)
    if not isinstance(scope, str) or not SCOPE.fullmatch(scope) or not text.strip() or verdict.status == "blocked":
        return "Not accepted: blocked by local screening. If it should be saved, the person can add it in the AIKB window.", True
    try:
        with memories._open(service.workspace_dir, save=True) as store:
            grant = memories.read_grants(service).get(assistant, {})
            auto_save = grant.get("auto_save") is True
            meta = service._read_meta()
            paused = meta.get("capture_paused", False)
            if not _can_suggest(grant, scope) or paused:
                return "Not accepted: write access denied", True
            if sum(_by(p, assistant) for p in _files(store)) >= LIMIT:
                return "Not accepted: too many waiting", True
            if source is not None:
                def allowed(scope, project):
                    exact = scope + ("/" + project if project else "")
                    return (memories.permitted_scopes(grant, {exact}) and
                            scope in legacy_markdown.available_domains(store.root, meta))

                source = memory_sources.Reader(store.root).capture(source, allowed)
                if source is None:
                    return memory_sources.REFUSED, True
                fields["source"] = source
            pid = new_id()
            proposal = dict(id=pid, assistant=assistant, scope=scope, text=text, at=datetime.now(timezone.utc).isoformat(), **fields)
            try:  # what could never be approved must not wait for the owner
                encode(memories._make(store, dict(kind="add", memory=new_id(), scope=scope, value=text,
                                                  candidate=candidate(memories._workspace_id(store.root), scope, text), **fields)))
            except ValueError:
                return "Not accepted: this text cannot be saved", True
            path = store.local / "inbox" / (pid + ".json")
            if auto_save:
                try:
                    active = store.recall({scope}, topics=True)
                    match = memory_similarity.find(text, topic, active.values)
                    if match is not None:
                        proposal["similar_memory"] = match
                    # These ledger states are known to be withheld. Other reasons
                    # can mean the active-memory check did not see all its inputs.
                    if any(reason.code not in {"rejected", "disputed", "waiting_for_merge"}
                           for reason in active.reasons):
                        proposal["similarity_unavailable"] = True
                except Exception:
                    proposal["similarity_unavailable"] = True
            _write(path, proposal)
            if auto_save and verdict.status != "warn" and not _needs_review(proposal):
                try:
                    result = _decide(store, service, path, "approve", None, None, None, None, step, automatic=True)
                except memories.ReviewRequired:
                    return "Sent for review", False
                if result["status"] == "ok":
                    return "Saved", False
    except platform_dirs.MissingWorkspace as exc:
        return str(exc), True
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return "Not accepted: inbox unavailable", True
    return "Sent for review", False


def _keys(store, scope, text, *, workspace=None):
    """What rejecting this text names: the statement as written, and without the marks around the sentence."""
    workspace = workspace or memories._workspace_id(store.root)
    bare = text.strip().lstrip(OPENING).rstrip(CLOSING).strip()
    return {candidate(workspace, scope, t) for t in (text, bare) if t}


def _matching(store, scope, text):
    items, _, _ = store.owner_snapshot()
    workspace, keys = memories._workspace_id(store.root), _keys(store, scope, text)
    selected = [m for m in items if not m["deleted"] and scope in scopes_of(m)]
    details = store.details_many([m["memory"] for m in selected])
    return [m for m in selected if any(
        h["revision"] in m["tips"] and scope in scopes_of(h["entry"]) and h["entry"].get("value") is not None
        and keys.intersection((candidate(workspace, scope, h["entry"]["value"]),
                               candidates_of(workspace, h["entry"]).get(scope)))
        for h in details[m["memory"]]["history"])]


def _original_keys(store, proposal, scopes, text):
    workspace = memories._workspace_id(store.root)
    return {s: candidate(workspace, s, proposal["text"] if s == proposal["scope"] else text)
            for s in scopes}


def _prepare(store, proposal, action, text, topic, matches, scopes, tags):
    scope = proposal["scope"]
    if action == "reject":
        keys = _keys(store, scope, proposal["text"])
        workspace = memories._workspace_id(store.root)
        for m in matches:
            detail = store.details(m["memory"])
            keys.update(key for h in detail["history"] if h["revision"] in m["tips"]
                        if (key := candidates_of(workspace, h["entry"]).get(scope)))
        return memories._make(store, *(dict(kind="reject", candidate=key) for key in sorted(keys)))
    originals = _original_keys(store, proposal, scopes, text)
    entry = dict(kind="add", memory=new_id(), scopes=scopes, value=text, **candidate_fields(scopes, originals))
    refs = {r for s in scopes for r in store.rejection_refs(text, s, originals[s])}
    if refs:
        supplied = originals if len(scopes) > 1 else originals[scopes[0]]
        try:
            entry = store.outstanding(entry["memory"], text, scopes, candidate=supplied)
        except ValueError as exc:
            if str(exc) != "nothing to settle; save an ordinary add":
                raise
        entry.update(kind="resolve", parents=sorted(set(entry.get("parents", [])) | refs))
    if tags is not None:
        entry["tags_add"] = tags
    entry.update(topic_fields(topic))
    entry.update(memory_sources.fields(proposal))
    return memories._make(store, entry)


def _published(store, record):
    raw = encode(record)
    item = read("", raw, record["workspace"])
    try:
        return unify((store.folder / item.name).read_bytes()) == raw
    except FileNotFoundError:
        return False


def _finish(store, path, proposal, step=lambda phase: None, *, guard=lambda: None):
    """Save what was prepared, unless it already was, and clear the proposal."""
    record = proposal["prepared"]
    entry = record["entries"][0]
    if not _published(store, record):
        ref = store.save(record, step=step, guard=guard)
    else:
        sync_dir(store.folder)
        ref = read("", encode(record), record["workspace"]).ref
    step("saved")
    if "auto_saved_at" in proposal:
        folder = store.local / "auto-saved"
        folder.mkdir(exist_ok=True)
        marker = folder / (entry["memory"] + ".json")
        if not marker.exists():
            _write(marker, dict(assistant=proposal["assistant"], at=proposal["auto_saved_at"],
                                revision=ref + ":0", seen=False))
            sync_dir(store.local)
    path.unlink()
    step("removed")
    sync_dir(path.parent)
    step("finished")
    result = dict(status="ok", changes=[dict(message="Rejected" if entry["kind"] == "reject" else "Saved",
                                            revision=ref + ":0")])
    if entry["kind"] == "reject":
        result["delete_matches"] = _matching(store, proposal["scope"], proposal["text"])
    return result


def _needs_review(proposal):
    return bool(proposal.get("similar_memory") or proposal.get("similarity_unavailable"))


def _shown(store, proposal, active_by_scope=None):
    """What the owner sees. A decision must name it, so it can never apply to anything else."""
    shown = dict(id=proposal["id"], text=proposal["text"], assistant=proposal["assistant"], scope=proposal["scope"],
                 screening=list(judge_memory(proposal["text"], proposal.get("topic", "")).reasons),
                 **topic_fields(proposal.get("topic")), **memory_sources.fields(proposal),
                 rejected=any(store.contains_rejected(value, proposal["scope"], max_words=1000)
                              for value in (proposal["text"], proposal.get("topic", "")) if value))
    if proposal.get("similarity_unavailable"):
        shown["similarity_unavailable"] = True
    if isinstance(proposal.get("similar_memory"), str):
        scope = proposal["scope"]
        if active_by_scope is None:
            active_by_scope = {}
        if scope not in active_by_scope:
            active_by_scope[scope] = store.recall({scope}).values
        shown["similar_text"] = active_by_scope[scope].get(proposal["similar_memory"])
    shown["seen"] = hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()
    return shown


def waiting(service):
    """Every proposal still to be decided. Never saves one: an approval that was cut short is asked again."""
    with memories._open(service.workspace_dir, save=True) as store:
        return _waiting(store)


def _waiting(store):
    result = []
    active_by_scope = {}
    for path in _files(store):
        try:
            proposal = _read(path)
            if "prepared" in proposal and _published(store, proposal["prepared"]):
                try:
                    _finish(store, path, proposal)
                except OSError:
                    pass  # it is saved; only its file is still in use
                continue
            at = proposal.get("at")
            try:
                date = datetime.fromisoformat(at) if isinstance(at, str) else None
                if date is None or date.tzinfo is None:
                    raise ValueError
            except ValueError:
                date = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            result.append(dict(_shown(store, proposal, active_by_scope), at=date.astimezone(timezone.utc).isoformat(timespec="microseconds")))
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            result.append(dict(id=path.stem, unreadable=True))
    return result


def decide(service, pid, action, text=None, seen=None, confirmed=None, topic=None, *, scopes=None, tags=None, step=lambda phase: None):
    if not isinstance(pid, str) or not ID.fullmatch(pid) or action not in {"approve", "reject", "later", "discard"}:
        raise ValueError("Invalid proposal decision")
    with memories._open(service.workspace_dir, save=True) as store:
        path = store.local / "inbox" / (pid + ".json")
        return _decide(store, service, path, action, text, seen, confirmed, topic, step, scopes=scopes, tags=tags)


def decide_many(service, rows, action):
    if action not in ("approve", "reject") or not isinstance(rows, list) or len(rows) > memories.BULK_LIMIT:
        raise ValueError("Invalid selection")
    if any(not isinstance(row, dict) or not isinstance(row.get("id"), str)
           or not ID.fullmatch(row["id"]) or not isinstance(row.get("seen"), str) for row in rows):
        raise ValueError("Invalid selection")
    selected = {row["id"]: row["seen"] for row in rows}
    skipped, count, closer = len(rows) - len(selected), 0, 0
    with memories._open(service.workspace_dir, save=True) as store:
        for pid, seen in selected.items():
            path = store.local / "inbox" / (pid + ".json")
            result = (_decide(store, service, path, action, None, seen, None, None,
                              lambda phase: None, bulk=True) if path.exists() else {})
            count += result.get("status") == "ok"
            closer += result.get("status") in ("confirm", "blocked")
            skipped += result.get("status") not in ("ok", "confirm", "blocked")
    return dict(status="ok", count=count, closer=closer, skipped=skipped)


def _decide(store, service, path, action, text, seen, confirmed, topic, step, *, automatic=False, bulk=False, scopes=None, tags=None):
    if not path.exists():
        return dict(status="ok", changes=[dict(message="Already reviewed")])
    try:
        proposal = _read(path)
        published = "prepared" in proposal and _published(store, proposal["prepared"])
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        if action != "discard":
            return dict(status="error", message="This suggestion cannot be read. You can discard it.")
        path.unlink()
        return dict(status="ok", changes=[dict(message="Discarded")])
    if published:
        return _finish(store, path, proposal, step)
    if action == "later":
        return dict(status="ok")
    shown = _shown(store, proposal)
    if automatic and (shown["screening"] or shown["rejected"]):
        return dict(status="waiting")
    if action == "discard" or (not automatic and seen != shown["seen"]):
        return dict(status="changed", message="This suggestion has changed. Check it again before you decide.")
    if bulk and (shown["screening"] or shown["rejected"]
                 or action == "approve" and _needs_review(proposal)):
        return dict(status="confirm")
    text = proposal["text"] if text is None else text.strip()
    custom = scopes is not None or tags is not None
    if custom and (automatic or bulk or action != "approve"):
        raise ValueError("Only an owner approving a suggestion can set scopes and tags")
    scopes = memories._scopes(proposal["scope"] if scopes is None else scopes)

    def can_publish():
        grant = memories.read_grants(service).get(proposal["assistant"], {})
        return _can_suggest(grant, proposal["scope"]) and not service._read_meta().get("capture_paused", False)

    def guard():
        if action == "approve" and not can_publish():
            raise memories.Unavailable("write_access_denied")
    if action == "approve":
        if not can_publish():
            return dict(status="error", message="This assistant no longer has permission to propose in this scope.")
        topic = proposal.get("topic", "") if topic is None else topic
        topic_fields(topic)
        verdict = judge_memory(text, topic)
        if not text or verdict.status == "blocked":
            return dict(status="blocked", message="Text blocked by local screening.")
        originals = _original_keys(store, proposal, scopes, text)
        duplicates = [s for s in scopes if store.has_text(s, text)
                      and not store.rejection_refs(text, s, originals[s])]
        if duplicates:
            if automatic:
                return dict(status="waiting")
            if custom:
                return dict(status="error", message="One of these scopes already has this text. Leave that scope out and try again.",
                            scopes=duplicates)
            path.unlink()
            return dict(status="ok", changes=[dict(message=memories.ALREADY_HAVE)])
        reasons = list(verdict.reasons) if verdict.status == "warn" else []
        if any(value and (s != proposal["scope"] or value != original_text)
               and store.contains_rejected(value, s, max_words=1000)
               for s in scopes
               for value, original_text in ((text, proposal["text"]), (topic, proposal.get("topic", "")))):
            reasons.append(REJECTED)
        if reasons and confirmed != reasons:
            return dict(status="confirm", reasons=reasons)
    matches = _matching(store, proposal["scope"], proposal["text"]) if action == "reject" else []
    if matches and (bulk or proposal.get("similar_memory")):
        path.unlink()  # a repeat: only the suggestion goes, never the saved memory
        return dict(status="ok", changes=[dict(message="Suggestion removed. Your saved memory stays.")])
    if matches:
        reasons = ["Rejecting this suggestion will also hide the matching saved memory from assistants."]
        if confirmed != reasons:
            return dict(status="confirm", reasons=reasons)
    record = _prepare(store, proposal, action, text, topic, matches, scopes, tags)
    encode(record)  # raises here, before anything is written, if the text cannot be saved
    proposal["prepared"] = record
    proposal.pop("auto_saved_at", None)
    if automatic:
        proposal["auto_saved_at"] = datetime.now(timezone.utc).isoformat()
    step("before_prepare")
    _write(path, proposal, step)
    step("prepared")
    return _finish(store, path, proposal, step, guard=guard)


def _saved_marker(path):
    try:
        data = json.loads(path.read_bytes())
        if isinstance(data, dict) and all(isinstance(data.get(k), str) for k in ("assistant", "at", "revision")):
            return data
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def saved_source(local, memory):
    return _saved_marker(local / "auto-saved" / (memory + ".json"))


def review(service):
    with memories._open(service.workspace_dir, save=True) as store:
        proposals = _waiting(store)
        folder = store.local / "auto-saved"
        markers = {p.stem: data for p in folder.glob("*.json")
                   if (data := _saved_marker(p)) and not data.get("seen")}
        if not markers:
            return proposals, []
        items, _, _ = store.owner_snapshot()
        rows = []
        for item in items:
            marker = markers.get(item["memory"])
            if marker and not item["deleted"] and item["tips"] == [marker["revision"]]:
                rows.append(dict(**{key: item[key] for key in ("memory", "text", "scope", "topic")},
                                 assistant=marker["assistant"], at=marker["at"]))
        return proposals, sorted(rows, key=lambda row: row["at"], reverse=True)


def seen(service, ids):
    if ids is not None and (not isinstance(ids, list)
                            or not all(isinstance(mid, str) and ID.fullmatch(mid) for mid in ids)):
        raise ValueError("Invalid memory selection")
    with memories._open(service.workspace_dir, save=True) as store:
        _waiting(store)  # finish any published save before marking it seen
        folder = store.local / "auto-saved"
        paths = folder.glob("*.json") if ids is None else (folder / (mid + ".json") for mid in ids)
        for path in paths:
            marker = _saved_marker(path)
            if marker and not marker.get("seen"):
                _write(path, dict(marker, seen=True))
    return dict(status="ok")
