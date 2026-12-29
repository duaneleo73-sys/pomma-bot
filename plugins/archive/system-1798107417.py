# 'kick <@807620080288137268>'
# plan: quarantine new members and log the action
# says: I will automatically quarantine every new member (except trusted users) and log each quarantine in the configured log channel.
async def setup():
    async def handle_join(member):
        guild = member.guild
        # Do not act on owners, bots, or trusted users
        if member.bot or member.id in OWNER_IDS or await is_trusted(guild, member.id):
            return
        # Ensure the quarantine role exists
        await ensure_quarantine_role(guild)
        # Quarantine the member
        await quarantine_member(guild, member, reason="auto‑quarantine on join")
        # Log the action
        log_ch = find_channel("mod-logs", guild)
        if log_ch:
            await log_ch.send(
                f"🔒 Quarantined {member.mention} (joined at {member.joined_at.isoformat()})"
            )
    on("member_join", handle_join)
    return "Auto‑quarantine on join is now active."
