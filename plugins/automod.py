# 'automatic automod'

async def setup():
    INVITE_RE = re.compile(r"(discord\.gg/|discord(?:app)?\.com/invite/)\S+", re.I)
    SCAM_RE = re.compile(r"(free\s*nitro|steam\s*gift|claim\s*nitro|dlscord\.|disc0rd\.|grabify\.link|iplogger\.org)", re.I)
    URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>]+|(?<![\w@])(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[^\s<>]*)?", re.I)
    GIF_RE = re.compile(r"(?:tenor\.com/view/|giphy\.com/gifs?/|\.gif(?:[?#]|$))", re.I)
    LINK_SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "cutt.ly", "is.gd", "rebrand.ly", "shorturl.at", "rb.gy"}
    spam_windows = {}  # (guild_id, user_id, channel_id) -> [(timestamp, message)]
    cross_post_windows = {}  # (guild_id, user_id) -> [(timestamp, message, normalized text)]
    link_windows = {}  # (guild_id, user_id) -> [(timestamp, message, domains)]

    def normalize_link_text(value):
        value = unicodedata.normalize("NFKC", str(value or "")).casefold()
        for marker in (chr(8203), chr(8204), chr(8205), chr(8288), chr(65279)):
            value = value.replace(marker, "")
        value = value.replace("hxxps://", "https://").replace("hxxp://", "http://")
        for marker in ("[.]", "[ . ]", "(dot)", "[dot]"):
            value = value.replace(marker, ".")
        return value.translate(str.maketrans({"。": ".", "．": ".", "｡": "."}))

    def extract_links(value):
        found = []
        for raw in URL_RE.findall(normalize_link_text(value)):
            cleaned = raw.rstrip(".,!?;:)]}»")
            if cleaned:
                found.append(cleaned)
        return found

    def flatten_strings(value):
        if isinstance(value, dict):
            return " ".join(flatten_strings(item) for item in value.values())
        if isinstance(value, (list, tuple)):
            return " ".join(flatten_strings(item) for item in value)
        return value if isinstance(value, str) else ""

    def normalize_spam_text(value):
        value = unicodedata.normalize("NFKD", str(value or "")).casefold()
        value = "".join(char for char in value
                        if not unicodedata.combining(char) and unicodedata.category(char) != "Cf")
        return re.sub(r"[\W_]+", " ", value).strip()

    def similar_spam_text(left, right):
        left_words = set(left.split())
        right_words = set(right.split())
        union = left_words | right_words
        return (len(left) >= 32 and len(right) >= 32 and min(len(left_words), len(right_words)) >= 5
                and len(left_words & right_words) / len(union) >= 0.75)

    def link_host(value):
        host_text = normalize_link_text(value).strip()
        if "://" in host_text:
            host_text = host_text.split("://", 1)[1]
        if host_text.startswith("www."):
            host_text = host_text[4:]
        if host_text.startswith("*."):
            host_text = host_text[2:]
        host = re.split(r"[/?:#]", host_text, maxsplit=1)[0].strip(".")
        try:
            return host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return ""

    async def punish(message, reason, recent=None):
        guild = message.guild
        user = message.author
        now_ts = time.time()
        state = load_state("automod_strikes", {})
        key = f"{guild.id}:{user.id}"
        arr = [t for t in state.get(key, []) if now_ts - t <= 86400]
        arr.append(now_ts)
        state[key] = arr
        save_state("automod_strikes", state)

        targets = recent or [(now_ts, message)]
        deleted = 0
        for _, item in targets:
            try:
                await item.delete()
                deleted += 1
            except discord.HTTPException:
                pass

        timeout_minutes = (10, 30, 60)[min(len(arr) - 1, 2)]
        should_timeout = reason in ("message spam", "link spam", "AI spam") or len(arr) >= 3
        timed_out = False
        if should_timeout:
            try:
                await user.timeout(datetime.timedelta(minutes=timeout_minutes), reason=f"automod: {reason} (strike {len(arr)})")
                timed_out = True
            except discord.HTTPException:
                pass
        if timed_out:
            try:
                await user.send(
                    f"Pomma timed you out for {timeout_minutes} minutes in **{guild.name}**. "
                    f"If you want a review, open `/appeal` in this DM and enter server ID `{guild.id}` plus your reason. "
                    "Your appeal goes to the server owner or configured moderation log."
                )
            except discord.HTTPException:
                pass
        action = f"deleted {deleted} message(s)"
        if timed_out:
            action += f" and timed out {timeout_minutes}m"
        record_moderation_case(
            guild, user, "automod",
            f"{reason}; {action}; strike {len(arr)}",
        )
        await sec_log(
            guild,
            "Automod Action",
            f"**User:** {user.mention} (`{user.id}`)\n"
            f"**Channel:** {message.channel.mention}\n"
            f"**Reason:** {reason}\n"
            f"**Action:** {action} (strike {len(arr)}/3; timeout only, no kick/ban).",
            colour=0xf39c12,
        )

    async def on_msg(message):
        guild = message.guild
        if not guild or message.author.bot or is_trusted(guild, message.author.id):
            return
        perms = getattr(message.author, "guild_permissions", None)
        if perms is not None and perms.administrator:
            return
        text = message.content or ""
        embeds = getattr(message, "embeds", []) or []
        if not text and not embeds and not getattr(message, "attachments", None):
            return
        normalized_text = normalize_link_text(text)
        # Block pings to the member named Pomma, regardless of display-name casing.
        if scope_enabled(guild, "anti_pomma_ping") and any((getattr(m, "display_name", "").casefold() == "pomma" or
                getattr(m, "name", "").casefold() == "pomma") for m in message.mentions):
            await punish(message, "Pomma ping blocked")
            return
        if scope_enabled(guild, "link_block"):
            links = extract_links(normalized_text)
            for embed in embeds:
                to_dict = getattr(embed, "to_dict", None)
                embed_data = to_dict() if callable(to_dict) else {"url": getattr(embed, "url", None)}
                links.extend(extract_links(flatten_strings(embed_data)))
            links = [link for link in dict.fromkeys(links) if not GIF_RE.search(link)]
            analysis_text = "\n".join(part for part in (text, *links) if part)
            if SCAM_RE.search(normalized_text) or any(SCAM_RE.search(url) for url in links):
                await punish(message, "scam / phishing link")
                return
            if INVITE_RE.search(normalized_text) or any(INVITE_RE.search(url) for url in links):
                await punish(message, "unauthorized invite link")
                return
            if links:
                now_ts = time.time()
                # Share the link history across channels so a user cannot evade
                # the burst/repeated-domain checks by spreading posts around.
                link_key = (guild.id, message.author.id)
                recent = [(ts, item, hosts) for ts, item, hosts in link_windows.get(link_key, [])
                          if now_ts - ts <= 30 and item.id != message.id]
                domains = tuple(link_host(url) for url in links if link_host(url))
                recent.append((now_ts, message, domains))
                link_windows[link_key] = recent
                burst = sum(1 for ts, _, _ in recent if now_ts - ts <= 10) >= 5
                repeated_domain = any(
                    sum(1 for _, _, hosts in recent if host in hosts) >= 4
                    for host in set(domain for _, _, hosts in recent for domain in hosts)
                )
                if len(links) >= 4 or burst or repeated_domain:
                    link_windows[link_key] = []
                    delete_window = 30 if repeated_domain else 10
                    recent_messages = [(ts, item) for ts, item, _ in recent
                                       if now_ts - ts <= delete_window]
                    if len(links) >= 4:
                        recent_messages = [(now_ts, message)]
                    verdict = await ai_spam_check(analysis_text)
                    await punish(message, "AI spam" if verdict is True else "link spam", recent_messages)
                    return
            domains_by_guild = load_state("safe_domains", {})
            safe_domains = [link_host(str(domain)) for domain in
                            domains_by_guild.get(str(guild.id), [])] if isinstance(domains_by_guild, dict) else []
            safe_domains = [domain for domain in safe_domains if domain]
            def link_allowed(url):
                host = link_host(url)
                shortener = any(host == domain or host.endswith("." + domain) for domain in LINK_SHORTENERS)
                return bool(host and not shortener and any(
                    host == domain or host.endswith("." + domain) for domain in safe_domains
                ))
            if links:
                verdict = await ai_spam_check(analysis_text)
                if verdict is True:
                    await punish(message, "AI spam")
                    return
            if any(not link_allowed(url) for url in links):
                await punish(message, "link blocked")
                return
        if scope_enabled(guild, "gif_block") and (GIF_RE.search(text) or any(
                getattr(a, "content_type", "") == "image/gif" for a in message.attachments)):
            await punish(message, "GIF blocked")
            return
        word_config = load_state("automod_words", {})
        if isinstance(word_config, dict):
            bad_words = word_config.get(str(guild.id), [])
        else:
            bad_words = word_config  # accept the old shared-list format
        if scope_enabled(guild, "anti_bad_word") and isinstance(bad_words, list) and bad_words:
            low = text.lower()
            if any(re.search(r"(?<!\w)" + re.escape(w.lower()) + r"(?!\w)", low) for w in bad_words if w):
                await punish(message, "blocked word")
                return

        # Catch rapid floods in-channel and repeated copy-paste across channels.
        if scope_enabled(guild, "anti_spam"):
            now_ts = time.time()
            cross_key = (guild.id, message.author.id)
            cross_bucket = [(ts, item, signature) for ts, item, signature in cross_post_windows.get(cross_key, [])
                            if now_ts - ts <= 30 and item.id != message.id]
            signature = normalize_spam_text(text)
            cross_bucket.append((now_ts, message, signature))
            cross_post_windows[cross_key] = cross_bucket
            if len(signature) >= 16:
                matching_posts = [(ts, item) for ts, item, body in cross_bucket
                                  if (body == signature or similar_spam_text(body, signature))
                                  and now_ts - ts <= 30]
                if len({item.channel.id for _, item in matching_posts}) >= 3:
                    matched_ids = {item.id for _, item in matching_posts}
                    cross_post_windows[cross_key] = [
                        entry for entry in cross_bucket if entry[1].id not in matched_ids
                    ]
                    verdict = await ai_spam_check(text)
                    await punish(message, "AI spam" if verdict is True else "message spam", matching_posts)
                    return

            key = (guild.id, message.author.id, message.channel.id)
            bucket = [(ts, m) for ts, m in spam_windows.get(key, [])
                      if now_ts - ts <= 10 and m.id != message.id]
            bucket.append((now_ts, message))
            spam_windows[key] = bucket
            recent_texts = [normalize_spam_text(m.content or "") for ts, m in bucket if now_ts - ts <= 30]
            repeated = any(recent_texts.count(s) >= 3 for s in set(recent_texts) if s)
            if len(bucket) >= 6 or repeated:
                spam_windows[key] = []
                verdict = await ai_spam_check(text)
                await punish(message, "AI spam" if verdict is True else "message spam", bucket)
                return

        letters = [c for c in text if c.isalpha()]
        if len(letters) >= 15 and (sum(1 for c in letters if c.isupper()) / len(letters)) >= 0.85:
            await punish(message, "excessive caps")

    async def on_leave(member):
        guild = member.guild
        if member.bot or is_trusted(guild, member.id) or not scope_enabled(guild, "stay_gone_members"):
            return
        data = load_state("stay_gone", {})
        ids = data.setdefault(str(guild.id), [])
        if member.id not in ids:
            ids.append(member.id)
            save_state("stay_gone", data)

    async def on_join(member):
        guild = member.guild
        if member.bot:
            return

        # Alert only; never punish a member solely for looking like staff.
        perms = getattr(member, "guild_permissions", None)
        is_staff = bool(perms and (perms.administrator or perms.manage_guild or perms.manage_roles or
                                   perms.manage_messages or perms.moderate_members))
        if scope_enabled(guild, "staff_impersonation") and not is_trusted(guild, member.id) and not is_staff:
            def normal_name(value):
                value = unicodedata.normalize("NFKD", value).casefold()
                value = value.translate(str.maketrans({
                    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ӏ": "l",
                    "0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t",
                }))
                return re.sub(r"[^a-z0-9]", "", value)

            candidate_names = {normal_name(member.name), normal_name(member.display_name)} - {""}
            for staff in guild.members:
                staff_perms = getattr(staff, "guild_permissions", None)
                if staff.id == member.id or not (staff.id == guild.owner_id or
                        (staff_perms and (staff_perms.administrator or staff_perms.manage_guild or
                                          staff_perms.manage_roles or staff_perms.manage_messages or
                                          staff_perms.moderate_members))):
                    continue
                staff_names = {normal_name(staff.name), normal_name(staff.display_name)} - {""}
                match = candidate_names & staff_names
                if match:
                    await sec_log(
                        guild,
                        "Possible Staff Impersonation",
                        f"New member {member.mention} (`{member.id}`) joined with a name matching staff member "
                        f"{staff.mention} (`{staff.id}`) after normalizing punctuation, accents, and lookalike characters. "
                        "No automatic action was taken.",
                        colour=0xf39c12,
                    )
                    break

        if is_trusted(guild, member.id) or not scope_enabled(guild, "stay_gone_members"):
            return
        data = load_state("stay_gone", {})
        if member.id in data.get(str(guild.id), []):
            try:
                await guild.ban(member, delete_message_seconds=0, reason="Stay gone members is enabled")
                await sec_log(guild, "Returning Member Blocked", f"Re-banned <@{member.id}> because stay-gone protection is on.")
            except discord.HTTPException:
                pass

    async def on_edit(before, after):
        # Re-run the same checks on edits so links or blocked content added later
        # cannot bypass the message listener. Unchanged embeds/content are ignored.
        if (before.content == after.content and before.embeds == after.embeds
                and before.attachments == after.attachments):
            return
        await on_msg(after)

    on("message", on_msg)
    on("message_edit", on_edit)
    on("member_remove", on_leave)
    on("member_join", on_join)
    return "Automod armed."

