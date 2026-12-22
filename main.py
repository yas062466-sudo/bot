# MobulaRGN server build — target guild 1526348383521083422
# Optimized for low latency, cached hot paths, and single-pass message handling.
# Made by yas
import asyncio
import atexit
import datetime
import io
import json
import logging
import os
import random
import re
import sqlite3
import time
import typing
from collections import defaultdict, deque

import discord
from discord import app_commands
from discord.ext import commands, tasks

logger = logging.getLogger("mobulargn")
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

# ---------------------------------------------------------------------------
# Database & Write-Through Caching
# ---------------------------------------------------------------------------
os.makedirs(os.getenv("DATA_DIR", "data"), exist_ok=True)
DB_PATH = os.path.join(os.getenv("DATA_DIR", "data"), "esports.db")
db = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA busy_timeout=30000")
db.execute("PRAGMA foreign_keys=ON")
db.execute("PRAGMA synchronous=NORMAL")
db.execute("PRAGMA temp_store=MEMORY")

_CONFIG_CACHE: dict[tuple[int, str], str] = {}
_TRUSTED_CACHE: dict[tuple[int, int], tuple[float, bool]] = {}
_FAQ_CACHE: dict[int, dict[str, str]] = {}
_AFK_CACHE: dict[tuple[int, int], str] = {}
_XP_BUFFER: dict[tuple[int, int], int] = {}
_XP_FLUSH_LOCK = asyncio.Lock()
_COMMAND_COUNT_CACHE: int | None = None

def _init_schema():
    db.executescript("""
        CREATE TABLE IF NOT EXISTS config(g INTEGER, k TEXT, v TEXT, PRIMARY KEY(g, k));
        CREATE TABLE IF NOT EXISTS xp(g INTEGER, u INTEGER, n INTEGER, PRIMARY KEY(g, u));
        CREATE TABLE IF NOT EXISTS roster(g INTEGER, u INTEGER, role TEXT, PRIMARY KEY(g, u));
        CREATE TABLE IF NOT EXISTS ticket_counters(g INTEGER, kind TEXT, n INTEGER NOT NULL, PRIMARY KEY(g, kind));
        CREATE TABLE IF NOT EXISTS trusted(g INTEGER, u INTEGER, PRIMARY KEY(g, u));
        CREATE TABLE IF NOT EXISTS incidents(g INTEGER, e INTEGER PRIMARY KEY, u INTEGER, action TEXT, ts REAL, result TEXT);
        CREATE TABLE IF NOT EXISTS warnings(id INTEGER PRIMARY KEY AUTOINCREMENT, g INTEGER, u INTEGER, staff INTEGER, reason TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS claims(g INTEGER, c INTEGER, u INTEGER, PRIMARY KEY(g, c));
        CREATE TABLE IF NOT EXISTS matches(id INTEGER PRIMARY KEY AUTOINCREMENT, g INTEGER, opponent TEXT, game TEXT, schedule TEXT);
        CREATE TABLE IF NOT EXISTS snapshots(g INTEGER PRIMARY KEY, ts REAL, payload TEXT);
        CREATE TABLE IF NOT EXISTS versions(id INTEGER PRIMARY KEY, g INTEGER, ts REAL, payload TEXT);
        CREATE TABLE IF NOT EXISTS containment(id INTEGER PRIMARY KEY, g INTEGER, u INTEGER, roles TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY, g INTEGER, opponent TEXT, ours INTEGER, theirs INTEGER, ts REAL);
        CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, g INTEGER, c INTEGER, u INTEGER, body TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS cups(id INTEGER PRIMARY KEY AUTOINCREMENT, g INTEGER, name TEXT, capacity INTEGER, open INTEGER DEFAULT 1);
        CREATE TABLE IF NOT EXISTS entries(cup INTEGER, u INTEGER, PRIMARY KEY(cup, u));
        CREATE TABLE IF NOT EXISTS afk(g INTEGER, u INTEGER, reason TEXT, PRIMARY KEY(g, u));
        CREATE TABLE IF NOT EXISTS faq(g INTEGER, k TEXT, v TEXT, PRIMARY KEY(g, k));
        CREATE TABLE IF NOT EXISTS ticket_meta(g INTEGER, c INTEGER, u INTEGER, kind TEXT, priority TEXT, opened REAL, PRIMARY KEY(g, c));
        CREATE TABLE IF NOT EXISTS ticket_workflow(g INTEGER, c INTEGER, state TEXT, updated REAL, PRIMARY KEY(g, c));
        CREATE TABLE IF NOT EXISTS ticket_response(g INTEGER, c INTEGER, staff INTEGER, seconds REAL, PRIMARY KEY(g, c));
        CREATE TABLE IF NOT EXISTS ticket_decisions(g INTEGER, c INTEGER, staff INTEGER, decision TEXT, reason TEXT, ts REAL, PRIMARY KEY(g, c));
        CREATE TABLE IF NOT EXISTS ticket_handoffs(g INTEGER, c INTEGER, staff INTEGER, recipient INTEGER, note TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS channel_locks(g INTEGER, c INTEGER, previous INTEGER NOT NULL, PRIMARY KEY(g, c));
        CREATE TABLE IF NOT EXISTS guild_lockdown(g INTEGER, c INTEGER, previous INTEGER NOT NULL, PRIMARY KEY(g, c));

        CREATE INDEX IF NOT EXISTS incidents_actor_time ON incidents(g, u, ts);
        CREATE INDEX IF NOT EXISTS ticket_meta_owner ON ticket_meta(g, u);
        CREATE INDEX IF NOT EXISTS ticket_meta_priority ON ticket_meta(g, priority, opened);
        CREATE INDEX IF NOT EXISTS warnings_member ON warnings(g, u, ts);
        CREATE INDEX IF NOT EXISTS claims_staff ON claims(g, u);
    """)
    db.commit()

_init_schema()

def _preload_caches():
    for g, k, v in db.execute("SELECT g, k, v FROM config"):
        _CONFIG_CACHE[(int(g), str(k))] = str(v)
    for g, k, v in db.execute("SELECT g, k, v FROM faq"):
        _FAQ_CACHE.setdefault(int(g), {})[str(k)] = str(v)
    for g, u, reason in db.execute("SELECT g, u, reason FROM afk"):
        _AFK_CACHE[(int(g), int(u))] = str(reason)

_preload_caches()

def get(g: int, k: str, d: str = "0") -> str:
    key = (int(g), str(k))
    cached = _CONFIG_CACHE.get(key)
    if cached is not None:
        return cached
    r = db.execute("SELECT v FROM config WHERE g=? AND k=?", key).fetchone()
    val = str(r[0]) if r else str(d)
    _CONFIG_CACHE[key] = val
    return val

def put(g: int, k: str, v) -> None:
    key = (int(g), str(k))
    val = str(v)
    with db:
        db.execute("INSERT OR REPLACE INTO config VALUES(?,?,?)", (key[0], key[1], val))
    _CONFIG_CACHE[key] = val

def queue_xp(guild_id: int, user_id: int, amount: int = 10) -> None:
    key = (int(guild_id), int(user_id))
    _XP_BUFFER[key] = _XP_BUFFER.get(key, 0) + amount

