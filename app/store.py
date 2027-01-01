"""Everything the bot remembers, kept in the data folder next to the app."""
import json, os, time, copy
from pathlib import Path

DEFAULT_AUTO = {
    "welcome": {"on": False, "channel": "", "text": "Welcome {mention} to {server}! You are member number {count}."},
    "autorole": {"on": False, "role": ""},
    "spam": {"on": False, "messages": 6, "seconds": 5, "timeout_minutes": 10, "block_invites": True},
    "schedule": {"on": False, "posts": []},
    "program": {"on": False, "channel": "", "label": "Palworld server", "match": "PalServer-Win64"},
    "github": {"on": False, "channel": "", "repo": "HelionQc/SecondScreenMeter"},
    "log": {"on": False, "channel": ""},
    "raids": {"on": False, "channel": "", "voice": "", "report": "", "roles": ["Stability", "Healer", "Strips", "Damage"], "remind": 30,
              "post_hours": 48, "min_minutes": 15, "weekly": [], "posted": []},
    "wvw": {"on": False, "channel": "", "daily": True, "time": "19:00", "reset": 60, "last": "", "warned": 0},
    "lock": {"on": False, "channel": "", "role": "", "target": "", "note": "", "steps": [168, 72, 24, 8, 2]},
    "accounts": {"on": False, "channel": "", "rules": [], "remove": True, "code": True},
    "recruits": {"on": False, "channel": "", "role": "", "trial_days": 14},
}


class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.config = self._read("config.json", {"token": "", "servers": {}, "seen": {}})
        self.activity = self._read("activity.json", [])
        self.guilds = self._read("guild.json", {})
        self.links = self._read("links.json", {})

    def _read(self, name, default):
        path = self.folder / name
        for p in (path, self.folder / (name + ".bak")):
            try:
                data = json.loads(p.read_text("utf-8"))
                if isinstance(data, type(default)):
                    return {**default, **data} if isinstance(default, dict) else data
            except (OSError, ValueError):
                continue
        return default

    def _write(self, name, data):
        path, tmp = self.folder / name, self.folder / (name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), "utf-8")
        if path.exists():
            os.replace(path, self.folder / (name + ".bak"))
        os.replace(tmp, path)

    def save(self):
        self._write("config.json", self.config)

    def save_links(self):
        self._write("links.json", self.links)

    def save_guilds(self):
        self._write("guild.json", self.guilds)

    def keep_copy(self, version):
        """One untouched copy of the settings before a new version first uses them."""
        if self.config.get("version") != version:
            old, copy_to = self.folder / "config.json", self.folder / f"config-before-{version}.json"
            if old.exists() and not copy_to.exists():
                copy_to.write_bytes(old.read_bytes())
            self.config["version"] = version
            self.save()

    def autos(self, guild_id):
        mine = self.config["servers"].setdefault(str(guild_id), {})
        for key, default in DEFAULT_AUTO.items():
            mine[key] = {**copy.deepcopy(default), **mine.get(key, {})}
        return mine

    def log(self, guild_id, who, text, ok=True):
        self.activity.insert(0, {"t": int(time.time()), "guild": str(guild_id), "who": who, "text": text, "ok": ok})
        del self.activity[500:]
        self._write("activity.json", self.activity)
