"""
selfcode.py: the "grow by itself" layer for evilbot.

  listen add a feature that ...    the bot writes, checks, test-runs and (with your OK) installs a new feature
  features can react to Discord events, add new `listen <word>` commands, and run on a timer
  listen remember that ...         it keeps lessons (what you taught it, mistakes it learned from) and uses them
  risky code gets a second opinion from the AI before it runs
  crashes in its own features are recorded, and `listen fix yourself` rewrites the broken feature

It never edits bot.py. Features live in plugins/feature-*.py and each one can be removed with one command.
"""
import ast
import asyncio
import inspect
import json
import os
import re
import time
import traceback
from pathlib import Path

import discord

G = {}                                   # bot.py's globals, filled in by init()
BASE = Path(__file__).parent
LESSONS_FILE = BASE / "lessons.json"
ERRORS_FILE = BASE / "errors.json"

custom_commands = {}                     # word -> {"plugin", "fn", "help"}
tasks = {}                               # plugin name -> [running timers]
error_log = []                           # recent crashes of always-on code
_reviewed = {}                           # request -> time it was reviewed (review each request once)


# ============================================================ safety checks ====
ALLOWED_IMPORTS = {"datetime", "re", "json", "math", "random", "asyncio", "collections", "itertools",
                   "textwrap", "time", "string", "typing", "difflib", "unicodedata", "functools", "html", "aiohttp"}
BANNED_CALLS = {"exec", "eval", "compile", "open", "__import__", "input", "breakpoint",
                "globals", "locals", "vars", "setattr", "delattr"}
BANNED_ATTRS = {"token", "http", "_state", "__class__", "__dict__", "__globals__", "__subclasses__",
                "__bases__", "__builtins__", "__code__", "__mro__", "__import__", "__loader__",
                "__reduce__", "gi_frame", "f_globals"}
SET_MUTATORS = {"add", "update", "discard", "remove", "clear", "pop", "difference_update",
                "intersection_update", "symmetric_difference_update"}
NOT_IN_FEATURES = {"guild", "channel", "msg", "author"}   # exist for one-off code, not for always-on features


def policy_check(code: str):
    """What self-written features may NOT do. A speed bump against accidents, not a perfect sandbox:
    the real gate is that the owner approves each feature."""
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"syntax error on line {e.lineno}"]
    bad = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                if a.name.split(".")[0] not in ALLOWED_IMPORTS:
                    bad.append(f"imports `{a.name}`")
        elif isinstance(n, ast.ImportFrom):
            if (n.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                bad.append(f"imports from `{n.module}`")
        elif isinstance(n, ast.Call):
            f = n.func
            if isinstance(f, ast.Name) and f.id in BANNED_CALLS:
                bad.append(f"calls `{f.id}()`")
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
                if f.value.id == "OWNER_IDS" and f.attr in SET_MUTATORS:
                    bad.append("changes OWNER_IDS")
                if f.value.id == "client" and f.attr in ("close", "logout", "run", "start", "login"):
                    bad.append(f"calls client.{f.attr}()")
        elif isinstance(n, ast.Attribute) and n.attr in BANNED_ATTRS:
            bad.append(f"uses `.{n.attr}`")
        elif isinstance(n, ast.Name):
            if n.id in ("__builtins__", "__import__"):
                bad.append(f"uses `{n.id}`")
            if n.id == "OWNER_IDS" and isinstance(n.ctx, (ast.Store, ast.Del)):
                bad.append("reassigns OWNER_IDS")
    return sorted(set(bad))


def _unbound_feature_names(code: str):
    """guild/channel/msg/author used without being defined: they don't exist inside features."""
    tree = ast.parse(code)
    bound = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = n.args
            for x in a.posonlyargs + a.args + a.kwonlyargs:
                bound.add(x.arg)
            for x in (a.vararg, a.kwarg):
                if x:
                    bound.add(x.arg)
        elif isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del)):
            bound.add(n.id)
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    return sorted((used & NOT_IN_FEATURES) - bound)


def known_events():
    try:
        import discord.state as st
        found = set(re.findall(r"dispatch\(\s*['\"](\w+)['\"]", inspect.getsource(st)))
        return found or None
    except Exception:
        return None


def _is_builtin(word: str) -> bool:
    """Is this word already one of the bot's own commands?"""
    G["ROUTES_ON"] = False
    try:
        return G["keyword_parse"](word) is not None or G["keyword_parse"](word + " test") is not None
    finally:
        G["ROUTES_ON"] = True


