"""Every job the bot can do. The app, the command box and the slash commands all go through here."""
import datetime as dt, re, secrets, time, unicodedata
from dataclasses import dataclass
import discord

MAX_TIMEOUT_MIN = 28 * 24 * 60


class Problem(Exception):
    """Something the user should read in plain words."""


@dataclass
class Actor:
    label: str
    member: object = None  # None = the owner sitting at the app on this PC


# name: (permission needed, must confirm, sentence)
SPECS = {
    "timeout": ("moderate_members", False, "Time out {member} for {minutes} min"),
    "untimeout": ("moderate_members", False, "End the timeout of {member}"),
    "kick": ("kick_members", True, "Kick {member} out of the server"),
    "ban": ("ban_members", True, "Ban {member} from the server"),
    "unban": ("ban_members", False, "Unban user {user_id}"),
    "purge": ("manage_messages", True, "Permanently delete the last {count} messages in {channel}"),
    "lock": ("manage_channels", False, "Lock {channel}"),
    "unlock": ("manage_channels", False, "Unlock {channel}"),
    "slowmode": ("manage_channels", False, "Set slow mode in {channel} to {seconds} s"),
    "make_channel": ("manage_channels", False, "Create the {kind} channel {name}"),
    "delete_channel": ("manage_channels", True, "Permanently delete the channel {channel} and everything in it"),
    "rename_channel": ("manage_channels", False, "Rename {channel} to {name}"),
    "make_role": ("manage_roles", False, "Create the role {name}"),
    "give_role": ("manage_roles", False, "Give {role} to {member}"),
    "take_role": ("manage_roles", False, "Take {role} from {member}"),
    "announce": ("manage_guild", False, "Post a message in {channel}"),
    "move_voice": ("move_members", False, "Move everyone from {source} to {target}"),
    "make_raid": ("manage_events", False, "Post sign-ups for {name} on {when}"),
    "cancel_raid": ("manage_events", True, "Cancel the raid {name}"),
    "forget_raid": ("manage_events", True, "Remove {name} from the attendance list"),
    "sample_card": ("manage_guild", False, "Post an example recruit card in {channel}"),
    "post_link": ("manage_guild", False, "Post the link button in {channel}"),
    "unlink": ("manage_roles", True, "Unlink the Guild Wars 2 account of {member} and delete the key"),
    "lock_now": ("manage_guild", True, "Post the guild lock reminder in {channel} now and ping people"),
    "lock_sample": ("manage_guild", False, "Post an example guild lock reminder in {channel}"),
    "automation": ("manage_guild", False, "Turn {state} the automation {key}"),
}


def plain(name):
    """The readable part of a decorated name: '👋丨welcome' gives 'welcome'."""
    name = re.split("[丨|│┃︱・]", unicodedata.normalize("NFKC", name))[-1]
    return re.sub(r"^[^\w]+|[^\w)]+$", "", name).strip()


def kind_of(ch):
    if ch.name == "___hidden___":  # Discord's stand-in for channels the bot may not see
        return "hidden"
    return {"text": "text", "news": "text", "voice": "voice", "stage_voice": "voice", "category": "category"}.get(
        getattr(ch.type, "name", str(ch.type)), "other")


def shown(ch):
    return ("#" if kind_of(ch) == "text" else "") + ch.name


def number(value, low, high, what):
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise Problem(f"{what} must be a number.")
    if not low <= n <= high:
        raise Problem(f"{what} must be between {low} and {high}.")
    return n


