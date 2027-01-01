"""The jobs the bot does by itself. All of them start switched off."""
import asyncio, csv, datetime as dt, io, re, sys, time
from collections import defaultdict, deque
import aiohttp, discord

INVITE = re.compile(r"(?:discord\.gg|discord(?:app)?\.com/invite)/[\w-]+", re.I)
NO_PING = discord.AllowedMentions.none()


async def running_programs():
    if sys.platform == "win32":
        p = await asyncio.create_subprocess_exec("tasklist", "/FO", "CSV", "/NH", stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.DEVNULL, creationflags=0x08000000)
        out, _ = await p.communicate()
        if p.returncode:
            return None
        return [row[0].lower() for row in csv.reader(io.StringIO(out.decode(errors="replace"))) if row]
    return None  # only Windows is supported for this one


class Automations:
    def __init__(self, store, actions, life, gw2=None):
        self.store, self.actions, self.life, self.gw2 = store, actions, life, gw2
        self.recent = defaultdict(deque)
        self.state = {}      # guild -> confirmed on/off of the watched program
        self.maybe = {}

    def _channel(self, guild, cfg):
        return guild.get_channel(int(cfg["channel"])) if str(cfg.get("channel") or "").isdigit() else None

    async def _post(self, guild, ch, text, mentions=NO_PING):
        try:
            await ch.send(text[:2000], allowed_mentions=mentions)
            return True
        except discord.HTTPException:
            self.store.log(guild.id, "Automation", f"Could not post in #{ch.name}. Check my permissions there.", ok=False)
            return False

    async def joined(self, member):
        guild, autos = member.guild, self.store.autos(member.guild.id)
        if autos["autorole"]["on"] and not member.bot and str(autos["autorole"]["role"]).isdigit():
            role = guild.get_role(int(autos["autorole"]["role"]))
            if role:
                try:
                    await member.add_roles(role, reason="Auto role")
                    self.store.log(guild.id, "Automation", f"Gave {role.name} to {member.display_name}")
                except discord.HTTPException:
                    self.store.log(guild.id, "Automation", f"Could not give {role.name}. Drag my role above it.", ok=False)
        cfg = autos["welcome"]
        ch = self._channel(guild, cfg) if cfg["on"] and not member.bot else None
        if ch:
            text = cfg["text"]
            for k, val in {"{mention}": member.mention, "{name}": discord.utils.escape_markdown(member.display_name),
                           "{server}": guild.name, "{count}": str(guild.member_count)}.items():
                text = text.replace(k, val)
            await self._post(guild, ch, text, discord.AllowedMentions(everyone=False, roles=False, users=[member]))

    async def message(self, msg):
        if msg.guild is None or msg.author.bot or not isinstance(msg.author, discord.Member):
            return
        cfg = self.store.autos(msg.guild.id)["spam"]
        if not cfg["on"] or msg.author.guild_permissions.manage_messages:
            return
        if cfg["block_invites"] and INVITE.search(msg.content or ""):
            try:
                await msg.delete()
                self.store.log(msg.guild.id, "Spam filter", f"Deleted an invite link from {msg.author.display_name}")
            except discord.HTTPException:
                self.store.log(msg.guild.id, "Spam filter", "Could not delete an invite link. Check my permissions.", ok=False)
            return
        key, now = (msg.guild.id, msg.author.id), time.monotonic()
        q = self.recent[key]
        q.append((now, msg))
        while q and now - q[0][0] > cfg["seconds"]:
            q.popleft()
        if len(q) < cfg["messages"]:
            return
        bad = [m for _, m in q]
        del self.recent[key]
        name, minutes = msg.author.display_name, cfg["timeout_minutes"]
        try:
            await msg.author.timeout(dt.timedelta(minutes=minutes), reason="Spam filter")
            for m in bad:
                try:
                    await m.delete()
                except discord.NotFound:
                    pass
            text = f"Timed out {name} for {minutes} min and removed {len(bad)} messages"
            self.store.log(msg.guild.id, "Spam filter", text)
            await self.actions.mirror(msg.guild, "Spam filter", text)
        except discord.HTTPException:
            self.store.log(msg.guild.id, "Spam filter", f"Could not act on {name}. My role may be too low.", ok=False)

    async def posts(self, guild, now):
        cfg = self.store.autos(guild.id)["schedule"]
        if not cfg["on"]:
            return
        for p in cfg["posts"]:
            if not p.get("on", True) or now.weekday() not in p["days"]:
                continue
            h, m = map(int, p["time"].split(":"))
            late = (now - now.replace(hour=h, minute=m, second=0, microsecond=0)).total_seconds()
            today = now.date().isoformat()
            if 0 <= late < 300 and p.get("last") != today:
                p["last"] = today  # saved first, so a crash can never post twice
                self.store.save()
                ch = self._channel(guild, p)
                text = ("@everyone " if p.get("ping") else "") + p["text"]
                if ch and await self._post(guild, ch, text, discord.AllowedMentions(everyone=bool(p.get("ping")), roles=False, users=True)):
                    self.store.log(guild.id, "Automation", f"Scheduled post sent in #{ch.name}")

    async def program(self, guild, names):
        cfg = self.store.autos(guild.id)["program"]
        if not cfg["on"] or not cfg["match"].strip() or names is None:
            self.state.pop(guild.id, None)
            return
        up = any(cfg["match"].strip().lower() in n for n in names)
        key = (cfg["match"], up)
        old = self.state.get(guild.id)
        if old is None or old[0] != cfg["match"]:
            self.state[guild.id] = key
        elif old[1] == up:
            self.maybe.pop(guild.id, None)
        elif self.maybe.get(guild.id) != key:
            self.maybe[guild.id] = key  # wait for a second look before telling anyone
        else:
            self.state[guild.id] = key
            self.maybe.pop(guild.id)
            ch = self._channel(guild, cfg)
            text = f"🟢 **{cfg['label']}** is online." if up else f"🔴 **{cfg['label']}** is offline."
            if ch and await self._post(guild, ch, text):
                self.store.log(guild.id, "Automation", f"{cfg['label']} is {'online' if up else 'offline'}")

    async def github(self, guild, commits):
        cfg = self.store.autos(guild.id)["github"]
        if not commits:
            return
        key = f"{guild.id}:{cfg['repo'].lower()}"
        seen = self.store.config["seen"].get(key)
        self.store.config["seen"][key] = commits[0]["sha"]
        if seen == commits[0]["sha"]:
            return
        self.store.save()
        shas = [c["sha"] for c in commits]
        if seen is None or seen not in shas:
            return  # first look, or history was rewritten: stay quiet
        new = commits[:shas.index(seen)]
        ch = self._channel(guild, cfg)
        lines = [f"• {discord.utils.escape_markdown(c['commit']['message'].splitlines()[0][:150])}" for c in reversed(new[:10]) if c["commit"]["message"].strip()]
        if ch and await self._post(guild, ch, f"📦 **{cfg['repo']}** was updated\n" + "\n".join(lines) + f"\n<https://github.com/{cfg['repo']}>"):
            self.store.log(guild.id, "Automation", f"Posted an update of {cfg['repo']}")

    async def loop(self, client):
        ticks = 0
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as web:
            while True:
                try:
                    if client.is_ready():
                        if self.gw2:
                            await self.gw2.refresh()
                            await self.gw2.refresh_timers()
                        names = await running_programs() if any(self.store.autos(g.id)["program"]["on"] for g in client.guilds) else None
                        commits = {}
                        for g in client.guilds:
                            await self.posts(g, dt.datetime.now())
                            await self.life.tick(g, dt.datetime.now())
                            if self.gw2:
                                await self.gw2.tick(g, self.store.autos(g.id), dt.datetime.now())
                                await self.gw2.links.tick(g)
                                await self.gw2.lock_tick(g, self.store.autos(g.id), dt.datetime.now())
                            await self.program(g, names)
                            gh = self.store.autos(g.id)["github"]
                            if ticks % 20 == 0 and gh["on"] and re.fullmatch(r"[\w.-]+/[\w.-]+", gh["repo"]):
                                if gh["repo"] not in commits:
                                    async with web.get(f"https://api.github.com/repos/{gh['repo']}/commits?per_page=30") as r:
                                        commits[gh["repo"]] = await r.json() if r.status == 200 else None
                                await self.github(g, commits[gh["repo"]])
                        ticks += 1
                        for k in [k for k, q in self.recent.items() if not q or time.monotonic() - q[-1][0] > 120]:
                            del self.recent[k]
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # one bad minute must not stop the automations
                    print("Automation problem:", type(e).__name__, e)
                await asyncio.sleep(15)
