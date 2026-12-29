# 'modlog'

async def setup():
    async def on_del(message):
        if not message.guild or message.author.bot:
            return
        content = (message.content or "(no text)")[:500]
        await sec_log(
            message.guild,
            "Message Deleted",
            f"**Author:** {message.author.mention} in {message.channel.mention}\n**Content:** {content}",
            colour=0x95a5a6,
        )

    async def on_edit(before, after):
        if not after.guild or after.author.bot or before.content == after.content:
            return
        await sec_log(
            after.guild,
            "Message Edited",
            f"**Author:** {after.author.mention} in {after.channel.mention}\n"
            f"**Before:** {(before.content or '(empty)')[:300]}\n"
            f"**After:** {(after.content or '(empty)')[:300]}",
            colour=0x3498db,
        )

    async def on_join(member):
        if not member.guild:
            return
        age = (discord.utils.utcnow() - member.created_at).days
        tag = " (BOT)" if member.bot else ""
        await sec_log(
            member.guild,
            "Member Joined",
            f"**User:** {member.mention}{tag} (`{member.id}`)\n**Account age:** {age} days",
            colour=0x2ecc71,
        )

    async def on_leave(member):
        if not member.guild:
            return
        await sec_log(
            member.guild,
            "Member Left",
            f"**User:** {member} (`{member.id}`)",
            colour=0xe67e22,
        )

    async def on_ban(guild, user):
        await sec_log(guild, "Member Banned", f"**User:** {user} (`{user.id}`)", colour=0xe74c3c)

    async def on_unban(guild, user):
        await sec_log(guild, "Member Unbanned", f"**User:** {user} (`{user.id}`)", colour=0x2ecc71)

    on("message_delete", on_del)
    on("message_edit", on_edit)
    on("member_join", on_join)
    on("member_remove", on_leave)
    on("member_ban", on_ban)
    on("member_unban", on_unban)
    return "Modlog armed."