async def flush_xp_buffer() -> None:
    async with _XP_FLUSH_LOCK:
        if not _XP_BUFFER:
            return
        items = list(_XP_BUFFER.items())
        _XP_BUFFER.clear()
        def _write():
            with db:
                db.executemany(
                    "INSERT INTO xp VALUES(?,?,?) ON CONFLICT(g,u) DO UPDATE SET n=n+excluded.n",
                    [(g, u, n) for (g, u), n in items],
                )
        await asyncio.to_thread(_write)

def _flush_xp_sync() -> None:
    if not _XP_BUFFER:
        return
    items = list(_XP_BUFFER.items())
    _XP_BUFFER.clear()
    with db:
        db.executemany(
            "INSERT INTO xp VALUES(?,?,?) ON CONFLICT(g,u) DO UPDATE SET n=n+excluded.n",
            [(g, u, n) for (g, u), n in items],
        )

def _close_database() -> None:
    try:
        _flush_xp_sync()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.close()
    except sqlite3.Error:
        logger.exception("Database shutdown checkpoint failed")

atexit.register(_close_database)

# ---------------------------------------------------------------------------
# Bot Setup & Identity
# ---------------------------------------------------------------------------
MANAGER_ID = int(os.getenv("MANAGER_ID", "1287071899737919549"))
MANAGER_IDS = {MANAGER_ID}
MANAGER_IDS.update(
    int(v.strip()) for v in os.getenv("MANAGER_IDS", "").split(",") if v.strip().isdigit()
)
TARGET_GUILD_ID = int(os.getenv("TARGET_GUILD_ID", "1526348383521083422"))

if get(TARGET_GUILD_ID, "mobulargn_rebrand_v1", "0") != "1":
    put(TARGET_GUILD_ID, "brand", "MobulaRGN")
    if "CURRENTESP_HEADER" in get(TARGET_GUILD_ID, "welcome_banner", "").upper():
        put(TARGET_GUILD_ID, "welcome_banner", "")
    put(TARGET_GUILD_ID, "mobulargn_rebrand_v1", "1")

_DEFAULTS = {
    "brand": os.getenv("BOT_BRAND", "MobulaRGN"),
    "category": os.getenv("DEFAULT_TICKET_CATEGORY_ID", "1573378133929885846"),
    "staff": os.getenv("DEFAULT_STAFF_ROLE_ID", "1573378060181446677"),
    "logs": os.getenv("DEFAULT_LOG_CHANNEL_ID", "1573384305818996827"),
    "welcome": "0",
}
with db:
    for _k, _v in _DEFAULTS.items():
        db.execute("INSERT OR IGNORE INTO config(g,k,v) VALUES(?,?,?)", (TARGET_GUILD_ID, _k, str(_v)))
        _CONFIG_CACHE.setdefault((TARGET_GUILD_ID, _k), str(_v))

intents = discord.Intents.default()
intents.members = True
intents.message_content = True
intents.moderation = True

bot = commands.Bot(
    command_prefix=commands.when_mentioned_or(".", "!"),
    intents=intents,
    allowed_mentions=discord.AllowedMentions.none(),
    help_command=None,
)

def brand(g) -> str:
    return get(g.id, "brand", "MobulaRGN") if g else "MobulaRGN"

def embed(title: str, body: str) -> discord.Embed:
    return (
        discord.Embed(title=str(title)[:256], description=str(body)[:4096], color=0x242428)
        .set_footer(text="MobulaRGN • Made by yas")
    )

def card(*items):
    v = discord.ui.LayoutView(timeout=None)
    v.add_item(discord.ui.Container(*items))
    return v

def txt(s: str):
    return discord.ui.TextDisplay(s)

def sep():
    return discord.ui.Separator()

def cached_command_count() -> int:
    global _COMMAND_COUNT_CACHE
    if _COMMAND_COUNT_CACHE is None:
        _COMMAND_COUNT_CACHE = len(list(bot.tree.walk_commands()))
    return _COMMAND_COUNT_CACHE

# ---------------------------------------------------------------------------
# Permissions & Trust Cache
# ---------------------------------------------------------------------------
def manager(g, user) -> bool:
    return bool(g and (user.id == g.owner_id or user.id in MANAGER_IDS))

def invalidate_trust_cache(guild_id: int | None = None) -> None:
    if guild_id is None:
        _TRUSTED_CACHE.clear()
    else:
        for k in [key for key in _TRUSTED_CACHE if key[0] == guild_id]:
            _TRUSTED_CACHE.pop(k, None)

async def trusted(g, u: int) -> bool:
    if u in ({g.owner_id, *MANAGER_IDS, getattr(bot.user, "id", 0)}):
        return True
    key = (g.id, u)
    now = time.monotonic()
    hit = _TRUSTED_CACHE.get(key)
    if hit and now - hit[0] < 30:
        return hit[1]
    ok = db.execute("SELECT 1 FROM trusted WHERE g=? AND u=?", key).fetchone() is not None
    _TRUSTED_CACHE[key] = (now, ok)
    return ok

def staff_access(i) -> bool:
    user = getattr(i, "user", None) or getattr(i, "author", None)
    if not i.guild or not user:
        return False
    staff_id = int(get(i.guild.id, "staff", "0") or 0)
    return manager(i.guild, user) or any(r.id == staff_id for r in user.roles)

def can_moderate(i, m: discord.Member) -> bool:
    return (
        m.id not in (i.guild.owner_id, i.user.id, bot.user.id)
        and (manager(i.guild, i.user) or i.user.top_role > m.top_role)
        and i.guild.me.top_role > m.top_role
    )

def prefix_target_ok(ctx, member: discord.Member) -> bool:
    return (
        member.id not in (ctx.guild.owner_id, ctx.author.id, ctx.guild.me.id, *MANAGER_IDS)
        and (ctx.author.id == ctx.guild.owner_id or ctx.author.top_role > member.top_role)
        and ctx.guild.me.top_role > member.top_role
    )

def app_access(**perms):
    async def predicate(i: discord.Interaction):
        if manager(i.guild, i.user):
            return True
        missing = [k for k, v in perms.items() if getattr(i.permissions, k, None) != v]
        if missing:
            raise app_commands.MissingPermissions(missing)
        return True
    return app_commands.check(predicate)

def prefix_access(**perms):
    async def predicate(ctx: commands.Context):
        if manager(ctx.guild, ctx.author):
            return True
        missing = [k for k, v in perms.items() if getattr(ctx.permissions, k, None) != v]
        if missing:
            raise commands.MissingPermissions(missing)
        return True
    return commands.check(predicate)

async def owner(i: discord.Interaction) -> bool:
    if manager(i.guild, i.user):
        return True
    await i.response.send_message("Server owner or designated bot manager only.", ephemeral=True)
    return False

async def log(g: discord.Guild, title: str, body: str) -> bool:
    try:
        log_id = int(get(g.id, "logs", "0") or 0)
        c = g.get_channel(log_id)
        if not isinstance(c, discord.TextChannel):
            return False
        if c.permissions_for(g.default_role).view_channel:
            return False
        perms = c.permissions_for(g.me) if g.me else None
        if not perms or not perms.view_channel or not perms.send_messages or not perms.embed_links:
            return False
        await c.send(embed=embed(title, body), allowed_mentions=discord.AllowedMentions.none())
        return True
    except (discord.Forbidden, discord.NotFound):
        logger.warning("MobulaRGN could not access the configured log channel in guild %s", g.id)
        return False
    except discord.HTTPException:
        logger.exception("MobulaRGN log delivery failed in guild %s", g.id)
        return False

