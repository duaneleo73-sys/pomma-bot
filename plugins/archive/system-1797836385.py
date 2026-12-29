# 'if a message is repeating or like simmilar words timeout them'
# plan: timeout users who send repeated or very similar messages
# says: I will monitor all messages and timeout a member for 1 hour if they send the same or a very similar message twice in a row; this runs continuously.
async def setup():
    recent = {}  # user_id -> (content, timestamp)

    async def on_message(message):
        # ignore bots, owners, and privileged members
        if not message.guild or message.author.bot or message.author.id in OWNER_IDS or message.author.id == message.guild.owner_id:
            return

        now = discord.utils.utcnow()
        prev = recent.get(message.author.id)

        # consider messages similar if they are identical after stripping whitespace
        # or if the Levenshtein distance is <=2 (simple approximation using regex)
        def similar(a, b):
            a_clean = re.sub(r"\s+", " ", a.strip().lower())
            b_clean = re.sub(r"\s+", " ", b.strip().lower())
            if a_clean == b_clean:
                return True
            # quick fuzzy check: allow up to 2 character differences
            diff = sum(1 for x, y in zip(a_clean, b_clean) if x != y) + abs(len(a_clean) - len(b_clean))
            return diff <= 2

        if prev:
            prev_content, prev_time = prev
            if now - prev_time < datetime.timedelta(minutes=5) and similar(prev_content, message.content):
                # timeout for 1 hour
                try:
                    await message.author.timeout(datetime.timedelta(hours=1), reason="Repeated/similar messages")
                    await message.channel.send(
                        f"{message.author.mention} has been timed out for 1 hour for sending repeated messages."
                    )
                except Exception:
                    pass  # ignore failures (e.g., missing permissions)
                # reset record to avoid immediate re‑timeout
                recent.pop(message.author.id, None)
                return

        # store this message as the latest one
        recent[message.author.id] = (message.content, now)

        # clean up old entries periodically
        to_remove = [uid for uid, (_, t) in recent.items() if now - t > datetime.timedelta(minutes=10)]
        for uid in to_remove:
            recent.pop(uid, None)

    on("message", on_message)
    return "Repeated‑message timeout is now active."
