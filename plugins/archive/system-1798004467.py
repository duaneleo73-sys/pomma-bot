# 'make a new system called safe links so if a member sends a link check if its safe if its safe then l'
# plan: monitor messages for links, delete unsafe ones and timeout the sender for 10 minutes
# says: I will watch every message, and if it contains a link I will fetch the URL; if the fetch fails or the response is not OK I will delete the message and timeout the member for 10 minutes (cannot be undone automatically).
async def setup():
    url_regex = re.compile(r"https?://\S+")

    async def check_links(message):
        # ignore bots, owners and trusted staff
        if message.author.bot or message.author.id in OWNER_IDS:
            return
        if is_trusted(message.guild, message.author.id):
            return

        urls = url_regex.findall(message.content)
        if not urls:
            return

        # assume unsafe until proven safe
        unsafe = True
        for u in urls:
            try:
                # try to fetch the URL; a successful 200‑OK means we consider it safe
                resp = await mcp_call("fetch.fetch", "fetch", {"url": u, "extract": False})
                if isinstance(resp, dict) and resp.get("status") == 200:
                    unsafe = False
                    break
            except Exception:
                continue

        if unsafe:
            # delete the offending message
            try:
                await message.delete()
            except Exception:
                pass
            # timeout the member for 10 minutes
            try:
                await message.author.timeout(datetime.timedelta(minutes=10),
                                            reason="Posted unsafe link")
            except Exception:
                pass

    on("message", check_links)
    return "Safe‑links system is active: unsafe links are removed and senders are timed‑out for 10 minutes."