async def security_notice(g: discord.Guild, title: str, body: str) -> None:
    try:
        await log(g, title, body)
    except discord.HTTPException:
        logger.warning("Cannot send security log for %s", g.id)
    finally:
        logger.info("Security notice guild=%s title=%s", g.id, title)

# ---------------------------------------------------------------------------
# MobulaRGN Help Menu (Components V2 LayoutView)
# ---------------------------------------------------------------------------
MOBULARGN_CATEGORIES = {
    "Moderation": (
        "Bans, timeouts, warnings and channel tools.",
        "🔨",
        [
            (".ban @user [reason]", "Ban a member (works with IDs too)."),
            (".unban userId [reason]", "Lift a ban."),
            (".kick @user [reason]", "Kick a member."),
            (".timeout @user [minutes] [reason]", "Time a member out."),
            (".untimeout @user", "Remove a timeout."),
            (".warn @user [reason]", "Record a persistent warning."),
            (".warnings @user", "See a member's warnings."),
            (".unwarn caseNumber", "Delete a warning case."),
            (".purge 1-50", "Bulk delete recent messages."),
            (".lock", "Lock this channel for @everyone."),
            (".unlock", "Unlock this channel."),
            (".slowmode seconds", "Set this channel's slowmode."),
            (".nickname @user [name|reset]", "Change or reset a nickname."),
            (".lockdown", "Emergency lockdown of public channels."),
            (".unlocklockdown", "Lift the lockdown and restore channels."),
        ],
    ),
    "Security": (
        "Anti-nuke, anti-spam, audit watch, snapshots and lockdown.",
        "🛡️",
        [
            ("/security status", "Show protection level, mode and permissions."),
            ("/security configure", "Set anti-nuke level and response mode."),
            ("/security trust", "Add or remove a trusted administrator."),
            ("/security incidents", "View recent audit security events."),
            ("/security backup", "Export server roles and channels JSON."),
            ("/security raid_watch", "Configure join surge alerts."),
            ("/automod enabled", "Toggle spam and invite link protection."),
        ],
    ),
    "Tickets": (
        "Commands staff use inside tickets.",
        "🎫",
        [
            ("/ticket_claim", "Claim the ticket you are in."),
            ("/ticket_release", "Release your claim on the ticket."),
            ("/close [reason]", "Close the ticket and save a transcript."),
            ("/ticket_state", "Set Open, Waiting, or Resolved status."),
            ("/ticket_priority", "Set Low, Normal, High, or Urgent priority."),
            ("/ticket_rename", "Rename the ticket channel."),
            ("/ticket_note", "Save a private staff note."),
            ("/ticket_queue", "View open tickets by priority and age."),
            ("/ticket_dashboard", "Private ticket workload dashboard."),
        ],
    ),
    "Engagement": (
        "Polls, chat revival, XP and AFK.",
        "🎉",
        [
            (".poll question", "Create a yes/no community poll."),
            (".afk [reason]", "Let people know you are away."),
            ("/rank", "View your activity XP rank."),
            ("/leaderboard", "View the server XP leaderboard."),
            (".chatrevive on #ch 60", "Enable occasional conversation starters."),
        ],
    ),
    "Fun & Info": (
        "Games and server info.",
        "🎲",
        [
            (".ping", "Check MobulaRGN gateway and API RTT."),
            (".serverinfo", "About this server."),
            (".userinfo [@user]", "About a member."),
            (".memberinfo [@user]", "Detailed member roles and join info."),
            (".avatar [@user]", "Show someone's avatar."),
            (".membercount", "How many members we have."),
            ("/botinfo", "Latency, servers and command count."),
            (".coinflip", "Heads or tails."),
            (".roll", "Roll a six-sided die."),
        ],
    ),
    "Admin": (
        "Bot setup tools.",
        "⚙️",
        [
            (".help [command]", "This menu."),
            (".setup", "Interactive channel and role setup panel."),
            (".ticketpanel", "Send the applications panel again."),
            (".diagnose", "Check configuration and permissions."),
            (".sync", "Force-sync slash commands to this server."),
            (".welcome show", "Configure or preview welcome cards."),
            ("/brand", "Set the MobulaRGN brand name."),
            ("/requirements_set", "Set team requirements text."),
            ("/autoresponse", "Set an exact keyword FAQ reply."),
        ],
    ),
    "Esports": (
        "Competitive team & tournament management.",
        "🏆",
        [
            ("/roster", "Display the competitive roster."),
            ("/roster_add", "Add or update a roster player."),
            ("/tryout", "Publish an esports tryout announcement."),
            ("/match_add", "Schedule a competitive match."),
            ("/matches", "Show scheduled competitive matches."),
            ("/team_stats", "Show win / draw / loss record."),
            ("/cup list", "List tournaments and open slots."),
        ],
    ),
}

def mobulargn_help_category_card(guild, category_name: str):
    desc, emoji, items = MOBULARGN_CATEGORIES[category_name]
    body = "\n".join(f"`{cmd}`\n{info}" for cmd, info in items)
    return card(
        txt(f"## {emoji} {category_name}\n{desc}"),
        sep(),
        txt(body),
        sep(),
        txt(f"-# {brand(guild)} • Help • Made by yas"),
    )

def help_panel(g):
    menu = discord.ui.Select(
        placeholder="Pick a category",
        custom_id="mobulargn:help",
        options=[
            discord.SelectOption(label=k, description=v[0][:100], emoji=v[1])
            for k, v in MOBULARGN_CATEGORIES.items()
        ],
    )

    async def choose(i: discord.Interaction):
        await i.response.send_message(
            view=mobulargn_help_category_card(i.guild, menu.values[0]),
            ephemeral=True,
        )

    menu.callback = choose
    lines = "\n".join(f"{v[1]} **{k}**\n-# {v[0]}" for k, v in MOBULARGN_CATEGORIES.items())
    return card(
        txt(f"## {brand(g)} Commands\nPrefix is `.`. Pick a category below to see its commands, or use `.help command` for details."),
        sep(),
        txt(lines),
        discord.ui.ActionRow(menu),
        txt(f"-# {brand(g)} • Help • Made by yas"),
    )

# ---------------------------------------------------------------------------
# Tickets & Panels
# ---------------------------------------------------------------------------
ticket_locks: dict[tuple[int, int], asyncio.Lock] = defaultdict(asyncio.Lock)
close_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

def next_ticket_number(g: int, kind: str, channel_names: list[str]) -> int:
    prefix = kind + "-"
    existing = [
        int(name[len(prefix):])
        for name in channel_names
        if name.startswith(prefix)
        and name[len(prefix):].isascii()
        and name[len(prefix):].isdigit()
        and len(name[len(prefix):]) <= 12
    ]
    hi = max(existing, default=0)
    with db:
        db.execute("INSERT OR IGNORE INTO ticket_counters VALUES(?,?,?)", (g, kind, hi))
        db.execute("UPDATE ticket_counters SET n=MAX(n,?)+1 WHERE g=? AND kind=?", (hi, g, kind))
        return db.execute("SELECT n FROM ticket_counters WHERE g=? AND kind=?", (g, kind)).fetchone()[0]

