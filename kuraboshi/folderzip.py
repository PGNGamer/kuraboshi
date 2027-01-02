"""A folder as one zip file, made while it is being downloaded, so it needs no room on the drive."""
import errno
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


def _entry(name, changed, folder=False):
    when = time.localtime(changed)[:6]
    when = (1980, 1, 1, 0, 0, 0) if when[0] < 1980 else (2107, 12, 31, 23, 59, 58) if when[0] > 2107 else when
    name = name.replace(os.sep, "/").encode("utf-8", "surrogateescape").decode("utf-8", "replace")
    info = zipfile.ZipInfo(name + ("/" if folder else ""), when)
    info.create_system = 3
    info.external_attr = (0o40755 << 16 | 0x10) if folder else 0o100644 << 16
    return info


LINK = getattr(os, "O_NOFOLLOW", 0)
FILE = os.O_RDONLY | LINK | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
BY_FOLDER = os.open in os.supports_dir_fd and os.listdir in os.supports_fd     # not in practice mode on Windows


class _Zip:
    def __init__(self, folder, name, hidden):
        self.folder, self.name, self.hidden = folder, name, hidden
        self.out, self.left_out, self.used, self.trouble = _Out(), [], set(), 0
        self.z = zipfile.ZipFile(self.out, "w", zipfile.ZIP_STORED, allowZip64=True)

    def entry(self, path, changed, folder=False):
        """Two names can look the same once they are written down, so the second gets a number."""
        info = _entry(path, changed, folder)
        base, end = os.path.splitext(info.filename) if not folder else (info.filename[:-1], "/")
        n = 1
        while info.filename in self.used:
            n += 1
            info.filename = f"{base} ({n}){end}"
        self.used.add(info.filename)
        return info

    def missing(self, rel, why=None):
        if isinstance(why, FileNotFoundError):      # one that was removed a moment ago isn't missed
            return
        self.left_out.append(rel)
        if why and why.errno == errno.EIO:          # one bad spot is named, but a drive that is gone breaks it off
            self.trouble += 1
            if self.trouble > 20:
                raise why

    def walk(self, rel, here, at):
        """One folder. Each step is taken from the open folder above it, so a folder that is
        swapped for a link in the meantime doesn't lead anywhere else."""
        way = (lambda n: (n, {"dir_fd": at})) if at is not None else (lambda n: (os.path.join(self.folder, rel, n), {}))
        for name in sorted(os.listdir(at if at is not None else os.path.join(self.folder, rel))):
            if name.lower() in self.hidden:
                continue
            path, how = way(name)
            inside = os.path.join(rel, name)
            fd = None
            try:
                st = os.stat(path, follow_symlinks=False, **how)
                if stat.S_ISDIR(st.st_mode):
                    if at is not None:
                        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | LINK, **how)
                    folder = self.entry(os.path.join(here, name), st.st_mtime, folder=True)
                    self.z.writestr(folder, b"")
                    yield from self.walk(inside, folder.filename[:-1], fd)
                elif stat.S_ISREG(st.st_mode):
                    fd = os.open(path, FILE, **how)
                    yield from self.file(fd, inside, os.path.join(here, name))
                else:
                    self.missing(inside)
            except OSError as ex:
                if self.trouble > 20:
                    raise
                self.missing(inside, ex)
            finally:
                if fd is not None:
                    os.close(fd)
            if self.out.size >= PIECE:
                yield self.out.take()

    def file(self, fd, rel, name):
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return self.missing(rel)
        info = self.entry(name, st.st_mtime)
        info.file_size = left = st.st_size          # one that is still growing is taken as it is now
        with self.z.open(info, "w") as dst:
            while left > 0:
                try:
                    data = os.read(fd, min(PIECE, left))
                except OSError as ex:
                    self.missing(rel + " (only its first part is here)", ex)
                    break
                if not data:
                    break
                left -= len(data)
                dst.write(data)
                yield self.out.take()


def pieces(folder, name, hidden=()):
    """The zip, piece by piece. Everything in it is in a folder with the given name.

    Nothing is packed tighter: most big files are pictures and videos, which don't get smaller.
    Links aren't followed. What can't be read is named in a text file in the zip.
    """
    w = _Zip(folder, name, hidden)
    at = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | LINK) if BY_FOLDER else None
    try:
        w.z.writestr(w.entry(name, os.stat(folder).st_mtime, folder=True), b"")
        yield from w.walk("", name, at)
    finally:
        if at is not None:
            os.close(at)
    if w.left_out:
        text = "These could not be read, so they are not in this zip:\n\n" + "\n".join(w.left_out) + "\n"
        w.z.writestr(w.entry(os.path.join(name, "Not in this zip.txt"), time.time()), text.encode("utf-8", "replace"))
    w.z.close()
    yield w.out.take()
