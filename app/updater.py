"""Checks GitHub for a newer version and installs it only when the owner asks."""
import hashlib, json, os, re, shutil, subprocess, sys, time
from pathlib import Path, PurePosixPath
import aiohttp
from actions import Problem

REPO = "HelionQc/Helion-Command"
BASE = f"https://raw.githubusercontent.com/{REPO}/main/"
TYPES = {".py", ".html", ".txt", ".png", ".ico", ".woff2", ".webp"}
APP = Path(__file__).resolve().parent
DATA = APP.parent / "data"


def number_of(version):
    if not re.fullmatch(r"\d{1,4}(\.\d{1,4}){1,2}", str(version)):
        raise Problem("The update page has a version number I can't read.")
    return tuple(int(x) for x in version.split("."))


def check_list(info):
    """Only accept a complete list of ordinary files that belong inside the app folder."""
    number_of(info["version"])
    files = info["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= 100:
        raise Problem("The update list is not complete.")
    for f in files:
        p = PurePosixPath(str(f["path"]))
        if not re.fullmatch(r"[\w-][\w.-]*(/[\w-][\w.-]*)*", str(f["path"])) or p.suffix not in TYPES or not re.fullmatch(r"[0-9a-f]{64}", str(f["sha256"])) or not 0 < int(f["size"]) < 5_000_000:
            raise Problem("The update list contains something that does not belong there. Nothing was installed.")
    if "main.py" not in {f["path"] for f in files}:
        raise Problem("The update list is not complete.")
    return info


def restore():
    """Put the files from before the last update back. Returns True when there was something to put back."""
    mark = DATA / "update-pending.json"
    if not mark.exists():
        return False
    old = json.loads(mark.read_text("utf-8"))
    for name in old["files"]:
        kept, now = DATA / "before-update" / name, APP / name
        if kept.exists():
            shutil.copyfile(kept, now)
        elif now.exists():
            now.unlink()
    mark.unlink()
    (DATA / "update-failed.txt").write_text(old["to"], "utf-8")
    return True


class Updater:
    def __init__(self, version):
        self.version, self.info, self.checked, self.busy = version, None, 0, False

    async def _get(self, web, path, limit):
        async with web.get(BASE + path, params={"t": str(int(time.time()))}) as r:
            if r.status == 404:
                raise Problem("The update page on GitHub is not ready yet.")
            if r.status != 200:
                raise Problem("GitHub did not answer properly. Try again in a few minutes.")
            data = b""
            async for part in r.content.iter_chunked(65536):
                data += part
                if len(data) > limit:
                    raise Problem("The update file is too big. Nothing was installed.")
            return data

    async def check(self):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as web:
                info = check_list(json.loads(await self._get(web, "update.json", 200_000)))
        except (aiohttp.ClientError, OSError, TimeoutError):
            raise Problem("I can't reach GitHub right now. Check the internet connection.")
        except (ValueError, KeyError, TypeError):
            raise Problem("The update page on GitHub can't be read.")
        self.info, self.checked = info, time.time()
        return self.view()

    def view(self):
        i = self.info
        failed = DATA / "update-failed.txt"
        new = bool(i) and number_of(i["version"]) > number_of(self.version)
        return {"checked": self.checked, "new": i["version"] if new else None, "notes": [str(n)[:300] for n in (i.get("notes") or [])][:12] if new else [],
                "failed": failed.read_text("utf-8") if failed.exists() else None}

    async def install(self):
        if self.busy:
            raise Problem("The update is already being installed.")
        self.busy = True
        try:
            if not (await self.check())["new"]:
                raise Problem("You already have the newest version.")
            await self._install(self.info)
        except (aiohttp.ClientError, TimeoutError):
            raise Problem("The download was interrupted. Nothing was installed. Try again.")
        except OSError as e:
            print("Update problem:", e)
            raise Problem("Windows did not allow the files to be written. Nothing was changed.")
        finally:
            self.busy = False

    async def _install(self, info):
        got = {}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as web:
            for f in info["files"]:
                data = await self._get(web, "app/" + f["path"], 5_000_000)
                if len(data) != f["size"] or hashlib.sha256(data).hexdigest() != f["sha256"]:
                    raise Problem("A downloaded file was not complete, or GitHub is still publishing. Nothing was installed. Try again in 5 minutes.")
                if f["path"].endswith(".py"):
                    try:
                        compile(data, f["path"], "exec")
                    except (SyntaxError, ValueError):
                        raise Problem("The update has a mistake in it. Nothing was installed.")
                got[f["path"]] = data
        needs = got.get("requirements.txt")
        if needs is not None and needs.split() != (APP / "requirements.txt").read_bytes().split():
            raise Problem("This update needs the full download. Ask Claude for the new zip.")
        keep = DATA / "before-update"
        shutil.rmtree(keep, ignore_errors=True)
        for name in got:
            if (APP / name).exists():
                (keep / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(APP / name, keep / name)
        (DATA / "update-failed.txt").unlink(missing_ok=True)
        (DATA / "update-pending.json").write_text(json.dumps({"from": self.version, "to": info["version"], "files": list(got)}), "utf-8")
        try:
            for name, data in got.items():
                (APP / name).parent.mkdir(parents=True, exist_ok=True)
                tmp = APP / (name + ".new")
                tmp.write_bytes(data)
                os.replace(tmp, APP / name)
        except OSError:
            restore()
            raise


def healthy():
    """The new version has been running fine for a while: forget the way back."""
    (DATA / "update-pending.json").unlink(missing_ok=True)
