"""Starts the bot and the control panel. Only this PC can open the panel."""
import asyncio, re, sys, time, webbrowser, subprocess, os, urllib.request
from pathlib import Path
from aiohttp import web
import discord
from actions import Actions, Actor, Problem, kind_of, number
from automations import Automations
from guildlife import GuildLife
from gw2 import Gw2
from links import Links
from bot import Manager, PERMS
from store import Store
import updater, words

VERSION, PORT = "0.20", 8420
HERE = Path(__file__).resolve().parent
OWNER = "You (app)"
STARTED, AGAIN = time.time(), 42  # AGAIN: exit code that means "start me again"


@web.middleware
async def guard(req, handler):
    """Refuse other websites and other computers, and turn problems into readable answers."""
    port = req.app["port"]
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    origin = req.headers.get("Origin")
    if req.host not in hosts or (origin and origin not in {"http://" + h for h in hosts}):
        return web.Response(status=403, text="Not allowed")
    if req.method != "GET" and req.headers.get("X-Panel") != "1":
        return web.Response(status=403, text="Not allowed")
    try:
        if req.method == "POST" and not req.path.startswith("/api/update/check"):
            req.app["used"][0] = time.time()
        r = await handler(req)
    except Problem as e:
        r = web.json_response({"error": str(e)}, status=400)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        print("Bad request:", type(e).__name__, e)
        r = web.json_response({"error": "Something in that request was not right. Nothing was done."}, status=400)
    r.headers.update({"Cache-Control": "no-store", "X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff"})
    return r


def startup(on=None):
    """Start with Windows, for this user only. Returns on/off, or None where it does not apply."""
    if os.name != "nt":
        return None
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as key:
        if on:
            hidden = Path(sys.executable).with_name("pythonw.exe")
            winreg.SetValueEx(key, "HelionCommand", 0, winreg.REG_SZ, f'"{hidden}" "{Path(__file__).resolve()}" --hidden --quiet')
        elif on is False:
            try:
                winreg.DeleteValue(key, "HelionCommand")
            except FileNotFoundError:
                pass
        try:
            return bool(winreg.QueryValueEx(key, "HelionCommand")[0])
        except FileNotFoundError:
            return False


def desktop_icon():
    """Put a shortcut with the emblem on this user's desktop."""
    if os.name != "nt":
        raise Problem("This only works on Windows.")
    script = ("$ErrorActionPreference='Stop'; $d=[Environment]::GetFolderPath('Desktop'); "
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Helion Command.lnk')); "
              "$s.TargetPath=$env:HC_EXE; $s.Arguments=$env:HC_ARGS; $s.WorkingDirectory=$env:HC_DIR; $s.IconLocation=$env:HC_ICON; "
              "$s.Description='Helion Command'; $s.Save()")
    values = {"HC_EXE": str(Path(sys.executable).with_name("pythonw.exe")), "HC_ARGS": f'"{Path(__file__).resolve()}" --hidden',
              "HC_DIR": str(HERE.parent), "HC_ICON": str(HERE / "web" / "files" / "icon.ico") + ",0"}
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env={**os.environ, **values},
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30, creationflags=0x08000000)
    except (OSError, subprocess.TimeoutExpired):
        done = None
    if done is None or done.returncode:
        raise Problem("Windows did not allow the desktop icon.")


