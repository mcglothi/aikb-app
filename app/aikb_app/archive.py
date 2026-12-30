"""Portable backup, inspection, and restore for format 3 AIKB workspaces."""
from __future__ import annotations

from contextlib import suppress
import datetime as dt, errno, hashlib, json, os, shutil, stat, time, unicodedata, uuid, zipfile
from pathlib import Path

from aikb_app import device_grants, filelock, memory_store, note_dates, platform_dirs
from aikb_app.storage import ledger
from aikb_app.storage.records import ID, LIMIT, NAME, Item, file_name, read

ARCHIVE_FORMAT, WORKSPACE_FORMAT_VERSION = "aikb.archive/1", 3
MAX_ENTRIES, CHUNK_SIZE = 200_000, 256 * 1024
LARGEST_MANIFEST, LARGEST_RECORD, ALL_RECORDS = 256 << 20, LIMIT * 2, 1 << 30  # these are held in memory; a record may have CRLF line endings
_SKIP_FILES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_RESERVED = frozenset({"con", "prn", "aux", "nul"} | {f"{p}{i}" for p in ("com", "lpt") for i in range(1, 10)})
_WIN_BAD = frozenset('<>:"|?*\\')
_GIT_BUSY = ("MERGE_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD", "index.lock")


class ArchiveError(ValueError):
    """An archive could not be created, verified, or restored."""

class WorkspaceChangedError(ArchiveError):
    """The workspace changed (save, note edit, or sync) during backup."""

class ArchiveDamage(ArchiveError):
    """Archive contents are missing or altered; pass accept_damage=True to restore intact files."""
    def __init__(self, damaged_notes: list[str], damaged_records: list[str]):
        self.damaged_notes, self.damaged_records = list(damaged_notes), list(damaged_records)
        self.ids = [*self.damaged_notes, *self.damaged_records]
        super().__init__(f"archive is damaged: {len(self.damaged_notes)} note(s), {len(self.damaged_records)} record(s)")


_is_windows = lambda: os.name == "nt"

def _fs_path(path: Path) -> Path:
    if os.name != "nt":
        return path
    s = str(path if path.is_absolute() else path.resolve())
    return Path(s if s.startswith("\\\\?\\") else ("\\\\?\\UNC\\" + s[2:] if s.startswith("\\\\") else ("\\\\?\\" + s if len(s) >= 240 else s)))

fs_path = _fs_path

def _retry_io(fn, *args, timeout: float = 2.0, **kwargs):
    deadline = time.monotonic() + timeout
    while True:
        try:
            return fn(*args, **kwargs)
        except OSError as exc:
            if not ((os.name == "nt" and getattr(exc, "winerror", None) in (5, 32, 33)) or (isinstance(exc, PermissionError) and exc.errno not in (errno.EACCES, errno.EPERM))) or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)

retry_io = _retry_io


def check_empty_target(target: Path, err_cls: type[Exception] = ArchiveError) -> None:
    """Raise `err_cls` unless `target` is missing or an empty non-link directory."""
    fs_target = _fs_path(target)
    if ledger.is_link(fs_target) or (os.path.lexists(fs_target) and (not target.is_dir() or os.listdir(fs_target))):
        raise err_cls("destination is a link or non-empty folder")


def cleanup_partial_stages(target: Path, tag: str) -> str:
    """Remove leftover sibling `.partial` staging directories for `target` and return the prefix."""
    partial_prefix = f".{target.name}.{tag}-"
    with suppress(OSError):
        for e in os.scandir(_fs_path(target.parent)):
            if e.name.startswith(partial_prefix) and e.name.endswith(".partial"):
                filelock.remove_tree(_fs_path(Path(e.path)))
    return partial_prefix


def publish_stage(stage: Path, target: Path, *, step=lambda phase: None, err_cls: type[Exception] = ArchiveError) -> None:
    """Atomically publish sibling `stage` directory to `target` (removing empty `target` first if present)."""
    fs_target = _fs_path(target)
    if os.path.lexists(fs_target):
        if ledger.is_link(fs_target) or not target.is_dir() or os.listdir(fs_target):
            raise err_cls("destination folder is no longer empty")
        _retry_io(os.rmdir, fs_target)
        step("target_removed")
    _retry_io(os.rename, _fs_path(stage), fs_target)
    ledger.sync_dir(_fs_path(target.parent))
    step("published")

