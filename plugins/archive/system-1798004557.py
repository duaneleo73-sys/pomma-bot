# 'unsafe links also include porn nsfw and all'
# plan: monitor all messages for URLs, delete unsafe ones and timeout the sender for 10 minutes
# says: I will watch every message; if it contains a link I will fetch it via the MCP fetch tool – if the fetch fails or the URL looks unsafe (e.g., contains “nsfw” or “porn”), I will delete the message and timeout the member for 10 minutes (cannot be undone automatically).
async def setup():
    url_regex = re.compile(r"https?://\S+")

    async def is_safe(url):
        # quick heuristic: block obvious NSFW keywords
        if re.search(r"nsfw|porn|adult", url, re.I):
            return False
        # use MCP fetch tool to see if the URL is reachable (200 OK)
        try:
            resp = await mcp_call("default", "fetch.fetch", {"url": url, "timeout": 5})
            # resp should contain a status code if the tool follows HTTP semantics
            if isinstance(resp, dict) and resp.get("status") == 200:
                return True
        except Exception:
            pass
        return False

    async def safe_links_handler(message):
        # ignore bots, owners, trusted staff, and the bot itself
        if message.author.bot or message.author.id in OWNER_IDS:
            return
        if is_trusted(message.guild, message.author.id):
            return

        urls = url_regex.findall(message.content)
        if not urls:
            return

        # check each URL; if any is unsafe, act
        for u in urls:
            if not await is_safe(u):
                # delete the offending message
                try:
                    await message.delete()
                except Exception:
                    pass
                # timeout the member for 10 minutes
                try:
                    await message.author.timeout(datetime.timedelta(minutes=10),
                                                reason="Unsafe link detected")
                except Exception:
                    pass
                # stop after first unsafe link
                break

    on("message", safe_links_handler)
    return "Safe‑links system is active: unsafe URLs will be removed and senders timed‑out for 10 minutes."