def check_autos(guild, key, new, old):
    """Accept only settings that make sense."""
    out = dict(old)
    ids = {str(c.id) for c in guild.channels if kind_of(c) in ("text", "voice")}

    def chan(v, needed):
        v = str(v or "")
        if (v or needed) and v not in ids:
            raise Problem("Pick a channel before switching this on.")
        return v
    on = out["on"] = bool(new.get("on"))
    if "channel" in old:
        out["channel"] = chan(new.get("channel"), on)
    if key == "welcome":
        out["text"] = str(new["text"]).strip()[:1500]
        if on and not out["text"]:
            raise Problem("Write a welcome message first.")
    elif key == "autorole":
        out["role"] = str(new.get("role") or "")
        role = guild.get_role(int(out["role"])) if out["role"].isdigit() else None
        if on and (role is None or role.is_default() or role.managed):
            raise Problem("Pick a role before switching this on.")
        if on and role >= guild.me.top_role:
            raise Problem(f"{role.name} is above my role. In Server Settings > Roles, drag my role above it.")
    elif key == "spam":
        out["messages"] = number(new["messages"], 3, 50, "Messages")
        out["seconds"] = number(new["seconds"], 2, 60, "Seconds")
        out["timeout_minutes"] = number(new["timeout_minutes"], 1, 1440, "Timeout minutes")
        out["block_invites"] = bool(new["block_invites"])
    elif key == "schedule":
        posts = []
        for p in new["posts"][:50]:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(p["time"])):
                raise Problem("Give every scheduled post a time.")
            days = sorted({int(d) for d in p["days"] if 0 <= int(d) <= 6})
            text = str(p["text"]).strip()
            if not days or not text or len(text) > 1900:
                raise Problem("Every scheduled post needs a message and at least one day.")
            posts.append({"on": bool(p.get("on", True)), "channel": chan(p["channel"], True), "time": p["time"], "days": days,
                          "text": text, "ping": bool(p.get("ping")), "last": str(p.get("last") or "")})
        out["posts"] = posts
    elif key == "raids":
        kinds = {str(c.id): kind_of(c) for c in guild.channels}
        out["voice"], out["report"] = chan(new.get("voice"), False), chan(new.get("report"), False)
        if out["voice"] and kinds[out["voice"]] != "voice":
            raise Problem("The raid voice channel must be a voice channel.")
        out["roles"] = list(dict.fromkeys(str(r).strip()[:30] for r in new["roles"] if str(r).strip()))
        if not 1 <= len(out["roles"]) <= 5 or {"maybe", "no"} & {r.lower() for r in out["roles"]}:
            raise Problem("Write 1 to 5 sign-up choices. Maybe and Can't come are always added.")
        out["remind"] = number(new["remind"], 0, 1440, "Reminder minutes")
        out["post_hours"] = number(new["post_hours"], 1, 168, "Hours before")
        out["min_minutes"] = number(new["min_minutes"], 1, 240, "Minutes to count as present")
        out["weekly"] = []
        for w in new["weekly"][:14]:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(w["time"])):
                raise Problem("Give every weekly raid a time.")
            out["weekly"].append({"title": str(w["title"]).strip()[:200] or "Guild raid", "day": number(w["day"], 0, 6, "Day"), "time": w["time"],
                                  "minutes": number(w["minutes"], 15, 720, "Length in minutes"), "note": str(w.get("note") or "").strip()[:1000]})
    elif key == "accounts":
        out["remove"], out["code"], out["rules"] = bool(new.get("remove")), bool(new.get("code")), new["rules"]
        if on and not out["rules"]:
            raise Problem("Add at least one rule.")
    elif key == "lock":
        out["target"], out["note"] = str(new.get("target") or "").strip()[:100], str(new.get("note") or "").strip()[:600]
        out["role"] = str(new.get("role") or "")
        role = guild.get_role(int(out["role"])) if out["role"].isdigit() else None
        if out["role"] and (role is None or role.is_default()):
            raise Problem("Pick the role from the list.")
        out["steps"] = sorted({int(h) for h in new["steps"] if int(h) in (168, 72, 24, 8, 2)}, reverse=True)
        if on and not out["steps"]:
            raise Problem("Tick at least one reminder.")
    elif key == "wvw":
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(new["time"])):
            raise Problem("Pick a time for the daily report.")
        out["daily"], out["time"] = bool(new["daily"]), new["time"]
        out["reset"] = number(new["reset"], 0, 1440, "Minutes before reset")
    elif key == "recruits":
        out["trial_days"] = number(new["trial_days"], 1, 365, "Trial days")
        out["role"] = str(new.get("role") or "")
        role = guild.get_role(int(out["role"])) if out["role"].isdigit() else None
        if out["role"] and (role is None or role.is_default() or role.managed or role >= guild.me.top_role):
            raise Problem("I can't hand out that role. In Server Settings > Roles, drag my role above it.")
    elif key == "program":
        out["label"], out["match"] = str(new["label"]).strip()[:80] or "Server", str(new["match"]).strip()[:80]
        if on and len(out["match"]) < 3:
            raise Problem("Write the program name to watch.")
    elif key == "github":
        out["repo"] = re.sub(r"^https?://github\.com/|/$|\.git$", "", str(new["repo"]).strip())
        if on and not re.fullmatch(r"[\w.-]+/[\w.-]+", out["repo"]):
            raise Problem("Write the repository like this: HelionQc/SecondScreenMeter")
    return out


