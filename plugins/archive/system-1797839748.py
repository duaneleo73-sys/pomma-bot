# 'add <@&1584229666779037756> role on join'
# plan: give the role <@&1584229666779037756> to every new member
# says: I will add the specified role to each member when they join, and keep doing it after restarts.
async def setup():
    async def give_role(member):
        role = find_role(1584229666779037756, member.guild)  # role ID from mention
        if not role:
            return  # role not found, do nothing
        # skip owners, trusted users, and the bot itself
        if member.id in OWNER_IDS or member.id == member.guild.owner_id or member.bot:
            return
        await member.add_roles(role)

    on("member_join", give_role)
    return "Role‑on‑join is now active."