def ticket_authorized(i: discord.Interaction) -> bool:
    return bool(
        i.guild
        and i.guild.id == TARGET_GUILD_ID
        and isinstance(i.channel, discord.TextChannel)
        and (i.channel.topic or "").startswith("esports:")
        and (i.channel.topic == f"esports:{i.user.id}" or staff_access(i))
    )

def ticket_staff(i: discord.Interaction) -> bool:
    return ticket_authorized(i) and staff_access(i)

class TicketControls(discord.ui.LayoutView):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(self.row())

    @staticmethod
    def row():
        row = discord.ui.ActionRow()
        for label, key, handler in [
            ("Claim", "claim", ticket_claim),
            ("Release", "release", ticket_release),
            ("Close", "close", close),
            ("Details", "details", ticket_details),
        ]:
            b = discord.ui.Button(label=label, custom_id=f"precise:ticket:{key}", style=discord.ButtonStyle.secondary)
            async def callback(i, handler=handler):
                try:
                    await handler.callback(i)
                except discord.HTTPException as e:
                    await error(i, e)
            b.callback = callback
            row.add_item(b)
        return row

class Ticket(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Support", style=discord.ButtonStyle.secondary, custom_id="esports:support")
    async def support(self, i, b):
        await self.open(i, "support")

    @discord.ui.button(label="Team application", style=discord.ButtonStyle.danger, custom_id="esports:apply")
    async def apply(self, i, b):
        await self.open(i, "application")

    @discord.ui.button(label="Scrim request", style=discord.ButtonStyle.primary, custom_id="esports:scrim")
    async def scrim(self, i, b):
        await self.open(i, "scrim")

    async def open(self, i: discord.Interaction, kind: str, details: str | None = None):
        if not i.guild or i.guild.id != TARGET_GUILD_ID:
            return await i.response.send_message("MobulaRGN is configured for another server.", ephemeral=True)
        await i.response.defer(ephemeral=True)
        async with ticket_locks[(i.guild.id, i.user.id)]:
            await self.create_ticket(i, kind, details)

    async def create_ticket(self, i: discord.Interaction, kind: str, details: str | None = None):
        g = i.guild
        cat = g.get_channel(int(get(g.id, "category_" + kind, get(g.id, "category", "0")) or 0))
        if not isinstance(cat, discord.CategoryChannel):
            cat = g.get_channel(int(get(g.id, "category", "0") or 0))
        staff = g.get_role(int(get(g.id, "staff", "0") or 0))
        if not isinstance(cat, discord.CategoryChannel) or not staff or staff.is_default():
            return await i.followup.send("Ticket category or staff role is missing. Run `.setup` and Save.", ephemeral=True)
        if not all(getattr(cat.permissions_for(g.me), p) for p in ("view_channel", "manage_channels", "manage_roles")):
            return await i.followup.send("MobulaRGN lacks ticket category permissions. Run `.diagnose`.", ephemeral=True)
        existing = next((c for c in g.text_channels if c.topic == f"esports:{i.user.id}"), None)
        if existing:
            return await i.followup.send(f"You already have a ticket: {existing.mention}", ephemeral=True)
        number = next_ticket_number(g.id, kind, [ch.name for ch in g.text_channels])
        c = await g.create_text_channel(
            f"{kind}-{number}",
            category=cat,
            topic=f"esports:{i.user.id}",
            overwrites={
                g.default_role: discord.PermissionOverwrite(view_channel=False),
                i.user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
                staff: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True),
                g.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
            },
        )
        with db:
            db.execute("INSERT OR IGNORE INTO ticket_meta VALUES(?,?,?,?,?,?)", (g.id, c.id, i.user.id, kind, "Normal", time.time()))
        if staff.mentionable or c.permissions_for(g.me).mention_everyone:
            try:
                await c.send(
                    f"{staff.mention} — a new ticket has been opened.",
                    allowed_mentions=discord.AllowedMentions(everyone=False, users=False, roles=[staff], replied_user=False),
                )
            except discord.HTTPException:
                logger.exception("Staff notification failed for ticket %s", c.id)
        await c.send(
            view=card(
                txt(f"## {kind.title()} Ticket\nWelcome {i.user.mention}. Our team will review your request as soon as possible."),
                sep(),
                txt("**Next steps**\nTell us about your application or inquiry. Please wait for a staff member."),
                TicketControls.row(),
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await i.followup.send(f"Opened {c.mention}", ephemeral=True)
        if details:
            await c.send(embed=embed("Ticket intake", details), allowed_mentions=discord.AllowedMentions.none())
        await security_notice(g, "TICKET OPENED", f"Channel: {c.id} | Member: {i.user.id} | Type: {kind}")

class TicketIntake(discord.ui.Modal):
    def __init__(self, kind: str):
        super().__init__(title=f"{kind.title()} ticket")
        self.kind = kind
        self.subject = discord.ui.TextInput(label="Subject", max_length=100)
        self.details = discord.ui.TextInput(label="Tell us what you need", style=discord.TextStyle.paragraph, max_length=1500)
        self.add_item(self.subject)
        self.add_item(self.details)

    async def on_submit(self, i: discord.Interaction):
        await Ticket().open(i, self.kind, f"**Subject:** {self.subject.value}\n\n{self.details.value}")

class ApplicationPanel(discord.ui.LayoutView):
    def __init__(self, g=None):
        super().__init__(timeout=None)
        name = brand(g)
        parts = [
            txt(f"## 📋 Applications\nWant to represent the **{name}** name? Pick your division below."),
            sep(),
        ]
        for kind, label, desc in [
            ("player", "Player", "Apply to join one of our teams."),
            ("support", "Support", "Questions, reports or anything else."),
            ("staff", "Staff", "Apply to join the staff team."),
            ("business", "Business", "Partnerships, sponsorships and inquiries."),
        ]:
            b = discord.ui.Button(label=label, style=discord.ButtonStyle.secondary, custom_id=f"v7:application:{kind}")
            async def callback(i, kind=kind):
                await i.response.send_modal(TicketIntake(kind))
            b.callback = callback
            parts.extend([
                discord.ui.Section(
                    txt({
                        "player": "🎮 **Player Applications**",
                        "support": "🎟 **Support**",
                        "staff": "🛡 **Staff Applications**",
                        "business": "💼 **Business Inquiries**",
                    }[kind]),
                    txt(f"-# {desc}"),
                    accessory=b,
                ),
                sep(),
            ])
        req_btn = discord.ui.Button(label="Roster Requirements", style=discord.ButtonStyle.secondary, custom_id="v7:requirements")
        async def req_cb(i):
            await i.response.send_message(view=requirements_panel(i.guild), ephemeral=True)
        req_btn.callback = req_cb
        staff_btn = discord.ui.Button(label="Staff Requirements", style=discord.ButtonStyle.secondary, custom_id="v8:staffreq")
        async def staff_cb(i):
            await i.response.send_message(
                view=card(txt(f"## {brand(i.guild)} Staff Requirements"), sep(), txt(get(i.guild.id, "staff_requirements", "Not configured."))),
                ephemeral=True,
            )
        staff_btn.callback = staff_cb
        parts.extend([
            txt(f"📋 **{name} Requirements**"),
            discord.ui.ActionRow(staff_btn, req_btn),
        ])
        self.add_item(discord.ui.Container(*parts))

def requirements_panel(g):
    body = get(g.id, "requirements_text", "")
    heading = txt(f"## ◎ {brand(g)} Team Requirements")
    if g.icon:
        heading = discord.ui.Section(heading, accessory=discord.ui.Thumbnail(g.icon.url))
    if body:
        return card(heading, sep(), txt(body))
    return card(
        heading,
        sep(),
        txt("🏆 **Competitive**\n" + get(g.id, "competitive_requirements", "Not configured.")),
        sep(),
        txt("🎥 **Content**\n" + get(g.id, "content_requirements", "Not configured.")),
    )

class VerifyPanel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Verify", style=discord.ButtonStyle.secondary, custom_id="current:verify")
    async def verify(self, i: discord.Interaction, b):
        g = i.guild
        role = g.get_role(int(get(g.id, "verify_role", "0") or 0))
        safe_mask = ~discord.Permissions(view_channel=True, send_messages=True, read_message_history=True, connect=True, speak=True).value
        if not role or role.is_default() or role.managed or (role.permissions.value & safe_mask) or role >= g.me.top_role:
            return await i.response.send_message("Verification role is unavailable or unsafe.", ephemeral=True)
        if (discord.utils.utcnow() - i.user.created_at).days < int(get(g.id, "verify_age", "3")):
            return await i.response.send_message("Your account is too new.", ephemeral=True)
        await i.user.add_roles(role, reason="Member verification")
        await i.response.send_message("Verified.", ephemeral=True)

class CloseConfirm(discord.ui.View):
    def __init__(self, user: int, reason: str):
        super().__init__(timeout=60)
        self.user = user
        self.reason = reason

    async def interaction_check(self, i: discord.Interaction) -> bool:
        if i.user.id == self.user and ticket_authorized(i):
            return True
        await i.response.send_message("Not authorized.", ephemeral=True)
        return False

    @discord.ui.button(label="Confirm close", style=discord.ButtonStyle.danger)
    async def confirm(self, i: discord.Interaction, b):
        await i.response.defer(ephemeral=True)
        g, c = i.guild, i.channel
        async with close_locks[c.id]:
            if not g.get_channel(c.id):
                return await i.followup.send("Ticket already closed.", ephemeral=True)
            dest = g.get_channel(int(get(g.id, "logs", "0") or 0))
            if not isinstance(dest, discord.TextChannel) or dest.id == c.id or dest.permissions_for(g.default_role).view_channel:
                return await i.followup.send("Configure a separate private logs channel first.", ephemeral=True)
            try:
                lines = [
                    f"{m.created_at.isoformat()} | {m.author} ({m.author.id}): {m.content}"
                    + (" | Attachments: " + ", ".join(a.filename for a in m.attachments) if m.attachments else "")
                    async for m in c.history(limit=None, oldest_first=True)
                ]
                data = "\n".join(lines).encode("utf-8")
                if len(data) > g.filesize_limit:
                    return await i.followup.send("Transcript exceeds upload limit. Ticket left open.", ephemeral=True)
                await dest.send(
                    embed=embed("Ticket closed", f"{c.name} | Closed by {i.user.id} | {self.reason}"),
                    file=discord.File(io.BytesIO(data), filename=f"ticket-{c.id}.txt"),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await c.delete(reason=f"Ticket closed by {i.user.id}")
            except discord.HTTPException:
                logger.exception("Ticket close failed")
                return await i.followup.send("Close failed; check logs and channel permissions.", ephemeral=True)
            with db:
                for tbl in ("claims", "ticket_meta", "ticket_workflow"):
                    db.execute(f"DELETE FROM {tbl} WHERE g=? AND c=?", (g.id, c.id))
            self.stop()
            await i.followup.send("Ticket closed and transcript saved.", ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, i: discord.Interaction, b):
        await i.response.edit_message(content="Closure cancelled.", view=None)
        self.stop()

# ---------------------------------------------------------------------------
# Slash & Hybrid Commands
# ---------------------------------------------------------------------------
@bot.command(name="help")
@commands.guild_only()
async def prefix_help(ctx: commands.Context, *, command: str = None):
    """Open the MobulaRGN command directory."""
    if command:
        c = bot.get_command(command)
        a = bot.tree.get_command(command)
        if c or a:
            return await ctx.reply(
                view=card(
                    txt(f"## {command}"),
                    txt((c.help or "No description.") if c else getattr(a, "description", "Command group")),
                    txt(f"-# {brand(ctx.guild)} • Help • Made by yas"),
                ),
                mention_author=False,
            )
        return await ctx.reply("Command not found.", mention_author=False)
    await ctx.reply(view=help_panel(ctx.guild), mention_author=False)

@bot.tree.command(description="Show MobulaRGN bot commands")
async def help(i: discord.Interaction):
    await i.response.send_message(view=help_panel(i.guild), ephemeral=True)

@bot.tree.command(description="Open the interactive server setup panel")
async def setup(i: discord.Interaction):
    if not await owner(i):
        return
    await i.response.send_message("Use `.setup` for the interactive channel/role picker.", ephemeral=True)

@bot.tree.command(description="Publish the esports ticket panel")
async def panel(i: discord.Interaction):
    if not await owner(i):
        return
    await i.response.send_message(view=ApplicationPanel(i.guild))

@bot.tree.command(description="Close a ticket and save a transcript to private logs")
async def close(i: discord.Interaction, reason: str = "Resolved"):
    if not ticket_authorized(i):
        return await i.response.send_message("Not authorized.", ephemeral=True)
    await i.response.send_message(
        "Close this ticket? A transcript will be saved to private logs before deletion.",
        view=CloseConfirm(i.user.id, reason),
        ephemeral=True,
    )

@bot.tree.command(description="Claim this support ticket")
async def ticket_claim(i: discord.Interaction):
    if not ticket_staff(i):
        return await i.response.send_message("Staff ticket command only.", ephemeral=True)
    cur = db.execute("INSERT OR IGNORE INTO claims VALUES(?,?,?)", (i.guild.id, i.channel.id, i.user.id))
    db.commit()
    await i.response.send_message(embed=embed("TICKET CLAIM", f"Assigned to {i.user.display_name}" if cur.rowcount else "Already claimed."))

@bot.tree.command(description="Release your assigned ticket")
async def ticket_release(i: discord.Interaction):
    if not ticket_staff(i):
        return await i.response.send_message("Staff ticket command only.", ephemeral=True)
    cur = db.execute("DELETE FROM claims WHERE g=? AND c=? AND u=?", (i.guild.id, i.channel_id, i.user.id))
    db.commit()
    await i.response.send_message("Ticket released." if cur.rowcount else "No ticket assigned to you here.", ephemeral=True)

@bot.tree.command(description="View ticket details and assigned staff")
async def ticket_details(i: discord.Interaction):
    if not ticket_authorized(i):
        return await i.response.send_message("Ticket only.", ephemeral=True)
    r = db.execute("SELECT kind, priority, opened FROM ticket_meta WHERE g=? AND c=?", (i.guild_id, i.channel_id)).fetchone()
    claim = db.execute("SELECT u FROM claims WHERE g=? AND c=?", (i.guild_id, i.channel_id)).fetchone()
    state_row = db.execute("SELECT state FROM ticket_workflow WHERE g=? AND c=?", (i.guild_id, i.channel_id)).fetchone()
    kind, priority, opened = r or ("Existing ticket", "Normal", i.channel.created_at.timestamp())
    state = state_row[0] if state_row else "Open"
    await i.response.send_message(
        view=card(
            txt("## MobulaRGN™ Ticket Details"),
            sep(),
            txt(f"**Type:** {kind}\n**Priority:** {priority}\n**Status:** {state}\n**Opened:** <t:{int(opened)}:R>\n**Assigned:** " + (f"<@{claim[0]}>" if claim else "Unassigned")),
        ),
        ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none(),
    )

@bot.tree.command(description="Set this ticket priority")
async def ticket_priority(i: discord.Interaction, priority: typing.Literal["Low", "Normal", "High", "Urgent"]):
    if not ticket_staff(i):
        return await i.response.send_message("Ticket staff only.", ephemeral=True)
    owner_id = int((i.channel.topic or "esports:0").split(":")[1])
    with db:
        db.execute("INSERT OR IGNORE INTO ticket_meta VALUES(?,?,?,?,?,?)", (i.guild_id, i.channel_id, owner_id, "Existing ticket", "Normal", i.channel.created_at.timestamp()))
        db.execute("UPDATE ticket_meta SET priority=? WHERE g=? AND c=?", (priority, i.guild_id, i.channel_id))
    await i.response.send_message(view=card(txt(f"## Ticket priority · {priority}")), allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description="Set ticket workflow status")
async def ticket_state(i: discord.Interaction, state: typing.Literal["Open", "Waiting for member", "Waiting for staff", "Resolved"]):
    if not ticket_staff(i):
        return await i.response.send_message("Ticket staff only.", ephemeral=True)
    with db:
        db.execute("INSERT OR REPLACE INTO ticket_workflow VALUES(?,?,?,?)", (i.guild_id, i.channel_id, state, time.time()))
    await i.response.send_message(view=card(txt("## Ticket status"), sep(), txt(f"**{state}**")), allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description="View open and claimed support tickets")
async def ticket_stats(i: discord.Interaction):
    if not staff_access(i):
        return await i.response.send_message("Staff only.", ephemeral=True)
    channel_ids = {c.id for c in i.guild.text_channels if (c.topic or "").startswith("esports:")}
    claimed = sum(c in channel_ids for (c,) in db.execute("SELECT c FROM claims WHERE g=?", (i.guild.id,)))
    await i.response.send_message(embed=embed("SUPPORT OPERATIONS", f"Open: {len(channel_ids)}\nClaimed: {claimed}\nUnassigned: {len(channel_ids) - claimed}"), ephemeral=True)

@bot.tree.command(description="View open tickets ordered by priority and age")
async def ticket_queue(i: discord.Interaction):
    if not i.guild or i.guild.id != TARGET_GUILD_ID or not staff_access(i):
        return await i.response.send_message("Ticket staff only.", ephemeral=True)
    rows = db.execute(
        "SELECT m.c, m.kind, m.priority, m.opened, w.state FROM ticket_meta m LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c WHERE m.g=? ORDER BY CASE m.priority WHEN 'Urgent' THEN 0 WHEN 'High' THEN 1 WHEN 'Normal' THEN 2 ELSE 3 END, m.opened",
        (i.guild_id,),
    ).fetchall()
    lines = [f"<#{c}> · {kind} · {priority} · {state or 'Open'} · <t:{int(opened)}:R>" for c, kind, priority, opened, state in rows if i.guild.get_channel(c)]
    await i.response.send_message(embed=embed("MobulaRGN™ Ticket Queue", "\n".join(lines[:25]) or "No tracked open tickets."), ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

@bot.tree.command(description="Rename this ticket")
async def ticket_rename(i: discord.Interaction, name: str):
    if not ticket_staff(i):
        return await i.response.send_message("Ticket staff only.", ephemeral=True)
    clean = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")[:80]
    if not clean:
        return await i.response.send_message("Enter a valid ticket name.", ephemeral=True)
    await i.response.defer(ephemeral=True)
    await i.channel.edit(name=clean, reason=f"Ticket renamed by {i.user.id}")
    await i.followup.send("Ticket renamed.", ephemeral=True)

@bot.tree.command(description="Record a private staff note for this ticket")
async def ticket_note(i: discord.Interaction, note: str):
    if not ticket_staff(i):
        return await i.response.send_message("Staff ticket command only.", ephemeral=True)
    with db:
        db.execute("INSERT INTO notes(g,c,u,body,ts) VALUES(?,?,?,?,?)", (i.guild.id, i.channel_id, i.user.id, note[:1000], time.time()))
    await i.response.send_message("Private staff note saved.", ephemeral=True)

@bot.tree.command(description="Private ticket workload dashboard")
async def ticket_dashboard(i: discord.Interaction):
    if not i.guild or i.guild.id != TARGET_GUILD_ID or not staff_access(i):
        return await i.response.send_message("Ticket staff only.", ephemeral=True)
    rows = db.execute(
        "SELECT m.c, m.priority, m.opened, COALESCE(w.state,'Open'), cl.u FROM ticket_meta m LEFT JOIN ticket_workflow w ON m.g=w.g AND m.c=w.c LEFT JOIN claims cl ON m.g=cl.g AND m.c=cl.c WHERE m.g=?",
        (i.guild_id,),
    ).fetchall()
    active = [r for r in rows if i.guild.get_channel(r[0]) and r[3] != "Resolved"]
    body = (
        f"Open: {len(active)}\n"
        f"Unassigned: {sum(r[4] is None for r in active)}\n"
        f"Urgent: {sum(r[1] == 'Urgent' for r in active)}\n"
        f"Waiting for staff: {sum(r[3] == 'Waiting for staff' for r in active)}\n"
        f"Waiting for member: {sum(r[3] == 'Waiting for member' for r in active)}"
    )
    if active:
        body += f"\nOldest: <#{min(active, key=lambda r: r[2])[0]}>"
    await i.response.send_message(embed=embed("MobulaRGN • Ticket dashboard", body), ephemeral=True)

@bot.tree.command(description="Show bot latency and server statistics")
async def botinfo(i: discord.Interaction):
    t0 = time.perf_counter()
    await i.response.send_message(
        embed=embed(
            "MobulaRGN | SYSTEM",
            f"Gateway latency: **{bot.latency * 1000:.0f} ms**\nServers: **{len(bot.guilds)}**\nCommands: **{cached_command_count()}**",
        ),
        ephemeral=True,
    )
    rtt = (time.perf_counter() - t0) * 1000
    await i.edit_original_response(
        embed=embed(
            "MobulaRGN | SYSTEM",
            f"Gateway latency: **{bot.latency * 1000:.0f} ms** | Ack RTT: **{rtt:.0f} ms**\nServers: **{len(bot.guilds)}**\nCommands: **{cached_command_count()}**",
        )
    )

@bot.hybrid_command(name="ping", description="Check MobulaRGN gateway and API latency")
async def ping(ctx: commands.Context):
    t0 = time.perf_counter()
    msg = await ctx.reply(f"🏓 Gateway: **{round(bot.latency * 1000)} ms** | Measuring API...", mention_author=False)
    rtt_ms = (time.perf_counter() - t0) * 1000
    await msg.edit(content=f"🏓 Gateway: **{round(bot.latency * 1000)} ms** | API RTT: **{rtt_ms:.0f} ms**")

@bot.command(name="sync")
@commands.guild_only()
async def sync_here(ctx: commands.Context):
    if not manager(ctx.guild, ctx.author):
        return await ctx.reply("Server owner or designated bot manager only.")
    async with ctx.typing():
        synced = await sync_guild(ctx.guild)
    await ctx.reply(f"Synced {len(synced)} commands in this server. Reopen Discord if needed.")

@bot.command(name="ticketpanel")
@commands.guild_only()
@prefix_access(administrator=True)
async def prefix_panel(ctx: commands.Context):
    await ctx.send(view=ApplicationPanel(ctx.guild))

@bot.command(name="afk")
@commands.guild_only()
async def afk(ctx: commands.Context, *, reason: str = "Away"):
    r = reason[:200]
    _AFK_CACHE[(ctx.guild.id, ctx.author.id)] = r
    with db:
        db.execute("INSERT OR REPLACE INTO afk VALUES(?,?,?)", (ctx.guild.id, ctx.author.id, r))
    await ctx.reply(view=card(txt(f"🌙 {ctx.author.mention} is now AFK\n-# Send any message to come back."), txt(f"-# {brand(ctx.guild)} • AFK")), mention_author=False)

@bot.command()
async def coinflip(ctx: commands.Context):
    await ctx.send(view=card(txt(random.choice(["Heads", "Tails"]))))

@bot.command()
async def roll(ctx: commands.Context):
    await ctx.send(view=card(txt(f"🎲 {random.randint(1, 6)}")))

# ---------------------------------------------------------------------------
# Security Group
# ---------------------------------------------------------------------------
security_group = app_commands.Group(name="security", description="Advanced server protection", guild_only=True)
bot.tree.add_command(security_group)
locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
WATCH = {"channel_delete", "channel_create", "role_delete", "role_create", "role_update", "ban", "kick", "webhook_create", "webhook_delete", "webhook_update", "bot_add", "guild_update", "channel_update", "overwrite_create", "overwrite_update", "overwrite_delete", "prune"}
LIMITS = {1: 8, 2: 5, 3: 3, 4: 3}
SECURITY_WINDOW = 20
AUDIT_LOOKBACK = 90
DANGEROUS_MASK = discord.Permissions(administrator=True, manage_guild=True, manage_roles=True, manage_channels=True, ban_members=True, kick_members=True, manage_webhooks=True).value

async def contain(g: discord.Guild, u: int) -> str:
    try:
        m = g.get_member(u) or await g.fetch_member(u)
        if m.id == g.owner_id or m.top_role >= g.me.top_role:
            return "Blocked by role hierarchy"
        dangerous = ("administrator", "manage_guild", "manage_channels", "manage_roles", "ban_members", "kick_members", "manage_webhooks", "manage_messages", "mention_everyone")
        roles = [r for r in m.roles if not r.is_default() and any(getattr(r.permissions, p) for p in dangerous)]
        removable = [r for r in roles if not r.managed and r < g.me.top_role]
        if removable:
            with db:
                db.execute("INSERT INTO containment(g,u,roles,ts) VALUES(?,?,?,?)", (g.id, u, json.dumps([r.id for r in removable]), time.time()))
            await m.remove_roles(*removable, reason="Anti-nuke: emergency permission containment", atomic=True)
        return f"Removed {len(removable)} privileged roles"
    except discord.HTTPException as e:
        return f"Containment failed: HTTP {e.status}"

async def kick_security_actor(g: discord.Guild, u: int) -> str:
    try:
        if await trusted(g, u):
            return "Skipped: trusted actor"
        me = g.me
        if not me or not me.guild_permissions.kick_members:
            return "Kick blocked: missing Kick Members"
        m = await g.fetch_member(u)
        if m.id in (g.owner_id, me.id) or m.top_role >= me.top_role:
            return "Kick blocked: hierarchy"
        await m.kick(reason="MobulaRGN anti-nuke threshold reached")
        return "Kicked from server"
    except discord.NotFound:
        return "Actor no longer in server"
    except discord.HTTPException as e:
        return f"Kick failed: HTTP {e.status}"

@bot.event
async def on_audit_log_entry_create(entry: discord.AuditLogEntry):
    g = entry.guild
    u = entry.user_id
    action = entry.action.name
    if not g or g.id != TARGET_GUILD_ID or get(g.id, "security_level") == "0":
        return
    if time.time() - entry.created_at.timestamp() > AUDIT_LOOKBACK:
        return
    if not u or action not in WATCH or await trusted(g, u):
        return
    if action == "role_update":
        before = getattr(entry.before, "permissions", None)
        after = getattr(entry.after, "permissions", None)
        if before is None or after is None or not (after.value & ~before.value & DANGEROUS_MASK):
            return
    if action == "channel_update" and getattr(entry.before, "overwrites", None) == getattr(entry.after, "overwrites", None):
        return
    async with locks[g.id]:
        if db.execute("SELECT 1 FROM incidents WHERE e=?", (entry.id,)).fetchone():
            return
        now = time.time()
        event_time = entry.created_at.timestamp()
        level = int(get(g.id, "security_level"))
        threshold = LIMITS.get(level, 5)
        with db:
            db.execute("INSERT INTO incidents VALUES(?,?,?,?,?,?)", (g.id, entry.id, u, action, event_time, "Observed"))
        rows = db.execute("SELECT ts, result, action FROM incidents WHERE g=? AND u=? AND ts>=? AND ts<=?", (g.id, u, now - SECURITY_WINDOW, now + 5)).fetchall()
        count = sum(1 for _, res, _ in rows if res == "Observed")
        if count >= threshold and now - event_time <= SECURITY_WINDOW:
            mode = get(g.id, "security_mode", "monitor")
            result = "Threshold reached (monitor only)"
            if mode == "contain":
                result = await contain(g, u)
            elif mode == "kick":
                result = await kick_security_actor(g, u)
            with db:
                db.execute("UPDATE incidents SET result=? WHERE e=?", (result, entry.id))
            await security_notice(g, "SECURITY | INCIDENT", f"Actor ID: {u}\nAction: {action}\nEvents: {count}\nResult: {result}")

@security_group.command(name="trust", description="Add or remove a trusted administrator")
async def security_trust(i: discord.Interaction, member: discord.Member, enabled: bool):
    if not await owner(i):
        return
    with db:
        if enabled:
            db.execute("INSERT OR IGNORE INTO trusted VALUES(?,?)", (i.guild.id, member.id))
        else:
            db.execute("DELETE FROM trusted WHERE g=? AND u=?", (i.guild.id, member.id))
    invalidate_trust_cache(i.guild.id)
    await i.response.send_message("Trusted list updated.", ephemeral=True)

@security_group.command(name="configure", description="Set protection level and response mode")
@app_commands.choices(mode=[
    app_commands.Choice(name="Monitor only", value="monitor"),
    app_commands.Choice(name="Remove dangerous roles", value="contain"),
    app_commands.Choice(name="Kick offending member", value="kick"),
])
async def security_config(i: discord.Interaction, level: app_commands.Range[int, 0, 4], mode: str = "monitor"):
    if not await owner(i):
        return
    put(i.guild.id, "security_level", level)
    put(i.guild.id, "security_mode", mode)
    await i.response.send_message(f"Security updated: level {level}, mode {mode}.", ephemeral=True)

@security_group.command(name="status", description="Check protection and bot permissions")
async def security_status(i: discord.Interaction):
    if not await owner(i):
        return
    g = i.guild
    p = g.me.guild_permissions
    checks = "\n".join(f"{name}: {'OK' if getattr(p, name) else 'MISSING'}" for name in ("view_audit_log", "manage_roles", "manage_channels", "manage_messages", "kick_members"))
    await i.response.send_message(embed=embed("SECURITY | STATUS", f"Level: {get(g.id, 'security_level')}\nMode: {get(g.id, 'security_mode', 'monitor')}\n{checks}"), ephemeral=True)

# ---------------------------------------------------------------------------
# Single-Pass Message Pipeline
# ---------------------------------------------------------------------------
recent: dict[tuple[int, int], deque] = defaultdict(deque)
last_xp: dict[tuple[int, int], float] = {}

@bot.event
async def on_message(m: discord.Message):
    if not m.guild or m.guild.id != TARGET_GUILD_ID or m.author.bot:
        return
    g_id, u_id = m.guild.id, m.author.id
    key = (g_id, u_id)
    now = time.monotonic()

    if get(g_id, "automod") == "1" and not m.author.guild_permissions.manage_messages:
        q = recent[key]
        q.append(now)
        while q and now - q[0] > 5:
            q.popleft()
        cl = m.content.lower()
        if len(q) > 5 or len(m.mentions) > 5 or len(m.role_mentions) > 3 or m.mention_everyone or "discord.gg/" in cl or "discord.com/invite/" in cl:
            try:
                await m.delete()
                await log(m.guild, "Automod", f"Message removed from {u_id}")
            except discord.Forbidden:
                pass
            return

    if not m.content.startswith((".afk", "!afk")):
        if key in _AFK_CACHE:
            _AFK_CACHE.pop(key, None)
            with db:
                db.execute("DELETE FROM afk WHERE g=? AND u=?", key)
            await m.reply(view=card(txt("Welcome back! Your AFK status has been removed.")), mention_author=False)
        for member in m.mentions[:3]:
            reason = _AFK_CACHE.get((g_id, member.id))
            if reason:
                await m.reply(view=card(txt(f"🌙 {member.mention} is AFK: {reason}")), mention_author=False)

    faq_map = _FAQ_CACHE.get(g_id)
    if faq_map:
        ans = faq_map.get(m.content.strip().casefold())
        if ans:
            await m.reply(ans, mention_author=False, allowed_mentions=discord.AllowedMentions.none())

    if isinstance(m.channel, discord.TextChannel) and (m.channel.topic or "").startswith("esports:"):
        meta = db.execute("SELECT u, opened FROM ticket_meta WHERE g=? AND c=?", (g_id, m.channel.id)).fetchone()
        if meta:
            if u_id == meta[0]:
                with db:
                    db.execute(
                        "UPDATE ticket_workflow SET state='Waiting for staff', updated=? WHERE g=? AND c=? AND state='Waiting for member'",
                        (time.time(), g_id, m.channel.id),
                    )
            elif staff_access(m):
                with db:
                    db.execute(
                        "INSERT OR IGNORE INTO ticket_response VALUES(?,?,?,?)",
                        (g_id, m.channel.id, u_id, max(0.0, time.time() - meta[1])),
                    )

    if now - last_xp.get(key, -100.0) > 60:
        last_xp[key] = now
        queue_xp(g_id, u_id, 10)

    await bot.process_commands(m)

# ---------------------------------------------------------------------------
# Background Tasks & Lifecycle
# ---------------------------------------------------------------------------
@tasks.loop(seconds=45)
async def audit_reconcile():
    g = bot.get_guild(TARGET_GUILD_ID)
    if not g or get(g.id, "security_level") == "0" or not g.me or not g.me.guild_permissions.view_audit_log:
        return
    try:
        entries = [e async for e in g.audit_logs(limit=50, after=discord.utils.utcnow() - datetime.timedelta(seconds=AUDIT_LOOKBACK))]
        for e in reversed(entries):
            await on_audit_log_entry_create(e)
    except discord.HTTPException:
        logger.warning("Audit reconciliation failed for %s", g.id)

@tasks.loop(seconds=15)
async def xp_flusher():
    await flush_xp_buffer()

@tasks.loop(minutes=10)
async def maintenance():
    now = time.monotonic()
    for k in [k for k, ts in last_xp.items() if now - ts > 600]:
        last_xp.pop(k, None)
    for k in [k for k, q in recent.items() if not q or now - q[-1] > 60]:
        recent.pop(k, None)
    with db:
        db.execute("DELETE FROM incidents WHERE ts<?", (time.time() - 30 * 86400,))

command_sync_lock = asyncio.Lock()

async def sync_guild(guild: discord.Guild):
    if guild.id != TARGET_GUILD_ID:
        return []
    async with command_sync_lock:
        bot.tree.clear_commands(guild=guild)
        bot.tree.copy_global_to(guild=guild)
        result = await bot.tree.sync(guild=guild)
        templates = bot.tree.get_commands()
        bot.tree.clear_commands(guild=None)
        try:
            await bot.tree.sync()
        finally:
            for cmd in templates:
                bot.tree.add_command(cmd, override=True)
        global _COMMAND_COUNT_CACHE
        _COMMAND_COUNT_CACHE = len(list(bot.tree.walk_commands()))
        return result

@bot.event
async def setup_hook():
    bot.add_view(VerifyPanel())
    bot.add_view(Ticket())
    bot.add_view(ApplicationPanel())
    bot.add_view(help_panel(None))
    bot.add_view(TicketControls())

@bot.event
async def on_ready():
    if not getattr(bot, "guild_sync_complete", False):
        guild = bot.get_guild(TARGET_GUILD_ID)
        if guild:
            try:
                await sync_guild(guild)
                bot.guild_sync_complete = True
            except discord.HTTPException:
                logger.exception("Guild sync failed for %s", guild.id)
    if not audit_reconcile.is_running():
        audit_reconcile.start()
    if not xp_flusher.is_running():
        xp_flusher.start()
    if not maintenance.is_running():
        maintenance.start()
    logger.info("MobulaRGN online as %s", bot.user)

@bot.tree.error
async def error(i: discord.Interaction, e: app_commands.AppCommandError):
    logger.error("Command failed: %r", e, exc_info=(type(e), e, e.__traceback__))
    msg = "Command failed. Check permissions and configuration."
    if i.response.is_done():
        await i.followup.send(msg, ephemeral=True)
    else:
        await i.response.send_message(msg, ephemeral=True)

for command in bot.tree.get_commands():
    command.guild_only = True

if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit("DISCORD_TOKEN is missing. Add your Discord bot token in Railway Variables.")
    bot.run(token)
