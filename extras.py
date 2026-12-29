"""
extras.py: instant zero-LLM utility & staff commands for Pomma.

  listen promote @member       move a member one safe step UP RANK_LADDER (also /promote)
  listen serverinfo            instant server & security overview (also /serverinfo)
  listen whois @member         instant member dossier: age, roles, strikes, quarantine (also /whois)
"""
import re
from typing import Optional

import discord

G = {}


async def act_promote(msg, member=None, target=None, **_):
    """Move a member one step UP RANK_LADDER, skipping protected/unassignable ranks."""
    query = target if target is not None else member
    guild = msg.guild
    if query is None or not str(query).strip():
        return "Tell me who to promote, sir. Use `promote @member`."
    if isinstance(query, discord.Member):
        target_member = query
    else:
        fm, _, _ = G["make_helpers"](guild)
        target_member = fm(query or "", guild)
    if target_member is None:
        return "I couldn't find that server member, sir. Give me their username or mention."
    client = G["client"]
    if (target_member.id == guild.owner_id or target_member.id in G["OWNER_IDS"] or
            (client.user and target_member.id == client.user.id)):
        return "I can't promote the server owner, a bot owner, or myself, sir."

    rank_ladder = G["RANK_LADDER"]
    rank_label = G["rank_label"]
    ladder_index = {label: i for i, (label, _) in enumerate(rank_ladder)}
    current = [(ladder_index[label], role) for role in target_member.roles
               if (label := rank_label(role)) is not None]
    if not current:
        # No ladder role yet -> give the bottom assignable rank (trial officer)
        next_entry = next(((label, can_assign) for label, can_assign in reversed(rank_ladder)
                           if can_assign), None)
        if next_entry is None:
            return "No assignable rank found in the configured ladder, sir."
        next_label = next_entry[0]
    else:
        current_index = min(index for index, _ in current)
        # Walk UP the ladder (lower index = higher rank), skipping protected ranks
        next_entry = next(((label, can_assign) for label, can_assign in reversed(rank_ladder[:current_index])
                           if can_assign), None)
        if next_entry is None:
            return f"{target_member.mention} is already at the top assignable rank, sir."
        next_label = next_entry[0]

    target_role = next((role for role in guild.roles if rank_label(role) == next_label), None)
    if target_role is None:
        return f"I couldn't find the next safe rank role `{next_label}`, so I left {target_member.mention} unchanged, sir."

    me = guild.me
    if me is None or not me.guild_permissions.manage_roles:
        return "I need Manage Roles permission to promote members, sir."
    if target_member.top_role >= me.top_role:
        return "My top role must be above that member's top role before I can promote them, sir."
    if target_role >= me.top_role:
        return f"My top role must be above `{target_role.name}` before I can assign it, sir."
    ladder_roles = [role for _, role in current]
    if any(role >= me.top_role for role in ladder_roles):
        return "My top role must be above every ladder role I need to swap. I left the member unchanged, sir."

    ladder_role_ids = {role.id for role in guild.roles if rank_label(role)}
    kept_roles = [role for role in target_member.roles if role.id not in ladder_role_ids]
    new_roles = kept_roles + [target_role]
    try:
        await target_member.edit(roles=new_roles, reason="Promoted one step on the configured rank ladder by the owner")
    except discord.Forbidden:
        return "Discord blocked the role change. Check my Manage Roles permission and role position, sir."
    except discord.HTTPException:
        return "Discord couldn't apply the role change. Check the server audit log, sir."
    return f"Promoted {target_member.mention} to **{target_role.name}**."


async def act_serverinfo(msg, **_):
    """Instant server & security summary."""
    g = msg.guild
    bots = sum(m.bot for m in g.members)
    humans = (g.member_count or len(g.members)) - bots
    text_ch = len(g.text_channels)
    voice_ch = len(g.voice_channels)
    cats = len(g.categories)
    sec = G["load_security"]()
    armed = [k for k in sorted(G["registry"]) if k != "adhoc"]
    q_count = len(G["load_state"]("quarantine", {}).get(str(g.id), {}))
    an_mode = sec.get("antinuke", {}).get("punishment", "quarantine")
    cid = sec.get("log_channels", {}).get(str(g.id))
    log_text = f"<#{cid}>" if cid else "unset"
    created_ts = int(g.created_at.timestamp()) if g.created_at else 0
    return (
        f"**{g.name}** (`{g.id}`)\n"
        f"**Owner:** <@{g.owner_id}> · **Created:** <t:{created_ts}:R>\n"
        f"**Members:** {g.member_count} total ({humans} humans, {bots} bots)\n"
        f"**Layout:** {text_ch} text · {voice_ch} voice · {cats} categories · {len(g.roles) - 1} roles\n"
        f"**Boost:** Tier {g.premium_tier} ({g.premium_subscription_count or 0} boosts) · **Verification:** `{g.verification_level}`\n"
        f"**Security:** armed `{', '.join(armed) if armed else 'none'}` · antinuke `{an_mode}` · "
        f"quarantined `{q_count}` · whitelisted `{len(sec.get('whitelist', []))}` · log {log_text}"
    )


