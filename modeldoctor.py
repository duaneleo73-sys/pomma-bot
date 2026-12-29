"""
modeldoctor.py: finds out which of your AI models really work.

  listen test models              asks every configured model a small question, and the code models a small
                                  coding question whose answer is checked by actually running it (also /modelcheck)
  listen test models and fix      also stops using dead models for a while, keeps weak coders off code
                                  duty, and moves a healthy model to the front if the first one is broken
  MODEL_CHECK_ON_START=1          does the same quick check every time the bot starts (uses a few requests)

It reports the reason in plain words, for example a wrong address, a bad key, a plan that doesn't include
the model, or a model that answers but writes wrong code.
"""
import ast
import asyncio
import json
import os
import re
import time
from pathlib import Path

import discord

G = {}
HEALTH_FILE = Path(__file__).parent / "model_health.json"

CODE_TASK = ("Reply with ONE python code block that defines `async def run():` and returns the sum of the "
             "squares of the whole numbers 1 to 10 as a string. Nothing else.")
SAFE_BUILTINS = {n: __builtins__[n] if isinstance(__builtins__, dict) else getattr(__builtins__, n)
                 for n in ("sum", "range", "str", "len", "int", "float", "list", "dict", "set", "tuple", "abs", "min",
                           "max", "round", "sorted", "zip", "enumerate", "map", "filter", "bool", "pow", "divmod",
                           "all", "any", "reversed", "print")}


def _code_is_safe(code: str) -> bool:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for n in ast.walk(tree):
        if isinstance(n, (ast.Import, ast.ImportFrom)):
            return False
        if isinstance(n, ast.Name) and n.id in ("exec", "eval", "open", "compile", "__import__", "input"):
            return False
        if isinstance(n, ast.Attribute) and n.attr.startswith("__"):
            return False
    return True


async def _run_answer(reply: str) -> str:
    """Run the code the model wrote for the tiny test task and return what it produced."""
    code = G["extract_code"](reply)
    if not _code_is_safe(code):
        return "(code not run: it used imports or unsafe calls)"
    ns = {"__builtins__": SAFE_BUILTINS}
    exec(compile(code, "<modeltest>", "exec"), ns)
    return str(await asyncio.wait_for(ns["run"](), timeout=3)).strip()


def _describe(e) -> str:
    if isinstance(e, asyncio.TimeoutError):
        return "request timed out (temporary; check the provider or network and retry)"
    text = str(e)
    low = text.lower()
    status = re.search(r"\) (\d{3}):", text)
    code = status.group(1) if status else ""
    if "<html" in low or "<!doctype" in low:
        why = "that address is a website, not an AI service (check the LLM*_BASE_URL line)"
    elif code in ("401", "403") or "api key" in low or "unauthorized" in low:
        why = "the key was rejected (wrong key, or it lacks permission)"
    elif code == "402" or "payment" in low or "credit" in low:
        why = "the plan or account can't use this model (payment or credits needed)"
    elif code == "404" or "not found" in low or "no endpoints" in low or "unavailable for free" in low:
        why = "address or model name not found (check the address ends correctly and the model id is exact)"
    elif code == "400":
        why = "the request was refused (often a wrong model name)"
    elif code == "429" or "quota" in low or "rate" in low:
        why = "rate limit or daily quota used up"
    elif code in ("500", "502", "503", "504") or "overload" in low:
        why = "the provider is busy or down"
    elif "cannot connect" in low or "name or service" in low or "getaddrinfo" in low:
        why = "can't reach that address at all (typo in the address?)"
    elif "timeout" in low or "timed out" in low or not text:
        why = "no answer in time"
    else:
        why = text[:110]
    return why


async def _timed(p, messages, code, max_tokens):
    t0 = time.time()
    reply = await asyncio.wait_for(G["_call_provider"](p, messages, code, max_tokens), timeout=75)
    return reply, time.time() - t0


async def check_provider(p, deep=True):
    """Returns {'chat': ..., 'code': ...} where each is {'ok', 'secs', 'status', 'why'}."""
    saved = dict(G["last_llm"]) if "last_llm" in G else None     # testing must not look like real use
    out = {}
    try:
        try:
            reply, secs = await _timed(p, [{"role": "user", "content": "Reply with exactly the word: ok"}], False, 20)
            good = reply.strip().lower().startswith("ok")
            out["chat"] = {"ok": good, "secs": round(secs, 1), "status": "ok" if good else "weak",
                           "why": "" if good else f"answered {reply.strip()[:40]!r} instead of 'ok'"}
        except Exception as e:
            retry = getattr(e, "retryable", False) or isinstance(e, asyncio.TimeoutError)
            out["chat"] = {"ok": False, "secs": 0, "status": "busy" if retry else "dead", "why": _describe(e)}
            return out                                             # no point testing code on a dead model
        if deep and p["role"] in ("both", "code"):
            try:
                reply, secs = await _timed(p, [{"role": "user", "content": CODE_TASK}], True, 400)
                try:
                    answer = await _run_answer(reply)
                except Exception as e:
                    answer = f"(code failed: {type(e).__name__})"
                good = answer == "385"
                out["code"] = {"ok": good, "secs": round(secs, 1), "status": "ok" if good else "weak",
                               "why": "" if good else f"wrote code that gave {answer[:40]!r}, expected 385"}
            except Exception as e:
                retry = getattr(e, "retryable", False) or isinstance(e, asyncio.TimeoutError)
                out["code"] = {"ok": False, "secs": 0, "status": "busy" if retry else "dead", "why": _describe(e)}
    finally:
        if saved is not None:
            G["last_llm"].clear()
            G["last_llm"].update(saved)
    return out