# ===================================================== helpers for features ====
def extra_ns(plugin):
    """`command` and `every`, available to features (and the AI's code) alongside `on`."""
    owner = plugin or "adhoc"

    def command(word, fn, help=""):
        word = str(word).strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{2,24}", word):
            raise ValueError("command words use letters, numbers, - or _ (2 to 24 characters)")
        have = custom_commands.get(word)
        if have and have["plugin"] != owner:
            raise ValueError(f"`{word}` is already used by {have['plugin']}")
        if _is_builtin(word):
            raise ValueError(f"`{word}` is already a built-in command, pick another word")
        custom_commands[word] = {"plugin": owner, "fn": fn, "help": str(help)[:100]}

    def every(seconds, fn):
        seconds = max(30, int(seconds))

        async def loop():
            while True:
                await asyncio.sleep(seconds)
                try:
                    await fn()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    record_error(fn, traceback.format_exc(), owner)
        tasks.setdefault(owner, []).append(asyncio.get_running_loop().create_task(loop()))

    return {"command": command, "every": every}


def on_remove(plugin):
    for t in tasks.pop(plugin, []):
        t.cancel()
    for word in [w for w, c in custom_commands.items() if c["plugin"] == plugin]:
        custom_commands.pop(word, None)


def route(orig, t):
    """Words the bot understands because of this file."""
    first = t.split(" ", 1)[0] if t else ""
    if first in custom_commands:
        return "custom_cmd", {"name": first, "rest": orig[len(first):].strip()}
    if re.fullmatch(r"(?:list |show )?(?:my |your )?(?:features|custom commands|abilities)\??", t):
        return "features", {}
    m = re.fullmatch(r"(?:remove|delete|disable|undo) (?:the )?feature (\S+)", t)
    if m:
        return "remove_feature", {"name": m.group(1)}
    if re.fullmatch(r"(?:list |show )?(?:the |your )?(?:lessons|what have you learned|what did you learn)\??", t):
        return "lessons", {}
    m = re.fullmatch(r"(?:remember|note)(?: that| this)?[:,]? (.{5,})", orig, re.I | re.S)
    if m:
        return "lesson_add", {"text": m.group(1).strip()}
    m = re.fullmatch(r"(?:forget|delete|remove) lesson (\d+)", t)
    if m:
        return "lesson_remove", {"num": int(m.group(1))}
    if t in ("clear lessons", "forget all lessons", "forget everything you learned"):
        return "lessons_clear", {}
    if re.fullmatch(r"(?:show |list )?(?:the )?(?:error log|errors|crashes|what went wrong)\??", t):
        return "errors", {}
    m = re.fullmatch(r"fix (?:yourself|the errors?|the bugs?|that|it)|fix (?:the )?(?:feature )?(feature-[\w-]+)", t)
    if m:
        return "selffix", {"name": m.group(1) or ""}
    if re.match(r"(?:add|make|build|create|write|code)\b(?: yourself)?(?: a| an| the| one)?(?: new)? "
                r"(?:feature|command|plugin|ability)\b", t) \
            or re.match(r"(?:teach yourself|code yourself|upgrade yourself|improve yourself|evolve|learn how to|learn to)\b", t):
        return "evolve", {"request": re.sub(r"^\s*evolve[:,]?\s*", "", orig, flags=re.I)}
    return None


def force_shortcut(request):
    return route(request, request.lower().strip()) is not None


# ===================================================================== lessons ====
def load_lessons():
    try:
        return json.loads(LESSONS_FILE.read_text())
    except (OSError, ValueError):
        return []


def save_lessons(items):
    LESSONS_FILE.write_text(json.dumps(items, indent=1))


def add_lesson(text, kind="owner"):
    items = load_lessons()
    text = text.strip()[:300]
    if not text or any(i["t"].lower() == text.lower() for i in items):
        return False
    items.append({"t": text, "kind": kind, "ts": int(time.time())})
    auto = [i for i in items if i["kind"] == "auto"]
    for old in auto[:-12]:                       # keep only the 12 newest automatic lessons
        items.remove(old)
    save_lessons(items[-80:])
    return True


def lessons_prompt(request):
    items = load_lessons()
    if not items:
        return ""
    words = set(re.findall(r"[a-z]{4,}", request.lower()))
    owner = [i for i in items if i["kind"] == "owner"]
    ranked = sorted(enumerate(owner), key=lambda p: (-len(words & set(re.findall(r"[a-z]{4,}", p[1]["t"].lower()))), -p[0]))
    picks = [i["t"] for _, i in ranked[:5]] + [i["t"] for i in items if i["kind"] == "auto"][-3:]
    text = "\n".join(f"- {p}" for p in picks)[:700]
    return f"\n\nThings you learned earlier (always follow them):\n{text}" if text else ""