async def act_whois(msg, target="", **_):
    """Instant member dossier: age, join date, roles, trusted/quarantine/strikes."""
    g = msg.guild
    q = str(target or "").strip()
    if not q:
        m = msg.author
    else:
        fm, _, _ = G["make_helpers"](g)
        m = fm(q, g)
    if m is None:
        return f"I couldn't find `{q}`, sir."
    now = discord.utils.utcnow()
    age_days = (now - m.created_at).days if m.created_at else 0
    created_ts = int(m.created_at.timestamp()) if m.created_at else 0
    joined_ts = int(m.joined_at.timestamp()) if getattr(m, "joined_at", None) else 0
    roles = [r.mention for r in reversed(m.roles) if not r.is_default()]
    roles_text = ", ".join(roles[:12]) + (f" (+{len(roles) - 12} more)" if len(roles) > 12 else "") if roles else "none"
    trusted = G["is_trusted"](g, m.id)
    q_rec = G["load_state"]("quarantine", {}).get(str(g.id), {}).get(str(m.id))
    strikes = G["load_state"]("automod_strikes", {}).get(f"{g.id}:{m.id}", 0)
    flags = []
    if m.bot:
        flags.append("BOT")
    if m.id == g.owner_id:
        flags.append("SERVER OWNER")
    if trusted:
        flags.append("TRUSTED")
    if q_rec:
        flags.append(f"QUARANTINED ({len(q_rec.get('roles', []))} roles saved)")
    if age_days < 7:
        flags.append("NEW ACCOUNT (<7d)")
    if getattr(m, "timed_out_until", None) and m.timed_out_until > now:
        flags.append(f"TIMED OUT until <t:{int(m.timed_out_until.timestamp())}:t>")
    flag_text = " · ".join(flags) if flags else "normal member"
    return (
        f"**{m}** (`{m.id}`)\n"
        f"**Status:** {flag_text}\n"
        f"**Created:** <t:{created_ts}:D> ({age_days}d ago)\n"
        f"**Joined:** " + (f"<t:{joined_ts}:D> (<t:{joined_ts}:R>)" if joined_ts else "unknown") + "\n"
        f"**Automod strikes:** {strikes}\n"
        f"**Roles ({len(roles)}):** {roles_text}"
    )


def _route(orig: str, t: str):
    if re.fullmatch(r"(?:server ?info|server ?stats|guild ?info)", t):
        return "serverinfo", {}
    mm = re.fullmatch(r"(?:whois|user ?info|member ?info|info)(?:\s+(.+))?", t)
    if mm and mm.group(1):
        return "whois", {"target": mm.group(1).strip()}
    if re.fullmatch(r"(?:whois|user ?info|member ?info)", t):
        return "whois", {"target": ""}
    mm = re.fullmatch(r"(?:promote|rank up|raise(?: the)? rank of)\s+(.+?)[.!]?", t)
    if mm:
        target = mm.group(1).strip()
        if target and not re.search(r"\b(?:all|everyone|everybody)\b", target):
            return "promote", {"target": target}
    return None


def init(bot_globals: dict):
    global G
    G = bot_globals
    G["ACTIONS"]["promote"] = act_promote
    G["ACTIONS"]["serverinfo"] = act_serverinfo
    G["ACTIONS"]["whois"] = act_whois
    G["EXTRA_ROUTES"].append(_route)
    slash = G["slash"]
    begin = G["_begin"]

    @slash("promote", "Move a member up one step in the configured rank order", member="Member to promote")
    async def s_promote(i: discord.Interaction, member: discord.Member):
        ctx = await begin(i)
        await ctx.reply(await act_promote(ctx, member=member))

    @slash("serverinfo", "Show server layout, members, and security summary")
    async def s_serverinfo(i: discord.Interaction):
        ctx = await begin(i)
        await ctx.reply(await act_serverinfo(ctx))

    @slash("whois", "Inspect a member's account age, roles, strikes, and quarantine status", member="Member to inspect")
    async def s_whois(i: discord.Interaction, member: Optional[discord.Member] = None):
        ctx = await begin(i)
        await ctx.reply(await act_whois(ctx, target=member.id if member else i.user.id))

    print("extras loaded (promote, serverinfo, whois)")
