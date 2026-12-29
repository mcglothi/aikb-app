"""Connect an AIKB to a private repository, on the first day or later, without a terminal.

Only sign-ins that this computer already keeps for GitHub are used. None is shown, logged or stored by AIKB.
A repository is looked into before it is used, and a refusal leaves the folder as it was.
"""
from contextlib import suppress
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import threading
import time
from http.client import HTTPException
from urllib import error, request

from aikb_app import filelock, github_signin, memory_store, new_workspace, record_sync, remote_privacy, sync_frontend
from aikb_app.backup_window import _backup_action
from aikb_app.record_sync import MARKER, STORE_MARKER, Stop
from aikb_app.storage import ledger

API = "https://api.github.com"
USERNAME, HELPER = "credential.https://github.com.username", "credential.https://github.com.helper"
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,60}")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")
WORDS = {
    "sign_in": "AIKB found no GitHub sign-in on this computer.",
    "bad_name": "Use letters, numbers, dashes, dots and underscores for the name.",
    "name_taken": "You already have a repository with that name. Choose another name, or connect to the one you have.",
    "not_allowed": "GitHub did not let AIKB create a repository with your sign-in. Your company may only allow it on the GitHub website. "
                   "Create an empty private repository there, then connect to it here.",
    "offline": "AIKB could not reach GitHub. Check your connection, then try again.",
    "not_an_address": "Enter the address of a repository, such as https://github.com/you/aikb.",
    "has_remote": "This AIKB is already connected to a repository.",
    "no_git": "AIKB needs Git to connect to a repository.",
    "nested": "This AIKB is inside another Git repository, so it cannot have a repository of its own. Move its folder somewhere else first.",
    "other_account": "Git on this computer signs in to GitHub with a different account than {login}. Click Sign in to GitHub and choose {login}.",
    "other_aikb": "That repository holds a different AIKB, so this one was not connected to it.",
    "old_aikb": "That repository holds an AIKB 1.x. Open that one in AIKB and upgrade it first.",
    "other_files": "That repository already holds something else. Choose an empty one for your AIKB.",
    "unreachable": "AIKB could not open that repository. Check the address and your sign-in, then try again.",
    "connected": "Connected.",
}


def _answer(status, **more):
    return dict(more, status=status, message=more.get("message") or WORDS[status])