def build(store, actions, manager, port=PORT, gw2=None):
    gw2 = gw2 or Gw2(store)
    actions.gw2 = actions.life.gw2 = gw2
    links = gw2.links or Links(store, gw2)
    app = web.Application(middlewares=[guard], client_max_size=256 * 1024)
    app["port"], app["used"] = port, [0]
    me = Actor(OWNER)

    async def page(req):
        return web.FileResponse(HERE / "web" / "index.html")

    async def state(req):
        c, online = manager.client, manager.status == "online"
        out = {"app": "helion-command", "version": VERSION, "started": STARTED, "update": {**app["updater"].view(), "auto": bool(store.config.get("auto_update"))}, "gw2": gw2.view(), "startup": startup(), "status": manager.status, "problem": manager.problem, "guilds": [], "guild": None}
        if online:
            out["bot"] = c.user.name
            out["invite"] = discord.utils.oauth_url(c.user.id, permissions=PERMS, scopes=("bot", "applications.commands"))
            out["guilds"] = [{"id": str(g.id), "name": g.name} for g in sorted(c.guilds, key=lambda g: g.name.lower())]
            g = next((g for g in c.guilds if str(g.id) == req.query.get("guild")), c.guilds[0] if c.guilds else None)
            if g:
                missing = [n.replace("_", " ") for n, v in PERMS if v and not getattr(g.me.guild_permissions, n)]
                out["guild"] = {
                    "id": str(g.id), "name": g.name, "count": g.member_count, "missing": missing,
                    "channels": [{"id": str(ch.id), "name": ch.name, "kind": kind_of(ch)} for ch in sorted(g.channels, key=lambda x: (getattr(getattr(x, "category", None), "position", -1), x.position)) if kind_of(ch) != "hidden"],
                    "roles": [{"id": str(r.id), "name": r.name, "usable": not r.managed and r < g.me.top_role} for r in reversed(g.roles) if not r.is_default()],
                    "members": [{"id": str(m.id), "name": m.display_name, "user": m.name} for m in sorted(g.members, key=lambda m: m.display_name.lower()) if not m.bot][:5000],
                    "autos": store.autos(g.id), "life": actions.life.summary(g), "links": links.view(g), "lock": gw2.lock_state(g, store.autos(g.id)["lock"]), "hidden": sum(kind_of(c) == "hidden" for c in g.channels)}
                out["activity"] = [a for a in store.activity if a["guild"] == str(g.id)][:200]
        return web.json_response(out)

    async def token(req):
        t = str((await req.json()).get("token") or "").strip()
        if t and not re.fullmatch(r"[\w-]{20,}\.[\w-]{4,}\.[\w-]{20,}", t):
            raise Problem("That does not look like a bot token. Copy it from the Bot page, not the Application ID or the Public Key.")
        if t:
            store.config["token"] = t
            store.save()
        await manager.start()
        return web.json_response({"ok": True})

    async def act(req):
        b = await req.json()
        g = manager.guild(b["guild"])
        if b.get("confirm"):
            return web.json_response(await actions.confirm(g, b["confirm"], me))
        name, p = words.parse(g, str(b["text"])) if "text" in b else (b["action"], b["params"])
        return web.json_response(await actions.request(g, name, p, me))

    async def auto(req):
        b = await req.json()
        g = manager.guild(b["guild"])
        mine = store.autos(g.id)
        if b["key"] not in mine:
            raise Problem("I don't know that automation.")
        new = check_autos(g, b["key"], b["value"], mine[b["key"]])
        if b["key"] == "accounts":
            new["rules"] = await links.resolve(g, new["rules"])
        store.autos(g.id)[b["key"]] = new
        store.save()
        if b["key"] == "accounts":  # new rules count for everyone who is already linked
            for uid in list(links.box(g.id)):
                if m := g.get_member(int(uid)):
                    await links.apply(g, m)
        return web.json_response({"ok": True})

    async def gw2_set(req):
        b = await req.json()
        if "key" in b:
            await gw2.set_key(str(b["key"]))
            if b["key"] and b.get("owner"):
                gw2.set_owner(b["owner"])
        elif b.get("check"):
            await gw2.check_key()
        elif "owner" in b:
            gw2.set_owner(b["owner"])
        elif "follow" in b:
            await gw2.follow(b["follow"])
        else:
            await gw2.choose(b.get("team"), b.get("guild"))
        return web.json_response(gw2.view())

    async def gw2_roster(req):
        b = await req.json()
        g = manager.guild(b["guild"])
        box = actions.life.box(g.id)
        links = box.setdefault("links", {})
        if b.get("link"):
            if not any(r["name"] == b["link"] for r in (gw2.roster or {}).get("members", [])) or not (str(b["member"]).isdigit() and g.get_member(int(b["member"]))):
                raise Problem("Pick the member from the list.")
            links[b["link"]] = str(b["member"])
            store.save_guilds()
        if b.get("load"):
            await gw2.load_roster()
        return web.json_response({"roster": gw2.compare(g, links, b.get("role") or "")})

    async def recruit(req):
        b = await req.json()
        return web.json_response({"done": await actions.life.stage(manager.guild(b["guild"]), b["id"], b["stage"], me)})

    async def favicon(req):
        return web.FileResponse(HERE / "web" / "files" / "icon.ico")

    async def manifest(req):
        return web.json_response({"name": "Helion Command", "short_name": "Helion Command", "start_url": "/", "display": "standalone", "background_color": "#131011", "theme_color": "#131011",
                                  "icons": [{"src": f"/files/icon{n}.png", "sizes": s, "type": "image/png"} for n, s in (("-48", "48x48"), ("-192", "192x192"), ("-256", "256x256"))]},
                                 content_type="application/manifest+json")

    async def restart(req):
        asyncio.get_running_loop().call_later(0.5, app["restart"].set)
        return web.json_response({"ok": True})

    async def check_update(req):
        return web.json_response({**await app["updater"].check(), "auto": bool(store.config.get("auto_update"))})

    async def install_update(req):
        await app["updater"].install()
        return await restart(req)

    async def auto_update(req):
        store.config["auto_update"] = bool((await req.json())["on"])
        store.save()
        return web.json_response({"ok": True})

    async def update_when_quiet():
        """Only when the owner switched it on, no raid is running or close, and the app was not used for a while."""
        now = time.time()
        busy = any(r["state"] == "live" or (r["state"] == "open" and r["start"] - now < 1800) for b in store.guilds.values() for r in b.get("raids", []))
        if not store.config.get("auto_update") or busy or now - app["used"][0] < 900:
            return False
        if not (await app["updater"].check())["new"] or app["updater"].view()["failed"] == app["updater"].info["version"]:
            return False
        await app["updater"].install()
        store.log("", "Automation", "Installed an update")
        app["restart"].set()
        return True

    app["quiet"] = update_when_quiet

    async def stop(req):
        app["off"].append(True)
        return await restart(req)

    async def shortcut(req):
        await asyncio.to_thread(desktop_icon)
        return web.json_response({"ok": True})

    async def with_windows(req):
        try:
            return web.json_response({"on": startup(bool((await req.json())["on"]))})
        except OSError:
            raise Problem("Windows did not allow that change.")

    app.router.add_static("/files", HERE / "web" / "files")
    app["restart"], app["off"] = asyncio.Event(), []
    app["updater"] = updater.Updater(VERSION)
    app.add_routes([web.get("/favicon.ico", favicon), web.get("/manifest.json", manifest), web.post("/api/gw2", gw2_set), web.post("/api/gw2/roster", gw2_roster), web.post("/api/update/auto", auto_update), web.post("/api/update/check", check_update), web.post("/api/update/install", install_update), web.post("/api/restart", restart), web.post("/api/stop", stop), web.post("/api/shortcut", shortcut), web.post("/api/startup", with_windows), web.post("/api/recruit", recruit), web.get("/", page), web.get("/api/state", state), web.post("/api/token", token),
                    web.post("/api/act", act), web.post("/api/auto", auto)])
    return app


