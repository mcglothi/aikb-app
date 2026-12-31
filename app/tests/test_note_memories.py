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
    subprocess.run(["git", "init", "-q", str(root)], check=True)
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


def many_picks(groups):
    return [dict(id=group["id"], selection=picks(group)) for group in groups]


def test_bulk_review_keeps_unticked_rows_and_undo_covers_all_notes(workspace):
    root, _, bridge = workspace
    a = choose(workspace, "projects/garden/a.md", [
        ("Grow the roses.", "rose care"), ("Cover the bulbs.", "winter care")])
    b = choose(workspace, "projects/garden/b.md", [
        ("Grow the roses", "rose care"), ("Trim the hedge.", "hedge care")])
    groups = bridge.note_memory_groups()["groups"]
    assert [group["id"] for group in groups] == [a["id"], b["id"]]
    assert groups[1]["rows"][0]["reasons"] == ["Repeated in another note"]
    selection = many_picks(groups)
    selection[0]["selection"].pop()
    result = bridge.note_memory_decide_many(selection)
    assert (result["count"], result["notes"], result["left"], result["problems"]) == (2, 2, 1, [])
    left, = bridge.note_memory_groups()["groups"]
    assert left["id"] == a["id"]
    assert [(row["text"], row["left"]) for row in left["rows"]] == [("Cover the bulbs.", True)]
    rev = result["revision"]
    preview = bridge.record_preview_undo(rev)
    assert len(preview["affected"]) == 2
    assert bridge.record_undo(rev, preview["confirmation"])["status"] == "ok"
    assert memory_store.recall(root, {"projects/garden"})["memories"] == []
    assert bridge.note_memory_skip_many([a["id"]])["problems"] == []
    assert bridge.note_memory_groups()["groups"] == []
    assert (root / a["note"]).is_file()


def test_bulk_review_saves_good_rows_despite_changes_warnings_and_duplicates(workspace):
    root, _, bridge = workspace
    a = choose(workspace, "projects/garden/a.md", [("Grow the roses.", "rose care")])
    b = choose(workspace, "projects/garden/b.md", [("Water the hedge.", "hedge care")])
    c = choose(workspace, "projects/garden/c.md", [("Review token rotation quarterly.", "rotation policy"),
                                                  ("Grow the roses", "rose care"), ("Trim the hedge.", "hedge care")])
    groups = [bridge.note_memory_group(note["id"]) for note in (a, b, c)]
    selection = many_picks(groups)
    selection[2]["selection"][0]["confirmation"] = None
    write(root, b["note"], "New watering instructions.")
    result = bridge.note_memory_decide_many(selection)
    assert (result["count"], result["notes"], result["left"]) == (2, 2, 3)
    assert [(issue["id"], issue.get("index")) for issue in result["problems"]] == [
        (b["id"], None), (c["id"], 0), (c["id"], 1)]
    assert bridge.note_memory_group(b["id"])["changed"]
    assert all(row["left"] for row in bridge.note_memory_group(c["id"])["rows"])


def test_bulk_review_rechecks_access_and_revision_in_guard(workspace):
    root, backend, bridge = workspace
    a = choose(workspace, "projects/garden/a.md", [("Grow the roses.", "rose care")])
    b = choose(workspace, "projects/garden/b.md", [("Trim the hedge.", "hedge care")])
    backend.set_assistant_access("claude-code", "read-write", ["work"])
    path = "work/guard.md"
    write(root, path)
    bridge.note_memory_queue([path])
    c = note_memories.next_note(backend.m1, "claude-code", request(bridge))
    note_memories.submit(backend.m1, "claude-code", c["id"], [
        dict(text="Cover the bulbs.", topic="winter care", section=c["sections"][0]["section"])])
    selection = many_picks(bridge.note_memory_groups()["groups"])

    changed = False

    def change(phase):
        nonlocal changed
        if phase == "prepared" and not changed:
            changed = True
            write(root, b["note"], "New trimming instructions.")
            # Simulate an outside writer while the app's save lock is held.
            grants = backend.m1._load_grants()
            grants["assistants"]["claude-code"]["mode"] = "read-only"
            backend.m1.grants_path.write_text(json.dumps(grants))

    result = note_memories.decide_many(backend.m1, selection, step=change)
    assert result["count"] == 1
    assert [issue["id"] for issue in result["problems"]] == [b["id"], c["id"]]
    assert [g["id"] for g in bridge.note_memory_groups()["groups"]] == [b["id"], c["id"]]
    assert (root / a["note"]).exists()


