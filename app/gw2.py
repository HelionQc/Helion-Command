"""Guild Wars 2: the WvW matchup, reports for Discord and the guild roster. Only reads, never changes anything in the game."""
import asyncio, datetime as dt, re, time, unicodedata
import aiohttp, discord
from actions import Problem
from vault import hide, show, works

API = "https://api.guildwars2.com/v2/"
SCHEMA = "2024-07-20T01:00:00.000Z"
TEAMS = {11001: "Moogooloo", 11002: "Rall's Rest", 11003: "Domain of Torment", 11004: "Yohlon Haven", 11005: "Tombs of Drascir",
         11006: "Hall of Judgment", 11007: "Throne of Balthazar", 11008: "Dwayna's Temple", 11009: "Abaddon's Prison",
         11010: "Cathedral of Blood", 11011: "Lutgardis Conservatory", 11012: "Mosswood",
         12001: "Skrittsburgh", 12002: "Fortune's Vale", 12003: "Silent Woods", 12004: "Ettin's Back", 12005: "Domain of Anguish",
         12006: "Palawadan", 12007: "Bloodstone Gulch", 12008: "Frost Citadel", 12009: "Dragrimmar", 12010: "Grenth's Door",
         12011: "Mirror of Lyssa", 12012: "Melandru's Dome", 12013: "Kormir's Library", 12014: "Great House Aviary", 12015: "Bava Nisos"}
COLORS = {"red": ("🔴", 0xE0503C), "blue": ("🔵", 0x4A8BE0), "green": ("🟢", 0x4FB36A)}


class KeyProblem(Problem):
    """The key itself is refused, as opposed to the game being down."""


def simple(name):
    """Letters and digits only, for comparing names."""
    return "".join(c for c in unicodedata.normalize("NFKC", str(name)).casefold() if c.isalnum())


