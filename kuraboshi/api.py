"""The web side: turns requests from the page and the apps into Core calls."""
import asyncio
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote, urlsplit

from fastapi import Depends, FastAPI, Request, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from pydantic import BaseModel

from . import __version__
from . import system as systems
from .core import Core, Problem, is_away
from .hosting import Hosting
from .machines import Machines
from .minecraft import Minecraft
from .sites import Sites
from . import push

WEB = Path(__file__).parent / "web"
SHOWN = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".heic": "image/heic",
         ".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm",
         ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".flac": "audio/flac", ".wav": "audio/wav", ".ogg": "audio/ogg"}
COOKIE = "kuraboshi"


class NamePw(BaseModel):
    name: str
    password: str


class Setup(NamePw):
    code: str = ""


class MakeStorage(BaseModel):
    layout: str
    disks: list[str]
    confirm: str = ""


class PowerAction(BaseModel):
    action: str


class Pair(NamePw):
    device: str = ""


class Claim(BaseModel):
    name: str
    code: str
    password: str


class NewUser(BaseModel):
    name: str
    level: str
    access: dict[str, int] = {}
    away: bool = True


class EditUser(BaseModel):
    level: str
    access: dict[str, int] = {}
    away: bool = True


class DrivePath(BaseModel):
    drive: str
    path: str


class Switch(BaseModel):
    perm: str
    level: str
    on: bool


class Settings(BaseModel):
    keep_days: int | None = None
    heat_limit: int | None = None


class NewServer(BaseModel):
    name: str
    game: str
    size: int
    flavor: str = ""
    version: str = ""
    eula: bool = False
    key: str = ""                       # BeamMP's
    settings: dict[str, str] = {}


class Power(BaseModel):
    action: str


class NewSite(BaseModel):
    name: str
    kind: str
    image: str = ""
    pool: Optional[str] = None


class SiteSetting(BaseModel):
    key: str = ""
    value: str = ""


class ChangeSite(BaseModel):
    name: Optional[str] = None
    memory: Optional[int] = None
    spa: Optional[bool] = None
    listen: Optional[int] = None
    command: Optional[str] = None
    image: Optional[str] = None
    keep: Optional[List[str]] = None
    env: Optional[List[SiteSetting]] = None


class CloudJob(BaseModel):
    action: str
    email: str = ""


class Text(BaseModel):
    text: str


class Photo(BaseModel):
    name: str
    size: int
    taken: float = 0


class Photos(BaseModel):
    phone: str = ""
    items: list[Photo]


class PhotoDone(Photo):
    path: str


class Named(BaseModel):
    name: str
    on: bool = True
    kind: str = ""


class Player(BaseModel):
    name: str
    action: str


class Machine(BaseModel):
    name: str
    start: str = "uefi"
    cpus: int = 2
    memory: int = 4
    size: int = 40
    disk: str = "sata"
    network: bool = True
    iso_drive: Optional[str] = None
    iso_path: Optional[str] = None
    iso_as: str = "usb"


class MakePool(BaseModel):
    name: str
    layout: str
    disks: list[str]
    confirm: str = ""
    cloud: bool = False         # only for Kuraboshi Cloud


class NewDrive(BaseModel):
    name: str = ""
    pool: str = "main"


class Fast(BaseModel):
    action: str
    disk: str = ""
    confirm: str = ""


class Kind(BaseModel):
    flavor: str
    version: str


class BackupSettings(BaseModel):
    auto: bool
    keep: int


class Offer(BaseModel):
    game: str
    on: bool


class OnOff(BaseModel):
    on: bool


class Heat(BaseModel):
    drive: int
    extra: int


class Taking:
    """One piece of a file on its way in. A phone that lost its connection sends the piece
    again over a new one, while the old one may look open for a long time. The new one
    then takes over, and whatever the old one still brings is dropped."""
    def __init__(self):
        self.stale = False
        self.lock = asyncio.Lock()      # held while something is written


QUIET = 60      # seconds without anything arriving before a connection counts as lost


async def receive(request, path, at, total=None, mine=None):
    """Write what arrives to a file, without holding up everybody else while the drives
    are busy. What did arrive is kept when the connection breaks. Returns the size."""
    mine = mine or Taking()
    f = await run_in_threadpool(open, path, "r+b" if at else "wb")
    waiting, room = [], 0
    have = at

    def write(pieces):
        for piece in pieces:
            f.write(piece)
        f.flush()
    try:
        await run_in_threadpool(f.seek, at)
        try:
            stream = request.stream().__aiter__()
            while True:
                try:
                    chunk = await asyncio.wait_for(stream.__anext__(), QUIET)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError:
                    raise Problem("Nothing arrived any more.", 408)
                if total is not None and have + room + len(chunk) > total:
                    raise Problem("More arrived than the file holds.")
                waiting.append(chunk)
                room += len(chunk)
                if room >= 4 << 20:
                    pieces, waiting, have, room = waiting, [], have + room, 0
                    async with mine.lock:
                        if mine.stale:
                            raise Problem("This piece is being sent again.", 409)
                        await run_in_threadpool(write, pieces)
        finally:
            async with mine.lock:
                if waiting and not mine.stale:
                    await run_in_threadpool(write, waiting)
                    have += room
    finally:
        await run_in_threadpool(f.close)
    return have