def learn_from_problem(problem):
    m = re.match(r"it uses names that don't exist: (.+)", problem or "")
    if m:
        add_lesson(f"These names do not exist, never use them: {m.group(1)}. Use the provided helpers instead.", "auto")


# ======================================================================= errors ====
def record_error(fn, tb, plugin=None):
    if plugin is None and fn is not None:
        for name, pairs in G["registry"].items():
            if any(f is fn for _, f in pairs):
                plugin = name
                break
    last = (tb.strip().splitlines() or ["error"])[-1][:200]
    error_log.append({"ts": int(time.time()), "plugin": plugin or "unknown",
                      "func": getattr(fn, "__name__", "?"), "error": last, "tb": tb[-700:]})
    del error_log[:-30]
    try:
        ERRORS_FILE.write_text(json.dumps(error_log))
    except OSError:
        pass


# ======================================================================= review ====
REVIEW_PROMPT = ("You check Discord bot code for the owner. Reply with exactly `OK` if the code does what the "
                 "request asks and has no clear bug. Otherwise reply `PROBLEM:` plus ONE short sentence naming "
                 "the clear bug, or the way it does something different from the request (wrong API, missing "
                 "await, wrong target, hits the wrong people). Only real bugs and mismatches count, not style.")


async def review(request, code):
    """A second opinion on risky or long code, once per request."""
    if os.environ.get("SELF_REVIEW", "1") == "0" or not G["LLM_ON"]:
        return None
    if not (G["danger_reasons"](code) or code.count("\n") > 30):
        return None
    now = time.time()
    for k in [k for k, v in _reviewed.items() if v < now - 300]:
        _reviewed.pop(k, None)
    if request in _reviewed:
        return None
    _reviewed[request] = now
    try:
        out = await asyncio.wait_for(G["llm_chat"](
            [{"role": "system", "content": REVIEW_PROMPT},
             {"role": "user", "content": f"Request: {request}\n\nCode:\n{code[:6000]}"}], max_tokens=120), 30)
    except Exception:
        return None
    out = (out or "").strip()
    if not out or out.upper().startswith("OK") or "PROBLEM" not in out.upper():
        return None
    return "a second reviewer found a problem: " + re.sub(r"(?i)^\W*problem:?\s*", "", out.splitlines()[0])[:240]


# ================================================================== evolving ====
EVOLVE_PROMPT = """You write a NEW FEATURE (a plugin) for a Discord admin bot, using discord.py 2.x, at the owner's request.
Reply with ONE python code block that defines `async def setup():`. Start the code with two comment lines:
# name: short-kebab-name
# says: ONE plain-English sentence telling the owner exactly what the feature does, to whom, and how often.
setup() runs once when the bot starts or the feature is installed. It must only REGISTER things, never act:
  on("member_join", handler)               react to a Discord event (name without "on_"); handler is `async def handler(<event args>)`
  command("weather", handler, help="...")  add a new word the owner can say, like `listen weather paris`;
                                           handler is `async def handler(msg, rest)` and returns a short string reply (rest = text after the word)
  every(300, handler)                      run `async def handler()` every 300 seconds (minimum 30)
Globals ready to use (never import or redefine them): discord, client, asyncio, re, aiohttp, datetime, time, on, command, every,
  OWNER_IDS, find_member(q, guild), find_role(q, guild), find_channel(q, guild), run_parallel, load_state(name, default),
  save_state(name, data), is_trusted(guild, user_id), sec_log(guild, title, text), mcp_call(server, tool, args)
You may import only: datetime, re, json, math, random, asyncio, collections, itertools, textwrap, time, string, typing, difflib, unicodedata, functools, html.
Rules:
- Anything that must survive a restart goes through save_state/load_state (JSON-friendly data). Use specific keys like "feature_<name>".
- There is no `guild`, `channel`, `msg` or `author` global in features: use the event's own objects (message.guild, member.guild).
- Never punish bots, the guild owner, the bot itself (client.user) or anyone in OWNER_IDS.
- Wrap Discord calls in try/except discord.HTTPException and keep handlers fast.
- Forbidden: exec, eval, open, os, sys, subprocess, client.token, client.http, changing OWNER_IDS, shutting the bot down.
Example:
```python
# name: welcome-dm
# says: I will DM every new member a short welcome and count how many I have welcomed.
async def setup():
    async def welcome(member):
        if member.bot:
            return
        data = load_state("feature_welcome-dm", {"count": 0})
        try:
            await member.send(f"Welcome to {member.guild.name}!")
        except discord.HTTPException:
            return
        data["count"] += 1
        save_state("feature_welcome-dm", data)

    async def how_many(msg, rest):
        return f"Welcomed {load_state('feature_welcome-dm', {'count': 0})['count']} members."

    on("member_join", welcome)
    command("welcomed", how_many, help="how many members I welcomed")
```
Output ONLY the code block."""


