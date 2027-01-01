"""The Discord side: connection, events and slash commands."""
import asyncio
import aiohttp
import discord
from discord import app_commands
from actions import Actor, Problem
import words

PERMS = discord.Permissions(view_channel=True, send_messages=True, embed_links=True, read_message_history=True, manage_messages=True,
                            manage_channels=True, manage_roles=True, kick_members=True, ban_members=True, moderate_members=True,
                            move_members=True, connect=True, mention_everyone=True)


class Confirm(discord.ui.View):
    def __init__(self, actions, guild, ticket, actor):
        super().__init__(timeout=110)
        self.a = (actions, guild, ticket, actor)

    @discord.ui.button(label="Yes, do it", style=discord.ButtonStyle.danger)
    async def yes(self, i, _):
        await i.response.defer()
        actions, guild, ticket, actor = self.a
        try:
            text = "✅ " + (await actions.confirm(guild, ticket, actor))["done"]
        except Problem as e:
            text = f"⚠️ {e}"
        await i.edit_original_response(content=text, view=None, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def no(self, i, _):
        self.a[0].waiting.pop(self.a[2], None)
        await i.response.edit_message(content="Cancelled. Nothing was done.", view=None)


class Bot(discord.Client):
    def __init__(self, actions, autos):
        intents = discord.Intents.default()
        intents.members = intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.actions, self.autos = actions, autos
        self.tree = app_commands.CommandTree(self)
        self.synced = set()
        self._commands()

    async def setup_hook(self):
        self.job = asyncio.create_task(self.autos.loop(self))

    async def close(self):
        if hasattr(self, "job"):
            self.job.cancel()
        await super().close()

    async def _sync(self, guild):
        if guild.id in self.synced:
            return
        self.synced.add(guild.id)
        self.tree.copy_global_to(guild=guild)
        try:
            await self.tree.sync(guild=guild)
        except discord.HTTPException as e:
            print("Slash commands could not be added:", e)

    async def on_ready(self):
        for g in self.guilds:
            await self._sync(g)

    async def on_guild_join(self, guild):
        await self._sync(guild)

    async def on_member_join(self, member):
        await self.autos.joined(member)
        await self.autos.life.joined(member)

    async def on_member_remove(self, member):
        await self.autos.life.left(member)
        self.autos.gw2.links.left(member)

    async def on_interaction(self, i):
        if i.type is discord.InteractionType.component:
            await self.autos.life.pressed(i)

    async def on_message(self, msg):
        await self.autos.message(msg)

    async def answer(self, i, name, p):
        actor = Actor(i.user.display_name, i.user)
        await i.response.defer(ephemeral=True)
        try:
            if name is None:
                name, p = words.parse(i.guild, p)
            r = await self.actions.request(i.guild, name, p, actor)
        except Problem as e:
            return await i.followup.send(f"⚠️ {e}", ephemeral=True)
        if "confirm" in r:
            return await i.followup.send(f"**{r['text']}?**", view=Confirm(self.actions, i.guild, r["confirm"], actor), ephemeral=True)
        await i.followup.send("✅ " + r["done"], ephemeral=True)

    def _commands(self):
        tree, need = self.tree, app_commands.default_permissions

        @tree.command(name="do", description="Type what you want in plain words, like in the app")
        @app_commands.guild_only()
        @need(manage_guild=True)
        async def do(i: discord.Interaction, command: str):
            await self.answer(i, None, command)

        @tree.command(description="Post raid sign-ups, for example: friday 20:30")
        @app_commands.guild_only()
        @need(manage_events=True)
        async def raid(i: discord.Interaction, when: str, title: str = "Guild raid"):
            await self.answer(i, None, f"raid {when} {title}")

        @tree.command(description="Who was in voice at the last raids")
        @app_commands.guild_only()
        @need(manage_events=True)
        async def attendance(i: discord.Interaction):
            n, rows = self.autos.life.board(i.guild)
            text = "\n".join(f"{r['raids']}/{n}  {discord.utils.escape_markdown(r['name'])}" for r in rows[:40])
            await i.response.send_message(f"**Last {n} raids**\n{text}"[:1900] if n else "No raid has been recorded yet.", ephemeral=True)

        async def linking(i, what):
            try:
                await self.autos.gw2.links.pressed(i, what)
            except Problem as e:
                await i.response.send_message(f"⚠️ {e}", ephemeral=True)

        @tree.command(description="Link your Guild Wars 2 account to get your guild roles")
        @app_commands.guild_only()
        async def link(i: discord.Interaction):
            await linking(i, "start")

        @tree.command(description="Unlink your Guild Wars 2 account and delete your key")
        @app_commands.guild_only()
        async def unlink(i: discord.Interaction):
            await linking(i, "stop")

        @tree.command(description="Our WvW matchup right now")
        @app_commands.guild_only()
        async def matchup(i: discord.Interaction):
            try:
                await i.response.send_message(embed=self.autos.gw2.embed(), ephemeral=True)
            except Problem as e:
                await i.response.send_message(f"⚠️ {e}", ephemeral=True)

        @tree.command(description="Time out a member")
        @app_commands.guild_only()
        @need(moderate_members=True)
        async def timeout(i: discord.Interaction, member: discord.Member, minutes: app_commands.Range[int, 1, 40320] = 10, reason: str = ""):
            await self.answer(i, "timeout", {"member": str(member.id), "minutes": minutes, "reason": reason})

        @tree.command(description="Kick a member (asks first)")
        @app_commands.guild_only()
        @need(kick_members=True)
        async def kick(i: discord.Interaction, member: discord.Member, reason: str = ""):
            await self.answer(i, "kick", {"member": str(member.id), "reason": reason})

        @tree.command(description="Ban a member (asks first)")
        @app_commands.guild_only()
        @need(ban_members=True)
        async def ban(i: discord.Interaction, member: discord.Member, reason: str = ""):
            await self.answer(i, "ban", {"member": str(member.id), "reason": reason})

        @tree.command(description="Delete recent messages in this channel (asks first)")
        @app_commands.guild_only()
        @need(manage_messages=True)
        async def clear(i: discord.Interaction, count: app_commands.Range[int, 1, 500], member: discord.Member | None = None):
            await self.answer(i, "purge", {"channel": str(i.channel_id), "count": count, "member": str(member.id) if member else ""})

        @tree.command(description="Stop everyone from writing in this channel")
        @app_commands.guild_only()
        @need(manage_channels=True)
        async def lock(i: discord.Interaction):
            await self.answer(i, "lock", {"channel": str(i.channel_id)})

        @tree.command(description="Open this channel again")
        @app_commands.guild_only()
        @need(manage_channels=True)
        async def unlock(i: discord.Interaction):
            await self.answer(i, "unlock", {"channel": str(i.channel_id)})


class Manager:
    """Keeps one connection to Discord and explains problems in plain words."""
    def __init__(self, store, actions, autos):
        self.store, self.actions, self.autos = store, actions, autos
        self.client = self.task = None
        self.problem = ""

    @property
    def status(self):
        if self.problem:
            return "problem"
        if not self.store.config["token"]:
            return "no_token"
        return "online" if self.client and self.client.is_ready() else "connecting"

    async def start(self):
        await self.stop()
        self.problem = ""
        if self.store.config["token"]:
            self.client = Bot(self.actions, self.autos)
            self.task = asyncio.create_task(self._run(self.client))

    async def stop(self):
        if self.client:
            await self.client.close()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.client = self.task = None

    async def _run(self, client):
        wait = 5
        while True:
            try:
                await client.start(self.store.config["token"])
                return
            except discord.LoginFailure:
                self.problem = "Discord did not accept the token. Press Reset Token on the Bot page and paste the new one."
            except discord.PrivilegedIntentsRequired:
                self.problem = "Two switches are still off. On the Bot page, turn on Server Members Intent and Message Content Intent, press Save Changes, then press Reconnect here."
            except (OSError, aiohttp.ClientError, discord.HTTPException, discord.GatewayNotFound, discord.ConnectionClosed, asyncio.TimeoutError) as e:
                print("No connection to Discord, trying again:", type(e).__name__)
                await client.close()
                await asyncio.sleep(wait)
                wait = min(wait * 2, 120)
                client = self.client = Bot(self.actions, self.autos)
                continue
            await client.close()
            return

    def guild(self, gid):
        g = self.client.get_guild(int(gid)) if self.client and self.client.is_ready() and str(gid).isdigit() else None
        if g is None:
            raise Problem("The bot is not connected to that server right now.")
        return g