def page_socket(request):
    """Some browsers want a machine's screen address spelled out, not just 'self'."""
    host = request.headers.get("host", "")
    return f" wss://{host}" if re.fullmatch(r"[A-Za-z0-9.:\[\]-]{1,100}", host) else ""


class Guard:
    """What holds for every request. Not written the short way (@app.middleware), because
    that makes a download that broke off half way look finished to the browser."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)

        async def sending(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                if not request.url.path.startswith("/api/files/download"):
                    headers["Content-Security-Policy"] = (
                        "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                        "img-src 'self' data: blob:; connect-src 'self'" + page_socket(request) + "; frame-ancestors 'none'")
            await send(message)

        # Changes must come from our own page or apps, which send this header.
        # A form on some other website can't add it.
        if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD") \
                and request.headers.get("x-kuraboshi") != "1":
            return await JSONResponse({"detail": "That request didn't come from Kuraboshi."}, status_code=403)(scope, receive, send)
        await self.app(scope, receive, sending)


class Pieces(StreamingResponse):
    """Something sent piece by piece. Its files are closed right away, also when the
    browser gives up half way: an open file would keep a drive from being moved."""
    def __init__(self, pieces, **more):
        super().__init__(pieces, **more)
        self.pieces = pieces

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.pieces.close()


def create_app(data_dir, system_kind="pretend", watch_heat=True, edition="storage", on_setup=None):
    """edition is "storage" (Kuraboshi: files, trash bin) or "hosting" (game servers)."""
    if edition not in ("storage", "hosting"):
        raise ValueError("edition must be storage or hosting")
    core = Core(data_dir, systems.make(system_kind) if isinstance(system_kind, str) else system_kind)
    # Real game servers come with the storage system, on an installed server.
    real = edition == "storage" and core.system.name != "pretend"
    host = Hosting(core) if edition == "hosting" else Minecraft(core) if real else None
    machines = Machines(core) if real else None
    sites = Sites(core) if real else None
    if real:
        host.machines_memory = lambda: machines.memory_in_use() + round(sites.memory_in_use())
        machines.games_memory = lambda: sum(r["size"] for r in core.q("select size from servers")) + round(sites.memory_in_use())
    app = FastAPI(title="Kuraboshi", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.core = core
    app.state.hosting = host
    app.state.machines = machines
    app.state.sites = sites

    if watch_heat:
        def loop():
            stop = threading.Event()
            jobs = [core.check_heat, core.look_around, core.check_pool, core.collect_network_trash, core.purge, core.keep_shares] + ([host.keep_running, core.keep_fast, sites.keep_running, sites.keep_copies] if real else []) + ([host.run_due_backups] if host else [])
            while not stop.wait(core.system.check_every):
                for job in jobs:
                    try:
                        job()
                    except Exception as exc:  # one failing must not stop the others
                        print(f"{job.__name__} failed: {exc}", flush=True)
        threading.Thread(target=loop, daemon=True).start()

        def slow_loop():        # may wait minutes for the internet, so it never holds up the heat check
            stop, looked = threading.Event(), time.monotonic() - 3000
            while not stop.wait(core.system.check_every * 2):
                jobs = [core.keep_public_cert]
                if time.monotonic() - looked >= 3600:       # ten minutes after the start, then every hour
                    looked = time.monotonic()
                    jobs.append(core.watch_updates)
                for job in jobs:
                    try:
                        job()
                    except Exception as exc:
                        print(f"{job.__name__} failed: {exc}", flush=True)
        threading.Thread(target=slow_loop, daemon=True).start()

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"detail": exc.text}, status_code=exc.code)

    @app.exception_handler(systems.SystemTrouble)
    async def trouble(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=502)

    app.add_middleware(Guard)

    def allowed_here(request, user):
        if user and not user["away"] and is_away(request.client.host if request.client else ""):
            raise Problem("Your account can only be used at home.", 403)
        return user

    def me(request: Request):
        user = core.user_for_token(request.cookies.get(COOKIE))
        if not user:
            raise Problem("Please sign in.", 401)
        return allowed_here(request, user)

    def my_device(request: Request):
        """A paired computer, which shows its own key instead of a cookie."""
        kind, _, key = request.headers.get("authorization", "").partition(" ")
        device, user = core.device_for_key(key if kind.lower() == "bearer" else "")
        return device, allowed_here(request, user)

    def me_or_phone(request: Request):
        """For what the phone app does by itself in the background: photos and alerts."""
        return my_device(request)[1] if request.headers.get("authorization") else me(request)

    def sign_in(response, token):
        response.set_cookie(COOKIE, token, max_age=30 * 86400, httponly=True, samesite="strict",
                            secure=os.environ.get("KURABOSHI_HTTPS") == "1")

    # ---- the page itself ----
    @app.get("/")
    def page():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/app.js")
    def script():
        return FileResponse(WEB / "app.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/minecraft.js")
    def minecraft_script():
        return FileResponse(WEB / "minecraft.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/machines.js")
    def machines_script():
        return FileResponse(WEB / "machines.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/sites.js")
    def sites_js():
        return FileResponse(WEB / "sites.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    app.mount("/novnc", StaticFiles(directory=WEB / "novnc"))
    app.mount("/fonts", StaticFiles(directory=WEB / "fonts"))

    @app.get("/hosting.js")
    def hosting_script():
        return FileResponse(WEB / "hosting.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/phone.js")
    def phone_script():
        return FileResponse(WEB / "phone.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/specs.js")
    def specs_script():
        return FileResponse(WEB / "specs.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    # What a phone needs to keep the page on its Home Screen like an app
    @app.get("/sw.js")
    def worker():
        return FileResponse(WEB / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.json")
    def manifest():
        return FileResponse(WEB / "manifest.json", media_type="application/manifest+json")

    @app.get("/icon-{size}.png")
    def picture(size: int):
        if size not in (180, 192, 512):
            raise Problem("There is no such picture.", 404)
        return FileResponse(WEB / f"icon-{size}.png")

    @app.get("/logo.svg")
    def logo():
        return FileResponse(WEB / "logo.svg")

    @app.get("/cloud.svg")
    def cloud_logo():
        return FileResponse(WEB / "cloud.svg")

    @app.get("/icon.svg")
    def icon():
        return FileResponse(WEB / "icon.svg")

    # ---- signing in ----
    @app.get("/api/state")
    def state(request: Request):
        user = core.user_for_token(request.cookies.get(COOKIE))
        out = {"needs_setup": core.needs_setup(), "pretend": core.system.name == "pretend", "me": None, "edition": edition,
               "needs_code": bool(core.setup_code), "minecraft": real, "machines": real and core.system.remote().get("machines", {}).get("state") == "on"}
        if user:
            out["me"] = {"name": user["name"], "level": user["level"], "perms": core.my_perms(user)}
            out["storage"] = core.storage()
        return out

    @app.post("/api/setup")
    def setup(body: Setup, response: Response):
        core.setup(body.name, body.password, body.code)
        if on_setup:
            on_setup()
        sign_in(response, core.login(body.name, body.password))
        return {"ok": True}

    @app.post("/api/login")
    def login(request: Request, body: NamePw, response: Response):
        allowed_here(request, core.user_by_name(body.name))
        sign_in(response, core.login(body.name, body.password))
        return {"ok": True}

    @app.post("/api/claim")
    def claim(body: Claim, response: Response):
        sign_in(response, core.claim(body.name, body.code, body.password))
        return {"ok": True}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        core.logout(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    # ---- phones and computers ----
    @app.post("/api/devices/pair")
    def pair(request: Request, body: Pair):
        allowed_here(request, core.user_by_name(body.name))
        return core.pair(body.name, body.password, body.device)

    @app.get("/api/devices/me")
    def device_me(who=Depends(my_device)):
        return {**core.device_info(*who), "version": __version__}

    @app.post("/api/devices/drives")
    def device_drives(who=Depends(my_device)):
        return core.device_drives(who[0])

    @app.get("/api/devices/open")
    def device_open(who=Depends(my_device)):
        """So the app never takes a drive to another address in the middle of a copy."""
        return {"files": core.device_open(who[0])}

    @app.post("/api/devices/session")
    def device_session(response: Response, who=Depends(my_device)):
        """Lets the app open this page without asking for the password again."""
        sign_in(response, core.device_session(who[0]))
        return {"ok": True}

    @app.post("/api/devices/leave")
    def device_leave(who=Depends(my_device)):
        core.device_remove(who[1], who[0]["id"])
        return {"ok": True}

    @app.get("/api/devices")
    def devices(user=Depends(me)):
        return {"devices": core.device_list(user), "may_add": core.can(user, "devices"), "apps": core.apps_here()}

    @app.delete("/api/devices/{did}")
    def device_delete(did: int, user=Depends(me)):
        core.device_remove(user, did)
        return {"ok": True}

    @app.get("/api/remote")
    def remote(user=Depends(me)):
        return core.remote(user)

    @app.post("/api/remote")
    def set_remote(body: PowerAction, user=Depends(me)):
        core.set_remote(user, body.action)
        return core.remote(user)

    @app.post("/api/plex/claim")
    def plex_claim(body: Text, user=Depends(me)):
        core.plex_claim(user, body.text)
        return core.remote(user)

    # ---- phones ----
    @app.get("/api/alerts")
    def alerts(after: int = -1, user=Depends(me_or_phone)):
        return core.alerts(user, after)

    @app.get("/api/push")
    def push_key(user=Depends(me)):
        core.need(user, "health")
        return {"key": push.b64(push.public_key(core.data / "push.pem"))}

    @app.post("/api/push")
    def push_add(body: Text, user=Depends(me)):
        core.push_add(user, body.text)
        return {"ok": True}

    @app.post("/api/push/remove")
    def push_remove(body: Text, user=Depends(me)):
        core.x("delete from pushes where endpoint=? and user_id=?", body.text, user["id"])
        return {"ok": True}

    @app.post("/api/push/test")
    def push_test(user=Depends(me)):
        core.alert_test(user)
        return {"ok": True}

    @app.get("/api/photos")
    def photos(user=Depends(me_or_phone)):
        return core.photos(user)

    @app.post("/api/photos/plan")
    def photo_plan(body: Photos, user=Depends(me_or_phone)):
        return core.photo_plan(user, body.phone, [{"name": i.name, "size": i.size, "taken": i.taken} for i in body.items])

    @app.post("/api/photos/done")
    def photo_done(body: PhotoDone, user=Depends(me_or_phone)):
        core.photo_done(user, body.name, body.size, body.path, body.taken)
        return {"ok": True}

    def android():      # whether there is an app for Android at all, and whether it is here already
        return {"android": (WEB.parent / "android").exists(), "android_here": "Kuraboshi-Android.apk" in core.apps_here()}

    @app.get("/api/phone")
    def phone(user=Depends(me)):
        return {**core.phone, **android()}

    @app.post("/api/phone")
    def phone_again(user=Depends(me)):
        if user["level"] != "owner":
            raise Problem("Only the owner can do this.", 403)
        return {**core.keep_public_cert(now=True), **android()}

    # ---- files ----
    @app.get("/api/drives")
    def drives(user=Depends(me)):
        return {"drives": core.drive_list(user), "storage": core.storage()}

    @app.get("/api/files")
    def files(drive: str, path: str = "", user=Depends(me)):
        return {"entries": core.listing(user, drive, path), "mode": core.access(user, drive)}

    @app.get("/api/files/download")
    def download(drive: str, path: str, user=Depends(me)):
        full = core.file_for_download(user, drive, path)
        # Always a download, never shown in the page, so a saved web page can't
        # run as if it were part of Kuraboshi.
        return FileResponse(full, filename=full.name, media_type="application/octet-stream",
                            headers={"Content-Security-Policy": "sandbox; default-src 'none'"})

    @app.get("/api/files/download-folder")
    def download_folder(drive: str, path: str, user=Depends(me)):
        """A folder with everything in it, as a zip file."""
        pieces, name = core.folder_for_download(user, drive, path)
        return Pieces(pieces, media_type="application/zip", headers={
            "Content-Disposition": "attachment; filename*=utf-8''" + quote(name, safe=""),
            "Cache-Control": "no-store", "Content-Security-Policy": "sandbox; default-src 'none'"})

    @app.get("/api/files/view")
    def view(request: Request, drive: str, path: str, user=Depends(me)):
        """A picture, video or sound, to show in the page. Nothing that could run."""
        full = core.file_for_download(user, drive, path)
        kind = SHOWN.get(full.suffix.lower())
        if not kind:
            raise Problem("That kind of file can't be shown here.", 415)
        size = full.stat().st_size
        first, last, headers = 0, size - 1, {"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=600"}
        asked = re.fullmatch(r"bytes=(\d*)-(\d*)", request.headers.get("range", ""))
        if asked and size and (asked[1] or asked[2]):       # phones play videos in pieces
            if asked[1]:
                first, last = int(asked[1]), min(int(asked[2] or last), last)
            else:
                first = max(0, size - int(asked[2]))
            if first > last:
                return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
            headers["Content-Range"] = f"bytes {first}-{last}/{size}"
        else:
            asked = None

        def pieces():
            with open(full, "rb") as f:
                f.seek(first)
                left = last - first + 1
                while left > 0 and (data := f.read(min(1 << 20, left))):
                    left -= len(data)
                    yield data
        headers["Content-Length"] = str(last - first + 1)
        return Pieces(pieces(), status_code=206 if asked else 200, media_type=kind, headers=headers)

    @app.put("/api/files/upload")
    async def upload(request: Request, drive: str, path: str, user=Depends(me)):
        core.upload_target(user, drive, path)
        tmp = core.tmp_for(drive)
        try:
            await receive(request, tmp, 0)
            await run_in_threadpool(core.finish_upload, user, drive, path, tmp)
        finally:
            if tmp.exists():
                tmp.unlink()
        return {"ok": True}

    receiving = {}

    @app.get("/api/files/part")
    def part(drive: str, path: str, total: int, stamp: str = "", user=Depends(me_or_phone)):
        """How much of a file is here already, to go on where an upload stopped."""
        return {"have": core.part_file(user, drive, path, total, stamp)[1]}

    @app.put("/api/files/part")
    async def put_part(request: Request, drive: str, path: str, total: int, at: int, stamp: str = "", user=Depends(me_or_phone)):
        """The next piece of a file. The last one puts it in place."""
        where = (await run_in_threadpool(core.part_file, user, drive, path, total, stamp))[0]
        mine, before = Taking(), receiving.get(where)
        receiving[where] = mine
        try:
            if before:
                async with before.lock:         # let it finish what it is writing
                    before.stale = True
            where, have = await run_in_threadpool(core.part_file, user, drive, path, total, stamp)
            if at != have:
                return {"have": have, "done": False}
            have = await receive(request, where, at, total, mine)
            async with mine.lock:
                if mine.stale:
                    raise Problem("This piece is being sent again.", 409)
                if have == total:
                    await run_in_threadpool(core.finish_upload, user, drive, path, where)
            return {"have": have, "done": have == total}
        finally:
            if receiving.get(where) is mine:
                del receiving[where]

    # ---- finding out why it is slow ----
    @app.post("/api/check")
    def check_start(user=Depends(me)):
        core.check_start(user)
        return core.check_result(user)

    @app.get("/api/check")
    def check_result(user=Depends(me)):
        return core.check_result(user)

    @app.put("/api/check/line")
    async def line_up(request: Request, user=Depends(me)):
        """Takes test data from the browser and throws it away."""
        got = 0
        async for chunk in request.stream():
            got += len(chunk)
        return {"got": got}

    @app.get("/api/check/line")
    def line_down(user=Depends(me)):
        block = os.urandom(1 << 20)
        return StreamingResponse((block for _ in range(100)), media_type="application/octet-stream", headers={"Cache-Control": "no-store"})

    @app.post("/api/files/folder")
    def folder(body: DrivePath, user=Depends(me)):
        core.new_folder(user, body.drive, body.path)
        return {"ok": True}

    @app.post("/api/files/delete")
    def delete(body: DrivePath, user=Depends(me)):
        return {"trash_id": core.delete(user, body.drive, body.path)}

    # ---- trash bin ----
    @app.get("/api/trash")
    def trash(user=Depends(me)):
        return {"items": core.trash_list(user), "keep_days": core.setting("keep_days")}

    @app.post("/api/trash/{tid}/restore")
    def restore(tid: str, user=Depends(me)):
        return core.restore(user, tid)

    @app.post("/api/trash/empty")
    def empty(user=Depends(me)):
        return {"removed": core.empty_trash(user)}

    # ---- settings ----
    @app.put("/api/settings")
    def settings(body: Settings, user=Depends(me)):
        if body.keep_days is not None:
            core.need(user, "empty")
            core.set_setting("keep_days", body.keep_days)
            core.purge()
        if body.heat_limit is not None:
            core.need(user, "heat")
            core.set_setting("heat_limit", body.heat_limit)
            core.check_heat()
        return {"keep_days": core.setting("keep_days"), "heat_limit": core.setting("heat_limit")}

    # ---- drives and heat ----
    @app.get("/api/health")
    def health(user=Depends(me)):
        core.need(user, "health")
        return core.health()

    @app.get("/api/specs")
    def specs(user=Depends(me)):
        return core.specs(user)

    @app.get("/api/storage")
    def storage(user=Depends(me)):
        return core.storage_setup(user)

    @app.post("/api/storage/create")
    def storage_create(body: MakeStorage, user=Depends(me)):
        core.storage_create(user, body.layout, body.disks, body.confirm)
        return core.storage_setup(user)

    @app.post("/api/storage/fast")
    def storage_fast(body: Fast, user=Depends(me)):
        core.set_fast(user, body.action, body.disk, body.confirm)
        return core.storage_setup(user)

    @app.post("/api/pools")
    def pool_create(body: MakePool, user=Depends(me)):
        core.pool_create(user, body.name, body.layout, body.disks, body.confirm, body.cloud)
        return core.storage_setup(user)

    @app.delete("/api/pools/{pool}")
    def pool_remove(pool: str, confirm: str = "", user=Depends(me)):
        core.pool_remove(user, pool, confirm)
        return core.storage_setup(user)

    @app.post("/api/drives")
    def drive_add(body: NewDrive, user=Depends(me)):
        return {"key": core.drive_add(user, body.name, body.pool)}

    @app.delete("/api/drives/{key}")
    def drive_remove(key: str, user=Depends(me)):
        core.drive_remove(user, key)
        return {"ok": True}

    @app.post("/api/drives/{key}/move")
    def drive_move(key: str, body: NewDrive, user=Depends(me)):
        core.drive_move(user, key, body.pool)
        return {"ok": True}

    @app.post("/api/storage/use")
    def storage_use(user=Depends(me)):
        core.storage_use(user)
        return core.storage_setup(user)

    @app.get("/api/updates")
    def updates(user=Depends(me)):
        return core.updates(user)

    @app.post("/api/updates")
    def update(body: PowerAction, user=Depends(me)):
        core.update(user, body.action)
        # Installing restarts this very program, so there may be no time to ask again.
        return {"ok": True} if body.action in ("now", "back") else core.updates(user)

    @app.post("/api/updates/key")
    def update_key(body: Text, user=Depends(me)):
        core.update_key(user, body.text)
        return core.updates(user)

    @app.get("/api/apps/{name}")
    def app_file(name: str, user=Depends(me_or_phone)):
        """The apps come from here, for the page and for the apps themselves. Only this server can read where they are made."""
        kind = {".json": "application/json", ".apk": "application/vnd.android.package-archive"}.get(name[name.rfind("."):], "application/octet-stream")
        return FileResponse(core.app_file(name), filename=name, media_type=kind, headers={"Cache-Control": "no-store"})

    @app.post("/api/power")
    def power_action(body: PowerAction, user=Depends(me)):
        core.power(user, body.action)
        return {"ok": True}

    @app.post("/api/pretend/heat")
    def pretend_heat(body: Heat, user=Depends(me)):
        """Practice mode only: warm up a pretend drive to try the alerts."""
        if core.system.name != "pretend" or user["level"] != "owner":
            raise Problem("That's only for the owner, in practice mode.", 403)
        if not 0 <= body.drive < 4 or not 0 <= body.extra <= 30:
            raise Problem("That isn't a valid test.")
        core.system.extra[body.drive] = body.extra
        core.system.was_shut_down = False
        core.check_heat()
        return core.health()

    # ---- users ----
    @app.get("/api/users")
    def users(user=Depends(me)):
        return {"users": core.list_users(user), "drives": core.drives()}

    @app.post("/api/users")
    def add_user(body: NewUser, user=Depends(me)):
        return core.add_user(user, body.name, body.level, body.access, body.away)

    @app.put("/api/users/{uid}")
    def edit_user(uid: int, body: EditUser, user=Depends(me)):
        core.update_user(user, uid, body.level, body.access, body.away)
        return {"ok": True}

    @app.post("/api/users/{uid}/code")
    def user_code(uid: int, user=Depends(me)):
        return {"code": core.new_code(user, uid)}

    @app.delete("/api/users/{uid}")
    def remove_user(uid: int, user=Depends(me)):
        core.remove_user(user, uid)
        if host:
            host.forget_user(uid)
        return {"ok": True}

    # ---- permission levels ----
    @app.get("/api/levels")
    def levels(user=Depends(me)):
        if user["level"] != "owner":
            raise Problem("Only the owner can see this page.", 403)
        return {"rows": core.levels_table()}

    @app.put("/api/levels")
    def set_level(body: Switch, user=Depends(me)):
        if user["level"] != "owner":
            raise Problem("Only the owner can change permission levels.", 403)
        core.set_switch(body.perm, body.level, body.on)
        return {"rows": core.levels_table()}

    @app.post("/api/levels/reset")
    def reset_levels(user=Depends(me)):
        if user["level"] != "owner":
            raise Problem("Only the owner can change permission levels.", 403)
        core.reset_switches()
        return {"rows": core.levels_table()}

    if host:
        def player(user=Depends(me)):
            if real:
                core.need(user, "minecraft")
            return user
        add_hosting_routes(app, host, player)
        if real:
            add_minecraft_routes(app, host, player)
            add_machine_routes(app, core, machines, me, allowed_here)
            add_site_routes(app, sites, me)
    return app


def add_site_routes(app, sites, me):
    """Websites. Nobody but the owner sees them, or finds out what there is."""
    def boss(user=Depends(me)):
        if user["level"] != "owner":
            raise Problem("Only the owner can see this page.", 403)
        return user

    @app.get("/api/sites")
    def all_sites(user=Depends(boss)):
        return sites.list()

    @app.post("/api/sites")
    def make(body: NewSite, user=Depends(boss)):
        return sites.create(body.name, body.kind, body.image, body.pool)

    @app.post("/api/sites/cloudflare")
    def cloudflare_on(body: Text, user=Depends(boss)):
        return sites.cloudflare_on(body.text)

    @app.get("/api/sites/cloudflare")
    def cloudflare_check(user=Depends(boss)):
        return sites.cloudflare_check()

    @app.delete("/api/sites/cloudflare")
    def cloudflare_off(user=Depends(boss)):
        sites.cloudflare_off()
        return {"ok": True}

    @app.get("/api/sites/pools")
    def cloud_pools(user=Depends(boss)):
        return {"pools": sites.cloud_pools()}

    @app.get("/api/sites/{sid}")
    def one(sid: int, user=Depends(boss)):
        return sites.detail(sid)

    @app.put("/api/sites/{sid}")
    def change(sid: int, body: ChangeSite, user=Depends(boss)):
        new = {k: v for k, v in body.__dict__.items() if v is not None}
        if "env" in new:
            new["env"] = [e.__dict__ for e in new["env"]]
        return sites.save(sid, new)

    @app.delete("/api/sites/{sid}")
    def remove(sid: int, user=Depends(boss)):
        sites.remove(sid)
        return {"ok": True}

    @app.post("/api/sites/{sid}/power")
    def power(sid: int, body: Power, user=Depends(boss)):
        return sites.power(sid, body.action)

    @app.post("/api/sites/{sid}/move")
    def move(sid: int, body: NewDrive, user=Depends(boss)):
        return sites.move(sid, body.pool)

    @app.get("/api/sites/{sid}/log")
    def log(sid: int, user=Depends(boss)):
        return sites.log(sid)

    @app.get("/api/sites/{sid}/files")
    def files(sid: int, user=Depends(boss)):
        return sites.files(sid)

    @app.put("/api/sites/{sid}/files")
    async def upload(request: Request, sid: int, batch: str, path: str, user=Depends(boss)):
        target = await run_in_threadpool(sites.upload_to, sid, batch, path)
        with open(target, "wb") as f:
            async for chunk in request.stream():
                await run_in_threadpool(f.write, chunk)
        return {"ok": True}

    @app.post("/api/sites/{sid}/files")
    def finish(sid: int, body: Text, user=Depends(boss)):
        return sites.finish(sid, body.text)

    @app.post("/api/sites/{sid}/public")
    def publish(sid: int, body: Text, user=Depends(boss)):
        return sites.publish(sid, body.text)

    @app.delete("/api/sites/{sid}/public")
    def unpublish(sid: int, user=Depends(boss)):
        return sites.unpublish(sid)

    @app.get("/api/sites/{sid}/copies")
    def copies(sid: int, user=Depends(boss)):
        return sites.copies(sid)

    @app.post("/api/sites/{sid}/copies")
    def copy(sid: int, user=Depends(boss)):
        return sites.copy(sid, "copy")

    @app.post("/api/sites/{sid}/copies/{which}")
    def copy_back(sid: int, which: str, user=Depends(boss)):
        return sites.copy(sid, "back", which)

    @app.delete("/api/sites/{sid}/copies/{which}")
    def copy_drop(sid: int, which: str, user=Depends(boss)):
        return sites.copy(sid, "drop", which)

    @app.post("/api/sites/{sid}/cloud")
    def cloud(sid: int, body: CloudJob, user=Depends(boss)):
        if body.action not in ("owner", "prices"):
            raise Problem("That isn't something Kuraboshi Cloud does.")
        return sites.cloud(sid, body.action, body.email)


def add_machine_routes(app, core, machines, me, allowed_here):
    """Virtual machines, and their screens."""
    def who(user=Depends(me)):
        core.need(user, "machines")
        return user

    @app.get("/api/machines")
    def all_machines(user=Depends(who)):
        return machines.list()

    @app.get("/api/machines/images")
    def images(user=Depends(who)):
        return {"images": machines.images(user)}

    @app.post("/api/machines")
    def make(body: Machine, user=Depends(who)):
        return machines.create(user, body.__dict__)

    @app.put("/api/machines/{mid}")
    def change(mid: int, body: Machine, user=Depends(who)):
        return machines.change(user, mid, body.__dict__)

    @app.delete("/api/machines/{mid}")
    def remove(mid: int, user=Depends(who)):
        machines.remove(user, mid)
        return {"ok": True}

    @app.post("/api/machines/{mid}/power")
    def power(mid: int, body: Power, user=Depends(who)):
        return machines.power(user, mid, body.action)

    @app.post("/api/machines/{mid}/empty")
    def empty(mid: int, user=Depends(who)):
        return machines.empty(user, mid)

    @app.get("/api/machines/{mid}/picture")
    def picture(mid: int, user=Depends(who)):
        return Response(machines.picture(mid), media_type="image/png", headers={"Cache-Control": "no-store"})

    @app.post("/api/machines/{mid}/points")
    def point(mid: int, body: Text, user=Depends(who)):
        return machines.point(user, mid, body.text)

    @app.post("/api/machines/{mid}/points/{pid}")
    def go_back(mid: int, pid: int, user=Depends(who)):
        return machines.go_back(user, mid, pid)

    @app.delete("/api/machines/{mid}/points/{pid}")
    def drop_point(mid: int, pid: int, user=Depends(who)):
        return machines.drop_point(user, mid, pid)

    @app.websocket("/api/machines/{mid}/screen")
    async def screen(ws: WebSocket, mid: int):
        """Passes the machine's screen, keys and mouse between the page and the machine."""
        # Another website could try to open this with your cookie, so it has to come from our own page.
        if urlsplit(ws.headers.get("origin", "")).netloc != ws.headers.get("host"):
            await ws.close(4403)
            return
        try:
            user = await run_in_threadpool(core.user_for_token, ws.cookies.get(COOKIE))
            if not user:
                raise Problem("Please sign in.", 401)
            allowed_here(ws, user)
            core.need(user, "machines")
            await run_in_threadpool(machines._get, mid)
            reader, writer = await asyncio.open_unix_connection(str(machines.run_dir / str(mid) / "screen"))
        except (Problem, OSError):
            await ws.close(4404)
            return
        await ws.accept(subprotocol="binary" if "binary" in ws.scope.get("subprotocols", []) else None)

        async def out():
            while data := await reader.read(65536):
                await ws.send_bytes(data)

        async def back():
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    return
                writer.write(message.get("bytes") or b"")
                await writer.drain()
        jobs = [asyncio.create_task(out()), asyncio.create_task(back())]
        try:
            await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            writer.close()
            try:
                await ws.close()
            except RuntimeError:
                pass  # the page closed it first


