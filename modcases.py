"""
modcases.py: persistent moderation warnings & case tracker for Pomma.

  listen warn @user <reason>     record a warning, auto-escalate (3 -> 1h timeout, 5 -> 24h timeout)
  listen warnings @user          list active warnings & recent cases for a user
  listen clearwarnings @user     clear active warnings (keeps history)
  listen case <id>               view a specific moderation case
  listen reason <id> <reason>    edit a case's reason
  listen modstats [@user]        show server or moderator case breakdown

Slash commands: /warn, /warnings, /clearwarnings, /case
State saved in state/modcases.json.
"""
import datetime
import json
import re
import time
from pathlib import Path
from typing import Optional

import discord

G = {}
CASES_FILE = Path(__file__).parent / "state" / "modcases.json"


def _load() -> dict:
    try:
        d = json.loads(CASES_FILE.read_text())
        if isinstance(d, dict):
            return d
    except (OSError, ValueError):
        pass
    return {"guilds": {}}


def _save(data: dict):
    CASES_FILE.parent.mkdir(exist_ok=True)
    CASES_FILE.write_text(json.dumps(data, indent=2))


def _guild_bucket(data: dict, guild_id: int) -> dict:
    return data.setdefault("guilds", {}).setdefault(str(guild_id), {"next_id": 1, "cases": []})


def add_case(guild_id: int, action: str, target_id: int, target_name: str,
             mod_id: int, mod_name: str, reason: str, active: bool = True) -> dict:
    data = _load()
    bucket = _guild_bucket(data, guild_id)
    cid = int(bucket.get("next_id", 1))
    bucket["next_id"] = cid + 1
    case = {
        "id": cid,
        "action": str(action),
        "target_id": int(target_id),
        "target_name": str(target_name),
        "mod_id": int(mod_id),
        "mod_name": str(mod_name),
        "reason": str(reason or "No reason provided")[:400],
        "active": bool(active),
        "ts": int(time.time()),
    }
    bucket.setdefault("cases", []).append(case)
    # Keep last 2000 cases per guild to avoid unbounded growth
    if len(bucket["cases"]) > 2000:
        bucket["cases"] = bucket["cases"][-2000:]
    _save(data)
    return case


def get_cases(guild_id: int, target_id: Optional[int] = None, active_only: bool = False) -> list:
    data = _load()
    cases = data.get("guilds", {}).get(str(guild_id), {}).get("cases", [])
    out = []
    for c in cases:
        if target_id is not None and int(c.get("target_id", 0)) != int(target_id):
            continue
        if active_only and not c.get("active", True):
            continue
        out.append(c)
    return out


def get_case(guild_id: int, case_id: int) -> Optional[dict]:
    for c in get_cases(guild_id):
        if int(c.get("id", 0)) == int(case_id):
            return c
    return None


def update_case_reason(guild_id: int, case_id: int, reason: str) -> Optional[dict]:
    data = _load()
    cases = data.get("guilds", {}).get(str(guild_id), {}).get("cases", [])
    for c in cases:
        if int(c.get("id", 0)) == int(case_id):
            c["reason"] = str(reason)[:400]
            _save(data)
            return c
    return None


def clear_warnings(guild_id: int, target_id: int) -> int:
    data = _load()
    cases = data.get("guilds", {}).get(str(guild_id), {}).get("cases", [])
    count = 0
    for c in cases:
        if c.get("action") == "warn" and int(c.get("target_id", 0)) == int(target_id) and c.get("active", True):
            c["active"] = False
            count += 1
    if count:
        _save(data)
    return count


def _resolve_uid(guild, target_str):
    if isinstance(target_str, discord.Member):
        return target_str, target_str.id
    q = str(target_str or "").strip()
    if not q:
        return None, None
    fm, _, _ = G["make_helpers"](guild)
    m = fm(q, guild)
    if m is not None:
        return m, m.id
    digits = re.sub(r"\D", "", q)
    if digits:
        return guild.get_member(int(digits)), int(digits)
    return None, None


