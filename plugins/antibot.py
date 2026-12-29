# 'automatic antibot'

async def setup():
    async def on_bot_join(member):
        if not member.bot or not member.guild:
            return
        guild = member.guild
        if not scope_enabled(guild, "anti_nuke"):
            return
        if is_trusted(guild, member.id):
            return
        await asyncio.sleep(0.8)
        adder = None
        try:
            now = discord.utils.utcnow()
            async for e in guild.audit_logs(limit=10, action=discord.AuditLogAction.bot_add):
                if (now - e.created_at).total_seconds() > 30:
                    break
                if e.target and e.target.id == member.id:
                    adder = e.user
                    break
        except discord.HTTPException:
            pass

        if adder is not None and is_trusted(guild, adder.id):
            await sec_log(
                guild,
                "Trusted Bot Added",
                f"Bot **{member}** (`{member.id}`) was added by trusted user {adder.mention}.",
                colour=0x2ecc71,
            )
            return

        bot_result = "failed"
        try:
            await guild.ban(member, delete_message_seconds=86400, reason="antibot: unauthorized bot")
            bot_result = "banned"
        except discord.HTTPException:
            try:
                await guild.kick(member, reason="antibot: unauthorized bot")
                bot_result = "kicked (ban failed)"
            except discord.HTTPException:
                bot_result = "FAILED (move bot role higher!)"

        adder_text = "unknown"
        adder_result = "none"
        punish_mode = load_security().get("antibot", {}).get("punish_adder", "ban")
        if adder is not None:
            adder_text = f"{adder.mention} (`{adder.id}`)"
            if not is_trusted(guild, adder.id) and punish_mode in ("ban", "kick"):
                try:
                    m_obj = guild.get_member(adder.id) or discord.Object(id=adder.id)
                    if punish_mode == "ban":
                        await guild.ban(m_obj, delete_message_seconds=3600, reason="antibot: added unauthorized bot")
                        adder_result = "banned"
                    elif isinstance(m_obj, discord.Member):
                        await guild.kick(m_obj, reason="antibot: added unauthorized bot")
                        adder_result = "kicked"
                except discord.HTTPException:
                    adder_result = f"failed to {punish_mode}"

        await sec_log(
            guild,
            "Unauthorized Bot Blocked",
            f"**Bot:** {member} (`{member.id}`) — **{bot_result}**\n"
            f"**Added by:** {adder_text} — **{adder_result}**",
        )

    on("member_join", on_bot_join)
    return "Antibot armed."

