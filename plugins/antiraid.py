# 'automatic antiraid'

async def setup():
    join_log = {}       # guild_id -> [(ts, member_id)]
    raid_cooldown = {}  # guild_id -> ts
    msg_log = {}        # (guild_id, user_id) -> [(ts, message)]
    mention_log = {}    # (guild_id, user_id) -> [(ts, message, count)]
    spam_cooldown = {}  # (guild_id, user_id) -> ts
    hook_log = {}       # (guild_id, webhook_id) -> [ts]
    shield_tasks = {}   # guild_id -> automatic restore task

    def shield_permission_keys(channel):
        if isinstance(channel, discord.ForumChannel):
            return ("create_public_threads", "create_private_threads", "send_messages_in_threads")
        return ("send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads")

    async def lock_raid_channel(channel, guild):
        overwrite = channel.overwrites_for(guild.default_role)
        keys = shield_permission_keys(channel)
        if all(getattr(overwrite, key) is False for key in keys):
            return False
        overwrite.update(**{key: False for key in keys})
        await channel.set_permissions(guild.default_role, overwrite=overwrite, reason="antiraid raid shield")
        return True

    def save_shield(guild, duration):
        all_shields = load_state("raid_shield", {})
        current = all_shields.get(str(guild.id), {})
        if not current.get("active"):
            snapshot = {}
            for channel in lockable_channels(guild):
                overwrite = channel.overwrites_for(guild.default_role)
                keys = shield_permission_keys(channel)
                snapshot[str(channel.id)] = {key: getattr(overwrite, key) for key in keys}
            current = {"active": True, "started": time.time(), "channels": snapshot}
        current["until"] = time.time() + duration
        all_shields[str(guild.id)] = current
        save_state("raid_shield", all_shields)

    async def auto_restore(guild):
        try:
            while True:
                all_shields = load_state("raid_shield", {})
                record = all_shields.get(str(guild.id), {})
                if not record.get("active"):
                    return
                current_until = float(record.get("until", 0))
                lockdowns = load_state("manual_lockdown", {})
                lockdown = lockdowns.get(str(guild.id), {}) if isinstance(lockdowns, dict) else {}
                lockdown_until = lockdown.get("until", 0) if isinstance(lockdown, dict) and lockdown.get("active") else 0
                deadline = max(current_until, float(lockdown_until or 0))
                delay = deadline - time.time()
                if delay > 0:
                    await asyncio.sleep(min(delay, 10) if lockdown_until else delay)
                    continue
                jobs = []
                for channel_id, saved in record.get("channels", {}).items():
                    channel = guild.get_channel(int(channel_id))
                    if channel is None:
                        continue
                    overwrite = channel.overwrites_for(guild.default_role)
                    restore = {key: value for key, value in saved.items() if getattr(overwrite, key, None) is False}
                    if restore:
                        overwrite.update(**restore)
                        jobs.append(channel.set_permissions(guild.default_role, overwrite=overwrite,
                                                            reason="raid shield expired after quiet period"))
                results = await run_parallel(jobs) if jobs else []
                failed = sum(isinstance(result, Exception) for result in results)
                latest = load_state("raid_shield", {}).get(str(guild.id), {})
                if latest.get("active") and float(latest.get("until", 0)) > time.time():
                    continue
                if failed:
                    record["until"] = time.time() + 60
                    all_shields[str(guild.id)] = record
                    save_state("raid_shield", all_shields)
                    continue
                all_shields.pop(str(guild.id), None)
                save_state("raid_shield", all_shields)
                await sec_log(guild, "Raid Shield Lifted", "Channels restored after no new joins during the configured quiet interval.", colour=0x2ecc71)
                return
        except asyncio.CancelledError:
            raise

    def schedule_restore(guild):
        old = shield_tasks.get(guild.id)
        if old and not old.done():
            old.cancel()
        shield_tasks[guild.id] = asyncio.create_task(auto_restore(guild))

    def extend_shield(guild, duration):
        all_shields = load_state("raid_shield", {})
        record = all_shields.get(str(guild.id), {})
        if record.get("active"):
            record["until"] = time.time() + duration
            all_shields[str(guild.id)] = record
            save_state("raid_shield", all_shields)
            schedule_restore(guild)

    async def on_join(member):
        guild = member.guild
        if not guild or not scope_enabled(guild, "anti_raid") or member.bot or is_trusted(guild, member.id):
            return
        if member.guild_permissions.administrator:
            return
        cfg = load_security().get("antiraid", {})
        now_ts = time.time()
        quiet_seconds = max(60, int(cfg.get("shield_quiet_seconds", 300)))
        extend_shield(guild, quiet_seconds)
        window = int(cfg.get("join_window", 10))
        limit = int(cfg.get("joins", 6))
        min_days = int(cfg.get("min_account_age_days", 0))
        punishment = cfg.get("punishment", "ban")

        if min_days > 0:
            age_days = (discord.utils.utcnow() - member.created_at).total_seconds() / 86400
            if age_days < min_days:
                try:
                    await guild.kick(member, reason=f"antiraid: account younger than {min_days}d")
                    await sec_log(
                        guild,
                        "New Account Blocked",
                        f"Kicked **{member}** (`{member.id}`) — account age {age_days:.1f} days (min {min_days}d).",
                        colour=0xf39c12,
                    )
                except discord.HTTPException:
                    pass
                return

        arr = [item for item in join_log.get(guild.id, []) if now_ts - item[0] <= window]
        if member.id not in {uid for _, uid in arr}:
            arr.append((now_ts, member.id))
        join_log[guild.id] = arr

        if len(arr) >= limit and now_ts - raid_cooldown.get(guild.id, 0) >= 60:
            raid_cooldown[guild.id] = now_ts
            targets = []
            seen = set()
            for _, uid in arr:
                joined_member = guild.get_member(uid)
                is_admin = bool(joined_member and joined_member.guild_permissions.administrator)
                if uid not in seen and not is_trusted(guild, uid) and not is_admin:
                    seen.add(uid)
                    targets.append(uid)
            join_log[guild.id] = []

            locked_count = 0
            if cfg.get("auto_lock", True):
                save_shield(guild, quiet_seconds)
                res = await run_parallel([lock_raid_channel(ch, guild) for ch in lockable_channels(guild)])
                locked_count = sum(r is True for r in res)
                schedule_restore(guild)

            coros = []
            for uid in targets:
                m_obj = guild.get_member(uid) or discord.Object(id=uid)
                if punishment == "kick" and isinstance(m_obj, discord.Member):
                    coros.append(guild.kick(m_obj, reason="antiraid: join flood"))
                else:
                    coros.append(guild.ban(m_obj, delete_message_seconds=3600, reason="antiraid: join flood"))
            p_res = await run_parallel(coros)
            ok = sum(not isinstance(r, Exception) for r in p_res)
            fail = len(p_res) - ok
            verb = "kicked" if punishment == "kick" else "banned"
            await sec_log(
                guild,
                "Join Raid Detected",
                f"**Burst:** {len(targets)} unique joins in {window}s (limit {limit})\n"
                f"**Action:** {ok} {verb}, {fail} failed\n"
                f"**Raid shield:** {locked_count} channels locked; automatically restores after {quiet_seconds // 60} quiet minute(s).",
            )

    async def punish_mass_mentions(message, max_mentions, total_mentions, recent=None):
        targets = recent or [message]
        deleted = 0
        for target in targets:
            try:
                await target.delete()
                deleted += 1
            except discord.HTTPException:
                pass
        timeout_result = "timed out for 1h"
        try:
            await message.author.timeout(datetime.timedelta(hours=1), reason="antiraid: mass mentions")
        except discord.HTTPException as error:
            timeout_result = f"timeout failed (HTTP {error.status})"
        await sec_log(
            message.guild,
            "Mass Mention Blocked",
            f"**User:** {message.author.mention} (`{message.author.id}`)\n"
            f"**Channel:** {message.channel.mention}\n"
            f"**Mentions:** {total_mentions} (limit {max_mentions})\n"
            f"**Action:** deleted {deleted}/{len(targets)} message(s); {timeout_result}.",
            colour=0xf39c12,
        )

    async def on_msg(message):
        guild = message.guild
        if not guild:
            return
        now_ts = time.time()
        cfg = load_security().get("antiraid", {})

        # Webhook spam protection
        if message.webhook_id:
            if not scope_enabled(guild, "anti_raid"):
                return
            wkey = (guild.id, message.webhook_id)
            wh = [t for t in hook_log.get(wkey, []) if now_ts - t <= 5]
            wh.append(now_ts)
            hook_log[wkey] = wh
            if len(wh) >= 6:
                hook_log[wkey] = []
                webhook_name = "unknown"
                webhook_deleted = False
                deleted_messages = 0
                try:
                    source_channel = message.channel
                    thread_parent = getattr(message.channel, "parent", None)
                    if thread_parent is not None and hasattr(thread_parent, "webhooks"):
                        source_channel = thread_parent
                    hooks = await source_channel.webhooks()
                    for h in hooks:
                        if h.id == message.webhook_id:
                            webhook_name = h.name
                            await h.delete(reason="antiraid: webhook spam")
                            webhook_deleted = True
                            break
                except (discord.HTTPException, AttributeError):
                    pass
                try:
                    deleted_messages = len(await message.channel.purge(
                        limit=100, check=lambda m: m.webhook_id == message.webhook_id))
                except (discord.HTTPException, AttributeError):
                    pass
                await sec_log(
                    guild,
                    "Spam Webhook Blocked",
                    f"**Webhook:** `{webhook_name}` (`{message.webhook_id}`)\n"
                    f"**Channel:** {message.channel.mention}\n"
                    f"**Cleanup:** webhook {'deleted' if webhook_deleted else 'could not be deleted'}; "
                    f"removed {deleted_messages} recent message(s).",
                )
            return

        user = message.author
        if user.bot or is_trusted(guild, user.id):
            return
        perms = getattr(user, "guild_permissions", None)
        if perms is not None and perms.administrator:
            return

        if not scope_enabled(guild, "anti_spam"):
            return

        # Mass mentions
        max_mentions = int(cfg.get("max_mentions", 5))
        total_mentions = (len(message.mentions) + len(message.role_mentions)
                          + (max_mentions if message.mention_everyone else 0))
        if max_mentions > 0 and total_mentions >= max_mentions:
            await punish_mass_mentions(message, max_mentions, total_mentions)
            return
        if max_mentions > 0 and total_mentions:
            mention_key = (guild.id, user.id)
            mention_history = [
                (ts, item, count) for ts, item, count in mention_log.get(mention_key, [])
                if now_ts - ts <= 10 and item.id != message.id
            ]
            mention_history.append((now_ts, message, total_mentions))
            mention_log[mention_key] = mention_history
            burst_limit = max_mentions * 2
            burst_total = sum(count for _, _, count in mention_history)
            if burst_total >= burst_limit:
                mention_log[mention_key] = []
                await punish_mass_mentions(
                    message,
                    burst_limit,
                    burst_total,
                    [item for _, item, _ in mention_history],
                )
                return

        # Message flood
        s_limit = int(cfg.get("spam_msgs", 5))
        s_window = int(cfg.get("spam_window", 5))
        ukey = (guild.id, user.id)
        if now_ts - spam_cooldown.get(ukey, 0) < 15:
            return
        hist = [(ts, item) for ts, item in msg_log.get(ukey, []) if now_ts - ts <= s_window]
        hist.append((now_ts, message))
        msg_log[ukey] = hist
        if len(hist) >= s_limit:
            recent_messages = [item for _, item in hist]
            spam_cooldown[ukey] = now_ts
            msg_log[ukey] = []
            timeout_result = "timed out 30m"
            try:
                await user.timeout(datetime.timedelta(minutes=30), reason="antiraid: message flood")
            except discord.HTTPException as error:
                timeout_result = f"timeout failed (HTTP {error.status})"
            deleted = 0
            for flooded_message in recent_messages:
                try:
                    await flooded_message.delete()
                    deleted += 1
                except discord.HTTPException:
                    pass
            await sec_log(
                guild,
                "Spam Flood Stopped",
                f"**User:** {user.mention} (`{user.id}`)\n"
                f"**Channel:** {message.channel.mention}\n"
                f"**Burst:** {s_limit}+ messages in {s_window}s — deleted {deleted}/{len(recent_messages)} "
                f"recent posts across channels; {timeout_result}.",
                colour=0xf39c12,
            )

    async def on_edit(before, after):
        guild = after.guild
        user = after.author
        if not guild or not scope_enabled(guild, "anti_spam") or user.bot or is_trusted(guild, user.id):
            return
        perms = getattr(user, "guild_permissions", None)
        if perms is not None and perms.administrator:
            return
        cfg = load_security().get("antiraid", {})
        max_mentions = int(cfg.get("max_mentions", 5))
        if max_mentions <= 0:
            return
        before_total = len(before.mentions) + len(before.role_mentions) + (max_mentions if before.mention_everyone else 0)
        after_total = len(after.mentions) + len(after.role_mentions) + (max_mentions if after.mention_everyone else 0)
        if before_total < max_mentions <= after_total:
            await punish_mass_mentions(after, max_mentions, after_total)

    async def on_channel_create(channel):
        guild = channel.guild
        if not guild or not scope_enabled(guild, "anti_raid"):
            return
        shields = load_state("raid_shield", {})
        record = shields.get(str(guild.id), {})
        if not record.get("active") or not isinstance(channel, (discord.TextChannel, discord.ForumChannel)):
            return
        overwrite = channel.overwrites_for(guild.default_role)
        keys = shield_permission_keys(channel)
        record.setdefault("channels", {})[str(channel.id)] = {
            key: getattr(overwrite, key) for key in keys
        }
        shields[str(guild.id)] = record
        save_state("raid_shield", shields)
        try:
            await lock_raid_channel(channel, guild)
        except discord.HTTPException:
            await sec_log(guild, "Raid Shield Could Not Lock Channel",
                          f"Could not lock new channel {channel.mention}; check Pomma's permissions.")

    for existing_guild in client.guilds:
        saved = load_state("raid_shield", {}).get(str(existing_guild.id), {})
        if saved.get("active"):
            schedule_restore(existing_guild)

    on("member_join", on_join)
    on("message", on_msg)
    on("message_edit", on_edit)
    on("guild_channel_create", on_channel_create)
    return "Antiraid armed."