def open_panel():
    url = f"http://127.0.0.1:{PORT}/"
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        edge = Path(base or ".") / "Microsoft/Edge/Application/msedge.exe"
        if base and edge.exists():
            subprocess.Popen([str(edge), f"--app={url}", "--window-size=1240,860"])
            return
    webbrowser.open(url)


async def main():
    store = Store(HERE.parent / "data")
    store.keep_copy(VERSION)
    actions = Actions(store)
    life, gw2 = GuildLife(store, actions), Gw2(store)
    manager = Manager(store, actions, Automations(store, actions, life, gw2))
    app = build(store, actions, manager, gw2=gw2)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORT).start()
    await manager.start()
    print(f"\n  {time.strftime('%Y-%m-%d %H:%M')}  Helion Command {VERSION} is running." + ("" if "--hidden" in sys.argv else " Closing this window stops the bot."))
    if "--quiet" not in sys.argv:
        open_panel()
    asyncio.get_running_loop().call_later(45, updater.healthy)

    async def watch():
        while True:
            await asyncio.sleep(1800)
            try:
                await app["quiet"]()
            except Exception as e:  # no internet, or GitHub is busy: try again later
                print("Automatic update:", e)
    watching = asyncio.create_task(watch())
    try:
        await app["restart"].wait()
        print("  Turned off from the app." if app["off"] else "  Restarting...")
        return 0 if app["off"] else AGAIN
    finally:
        watching.cancel()
        await manager.stop()
        await runner.cleanup()


