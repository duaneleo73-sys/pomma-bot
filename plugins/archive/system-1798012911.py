# 'Create a new persistent skill/system named autonomous-coder that activates on coding requests (code,'
# plan: create persistent autonomous-coder system triggered by coding keywords
# says: I will register the persistent autonomous-coder system to enforce the 4-step coding workflow whenever a message contains coding keywords, and keep it active after restarts.
async def setup():
    KEYWORDS = re.compile(r"\b(code|build|script|fix|python|fastapi|todo)\b", re.IGNORECASE)

    async def handle_coding_request(message):
        if message.author.bot or not message.guild:
            return
        if message.author.id not in OWNER_IDS:
            return
        if not KEYWORDS.search(message.content or ""):
            return

        todo_status = "missing"
        memory_status = "missing"
        try:
            await mcp_call("filesystem", "read_file", {"path": "TODO.md"})
            todo_status = "read"
        except Exception:
            pass
        try:
            await mcp_call("filesystem", "read_file", {"path": "MEMORY.md"})
            memory_status = "read"
        except Exception:
            pass

        workflow_msg = (
            "**[autonomous-coder]** Coding request detected. Enforcing 4-step workflow:\n"
            f"1. Read `TODO.md` ({todo_status}) & `MEMORY.md` ({memory_status}) via `filesystem`\n"
            "2. Fetch up-to-date library syntax via `context7`\n"
            "3. Test code in `python.run_python_code` and fix tracebacks before saving\n"
            "4. Write verified files via `filesystem.write_file` and log a 2-line summary to `MEMORY.md`"
        )
        await message.channel.send(workflow_msg)

    on("message", handle_coding_request)
    return "autonomous-coder system is armed."
