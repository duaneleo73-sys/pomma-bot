# 'automatic antinuke'

async def setup():
    A = discord.AuditLogAction
    DANGEROUS_PERMS = (
        "administrator", "manage_guild", "manage_roles",
        "manage_channels", "ban_members", "kick_members", "manage_webhooks",
    )
    CRITICAL_PERMS = ("administrator", "manage_guild", "manage_roles", "manage_channels")
    ACTION_NAMES = {
        A.channel_delete: "channel_delete",
        A.channel_create: "channel_create",
        A.role_delete: "role_delete",
        A.role_create: "role_create",
        A.role_update: "role_update",
        A.member_role_update: "member_role_update",
        A.ban: "ban",
        A.kick: "kick",
        A.webhook_create: "webhook_create",
        A.bot_add: "bot_add",
        A.member_prune: "member_prune",
        A.emoji_delete: "emoji_delete",
    }

    seen_ids = set()
    seen_order = []
    # (guild_id, user_id, action_key) -> [timestamps]
    events = {}
    # (guild_id, user_id) -> last_punish_ts
    punished = {}
    # (guild_id, action_key) -> lock
    locks = {}
    prune_checks = {}

    def remember_id(eid):
        if eid in seen_ids:
            return False
        seen_ids.add(eid)
        seen_order.append(eid)
        if len(seen_order) > 1000:
            seen_ids.discard(seen_order.pop(0))
        return True

    def added_dangerous_perm(entry):
        before = getattr(entry.before, "permissions", None)
        after = getattr(entry.after, "permissions", None)
        if before is None or after is None:
            return False
        return any(getattr(after, p, False) and not getattr(before, p, False) for p in DANGEROUS_PERMS)

    def added_critical_perm(entry):
        before = getattr(entry.before, "permissions", None)
        after = getattr(entry.after, "permissions", None)
        if before is None or after is None:
            return False
        return any(getattr(after, p, False) and not getattr(before, p, False) for p in CRITICAL_PERMS)

    def role_is_dangerous(role):
        permissions = getattr(role, "permissions", None)
        return bool(permissions and any(getattr(permissions, name, False) for name in DANGEROUS_PERMS))

    def role_is_critical(role):
        permissions = getattr(role, "permissions", None)
        return bool(permissions and any(getattr(permissions, name, False) for name in CRITICAL_PERMS))

    def entry_creates_critical_role(entry):
        return role_is_critical(entry.target) or role_is_critical(getattr(entry, "after", None))

    def entry_creates_dangerous_role(entry):
        return role_is_dangerous(entry.target) or role_is_dangerous(getattr(entry, "after", None))

    def added_dangerous_roles(entry):
        before_roles = getattr(entry.before, "roles", None) or []
        after_roles = getattr(entry.after, "roles", None) or []
        before_ids = {role.id for role in before_roles if getattr(role, "id", None)}
        return [role for role in after_roles
                if getattr(role, "id", None) not in before_ids and role_is_dangerous(role)]

    def added_critical_roles(entry):
        return [role for role in added_dangerous_roles(entry) if role_is_critical(role)]

    async def rollback_dangerous_change(guild, action, entry):
        try:
            if action == A.role_create and entry_creates_dangerous_role(entry):
                target_id = getattr(entry.target, "id", 0)
                role = entry.target if callable(getattr(entry.target, "delete", None)) else guild.get_role(target_id)
                if role is not None:
                    await role.delete(reason="antinuke: remove newly created dangerous role")
                    return "deleted newly created dangerous role"
            if action == A.role_update and added_dangerous_perm(entry):
                previous = getattr(entry.before, "permissions", None)
                target_id = getattr(entry.target, "id", 0)
                role = entry.target if callable(getattr(entry.target, "edit", None)) else guild.get_role(target_id)
                if previous is not None and role is not None:
                    await role.edit(permissions=previous, reason="antinuke: revert dangerous role permissions")
                    return "restored role permissions"
            if action == A.member_role_update:
                roles = added_dangerous_roles(entry)
                target_id = getattr(entry.target, "id", None)
                member = (guild.get_member(target_id) if target_id else None)
                if member is None and isinstance(entry.target, discord.Member):
                    member = entry.target
                if member and roles:
                    await member.remove_roles(*roles, reason="antinuke: remove dangerous role grant")
                    return f"removed {len(roles)} dangerous role grant(s)"
        except discord.HTTPException as error:
            return f"rollback failed (HTTP {error.status})"
        except AttributeError:
            return "rollback failed; Discord did not return the target object"
        return "rollback unavailable; check bot role hierarchy"

    async def punish(guild, uid, action_key, count, limit, target_obj=None, rollback_note=None):
        now_ts = time.time()
        pkey = (guild.id, uid)
        if now_ts - punished.get(pkey, 0) < 30:
            return
        punished[pkey] = now_ts
        reason = f"antinuke: {action_key} ({count}/{limit})"
        member = guild.get_member(uid)
        mode = load_security().get("antinuke", {}).get("punishment", "quarantine")
        outcome = "failed"
        if mode == "quarantine":
            outcome = await quarantine_member(guild, member or discord.Object(id=uid), reason=reason)
        else:
            try:
                await guild.ban(member or discord.Object(id=uid), delete_message_seconds=3600, reason=reason)
                outcome = "banned"
            except discord.HTTPException:
                if member is not None:
                    outcome = await quarantine_member(guild, member, reason=f"{reason} (ban fallback)")
                else:
                    outcome = "FAILED (move bot role higher!)"
        extra = f"\n**Rollback:** {rollback_note}" if rollback_note else ""
        if action_key == "bot_add" and target_obj is not None and not is_trusted(guild, getattr(target_obj, "id", 0)):
            try:
                await guild.ban(target_obj, delete_message_seconds=86400, reason="antinuke: unauthorized bot")
                extra = f"\nRogue bot `{target_obj}` was also banned."
            except discord.HTTPException:
                extra = f"\nFailed to ban rogue bot `{target_obj}`."
        await sec_log(
            guild,
            "Antinuke Triggered",
            f"**Actor:** <@{uid}> (`{uid}`)\n"
            f"**Action:** `{action_key}` ({count} in window, limit {limit})\n"
            f"**Mode:** `{mode}`\n"
            f"**Result:** {outcome}{extra}",
        )

    async def check(guild, action):
        if not guild or not scope_enabled(guild, "anti_nuke"):
            return
        action_key = ACTION_NAMES.get(action)
        if not action_key:
            return
        lock = locks.setdefault((guild.id, action_key), asyncio.Lock())
        async with lock:
            await asyncio.sleep(0.8)
            cfg = load_security().get("antinuke", {})
            window = int(cfg.get("window", 60))
            configured_limit = max(1, int(cfg.get("limits", {}).get(action_key, 3)))
            now = discord.utils.utcnow()
            now_ts = time.time()
            try:
                async for e in guild.audit_logs(limit=100, action=action):
                    if (now - e.created_at).total_seconds() > window:
                        break
                    if not remember_id(e.id):
                        continue
                    if e.user is None:
                        continue
                    uid = e.user.id
                    if is_trusted(guild, uid):
                        continue
                    entry_limit = configured_limit
                    rollback_note = None
                    if action == A.role_update:
                        if not added_dangerous_perm(e):
                            continue
                        rollback_note = await rollback_dangerous_change(guild, action, e)
                        if added_critical_perm(e):
                            entry_limit = 1
                    elif action == A.role_create and entry_creates_dangerous_role(e):
                        rollback_note = await rollback_dangerous_change(guild, action, e)
                        if entry_creates_critical_role(e):
                            entry_limit = 1
                    elif action == A.member_role_update:
                        if not added_dangerous_roles(e):
                            continue
                        rollback_note = await rollback_dangerous_change(guild, action, e)
                        if added_critical_roles(e):
                            entry_limit = 1
                    if rollback_note and entry_limit > 1:
                        await sec_log(
                            guild,
                            "Antinuke Reverted Dangerous Change",
                            f"**Actor:** <@{uid}> (`{uid}`)\n"
                            f"**Action:** `{action_key}`\n"
                            f"**Rollback:** {rollback_note}\n"
                            f"Repeated dangerous actions reach the configured limit ({entry_limit}) and trigger quarantine.",
                            colour=0xf39c12,
                        )
                    ekey = (guild.id, uid, action_key)
                    hist = [t for t in events.get(ekey, []) if now_ts - t <= window]
                    hist.append(now_ts)
                    events[ekey] = hist
                    if len(hist) >= entry_limit:
                        await punish(guild, uid, action_key, len(hist), entry_limit, e.target, rollback_note)
                        events[ekey] = []
            except discord.HTTPException:
                pass

    async def ch_del(channel):
        await check(channel.guild, A.channel_delete)

    async def ch_new(channel):
        await check(channel.guild, A.channel_create)

    async def ro_del(role):
        if role.name == "Quarantined":
            try:
                await ensure_quarantine_role(role.guild)
            except discord.HTTPException:
                pass
        await check(role.guild, A.role_delete)

    async def ro_new(role):
        await check(role.guild, A.role_create)

    async def ro_upd(before, after):
        if before.permissions != after.permissions:
            await check(after.guild, A.role_update)

    async def member_roles(before, after):
        if {role.id for role in before.roles} != {role.id for role in after.roles}:
            await check(after.guild, A.member_role_update)

    async def banned(guild, user):
        await check(guild, A.ban)

    async def left(member):
        guild = member.guild
        await check(guild, A.kick)
        # Discord reports each pruned member as a leave. Check the prune audit
        # action once per short burst so mass-prunes are caught without a scan
        # for every departing member.
        now_ts = time.time()
        if now_ts - prune_checks.get(guild.id, 0) >= 2:
            prune_checks[guild.id] = now_ts
            asyncio.create_task(check(guild, A.member_prune))

    async def webhooks(channel):
        await check(channel.guild, A.webhook_create)

    async def bot_join(member):
        if member.bot and not is_trusted(member.guild, member.id):
            await check(member.guild, A.bot_add)

    async def emojis(guild, before, after):
        if len(after) < len(before):
            await check(guild, A.emoji_delete)

    on("guild_channel_delete", ch_del)
    on("guild_channel_create", ch_new)
    on("guild_role_delete", ro_del)
    on("guild_role_create", ro_new)
    on("guild_role_update", ro_upd)
    on("member_update", member_roles)
    on("member_ban", banned)
    on("member_remove", left)
    on("webhooks_update", webhooks)
    on("member_join", bot_join)
    on("guild_emojis_update", emojis)
    return "Antinuke armed."