def already_running():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/state", timeout=2) as r:
            return b"helion-command" in r.read()
    except Exception:
        return False


def keep_running():
    """This small outer part stays open and starts the bot again when the app asks for it."""
    extra, hidden = sys.argv[1:], ["--hidden"] if "--hidden" in sys.argv else []
    while True:
        began = time.time()
        try:
            code = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--run", *extra]).returncode
        except KeyboardInterrupt:
            return 0
        if code not in (0, AGAIN) and time.time() - began < 60:
            try:
                if updater.restore():  # the new version does not start: go back to the one that did
                    extra = ["--quiet", *hidden]
                    continue
            except (OSError, ValueError, KeyError):
                pass
        if code != AGAIN and (code == 0 or time.time() - began < 60):
            if code and hidden and os.name == "nt":
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, "The bot could not start. Send Claude the file bot.log from the data folder.", "Helion Command", 0x10)
            return code
        extra = ["--quiet", *hidden]  # asked to restart, or it crashed after running fine


def go_hidden():
    """On Windows, hand over to a copy without the black window. Returns True when that copy was started."""
    quiet_python = Path(sys.executable).with_name("pythonw.exe")
    if os.name != "nt" or {"--hidden", "--window"} & set(sys.argv) or not quiet_python.exists():
        return False
    args = [a for a in sys.argv[1:] if a != "--run"]
    subprocess.Popen([str(quiet_python), str(Path(__file__).resolve()), *args, "--hidden"], cwd=str(HERE.parent), close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=0x00000008 | 0x00000200)  # detached, in its own group
    return True


def log_to_file():
    path = HERE.parent / "data" / "bot.log"
    path.parent.mkdir(exist_ok=True)
    big = path.exists() and path.stat().st_size > 1_000_000
    sys.stdout = sys.stderr = open(path, "w" if big else "a", encoding="utf-8", buffering=1)


if __name__ == "__main__":
    if "--run" not in sys.argv and already_running():
        print("Helion Command is already running. Opening its window.")
        open_panel()
        sys.exit(0)
    if go_hidden():
        sys.exit(0)
    if "--run" not in sys.argv:
        sys.exit(keep_running())
    if "--hidden" in sys.argv:
        log_to_file()
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        pass
    except OSError as e:
        print(f"\n  Helion Command could not start: {e}\n  Another program may be using port {PORT}.")
        sys.exit(1)
