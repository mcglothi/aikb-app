"""The explicit note handoff and its journal, using only disposable workspaces."""
import json
import subprocess
import shutil
import time

import pytest

from aikb_app import inbox, memory_store, note_memories, record_sync, semantic
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter, StdioMcpServer
from aikb_app.storage.records import candidate, new_id


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("AIKB_APP_HOME", str(tmp_path / "app"))
    monkeypatch.setattr(semantic, "installed", lambda: False)
    root = tmp_path / "workspace"
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    memory_store.create_workspace(root)
    (root / "projects").mkdir()
    backend = Aikb2PreviewBackend(root, tmp_path / "stage", tmp_path / "state")
    assert backend.set_assistant_access("codex", "read-write", ["work", "projects"], ["garden"])["status"] == "ok"
    backend.set_assistant_access("claude-code", "read-only", ["work", "projects"])
    return root, backend, Aikb2JsBridge(backend)


def write(root, path, text="Water the roses on Tuesday."):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("# Garden\n## Watering\n" + text + "\n", encoding="utf-8")
    return file


def tool(backend, name, assistant="codex", **args):
    server = StdioMcpServer(AikbM1McpAdapter(backend.workspace_dir, backend.m1.staging_dir, assistant))
    reply = server._handle_handshake_era(dict(jsonrpc="2.0", id=1, method="tools/call",
                                            params=dict(name=name, arguments=args)))["result"]
    return reply["content"][0]["text"], reply["isError"]


def request(bridge):
    text = bridge.note_list()["conversion"]["request"]
    start = text.index('{"request":')
    return json.JSONDecoder().raw_decode(text[start:])[0]["request"]


def choose(workspace, path="projects/garden.md", rows=()):
    root, backend, bridge = workspace
    write(root, path)
    assert bridge.note_memory_queue([path]) == dict(status="ok", count=1)
    result, error = tool(backend, "aikb_next_note", request=request(bridge))
    assert not error, result
    note = json.loads(result)
    if rows:
        hand_in(backend, note, rows)
    return note


def hand_in(backend, note, rows, error=False):
    section = note["sections"][0]["section"]
    result, failed = tool(backend, "aikb_submit_note_memories", id=note["id"], memories=[
        dict(text=text, topic=topic, section=section) for text, topic in rows])
    assert failed == error, result
    return result


def picks(group):
    return [dict(index=i, text=row["text"], topic=row["topic"], confirmation=row["reasons"])
            for i, row in enumerate(group["rows"]) if row["status"] in ("clean", "warn")]


def test_only_explicitly_chosen_in_exact_grant(workspace):
    root, backend, bridge = workspace
    chosen = "projects/garden.md"
    for path in (chosen, "projects/garage.md", "projects/garden/unchosen.md", "personal/ungranted.md",
                 "media/video.md", "work/README.md", "_system/private.md"):
        write(root, path)
    assert bridge.note_memory_queue([chosen, "projects/garage.md", "personal/ungranted.md",
                                     "media/video.md", "work/README.md", "_system/private.md"])["count"] == 3
    code = request(bridge)
    for assistant, token in [("codex", ""), ("claude-code", code)]:
        result, error = tool(backend, "aikb_next_note", assistant, request=token)
        assert not error and result == "No chosen note is available."
    result, error = tool(backend, "aikb_next_note", request=code)
    assert not error
    note = json.loads(result)
    assert note["note"] == chosen
    assert note["sections"] == [dict(name="Watering", section='["Garden","Watering",1]',
                                     text="Water the roses on Tuesday.")]
    hand_in(backend, note, [("Water roses on Tuesday.", "rose care")])
    assert tool(backend, "aikb_next_note", request=code) == ("No chosen note is available.", False)


def test_request_rotation_and_strict_handoff_shape(workspace):
    root, backend, bridge = workspace
    write(root, "projects/garden/a.md")
    write(root, "projects/garden/b.md")
    bridge.note_memory_queue(["projects/garden/a.md"])
    old = request(bridge)
    bridge.note_memory_queue(["projects/garden/b.md"])
    assert tool(backend, "aikb_next_note", request=old) == ("No chosen note is available.", False)
    text, error = tool(backend, "aikb_next_note", request=request(bridge))
    assert not error
    note = json.loads(text)
    payload = dict(text="Water the roses.", topic="rose care", section="Other")
    assert tool(backend, "aikb_submit_note_memories", id=note["id"], memories=[payload])[1]
    payload["section"] = note["sections"][0]["section"]
    assert tool(backend, "aikb_submit_note_memories", id=note["id"], memories=[payload] * 13)[1]
    next_text, _ = tool(backend, "aikb_next_note", request=request(bridge))
    assert json.loads(next_text)["id"] == note["id"]
    assert not tool(backend, "aikb_submit_note_memories", id=note["id"], memories=[payload])[1]


