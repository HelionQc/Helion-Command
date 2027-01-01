"""Guild tools: raid sign-ups, voice attendance and the recruit tracker."""
import datetime as dt, json, secrets, time
import discord
from actions import Actor, Problem

GOLD, GREEN, GREY = 0xE0B45C, 0x6FC79A, 0x6B7477
STAGES = {"new": "New", "interview": "Interview", "trial": "Trial", "accepted": "Accepted", "declined": "Declined", "left": "Left the server"}
safe = discord.utils.escape_markdown


def next_time(day, clock, now):
    """Next date for a weekday (0 = Monday) and HH:MM on this PC's clock."""
    h, m = map(int, clock.split(":"))
    t = (now + dt.timedelta(days=(day - now.weekday()) % 7)).replace(hour=h, minute=m, second=0, microsecond=0)
    return t if t > now else t + dt.timedelta(days=7)


class GuildLife:
    def __init__(self, store, actions):
        self.store, self.actions = store, actions
        actions.life = self

    def cfg(self, g, key):
        return self.store.autos(g.id)[key]

    def box(self, gid):
        return self.store.guilds.setdefault(str(gid), {"raids": [], "recruits": {}})

    def _ch(self, g, value):
        return g.get_channel(int(value)) if str(value or "").isdigit() else None

    def raid(self, gid, rid):
        return next((r for r in self.box(gid)["raids"] if r["id"] == rid), None)

    # ---------- raids ----------
    def picks(self, r, pick):
        return [s["name"] for s in r["signs"].values() if s["pick"] == pick]

    def coming(self, r):
        return {u: s for u, s in r["signs"].items() if s["pick"] not in ("maybe", "no")}

    def raid_embed(self, r):
        t = int(r["start"])
        state = {"open": "", "live": "**Happening now**\n", "done": "**Finished**\n", "cancelled": "**Cancelled**\n"}[r["state"]]
        e = discord.Embed(title=r["title"][:250], color={"open": GOLD, "live": GREEN}.get(r["state"], GREY),
                          description=f"{state}<t:{t}:F> (<t:{t}:R>)" + (f"\nVoice: <#{r['voice']}>" if r["voice"] else "") + (f"\n\n{r['note']}" if r["note"] else ""))

        def add(label, names, inline=True):
            text, left = "", len(names)
            for n in names:
                line = safe(n)[:60] + "\n"
                if len(text) + len(line) > 450:
                    text += f"and {left} more"
                    break
                text, left = text + line, left - 1
            e.add_field(name=f"{label} ({len(names)})", value=text or "\u2013", inline=inline)
        for role in r["roles"]:
            add(role, self.picks(r, role))
        add("Maybe", self.picks(r, "maybe"))
        add("Can't come", self.picks(r, "no"))
        e.set_footer(text=f"{len(self.coming(r))} coming. Press a button to sign up, press it again to take your name off.")
        return e

    def raid_view(self, r):
        v = discord.ui.View(timeout=None)
        for i, role in enumerate(r["roles"]):
            v.add_item(discord.ui.Button(label=role, style=discord.ButtonStyle.primary, custom_id=f"hc:raid:{r['id']}:{i}", row=0))
        v.add_item(discord.ui.Button(label="Maybe", style=discord.ButtonStyle.secondary, custom_id=f"hc:raid:{r['id']}:maybe", row=1))
        v.add_item(discord.ui.Button(label="Can't come", style=discord.ButtonStyle.secondary, custom_id=f"hc:raid:{r['id']}:no", row=1))
        return v

    async def new_raid(self, g, title, start, minutes, note="", weekly=""):
        cfg, ch = self.cfg(g, "raids"), self._ch(g, self.cfg(g, "raids")["channel"])
        if ch is None:
            raise Problem("Pick the sign-up channel first, on the Guild page under Raid settings.")
        r = {"id": secrets.token_hex(4), "title": title, "note": note, "start": start, "minutes": minutes, "channel": str(ch.id), "message": "",
             "voice": cfg["voice"], "report": cfg["report"], "roles": list(cfg["roles"]), "signs": {}, "seen": {}, "watched": 0,
             "state": "open", "reminded": False, "weekly": weekly}
        view = self.raid_view(r)
        msg = await ch.send(embed=self.raid_embed(r), view=view, allowed_mentions=discord.AllowedMentions.none())
        view.stop()
        r["message"] = str(msg.id)
        raids = self.box(g.id)["raids"]
        raids.append(r)
        del raids[:-80]
        self.store.save_guilds()
        return r

    async def refresh(self, g, r):
        ch = self._ch(g, r["channel"])
        if ch and r["message"]:
            try:
                await ch.get_partial_message(int(r["message"])).edit(embed=self.raid_embed(r), view=self.raid_view(r) if r["state"] in ("open", "live") else None)
            except discord.HTTPException:
                pass

    async def raids_tick(self, g, now):
        cfg, box, ts = self.cfg(g, "raids"), self.box(g.id), now.timestamp()
        if cfg["on"]:
            for w in cfg["weekly"]:
                start = next_time(w["day"], w["time"], now)
                key = f"{w['day']}-{w['time']}-{w['title']}-{start.date()}"
                if start.timestamp() - ts <= cfg["post_hours"] * 3600 and key not in cfg["posted"]:
                    cfg["posted"] = (cfg["posted"] + [key])[-60:]  # saved first, so it can never post twice
                    self.store.save()
                    try:
                        await self.new_raid(g, w["title"], start.timestamp(), w["minutes"], w.get("note", ""), key)
                        self.store.log(g.id, "Automation", f"Posted sign-ups for {w['title']}")
                    except (Problem, discord.HTTPException) as e:
                        self.store.log(g.id, "Automation", f"Could not post sign-ups for {w['title']}: {e}", ok=False)
        for r in box["raids"]:
            if r["state"] not in ("open", "live"):
                continue
            end = r["start"] + r["minutes"] * 60
            if not r["reminded"] and cfg["remind"] and r["start"] - cfg["remind"] * 60 <= ts < r["start"]:
                r["reminded"] = True
                self.store.save_guilds()
                ch, who = self._ch(g, r["channel"]), [f"<@{u}>" for u in self.coming(r)]
                if ch and who:
                    for i in range(0, len(who), 60):
                        try:
                            await ch.send((f"**{safe(r['title'])}** starts <t:{int(r['start'])}:R>. " if i == 0 else "") + " ".join(who[i:i + 60]),
                                          allowed_mentions=discord.AllowedMentions(users=True, everyone=False, roles=False))
                        except discord.HTTPException:
                            self.store.log(g.id, "Automation", "Could not send the raid reminder", ok=False)
                            break
            if r["start"] <= ts < end:
                if r["state"] == "open":
                    r["state"], r["tick"] = "live", ts
                    await self.refresh(g, r)
                step = ts - r.get("tick", ts)
                step = step if 0 < step <= 90 else 0  # the PC slept or the bot was off: don't guess
                r["tick"] = ts
                voice = self._ch(g, r["voice"])
                if voice:
                    r["watched"] += step
                    for m in voice.members:
                        if not m.bot:
                            s = r["seen"].setdefault(str(m.id), {"name": m.display_name, "sec": 0})
                            s["sec"] += step
                self.store.save_guilds()
            elif ts >= end:
                r["state"] = "done"
                self.store.save_guilds()
                await self.refresh(g, r)
                await self.report(g, r)

    def present(self, g, r):
        need = min(self.cfg(g, "raids")["min_minutes"] * 60, r["watched"] * 0.5)
        return {u: s for u, s in r["seen"].items() if s["sec"] > 0 and s["sec"] >= need}

    async def report(self, g, r):
        ch = self._ch(g, r["report"])
        if not ch or not r["voice"]:
            return
        if r["watched"] < 60:
            self.store.log(g.id, "Automation", f"No attendance for {r['title']}: the bot was not running during it", ok=False)
            return
        here = self.present(g, r)
        missing = [s["name"] for u, s in self.coming(r).items() if u not in here]
        extra = [s["name"] for u, s in here.items() if u not in self.coming(r)]
        rows = [f"{safe(s['name'])} ({round(s['sec'] / 60)} min)" for s in sorted(here.values(), key=lambda s: -s["sec"])]

        def block(names):
            text = ", ".join(names)
            return (text[:1000] + "…") if len(text) > 1000 else text or "\u2013"
        e = discord.Embed(title=f"Attendance: {r['title'][:230]}", color=GREEN, description=f"<t:{int(r['start'])}:F>")
        e.add_field(name=f"In voice ({len(here)})", value=block(rows), inline=False)
        e.add_field(name=f"Signed up but not seen ({len(missing)})", value=block([safe(n) for n in missing]), inline=False)
        e.add_field(name=f"Came without signing up ({len(extra)})", value=block([safe(n) for n in extra]), inline=False)
        if r["watched"] < r["minutes"] * 60 * 0.8:
            e.set_footer(text=f"The bot only watched {round(r['watched'] / 60)} of {r['minutes']} minutes.")
        try:
            await ch.send(embed=e, allowed_mentions=discord.AllowedMentions.none())
            self.store.log(g.id, "Automation", f"Attendance posted for {r['title']}: {len(here)} in voice")
        except discord.HTTPException:
            self.store.log(g.id, "Automation", "Could not post the attendance report. Check my access to that channel.", ok=False)

    def board(self, g, last=20):
        raids = [r for r in self.box(g.id)["raids"] if r["state"] == "done" and r["watched"] >= 60][-last:]
        count = {}
        for r in raids:
            for u, s in self.present(g, r).items():
                n = count.setdefault(u, [s["name"], 0])
                n[0], n[1] = s["name"], n[1] + 1
        return len(raids), sorted(({"id": u, "name": n, "raids": c} for u, (n, c) in count.items()), key=lambda x: (-x["raids"], x["name"].lower()))

    # ---------- recruits ----------
    def card(self, r):
        e = discord.Embed(title=f"Recruit: {r['name'][:200]}", color={"accepted": GREEN, "declined": GREY, "left": GREY}.get(r["stage"], GOLD),
                          description=f"<@{r['id']}>\nDiscord account made <t:{r['made']}:R>\nJoined <t:{r['joined']}:R>")
        e.add_field(name="Stage", value=STAGES[r["stage"]])
        e.add_field(name="Last change by", value=safe(r["by"]) or "\u2013")
        return e

    def card_view(self, r):
        if r["stage"] in ("accepted", "declined", "left"):
            return None
        v, S = discord.ui.View(timeout=None), discord.ButtonStyle
        for stage, label, style in (("interview", "Interview", S.secondary), ("trial", "Start trial", S.primary), ("accepted", "Accept", S.success), ("declined", "Decline", S.danger)):
            v.add_item(discord.ui.Button(label=label, style=style, custom_id=f"hc:rec:{r['id']}:{stage}", disabled=stage == r["stage"]))
        return v

    async def joined(self, m):
        cfg = self.cfg(m.guild, "recruits")
        ch = self._ch(m.guild, cfg["channel"]) if cfg["on"] and not m.bot else None
        if not ch:
            return
        now = int(time.time())
        r = {"id": str(m.id), "name": m.display_name, "made": int(m.created_at.timestamp()), "joined": now, "stage": "new", "since": now, "by": "", "nudged": False}
        try:
            view = self.card_view(r)
            msg = await ch.send(embed=self.card(r), view=view, allowed_mentions=discord.AllowedMentions.none())
            view.stop()
        except discord.HTTPException:
            return self.store.log(m.guild.id, "Automation", "Could not post a recruit card. Check my access to that channel.", ok=False)
        r["channel"], r["message"] = str(ch.id), str(msg.id)
        box = self.box(m.guild.id)["recruits"]
        box.pop(r["id"], None)
        box[r["id"]] = r
        for old in list(box)[:-400]:
            del box[old]
        self.store.save_guilds()

    async def sample(self, ch):
        now = int(time.time())
        r = {"id": "0", "name": "Example (not a real person)", "made": now - 400 * 86400, "joined": now, "stage": "new", "by": ""}
        e, view = self.card(r), self.card_view(r)
        e.description = e.description.replace("<@0>", "This is what officers see when someone joins.")
        await ch.send(embed=e, view=view, allowed_mentions=discord.AllowedMentions.none())
        view.stop()

    async def left(self, m):
        r = self.box(m.guild.id)["recruits"].get(str(m.id))
        if r and r["stage"] in ("new", "interview", "trial"):
            r.update(stage="left", since=int(time.time()))
            self.store.save_guilds()
            await self.recard(m.guild, r)

    async def recard(self, g, r):
        ch = self._ch(g, r["channel"])
        if ch:
            try:
                await ch.get_partial_message(int(r["message"])).edit(embed=self.card(r), view=self.card_view(r))
            except discord.HTTPException:
                pass

    async def stage(self, g, uid, stage, actor):
        r = self.box(g.id)["recruits"].get(str(uid))
        if not r or stage not in ("interview", "trial", "accepted", "declined"):
            raise Problem("I can't find that recruit anymore.")
        if r["stage"] in ("accepted", "declined", "left"):
            raise Problem(f"Already closed: {STAGES[r['stage']]}.")
        if actor.member is not None:
            p = actor.member.guild_permissions
            if not (p.manage_roles or p.kick_members or p.moderate_members):
                raise Problem("Only officers can use these buttons.")
        role = self.cfg(g, "recruits")["role"]
        if stage == "accepted" and role:
            await self.actions.request(g, "give_role", {"member": r["id"], "role": role}, actor)  # same safety checks as anywhere else
        r.update(stage=stage, since=int(time.time()), by=actor.label, nudged=False)
        self.store.save_guilds()
        self.store.log(g.id, actor.label, f"Recruit {r['name']}: {STAGES[stage]}")
        await self.recard(g, r)
        return f"{r['name']}: {STAGES[stage]}"

    async def recruits_tick(self, g, now):
        cfg = self.cfg(g, "recruits")
        if not cfg["on"]:
            return
        for r in self.box(g.id)["recruits"].values():
            if r["stage"] == "trial" and not r["nudged"] and now.timestamp() - r["since"] >= cfg["trial_days"] * 86400:
                r["nudged"] = True
                self.store.save_guilds()
                ch = self._ch(g, r["channel"])
                if ch:
                    _, board = self.board(g)
                    n = next((b["raids"] for b in board if b["id"] == r["id"]), 0)
                    try:
                        await ch.send(f"<@{r['id']}> has been on trial for {cfg['trial_days']} days and was seen at {n} recent raid{'s' * (n != 1)}. Time to decide?",
                                      allowed_mentions=discord.AllowedMentions.none())
                    except discord.HTTPException:
                        pass

    async def tick(self, g, now):
        await self.raids_tick(g, now)
        await self.recruits_tick(g, now)

    # ---------- button presses ----------
    async def pressed(self, i):
        parts = str((i.data or {}).get("custom_id", "")).split(":")
        if len(parts) != 4 or parts[0] != "hc" or i.guild is None:
            return
        _, what, key, value = parts
        try:
            if what == "raid":
                r = self.raid(i.guild.id, key)
                if not r or r["state"] not in ("open", "live"):
                    raise Problem("Sign-ups for this raid are closed.")
                pick = value if value in ("maybe", "no") else r["roles"][int(value)]
                uid = str(i.user.id)
                if r["signs"].get(uid, {}).get("pick") == pick:
                    del r["signs"][uid]
                else:
                    r["signs"].pop(uid, None)
                    r["signs"][uid] = {"name": i.user.display_name, "pick": pick}
                self.store.save_guilds()
                await i.response.edit_message(embed=self.raid_embed(r))
            elif what == "link":
                await self.gw2.links.pressed(i, value)
            elif what == "lock":
                await self.gw2.lock_pressed(i, key)
            elif what == "rec" and key == "0":
                await i.response.send_message("✅ The button works. This card is only an example, so nothing was changed.", ephemeral=True)
            elif what == "rec":
                await i.response.defer(ephemeral=True)
                text = await self.stage(i.guild, key, value, Actor(i.user.display_name, i.user))
                await i.followup.send("✅ " + safe(text), ephemeral=True)
        except (Problem, IndexError, ValueError) as e:
            text = f"⚠️ {e}" if isinstance(e, Problem) else "⚠️ That button is out of date."
            await (i.followup.send if i.response.is_done() else i.response.send_message)(text, ephemeral=True)

    def in_voice(self, g, r):
        ch = self._ch(g, r["voice"])
        return [m.display_name for m in ch.members if not m.bot][:60] if ch else None

    def summary(self, g):
        now = time.time()
        n, board = self.board(g)
        box = self.box(g.id)
        return {"raids": [{"id": r["id"], "title": r["title"], "start": r["start"], "minutes": r["minutes"], "state": r["state"], "coming": len(self.coming(r)), "maybe": len(self.picks(r, "maybe")), "voice": self.in_voice(g, r),
                           "roles": [[x, len(self.picks(r, x))] for x in r["roles"]]} for r in sorted(box["raids"], key=lambda r: r["start"]) if r["state"] in ("open", "live")],
                "recruits": [{k: r[k] for k in ("id", "name", "stage", "since")} | {"label": STAGES[r["stage"]]} for r in reversed(list(box["recruits"].values())) if r["stage"] in ("new", "interview", "trial")],
                "past": [{"id": r["id"], "title": r["title"], "start": r["start"], "here": len(self.present(g, r))} for r in reversed(box["raids"]) if r["state"] == "done" and r["watched"] >= 60][:20],
                "counted": n, "board": board[:60]}
