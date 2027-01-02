"""A folder as one zip file, made while it is being downloaded, so it needs no room on the drive."""
import os
import stat
import time
import zipfile

PIECE = 1 << 20


class _Out:
    """Where the zip is written. It can't go back, so zipfile writes it straight through."""
    def __init__(self):
        self.parts, self.size = [], 0

    def write(self, data):
        self.parts.append(bytes(data))
        self.size += len(data)
        return len(data)

    def flush(self):
        pass

    def take(self):
        out, self.parts, self.size = b"".join(self.parts), [], 0
        return out


def _walk(folder, onerror):
    if hasattr(os, "fwalk"):
        yield from os.fwalk(folder, onerror=onerror, follow_symlinks=False)
    else:       # practice mode on Windows
        for root, dirs, files in os.walk(folder, onerror=onerror):
            yield root, dirs, files, None


def _entry(name, changed, folder=False):
    when = time.localtime(changed)[:6]
    when = (1980, 1, 1, 0, 0, 0) if when[0] < 1980 else (2107, 12, 31, 23, 59, 58) if when[0] > 2107 else when
    name = name.replace(os.sep, "/").encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    info = zipfile.ZipInfo(name + ("/" if folder else ""), when)
    info.create_system = 3
    info.external_attr = (0o40755 << 16 | 0x10) if folder else 0o100644 << 16
    return info


def pieces(folder, name, hidden=()):
    """The zip, piece by piece. Everything in it is in a folder with the given name.

    Nothing is packed tighter: most big files are pictures and videos, which don't get smaller.
    Links aren't followed. What can't be read is named in a text file in the zip.
    """
    out, left_out = _Out(), []
    z = zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True)

    def missing(where, why):
        if not isinstance(why, FileNotFoundError):      # one that was removed a moment ago isn't missed
            left_out.append(os.path.relpath(where, folder))

    for root, dirs, files, at in _walk(folder, lambda ex: missing(ex.filename, ex)):
        rel = os.path.relpath(root, folder)
        here = name if rel == "." else os.path.join(name, rel)
        for d in [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            left_out.append(os.path.normpath(os.path.join(rel, d)))
        dirs[:] = sorted(d for d in dirs if d.lower() not in hidden)
        try:
            z.writestr(_entry(here, (os.stat(at) if at is not None else os.stat(root)).st_mtime, folder=True), b"")
        except OSError:
            continue
        for f in sorted(files):
            if f.lower() in hidden:
                continue
            full = os.path.join(root, f)
            try:
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
                fd = os.open(f, flags, dir_fd=at) if at is not None else os.open(full, flags)
            except OSError as ex:
                missing(full, ex)
                continue
            with os.fdopen(fd, "rb") as src:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    left_out.append(os.path.relpath(full, folder))
                    continue
                info = _entry(os.path.join(here, f), st.st_mtime)
                info.file_size = left = st.st_size          # one that is still growing is taken as it is now
                with z.open(info, "w") as dst:
                    while left > 0 and (data := src.read(min(PIECE, left))):
                        left -= len(data)
                        dst.write(data)
                        yield out.take()
            if out.size >= PIECE:
                yield out.take()
    if left_out:
        text = "These could not be read, so they are not in this zip:\n\n" + "\n".join(left_out) + "\n"
        z.writestr(_entry(os.path.join(name, "Not in this zip.txt"), time.time()), text.encode("utf-8", "replace"))
    z.close()
    yield out.take()
