"""Guild Wars 2: the WvW matchup, reports for Discord and the guild roster. Only reads, never changes anything in the game."""
import asyncio, datetime as dt, re, time, unicodedata
import aiohttp, discord
from actions import Problem

API = "https://api.guildwars2.com/v2/"
SCHEMA = "2024-07-20T01:00:00.000Z"
TEAMS = {11001: "Moogooloo", 11002: "Rall's Rest", 11003: "Domain of Torment", 11004: "Yohlon Haven", 11005: "Tombs of Drascir",
         11006: "Hall of Judgment", 11007: "Throne of Balthazar", 11008: "Dwayna's Temple", 11009: "Abaddon's Prison",
         11010: "Cathedral of Blood", 11011: "Lutgardis Conservatory", 11012: "Mosswood",
         12001: "Skrittsburgh", 12002: "Fortune's Vale", 12003: "Silent Woods", 12004: "Ettin's Back", 12005: "Domain of Anguish",
         12006: "Palawadan", 12007: "Bloodstone Gulch", 12008: "Frost Citadel", 12009: "Dragrimmar", 12010: "Grenth's Door",
         12011: "Mirror of Lyssa", 12012: "Melandru's Dome", 12013: "Kormir's Library", 12014: "Great House Aviary", 12015: "Bava Nisos"}
COLORS = {"red": ("🔴", 0xE0503C), "blue": ("🔵", 0x4A8BE0), "green": ("🟢", 0x4FB36A)}


def simple(name):
    """Letters and digits only, for comparing names."""
    return "".join(c for c in unicodedata.normalize("NFKC", str(name)).casefold() if c.isalnum())


def when(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


class Gw2:
    def __init__(self, store):
        self.store = store
        self.match, self.problem, self.checked, self.roster, self.followed = None, "", 0, None, 0
        self.lock = asyncio.Lock()

    @property
    def cfg(self):
        mine = self.store.config.setdefault("gw2", {})
        for k, v in {"key": "", "team": 0, "account": "", "guild": "", "guilds": [], "perms": [], "follow": None}.items():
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
                        raise Problem("Guild Wars 2 did not accept the key for that. It may be deleted, or missing a permission.")
                    if r.status == 404:
                        return None
                    raise Problem("The Guild Wars 2 servers are not answering properly right now. It will try again.")
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            raise Problem("I can't reach the Guild Wars 2 servers right now. It will try again.")

    # ---------- settings ----------
    async def set_key(self, key):
        key = key.strip()
        if not key:
            self.cfg.update(key="", account="", guild="", guilds=[], perms=[])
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
        self.cfg.update(key=key, account=acc["name"], perms=perms, guilds=led, guild=led[0]["id"] if len(led) == 1 else "")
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
                    acc = await self.get("account", self.cfg["key"], v=SCHEMA)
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

    # ---------- roster ----------
    async def load_roster(self):
        c = self.cfg
        if not c["key"]:
            raise Problem("Add your Guild Wars 2 key first.")
        if "guilds" not in c["perms"]:
            raise Problem("Your key is missing the guilds permission. Make a new key with account and guilds ticked.")
        if not c["guild"]:
            raise Problem("Pick the guild first." if c["guilds"] else "The game only shows the roster to the guild leader, and this account does not lead a guild.")
        rows = await self.get(f"guild/{c['guild']}/members", c["key"])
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
        return {"has_key": bool(c["key"]), "account": c["account"], "team": str(c["team"] or ""), "follow": (c["follow"] or {}).get("name", ""), "team_name": TEAMS.get(c["team"], ""), "guilds": c["guilds"], "guild": c["guild"],
                "roster_ok": "guilds" in c["perms"], "match": self.match, "problem": self.problem,
                "teams": [{"id": str(i), "label": ("NA: " if i < 12000 else "EU: ") + n} for i, n in sorted(TEAMS.items(), key=lambda t: (t[0] > 12000, t[1]))]}