def _encode_rel(rel: str) -> str:
    return "/".join("".join(f"%{ord(c):02X}" if (c in "%\\:" or ord(c) < 32) else c for c in p) for p in rel.split("/"))

def _unsafe_path(name: str, *, zip_entry: bool = False) -> str | None:
    if not isinstance(name, str) or not name or "\x00" in name or name.startswith("/") or name.endswith("/"):
        return "invalid or absolute path"
    if zip_entry and ("\\" in name or ":" in name or any(ord(c) < 32 for c in name)):
        return "forbidden character in archive path"
    return "invalid path component" if any(not p or p in (".", "..") for p in name.split("/")) else None

def _info_mode_problem(info: zipfile.ZipInfo) -> str | None:
    if info.flag_bits & 0x1:
        return "encrypted archive entry"
    fmt = stat.S_IFMT(info.external_attr >> 16)
    return "symbolic link in archive" if fmt == stat.S_IFLNK else ("non-regular file in archive" if (fmt and fmt != stat.S_IFREG and not info.is_dir()) else None)

def _read_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo, *, keep: bool = False, out=None) -> tuple[str, int, bytes | None]:
    hasher, chunks, size = hashlib.sha256(), ([] if keep else None), 0
    with zf.open(info, "r") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            if (size := size + len(chunk)) > info.file_size:
                raise ArchiveError(f"zip bomb: entry {info.filename!r} expanded beyond declared size")
            hasher.update(chunk)
            if chunks is not None:
                chunks.append(chunk)
            if out is not None:
                out.write(chunk)
    return hasher.hexdigest(), size, (b"".join(chunks) if chunks is not None else None)

def _plan_restore_paths(rels: list[str], stage: Path) -> tuple[dict[str, str], list[dict[str, str]]]:
    windows = _is_windows()
    def probe(a: str, b: str) -> bool:
        p = _fs_path(stage / a)
        try:
            p.write_bytes(b"")
            return os.path.lexists(_fs_path(stage / b))
        except OSError:
            return False
        finally:
            p.unlink(missing_ok=True)
    case_ci, ufold = (True, False) if windows else (probe(".aikb-a", ".aikb-A"), probe(".aikb-caf\u00e9", ".aikb-cafe\u0301"))
    key = lambda r: (unicodedata.normalize("NFC", r) if ufold else r).casefold() if case_ci else (unicodedata.normalize("NFC", r) if ufold else r)
    clean = lambda part: part if not windows else (lambda c: f"_{c}" if c.split(".", 1)[0].rstrip(" ").lower() in _RESERVED else c)("".join("_" if (ch in _WIN_BAD or ord(ch) < 32) else ch for ch in part).rstrip(" .") or "_")
    sanitized = {r: "/".join(clean(p) for p in r.split("/")) for r in rels}
    dir_keys = {key("/".join(ps[:i])) for c in sanitized.values() for ps in [c.split("/")] for i in range(1, len(ps))}
    used, mapping, renamed = set(), {}, []
    for orig in sorted(rels):
        cand = sanitized[orig]
        if key(cand) in used or key(cand) in dir_keys:
            parent, _, name = cand.rpartition("/")
            stem, ext = (name, "") if (name.startswith(".") and "." not in name[1:]) else os.path.splitext(name)
            n = 2
            while key(alt := f"{parent}/{stem} ({n}){ext}" if parent else f"{stem} ({n}){ext}") in used or key(alt) in dir_keys:
                n += 1
            cand = alt
        used.add(key(cand))
        mapping[orig] = cand
        if cand != orig:
            renamed.append({"old": orig, "new": cand})
    return mapping, renamed