class Actions:
    def __init__(self, store):
        self.store = store
        self.waiting = {}

    # ---- turning ids into real things ----
    def _channel(self, guild, value, kinds=("text", "voice")):
        ch = guild.get_channel(int(value)) if str(value or "").isdigit() else None
        if ch is None or kind_of(ch) not in kinds:
            raise Problem("Pick a channel first.")
        return ch

    def _role(self, guild, value, actor):
        role = guild.get_role(int(value)) if str(value or "").isdigit() else None
        if role is None or role.is_default():
            raise Problem("Pick a role first.")
        if role.managed:
            raise Problem(f"{role.name} belongs to an app or to boosts, so Discord does not let anyone hand it out.")
        if role >= guild.me.top_role:
            raise Problem(f"{role.name} is above my own role. In Server Settings > Roles, drag my role above it.")
        if actor.member is not None and actor.member.id != guild.owner_id and role >= actor.member.top_role:
            raise Problem("That role is equal to or above your own.")
        return role

    def _member(self, guild, value, actor, punish=True):
        m = guild.get_member(int(value)) if str(value or "").isdigit() else None
        if m is None:
            raise Problem("Pick a member first.")
        if punish:
            if m.id == guild.owner_id:
                raise Problem("That is the server owner. Discord does not allow it.")
            if m.id == guild.me.id:
                raise Problem("That is me!")
            if m.top_role >= guild.me.top_role:
                raise Problem(f"{m.display_name} has a role above mine. In Server Settings > Roles, drag my role higher.")
            if actor.member is not None and actor.member.id != guild.owner_id and m.top_role >= actor.member.top_role:
                raise Problem(f"{m.display_name} has a role equal to or above yours.")
        return m

    def _no_raid_channel(self):
        raise Problem("Pick the sign-up channel first, on the Guild page under Raid settings.")

    def prepare(self, guild, name, p, actor):
        """Check a request completely, without doing anything. Returns (ready values, sentence)."""
        if name not in SPECS:
            raise Problem("I don't know that command.")
        perm, _, sentence = SPECS[name]
        if actor.member is not None and not getattr(actor.member.guild_permissions, perm):
            raise Problem("You don't have the Discord permission for that.")
        v = {"reason": str(p.get("reason") or "")[:400]}
        words = {}
        if name in ("timeout", "untimeout", "kick", "ban"):
            v["member"] = self._member(guild, p.get("member"), actor)
            if name == "timeout":
                if v["member"].guild_permissions.administrator:
                    raise Problem("Discord does not allow timing out an administrator.")
                v["minutes"] = number(p.get("minutes"), 1, MAX_TIMEOUT_MIN, "Minutes")
        elif name == "unban":
            if not str(p.get("user_id") or "").isdigit():
                raise Problem("Unban needs the user's ID number.")
            v["user_id"] = int(p["user_id"])
        elif name == "purge":
            v["channel"] = self._channel(guild, p.get("channel"))
            v["count"] = number(p.get("count"), 1, 500, "Number of messages")
            if p.get("member"):
                v["member"] = self._member(guild, p["member"], actor, punish=False)
                sentence += " written by {member}"
        elif name in ("lock", "unlock"):
            v["channel"] = self._channel(guild, p.get("channel"))
        elif name == "slowmode":
            v["channel"] = self._channel(guild, p.get("channel"))
            v["seconds"] = number(p.get("seconds"), 0, 21600, "Seconds")
        elif name == "delete_channel":
            v["channel"] = self._channel(guild, p.get("channel"), ("text", "voice", "category"))
        elif name in ("make_channel", "rename_channel", "make_role"):
            v["name"] = str(p.get("name") or "").strip()
            if not 1 <= len(v["name"]) <= 100:
                raise Problem("Give it a name (100 letters at most).")
            if name == "rename_channel":
                v["channel"] = self._channel(guild, p.get("channel"), ("text", "voice", "category"))
            if name == "make_channel":
                v["kind"] = "voice" if p.get("kind") == "voice" else "text"
                v["private"] = bool(p.get("private"))
                v["members"] = [self._member(guild, m, actor, punish=False) for m in p.get("members") or []]
                if v["private"]:
                    sentence = sentence.replace("the {kind}", "the private {kind}")
                    sentence += " for " + (", ".join(m.display_name for m in v["members"]) or "admins only")
        elif name in ("give_role", "take_role"):
            v["role"] = self._role(guild, p.get("role"), actor)
            v["member"] = self._member(guild, p.get("member"), actor, punish=False)
        elif name == "announce":
            v["channel"] = self._channel(guild, p.get("channel"))
            v["text"] = str(p.get("text") or "").strip()
            if not 1 <= len(v["text"]) <= 2000:
                raise Problem("Write a message first (2000 letters at most).")
            v["ping"] = bool(p.get("ping"))
            if v["ping"]:
                if actor.member is not None and not actor.member.guild_permissions.mention_everyone:
                    raise Problem("You don't have the Discord permission to ping everyone.")
                sentence += " and ping everyone"
        elif name == "move_voice":
            v["source"] = self._channel(guild, p.get("source"), ("voice",))
            v["target"] = self._channel(guild, p.get("target"), ("voice",))
            if v["source"].id == v["target"].id:
                raise Problem("Pick two different voice channels.")
        elif name == "make_raid":
            v["name"] = str(p.get("name") or "").strip()[:200] or "Guild raid"
            v["note"] = str(p.get("note") or "").strip()[:1000]
            v["minutes"] = number(p.get("minutes") or 120, 15, 720, "Length in minutes")
            try:
                start = dt.datetime.fromisoformat(str(p.get("start")))
            except ValueError:
                raise Problem("Pick a date and time first.")
            if start.tzinfo or not dt.datetime.now() < start < dt.datetime.now() + dt.timedelta(days=180):
                raise Problem("Pick a time in the future, within 6 months.")
            v["start"], words["when"] = start.timestamp(), f"{start:%A %d %B, %H:%M}"
            self._channel(guild, self.store.autos(guild.id)["raids"]["channel"]) if self.store.autos(guild.id)["raids"]["channel"] else self._no_raid_channel()
        elif name == "cancel_raid":
            v["raid"] = self.life.raid(guild.id, p.get("raid"))
            if not v["raid"] or v["raid"]["state"] not in ("open", "live"):
                raise Problem("That raid is not open anymore.")
            v["name"] = v["raid"]["title"]
        elif name == "forget_raid":
            v["raid"] = self.life.raid(guild.id, p.get("raid"))
            if not v["raid"] or v["raid"]["state"] != "done":
                raise Problem("That raid is not in the list anymore.")
            v["name"] = v["raid"]["title"]
        elif name == "post_link":
            cfg = self.store.autos(guild.id)["accounts"]
            if not cfg["on"] or not cfg["channel"]:
                raise Problem("Switch on Account roles and save a channel first.")
            v["channel"] = self._channel(guild, cfg["channel"])
        elif name == "unlink":
            v["member"] = self._member(guild, p.get("member"), actor, punish=False)
        elif name in ("lock_now", "lock_sample"):
            cfg = self.store.autos(guild.id)["lock"]
            if not cfg["channel"]:
                raise Problem("Pick and save the channel first, under Guild lock reminder.")
            v["channel"] = self._channel(guild, cfg["channel"])
            if name == "lock_now" and not self.gw2.lock_open():
                raise Problem("The guild choice is locked right now, or the game has not given the next date yet.")
        elif name == "sample_card":
            if not self.store.autos(guild.id)["recruits"]["channel"]:
                raise Problem("Pick and save the officer channel first, under Recruit tracker.")
            v["channel"] = self._channel(guild, self.store.autos(guild.id)["recruits"]["channel"])
        elif name == "automation":
            v["key"] = p.get("key")
            if v["key"] not in self.store.autos(guild.id):
                raise Problem("I don't know that automation.")
            v["on"] = bool(p.get("on"))
            words["state"] = "on" if v["on"] else "off"
        for k, x in v.items():
            if k == "raid":
                continue
            words[k] = x.display_name if k == "member" else shown(x) if k in ("channel", "source", "target") else getattr(x, "name", x)
        return v, sentence.format(**words)

    async def request(self, guild, name, p, actor, confirmed_source=None):
        """Run a request, or hand back a ticket when it has to be confirmed first."""
        _, sentence = self.prepare(guild, name, p, actor)
        if SPECS[name][1] or (name == "announce" and p.get("ping")):
            now = time.time()
            self.waiting = {k: w for k, w in self.waiting.items() if w[0] > now}
            ticket = secrets.token_urlsafe(16)
            self.waiting[ticket] = (now + 120, guild.id, name, dict(p), actor.member.id if actor.member else None)
            return {"confirm": ticket, "text": sentence}
        return {"done": await self.execute(guild, name, p, actor)}

    async def confirm(self, guild, ticket, actor):
        w = self.waiting.pop(ticket, None)
        if not w or w[0] < time.time() or w[1] != guild.id or w[4] != (actor.member.id if actor.member else None):
            raise Problem("That confirmation ran out. Please ask again.")
        return {"done": await self.execute(guild, w[2], w[3], actor)}

    async def execute(self, guild, name, p, actor):
        v, sentence = self.prepare(guild, name, p, actor)
        try:
            extra = await getattr(self, "do_" + name)(guild, v, f"{actor.label}: {v['reason'] or 'no reason given'}"[:500])
        except discord.Forbidden:
            self.store.log(guild.id, actor.label, sentence + " (refused by Discord)", ok=False)
            raise Problem("Discord refused. My role is missing a permission, or sits too low in Server Settings > Roles.")
        except discord.HTTPException as e:
            self.store.log(guild.id, actor.label, sentence + " (failed)", ok=False)
            raise Problem(f"Discord answered with an error: {e.text or e.status}")
        text = sentence + (f" ({extra})" if extra else "")
        self.store.log(guild.id, actor.label, text + (f". Reason: {v['reason']}" if v["reason"] else ""))
        await self.mirror(guild, actor.label, text, v["reason"])
        return text

    async def mirror(self, guild, who, text, reason=""):
        cfg = self.store.autos(guild.id)["log"]
        ch = guild.get_channel(int(cfg["channel"])) if cfg["on"] and str(cfg["channel"]).isdigit() else None
        if ch:
            try:
                await ch.send(f"**{who}**: {text}" + (f"\nReason: {reason}" if reason else ""),
                              allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    # ---- the jobs themselves ----
    async def do_timeout(self, g, v, why):
        await v["member"].timeout(dt.timedelta(minutes=v["minutes"]), reason=why)

    async def do_untimeout(self, g, v, why):
        await v["member"].timeout(None, reason=why)

    async def do_kick(self, g, v, why):
        await v["member"].kick(reason=why)

    async def do_ban(self, g, v, why):
        await g.ban(v["member"], reason=why, delete_message_seconds=0)

    async def do_unban(self, g, v, why):
        await g.unban(discord.Object(id=v["user_id"]), reason=why)

    async def do_purge(self, g, v, why):
        oldest = discord.utils.utcnow() - dt.timedelta(days=13, hours=23)
        found = []
        async for m in v["channel"].history(limit=2000 if v.get("member") else v["count"]):
            if m.created_at < oldest:
                break
            if not v.get("member") or m.author.id == v["member"].id:
                found.append(m)
            if len(found) >= v["count"]:
                break
        for i in range(0, len(found), 100):
            await v["channel"].delete_messages(found[i:i + 100], reason=why)
        return f"{len(found)} deleted" + ("; messages older than 14 days stay" if len(found) < v["count"] else "")

    async def _lock(self, g, ch, locked, why):
        right = "connect" if kind_of(ch) == "voice" else "send_messages"
        if locked:  # keep my own voice before closing the door
            mine = ch.overwrites_for(g.me)
            mine.update(**{right: True})
            await ch.set_permissions(g.me, overwrite=mine, reason=why)
        everyone = ch.overwrites_for(g.default_role)
        everyone.update(**{right: False if locked else None})
        await ch.set_permissions(g.default_role, overwrite=None if everyone.is_empty() else everyone, reason=why)

    async def do_lock(self, g, v, why):
        await self._lock(g, v["channel"], True, why)

    async def do_unlock(self, g, v, why):
        await self._lock(g, v["channel"], False, why)

    async def do_slowmode(self, g, v, why):
        await v["channel"].edit(slowmode_delay=v["seconds"], reason=why)

    async def do_make_channel(self, g, v, why):
        over = {}
        if v["private"]:
            over[g.default_role] = discord.PermissionOverwrite(view_channel=False)
            for m in [g.me, *v["members"]]:
                over[m] = discord.PermissionOverwrite(view_channel=True)
        make = g.create_voice_channel if v["kind"] == "voice" else g.create_text_channel
        await make(v["name"], overwrites=over, reason=why)

    async def do_delete_channel(self, g, v, why):
        await v["channel"].delete(reason=why)

    async def do_rename_channel(self, g, v, why):
        await v["channel"].edit(name=v["name"], reason=why)

    async def do_make_role(self, g, v, why):
        await g.create_role(name=v["name"], permissions=discord.Permissions.none(), reason=why)

    async def do_give_role(self, g, v, why):
        await v["member"].add_roles(v["role"], reason=why)

    async def do_take_role(self, g, v, why):
        await v["member"].remove_roles(v["role"], reason=why)

    async def do_announce(self, g, v, why):
        text = v["text"]
        if v["ping"] and "@everyone" not in text and "@here" not in text:
            text = ("@everyone " + text)[:2000]
        await v["channel"].send(text, allowed_mentions=discord.AllowedMentions(everyone=v["ping"], roles=False, users=True))

    async def do_move_voice(self, g, v, why):
        moved = 0
        for m in list(v["source"].members):
            try:
                await m.move_to(v["target"], reason=why)
                moved += 1
            except discord.HTTPException as e:
                if isinstance(e, discord.Forbidden):
                    raise
        return f"{moved} moved"

    async def do_make_raid(self, g, v, why):
        await self.life.new_raid(g, v["name"], v["start"], v["minutes"], v["note"])

    async def do_cancel_raid(self, g, v, why):
        v["raid"]["state"] = "cancelled"
        self.store.save_guilds()
        await self.life.refresh(g, v["raid"])

    async def do_forget_raid(self, g, v, why):
        self.life.box(g.id)["raids"].remove(v["raid"])
        self.store.save_guilds()

    async def do_sample_card(self, g, v, why):
        await self.life.sample(v["channel"])

    async def do_post_link(self, g, v, why):
        await self.gw2.links.panel(g, v["channel"])

    async def do_unlink(self, g, v, why):
        await self.gw2.links.unlink(g, v["member"].id, v["member"])

    async def do_lock_now(self, g, v, why):
        await self.gw2.lock_post(g, v["channel"])

    async def do_lock_sample(self, g, v, why):
        await self.gw2.lock_post(g, v["channel"], sample=True)

    async def do_automation(self, g, v, why):
        self.store.autos(g.id)[v["key"]]["on"] = v["on"]
        self.store.save()
