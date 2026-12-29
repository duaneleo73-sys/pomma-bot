# 'add role on join <@&1584229666779037756>'
# plan: give the specified role to every new member
# says: I will add the role <@&1584229666779037756> to each member who joins, except trusted users, bots, and owners.
async def setup():
    async def give_role(member):
        guild = member.guild
        # Safety checks
        if member.bot or member.id in OWNER_IDS or is_trusted(guild, member.id):
            return
        role = find_role("1584229666779037756", guild)  # fuzzy lookup by ID or name
        if not role:
            # If not found by fuzzy, try direct ID lookup
            role = guild.get_role(1584229666779037756)
        if not role:
            return  # role missing, nothing to do
        if is_protected_rank(role):
            return
        await grant_role(member, role, reason="auto‑role on join")
    on("member_join", give_role)
    return "Auto‑role on join is now active."