def _scan_workspace(ws: Path) -> tuple[dict[str, Path], list[dict[str, str]], bool]:
    files, left_out, complete = {}, [], True
    def walk(folder: Path, prefix: str) -> None:
        nonlocal complete
        try:
            entries = sorted(os.scandir(_fs_path(folder)), key=lambda e: e.name)
        except OSError:
            left_out.append({"path": prefix or ".", "reason": "unreadable"})
            complete = False
            return
        for e in entries:
            name, path = e.name, folder / e.name
            rel, fs = (f"{prefix}/{name}" if prefix else name), _fs_path(path)
            if ledger.is_link(fs):
                left_out.append({"path": rel, "reason": "link"}); continue
            try:
                st = e.stat(follow_symlinks=False)
            except FileNotFoundError:
                raise WorkspaceChangedError(f"file disappeared during scan: {rel}") from None
            except OSError:
                left_out.append({"path": rel, "reason": "unreadable"}); complete = False; continue
            if not prefix and name in (".git", "_records"): continue
            if not prefix and name == ".aikb":
                for own in (".aikb/workspace.json", note_dates.FILE):
                    m = folder / own
                    with suppress(OSError):
                        if not ledger.is_link(_fs_path(m)) and stat.S_ISREG(os.lstat(_fs_path(m)).st_mode):
                            files[own] = m
            elif not prefix and device_grants.is_private(name): left_out.append({"path": rel, "reason": "own_name"})
            elif stat.S_ISDIR(st.st_mode): walk(path, rel)
            elif not stat.S_ISREG(st.st_mode): left_out.append({"path": rel, "reason": "not_regular"})
            elif name.lower() not in _SKIP_FILES: files[rel] = path
    walk(ws, "")
    return files, left_out, complete

def _stat_sig(path: Path) -> tuple[int, int, int]:
    st = os.lstat(_fs_path(path))
    if ledger.is_link(_fs_path(path)) or not stat.S_ISREG(st.st_mode):
        raise WorkspaceChangedError(f"file type changed during backup: {path.name}")
    return (st.st_ino, st.st_size, st.st_mtime_ns)

def _ws_state(ws: Path, store) -> tuple[str, bool, dict[str, tuple[int, int, int]]]:
    git_dir = ws / ".git"
    busy = git_dir.is_dir() and not ledger.is_link(_fs_path(git_dir)) and any((git_dir / m).exists() for m in _GIT_BUSY)
    try:
        git_sig = store.tips.signature()
    except Exception as exc:
        raise WorkspaceChangedError(f"Git state unreadable during backup: {exc}") from exc
    snap = {
        (f"{sub}/{e.name}" if sub else e.name): (st.st_ino, st.st_size, st.st_mtime_ns)
        for sub in ("", ledger.HELD)
        for folder in [(ws / "_records" / sub) if sub else (ws / "_records")]
        if folder.is_dir() and not ledger.is_link(_fs_path(folder))
        for e in os.scandir(_fs_path(folder)) if e.is_file(follow_symlinks=False)
        for st in [e.stat(follow_symlinks=False)]
    }
    return git_sig, busy, snap


