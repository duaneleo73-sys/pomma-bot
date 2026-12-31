"""Temporary, restart-safe server lockdowns for Pomma."""
import asyncio
import time
from typing import Literal, Optional

import discord

G = {}
LOCKDOWN_STATE = "manual_lockdown"
MAX_LOCKDOWN_MINUTES = 24 * 60
_tasks = {}
_locks = {}


def _records():
    data = G["load_state"](LOCKDOWN_STATE, {})
    return data if isinstance(data, dict) else {}


def _record(guild):
    entry = _records().get(str(guild.id), {})
    return entry if isinstance(entry, dict) else {}


def _save(guild, entry=None):
    records = _records()
    if entry is None:
        records.pop(str(guild.id), None)
    else:
        records[str(guild.id)] = entry
    G["save_state"](LOCKDOWN_STATE, records)


def _permission_keys(channel):
    if isinstance(channel, discord.ForumChannel):
        return ("create_public_threads", "create_private_threads", "send_messages_in_threads")
    return ("send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads")


def _snapshot(channel, guild):
    overwrite = channel.overwrites_for(guild.default_role)
    return {key: getattr(overwrite, key) for key in _permission_keys(channel)}


async def _lock_channel(channel, guild):
    overwrite = channel.overwrites_for(guild.default_role)
    keys = _permission_keys(channel)
    if all(getattr(overwrite, key) is False for key in keys):
        return False
    overwrite.update(**{key: False for key in keys})
    await channel.set_permissions(guild.default_role, overwrite=overwrite, reason="Pomma temporary emergency lockdown")
    return True


async def _restore_channel(channel, guild, saved):
    overwrite = channel.overwrites_for(guild.default_role)
    restore = {
        key: value for key, value in saved.items()
        if key in _permission_keys(channel) and getattr(overwrite, key) is False and value is not False
    }
    if not restore:
        return False
    overwrite.update(**restore)
    await channel.set_permissions(guild.default_role, overwrite=overwrite, reason="Pomma lockdown ended")
    return True


async def _restore_channels(guild, entry):
    channels_by_id = {str(channel.id): channel for channel in G["_lockable"](guild)}
    jobs = []
    for channel_id, saved in entry.get("channels", {}).items():
        channel = channels_by_id.get(str(channel_id))
        if channel is not None and isinstance(saved, dict):
            jobs.append(_restore_channel(channel, guild, saved))
    results = await G["run_parallel"](jobs, limit=5) if jobs else []
    return sum(isinstance(result, Exception) for result in results)


async def _auto_restore(guild):
    try:
        while True:
            entry = _record(guild)
            if not entry.get("active"):
                return
            deadline = entry.get("until", 0)
            deadline = deadline if isinstance(deadline, (int, float)) else 0
            delay = deadline - time.time()
            if delay > 0:
                await asyncio.sleep(delay)
                continue
            async with _locks.setdefault(guild.id, asyncio.Lock()):
                entry = _record(guild)
                if not entry.get("active"):
                    return
                deadline = entry.get("until", 0)
                if isinstance(deadline, (int, float)) and deadline > time.time():
                    continue
                failed = await _restore_channels(guild, entry)
                if failed:
                    now = time.time()
                    if now - entry.get("last_warning", 0) >= 300:
                        await G["sec_log"](
                            guild,
                            "Lockdown Restore Delayed",
                            f"Could not restore {failed} channel(s). Pomma will retry in one minute; "
                            "check its Manage Channels permission and role hierarchy.",
                            colour=0xf39c12,
                        )
                        entry["last_warning"] = now
                    entry["until"] = now + 60
                    _save(guild, entry)
                    continue
                _save(guild)
                _tasks.pop(guild.id, None)
                await G["sec_log"](
                    guild,
                    "Temporary Lockdown Ended",
                    "The saved @everyone channel permissions were restored.",
                    colour=0x2ecc71,
                )
                return
    except asyncio.CancelledError:
        raise


def _schedule_restore(guild):
    old = _tasks.get(guild.id)
    if old and not old.done():
        old.cancel()
    _tasks[guild.id] = asyncio.create_task(_auto_restore(guild))


async def start_lockdown(guild, minutes=30):
    async with _locks.setdefault(guild.id, asyncio.Lock()):
        return await _start_lockdown(guild, minutes)