def test_bulk_review_recovers_between_parts_and_keeps_unticked_rows(workspace):
    root, backend, bridge = workspace
    a = choose(workspace, "projects/garden/a.md", [
        ("Grow the roses.", "rose care"), ("Cover the bulbs.", "winter care")])
    b = choose(workspace, "projects/garden/b.md", [("Trim the hedge.", "hedge care")])
    selection = many_picks(bridge.note_memory_groups()["groups"])
    selection[0]["selection"].pop()

    class Interrupted(BaseException):
        pass

    def stop(phase):
        if phase == "placed":
            raise Interrupted()

    with pytest.raises(Interrupted):
        note_memories.decide_many(backend.m1, selection, step=stop)
    journal, = memory_store.local_dir(root).glob("prepared-*.json")
    first, second = json.loads(journal.read_bytes())["records"]
    assert first["operation"] == dict(second["operation"], part=1)
    assert second["operation"]["part"] == second["operation"]["of"] == 2
    assert [record["entries"][0]["source"]["note"] for record in (first, second)] == [a["note"], b["note"]]
    assert all(record["extracted_by"] == "codex" and record["created_at"]
               and record["entries"][0]["evidence"].startswith(note_memories.memory_sources.NOTE_SNAPSHOT) for record in (first, second))
    assert bridge.note_memory_group(a["id"])["rows"][0]["left"]
    assert bridge.note_memory_group(b["id"])["revision"]
    result = bridge.note_memory_skip_many([b["id"]])
    preview = bridge.record_preview_undo(result["revision"])
    assert len(preview["affected"]) == 2
    assert bridge.record_undo(result["revision"], preview["confirmation"])["status"] == "ok"


def test_bulk_review_retry_from_an_old_page_does_not_mix_up_rows(workspace):
    root, backend, bridge = workspace
    a = choose(workspace, "projects/garden/a.md", [
        ("Grow the roses.", "rose care"), ("Cover the bulbs.", "winter care"), ("Feed the hens.", "hen care")])
    choose(workspace, "projects/garden/b.md", [("Trim the hedge.", "hedge care")])
    groups = bridge.note_memory_groups()["groups"]
    selection = [dict(one, count=len(group["rows"])) for one, group in zip(many_picks(groups), groups)]
    old = selection[0]["selection"]
    selection[0]["selection"] = old[:1]

    def full(phase):
        if phase == "placed":
            raise OSError("disk full")

    with pytest.raises(OSError):
        note_memories.decide_many(backend.m1, selection, step=full)
    selection[0]["selection"] = old[1:2]  # the page still shows all three rows
    result = bridge.note_memory_decide_many(selection)
    assert (result["count"], result["left"]) == (0, 2)
    assert dict(id=a["id"], message=note_memories.PARTLY) in result["problems"]
    left, = bridge.note_memory_groups()["groups"]
    assert [row["text"] for row in left["rows"]] == ["Cover the bulbs.", "Feed the hens."]
    assert bridge.note_memory_decide(a["id"], "save", [dict(old[1], position=1)])["status"] == "changed"
    assert bridge.note_memory_decide(a["id"], "save", [dict(old[2], position=2)])["status"] == "changed"
    assert bridge.note_memory_decide(a["id"], "save", [dict(old[1], index=0, position=1)])["count"] == 1


def test_bulk_review_keeps_the_twin_of_a_row_that_was_edited(workspace):
    _, _, bridge = workspace
    choose(workspace, "projects/garden/a.md", [("Grow the roses.", "rose care")])
    b = choose(workspace, "projects/garden/b.md", [("Grow the roses.", "rose care")])
    groups = bridge.note_memory_groups()["groups"]
    selection = many_picks(groups)
    selection[0]["selection"][0]["text"] = "Grow the tulips."
    selection[0]["edited"] = [0]
    assert bridge.note_memory_decide_many(selection)["left"] == 1
    left, = bridge.note_memory_groups()["groups"]
    assert (left["id"], left["rows"][0]["text"], left["rows"][0]["status"]) == (b["id"], "Grow the roses.", "clean")


def test_bulk_review_keeps_the_twin_when_the_edited_row_is_not_saved_yet(workspace):
    _, _, bridge = workspace
    choose(workspace, "projects/garden/a.md", [("Grow the roses.", "rose care"), ("Feed the hens.", "hen care")])
    b = choose(workspace, "projects/garden/b.md", [("Grow the roses.", "rose care")])
    selection = many_picks(bridge.note_memory_groups()["groups"])
    selection[0].update(selection=selection[0]["selection"][1:], edited=[0])
    assert bridge.note_memory_decide_many(selection)["left"] == 2
    assert b["id"] in [group["id"] for group in bridge.note_memory_groups()["groups"]]


