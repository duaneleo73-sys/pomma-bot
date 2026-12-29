"""
tickets.py: persistent button-based support ticket system for Pomma.

  listen setup tickets [#channel]   post an "Open Ticket" button panel (auto-creates #tickets if omitted)
  listen close ticket               close the current ticket channel and save a transcript
  listen ticket stats               show open & total ticket counts

Persistent views survive restarts (registered automatically in init()).
Transcripts saved in state/transcripts/.
"""
import asyncio
import datetime
import io
import json
import re
import time
from pathlib import Path

import discord

G = {}
TICKETS_FILE = Path(__file__).parent / "state" / "tickets.json"
TRANSCRIPT_DIR = Path(__file__).parent / "state" / "transcripts"


def _load() -> dict:
    try:
        d = json.loads(TICKETS_FILE.read_text())
        if isinstance(d, dict):
            return d
    except (OSError, ValueError):
        pass
    return {"guilds": {}}


def _save(data: dict):
    TICKETS_FILE.parent.mkdir(exist_ok=True)
    TICKETS_FILE.write_text(json.dumps(data, indent=2))


def _bucket(data: dict, guild_id: int) -> dict:
    return data.setdefault("guilds", {}).setdefault(str(guild_id), {"next_num": 1, "open": {}, "closed": 0})


async def _build_transcript(channel: discord.TextChannel) -> str:
    lines = [f"Transcript for #{channel.name} ({channel.guild.name}) — {discord.utils.utcnow().isoformat()}", ""]
    try:
        msgs = [m async for m in channel.history(limit=500, oldest_first=True)]
        for m in msgs:
            ts = m.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
            content = (m.content or "").replace("\n", "\n    ")
            atts = " " + " ".join(a.url for a in m.attachments) if m.attachments else ""
            lines.append(f"[{ts}] {m.author}: {content}{atts}")
    except discord.HTTPException:
        lines.append("(failed to fetch full history)")
    return "\n".join(lines)


async def _close_ticket_channel(channel: discord.TextChannel, closed_by: discord.abc.User):
    guild = channel.guild
    data = _load()
    b = _bucket(data, guild.id)
    rec = b.get("open", {}).pop(str(channel.id), None)
    if rec is not None:
        b["closed"] = int(b.get("closed", 0)) + 1
        _save(data)

    transcript = await _build_transcript(channel)
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    tfile = TRANSCRIPT_DIR / f"{guild.id}-{channel.name}-{int(time.time())}.txt"
    tfile.write_text(transcript, encoding="utf-8")

    sec_log = G.get("sec_log")
    opener_text = f"<@{rec['user_id']}>" if rec else "unknown"
    if sec_log:
        await sec_log(
            guild,
            f"Ticket Closed · #{channel.name}",
            f"**Opened by:** {opener_text}\n"
            f"**Closed by:** {closed_by.mention}\n"
            f"**Transcript saved:** `{tfile.name}` ({len(transcript.splitlines())} lines)",
            colour=0x95a5a6,
        )
    try:
        await channel.send(f"Ticket closed by {closed_by.mention}. Transcript saved. Deleting in 3 seconds...")
    except discord.HTTPException:
        pass
    await asyncio.sleep(3)
    try:
        await channel.delete(reason=f"Ticket closed by {closed_by}")
    except discord.HTTPException:
        pass


class TicketControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Claim Ticket", style=discord.ButtonStyle.primary,
                       emoji="\U0001f6e0\ufe0f", custom_id="pomma:ticket_claim")
    async def claim(self, interaction: discord.Interaction, _button: discord.ui.Button):
        perms = interaction.user.guild_permissions
        if not (perms.manage_channels or perms.administrator or interaction.user.id in G["OWNER_IDS"]):
            return await interaction.response.send_message("Only staff can claim tickets.", ephemeral=True)
        await interaction.response.send_message(f"\U0001f6e0\ufe0f Ticket claimed by {interaction.user.mention}.")

    @discord.ui.button(label="Close Ticket", style=discord.ButtonStyle.danger,
                       emoji="\U0001f512", custom_id="pomma:ticket_close")
    async def close(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.send_message("Closing ticket and saving transcript...", ephemeral=True)
        await _close_ticket_channel(interaction.channel, interaction.user)


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Open Ticket", style=discord.ButtonStyle.success,
                       emoji="\U0001f3ab", custom_id="pomma:ticket_open")
    async def open_ticket(self, interaction: discord.Interaction, _button: discord.ui.Button):
        guild = interaction.guild
        user = interaction.user
        data = _load()
        b = _bucket(data, guild.id)
        # Prevent duplicate open tickets by the same user
        for cid, rec in list(b.get("open", {}).items()):
            if rec.get("user_id") == user.id and guild.get_channel(int(cid)) is not None:
                return await interaction.response.send_message(
                    f"You already have an open ticket: <#{cid}>.", ephemeral=True
                )
        num = int(b.get("next_num", 1))
        b["next_num"] = num + 1
        cat = discord.utils.get(guild.categories, name="Tickets")
        if cat is None:
            try:
                cat = await guild.create_category("Tickets", reason="ticket system")
            except discord.HTTPException:
                cat = None
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            user: discord.PermissionOverwrite(view_channel=True, send_messages=True, read_message_history=True, attach_files=True),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, manage_channels=True, read_message_history=True),
        }
        try:
            ch = await guild.create_text_channel(
                f"ticket-{num:04d}",
                category=cat,
                overwrites=overwrites,
                topic=f"Support ticket opened by {user} ({user.id})",
                reason=f"Ticket opened by {user}",
            )
        except discord.HTTPException as e:
            return await interaction.response.send_message(f"Could not create ticket channel: `{e}`", ephemeral=True)

        b.setdefault("open", {})[str(ch.id)] = {"user_id": user.id, "num": num, "ts": int(time.time())}
        _save(data)

        embed = discord.Embed(
            title=f"\U0001f3ab Ticket #{num:04d}",
            description=f"Welcome {user.mention}! Explain what you need help with and staff will respond shortly.",
            colour=discord.Colour.blurple(),
            timestamp=discord.utils.utcnow(),
        )
        await ch.send(content=user.mention, embed=embed, view=TicketControlView())
        await interaction.response.send_message(f"Ticket created: {ch.mention}", ephemeral=True)


async def act_setup_tickets(msg, target="", **_):
    guild = msg.guild
    ch = None
    if target:
        _, _, fc = G["make_helpers"](guild)
        ch = fc(target, guild)
    if ch is None:
        ch = discord.utils.get(guild.text_channels, name="tickets")
    if ch is None:
        ch = await guild.create_text_channel("tickets", reason="ticket panel setup")
    embed = discord.Embed(
        title="\U0001f3ab Support Tickets",
        description="Need help, reporting a user, or appealing a decision?\nClick **Open Ticket** below to start a private conversation with staff.",
        colour=discord.Colour.green(),
    )
    await ch.send(embed=embed, view=TicketPanelView())
    return f"Ticket panel posted in {ch.mention}. Buttons stay active across restarts."


async def act_close_ticket(msg, **_):
    data = _load()
    b = data.get("guilds", {}).get(str(msg.guild.id), {})
    if str(msg.channel.id) not in b.get("open", {}) and not msg.channel.name.startswith("ticket-"):
        return "This channel is not an open ticket."
    asyncio.create_task(_close_ticket_channel(msg.channel, msg.author))
    return "Closing this ticket and saving transcript..."


async def act_ticket_stats(msg, **_):
    data = _load()
    b = data.get("guilds", {}).get(str(msg.guild.id), {})
    open_count = sum(1 for cid in b.get("open", {}) if msg.guild.get_channel(int(cid)) is not None)
    closed = int(b.get("closed", 0))
    return f"**Tickets:** {open_count} open · {closed} closed"


def _route(orig: str, t: str):
    mm = re.fullmatch(r"(?:setup|set up|make|create|post) tickets?(?: panel)?(?:\s+(?:in\s+)?(.+))?", t)
    if mm:
        return "setup_tickets", {"target": (mm.group(1) or "").strip()}
    if re.fullmatch(r"close(?: this)? ticket", t):
        return "close_ticket", {}
    if re.fullmatch(r"ticket ?stats|tickets status", t):
        return "ticket_stats", {}
    return None


async def _on_ready_views():
    client = G["client"]
    try:
        client.add_view(TicketPanelView())
        client.add_view(TicketControlView())
    except Exception:
        pass


def init(bot_globals: dict):
    global G
    G = bot_globals
    client = G["client"]
    client.extra.setdefault("on_ready", []).append(_on_ready_views)
    G["ACTIONS"].update({
        "setup_tickets": act_setup_tickets,
        "close_ticket": act_close_ticket,
        "ticket_stats": act_ticket_stats,
    })
    G["EXTRA_ROUTES"].append(_route)
    print("tickets loaded (persistent Open/Claim/Close ticket system)")
