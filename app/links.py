"""Members link their own Guild Wars 2 account, and get roles from what the game says about it."""
import base64, hashlib, hmac, os, re, secrets, time
import discord
from actions import Problem
from gw2 import KeyProblem, SCHEMA, TEAMS, simple

KINDS = {"guild": "is in the guild", "pick": "selected for WvW the guild", "team": "is on our WvW team", "rank": "has WvW rank"}
STAFF = ("administrator", "manage_guild", "manage_roles", "manage_channels", "manage_messages", "ban_members", "kick_members", "moderate_members", "manage_webhooks")
PAGE = "https://account.arena.net/applications"


def _dpapi(data, lock):
    """Windows encryption tied to this Windows account."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]
    buf = ctypes.create_string_buffer(data, len(data))
    src, out = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), Blob()
    work = ctypes.windll.crypt32.CryptProtectData if lock else ctypes.windll.crypt32.CryptUnprotectData
    if not work(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(out)):
        raise OSError("Windows could not protect the key")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(out.data, ctypes.c_void_p))


def hide(key):
    if os.name == "nt":
        try:
            sealed = "win:" + base64.b64encode(_dpapi(key.encode(), True)).decode()
            if show(sealed) == key:
                return sealed
        except Exception as e:  # never lose a link over this, the folder is private anyway
            print("Key protection problem:", type(e).__name__)
            pass
    return "raw:" + key


def show(text):
    return _dpapi(base64.b64decode(text[4:]), False).decode() if text.startswith("win:") else text[4:]


class PasteKey(discord.ui.Modal, title="Link your Guild Wars 2 account"):
    key = discord.ui.TextInput(label="API key", placeholder="Only you and the bot see this", min_length=60, max_length=90)

    def __init__(self, links):
        super().__init__(timeout=600)
        self.links = links

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            text = "✅ " + await self.links.link(i.guild, i.user, str(self.key))
        except Problem as e:
            text = f"⚠️ {e}"
        await i.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


class Links:
    def __init__(self, store, gw2):
        self.store, self.gw2, self.names = store, gw2, {}
        gw2.links = self

    def box(self, gid):
        return self.store.links.setdefault(str(gid), {})

    def cfg(self, guild):
        return self.store.autos(guild.id)["accounts"]

    def code(self, uid):
        secret = self.store.config.setdefault("link_secret", "")
        if not secret:
            secret = self.store.config["link_secret"] = secrets.token_hex(16)
            self.store.save()
        return "DOL-" + str(int(hmac.new(secret.encode(), str(uid).encode(), hashlib.sha256).hexdigest(), 16) % 9000 + 1000)

    async def guild_name(self, gid):
        if gid and gid not in self.names:
            g = await self.gw2.get("guild/" + gid)
            self.names[gid] = (g["name"], g["tag"]) if g else ("", "")
        return self.names.get(gid, ("", ""))

    # ---------- rules ----------
    async def resolve(self, guild, rules):
        """Check the rules before they are saved, and find the real guild behind each name."""
        out = []
        for r in rules[:12]:
            kind, role = r["kind"], guild.get_role(int(r["role"])) if str(r.get("role") or "").isdigit() else None
            if kind not in KINDS:
                raise Problem("I don't know that rule.")
            if role is None or role.is_default() or role.managed:
                raise Problem("Pick a role for every rule.")
            if role >= guild.me.top_role:
                raise Problem(f"{role.name} is above my role. In Server Settings > Roles, drag my role above it.")
            if any(getattr(getattr(role, "permissions", None), p, False) for p in STAFF):
                raise Problem(f"{role.name} has moderator powers. For safety I never give such a role automatically.")
            new = {"kind": kind, "role": str(role.id), "name": "", "id": ""}
            if kind in ("guild", "pick"):
                name = str(r.get("name") or "").strip()[:100]
                wanted = re.sub(r"\s*\[[^\]]*\]$", "", name)
                if not wanted:
                    raise Problem("Write the full name of the guild in every guild rule.")
                found = [r["id"]] if r.get("id") and r.get("name") == r.get("was") else await self.gw2.get("guild/search", name=wanted)
                if not found:
                    raise Problem(f"No guild is called exactly \"{wanted}\". Write the full name, not the tag, with any accents.")
                gid = found[0]
                for g in found[:5] if len(found) > 1 else []:  # prefer the one that plays WvW
                    if (await self.gw2.team_of(g))[1]:
                        gid = g
                        break
                n, tag = await self.guild_name(gid)
                new.update(id=gid, name=f"{n} [{tag}]")
            elif kind == "rank":
                if not str(r.get("name") or "").strip().isdigit() or not 1 <= int(r["name"]) <= 10000:
                    raise Problem("Write the WvW rank as a number between 1 and 10000.")
                new["name"] = str(int(r["name"]))
            out.append(new)
        return out

    def needs(self, guild):
        """The key permissions members have to tick, and no more than that."""
        kinds, lock = {r["kind"] for r in self.cfg(guild)["rules"]}, self.store.autos(guild.id)["lock"]
        return ["account"] + (["wvw"] if "pick" in kinds or (lock["on"] and lock["target"]) else []) + (["progression"] if "rank" in kinds else [])

    def fits(self, rule, rec):
        """True or False, or None when the key cannot tell."""
        if rule["kind"] == "guild":
            return rule["id"] in rec["guilds"]
        if rule["kind"] == "pick":
            return rec["pick"] == rule["id"] if "wvw" in rec["perms"] else None
        if rule["kind"] == "team":
            return rec["team"] == self.gw2.cfg["team"] if self.gw2.cfg["team"] and rec["team"] else None
        return rec["rank"] >= int(rule["name"]) if "progression" in rec["perms"] else None

    # ---------- reading an account ----------
    async def read(self, key):
        info = await self.gw2.get("tokeninfo", key)
        perms = list((info or {}).get("permissions") or [])
        acc = await self.gw2.get("account", key, v=SCHEMA)
        if "account" not in perms or not acc or not acc.get("name"):
            raise KeyProblem("Guild Wars 2 does not know that key.")
        wvw = acc.get("wvw") or {}
        pick = (await self.gw2.get("account/wvw", key) or {}).get("guild") or "" if "wvw" in perms else ""
        return {"account": acc["name"], "guilds": list(acc.get("guilds") or []), "team": int(wvw.get("team_id") or 0), "rank": int(wvw.get("rank") or acc.get("wvw_rank") or 0),
                "pick": pick, "perms": perms, "at": int(time.time()), "bad": 0}, str((info or {}).get("name") or "")

    async def link(self, guild, member, key):
        cfg = self.cfg(guild)
        if not cfg["on"]:
            raise Problem("Linking accounts is switched off right now.")
        key = key.strip()
        if not re.fullmatch(r"[0-9A-Fa-f-]{72}", key):
            raise Problem("That does not look like a Guild Wars 2 API key. Copy the whole key, it is 72 characters long.")
        rec, label = await self.read(key)
        if cfg["code"] and self.code(member.id).lower() not in label.lower():
            raise Problem(f"To prove the account is yours, the key must be named **{self.code(member.id)}**. Make a new key with that name and try again.")
        box = self.box(guild.id)
        if any(r["account"] == rec["account"] and u != str(member.id) for u, r in box.items()):
            raise Problem("That Guild Wars 2 account is already linked to someone else here. Ask an officer for help.")
        box[str(member.id)] = {**rec, "key": hide(key), "name": member.display_name}
        self.store.save_links()
        self.store.log(guild.id, "Accounts", f"{member.display_name} linked {rec['account']}")
        given, _ = await self.apply(guild, member)
        await self.gw2.lock_auto(guild, str(member.id))
        text = f"Linked to **{discord.utils.escape_markdown(rec['account'])}**."
        text += f" You got: {', '.join(given)}." if given else " You have all the roles that go with it." if any(self.fits(r, rec) for r in cfg["rules"]) else " The game says you are not in one of our guilds, so there is no role for now. I keep checking."
        extra = [p for p in rec["perms"] if p not in self.needs(guild)]
        missing = [p for p in self.needs(guild) if p not in rec["perms"]]
        if missing:
            text += f"\nYour key does not have **{', '.join(missing)}**, so I can't check everything. You can link again with a better key."
        elif extra:
            text += f"\nTip: your key allows more than I need ({', '.join(extra)}). A key with only **{', '.join(self.needs(guild))}** is enough."
        return text

    async def apply(self, guild, member):
        """Give and take the roles of the rules. Only for linked members, so nobody else ever loses a role."""
        cfg, rec = self.cfg(guild), self.box(guild.id).get(str(member.id))
        if not cfg["on"] or not rec:
            return [], []
        want, drop = {}, {}
        for r in cfg["rules"]:
            role = guild.get_role(int(r["role"]))
            if not role or role >= guild.me.top_role or any(getattr(getattr(role, "permissions", None), p, False) for p in STAFF):
                continue
            fit = self.fits(r, rec)
            (want if fit or fit is None and role in member.roles else drop)[role.id] = role
        add = [x for x in want.values() if x not in member.roles and any(self.fits(r, rec) for r in cfg["rules"] if r["role"] == str(x.id))]
        off = [x for i, x in drop.items() if i not in want and x in member.roles] if cfg["remove"] else []
        try:
            if add:
                await member.add_roles(*add, reason="Guild Wars 2 account")
            if off:
                await member.remove_roles(*off, reason="Guild Wars 2 account")
        except discord.HTTPException:
            self.store.log(guild.id, "Accounts", f"Could not change the roles of {member.display_name}. Drag my role above them.", ok=False)
            return [], []
        for verb, rows in (("Gave", add), ("Took", off)):
            if rows:
                self.store.log(guild.id, "Accounts", f"{verb} {', '.join(x.name for x in rows)} {'to' if verb == 'Gave' else 'from'} {member.display_name}")
        return [x.name for x in add], [x.name for x in off]

    async def recheck(self, guild, uid):
        """Look again at one account. An outage of the game never takes a role away."""
        rec, member = self.box(guild.id).get(uid), guild.get_member(int(uid))
        if not rec or not member:
            return
        try:
            new, _ = await self.read(show(rec["key"]))
            rec.update(new, name=member.display_name)
        except KeyProblem:
            rec.update(at=int(time.time()), bad=rec["bad"] + 1)
        except (Problem, OSError, ValueError):
            rec["wait"] = int(time.time()) + 3600  # the game is down: try again in an hour
            return
        self.store.save_links()
        if not rec["bad"]:
            await self.apply(guild, member)
            await self.gw2.lock_auto(guild, uid)

    async def unlink(self, guild, uid, member=None):
        rec = self.box(guild.id).pop(str(uid), None)
        if not rec:
            raise Problem("There is no linked account.")
        self.store.save_links()
        cfg = self.cfg(guild)
        roles = [x for r in cfg["rules"] if (x := guild.get_role(int(r["role"]))) and member and x in member.roles and x < guild.me.top_role]
        if roles and cfg["remove"] and cfg["on"]:
            try:
                await member.remove_roles(*roles, reason="Guild Wars 2 account unlinked")
            except discord.HTTPException:
                pass
        self.store.log(guild.id, "Accounts", f"{rec['name']} is no longer linked")
        return "Your account is unlinked and your key is deleted. You can also delete the key on the ArenaNet page."

    def left(self, member):
        if self.box(member.guild.id).pop(str(member.id), None):
            self.store.save_links()

    async def tick(self, guild):
        if not self.cfg(guild)["on"]:
            return
        left = self.gw2.lock_dates().get("lock", 0) - time.time()
        every = 2 * 3600 if 0 < left < 3 * 86400 and self.store.autos(guild.id)["lock"]["on"] else 12 * 3600
        old = sorted((r["at"], u) for u, r in self.box(guild.id).items() if time.time() - r["at"] > every and r.get("wait", 0) < time.time() and guild.get_member(int(u)))
        for _, uid in old[:2]:  # a few at a time, to be gentle with the game's servers
            await self.recheck(guild, uid)

    # ---------- Discord ----------
    async def panel(self, guild, ch):
        v = discord.ui.View(timeout=None)
        v.add_item(discord.ui.Button(label="Link my account", emoji="🔗", style=discord.ButtonStyle.primary, custom_id="hc:link:0:start"))
        v.add_item(discord.ui.Button(label="Unlink", style=discord.ButtonStyle.secondary, custom_id="hc:link:0:stop"))
        e = discord.Embed(title="Link your Guild Wars 2 account", color=0xFF5A36, description="Get your guild roles automatically. It takes a minute, and you need a Guild Wars 2 API key. Press the button and I show you how, only you can see it.\n\n"
                          "Never post your key in a channel.")
        await ch.send(embed=e, view=v, allowed_mentions=discord.AllowedMentions.none())
        v.stop()

    async def pressed(self, i, value):
        if value == "stop":
            return await i.response.send_message("✅ " + await self.unlink(i.guild, i.user.id, i.user), ephemeral=True)
        cfg = self.cfg(i.guild)
        if not cfg["on"]:
            raise Problem("Linking accounts is switched off right now.")
        if value == "paste":
            return await i.response.send_modal(PasteKey(self))
        need = self.needs(i.guild)
        name = f"Name it exactly **{self.code(i.user.id)}**, that proves the account is yours." if cfg["code"] else "Give it any name, like Discord."
        text = (f"**1.** Open the [ArenaNet applications page](<{PAGE}>) and press **New Key**.\n**2.** {name}\n**3.** Tick only **{', '.join(need)}** and create it.\n**4.** Copy the key and press the button below.\n\n"
                f"The key can only read, it can't change or trade anything. I keep it on the PC of the bot's owner, to look again from time to time. I read your account name, guilds and WvW team{', your selected WvW guild' if 'wvw' in need else ''}{' and WvW rank' if 'progression' in need else ''}. Press Unlink and it is deleted.")
        v = discord.ui.View(timeout=None)
        v.add_item(discord.ui.Button(label="Paste my key", style=discord.ButtonStyle.success, custom_id="hc:link:0:paste"))
        await i.response.send_message(text, view=v, ephemeral=True)
        v.stop()

    def view(self, guild):
        rows, cfg = [], self.cfg(guild)
        for u, r in self.box(guild.id).items():
            m = guild.get_member(int(u))
            if m:
                roles = {x.name for q in cfg["rules"] if self.fits(q, r) and (x := guild.get_role(int(q["role"])))}
                rows.append({"id": u, "name": m.display_name, "account": r["account"], "roles": sorted(roles), "at": r["at"], "bad": r["bad"] >= 3})
        return sorted(rows, key=lambda x: x["name"].lower())