def when(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


class Gw2:
    def __init__(self, store):
        self.store = store
        self.match, self.problem, self.checked, self.roster, self.followed, self.timed = None, "", 0, None, 0, 0
        self.links, self.key_tried = None, 0
        self.seal_old()
        self.lock = asyncio.Lock()

    @property
    def cfg(self):
        mine = self.store.config.setdefault("gw2", {})
        for k, v in {"key": "", "team": 0, "account": "", "guild": "", "guilds": [], "perms": [], "owner": "", "key_at": 0, "key_ok": 0, "key_bad": 0, "follow": None, "timers": {}}.items():
            mine.setdefault(k, v)
        return mine

    async def get(self, path, key="", **params):
        head = {"Authorization": "Bearer " + key} if key else {}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25)) as web:
                async with web.get(API + path, params=params, headers=head, allow_redirects=False) as r:
                    if r.status in (200, 206):
                        return await r.json(content_type=None)
                    if r.status in (400, 401, 403) and key:
                        raise KeyProblem("Guild Wars 2 did not accept the key for that. It may be deleted, or missing a permission.")
                    if r.status == 404:
                        return None
                    raise Problem("The Guild Wars 2 servers are not answering properly right now. It will try again.")
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            raise Problem("I can't reach the Guild Wars 2 servers right now. It will try again.")

    # ---------- settings ----------
    def leader_key(self):
        """The leader key, readable only in memory. Keys saved before 0.18 had no mark in front."""
        text = self.cfg["key"]
        if not text.startswith(("win:", "raw:")):
            return text
        try:
            return show(text)
        except Exception:
            raise Problem("Windows could not read the saved Guild Wars 2 key. Paste it again on the Guild page.")

    async def check_key(self):
        """Ask the game if the leader key still works. One refusal can be a hiccup, three in a row is a dead key."""
        if not self.cfg["key"]:
            return
        self.key_tried = time.time()
        try:
            info = await self.get("tokeninfo", self.leader_key())
            self.cfg.update(key_ok=int(time.time()), key_bad=0, perms=list((info or {}).get("permissions") or self.cfg["perms"]))
        except KeyProblem:
            self.cfg["key_bad"] += 1
            raise
        finally:
            self.store.save()

    def set_owner(self, name):
        """The name to show for the person who gave the key. Only a label."""
        self.cfg["owner"] = " ".join(str(name).split())[:40]
        self.store.save()

    def seal_old(self):
        """Encrypt a key that an older version saved as plain text."""
        if self.cfg["key"] and not self.cfg["key"].startswith(("win:", "raw:")):
            self.cfg["key"] = hide(self.cfg["key"])
            self.store.save()

    async def set_key(self, key):
        key = key.strip()
        if not key:
            self.cfg.update(key="", owner="", key_at=0, key_ok=0, key_bad=0, account="", guild="", guilds=[], perms=[])
            self.roster = None
            return self.store.save()
        if not re.fullmatch(r"[0-9A-Fa-f-]{72}", key):
            raise Problem("That does not look like a Guild Wars 2 API key. It is 72 characters long.")
        info = await self.get("tokeninfo", key)
        perms = list((info or {}).get("permissions") or [])
        if "account" not in perms:
            raise Problem("Guild Wars 2 does not know that key.")
        acc = await self.get("account", key, v=SCHEMA)
        led = []
        for gid in acc.get("guild_leader") or []:
            g = await self.get("guild/" + gid)
            if g:
                led.append({"id": gid, "name": f"{g['name']} [{g['tag']}]"})
        team = int((acc.get("wvw") or {}).get("team_id") or 0)
        self.cfg.update(key=hide(key), key_at=int(time.time()), key_ok=int(time.time()), key_bad=0, account=acc["name"], perms=perms, guilds=led, guild=led[0]["id"] if len(led) == 1 else "")
        if team in TEAMS and not self.cfg["follow"]:
            self.cfg["team"] = team
        self.roster = None
        self.store.save()
        await self.refresh(True)

    async def choose(self, team=None, guild=None):
        if team is not None:
            if int(team) not in TEAMS:
                raise Problem("Pick your WvW team first.")
            self.cfg.update(team=int(team), follow=None)
            self.match = None
        if guild is not None:
            if guild not in {g["id"] for g in self.cfg["guilds"]}:
                raise Problem("Pick one of your guilds.")
            self.cfg["guild"], self.roster = guild, None
        self.store.save()
        if team is not None:
            await self.refresh(True)

    async def team_of(self, gid, regions=("na", "eu")):
        """Which WvW team a guild is on, from the list the game publishes. Returns (region, team) or (None, 0)."""
        for region in regions:
            team = int((await self.get("wvw/guilds/" + region) or {}).get(gid) or 0)
            if team in TEAMS:
                return region, team
        return None, 0

    async def follow(self, name):
        """Use the same team as another guild, and keep following it."""
        name = str(name).strip()[:100]
        if not name:
            raise Problem("Write the full name of the guild, exactly as in the game.")
        found = await self.get("guild/search", name=name)
        if not found:
            raise Problem(f"No guild is called exactly \"{name}\". Write the full name, not the tag, with any accents.")
        for gid in found[:5]:
            region, team = await self.team_of(gid)
            if team:
                g = await self.get("guild/" + gid)
                self.cfg.update(team=team, follow={"id": gid, "name": f"{g['name']} [{g['tag']}]", "region": region})
                self.match, self.followed = None, time.time()
                self.store.save()
                return await self.refresh(True)
        raise Problem(f"The guild \"{name}\" has no WvW team right now. Check the exact spelling, a similar name can be another guild.")

    # ---------- matchup ----------
    async def refresh(self, now=False):
        if self.cfg["key"] and time.time() - max(self.key_tried, self.cfg["key_ok"]) > 86400:
            try:
                await self.check_key()
            except Problem:
                pass
        if not self.cfg["team"] or (not now and time.time() - self.checked < 300):
            return
        async with self.lock:
            self.checked = time.time()
            try:
                lead = self.cfg["follow"]
                if lead and time.time() - self.followed > 1800:
                    self.followed = time.time()
                    _, team = await self.team_of(lead["id"], (lead["region"],))
                    if team and team != self.cfg["team"]:
                        self.cfg["team"] = team
                        self.store.save()
                if self.cfg["key"] and not lead and not now:  # teams are reshuffled every few weeks: follow the account
                    acc = await self.get("account", self.leader_key(), v=SCHEMA)
                    team = int(((acc or {}).get("wvw") or {}).get("team_id") or 0)
                    if team in TEAMS and team != self.cfg["team"]:
                        self.cfg["team"] = team
                        self.store.save()
                team = self.cfg["team"]
                region = "1" if team < 12000 else "2"
                found = None
                for m in await self.get("wvw/matches/overview", ids="all") or []:
                    if m["id"].startswith(region) and any(team in w for w in m["all_worlds"].values()):
                        found = m
                if not found:
                    self.match, self.problem = None, "The game has no matchup for your team right now. This is normal around reset."
                    return
                scores, stats = await asyncio.gather(self.get("wvw/matches/scores", id=found["id"]), self.get("wvw/matches/stats", id=found["id"]))
                sides = []
                for c in COLORS:
                    ids = found["all_worlds"][c]
                    k, d = stats["kills"][c], stats["deaths"][c]
                    sides.append({"color": c, "name": next((TEAMS[i] for i in ids if i in TEAMS), c.title()), "mine": team in ids, "vp": scores["victory_points"][c],
                                  "score": scores["scores"][c], "kills": k, "deaths": d, "kdr": round(k / max(1, d), 2)})
                sides.sort(key=lambda s: (-s["vp"], -s["score"]))
                last = scores["skirmishes"][-1] if scores.get("skirmishes") else None
                self.match = {"id": found["id"], "tier": int(found["id"].split("-")[1]), "region": "NA" if region == "1" else "EU", "start": when(found["start_time"]), "end": when(found["end_time"]),
                              "sides": sides, "skirmish": {"number": last["id"], "scores": last["scores"]} if last else None, "at": time.time()}
                self.problem = ""
            except Problem as e:
                self.problem = str(e)
            except (KeyError, TypeError, ValueError, IndexError) as e:
                print("GW2 data problem:", type(e).__name__, e)
                self.problem = "The game sent something I did not understand. It will try again."

    def embed(self):
        m = self.match
        if not m or time.time() - m["at"] > 3600:
            raise Problem(self.problem or "Pick your WvW team first, on the WvW page of the app.")
        mine = next(s for s in m["sides"] if s["mine"])
        e = discord.Embed(title=f"WvW matchup, {m['region']} tier {m['tier']}", color=COLORS[mine["color"]][1],
                          description=f"{mine['name']} is {['first', 'second', 'third'][m['sides'].index(mine)]}. Reset <t:{int(m['end'])}:R>.")
        for s in m["sides"]:
            now = f"\nThis skirmish: {m['skirmish']['scores'][s['color']]:,}" if m["skirmish"] else ""
            e.add_field(name=f"{COLORS[s['color']][0]} {s['name']}" + (" (us)" if s["mine"] else ""),
                        value=f"**{s['vp']:,}** victory points\nKDR **{s['kdr']:.2f}** ({s['kills']:,} / {s['deaths']:,}){now}")
        e.timestamp = dt.datetime.fromtimestamp(m["at"], dt.timezone.utc)
        return e

    async def tick(self, guild, autos, now):
        cfg = autos["wvw"]
        if not cfg["on"]:
            return
        ch = guild.get_channel(int(cfg["channel"])) if str(cfg["channel"]).isdigit() else None
        m = self.match
        if not ch or not m:
            return
        h, mi = map(int, cfg["time"].split(":"))
        late = (now - now.replace(hour=h, minute=mi, second=0, microsecond=0)).total_seconds()
        today = now.date().isoformat()
        jobs = []
        if cfg["daily"] and 0 <= late < 300 and cfg.get("last") != today:
            cfg["last"] = today
            jobs.append(("the war report", {"embed": self.embed}))
        left = m["end"] - now.timestamp()
        if cfg["reset"] and 0 < left <= cfg["reset"] * 60 and cfg.get("warned") != m["end"]:
            cfg["warned"] = m["end"]
            jobs.append(("the reset reminder", {"content": f"⚔️ **WvW reset <t:{int(m['end'])}:R>.** Current matchup: " + ", ".join(f"{COLORS[s['color']][0]} {s['name']} {s['vp']:,}" for s in m["sides"])}))
        if jobs:
            self.store.save()  # before posting, so it can never post twice
        for what, post in jobs:
            try:
                await ch.send(**{k: v() if callable(v) else v for k, v in post.items()}, allowed_mentions=discord.AllowedMentions.none())
                self.store.log(guild.id, "Automation", f"Posted {what} in #{ch.name}")
            except (discord.HTTPException, Problem):
                self.store.log(guild.id, "Automation", f"Could not post {what}", ok=False)

    # ---------- guild lock: choose the right WvW guild before the game locks the choice ----------
    async def refresh_timers(self):
        if time.time() - self.timed < 1800:
            return
        self.timed = time.time()
        try:
            lock, team = await asyncio.gather(self.get("wvw/timers/lockout"), self.get("wvw/timers/teamAssignment"))
            new = {r: {"lock": when(lock[r]), "team": when(team[r])} for r in ("na", "eu")}
            if new != self.cfg["timers"]:
                self.cfg["timers"] = new
                self.store.save()
        except Problem:
            pass  # the last known dates are kept
        except (KeyError, TypeError, ValueError) as e:
            print("GW2 timer problem:", type(e).__name__, e)

    def lock_dates(self):
        return self.cfg["timers"].get("eu" if self.cfg["team"] >= 12000 else "na") or {}

    def lock_open(self, now=None):
        return self.lock_dates().get("lock", 0) > (now or time.time())

    def lock_round(self, guild, target=""):
        """The confirmations for the coming lock. They start again for a new lock, and when the guild to pick changes."""
        box = self.store.guilds.setdefault(str(guild.id), {"raids": [], "recruits": {}})
        r, date = box.get("lock"), self.lock_dates().get("lock", 0)
        if not r or abs(date - r["date"]) > 4 * 86400:
            r = box["lock"] = {"date": date, "target": target, "sent": [], "checks": {}, "last": None, "armed": bool(r and r["armed"])}
        r["date"] = date
        if simple(target) != simple(r["target"]):
            r["checks"] = {}
        r["target"] = target
        return r

    def lock_people(self, guild, cfg, r):
        """Members with the chosen role who have not confirmed yet."""
        role = guild.get_role(int(cfg["role"])) if str(cfg["role"]).isdigit() else None
        if not role:
            return None, []
        return role, [m for m in guild.members if not m.bot and role in getattr(m, "roles", []) and str(m.id) not in r["checks"]]

    def lock_embed(self, cfg, r, title, sample=False):
        d = self.lock_dates()
        lock, team = int(d.get("lock") or time.time() + 7 * 86400), int(d.get("team") or time.time() + 11 * 86400)
        pick = f"Our pick for the next teams: **{discord.utils.escape_markdown(cfg['target'])}**" if cfg["target"] else "Make sure the guild you have selected for WvW is the right one."
        e = discord.Embed(title=title, color=0xFFB65C, description=f"{pick}\n\nThe game locks the choice <t:{lock}:R>, on <t:{lock}:F>. After that nobody can change it, and the new teams start <t:{team}:F>.\n\n"
                          "Open the WvW window in the game, look at your guild selection, then press the button below." + (f"\n\n{cfg['note']}" if cfg["note"] else ""))
        n = len(r["checks"])
        e.set_footer(text="This is only an example." if sample else f"{n} member{'s' * (n != 1)} confirmed")
        return e

    def lock_view(self, key):
        v = discord.ui.View(timeout=None)
        v.add_item(discord.ui.Button(label="I checked, I have the right guild", emoji="✅", style=discord.ButtonStyle.success, custom_id=f"hc:lock:{key}:ok"))
        return v

    async def lock_post(self, guild, ch, title="Check your WvW guild", sample=False):
        cfg = self.store.autos(guild.id)["lock"]
        r = self.lock_round(guild, cfg["target"])
        view = self.lock_view(0 if sample else int(r["date"]))
        role, left = (None, []) if sample else self.lock_people(guild, cfg, r)
        first = not r["checks"]
        pings, allow = [], discord.AllowedMentions.none()
        if role and (first or len(left) > 180):
            pings, allow = [role.mention], discord.AllowedMentions(roles=[role], users=False, everyone=False)
        elif left:  # later on, only the people who still have to check
            pings, allow = [" ".join(m.mention for m in left[i:i + 60]) for i in range(0, len(left), 60)], discord.AllowedMentions(users=True, roles=False, everyone=False)
        msg = await ch.send(content=pings[0] if pings else None, embed=self.lock_embed(cfg, r, title, sample), view=view, allowed_mentions=allow)
        view.stop()
        if sample:
            return
        old, r["last"] = r["last"], {"channel": str(ch.id), "message": str(msg.id), "title": title}
        self.store.save_guilds()
        for more in pings[1:]:
            await ch.send(more, allowed_mentions=allow)
        was = guild.get_channel(int(old["channel"])) if old else None
        if was:  # only the newest reminder keeps its button
            try:
                await was.get_partial_message(int(old["message"])).edit(view=None)
            except discord.HTTPException:
                pass

    async def lock_choice(self, guild, uid):
        """What the game says about a linked member's choice: (known, right, name of the selected guild)."""
        cfg, rec = self.store.autos(guild.id)["lock"], self.links.box(guild.id).get(uid) if self.links else None
        if not rec or not cfg["target"] or "wvw" not in rec["perms"] or rec["bad"]:
            return False, False, ""
        try:
            name, tag = await self.links.guild_name(rec["pick"])
        except Problem:
            return False, False, ""
        want = simple(re.sub(r"\s*\[[^\]]*\]$", "", cfg["target"])) or simple(cfg["target"])
        return True, bool(name) and want in (simple(name), simple(tag)), f"{name} [{tag}]" if name else ""

    async def lock_auto(self, guild, uid):
        """Tick linked members off by themselves when the game shows the right choice."""
        cfg = self.store.autos(guild.id)["lock"]
        if not cfg["on"] or not self.lock_open():
            return
        known, right, _ = await self.lock_choice(guild, uid)
        r, member = self.lock_round(guild, cfg["target"]), guild.get_member(int(uid))
        if known and member and right != (uid in r["checks"]):
            if right:
                r["checks"][uid] = {"name": member.display_name, "at": int(time.time())}
            else:
                del r["checks"][uid]
            self.store.save_guilds()

    async def lock_pressed(self, i, key):
        if key == "0":
            return await i.response.send_message("✅ The button works. This is only an example, so nothing was saved.", ephemeral=True)
        cfg = self.store.autos(i.guild.id)["lock"]
        r = self.lock_round(i.guild, cfg["target"])
        if not self.lock_open() or abs(int(key) - r["date"]) > 4 * 86400:
            raise Problem("This reminder is over, the choice is already locked.")
        uid = str(i.user.id)
        linked = bool(self.links and uid in self.links.box(i.guild.id) and cfg["target"])
        if linked:  # ask the game instead of trusting a click
            await i.response.defer()
            await self.links.recheck(i.guild, uid)
            known, right, now = await self.lock_choice(i.guild, uid)
            if known:
                r["checks"].pop(uid, None)
                if right:
                    r["checks"][uid] = {"name": i.user.display_name, "at": int(time.time())}
                self.store.save_guilds()
                await i.edit_original_response(embed=self.lock_embed(cfg, r, (r["last"] or {}).get("title", "Check your WvW guild")))
                return await i.followup.send(f"✅ The game confirms it: you have **{now}** selected. You are on the list." if right else
                                             f"⚠️ The game says you have **{now or 'no guild'}** selected, not **{cfg['target']}**. Change it in the WvW window, then press the button again. The game can need about 5 minutes to show a change.", ephemeral=True)
        if uid in r["checks"]:
            del r["checks"][uid]
            text = "Your check is removed. Press the button again once you have the right guild."
        else:
            r["checks"][uid] = {"name": i.user.display_name, "at": int(time.time())}
            text = "✅ Thank you, you are on the list. Pressed by mistake? Press it again."
        self.store.save_guilds()
        await (i.edit_original_response if linked else i.response.edit_message)(embed=self.lock_embed(cfg, r, (r["last"] or {}).get("title", "Check your WvW guild")))
        await i.followup.send(text, ephemeral=True)

    async def lock_tick(self, guild, autos, now):
        cfg, ts = autos["lock"], now.timestamp()
        if not self.lock_open(ts):
            return
        r = self.lock_round(guild, cfg["target"])
        if not cfg["on"]:
            if r["armed"]:
                r["armed"] = False
                self.store.save_guilds()
            return
        due = [h for h in cfg["steps"] if ts >= r["date"] - h * 3600]
        if not r["armed"]:  # just switched on: wait for the next moment instead of posting an old one
            r["armed"], r["sent"] = True, sorted(set(r["sent"]) | set(due))
            return self.store.save_guilds()
        if not due or min(due) in r["sent"]:
            return
        step = min(due)  # when the PC was off, only the newest missed reminder is posted
        r["sent"] = sorted(set(r["sent"]) | set(due))
        self.store.save_guilds()  # before posting, so it can never post twice
        ch = guild.get_channel(int(cfg["channel"])) if str(cfg["channel"]).isdigit() else None
        on_time = ts - (r["date"] - step * 3600) < 1800
        title = {168: "One week left to check your WvW guild", 72: "3 days left to check your WvW guild", 24: "1 day left to check your WvW guild", 8: "8 hours left to check your WvW guild",
                 2: "Last call: 2 hours left to check your WvW guild"}.get(step) if on_time else None
        try:
            if not ch:
                raise Problem("the channel is gone")
            await self.lock_post(guild, ch, title or "Check your WvW guild")
            self.store.log(guild.id, "Automation", f"Posted the guild lock reminder in #{ch.name}")
        except (discord.HTTPException, Problem):
            self.store.log(guild.id, "Automation", "Could not post the guild lock reminder. Check my access to that channel.", ok=False)

    def lock_state(self, guild, cfg):
        d, now = self.lock_dates(), time.time()
        if not d:
            return {"lock": 0}
        r = self.lock_round(guild, cfg["target"])
        role, left = self.lock_people(guild, cfg, r)
        coming = [d["lock"] - h * 3600 for h in cfg["steps"] if d["lock"] - h * 3600 > now]
        return {"lock": d["lock"], "team": d["team"], "open": d["lock"] > now, "next": min(coming) if coming and cfg["on"] else 0, "checked": sorted((c["name"] for c in r["checks"].values()), key=str.lower),
                "role": role.name if role else "", "left": sorted((m.display_name for m in left), key=str.lower)}

    # ---------- roster ----------
    async def load_roster(self):
        c = self.cfg
        if not c["key"]:
            raise Problem("Add your Guild Wars 2 key first.")
        if "guilds" not in c["perms"]:
            raise Problem("Your key is missing the guilds permission. Make a new key with account and guilds ticked.")
        if not c["guild"]:
            raise Problem("Pick the guild first." if c["guilds"] else "The game only shows the roster to the guild leader, and this account does not lead a guild.")
        rows = await self.get(f"guild/{c['guild']}/members", self.leader_key())
        self.roster = {"at": time.time(), "members": [{"name": r["name"], "rank": r["rank"], "joined": (r.get("joined") or "")[:10]} for r in rows or []]}

    def compare(self, guild, links, role_id=""):
        """Match account names with Discord names. A guess stays a guess, so nothing is ever done with it automatically."""
        if not self.roster:
            return None
        people = [m for m in guild.members if not m.bot]
        by_id = {str(m.id): m for m in people}
        names = {str(m.id): {simple(n) for n in (m.display_name, m.name, getattr(m, "global_name", None) or "") if simple(n)} for m in people}
        found, missing, used = [], [], set()
        for r in self.roster["members"]:
            want, full = simple(r["name"].split(".")[0]), simple(r["name"])
            hit = links.get(r["name"]) if links.get(r["name"]) in by_id else None
            how = "linked"
            if not hit:
                exact = [i for i, ns in names.items() if want in ns or full in ns]
                near = [i for i, ns in names.items() if len(want) >= 4 and any(want in n or (len(n) >= 5 and n in want) for n in ns)]
                hit, how = (exact[0], "same name") if len(exact) == 1 else (near[0], "looks like") if not exact and len(near) == 1 else (None, "")
            if hit:
                used.add(hit)
                found.append({**r, "who": by_id[hit].display_name, "how": how})
            else:
                missing.append(r)
        role = guild.get_role(int(role_id)) if str(role_id).isdigit() else None
        extra = [m.display_name for m in people if role and role in getattr(m, "roles", []) and str(m.id) not in used]
        return {"at": self.roster["at"], "total": len(self.roster["members"]), "found": sorted(found, key=lambda r: r["name"].lower()),
                "missing": sorted(missing, key=lambda r: r["name"].lower()), "extra": sorted(extra, key=str.lower), "role": role.name if role else ""}

    def view(self):
        c = self.cfg
        return {"has_key": bool(c["key"]), "owner": c["owner"], "key_at": c["key_at"], "key_ok": c["key_ok"], "key_bad": c["key_bad"], "perms": c["perms"], "key_safe": c["key"].startswith("win:") if c["key"] else works(), "account": c["account"], "team": str(c["team"] or ""), "follow": (c["follow"] or {}).get("name", ""), "team_name": TEAMS.get(c["team"], ""), "guilds": c["guilds"], "guild": c["guild"],
                "roster_ok": "guilds" in c["perms"], "match": self.match, "problem": self.problem,
                "teams": [{"id": str(i), "label": ("NA: " if i < 12000 else "EU: ") + n} for i, n in sorted(TEAMS.items(), key=lambda t: (t[0] > 12000, t[1]))]}