async def dry_run(code, plugin=None):
    """Run setup() with recorders instead of real hooks, to prove it works before installing."""
    regs = {"events": [], "commands": [], "every": [], "internet": "aiohttp" in code}
    valid = known_events()

    def need_async(kind, fn):
        if not asyncio.iscoroutinefunction(fn):
            raise TypeError(f"each {kind} handler must be `async def`")

    def on(event, fn):
        need_async("event", fn)
        ev = str(event)[3:] if str(event).startswith("on_") else str(event)
        if valid and ev not in valid:
            raise ValueError(f"`{event}` is not a Discord event I know")
        regs["events"].append(ev)

    def command(word, fn, help=""):
        need_async("command", fn)
        word = str(word).strip().lower()
        if not re.fullmatch(r"[a-z0-9_-]{2,24}", word):
            raise ValueError("command words use letters, numbers, - or _ (2 to 24 characters)")
        have = custom_commands.get(word)
        if have and have["plugin"] != plugin:
            raise ValueError(f"`{word}` is already used by {have['plugin']}")
        if _is_builtin(word):
            raise ValueError(f"`{word}` is already a built-in command word, pick another")
        regs["commands"].append(word)

    def every(seconds, fn):
        need_async("timer", fn)
        regs["every"].append(max(30, int(seconds)))

    ns = G["make_ns"](plugin="__dryrun__")
    ns.update(on=on, command=command, every=every, save_state=lambda *a, **k: None)
    try:
        exec(compile(code, "<dryrun>", "exec"), ns)
        await asyncio.wait_for(ns["setup"](), timeout=10)
    finally:
        G["remove_listeners"]("__dryrun__")
    return regs


async def _generate(messages, request, plugin=None):
    """Ask for the plugin, check it six ways, and send problems back to the AI until it passes."""
    problem = ""
    for attempt in range(3):
        reply = await G["llm_chat"](messages, max_tokens=1800, code=True,
                                   avoid=(G["last_llm"].get("provider") if attempt else None))
        regs = code = None
        if not re.search(r"async def setup\s*\(", reply):
            problem = "reply with ONE code block that defines `async def setup():`"
        else:
            code = G["extract_code"](reply)
            problem = G["check_code"](code)
            if not problem:
                bad = policy_check(code)
                problem = ("it does things features may not do: " + "; ".join(bad)) if bad else None
            if not problem:
                miss = _unbound_feature_names(code)
                problem = (f"it uses {', '.join(miss)}, which don't exist inside features; "
                           "use the event's own objects instead") if miss else None
            if not problem:
                try:
                    regs = await dry_run(code, plugin)
                    if not (regs["events"] or regs["commands"] or regs["every"]):
                        problem = "setup() registered nothing: use on(), command() or every()"
                except Exception as e:
                    problem = f"setup() failed when I test-ran it: {type(e).__name__}: {str(e)[:200]}"
            if not problem and attempt == 0:
                problem = await review(request, code)
        if not problem:
            name = re.search(r"^#\s*name:\s*([\w-]+)", code, re.M)
            says = re.search(r"^#\s*says:\s*(.+)$", code, re.M)
            slug = re.sub(r"[^a-z0-9-]+", "-", (name.group(1) if name else request).lower()).strip("-")[:30] or "feature"
            return code, regs, (says.group(1).strip() if says else "(no description given)"), slug, None
        messages = messages + [{"role": "assistant", "content": reply},
                               {"role": "user", "content": f"Problem: {problem}. Fix it and output the full corrected code block only."}]
    return None, None, None, None, problem


def _regs_text(regs):
    bits = []
    if regs["events"]:
        bits.append("reacts to: " + ", ".join(sorted(set(regs["events"]))))
    if regs["commands"]:
        bits.append("adds the words: " + ", ".join(f"`{c}`" for c in regs["commands"]))
    if regs["every"]:
        bits.append("runs every " + ", ".join(f"{s}s" for s in regs["every"]))
    return "; ".join(bits) + ("; contacts outside websites" if regs["internet"] else "")