async def _start_lockdown(guild, minutes=30):
    if not isinstance(minutes, int) or not 1 <= minutes <= MAX_LOCKDOWN_MINUTES:
        return f"Choose a lockdown duration from 1 to {MAX_LOCKDOWN_MINUTES} minutes."
    current = _record(guild)
    shields = G["load_state"]("raid_shield", {})
    raid_shield = shields.get(str(guild.id), {}) if isinstance(shields, dict) else {}
    if not current.get("active") and isinstance(raid_shield, dict) and raid_shield.get("active"):
        return "An automatic raid shield is already active. Let it finish or check `/health` before starting a manual lockdown."

    channels = G["_lockable"](guild)
    if not channels:
        return "There are no text or forum channels to lock in this server."
    if not current.get("active"):
        current = {
            "active": True,
            "started": time.time(),
            "channels": {str(channel.id): _snapshot(channel, guild) for channel in channels},
        }
    else:
        saved = current.get("channels")
        if not isinstance(saved, dict):
            return "The saved lockdown snapshot is invalid; I left the server unchanged."
        for channel in channels:
            saved.setdefault(str(channel.id), _snapshot(channel, guild))
    current["until"] = time.time() + minutes * 60
    _save(guild, current)
    _schedule_restore(guild)

    results = await G["run_parallel"]([_lock_channel(channel, guild) for channel in channels], limit=5)
    locked = sum(result is True for result in results)
    failed = sum(isinstance(result, Exception) for result in results)
    return (f"Temporary lockdown active for {minutes} minute(s): locked {locked} channel(s)"
            + (f"; {failed} failed, and automatic retries are enabled." if failed else ".")
            + " Use `/lockdown action:end` to restore early.")


async def end_lockdown(guild):
    task = _tasks.get(guild.id)
    current = asyncio.current_task()
    if task and task is not current and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async with _locks.setdefault(guild.id, asyncio.Lock()):
        entry = _record(guild)
        if not entry.get("active"):
            return "No temporary lockdown is active."
        failed = await _restore_channels(guild, entry)
        if failed:
            entry["until"] = time.time() + 60
            _save(guild, entry)
            _schedule_restore(guild)
            return f"Restored what I could, but {failed} channel(s) failed. I’ll retry in one minute."
        _save(guild)
        _tasks.pop(guild.id, None)
    return "Temporary lockdown ended; saved @everyone permissions were restored."


def lockdown_status(guild):
    entry = _record(guild)
    if not entry.get("active"):
        return "No temporary lockdown is active."
    until = entry.get("until", time.time())
    remaining = max(0, int(until - time.time())) if isinstance(until, (int, float)) else 0
    channels = entry.get("channels", {})
    count = len(channels) if isinstance(channels, dict) else 0
    return (f"Temporary lockdown is active on {count} channel(s); automatic restore in "
            f"{remaining // 60}m {remaining % 60}s. Use `/lockdown action:end` to end it early.")


async def _on_channel_create(channel):
    guild = getattr(channel, "guild", None)
    if guild is None or channel not in G["_lockable"](guild):
        return
    async with _locks.setdefault(guild.id, asyncio.Lock()):
        entry = _record(guild)
        if not entry.get("active"):
            return
        channels = entry.setdefault("channels", {})
        shield_state = G["load_state"]("raid_shield", {})
        shield = shield_state.get(str(guild.id), {}) if isinstance(shield_state, dict) else {}
        shield_channels = shield.get("channels", {}) if isinstance(shield, dict) else {}
        saved = shield_channels.get(str(channel.id)) if isinstance(shield_channels, dict) else None
        channels.setdefault(str(channel.id), saved if isinstance(saved, dict) else _snapshot(channel, guild))
        _save(guild, entry)
        try:
            await _lock_channel(channel, guild)
        except discord.HTTPException:
            await G["sec_log"](
                guild,
                "Lockdown Could Not Lock New Channel",
                f"Pomma could not lock {channel.mention}; check Manage Channels and role hierarchy.",
                colour=0xf39c12,
            )


async def _on_ready():
    for guild in G["client"].guilds:
        if _record(guild).get("active"):
            _schedule_restore(guild)


def init(bot_globals):
    global G
    G = bot_globals
    client = G["client"]
    client.extra.setdefault("on_ready", []).append(_on_ready)
    key = "on_guild_channel_create"
    client.extra.setdefault(key, []).append(_on_channel_create)
    G["registry"].setdefault("lockdown", []).append((key, _on_channel_create))

    slash = G["slash"]

    @slash("lockdown", "Start, end, or inspect a temporary server lockdown",
           action="Action to perform", minutes="Lock duration (1 to 1,440 minutes)")
    async def s_lockdown(
        interaction: discord.Interaction,
        action: Literal["start", "end", "status"],
        minutes: Optional[int] = 30,
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if action == "start":
            result = await start_lockdown(interaction.guild, 30 if minutes is None else minutes)
        elif action == "end":
            result = await end_lockdown(interaction.guild)
        else:
            result = lockdown_status(interaction.guild)
        await interaction.followup.send(result, ephemeral=True)