def _verdict(res):
    chat, code = res.get("chat"), res.get("code")
    if chat["status"] == "dead" or (code and code["status"] == "dead"):
        return "DEAD"
    if chat["status"] == "busy" or (code and code["status"] == "busy"):
        return "BUSY"
    if chat["status"] == "weak" or (code and code["status"] == "weak"):
        return "WEAK"
    return "OK"


async def run_check(deep=True, apply=False):
    providers = list(G["PROVIDERS"])
    if not providers:
        return "No AI is configured, so there's nothing to test."
    t0 = time.time()
    sem = asyncio.Semaphore(4)

    async def one(p):
        async with sem:
            return await check_provider(p, deep)
    results = await asyncio.gather(*(one(p) for p in providers))
    report, health, notes = [], {}, []
    now = time.time()
    for p, res in zip(providers, results):
        v = _verdict(res)
        health[p["name"]] = {"model": p["model"], "verdict": v, "ts": int(now), "result": res}
        bits = []
        for kind in ("chat", "code"):
            r = res.get(kind)
            if r:
                label = f"{kind} {r['secs']}s ok" if r["ok"] else f"{kind} {r['status']}: {r['why']}"
                bits.append(label)
        shown = p["model"] + (f" / code: {p['code_model']}" if p["code_model"] else "")
        report.append(f"**{v}** `{p['name']}` {shown}: " + " | ".join(bits))
        if apply:
            if v == "DEAD":
                G["cool"][p["name"]] = now + 6 * 3600
                notes.append(f"`{p['name']}` is dead, so I'll skip it for 6 hours. Fix its address, key or model name in .env, then restart.")
            elif v == "WEAK" and res.get("code") and not res["code"]["ok"] and p["role"] == "both":
                p["role"] = "chat"
                notes.append(f"`{p['name']}` fails the coding test, so it will only be used for chat until a restart.")
    if apply:
        order = [p for p in G["PROVIDERS"]]
        ok_names = {n for n, h in health.items() if h["verdict"] in ("OK", "BUSY")}
        if order and order[0]["name"] not in ok_names:
            best = next((p for p in order if p["name"] in ok_names and health[p["name"]]["verdict"] == "OK"), None)
            if best:
                G["PROVIDERS"].sort(key=lambda q: q["name"] != best["name"])
                G["save_settings"]()
                notes.append(f"The first model was unhealthy, so `{best['name']}` ({best['model']}) is now tried first.")
    try:
        HEALTH_FILE.write_text(json.dumps(health, indent=1))
    except OSError:
        pass
    healthy = sum(h["verdict"] == "OK" for h in health.values())
    head = f"Model check ({round(time.time() - t0)}s): {healthy} of {len(providers)} fully healthy."
    tail = "\n" + "\n".join(notes) if notes else ("" if apply else "\nSay `listen test models and fix` to act on this.")
    return head + "\n" + "\n".join(report) + tail


# ---------------------------------------------------------------- commands ----
async def act_models_test(msg, apply=False, **_):
    if not G["PROVIDERS"]:
        return "No AI is configured, so there's nothing to test."
    return await run_check(deep=True, apply=apply)


def route(orig, t):
    m = re.fullmatch(r"(?:test|check|benchmark|diagnose|doctor)(?: all| my| the)? (?:models?|ai|llms?|providers?)"
                     r"(?: and (?:fix|apply)(?: them| it)?)?\??", t) or re.fullmatch(r"model doctor(?: and fix)?", t)
    if m:
        return "models_test", {"apply": " and fix" in t or " and apply" in t}
    if re.fullmatch(r"fix (?:the |my )?(?:models?|ai|providers?)", t):
        return "models_test", {"apply": True}
    return None


async def startup_check(*_):
    await asyncio.sleep(5)
    try:
        text = await run_check(deep=False, apply=True)
        print(text)
    except Exception as e:
        print("model check failed:", e)


def init(g):
    global G
    G = g
    g["META"] = tuple(g["META"]) + ("models_test",)
    g["ACTIONS"]["models_test"] = act_models_test
    g["EXTRA_ROUTES"].append(route)

    @g["slash"]("modelcheck", "Test every AI model and see which ones really work",
                apply="Also skip dead models and fix the order")
    async def s_modelcheck(i: discord.Interaction, apply: bool = False):
        ctx = await g["_begin"](i)
        await ctx.reply(await act_models_test(ctx, apply=apply))

    if os.environ.get("MODEL_CHECK_ON_START", "0") == "1":
        g["client"].extra.setdefault("on_ready", []).append(startup_check)
