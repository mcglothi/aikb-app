"""Who can open the repository behind a Git remote: only people it was shared with, everyone in the company, or anyone.

A private repository that belongs to an organization can still be open to all its members: that is a setting of the
organization, which GitHub does not tell everyone. So AIKB says who owns it, and the person decides.

Anything that cannot be confirmed is "unknown", and AIKB does not upload there. A sign-in is only ever sent to the
host it belongs to, and is never logged.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from http.client import HTTPException
from urllib import error, request
from urllib.parse import quote, urlsplit

HOST = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?", re.I)
WORDS = {
    "internal": "Everyone in your organization can open this repository, so AIKB does not upload to it. Change it to private on "
                "the repository's settings page, then try again.",
    "public": "Anyone can open this repository, so AIKB does not upload to it. Change it to private on the repository's "
              "settings page, then try again.",
    "unknown": "AIKB could not check that this repository is private, so it does not upload to it. For GitHub, sign in with: "
               "gh auth login --hostname {host}. If your company uses single sign-on, that sign-in must also be approved for the company.",
    "sso": "Your GitHub sign-in works, but your company's single sign-on has not approved it yet, so AIKB could not check that this "
           "repository is private. In a terminal, run: gh auth refresh --hostname {host}. Approve your company when GitHub asks, then try again.",
    "organization": "This repository belongs to {owner}, an organization. Even though it is marked private, everyone at {owner} may be able "
                    "to read all of your notes and memories, including their history. For an AIKB of your own, use a private repository under "
                    "your personal account.",
    "shared": "This AIKB is shared with {owner}. Everyone there may be able to read it.",
    "local": "This remote is not a repository on a server, so AIKB cannot check who can open it.",
}


class _SameHost(request.HTTPRedirectHandler):
    """A renamed repository redirects on its own host. The sign-in must not follow one to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        if (old.scheme, old.netloc) != (new.scheme, new.netloc):
            raise error.HTTPError(req.full_url, code, "redirect to another host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _tool(name):
    found = shutil.which(name)
    if found:
        return found
    for folder in ("/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin")):  # an app from Finder has a short PATH
        if os.name != "nt" and os.access(Path(folder, name), os.X_OK):
            return str(Path(folder, name))
    return None


TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")


def _run(*args):
    # gh answers with a token from the environment for whichever host is asked. Only what it stored for the host may be used.
    env = {k: v for k, v in os.environ.items() if k.upper() not in (*TOKENS, "GH_HOST")}
    try:
        from aikb_app import record_sync

        done = record_sync._run_command(args, cwd=None, env=env, timeout=10)
        return done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _real_host(host):
    """The server behind a name from the person's SSH settings, such as github-work."""
    ssh = _tool("ssh")
    if ssh:
        for line in _run(ssh, "-G", host).splitlines():
            if line.lower().startswith("hostname "):
                host = line.split(None, 1)[1].strip().lower()
    return "github.com" if host == "ssh.github.com" else host


def where(url):
    """(host with any web port, path before the repository, owner, name), or None when it is not on a server."""
    url = url.strip()
    if "://" in url:
        parts = urlsplit(url)
        if parts.scheme not in ("https", "ssh") or not parts.hostname:
            return None
        ssh, host, path = parts.scheme == "ssh", parts.hostname, parts.path
        port = f":{parts.port}" if parts.port and not ssh else ""
    else:
        found = re.fullmatch(r"(?:[^@/\\:]+@)?([^:/\\]{2,}):(?!\\)(.+)", url)  # one letter is a Windows drive
        if not found:
            return None
        ssh, host, path, port = True, found[1], found[2], ""
    steps = [p for p in path.strip("/").split("/") if p]
    if not HOST.fullmatch(host) or len(steps) < 2:
        return None
    if ssh:
        host = _real_host(host)
        if not HOST.fullmatch(host):
            return None
    return host.lower() + port, "/".join(steps[:-2]), steps[-2], steps[-1].removesuffix(".git")


def _tokens(host, url, credential):
    """Sign-ins this computer already has for this host, best first."""
    if host == "github.com":
        names = TOKENS[:2]
    elif os.environ.get("GH_HOST", "").lower() == host:  # the person named the host that these belong to
        names = TOKENS[:2] if host.endswith(".ghe.com") else TOKENS[2:]
    else:
        names = ()
    found = [os.environ.get(name) for name in names]
    gh = _tool("gh")
    if gh:
        found.append(_run(gh, "auth", "token", "--hostname", host).strip())
    found.append(credential(url))
    return list(dict.fromkeys(t for t in found if t))


def _get(address, headers):
    ask = request.Request(address, headers={"Accept": "application/json", "User-Agent": "aikb", **headers})
    with request.build_opener(_SameHost).open(ask, timeout=10) as answer:
        return json.loads(answer.read(4_000_000))


def _is_group(address, headers):
    """Forgejo does not say in a repository's details whether a person or an organization owns it."""
    try:
        return isinstance(_get(address, headers), dict)
    except error.HTTPError as refused:
        return refused.code != 404  # when it will not say, ask the person
    except (OSError, ValueError, HTTPException):
        return True


def _ask(address, headers):
    """(who can open it, the organization that owns it or None)"""
    try:
        data = _get(address, headers)
    except error.HTTPError as refused:
        return "sso" if (refused.headers or {}).get("X-GitHub-SSO", "").startswith("required") else "unknown", None
    except (OSError, ValueError, HTTPException):
        return "unknown", None
    if not isinstance(data, dict) or not isinstance(data.get("private"), bool):
        return "unknown", None
    owner = data.get("owner") if isinstance(data.get("owner"), dict) else {}
    group = str(owner.get("login") or "an organization") if owner.get("type") == "Organization" else None
    # GitHub Enterprise calls a repository that the whole company can open private AND internal.
    if data.get("internal") is True or data.get("visibility") == "internal":
        return "internal", group
    if data["private"] and data.get("visibility", "private") == "private":
        return "private", group
    return "unknown" if data["private"] else "public", group


def look(url, credential=lambda url: None):
    """(who can open it, the organization that owns it or None)"""
    place = where(url)
    if place is None:
        return "local", None
    host, before, owner, name = place
    repository = f"repos/{quote(owner, safe='')}/{quote(name, safe='')}"
    base = f"https://{host}/" + (quote(before) + "/" if before else "")
    if host == "github.com" or host.endswith(".ghe.com"):
        ways = [(f"https://api.{host}/{repository}", "Bearer")]
    else:
        ways = [(f"https://{host}/api/v3/{repository}", "Bearer"), (f"{base}api/v1/{repository}", "token")]  # GitHub's own, Forgejo's
    sso = False
    for token in [*_tokens(host, f"{base}{owner}/{name}", credential), None]:
        for address, word in ways:
            answer, group = _ask(address, {"Authorization": f"{word} {token}"} if token else {})
            if answer == "sso":
                sso = True  # another sign-in on this computer may be approved
            elif answer != "unknown":
                if answer == "private" and word == "token" and _is_group(f"{base}api/v1/orgs/{quote(owner, safe='')}",
                                                                         {"Authorization": f"{word} {token}"} if token else {}):
                    group = owner
                return answer, group
    return "sso" if sso else "unknown", None


def visibility(url, credential=lambda url: None):
    return look(url, credential)[0]


def key(url):
    """The repository, however its address is written."""
    place = where(url)
    return "/".join(filter(None, place)).lower() if place else ""


def explain(url, answer):
    place = where(url) if answer in ("unknown", "sso") else None
    return WORDS.get(answer, WORDS["unknown"]).format(host=place[0] if place else "github.com")
