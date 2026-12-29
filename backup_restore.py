"""
backup_restore.py: automated server backups & safe missing-item restore for Pomma.

  listen backup now          create a full snapshot (roles, categories, channels, overwrites)
  listen backup list         list saved snapshots for this server
  listen restore missing     safely recreate ONLY missing roles, categories, and channels
                             from the latest snapshot (never deletes existing items)

Automatically snapshots every guild every 6 hours, keeping the last 5 snapshots per guild.
Stored in backups/.
"""
import asyncio
import json
import re
import time
from pathlib import Path

import discord

G = {}
BACKUP_DIR = Path(__file__).parent / "backups"
AUTO_INTERVAL_SEC = 6 * 3600
KEEP_SNAPSHOTS = 5
_auto_task = None


def snapshot_guild(guild: discord.Guild) -> dict:
    """Serialize roles, categories, channels, and role overwrites into a plain JSON dict."""
    def _serialize_overwrites(ch):
        out = {}
        for target, ow in ch.overwrites.items():
            if isinstance(target, discord.Role):
                allow, deny = ow.pair()
                key = "@everyone" if target.is_default() else target.name
                out[key] = {"allow": allow.value, "deny": deny.value}
        return out

    return {
        "guild_id": guild.id,
        "name": guild.name,
        "ts": int(time.time()),
        "roles": [
            {
                "name": r.name,
                "colour": r.colour.value,
                "hoist": r.hoist,
                "mentionable": r.mentionable,
                "permissions": r.permissions.value,
                "position": r.position,
            }
            for r in sorted(guild.roles, key=lambda x: x.position)
            if not r.is_default() and not r.managed
        ],
        "categories": [
            {
                "name": c.name,
                "position": c.position,
                "overwrites": _serialize_overwrites(c),
            }
            for c in sorted(guild.categories, key=lambda x: x.position)
        ],
        "channels": [
            {
                "name": c.name,
                "type": str(c.type),
                "category": c.category.name if c.category else None,
                "position": c.position,
                "topic": getattr(c, "topic", None),
                "slowmode": getattr(c, "slowmode_delay", 0),
                "nsfw": getattr(c, "nsfw", False),
                "overwrites": _serialize_overwrites(c),
            }
            for c in sorted(guild.channels, key=lambda x: x.position)
            if not isinstance(c, discord.CategoryChannel)
        ],
    }


def save_snapshot(guild: discord.Guild) -> Path:
    BACKUP_DIR.mkdir(exist_ok=True)
    snap = snapshot_guild(guild)
    latest = BACKUP_DIR / f"{guild.id}.json"
    hist_path = BACKUP_DIR / f"{guild.id}-{snap['ts']}.json"
    payload = json.dumps(snap, indent=2)
    latest.write_text(payload)
    hist_path.write_text(payload)
    # Prune old timestamped snapshots
    snaps = sorted(BACKUP_DIR.glob(f"{guild.id}-*.json"))
    for old in snaps[:-KEEP_SNAPSHOTS]:
        try:
            old.unlink()
        except OSError:
            pass
    return hist_path


def diff_missing(guild: discord.Guild, snap: dict) -> dict:
    """Return roles, categories, and channels present in snapshot but missing from guild."""
    role_names = {r.name for r in guild.roles}
    cat_names = {c.name for c in guild.categories}
    chan_keys = {(c.name, str(c.type)) for c in guild.channels if not isinstance(c, discord.CategoryChannel)}
    return {
        "roles": [r for r in snap.get("roles", []) if r["name"] not in role_names],
        "categories": [c for c in snap.get("categories", []) if c["name"] not in cat_names],
        "channels": [c for c in snap.get("channels", []) if (c["name"], c["type"]) not in chan_keys],
    }