def test_bulk_review_can_show_other_notes_if_one_group_is_unreadable(workspace):
    root, _, bridge = workspace
    a = choose(workspace, "projects/garden/a.md", [("Grow the roses.", "rose care")])
    b = choose(workspace, "projects/garden/b.md", [("Trim the hedge.", "hedge care")])
    with memory_store._open(root, save=True) as store:
        state = note_memories._state(store)
        del state["jobs"][a["id"]]["rows"][0]["topic"]
        note_memories._write(store, state)
    failed, good = bridge.note_memory_groups()["groups"]
    assert (failed["id"], failed["status"]) == (a["id"], "error")
    assert (good["id"], good["status"]) == (b["id"], "ok")
    result = bridge.note_memory_decide_many(many_picks([failed, good]))
    assert result["count"] == 1 and result["problems"][0]["id"] == a["id"]


def test_bulk_review_for_a_thousand_rows(workspace, monkeypatch):
    root, backend, bridge = workspace
    paths = [f"projects/garden/{i:03}.md" for i in range(100)]
    for path in paths:
        write(root, path)
    bridge.note_memory_queue(paths)
    token = request(bridge)
    for i in range(100):
        note = note_memories.next_note(backend.m1, "codex", token)
        hand_in(backend, note, [(f"Plant garden specimen {i} type {j}.", "garden stock") for j in range(10)])
    snapshot = memory_store._store(root).__class__.owner_snapshot
    calls = []

    def counted(store, **kwargs):
        calls.append(1)
        return snapshot(store, **kwargs)

    monkeypatch.setattr(memory_store._store(root).__class__, "owner_snapshot", counted)
    start = time.monotonic()
    groups = bridge.note_memory_groups()["groups"]
    assert len(calls) == 1 and len(groups) == 100
    result = bridge.note_memory_decide_many(many_picks(groups))
    assert result["count"] == 1000 and result["notes"] == 100
    assert time.monotonic() - start < 5


# From the first real use at work: empty answers, long notes, passwords in a table, code blocks, and what waits for the owner

def read_next(backend, bridge, **args):
    text, error = tool(backend, "aikb_next_note", request=request(bridge), **args)
    assert not error, text
    return json.loads(text)


def test_nothing_to_save_closes_the_note_by_itself(workspace):
    root, backend, bridge = workspace
    note = choose(workspace)
    assert "nothing to save" in hand_in(backend, note, [])
    assert "nothing to save" in hand_in(backend, note, [])  # the answer got lost and the assistant tries again
    listed = bridge.note_list()
    assert listed["conversion"]["nothing"] == [note["note"]] and listed["conversion"]["review_count"] == listed["conversion"]["waiting"] == 0
    assert bridge.note_memory_groups()["groups"] == [] and listed["progress"]["projects"]["done"] == 1
    assert bridge.note_memory_queue([note["note"]])["count"] == 0
    write(root, note["note"], "Water them on Friday now.")  # a changed note is to do again
    assert bridge.note_list()["conversion"]["nothing"] == [] and bridge.note_list()["progress"]["projects"]["todo"] == 1


def test_a_note_with_nothing_can_be_put_back(workspace):
    _, backend, bridge = workspace
    note = choose(workspace)
    hand_in(backend, note, [])
    assert bridge.note_memory_put_back([note["note"]]) == dict(status="ok")
    assert bridge.note_list()["progress"]["projects"]["todo"] == 1
    assert bridge.note_memory_queue([note["note"]])["count"] == 1
    assert bridge.note_memory_put_back("x")["status"] == "error"


def test_empty_groups_of_rc7_close_too(workspace):
    _, backend, bridge = workspace
    note = choose(workspace)
    store = memory_store._store(backend.workspace_dir)
    state = json.loads((store.local / "note-memories.json").read_bytes())
    state.pop("nothing")
    job = state["jobs"][note["id"]]
    job.pop("parts"), job.pop("read")
    job.update(rows=[], scope="projects/garden", snapshot="0" * 64)
    (store.local / "note-memories.json").write_text(json.dumps(state))
    assert note_memories.review_count(backend.workspace_dir) == 0
    assert bridge.note_list()["conversion"]["nothing"] == [note["note"]]
    job.update(rows=None)
    del job["rows"]  # read with rc.7, handed in with this version
    (store.local / "note-memories.json").write_text(json.dumps(state))
    hand_in(backend, note, [("Water roses on Tuesday.", "rose care")])
    assert note_memories.review_count(backend.workspace_dir) == 1
    assert bridge.record_overview()["note_reviews"] == 1


