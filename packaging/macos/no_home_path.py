"""Stop a release whose app names the builder's home folder.
A folder that only starts with that name counts too: it still names the builder.
usage: no_home_path.py AIKB.app HOME_FOLDER"""
import io
import marshal
import os
import sys
import sysconfig
import zipfile
from pathlib import Path

from PyInstaller.archive.readers import CArchiveReader


def inside(name, data, home):
    """Names of the parts of data that hold the path, also in zip files within zip files."""
    if home in data:
        yield name
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as box:
            for part in box.infolist():  # not by name: a name can be there twice
                yield from inside(f"{name}!{part.filename}", box.read(part), home)


def look(app, home):
    named, modules = [], set()
    for path in sorted(app.rglob("*")):
        where = str(path.relative_to(app))
        if path.is_symlink():
            if home in os.fsencode(os.readlink(path)):
                named.append(where)
        elif path.is_file():
            named += inside(where, path.read_bytes(), home)
    archive = CArchiveReader(str(app / "Contents/MacOS/AIKB"))
    for name, entry in archive.toc.items():
        if entry[4] != "z":
            named += inside(name, archive.extract(name), home)
            continue
        packed = archive.open_embedded_archive(name)
        for module in packed.toc:
            code = packed.extract(module)
            if code is None:
                continue
            modules.add(module)
            named += inside(module, code if isinstance(code, bytes) else marshal.dumps(code), home)
    return named, modules


if __name__ == "__main__":
    home = os.fsencode(sys.argv[2])
    if len(home) < 4:
        sys.exit("No home folder to look for")
    named, modules = look(Path(sys.argv[1]), home)
    if named:
        sys.exit(f"The app names the builder's home folder: {named[:5]}")
    if sysconfig._get_sysconfigdata_name() not in modules or "aikb_app" not in modules:
        sys.exit("The check could not read the app's own modules")