def test_revoke_after_read_and_after_handin(workspace):
    _, backend, bridge = workspace
    note = choose(workspace)
    backend.set_assistant_access("codex", "none", [])
    assert "unavailable" in hand_in(backend, note, [("Water roses weekly.", "rose care")], error=True)
    assert tool(backend, "aikb_next_note", request=request(bridge)) == ("No chosen note is available.", False)
    backend.set_assistant_access("codex", "read-write", ["projects"], ["garden"])
    hand_in(backend, note, [("Water roses weekly.", "rose care")])
    group = bridge.note_memory_group(note["id"])
    backend.set_assistant_access("codex", "read-only", ["projects"], ["garden"])
    assert bridge.note_memory_decide(note["id"], "save", picks(group))["status"] == "changed"


def test_note_changes_before_handoff_is_accepted(workspace):
    root, backend, bridge = workspace
    note = choose(workspace)
    write(root, note["note"], "Water the roses on Friday.")
    assert "changed" in hand_in(backend, note, [("Water roses Tuesday.", "rose care")], error=True)
    assert bridge.note_list()["conversion"]["review_count"] == 0


def test_screen_both_note_and_suggestions_even_with_settings_off(workspace):
    root, backend, bridge = workspace
    fixture_secret = "sk-" + "Z" * 24
    path = "projects/garden.md"
    write(root, path, "Water weekly.\n## Private " + fixture_secret + "\n### Child\nPrivate material.")
    backend.set_app_setting("secret_check", "off", True)
    assert bridge.note_memory_queue([path])["count"] == 1
    result, _ = tool(backend, "aikb_next_note", request=request(bridge))
    assert fixture_secret not in result and "Private" not in result
    note = json.loads(result)
    hand_in(backend, note, [("Water roses weekly.", "rose care"),
                            ("Review token rotation quarterly.", "rotation policy"),
                            (fixture_secret, "test input")])
    group = bridge.note_memory_group(note["id"])
    assert [row["status"] for row in group["rows"]] == ["clean", "warn", "blocked"]
    assert fixture_secret not in json.dumps(group)
    assert fixture_secret not in (memory_store.local_dir(root) / "note-memories.json").read_text()
    unchecked = picks(group)
    unchecked[1]["confirmation"] = None
    assert bridge.note_memory_decide(note["id"], "save", unchecked)["status"] == "review"
    edited = picks(group)
    edited[0]["text"] = fixture_secret
    assert bridge.note_memory_decide(note["id"], "save", edited)["issues"][0]["status"] == "blocked"
    assert bridge.note_memory_decide(note["id"], "save", picks(group))["count"] == 2


def test_duplicates_rejections_and_inbox_limit(workspace):
    root, backend, bridge = workspace
    scope = "projects/garden"
    memory_store.add(root, scope, "Water roses weekly.")
    with memory_store._open(root, save=True) as store:
        store.save(store.make(dict(kind="reject", candidate=candidate(store.index.workspace, scope, "Apply dye"))))
    for i in range(inbox.LIMIT):
        assert inbox.propose(backend.m1, "codex", scope, f"Normal proposal {i}") == ("Sent for review", False)
    note = choose(workspace, rows=[("Water roses weekly", "rose care"), ("Apply dye", "rose care"),
                                   ("Grow white roses.", "rose care"), ("Grow white roses", "rose care")])
    group = bridge.note_memory_group(note["id"])
    assert [row["status"] for row in group["rows"]] == ["duplicate", "blocked", "clean", "duplicate"]
    assert group["rows"][0]["duplicate"] == "Water roses weekly."
    assert bridge.note_memory_decide(note["id"], "save", picks(group))["count"] == 1
    assert len(bridge.record_overview()["inbox"]) == inbox.LIMIT