def create(workspace: str | Path, destination_file: str | Path, *, step=lambda phase: None) -> dict:
    """Create a verified portable archive of a format 3 workspace."""
    ws, dest = Path(workspace).expanduser().resolve(), Path(destination_file).expanduser().resolve()
    if os.path.lexists(_fs_path(dest)):
        raise FileExistsError(f"destination already exists: {dest}")
    if dest == ws or ws in dest.parents or not memory_store.is_format3(ws):
        raise ArchiveError("format 3 workspace required and destination must be outside workspace")
    store = memory_store._store(ws)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(_fs_path(dest.parent)).free < 4096:
        raise OSError(errno.ENOSPC, "No space left on device")
    tmp_archive = dest.parent / f".{dest.name}.{uuid.uuid4().hex}.tmp"
    try:
        with memory_store._app_lock(store.local, wait=True):
            platform_dirs.require_save(ws)
            memory_store._finish(store)
            step("before_backup")
            git_before, git_busy, rec_before = _ws_state(ws, store)
            if git_busy:
                raise WorkspaceChangedError("a Git sync or operation is in progress; finish it before backing up")
            files, left_out, complete = _scan_workspace(ws)
            if ".aikb/workspace.json" not in files:
                raise ArchiveError("workspace is missing .aikb/workspace.json")
            sigs_before = {rel: _stat_sig(path) for rel, path in files.items()}
            records_manifest, record_files = store.export()  # straight into the archive: Windows is slow with many new files
            step("records_backed_up")
            created_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            ws_meta_raw = _retry_io(lambda: _fs_path(files[".aikb/workspace.json"]).read_bytes())
            file_entries, backed_rels = {}, [".aikb/workspace.json"]
            with open(_fs_path(tmp_archive), "wb") as raw_fh:
                with zipfile.ZipFile(raw_fh, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
                    rec_man_bytes = record_files.pop("manifest.json")
                    zf.writestr("records/manifest.json", rec_man_bytes)
                    for name, raw in sorted(record_files.items()):
                        zf.writestr(f"records/{name}", raw)
                    zf.writestr("files/.aikb/workspace.json", ws_meta_raw)
                    for rel, path in sorted(files.items()):
                        if rel == ".aikb/workspace.json":
                            continue
                        try:
                            src = _retry_io(open, _fs_path(path), "rb")
                        except FileNotFoundError:
                            raise WorkspaceChangedError(f"file disappeared during backup: {rel}") from None
                        except OSError:
                            left_out.append({"path": rel, "reason": "unreadable"})
                            complete = False
                            continue
                        with src:
                            zi = zipfile.ZipInfo(f"files/{_encode_rel(rel)}")
                            zi.compress_type = zipfile.ZIP_DEFLATED
                            hasher, size = hashlib.sha256(), 0
                            with zf.open(zi, "w", force_zip64=(sigs_before[rel][1] >= 1 << 30)) as dst:
                                while chunk := src.read(CHUNK_SIZE):
                                    hasher.update(chunk); size += len(chunk); dst.write(chunk)
                        backed_rels.append(rel)
                        file_entries[rel] = {"sha256": hasher.hexdigest(), "size": size}
                    manifest = {"format": ARCHIVE_FORMAT, "format_version": WORKSPACE_FORMAT_VERSION, "created_at": created_at,
                                "workspace_id": records_manifest["workspace"], "workspace_marker_sha256": hashlib.sha256(ws_meta_raw).hexdigest(),
                                "notes": file_entries, "records_manifest": "records/manifest.json",
                                "records_manifest_sha256": hashlib.sha256(rec_man_bytes).hexdigest(),
                                "records_count": len(records_manifest["records"]), "left_out": left_out, "complete": complete}
                    zf.writestr("archive-manifest.json", (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode("utf-8"))
                raw_fh.flush(); os.fsync(raw_fh.fileno())
            step("archive_written")
            git_after, git_busy_after, rec_after = _ws_state(ws, store)
            files_after, _, _ = _scan_workspace(ws)
            if (git_busy_after or git_after != git_before or rec_after != rec_before
                    or set(files_after) != set(files) or any(_stat_sig(files_after[r]) != sigs_before[r] for r in backed_rels)):
                raise WorkspaceChangedError("workspace changed during backup; retry")
            step("stability_checked")
        if not (report := inspect(tmp_archive))["ok"]:
            raise ArchiveError(f"archive verification failed: {report['problems'][0]['message']}")
        step("verified"); step("before_rename")
        fs_src, fs_dst = _fs_path(tmp_archive), _fs_path(dest)
        if os.path.lexists(fs_dst):
            raise FileExistsError(f"destination already exists: {dest}")
        try:
            _retry_io(os.link, fs_src, fs_dst)
            with suppress(OSError): _retry_io(os.unlink, fs_src)
        except OSError as exc:
            if isinstance(exc, FileExistsError) or os.path.lexists(fs_dst):
                raise FileExistsError(f"destination already exists: {dest}") from None
            memory_store._replace(fs_src, fs_dst)
        ledger.sync_dir(_fs_path(dest.parent)); step("finished")
        return {"archive_path": str(dest), "workspace_id": records_manifest["workspace"], "created_at": created_at,
                "notes_count": len(file_entries), "records_count": len(records_manifest["records"]), "left_out": left_out, "complete": complete}
    finally:
        with suppress(OSError):
            if os.path.lexists(_fs_path(tmp_archive)): _retry_io(os.unlink, _fs_path(tmp_archive))


def _verify_archive(archive_path: Path, *, max_bytes: int | None = None) -> dict:
    problems, fatal, damaged_notes, damaged_records = [], [], [], []
    res = {"ok": False, "workspace_id": None, "created_at": None, "complete": True, "notes_count": 0, "records_count": 0,
           "left_out": [], "problems": problems, "damaged_notes": damaged_notes, "damaged_records": damaged_records,
           "_fatal": fatal, "_manifest": None, "_records_manifest": None, "_infos": {}}
    def fail(code: str, msg: str, path: str | None = None, *, is_fatal: bool = True) -> None:
        item = {"code": code, "message": msg} | ({"path": path} if path is not None else {})
        problems.append(item)
        if is_fatal:
            fatal.append(item)
    if not os.path.lexists(_fs_path(archive_path)):
        raise FileNotFoundError(f"archive not found: {archive_path}")
    try:
        zf = zipfile.ZipFile(_fs_path(archive_path), "r")
    except (zipfile.BadZipFile, OSError) as exc:
        fail("not_a_zip", f"archive is not a valid zip file: {exc}")
        return res
    with zf:
        if len(infos_list := zf.infolist()) > MAX_ENTRIES:
            fail("zip_bomb", f"too many archive entries ({len(infos_list)} > {MAX_ENTRIES})")
            return res
        infos, dir_prefixes = {}, set()
        for info in infos_list:
            name = info.filename
            if prob := _unsafe_path(name.rstrip("/") if info.is_dir() else name, zip_entry=True):
                fail("unsafe_path", f"unsafe path ({prob}): {name}", name)
            elif mode_prob := _info_mode_problem(info):
                fail("unsafe_link", f"{mode_prob}: {name}", name)
            elif not info.is_dir():
                if name in infos:
                    fail("duplicate_entry", f"duplicate archive entry: {name}", name)
                else:
                    infos[name] = info
                    dir_prefixes.update("/".join(name.split("/")[:i]) for i in range(1, name.count("/") + 1))
        for name in infos:
            if name in dir_prefixes:
                fail("path_collision", f"file path collides with directory: {name}", name)
            if name.startswith("files/") and (r := name[6:]) and device_grants.is_private(r) and r not in (".aikb/workspace.json", note_dates.FILE):
                fail("forbidden_file", f"forbidden path in files/: {name[6:]}", name[6:])
        if fatal:
            return res
        if max_bytes is not None and sum(i.file_size for i in infos.values()) > max_bytes:
            raise OSError(errno.ENOSPC, "Not enough free disk space to restore archive")
        if sum(i.file_size for name, i in infos.items() if name.startswith("records/")) > ALL_RECORDS:
            fail("zip_bomb", "the memories are too large together")
            return res
        res["_infos"] = infos
        def read_checked(entry: str, *, keep: bool, code: str, path: str | None = None, is_fatal: bool = True):
            if entry not in infos:
                fail(code, f"missing {entry}", path or entry, is_fatal=is_fatal); return None
            if keep and infos[entry].file_size > (LARGEST_MANIFEST if entry.endswith("/manifest.json") or entry == "archive-manifest.json" else LARGEST_RECORD):
                fail("zip_bomb", f"{entry} is too large", entry, is_fatal=True); return "bomb"  # it would be held in memory
            try:
                sha, _, raw = _read_entry(zf, infos[entry], keep=keep); return sha, raw
            except ArchiveError as exc:
                fail("zip_bomb", str(exc), entry, is_fatal=True); return "bomb"
            except (OSError, zipfile.BadZipFile) as exc:
                fail(code, f"corrupt {entry}: {exc}", path or entry, is_fatal=is_fatal); return None
        if not isinstance(man_pair := read_checked("archive-manifest.json", keep=True, code="missing_manifest"), tuple) or not isinstance(rec_pair := read_checked("records/manifest.json", keep=True, code="missing_manifest"), tuple):
            return res
        try:
            manifest, rec_manifest = json.loads(man_pair[1].decode("utf-8")), json.loads(rec_pair[1].decode("utf-8"))
            ws_id, rows = manifest["workspace_id"], rec_manifest["records"]
            if manifest.get("format") != ARCHIVE_FORMAT or manifest.get("format_version") != WORKSPACE_FORMAT_VERSION:
                fail("unsupported_version", "unsupported archive or workspace version", "archive-manifest.json"); return res
            if (not isinstance(ws_id, str) or not ID.fullmatch(ws_id) or not isinstance(manifest.get("notes"), dict)
                    or rec_pair[0] != manifest.get("records_manifest_sha256")
                    or rec_manifest["version"] != ledger.VERSION or rec_manifest["workspace"] != ws_id or not isinstance(rows, list)):
                raise ValueError("manifest mismatch")
        except (UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError) as exc:
            fail("invalid_manifest", f"manifest is invalid: {exc}", "archive-manifest.json"); return res
        res.update(workspace_id=ws_id, created_at=manifest.get("created_at"), notes_count=len(manifest["notes"]),
                   records_count=len(rows), left_out=list(manifest.get("left_out", [])),
                   complete=bool(manifest.get("complete", True)), _manifest=manifest, _records_manifest=rec_manifest)
        expected = {"archive-manifest.json", "records/manifest.json", "records/_records/workspace.json", "files/.aikb/workspace.json"}
        if isinstance(rec_ws := read_checked("records/_records/workspace.json", keep=True, code="missing_workspace_marker"), tuple) and ledger.workspace_in(rec_ws[1]) != ws_id:
            fail("invalid_workspace_marker", "records/_records/workspace.json workspace mismatch", "records/_records/workspace.json")
        if isinstance(app_ws := read_checked("files/.aikb/workspace.json", keep=True, code="missing_workspace_marker"), tuple):
            try:
                if app_ws[0] != manifest.get("workspace_marker_sha256") or json.loads(app_ws[1].decode("utf-8")).get("format_version") != WORKSPACE_FORMAT_VERSION:
                    fail("invalid_workspace_marker", ".aikb/workspace.json invalid or hash mismatch", ".aikb/workspace.json")
            except (UnicodeDecodeError, ValueError, AttributeError, RecursionError):
                fail("invalid_workspace_marker", ".aikb/workspace.json is not valid JSON", ".aikb/workspace.json")
        for rel, meta in sorted(manifest["notes"].items()):
            if prob := _unsafe_path(rel):
                fail("unsafe_path", f"unsafe note path ({prob}): {rel}", rel)
            elif rel != note_dates.FILE and device_grants.is_private(rel):
                fail("forbidden_file", f"forbidden path in notes: {rel}", rel)
            elif not isinstance(meta, dict) or not isinstance(meta.get("sha256"), str):
                fail("invalid_manifest", f"missing hash for {rel}", rel)
            else:
                expected.add(entry := f"files/{_encode_rel(rel)}")
                if (got := read_checked(entry, keep=False, code="damaged_note", path=rel, is_fatal=False)) == "bomb": return res
                if got is None or got[0] != meta["sha256"]:
                    damaged_notes.append(rel)
                    if got is not None: fail("damaged_note", f"hash mismatch for note: {rel}", rel, is_fatal=False)
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("path", ""), str) or not isinstance(row.get("sha256", ""), str)
                    or not NAME.fullmatch(file_name(row.get("id", ""), row.get("tags", []))) or row.get("state") not in ("active", "held", "damaged")):
                fail("invalid_manifest", "invalid row in records/manifest.json", "records/manifest.json")
            elif (rel_rec := row.get("path")) is not None:
                folder, _, base = rel_rec.rpartition("/")
                if folder not in ("", ledger.HELD) or not NAME.fullmatch(base) or rel_rec == "/" + base:
                    fail("invalid_manifest", f"unsafe record path: {rel_rec}", rel_rec); continue
                expected.add(entry := f"records/_records/{rel_rec}")
                if (got := read_checked(entry, keep=True, code="damaged_record", path=entry, is_fatal=False)) == "bomb": return res
                if got is None or got[0] != row.get("sha256") or not isinstance(item := read(base, got[1], ws_id), Item) or item.ref != row["id"]:
                    damaged_records.append(row["id"])
                    if got is not None: fail("damaged_record", f"record damaged or altered: {row['id']}", entry, is_fatal=False)
        for extra in sorted(infos.keys() - expected):
            fail("extra_entry", f"unlisted entry in archive: {extra}", extra)
        res["ok"] = not problems
        return res


