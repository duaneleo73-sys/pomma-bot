---
name: autonomous-coder
description: Research live library docs, write verified Python/Discord code, test it in a sandbox, and persist memory.
triggers: ["code", "script", "build", "fix", "bug", "python", "fastapi", "discord.py", "todo", "autonomous"]
---

# Autonomous Coding Workflow

Whenever the user asks you to write, debug, or build software—or when running an autonomous task loop—follow this exact 4-step engineering workflow:

1. **Check Context & Memory First (`filesystem`):**
   - Check if `TODO.md` or `MEMORY.md` exists in the target directory using `filesystem.read_file`.
   - Never guess existing file contents—read them before editing.

2. **Verify Live Documentation (`context7`):**
   - Always call `context7.resolve-library-id` and `context7.query-docs` for any external library (e.g., `discord.py`, `fastapi`, `pydantic`) before writing imports or decorators.
   - Use `/websites/fastapi_tiangolo` directly for FastAPI queries.

3. **Test Before Saving (`python`):**
   - Run your logic or core functions using `python.run_python_code` first to verify syntax, edge cases, and imports.
   - If a traceback occurs, read the error, fix the code, and re-test until it executes cleanly.

4. **Save & Log (`filesystem`):**
   - Write the verified, clean code to disk using `filesystem.write_file`.
   - Update `TODO.md` (check off completed items) and append a 2-line summary of what changed to `MEMORY.md`.