async def _install(msg, messages, request, plugin=None):
    code, regs, says, slug, problem = await _generate(messages, request, plugin)
    if not code:
        return f"I couldn't get a working version after 3 tries. The last problem: {problem}. Try describing it more simply."
    existing = {p.stem for p in G["PLUGIN_DIR"].glob("feature-*.py")} if G["PLUGIN_DIR"].exists() else set()
    name = plugin or f"feature-{slug}"
    if not plugin:
        base, n = name, 2
        while name in existing:
            name, n = f"{base}-{n}", n + 1
    text = (f"I wrote a feature called `{name}`.\n{says}\nWhat it does: {_regs_text(regs)}.\n"
            "It keeps running after restarts. I test-ran it and it passed my safety checks. "
            f"Remove it any time with `listen remove feature {name.replace('feature-', '')}`.")
    if os.environ.get("SELFCODE_AUTO", "0") != "1" and not await G["ask_permission"](msg, text, code):
        return "Cancelled. I didn't install anything."
    try:
        await G["install_system"](code, request, name=name)
    except Exception as e:
        return f"It passed my tests but failed to start for real: {type(e).__name__}: {str(e)[:200]}. Nothing was installed."
    return f"Installed `{name}`. {says}\n{_regs_text(regs)}."


async def act_evolve(msg, request="", **_):
    if not G["LLM_ON"]:
        return "I need an AI model configured to write new features."
    request = request.strip()
    if len(request) < 8:
        return "Tell me what the feature should do, like `listen add a feature that welcomes new members in #general`."
    have = ", ".join(sorted(p.stem for p in G["PLUGIN_DIR"].glob("feature-*.py"))) if G["PLUGIN_DIR"].exists() else ""
    messages = [{"role": "system", "content": EVOLVE_PROMPT + lessons_prompt(request)},
                {"role": "user", "content": f"{G['server_context'](msg.guild)}\nFeatures I already wrote: {have or 'none'}\n\nOwner request: {request}"}]
    return await _install(msg, messages, request)


async def act_selffix(msg, name="", **_):
    name = (name or "").strip()
    if not name:
        recent = [e for e in reversed(error_log) if str(e.get("plugin", "")).startswith("feature-")]
        if not recent:
            return ("No crashes recorded from features I wrote. (Built-in systems like the antinuke are "
                    "managed by the bot's own code, so I won't rewrite those.)")
        name = recent[0]["plugin"]
    f = G["PLUGIN_DIR"] / f"{name}.py"
    if not name.startswith("feature-") or not f.exists():
        return f"I only repair features I wrote (they start with `feature-`), and I don't have `{name}`."
    errs = "\n---\n".join(e["tb"] for e in error_log if e.get("plugin") == name)[-1500:] or "(no traceback saved)"
    messages = [{"role": "system", "content": EVOLVE_PROMPT},
                {"role": "user", "content": "This feature crashed. Fix the bug but keep what it does. Output the full corrected "
                                            f"plugin with the same `# name:` line.\n\nCurrent code:\n{f.read_text()[:6000]}\n\nErrors:\n{errs}"}]
    return await _install(msg, messages, f"fix {name}", plugin=name)


async def act_custom_cmd(msg, name="", rest="", **_):
    c = custom_commands.get(name)
    if not c:
        return f"I don't have a command called `{name}`."
    try:
        out = await asyncio.wait_for(c["fn"](msg, rest), timeout=120)
    except Exception:
        tb = traceback.format_exc()
        record_error(c["fn"], tb, c["plugin"])
        return (f"`{name}` crashed: {tb.strip().splitlines()[-1][:160]}\n"
                "Say `listen fix yourself` and I'll try to repair it.")
    return str(out)[:1900] if out is not None else "Done."


# ============================================================ small commands ====
def _ago(ts):
    s = int(time.time() - ts)
    return f"{s}s" if s < 120 else f"{s // 60}m" if s < 7200 else f"{s // 3600}h"


async def act_features(msg, **_):
    files = sorted(G["PLUGIN_DIR"].glob("feature-*.py")) if G["PLUGIN_DIR"].exists() else []
    if not files:
        return "I haven't written any features yet. Try `listen add a feature that ...`."
    lines = []
    for f in files:
        says = re.search(r"^#\s*says:\s*(.+)$", f.read_text(), re.M)
        words = [w for w, c in custom_commands.items() if c["plugin"] == f.stem]
        lines.append(f"`{f.stem}`: {says.group(1)[:110] if says else ''}" + (f" (say: {', '.join(words)})" if words else ""))
    return "Features I wrote:\n" + "\n".join(lines)


