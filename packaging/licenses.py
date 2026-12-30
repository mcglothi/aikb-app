"""Writes the license texts of everything PyInstaller put into the app. Stops the build if a part has none.

usage: licenses.py BUILD_FOLDER OUT_FILE      (run by each system's build, with the Python that built the app)
"""
import ast
import os
import re
import subprocess
import sys
import sysconfig
from importlib.metadata import distributions
from pathlib import Path

HERE = Path(__file__).resolve().parent
RULE = "=" * 78



def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def is_text(path):
    name = Path(str(path)).name.lower()
    return any(word in name for word in ("licen", "notice", "copying")) and not name.endswith((".py", ".pyc", ".pyi"))


def sources(build):
    """Every file that went into the app, as PyInstaller recorded it."""
    found = set()

    def walk(node):
        if isinstance(node, (list, tuple)):
            if len(node) >= 3 and all(isinstance(x, str) for x in node[:3]) and os.path.isabs(node[1]):
                found.add(node[1])
            for child in node:
                walk(child)

    tocs = [p for p in Path(build).rglob("*.toc") if p.name.startswith(("PYZ", "COLLECT", "BUNDLE", "PKG", "EXE"))]
    if not tocs:
        raise SystemExit(f"no PyInstaller records in {build}")
    for toc in tocs:
        walk(ast.literal_eval(toc.read_text(encoding="utf-8")))
    return found


def debian_package(path):
    for name in (path, os.path.realpath(path), path.replace("/usr/lib/", "/lib/", 1), path.replace("/lib/", "/usr/lib/", 1)):
        done = subprocess.run(["dpkg", "-S", name], capture_output=True, text=True)
        if done.returncode == 0:
            return done.stdout.split(":", 1)[0].split(",")[0]
    return None


def main(build, out):
    owners, dists = {}, {}
    for dist in distributions():
        dists.setdefault(norm(dist.metadata["Name"]), dist)
        for file in dist.files or []:
            owners.setdefault(os.path.realpath(dist.locate_file(file)), dist)
    python = {os.path.realpath(p) for p in (sys.base_prefix, sysconfig.get_path("stdlib"), sysconfig.get_path("platstdlib"))}
    # not on Linux: there the base folder is /usr, which holds other programs' files too
    python = {p for p in python if p != "/usr"}
    ours = {os.path.realpath(HERE.parent), os.path.realpath(build)}

    used, debian, unknown = {}, set(), []
    for source in sorted(sources(build)):
        real = os.path.realpath(source)
        if real in owners:
            used[norm(owners[real].metadata["Name"])] = owners[real]
        elif any(real.startswith(p + os.sep) for p in ours):
            continue
        elif any(real.startswith(p + os.sep) for p in python) and not {"site-packages", "dist-packages"} & set(Path(real).parts):
            continue
        elif Path(real).name == "giomodule.cache":
            continue  # a list the system makes itself
        elif sys.platform.startswith("linux") and (package := debian_package(source)):
            debian.add(package)
        elif sys.platform == "win32" and real.lower().startswith(os.environ["SystemRoot"].lower() + os.sep):
            continue  # part of Windows
        else:
            unknown.append(real)
    if unknown:
        raise SystemExit("nobody owns these files in the app:\n" + "\n".join(unknown[:20]))
    used["pyinstaller"] = dists["pyinstaller"]  # its small starter program is in every app

    def texts(dist):
        return [Path(dist.locate_file(f)) for f in dist.files or [] if is_text(f) and Path(dist.locate_file(f)).is_file()]

    def read(paths):
        return "\n\n".join(p.read_text(encoding="utf-8", errors="replace").strip() for p in paths)

    parts = []
    stdlib = Path(sysconfig.get_path("stdlib"))
    text = next((p for p in (stdlib / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt") if p.is_file()), None)
    if not text:
        raise SystemExit("Python's own license text is missing")
    parts.append((f"Python {sys.version.split()[0]}", read([text])))
    missing = []
    for name, dist in sorted(used.items()):
        found = texts(dist)
        body = read(found)
        if not body and name.startswith("pyobjc-"):
            body = read(texts(dists["pyobjc-framework-cocoa"]))
        elif not body and (HERE / "licenses" / (name + ".txt")).is_file():
            body = read([HERE / "licenses" / (name + ".txt")])
        if not body:
            missing.append(name)
        parts.append((f"{dist.metadata['Name']} {dist.version}", body))
    for package in sorted(debian):
        file = Path("/usr/share/doc") / package / "copyright"
        if not file.is_file():
            missing.append(package)
            continue
        parts.append((f"{package} (from Ubuntu)", read([file])))
    # Ubuntu's texts only name the long licenses, which other systems do not keep in that place
    common = Path("/usr/share/common-licenses")
    named = {n.rstrip(".") for _, body in parts for n in re.findall(r"/usr/share/common-licenses/([A-Za-z0-9.+-]+)", body)}
    for name in sorted(n for n in named if (common / n).is_file()):
        parts.append((f"{name}, named above", read([common / name])))
    if missing:
        raise SystemExit("no license text for: " + ", ".join(missing))

    head = read([HERE / "licenses" / "AIKB.txt"])
    lines = ["AIKB", RULE, head, "", "", "PARTS MADE BY OTHERS", RULE,
             "This app contains the parts below. Each keeps its own license.", ""]
    lines += [f"- {title}" for title, _ in parts]
    for title, body in parts:
        lines += ["", "", RULE, title, RULE, body]
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"license texts: {len(parts)} parts, {', '.join(title for title, _ in parts)}")


if __name__ == "__main__":
    main(*sys.argv[1:])