@pytest.mark.parametrize("phase,placed", [("prepared", False), ("flushed", False), ("placed", True)])
def test_interrupted_group_is_whole_and_undo_is_one_operation(workspace, phase, placed):
    root, backend, bridge = workspace
    original = [("Plant specimen number " + str(i), "garden stock") for i in range(12)]
    note = choose(workspace, rows=original)
    group = bridge.note_memory_group(note["id"])

    class Interrupted(BaseException):
        pass

    def stop(at):
        if at == phase:
            raise Interrupted()

    with pytest.raises(Interrupted):
        note_memories.decide(backend.m1, note["id"], "save", picks(group), step=stop)
    assert len(memory_store.recall(root, {"projects/garden"})["memories"]) == (12 if placed else 0)
    after = bridge.note_memory_group(note["id"])
    if placed:
        assert after["revision"]
        result = bridge.note_memory_decide(note["id"], "skip")
    else:
        assert after["interrupted"]
        result = bridge.note_memory_decide(note["id"], "save", picks(after))
    assert bridge.note_list()["notes"] == []
    rev = result["revision"]
    preview = bridge.record_preview_undo(rev)
    assert len(preview["affected"]) == 12
    assert bridge.record_undo(rev, preview["confirmation"])["status"] == "ok"
    assert memory_store.recall(root, {"projects/garden"})["memories"] == []
    assert bridge.note_list()["notes"][0]["path"] == note["note"]


def test_progress_follows_records_and_documents_follow_sync(workspace, tmp_path):
    root, backend, bridge = workspace
    write(root, "media/movie.md")
    write(root, "work/document.md")
    note = choose(workspace, rows=[("Water roses on Tuesday.", "rose care"),
                                   ("Water the roses on Tuesday.", "rose care")])
    before = (root / note["note"]).read_bytes()
    group = bridge.note_memory_group(note["id"])
    assert bridge.note_memory_decide(note["id"], "save", picks(group))["count"] == 2
    assert (root / note["note"]).read_bytes() == before
    matches = backend.assistant_retrieve("codex", "")["matches"]
    repeated = [m for m in matches if m["value"] == "Water the roses on Tuesday."]
    assert len(repeated) == 1 and repeated[0]["target_file"] == note["note"]
    assert bridge.note_keep_documents("work")["status"] == "ok"
    listed = bridge.note_list()
    assert listed["notes"] == []
    assert listed["progress"]["projects"]["done"] == 1
    repo = record_sync._Repo(root)
    choices = [p for p in record_sync._ours(repo, memory_store._store(root)) if p.startswith(note_memories.CHOICES)]
    assert len(choices) == 1
    other = tmp_path / "other"
    shutil.copytree(root, other)
    statuses, kept, activity = note_memories.catalog(other)
    assert statuses == {note["note"]: "done"} and kept == {"work", "media"}
    assert not activity["waiting"]
    (root / note["note"]).write_bytes(before + b"## Tools\nKeep a watering can nearby.\n")
    assert bridge.note_list()["notes"][0]["conversion"] == "changed"
    reply = backend.assistant_retrieve("codex", "")
    assert any(m.get("memory_id") for m in reply["matches"]), reply
    write(root, note["note"], "Water on Friday.")
    assert not any(m.get("memory_id") for m in backend.assistant_retrieve("codex", "")["matches"])


def test_1500_notes_are_paged_and_quick(workspace):
    root, _, bridge = workspace
    for i in range(1500):
        write(root, f"work/{i:04}.md")
    start = time.monotonic()
    response = bridge.note_list()
    assert response["total"] == 1500 and len(response["notes"]) == 100 and response["next"]
    assert bridge.note_memory_queue(folder="work")["count"] == 1500
    response = bridge.note_list()
    assert response["conversion"]["waiting"] == 1500
    assert time.monotonic() - start < 5


def test_a_search_never_trusts_the_details_of_a_file_alone(monkeypatch, tmp_path):
    """Windows cannot always tell from size and time that a note changed. What an assistant gets is read again."""
    import os
    from aikb_app import note_cache
    monkeypatch.setattr(note_cache, "signature", lambda info: (info.st_size, info.st_mtime_ns, 0))
    monkeypatch.setattr(note_cache, "DETAILS_TELL", False)
    monkeypatch.setenv("AIKB_APP_HOME", str(tmp_path / "app"))
    root = tmp_path / "workspace"
    memory_store.create_workspace(root)
    note = root / "work" / "fern.md"
    note.parent.mkdir()

    def write(day):
        note.write_text(f"# Fern\nWater the fern on {day}.\n", encoding="utf-8")
        os.utime(note, ns=(10**18, 10**18))

    write("Mondays")
    backend = Aikb2PreviewBackend(root, tmp_path / "stage", tmp_path / "state")
    backend.set_assistant_access("codex", "read-write", ["work"])
    with memory_store._open(root, save=True) as store:
        store.save(store.make(dict(kind="add", memory=new_id(), scope="work", value="Ferns are thirsty",
                                   source=dict(note="work/fern.md", revision="0" * 64))))
    find = lambda: str(backend.assistant_retrieve("codex", "water the fern"))
    assert "Mondays" in find()
    write("Fridays")
    after = find()
    assert "Fridays" in after and "Mondays" not in after