def _ask(path, token, data=None):
    """(HTTP status, answer). Status 0 means GitHub was not reached."""
    ask = request.Request(API + path, None if data is None else json.dumps(data).encode(), {
        "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "aikb", "Authorization": f"Bearer {token}"})
    try:
        with request.build_opener(remote_privacy._SameHost).open(ask, timeout=20) as answer:
            return answer.status, json.loads(answer.read(4_000_000))
    except error.HTTPError as refused:
        try:
            return refused.code, json.loads(refused.read(1_000_000))
        except (OSError, ValueError, AttributeError, HTTPException):
            return refused.code, {}
    except (OSError, ValueError, HTTPException):
        return 0, {}


def _login(token):
    """Whose sign-in this is, None when GitHub refuses it, or "" when GitHub was not reached."""
    code, person = _ask("/user", token)
    if code == 200 and isinstance(person, dict) and person.get("login"):
        return str(person["login"])
    return "" if not code or code >= 500 else None


def _known_to_manager():
    """Account names that Git Credential Manager keeps for github.com."""
    tool = github_signin.manager()
    if not tool:
        return []
    try:
        done = subprocess.run([*tool, "github", "list"], capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    return [name for name in done.stdout.split() if LOGIN.fullmatch(name)] if done.returncode == 0 else []


def _accounts(root):
    """({login: token}, whether GitHub could not be reached)"""
    found, offline = {}, False
    tokens = remote_privacy._tokens("github.com", "https://github.com", lambda url: sync_frontend._credential(root, url))
    names = _known_to_manager()
    if len(names) > 1:  # Git asks which one, so ask for each by name
        tokens += [t for t in (sync_frontend._credential(root, "https://github.com", name) for name in names) if t]
    for token in dict.fromkeys(tokens):
        login = _login(token)
        if login:
            found.setdefault(login, token)
        offline = offline or login == ""
    return found, offline


def _to_front():
    """Apple's window opens behind AIKB, where nobody sees it."""
    name = "Install Command Line Developer Tools"
    for _ in range(40):
        time.sleep(0.25)
        with suppress(OSError, subprocess.SubprocessError):
            if subprocess.run(["/usr/bin/pgrep", "-f", name + "$"], capture_output=True, timeout=5).returncode == 0:
                time.sleep(0.5)  # until it has a window
                subprocess.run(["/usr/bin/open", "-b", "com.apple.dt.CommandLineTools.installondemand"], capture_output=True, timeout=10)
                return


def install_git():
    """On a Mac, open Apple's own installer."""
    if sys.platform != "darwin":
        return _answer("no_git")
    subprocess.Popen(["/usr/bin/xcode-select", "--install"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    threading.Thread(target=_to_front, daemon=True).start()
    return dict(status="ok", message="Apple's window offers its “command line developer tools”. Git is one of them. Choose Install. It often takes 10 minutes or more. Leave AIKB open: it goes on by itself when Git is there.")


def git_ready():
    """Whether Git can be used now. Asking never opens Apple's installer, so a page may ask again and again."""
    git = filelock.git_executable()
    try:
        return bool(git) and subprocess.run([git, "--version"], capture_output=True, stdin=subprocess.DEVNULL, timeout=20,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def account(root):
    found, offline = _accounts(root)
    return dict(status="ok", logins=list(found)) if found else _answer("offline" if offline else "sign_in")


def _use_account(root, repo, login):
    """Make Git upload as the account that the person chose, for this folder only. False when it cannot."""
    repo.out("config", "--local", USERNAME, login)
    token = sync_frontend._credential(root, "https://github.com", login)
    if token and _login(token) == login:
        return True
    gh = remote_privacy._tool("gh")  # signed in there, but Git was never told
    if gh and _login(remote_privacy._run(gh, "auth", "token", "--hostname", "github.com", "--user", login).strip() or "none") == login:
        repo.out("config", "--local", "--add", HELPER, "")
        repo.out("config", "--local", "--add", HELPER, f"!{shlex.quote(Path(gh).as_posix())} auth git-credential")
        token = sync_frontend._credential(root, "https://github.com", login)
        if token and _login(token) == login:
            return True
    _forget_account(repo)
    return False


def _forget_account(repo):
    for name in (USERNAME, HELPER):
        repo.run("config", "--local", "--unset-all", name)


def create(root, name, login):
    """Create an empty private repository under the person's own account, the one they were shown, and connect to it."""
    if not isinstance(name, str) or not NAME.fullmatch(name) or name.endswith(".git"):
        return _answer("bad_name")
    problem = _unconnected(root)
    if problem:
        return problem
    found, offline = _accounts(root)
    if login not in found:
        return _answer("offline" if offline else "sign_in")
    repo = record_sync._Repo(Path(root))
    if not _use_account(root, repo, login):  # before anything is created on GitHub
        return _answer("other_account", message=WORDS["other_account"].format(login=login))
    code, made = _ask("/user/repos", found[login], {"name": name, "private": True, "auto_init": False, "description": "My AIKB"})
    if code != 201:
        _forget_account(repo)
        taken = code == 422 and "already exists" in json.dumps(made)
        return _answer("offline" if not code or code >= 500 else "name_taken" if taken else "not_allowed")
    done = connect(root, f"https://github.com/{login}/{made.get('name') or name}.git", login)
    if not done.get("connected"):
        done["message"] += f" Your new repository {login}/{name} is on GitHub, and it is empty."
    return done


def _unconnected(root):
    if not filelock.git_executable():
        return _answer("no_git")
    if not (Path(root) / ".git").exists():  # Git came to this computer after the AIKB did
        try:
            new_workspace.start_git(Path(root))
        except OSError:
            return _answer("nested")
        except Stop as stop:
            return dict(status=stop.status, message=record_sync.WORDS.get(stop.status, WORDS["unreachable"]))
    repo = record_sync._Repo(Path(root))
    if repo.text("remote"):
        return _answer("has_remote")
    return None if repo.branch() else dict(status="no_branch", message=record_sync.WORDS["no_branch"])


def _inside(repo, store, branch):
    """What the remote branch holds: None when this AIKB may use it, else why not."""
    theirs = record_sync._fetch(repo, "origin", branch)
    if not theirs:
        others = repo.run("ls-remote", "--heads", "origin", timeout=120)
        return "unreachable" if others.returncode else "other_files" if others.stdout.strip() else None
    marker = repo.file(theirs, MARKER)
    if record_sync._format(marker or b"") == 3:
        same = ledger.workspace_in(repo.file(theirs, STORE_MARKER) or b"") == store.index.workspace
        return None if same else "other_aikb"
    return "old_aikb" if marker or repo.file(theirs, "_index.md") or repo.file(theirs, "_state.yaml") else "other_files"


def connect(root, url, login=None, shared_with=None):
    """Use this repository, if it is private and empty, or already holds this same AIKB. Then upload.

    An organization's repository is only used when the person has said so: `shared_with` is the name they were shown."""
    root = Path(root).resolve()
    url = url.strip() if isinstance(url, str) else ""
    if remote_privacy.where(url) is None or sync_frontend._embedded_credentials(url):
        return _answer("not_an_address")
    problem = _unconnected(root)
    if problem:
        return problem
    record_sync._recall(root)
    store, repo = memory_store._store(root), record_sync._Repo(root)
    news = repo.dir / "FETCH_HEAD"
    kept, agreed, had_news = False, None, news.exists()
    try:
        if login and url.lower().startswith("https://github.com/") and not _use_account(root, repo, login):
            return _answer("other_account", message=WORDS["other_account"].format(login=login))
        repo.out("remote", "add", "origin", url)
        safe = sync_frontend.check_safety(root)
        group = safe.get("organization")
        if group and group == shared_with and sync_frontend.agree_to_share(root, group).get("status") == "ok":
            agreed, group, safe = safe["urls"][0], None, sync_frontend.check_safety(root)
        if group:
            return dict(status="organization", organization=group, message=safe["message"])
        if not safe.get("allowed"):
            return dict(status="not_private", message=safe.get("message") or remote_privacy.WORDS["unknown"].format(host="its server"))
        try:
            why = _inside(repo, store, repo.branch().removeprefix("refs/heads/"))
        except Stop:
            why = "unreachable"
        if why:
            return _answer(why)
        kept = True
    except Stop as stop:
        return dict(status=stop.status, message=record_sync.WORDS.get(stop.status, WORDS["unreachable"]))
    finally:
        if not kept:
            if agreed:
                sync_frontend.forget_share(agreed)  # the yes was for using it, and it is not used
            repo.run("remote", "remove", "origin")
            _forget_account(repo)
            if not had_news:
                news.unlink(missing_ok=True)  # recall reads it, and this repository is not ours
    done = sync_frontend.sync(root, push=True)
    return dict(done, connected=True, url=url)


class GithubOwner:
    """The window's actions. Assistants have no way to call these."""

    @_backup_action
    def github_account(self):
        return account(self.workspace_dir)

    @_backup_action
    def github_create(self, name, login):
        return create(self.workspace_dir, name, login)

    @_backup_action
    def remote_connect(self, url, login=None, shared_with=None):
        return connect(self.workspace_dir, url, login, shared_with)

    @_backup_action
    def github_signin(self, step):
        """`start`, `look` or `cancel`. Nothing here waits, and no lock is held while the person is in their browser."""
        signin = self.__dict__.setdefault("_github_signin", github_signin.SignIn())
        return {"start": signin.start, "look": signin.look, "cancel": signin.cancel}[step]()

    @_backup_action
    def install_git(self):
        return install_git()

    def git_ready(self):
        return git_ready()

    @_backup_action
    def repository_check(self):
        """A plain answer about who can read the connected repository. Nothing is uploaded."""
        safe = sync_frontend.check_safety(self.workspace_dir)
        return dict(status="ok" if safe.get("allowed") else "careful",
                    message=safe.get("warning") or safe.get("message") or ("Only you, and people you invite, can open this repository." if safe.get("allowed")
                                                                           else remote_privacy.WORDS["unknown"].format(host="its server")))
