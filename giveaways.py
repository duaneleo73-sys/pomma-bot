"""
giveaways.py: persistent button-based giveaways for Pomma.

  listen giveaway <duration> <prize>   start a giveaway (e.g. `listen giveaway 10m Nitro`)
  listen reroll <message_id>           pick a new random winner for an ended giveaway

Slash command: /giveaway
Survives restarts (state saved in state/giveaways.json).
"""
import asyncio
import json
import random
import re
import time
from pathlib import Path

import discord

G = {}
GIVEAWAYS_FILE = Path(__file__).parent / "state" / "giveaways.json"
_loop_task = None


def parse_duration(s: str):
    """Parse '30s', '10m', '2h', '1d' (or combos like '1h30m') into seconds."""
    s = str(s or "").strip().lower()
    if not s:
        return None
    total = 0
    matched = False
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    for m in re.finditer(r"(\d+)\s*([smhd])", s):
        matched = True
        total += int(m.group(1)) * units[m.group(2)]
    if not matched:
        return None
    return max(10, min(total, 30 * 86400))


def _load() -> dict:
    try:
        d = json.loads(GIVEAWAYS_FILE.read_text())
        if isinstance(d, dict):
            return d
    except (OSError, ValueError):
        pass
    return {"items": {}}


def _save(data: dict):
    GIVEAWAYS_FILE.parent.mkdir(exist_ok=True)
    GIVEAWAYS_FILE.write_text(json.dumps(data, indent=2))


def pick_winner(entries: list):
    return random.choice(entries) if entries else None


class GiveawayView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Join Giveaway", style=discord.ButtonStyle.success,
                       emoji="\U0001f389", custom_id="pomma:giveaway_join")
    async def join(self, interaction: discord.Interaction, _button: discord.ui.Button):
        mid = str(interaction.message.id)
        data = _load()
        item = data.get("items", {}).get(mid)
        if not item:
            return await interaction.response.send_message("This giveaway is no longer active.", ephemeral=True)
        if item.get("ended"):
            return await interaction.response.send_message("This giveaway has already ended.", ephemeral=True)
        entries = item.setdefault("entries", [])
        uid = interaction.user.id
        if uid in entries:
            entries.remove(uid)
            _save(data)
            await interaction.response.send_message("You left the giveaway.", ephemeral=True)
        else:
            entries.append(uid)
            _save(data)
            await interaction.response.send_message(
                f"You entered **{item['prize']}**! ({len(entries)} entries)", ephemeral=True
            )
        # Update embed entry count best-effort
        try:
            embed = interaction.message.embeds[0]
            embed.set_footer(text=f"{len(entries)} entries · Ends")
            await interaction.message.edit(embed=embed)
        except Exception:
            pass


async def _finish_giveaway(mid: str):
    data = _load()
    item = data.get("items", {}).get(mid)
    if not item or item.get("ended"):
        return
    item["ended"] = True
    entries = item.get("entries", [])
    winner_id = pick_winner(entries)
    item["winner"] = winner_id
    _save(data)

    client = G["client"]
    ch = client.get_channel(int(item["channel_id"]))
    if ch is None:
        return
    prize = item["prize"]
    try:
        m = await ch.fetch_message(int(mid))
        embed = discord.Embed(
            title=f"\U0001f389 Giveaway Ended — {prize}",
            description=(
                f"**Winner:** <@{winner_id}>" if winner_id else "No valid entries."
            ) + f"\n**Entries:** {len(entries)}",
            colour=discord.Colour.gold() if winner_id else discord.Colour.dark_grey(),
            timestamp=discord.utils.utcnow(),
        )
        await m.edit(embed=embed, view=None)
    except discord.HTTPException:
        pass
    if winner_id:
        try:
            await ch.send(f"\U0001f38a Congratulations <@{winner_id}>! You won **{prize}**!")
        except discord.HTTPException:
            pass
    else:
        try:
            await ch.send(f"Giveaway for **{prize}** ended with no entries.")
        except discord.HTTPException:
            pass


async def _ticker():
    client = G["client"]
    await client.wait_until_ready()
    while not client.is_closed():
        try:
            now = time.time()
            data = _load()
            for mid, item in list(data.get("items", {}).items()):
                if not item.get("ended") and float(item.get("end_ts", 0)) <= now:
                    await _finish_giveaway(mid)
        except Exception:
            pass
        await asyncio.sleep(5)


async def _on_ready_hook():
    global _loop_task
    try:
        G["client"].add_view(GiveawayView())
    except Exception:
        pass
    if _loop_task is None or _loop_task.done():
        _loop_task = asyncio.create_task(_ticker())


async def act_giveaway(msg, duration="", prize="", **_):
    secs = parse_duration(duration)
    if not secs or not prize.strip():
        return "Usage: `listen giveaway 10m Nitro` (supports `s`, `m`, `h`, `d`)."
    end_ts = int(time.time()) + secs
    embed = discord.Embed(
        title=f"\U0001f389 {prize.strip()}",
        description=(
            f"Click **Join Giveaway** below to enter!\n"
            f"**Ends:** <t:{end_ts}:R> (<t:{end_ts}:t>)\n"
            f"**Hosted by:** {msg.author.mention}"
        ),
        colour=discord.Colour.magenta(),
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="0 entries · Ends")
    sent = await msg.channel.send(embed=embed, view=GiveawayView())
    data = _load()
    data.setdefault("items", {})[str(sent.id)] = {
        "guild_id": msg.guild.id,
        "channel_id": msg.channel.id,
        "prize": prize.strip()[:200],
        "end_ts": end_ts,
        "host_id": msg.author.id,
        "entries": [],
        "ended": False,
        "winner": None,
    }
    _save(data)
    return f"Giveaway started for **{prize.strip()}** (ends <t:{end_ts}:R>). Message ID: `{sent.id}`."


async def act_reroll(msg, message_id="", **_):
    mid = str(message_id).strip()
    data = _load()
    item = data.get("items", {}).get(mid)
    if not item or int(item.get("guild_id", 0)) != msg.guild.id:
        return f"Giveaway `{mid}` not found in this server."
    entries = item.get("entries", [])
    if not entries:
        return "No entries to reroll."
    winner_id = pick_winner(entries)
    item["winner"] = winner_id
    _save(data)
    return f"\U0001f38a Reroll winner for **{item['prize']}**: <@{winner_id}>!"


def _route(orig: str, t: str):
    mm = re.fullmatch(r"(?:start |make |host )?giveaway\s+([0-9smhd]+)\s+(.+)", orig.strip(), re.I)
    if mm:
        return "giveaway", {"duration": mm.group(1), "prize": mm.group(2).strip()}
    mm = re.fullmatch(r"reroll\s+(\d+)", t)
    if mm:
        return "reroll", {"message_id": mm.group(1)}
    return None


def init(bot_globals: dict):
    global G
    G = bot_globals
    client = G["client"]
    G["ACTIONS"].update({"giveaway": act_giveaway, "reroll": act_reroll})
    G["EXTRA_ROUTES"].append(_route)
    client.extra.setdefault("on_ready", []).append(_on_ready_hook)
    slash = G["slash"]
    begin = G["_begin"]

    @slash("giveaway", "Start a persistent button giveaway",
           duration="e.g. 30s, 10m, 2h, 1d", prize="What the winner gets")
    async def s_giveaway(i: discord.Interaction, duration: str, prize: str):
        ctx = await begin(i)
        await ctx.reply(await act_giveaway(ctx, duration=duration, prize=prize))

    print("giveaways loaded (persistent button giveaways + auto-draw + reroll)")