def test_a_long_note_comes_in_parts_and_nothing_is_lost(workspace):
    root, backend, bridge = workspace
    body = "\n".join(f"{n} The bed by the wall gets water \u00e9very day." for n in range(1500))
    path = "projects/garden.md"
    write(root, path, body + "\n## Pruning\nIn March.")
    bridge.note_memory_queue([path])
    first = read_next(backend, bridge, part=3)  # nothing was read yet, so it starts at the beginning
    assert first["part"] == 1 and first["parts"] > 3 and "part 2" in first["next"]
    assert "part 2" in hand_in(backend, first, [("Water daily.", "rose care")], error=True)
    assert "part 2" in hand_in(backend, first, [], error=True)
    parts = [first] + [read_next(backend, bridge, part=n) for n in range(2, first["parts"] + 1)]
    assert read_next(backend, bridge, part=2) == parts[1] or read_next(backend, bridge, part=2)["sections"] == parts[1]["sections"]
    texts = {}
    for one in parts:
        assert len(json.dumps(one, ensure_ascii=False)) < 25_000
        for section in one["sections"]:
            texts[section["name"]] = texts.get(section["name"], "") + section["text"]
    assert texts == {"Watering": body, "Pruning": "In March."}
    assert "whole note" in parts[-1]["next"]
    hand_in(backend, first, [("Water the bed by the wall daily.", "rose care")])


def test_a_long_note_that_changes_is_read_again_from_the_start(workspace):
    root, backend, bridge = workspace
    path = "projects/garden.md"
    write(root, path, "Water every day.\n" * 3000)
    bridge.note_memory_queue([path])
    first = read_next(backend, bridge)
    write(root, path, "Water every week.\n" * 3000)
    again = read_next(backend, bridge, part=2)
    assert again["part"] == 1 and again["id"] != first["id"]


def test_passwords_in_other_shapes_stay_here_and_the_owner_hears_of_it(workspace):
    root, backend, bridge = workspace
    secret, path = "Hunter2!x", "projects/garden.md"
    write(root, path, f"| user | password |\n|---|---|\n| admin | {secret} |\n\nThe pump runs at noon.")
    write(root, "projects/plain.md")
    assert bridge.note_memory_queue([path, "projects/plain.md"])["count"] == 2
    assert bridge.note_list()["conversion"]["hidden"] == [path]
    text, error = tool(backend, "aikb_next_note", request=request(bridge))
    assert not error and secret not in text and "The pump runs at noon." in text and "hidden by AIKB" in text
    hand_in(backend, json.loads(text), [("The pump login is pw: Hunter2!x", "pump")])
    row = bridge.note_memory_groups()["groups"][0]["rows"][0]
    assert row["status"] == "warn" and "This may contain a password or key." in row["reasons"]


def test_passwords_in_headings_and_file_names_stay_here(workspace):
    root, backend, bridge = workspace
    backend.set_assistant_access("codex", "read-write", ["work"])
    paths = ["work/a8f3k2m9d0s8f7g6h5j4e1b2c3d4f5a6.md", "work/b.md"]
    write(root, paths[0])
    write(root, paths[1], "It runs at noon.\n# Admin password\n## Tr0ub4dor!9\nPrivate.")
    assert bridge.note_memory_queue(paths)["count"] == 2
    assert bridge.note_list()["conversion"]["hidden"] == paths
    text, error = tool(backend, "aikb_next_note", request=request(bridge))
    assert not error and json.loads(text)["note"] == paths[1] and "It runs at noon." in text
    assert "Tr0ub4dor" not in text and "a8f3" not in text


def test_a_comment_in_a_code_block_is_no_heading(workspace):
    root, backend, bridge = workspace
    path = "projects/garden.md"
    write(root, path, "Run this:\n```bash\n# start the pump\npump on\n```\n~~~\n## not one either\n```\n~~~\nAfter it.\n## Pruning\nIn March.\n````\n# open to the end\nMore.\n## Real\nText.")
    bridge.note_memory_queue([path])
    note = read_next(backend, bridge)
    assert [s["name"] for s in note["sections"]] == ["Watering", "Pruning", "open to the end", "Real"]
    assert "# start the pump\npump on" in note["sections"][0]["text"] and "After it." in note["sections"][0]["text"]


def test_a_memory_from_a_section_as_rc7_read_it_keeps_its_source(workspace):
    root, backend, _ = workspace
    from aikb_app import legacy_markdown, memory_sources
    file = write(root, "projects/garden.md", "Run this:\n```bash\n# start\npump on\n```\nAfter it.")
    old = {locator: legacy_markdown._digest(body.encode()) for _, body, _, locator in
           legacy_markdown._section_rows(file, file.read_text(encoding="utf-8"), fences=False)}
    assert len(old) == 3
    reader = memory_sources.Reader(root)
    for section, revision in old.items():
        assert reader.inspect(dict(note="projects/garden.md", section=section, revision=revision))[0] == revision
    file.write_text("# Garden\n## Watering\nOther words.\n", encoding="utf-8")
    assert all(memory_sources.Reader(root).inspect(dict(note="projects/garden.md", section=s, revision=r))[0] != r
               for s, r in old.items() if s != '["Garden",1]')
