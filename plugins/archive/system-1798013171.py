# 'Create or update a persistent system/skill named smart-antispam that monitors incoming messages (on_'
# plan: create persistent smart-antispam system with escalating strikes
# says: I will enable smart-antispam to monitor messages, detect 10-second spam bursts or scam/repetitive text, delete spam, and apply 10m timeout, 50m timeout, then kick on strike 3.
async def setup():
    user_msgs = {}
    SCAM_RE = re.compile(r"(free\s*nitro|discord\.gg/|@everyone|crypto|airdrop|steam\s*gift|http[s]?://)", re.IGNORECASE)

    async def on_msg(message):
        if not message.guild or message.author.bot:
            return
        member = message.author
        if member.id == client.user.id or member.id == message.guild.owner_id or member.id in OWNER_IDS:
            return
        if member.guild_permissions.administrator or is_trusted(message.guild, member.id):
            return

        now = time.time()
        uid = member.id
        bucket = [item for item in user_msgs.get(uid, []) if now - item[0] <= 10.0]
        bucket.append((now, message))
        user_msgs[uid] = bucket

        texts = [m.content or "" for _, m in bucket]
        is_burst = len(bucket) >= 4
        non_empty = [t.strip().lower() for t in texts if t.strip()]
        is_repeat = len(non_empty) >= 2 and len(set(non_empty)) < len(non_empty)
        is_scam = bool(SCAM_RE.search(message.content or ""))

        if not (is_burst or is_repeat or is_scam):
            return

        user_msgs[uid] = []
        await run_parallel([m.delete() for _, m in bucket])

        strikes = load_state("spam_strikes", {})
        key = str(uid)
        count = strikes.get(key, 0) + 1
        strikes[key] = count

        try:
            if count == 1:
                await member.timeout(datetime.timedelta(minutes=10), reason="Smart antispam: Strike 1")
                await message.channel.send(f"{member.mention} timed out for 10 minutes (Strike 1/3: spam).")
            elif count == 2:
                await member.timeout(datetime.timedelta(minutes=50), reason="Smart antispam: Strike 2")
                await message.channel.send(f"{member.mention} timed out for 50 minutes (Strike 2/3: spam).")
            else:
                await member.kick(reason="Smart antispam: Strike 3")
                strikes.pop(key, None)
                await message.channel.send(f"{member.mention} was kicked (Strike 3/3: spam).")
        except Exception:
            pass

        save_state("spam_strikes", strikes)

    on("message", on_msg)
    return "smart-antispam system is armed."
