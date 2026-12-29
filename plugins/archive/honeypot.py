# 'honeypot 1584468022175731920'

async def setup():
    CHANNEL_ID = 1584468022175731920
    ACTION = "ban"

    async def handler(message):
        if message.author.bot or message.guild is None or message.channel.id != CHANNEL_ID:
            return
        user = message.author
        if user.id in OWNER_IDS or user.id == message.guild.owner_id:
            return
        perms = getattr(user, "guild_permissions", None)
        if perms is not None and perms.administrator:
            return
        try:
            if ACTION == "ban":
                await message.guild.ban(user, delete_message_seconds=3600, reason="honeypot")
            elif ACTION == "kick":
                await message.delete()
                await message.guild.kick(user, reason="honeypot")
            else:
                await message.delete()
                await user.timeout(datetime.timedelta(days=1), reason="honeypot")
        except discord.HTTPException:
            pass

    on("message", handler)
    return "Honeypot armed."