async def act_warn(msg, target="", reason="No reason provided", **_):
    guild = msg.guild
    member, uid = _resolve_uid(guild, target)
    if not uid:
        return f"Could not find `{target}`."
    if G["is_trusted"](guild, uid):
        return "I can't warn a trusted user or owner."
    name = str(member) if member else str(uid)
    case = add_case(guild.id, "warn", uid, name, msg.author.id, str(msg.author), reason)
    active_warns = [c for c in get_cases(guild.id, target_id=uid, active_only=True) if c["action"] == "warn"]
    wcount = len(active_warns)

    escalation = ""
    if member is not None:
        if wcount >= 5:
            try:
                await member.timeout(datetime.timedelta(hours=24), reason=f"Auto-escalation: {wcount} active warnings")
                add_case(guild.id, "timeout", uid, name, G["client"].user.id if G["client"].user else 0,
                         "Pomma", f"Auto-timeout (24h): {wcount} warnings")
                escalation = "\n**Auto-escalation:** timed out for **24 hours** (5+ warnings)."
            except discord.HTTPException:
                escalation = "\n*(Tried to auto-timeout 24h, missing permissions.)*"
        elif wcount >= 3:
            try:
                await member.timeout(datetime.timedelta(hours=1), reason=f"Auto-escalation: {wcount} active warnings")
                add_case(guild.id, "timeout", uid, name, G["client"].user.id if G["client"].user else 0,
                         "Pomma", f"Auto-timeout (1h): {wcount} warnings")
                escalation = "\n**Auto-escalation:** timed out for **1 hour** (3+ warnings)."
            except discord.HTTPException:
                escalation = "\n*(Tried to auto-timeout 1h, missing permissions.)*"
        try:
            await member.send(
                f"You were warned in **{guild.name}** (Case #{case['id']}).\n"
                f"**Reason:** {case['reason']}\n"
                f"**Active warnings:** {wcount}"
            )
        except discord.HTTPException:
            pass

    sec_log = G.get("sec_log")
    if sec_log:
        await sec_log(
            guild,
            f"Warning Issued · Case #{case['id']}",
            f"**User:** <@{uid}> (`{uid}`)\n"
            f"**Moderator:** {msg.author.mention}\n"
            f"**Reason:** {case['reason']}\n"
            f"**Active warnings:** {wcount}{escalation}",
            colour=0xf1c40f,
        )
    return f"Warned <@{uid}> (**Case #{case['id']}**, {wcount} active warning(s)). Reason: {case['reason']}{escalation}"


async def act_warnings(msg, target="", **_):
    guild = msg.guild
    member, uid = _resolve_uid(guild, target or msg.author.id)
    if not uid:
        return f"Could not find `{target}`."
    cases = get_cases(guild.id, target_id=uid)
    if not cases:
        return f"<@{uid}> has no moderation cases."
    active_w = sum(1 for c in cases if c["action"] == "warn" and c.get("active", True))
    lines = [
        f"- **#{c['id']}** `{c['action']}`{' (cleared)' if c['action'] == 'warn' and not c.get('active', True) else ''} "
        f"— {c['reason'][:90]} (<t:{c['ts']}:R>, by <@{c['mod_id']}>)"
        for c in cases[-15:]
    ]
    return f"Cases for <@{uid}> ({active_w} active warning(s), {len(cases)} total):\n" + "\n".join(lines)


async def act_clearwarnings(msg, target="", **_):
    guild = msg.guild
    _member, uid = _resolve_uid(guild, target)
    if not uid:
        return f"Could not find `{target}`."
    cleared = clear_warnings(guild.id, uid)
    return f"Cleared **{cleared}** active warning(s) for <@{uid}> (history preserved)."


async def act_case(msg, case_id=0, **_):
    c = get_case(msg.guild.id, int(case_id))
    if not c:
        return f"Case `#{case_id}` not found."
    status = "active" if c.get("active", True) else "cleared"
    return (
        f"**Case #{c['id']}** — `{c['action']}` ({status})\n"
        f"**Target:** <@{c['target_id']}> (`{c['target_name']}`)\n"
        f"**Moderator:** <@{c['mod_id']}> (`{c['mod_name']}`)\n"
        f"**When:** <t:{c['ts']}:F> (<t:{c['ts']}:R>)\n"
        f"**Reason:** {c['reason']}"
    )