async def act_remove_feature(msg, name="", **_):
    name = name if name.startswith("feature-") else f"feature-{name}"
    if not (G["PLUGIN_DIR"] / f"{name}.py").exists():
        return f"I don't have a feature called `{name}`. Say `listen features` to see them."
    return await G["act_remove_system"](msg, name=name)


async def act_lessons(msg, **_):
    items = load_lessons()
    if not items:
        return "I haven't learned anything yet. Teach me with `listen remember that <something>`."
    return "What I've learned:\n" + "\n".join(
        f"{n}. {i['t']}" + (" (picked up myself)" if i["kind"] == "auto" else "") for n, i in enumerate(items, 1))[:1900]


async def act_lesson_add(msg, text="", **_):
    return f"Remembered: {text[:200]}" if add_lesson(text) else "I already know that."


async def act_lesson_remove(msg, num=0, **_):
    items = load_lessons()
    if not 1 <= num <= len(items):
        return "No lesson with that number. Say `listen lessons` to see them."
    gone = items.pop(num - 1)
    save_lessons(items)
    return f"Forgot: {gone['t'][:120]}"


async def act_lessons_clear(msg, **_):
    save_lessons([])
    return "Forgot all lessons."


async def act_errors(msg, **_):
    if not error_log:
        return "No crashes recorded."
    return "Recent crashes (newest first):\n" + "\n".join(
        f"- {_ago(e['ts'])} ago `{e['plugin']}`: {e['error'][:110]}" for e in reversed(error_log[-8:]))


def context_text(guild):
    bits = []
    if custom_commands:
        bits.append("Custom command words I wrote: " + ", ".join(sorted(custom_commands)))
    recent = [e for e in error_log if e["ts"] > time.time() - 3600]
    if recent:
        bits.append(f"{len(recent)} crash(es) in the last hour, latest in `{recent[-1]['plugin']}`.")
    return " | ".join(bits)


# ======================================================================== init ====
def init(g):
    """Called once from bot.py with its globals(); G stays a LIVE view of them, not a copy."""
    global G
    G = g
    try:
        error_log.extend(json.loads(ERRORS_FILE.read_text())[-30:])
    except (OSError, ValueError):
        pass
    g["SAFE_NAMES"].update({"command", "every"})
    g["META"] = tuple(g["META"]) + ("features", "remove_feature", "lessons", "lesson_add", "lesson_remove",
                                    "lessons_clear", "errors", "selffix", "evolve", "custom_cmd")
    g["ACTIONS"].update({
        "evolve": act_evolve, "selffix": act_selffix, "custom_cmd": act_custom_cmd, "features": act_features,
        "remove_feature": act_remove_feature, "lessons": act_lessons, "lesson_add": act_lesson_add,
        "lesson_remove": act_lesson_remove, "lessons_clear": act_lessons_clear, "errors": act_errors})
    g["EXTRA_ROUTES"].append(route)
    g["EXTRA_NS"].append(extra_ns)
    g["ON_REMOVE"].append(on_remove)
    g["ERROR_HOOKS"].append(record_error)
    g["PROMPT_HOOKS"].append(lessons_prompt)
    g["CONTEXT_HOOKS"].append(context_text)
    g["PROBLEM_HOOKS"].append(learn_from_problem)
    g["REVIEW_HOOKS"].append(review)
    g["FORCE_SHORTCUT"].append(force_shortcut)

    slash, begin = g["slash"], g["_begin"]

    @slash("evolve", "Have the bot write a new feature for itself", request="What the new feature should do")
    async def s_evolve(i: discord.Interaction, request: str):
        ctx = await begin(i)
        await ctx.reply(await act_evolve(ctx, request=request))

    @slash("features", "List the features the bot wrote for itself")
    async def s_features(i: discord.Interaction):
        ctx = await begin(i)
        await ctx.reply(await act_features(ctx))

    @slash("lessons", "Show what the bot has learned")
    async def s_lessons(i: discord.Interaction):
        ctx = await begin(i)
        await ctx.reply(await act_lessons(ctx))

    @slash("errors", "Show recent crashes in always-on code")
    async def s_errors(i: discord.Interaction):
        ctx = await begin(i)
        await ctx.reply(await act_errors(ctx))
