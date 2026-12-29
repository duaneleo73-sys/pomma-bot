# 'add a antimod system'
# plan: add an antimod system that logs any role changes or bans performed by moderators
# says: I will log every role addition/removal and ban/unban done by members with the Moderator role into the #mod-only-chat channel; this will continue after restarts.
async def setup():
    async def log_mod_action(action, target, executor, reason=None):
        channel = find_channel("mod-only-chat", executor.guild)
        if not channel:
            return
        embed = discord.Embed(title="Antimod Alert", colour=discord.Colour.red(), timestamp=discord.utils.utcnow())
        embed.add_field(name="Action", value=action, inline=False)
        embed.add_field(name="Target", value=target.mention if hasattr(target, "mention") else str(target), inline=False)
        embed.add_field(name="Executor", value=executor.mention, inline=False)
        if reason:
            embed.add_field(name="Reason", value=reason, inline=False)
        await channel.send(embed=embed)

    async def on_member_update(before, after):
        mod_role = find_role("Moderator", after.guild)
        if not mod_role:
            return
        # role changes
        added = [r for r in after.roles if r not in before.roles]
        removed = [r for r in before.roles if r not in after.roles]
        executor = None
        # check audit log for role update
        async for entry in after.guild.audit_logs(limit=5, action=discord.AuditLogAction.member_role_update):
            if entry.target.id == after.id and entry.created_at > discord.utils.utcnow() - datetime.timedelta(seconds=5):
                executor = entry.user
                break
        if executor and executor.id not in OWNER_IDS and mod_role in executor.roles:
            for r in added:
                await log_mod_action(f"Role Added: {r.name}", after, executor)
            for r in removed:
                await log_mod_action(f"Role Removed: {r.name}", after, executor)

    async def on_member_ban(guild, user):
        mod_role = find_role("Moderator", guild)
        if not mod_role:
            return
        executor = None
        async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.ban):
            if entry.target.id == user.id and entry.created_at > discord.utils.utcnow() - datetime.timedelta(seconds=5):
                executor = entry.user
                break
        if executor and executor.id not in OWNER_IDS and mod_role in executor.roles:
            await log_mod_action("Member Banned", user, executor, reason=entry.reason)

    async def on_member_unban(guild, user):
        mod_role = find_role("Moderator", guild)
        if not mod_role:
            return
        executor = None
        async for entry in guild.audit_logs(limit=5, action=discord.AuditLogAction.unban):
            if entry.target.id == user.id and entry.created_at > discord.utils.utcnow() - datetime.timedelta(seconds=5):
                executor = entry.user
                break
        if executor and executor.id not in OWNER_IDS and mod_role in executor.roles:
            await log_mod_action("Member Unbanned", user, executor, reason=entry.reason)

    on("member_update", on_member_update)
    on("member_ban", on_member_ban)
    on("member_unban", on_member_unban)
    return "Antimod system is now monitoring role changes and bans by Moderators."