async def restore_missing(guild: discord.Guild, snap: dict) -> dict:
    missing = diff_missing(guild, snap)
    created_roles = created_cats = created_chans = failed = 0
    me = guild.me

    # 1. Roles
    for r in missing["roles"]:
        try:
            perms = discord.Permissions(int(r.get("permissions", 0)))
            # Never restore administrator on a non-existing role without explicit care
            if me and not me.guild_permissions.administrator:
                perms.administrator = False
            await guild.create_role(
                name=r["name"],
                colour=discord.Colour(int(r.get("colour", 0))),
                hoist=bool(r.get("hoist", False)),
                mentionable=bool(r.get("mentionable", False)),
                permissions=perms,
                reason="backup restore (missing role)",
            )
            created_roles += 1
        except discord.HTTPException:
            failed += 1

    def _build_overwrites(ow_map: dict):
        out = {}
        for rname, vals in (ow_map or {}).items():
            role = guild.default_role if rname == "@everyone" else discord.utils.get(guild.roles, name=rname)
            if role is not None:
                allow = discord.Permissions(int(vals.get("allow", 0)))
                deny = discord.Permissions(int(vals.get("deny", 0)))
                out[role] = discord.PermissionOverwrite.from_pair(allow, deny)
        return out

    # 2. Categories
    for c in missing["categories"]:
        try:
            await guild.create_category(
                c["name"],
                overwrites=_build_overwrites(c.get("overwrites", {})),
                reason="backup restore (missing category)",
            )
            created_cats += 1
        except discord.HTTPException:
            failed += 1

    # 3. Channels
    for c in missing["channels"]:
        try:
            cat = discord.utils.get(guild.categories, name=c["category"]) if c.get("category") else None
            ow = _build_overwrites(c.get("overwrites", {}))
            ctype = c.get("type", "text")
            if ctype == "voice":
                await guild.create_voice_channel(c["name"], category=cat, overwrites=ow, reason="backup restore")
            elif ctype == "stage_voice":
                await guild.create_stage_channel(c["name"], category=cat, overwrites=ow, reason="backup restore")
            else:
                await guild.create_text_channel(
                    c["name"],
                    category=cat,
                    overwrites=ow,
                    topic=c.get("topic") or None,
                    slowmode_delay=int(c.get("slowmode", 0) or 0),
                    nsfw=bool(c.get("nsfw", False)),
                    reason="backup restore",
                )
            created_chans += 1
        except discord.HTTPException:
            failed += 1

    return {"roles": created_roles, "categories": created_cats, "channels": created_chans, "failed": failed}


async def act_backup_now(msg, **_):
    snap_path = save_snapshot(msg.guild)
    snap = json.loads(snap_path.read_text())
    return (
        f"Saved full backup snapshot (`{snap_path.name}`): "
        f"**{len(snap['roles'])}** roles, **{len(snap['categories'])}** categories, "
        f"**{len(snap['channels'])}** channels (with permission overwrites)."
    )


async def act_backup_list(msg, **_):
    snaps = sorted(BACKUP_DIR.glob(f"{msg.guild.id}-*.json"), reverse=True) if BACKUP_DIR.exists() else []
    if not snaps:
        latest = BACKUP_DIR / f"{msg.guild.id}.json"
        if not latest.exists():
            return "No backups yet. Run `listen backup now`."
        snaps = [latest]
    lines = []
    for p in snaps[:KEEP_SNAPSHOTS]:
        try:
            d = json.loads(p.read_text())
            lines.append(
                f"- `{p.name}` — <t:{d['ts']}:R> ({len(d['roles'])} roles, "
                f"{len(d['categories'])} cats, {len(d['channels'])} chans)"
            )
        except Exception:
            continue
    return "Saved backups:\n" + "\n".join(lines)


async def act_restore_missing(msg, **_):
    latest = BACKUP_DIR / f"{msg.guild.id}.json"
    if not latest.exists():
        return "No backup found. Run `listen backup now` first."
    snap = json.loads(latest.read_text())
    res = await restore_missing(msg.guild, snap)
    total = res["roles"] + res["categories"] + res["channels"]
    if total == 0 and res["failed"] == 0:
        return "Nothing to restore—every role, category, and channel from the latest backup already exists."
    return (
        f"Restore complete (from <t:{snap['ts']}:R>): "
        f"**{res['roles']}** role(s), **{res['categories']}** categor(y/ies), "
        f"**{res['channels']}** channel(s) recreated"
        + (f", **{res['failed']}** failed." if res["failed"] else ".")
    )


async def _auto_backup_loop():
    client = G["client"]
    await client.wait_until_ready()
    while not client.is_closed():
        await asyncio.sleep(AUTO_INTERVAL_SEC)
        for guild in list(client.guilds):
            try:
                save_snapshot(guild)
            except Exception:
                pass


async def _on_ready_hook():
    global _auto_task
    if _auto_task is None or _auto_task.done():
        _auto_task = asyncio.create_task(_auto_backup_loop())


def _route(orig: str, t: str):
    if re.fullmatch(r"backup now|full backup|take backup", t):
        return "backup_now", {}
    if re.fullmatch(r"backup list|list backups|backups", t):
        return "backup_list", {}
    if re.fullmatch(r"restore missing|restore backup|restore server", t):
        return "restore_missing", {}
    return None


def init(bot_globals: dict):
    global G
    G = bot_globals
    G["ACTIONS"].update({
        "backup_now": act_backup_now,
        "backup_list": act_backup_list,
        "restore_missing": act_restore_missing,
    })
    G["EXTRA_ROUTES"].append(_route)
    G["client"].extra.setdefault("on_ready", []).append(_on_ready_hook)
    print("backup_restore loaded (6h auto-backups + restore missing)")