def add_minecraft_routes(app, host, me):
    """What only real game servers have."""
    core = host.core

    @app.get("/api/h/servers/{sid}/settings")
    def props(sid: int, user=Depends(me)):
        return host.props(user, sid)

    @app.put("/api/h/servers/{sid}/settings")
    def set_props(sid: int, body: dict[str, str], user=Depends(me)):
        return host.set_props(user, sid, body)

    @app.post("/api/h/servers/{sid}/players")
    def players(sid: int, body: Player, user=Depends(me)):
        host.player(user, sid, body.name, body.action)
        return {"ok": True}

    @app.put("/api/h/servers/{sid}/backups/upload")
    async def backup_upload(request: Request, sid: int, user=Depends(me)):
        host.upload_target(user, sid)
        tmp = core.tmp_dir / secrets.token_hex(8)
        try:
            with open(tmp, "wb") as f:
                async for chunk in request.stream():
                    f.write(chunk)
            await run_in_threadpool(host.backup_added, user, sid, tmp)
        finally:
            if tmp.exists():
                tmp.unlink()
        return {"ok": True}


def add_hosting_routes(app, host, me):
    """Everything under /api/h/ is the game hosting edition."""
    core = host.core

    @app.get("/api/h/games")
    def games(user=Depends(me)):
        return {"games": host.games(user), "sizes": host.sizes(user), "left": host.memory()["left"],
                "free": user["level"] == "owner"}

    @app.put("/api/h/games")
    def offer(body: Offer, user=Depends(me)):
        host.set_offered(user, body.game, body.on)
        return {"games": host.games(user)}

    @app.get("/api/h/servers")
    def servers(user=Depends(me)):
        return {"servers": host.mine(user), "suspended": host.is_suspended(user["id"])}

    @app.post("/api/h/servers")
    def new_server(body: NewServer, user=Depends(me)):
        more = {"key": body.key, "settings": body.settings} if body.game == "BeamMP" and isinstance(host, Minecraft) else {}
        return host.create(user, body.name, body.game, body.size, body.flavor, body.version, body.eula, **more)

    @app.get("/api/h/servers/{sid}")
    def server(sid: int, user=Depends(me)):
        return host.detail(user, sid)

    @app.delete("/api/h/servers/{sid}")
    def delete_server(sid: int, user=Depends(me)):
        host.remove(user, sid)
        return {"ok": True}

    @app.post("/api/h/servers/{sid}/power")
    def power(sid: int, body: Power, user=Depends(me)):
        return host.power(user, sid, body.action)

    @app.get("/api/h/servers/{sid}/console")
    def console(sid: int, user=Depends(me)):
        return host.console(user, sid)

    @app.post("/api/h/servers/{sid}/command")
    def command(sid: int, body: Text, user=Depends(me)):
        host.command(user, sid, body.text)
        return host.console(user, sid)

    @app.post("/api/h/servers/{sid}/kick")
    def kick(sid: int, body: Named, user=Depends(me)):
        host.kick(user, sid, body.name)
        return host.console(user, sid)

    @app.get("/api/h/servers/{sid}/mods")
    def mods(sid: int, user=Depends(me)):
        return {"mods": host.mods(user, sid)}

    @app.put("/api/h/servers/{sid}/mods/upload")
    async def mod_upload(request: Request, sid: int, name: str, kind: str = "", user=Depends(me)):
        more = {"kind": kind} if kind else {}
        host.mod_target(user, sid, name, **more)
        tmp = core.tmp_dir / secrets.token_hex(8)
        try:
            with open(tmp, "wb") as f:
                async for chunk in request.stream():
                    f.write(chunk)
            await run_in_threadpool(host.mod_added, user, sid, name, tmp, **more)
        finally:
            if tmp.exists():
                tmp.unlink()
        return {"mods": host.mods(user, sid)}

    @app.post("/api/h/servers/{sid}/mods/toggle")
    def mod_toggle(sid: int, body: Named, user=Depends(me)):
        host.mod_toggle(user, sid, body.name, body.on, **({"kind": body.kind} if body.kind else {}))
        return {"mods": host.mods(user, sid)}

    @app.post("/api/h/servers/{sid}/mods/remove")
    def mod_remove(sid: int, body: Named, user=Depends(me)):
        host.mod_remove(user, sid, body.name, **({"kind": body.kind} if body.kind else {}))
        return {"mods": host.mods(user, sid)}

    @app.post("/api/h/servers/{sid}/kind")
    def kind(sid: int, body: Kind, user=Depends(me)):
        host.set_kind(user, sid, body.flavor, body.version)
        return host.detail(user, sid)

    @app.get("/api/h/servers/{sid}/backups")
    def backups(sid: int, user=Depends(me)):
        return {"backups": host.backups(user, sid)}

    @app.post("/api/h/servers/{sid}/backups")
    def backup_now(sid: int, user=Depends(me)):
        host.backup(user, sid)
        return {"backups": host.backups(user, sid)}

    @app.put("/api/h/servers/{sid}/backups/settings")
    def backup_settings(sid: int, body: BackupSettings, user=Depends(me)):
        host.backup_settings(user, sid, body.auto, body.keep)
        return host.detail(user, sid)

    @app.post("/api/h/servers/{sid}/backups/{bid}/restore")
    def backup_restore(sid: int, bid: str, user=Depends(me)):
        host.restore(user, sid, bid)
        return {"backups": host.backups(user, sid)}

    @app.get("/api/h/servers/{sid}/backups/{bid}/download")
    def backup_download(sid: int, bid: str, user=Depends(me)):
        return FileResponse(host.backup_file(user, sid, bid), filename=f"backup-{bid}.zip", media_type="application/zip")

    @app.delete("/api/h/servers/{sid}/backups/{bid}")
    def backup_delete(sid: int, bid: str, user=Depends(me)):
        host.backup_delete(user, sid, bid)
        return {"backups": host.backups(user, sid)}

    @app.get("/api/h/overview")
    def overview(user=Depends(me)):
        return host.overview(user)

    @app.get("/api/h/customers")
    def customers(user=Depends(me)):
        return {"customers": host.customers(user)}

    @app.post("/api/h/customers/{uid}/suspend")
    def suspend(uid: int, body: OnOff, user=Depends(me)):
        host.suspend(user, uid, body.on)
        return {"customers": host.customers(user)}