def inspect(file: str | Path) -> dict:
    """Inspect an archive without extracting to the workspace."""
    return {k: v for k, v in _verify_archive(Path(file).expanduser().resolve()).items() if not k.startswith("_")}


def restore(file: str | Path, empty_folder: str | Path, accept_damage: bool = False, *, step=lambda phase: None) -> dict:
    """Restore an archive into an empty or missing folder."""
    archive_path, target = Path(file).expanduser().resolve(), Path(empty_folder).expanduser().resolve()
    check_empty_target(target)
    step("before_verify")
    target.parent.mkdir(parents=True, exist_ok=True)
    report = _verify_archive(archive_path, max_bytes=shutil.disk_usage(_fs_path(target.parent)).free)
    if report["_fatal"]:
        raise ArchiveError(f"{report['_fatal'][0]['code']}: {report['_fatal'][0]['message']}")
    damaged_notes, damaged_records = report["damaged_notes"], report["damaged_records"]
    if (damaged_notes or damaged_records) and not accept_damage:
        raise ArchiveDamage(damaged_notes, damaged_records)
    step("verified")
    partial_prefix = cleanup_partial_stages(target, "aikb-restore")
    run_id = uuid.uuid4().hex
    stage = target.parent / f"{partial_prefix}{run_id}.partial"
    manifest, rec_manifest, infos = report["_manifest"], report["_records_manifest"], report["_infos"]
    damaged_note_set, damaged_record_set = set(damaged_notes), set(damaged_records)
    try:
        _fs_path(stage).mkdir(); step("stage_created")
        intact_notes = [rel for rel in sorted(manifest["notes"]) if rel not in damaged_note_set]
        path_map, renamed = _plan_restore_paths(intact_notes, stage)
        with zipfile.ZipFile(_fs_path(archive_path), "r") as zf:
            marker_dst = _fs_path(stage / ".aikb" / "workspace.json")
            marker_dst.parent.mkdir(parents=True, exist_ok=True)
            small_batch, streamed_dirs = {marker_dst: _read_entry(zf, infos["files/.aikb/workspace.json"], keep=True)[2]}, set()
            for rel in intact_notes:
                info, dst = infos[f"files/{_encode_rel(rel)}"], _fs_path(stage / path_map[rel])
                dst.parent.mkdir(parents=True, exist_ok=True)
                if info.file_size <= CHUNK_SIZE:
                    small_batch[dst] = _read_entry(zf, info, keep=True)[2]
                    if len(small_batch) >= 128:
                        ledger.write_files(small_batch); small_batch.clear()
                else:
                    with open(dst, "wb") as out:
                        _read_entry(zf, info, out=out); out.flush(); os.fsync(out.fileno())
                    streamed_dirs.add(dst.parent)
            if small_batch: ledger.write_files(small_batch)
            for folder in streamed_dirs: ledger.sync_dir(folder)
            if renamed and note_dates.FILE in intact_notes:
                note_dates.place(_fs_path(stage), note_dates.renamed(note_dates.on_disk(_fs_path(stage)) or b"", {unicodedata.normalize("NFC", old): new for old, new in path_map.items()}))
            if set(os.listdir(_fs_path(stage / ".aikb"))) - {"workspace.json", note_dates.FILE.rpartition("/")[2]} or any(os.path.lexists(_fs_path(stage / own)) for own in (".git", ledger.DIR)):
                raise ArchiveError("a note has the name of one of AIKB's own files")  # what is on the disk counts, whatever its name was
            step("notes_extracted")
            wanted = ["manifest.json", "_records/workspace.json", *(f"_records/{row['path']}" for row in rec_manifest["records"]
                                                                    if row.get("path") is not None and row["id"] not in damaged_record_set)]
            record_files = {name: _read_entry(zf, infos[f"records/{name}"], keep=True)[2] for name in wanted}
        extra_records = ledger.restore(record_files, _fs_path(stage), accept_damage=accept_damage)
        step("records_restored"); step("before_publish")
        publish_stage(stage, target, step=step)
        return {"destination": str(target), "workspace_id": report["workspace_id"], "created_at": report["created_at"],
                "notes_restored": len(intact_notes), "records_restored": report["records_count"],
                "skipped_notes": list(damaged_notes), "damaged_records": list(damaged_records),
                "extra_records": extra_records, "renamed": renamed, "complete": report["complete"], "left_out": list(report["left_out"])}
    finally:
        if os.path.lexists(_fs_path(stage)): filelock.remove_tree(_fs_path(stage))