async def act_reason(msg, case_id=0, reason="", **_):
    if not reason.strip():
        return "Provide a new reason: `listen reason <id> <new reason>`."
    c = update_case_reason(msg.guild.id, int(case_id), reason.strip())
    if not c:
        return f"Case `#{case_id}` not found."
    return f"Updated **Case #{c['id']}** reason to: {c['reason']}"


async def act_modstats(msg, target="", **_):
    cases = get_cases(msg.guild.id)
    if target:
        _m, uid = _resolve_uid(msg.guild, target)
        if not uid:
            return f"Could not find `{target}`."
        cases = [c for c in cases if int(c.get("mod_id", 0)) == uid]
        title = f"Moderation stats for <@{uid}>"
    else:
        title = f"Moderation stats for **{msg.guild.name}**"
    if not cases:
        return f"{title}: no recorded cases yet."
    counts = {}
    for c in cases:
        counts[c["action"]] = counts.get(c["action"], 0) + 1
    breakdown = ", ".join(f"`{k}`: {v}" for k, v in sorted(counts.items()))
    return f"{title} (**{len(cases)}** total cases)\n{breakdown}"


def _route(orig: str, t: str):
    mm = re.fullmatch(r"warn\s+(\S+)(?:\s+(.+))?", orig.strip(), re.I)
    if mm:
        return "warn", {"target": mm.group(1).strip(), "reason": (mm.group(2) or "No reason provided").strip()}
    mm = re.fullmatch(r"(?:warnings|warns|cases)(?:\s+(.+))?", t)
    if mm:
        return "warnings", {"target": (mm.group(1) or "").strip()}
    mm = re.fullmatch(r"(?:clear ?warnings|clear ?warns|unwarn)\s+(.+)", t)
    if mm:
        return "clearwarnings", {"target": mm.group(1).strip()}
    mm = re.fullmatch(r"case\s+#?(\d+)", t)
    if mm:
        return "case", {"case_id": int(mm.group(1))}
    mm = re.fullmatch(r"reason\s+#?(\d+)\s+(.+)", orig.strip(), re.I)
    if mm:
        return "reason", {"case_id": int(mm.group(1)), "reason": mm.group(2).strip()}
    mm = re.fullmatch(r"mod ?stats(?:\s+(.+))?", t)
    if mm:
        return "modstats", {"target": (mm.group(1) or "").strip()}
    return None


def init(bot_globals: dict):
    global G
    G = bot_globals
    G["ACTIONS"].update({
        "warn": act_warn,
        "warnings": act_warnings,
        "clearwarnings": act_clearwarnings,
        "case": act_case,
        "reason": act_reason,
        "modstats": act_modstats,
    })
    G["EXTRA_ROUTES"].append(_route)
    slash = G["slash"]
    begin = G["_begin"]

    @slash("warn", "Warn a member (auto-timeouts at 3 and 5 active warnings)",
           member="Member to warn", reason="Reason for the warning")
    async def s_warn(i: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
        ctx = await begin(i)
        await ctx.reply(await act_warn(ctx, target=member, reason=reason))

    @slash("warnings", "List warnings and cases for a member", member="Member to check")
    async def s_warnings(i: discord.Interaction, member: Optional[discord.Member] = None):
        ctx = await begin(i)
        await ctx.reply(await act_warnings(ctx, target=member.id if member else i.user.id))

    @slash("clearwarnings", "Clear active warnings for a member (keeps history)", member="Member to clear")
    async def s_clearwarnings(i: discord.Interaction, member: discord.Member):
        ctx = await begin(i)
        await ctx.reply(await act_clearwarnings(ctx, target=member.id))

    @slash("case", "View a moderation case by ID", case_id="Case number")
    async def s_case(i: discord.Interaction, case_id: int):
        ctx = await begin(i)
        await ctx.reply(await act_case(ctx, case_id=case_id))

    print("modcases loaded (warn, warnings, clearwarnings, case, reason, modstats)")
