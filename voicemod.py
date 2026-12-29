"""
voicemod.py: automatic voice moderation for Pomma.

  - Automatically joins occupied voice channels without moderators and rotates between them.
  - Transcribes speech chunks with Groq Whisper using the configured Groq API key.
  - If heavy swearing is detected (from a non-trusted, non-admin member), server-mutes them in voice
    and logs an alert via sec_log.

Commands:
  listen voicemod status              show whether voice mod is active & dependencies are installed
  listen voicemod on / off            enable or disable auto-join voice moderation
  /voicemod on / off / status          slash-command equivalents
  listen voicemod add <word>          add a blocked word/phrase
  listen voicemod remove <word>       remove a blocked word/phrase
  listen voicemod unmute @user        remove server voice mute from a member

Optional dependencies required for voice receive:
  pip install discord-ext-voice-recv  (installs PyNaCl as a dependency)
  (and libopus installed on the system, e.g. `brew install opus` on macOS)
"""
import asyncio
import aiohttp
import io
import json
import os
import re
import time
import wave
from pathlib import Path

import discord

G = {}
CONFIG_FILE = Path(__file__).parent / "state" / "voicemod.json"
WORDS_FILE = Path(__file__).parent / "state" / "voice_mod_words.json"

GROQ_WHISPER_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
WHISPER_MODEL = "whisper-large-v3-turbo"

# Default heavy profanity / slur list (editable in state/voice_mod_words.json)
DEFAULT_HEAVY_WORDS = [
    "motherfucker",
    "muthafucka",
    "cocksucker",
    "nigger",
    "nigga",
    "faggot",
    "retard",
    "cunt",
    "whore",
    "slut",
    "bitchass",
    "kys",
    "kill yourself",
]

# Audio buffering params (Discord delivers 48kHz, 16-bit, stereo PCM)
SAMPLE_RATE = 48000
CHANNELS = 2
SAMPLE_WIDTH = 2
MIN_SPEECH_BYTES = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH * 3   # ~3 seconds of speech
MAX_SPEECH_BYTES = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH * 8   # flush at ~8 seconds
SILENCE_FLUSH_SEC = 1.6
VOICE_ROTATION_SECONDS = 30
VOICE_NOTICE_COOLDOWN = 1800

# Runtime state
_active_sinks = {}      # guild_id -> (voice_client, sink, flush_task)
_muted_cooldown = {}    # (guild_id, user_id) -> ts
_rotation_tasks = {}    # guild_id -> task rotating through occupied voice channels
_rotation_wakeups = {}  # guild_id -> event for immediate channel changes
_voice_locks = {}       # guild_id -> serialize voice connection changes
_announcement_times = {}  # (guild_id, channel_id) -> last public start notice
_announcement_failures = {}  # (guild_id, channel_id) -> last failed notice attempt
_transcription_lock = asyncio.Lock()

try:
    from discord.ext import voice_recv  # type: ignore
    HAS_VOICE_RECV = True
except Exception:
    voice_recv = None
    HAS_VOICE_RECV = False

def _load_cfg() -> dict:
    try:
        d = json.loads(CONFIG_FILE.read_text())
        if isinstance(d, dict):
            return {"enabled": bool(d.get("enabled", True))}
    except (OSError, ValueError):
        pass
    return {"enabled": True}


def _save_cfg(cfg: dict):
    CONFIG_FILE.parent.mkdir(exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def _load_words() -> list:
    try:
        d = json.loads(WORDS_FILE.read_text())
        if isinstance(d, list):
            return [str(w).strip().lower() for w in d if str(w).strip()]
    except (OSError, ValueError):
        pass
    WORDS_FILE.parent.mkdir(exist_ok=True)
    WORDS_FILE.write_text(json.dumps(DEFAULT_HEAVY_WORDS, indent=2))
    return list(DEFAULT_HEAVY_WORDS)


def _save_words(words: list):
    WORDS_FILE.parent.mkdir(exist_ok=True)
    WORDS_FILE.write_text(json.dumps(sorted(set(w.lower().strip() for w in words if w.strip())), indent=2))


def _find_groq_key() -> str:
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if key:
        return key
    for provider in G.get("PROVIDERS", []):
        if "groq.com" in (provider.get("base") or "").lower() and provider.get("key"):
            return provider["key"].strip()
    return ""


def _pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def _match_heavy_swear(text: str):
    low = (text or "").lower()
    if not low:
        return None
    for phrase in _load_words():
        if not phrase:
            continue
        if " " in phrase:
            if phrase in low:
                return phrase
        else:
            if re.search(rf"\b{re.escape(phrase)}\w*\b", low):
                return phrase
    return None


async def _transcribe_groq(wav_bytes: bytes, api_key: str) -> str:
    form = aiohttp.FormData()
    form.add_field("file", wav_bytes, filename="speech.wav", content_type="audio/wav")
    form.add_field("model", WHISPER_MODEL)
    form.add_field("response_format", "json")
    form.add_field("temperature", "0")
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"Authorization": f"Bearer {api_key}"}
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(GROQ_WHISPER_URL, data=form, headers=headers) as response:
            if response.status != 200:
                raise RuntimeError(f"Groq transcription returned HTTP {response.status}")
            data = await response.json(content_type=None)
            return (data.get("text") or "").strip() if isinstance(data, dict) else ""


async def _handle_transcript(guild: discord.Guild, uid: int, channel: discord.VoiceChannel, text: str):
    hit = _match_heavy_swear(text)
    if not hit:
        return
    is_trusted = G.get("is_trusted")
    if is_trusted and is_trusted(guild, uid):
        return
    member = guild.get_member(uid)
    if member is None or member.bot:
        return
    perms = getattr(member, "guild_permissions", None)
    if perms is not None and perms.administrator:
        return
    now_ts = time.time()
    ckey = (guild.id, uid)
    if now_ts - _muted_cooldown.get(ckey, 0) < 15:
        return
    _muted_cooldown[ckey] = now_ts
    try:
        await member.edit(mute=True, reason=f"voicemod: heavy swearing ({hit})")
        outcome = "server-muted in voice"
    except discord.HTTPException as e:
        outcome = f"mute failed ({e.status})"
    sec_log = G.get("sec_log")
    if sec_log:
        await sec_log(
            guild,
            "Voice Moderation Mute",
            f"**User:** {member.mention} (`{uid}`)\n"
            f"**Channel:** {channel.mention}\n"
            f"**Matched:** `{hit}`\n"
            f"**Transcript:** {text[:300]}\n"
            f"**Action:** {outcome}\n"
            f"Unmute with `listen voicemod unmute {uid}`.",
            colour=0xe74c3c,
        )


def _make_sink(guild: discord.Guild):
    class _ModSink(voice_recv.AudioSink):
        def __init__(self):
            super().__init__()
            self.buffers = {}     # uid -> bytearray
            self.last_seen = {}   # uid -> ts

        def wants_opus(self) -> bool:
            return False

        def write(self, user, data):
            if user is None or getattr(user, "bot", False):
                return
            pcm = getattr(data, "pcm", None)
            if not pcm:
                return
            uid = user.id
            buf = self.buffers.setdefault(uid, bytearray())
            buf.extend(pcm)
            self.last_seen[uid] = time.time()

        def pop_ready(self):
            now = time.time()
            ready = []
            for uid in list(self.buffers.keys()):
                buf = self.buffers[uid]
                if not buf:
                    continue
                idle = now - self.last_seen.get(uid, now)
                if len(buf) >= MAX_SPEECH_BYTES or (len(buf) >= MIN_SPEECH_BYTES and idle >= SILENCE_FLUSH_SEC):
                    ready.append((uid, bytes(buf)))
                    buf.clear()
                elif idle >= 6.0:
                    # drop very short noise blips after 6s idle
                    buf.clear()
            return ready

        def cleanup(self):
            self.buffers.clear()
            self.last_seen.clear()

    return _ModSink()


async def _flush_loop(guild: discord.Guild, vc, sink, channel):
    try:
        while vc.is_connected():
            await asyncio.sleep(1.0)
            api_key = _find_groq_key()
            if not api_key:
                continue
            for uid, pcm in sink.pop_ready():
                try:
                    wav = _pcm_to_wav(pcm)
                    async with _transcription_lock:
                        text = await _transcribe_groq(wav, api_key)
                    if text:
                        await _handle_transcript(guild, uid, channel, text)
                except Exception as e:
                    print(f"voicemod: Groq transcription failed: {e}")
    except asyncio.CancelledError:
        pass


def _is_moderator(member: discord.Member) -> bool:
    if not member or not member.guild:
        return False
    if member.id == member.guild.owner_id:
        return True
    perms = getattr(member, "guild_permissions", None)
    if perms and any(getattr(perms, name, False) for name in (
        "administrator", "manage_guild", "manage_messages", "kick_members",
        "ban_members", "moderate_members",
    )):
        return True
    is_trusted = G.get("is_trusted")
    return bool(is_trusted and is_trusted(member.guild, member.id))


def _channel_has_moderator(channel: discord.VoiceChannel) -> bool:
    return any(_is_moderator(member) for member in channel.members if not member.bot)


async def _announce_watch_start(channel: discord.VoiceChannel) -> bool:
    key = (channel.guild.id, channel.id)
    now = time.time()
    if now - _announcement_times.get(key, 0) < VOICE_NOTICE_COOLDOWN:
        return True
    if now - _announcement_failures.get(key, 0) < VOICE_NOTICE_COOLDOWN:
        return False
    notice = (
        "\U0001f399\ufe0f **Voice watch is on in this channel.** No moderator is here, so I'm "
        "transcribing speech with Groq Whisper to catch slurs and heavy swearing. Audio chunks "
        "are sent to Groq; Pomma doesn't save them, and only flagged lines go to the mods. "
        "**Warning:** detected heavy swearing or slurs from non-moderators trigger an automatic "
        "server mute. I leave when a moderator joins."
    )
    try:
        await channel.send(notice, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException as e:
        _announcement_failures[key] = now
        print(f"voicemod: couldn't post voice-watch notice in {channel.name}: {e}")
        return False
    _announcement_times[key] = now
    _announcement_failures.pop(key, None)
    return True


async def _announce_watch_pause(channel: discord.VoiceChannel):
    try:
        await channel.send(
            "\U0001f399\ufe0f Voice watch is paused in this channel because a moderator joined.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException as e:
        print(f"voicemod: couldn't post voice-watch pause notice in {channel.name}: {e}")


async def _leave_guild(guild_id: int):
    entry = _active_sinks.pop(guild_id, None)
    if not entry:
        return
    vc, _sink, task = entry
    task.cancel()
    try:
        if vc.is_listening():
            vc.stop_listening()
    except Exception:
        pass
    try:
        if vc.is_connected():
            await vc.disconnect(force=True)
    except Exception:
        pass


async def _connect_and_listen(channel: discord.VoiceChannel):
    guild = channel.guild
    if not HAS_VOICE_RECV or not _find_groq_key() or _channel_has_moderator(channel):
        return False
    lock = _voice_locks.setdefault(guild.id, asyncio.Lock())
    async with lock:
        existing = _active_sinks.get(guild.id)
        if existing:
            vc, _sink, _task = existing
            if vc.is_connected() and vc.channel and vc.channel.id == channel.id:
                return True
            await _leave_guild(guild.id)
        try:
            vc = await channel.connect(cls=voice_recv.VoiceRecvClient, self_deaf=False)
            if not await _announce_watch_start(channel):
                await vc.disconnect(force=True)
                return False
            sink = _make_sink(guild)
            vc.listen(sink)
            task = asyncio.create_task(_flush_loop(guild, vc, sink, channel))
            _active_sinks[guild.id] = (vc, sink, task)
            return True
        except Exception as e:
            print(f"voicemod: failed to join {channel.name}: {e}")
            return False


def _occupied_voice_channels(guild: discord.Guild):
    return sorted(
        (ch for ch in guild.voice_channels
         if any(not member.bot for member in ch.members) and not _channel_has_moderator(ch)),
        key=lambda ch: (ch.position, ch.id),
    )


async def _rotate_voice_channels(guild: discord.Guild, wakeup: asyncio.Event):
    try:
        while _load_cfg().get("enabled", True):
            timed_out = False
            try:
                await asyncio.wait_for(wakeup.wait(), timeout=VOICE_ROTATION_SECONDS)
            except asyncio.TimeoutError:
                timed_out = True
            wakeup.clear()
            if not _load_cfg().get("enabled", True):
                break

            channels = _occupied_voice_channels(guild)
            if not channels:
                await _leave_guild(guild.id)
                continue

            entry = _active_sinks.get(guild.id)
            vc = entry[0] if entry else None
            current_id = vc.channel.id if vc and vc.is_connected() and vc.channel else None
            channel_ids = [ch.id for ch in channels]
            if current_id not in channel_ids:
                target = channels[0]
            elif timed_out and len(channels) > 1:
                current_index = channel_ids.index(current_id)
                target = channels[(current_index + 1) % len(channels)]
            else:
                continue

            if target.id != current_id:
                await _connect_and_listen(target)
    except asyncio.CancelledError:
        pass
    finally:
        if _rotation_tasks.get(guild.id) is asyncio.current_task():
            _rotation_tasks.pop(guild.id, None)
            _rotation_wakeups.pop(guild.id, None)


def _ensure_rotation(guild: discord.Guild):
    task = _rotation_tasks.get(guild.id)
    if task is None or task.done():
        wakeup = asyncio.Event()
        _rotation_wakeups[guild.id] = wakeup
        wakeup.set()
        _rotation_tasks[guild.id] = asyncio.create_task(_rotate_voice_channels(guild, wakeup))


async def _stop_rotation(guild_id: int):
    task = _rotation_tasks.pop(guild_id, None)
    _rotation_wakeups.pop(guild_id, None)
    if task and task is not asyncio.current_task():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _join_and_listen(channel: discord.VoiceChannel):
    guild = channel.guild
    if not HAS_VOICE_RECV or not _find_groq_key():
        return
    if _channel_has_moderator(channel):
        _ensure_rotation(guild)
        return
    existing = _active_sinks.get(guild.id)
    if existing:
        vc, _sink, _task = existing
        if vc.is_connected() and vc.channel:
            if vc.channel.id == channel.id or any(not member.bot for member in vc.channel.members):
                _ensure_rotation(guild)
                return
    if await _connect_and_listen(channel):
        _ensure_rotation(guild)


async def _on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if member.bot or not member.guild:
        return
    if not _load_cfg().get("enabled", True):
        return
    guild = member.guild
    before_channel = before.channel
    after_channel = after.channel
    channel_changed = after_channel is not None and (
        before_channel is None or before_channel.id != after_channel.id
    )
    if _is_moderator(member):
        entry = _active_sinks.get(guild.id)
        if (channel_changed and entry and entry[0].is_connected() and entry[0].channel
                and entry[0].channel.id == after_channel.id):
            await _announce_watch_pause(after_channel)
        wakeup = _rotation_wakeups.get(guild.id)
        if wakeup:
            wakeup.set()
        elif before_channel is not after_channel:
            _ensure_rotation(guild)
        return
    # A non-bot member joined a voice channel -> turn on voice moderation automatically
    if channel_changed:
        await _join_and_listen(after_channel)
        return
    # If the active channel empties, move to another occupied channel or disconnect.
    entry = _active_sinks.get(guild.id)
    if entry and before_channel is not None:
        vc = entry[0]
        if vc.is_connected() and vc.channel and vc.channel.id == before_channel.id:
            humans = [m for m in before_channel.members if not m.bot]
            if not humans:
                wakeup = _rotation_wakeups.get(guild.id)
                if wakeup:
                    wakeup.set()
                else:
                    await _leave_guild(guild.id)


# ============================================================ commands ====
async def act_voicemod(msg, mode="status", target="", **_):
    if mode == "on":
        _save_cfg({"enabled": True})
        missing = []
        if not HAS_VOICE_RECV:
            missing.append("`discord-ext-voice-recv` and `PyNaCl`")
        if not _find_groq_key():
            missing.append("a Groq API key")
        if missing:
            return ("Voice watch is enabled but dependencies are missing: " + ", ".join(missing)
                    + ". Install them on the bot host with "
                    "`pip install discord-ext-voice-recv`, install libopus, and configure "
                    "`GROQ_API_KEY` or a Groq provider.")
        # Immediately join if anyone is already in voice
        for ch in msg.guild.voice_channels:
            if any(not m.bot for m in ch.members):
                await _join_and_listen(ch)
                return (f"Voice watch **ON** — it monitors occupied channels without a moderator, using "
                        f"Groq `{WHISPER_MODEL}` transcription; it leaves a channel when a moderator joins.")
        return ("Voice watch **ON** — it will monitor occupied channels without a moderator, using "
                f"Groq `{WHISPER_MODEL}` transcription; it leaves a channel when a moderator joins.")
    if mode == "off":
        _save_cfg({"enabled": False})
        await _stop_rotation(msg.guild.id)
        await _leave_guild(msg.guild.id)
        return "Voice moderation **OFF**."
    if mode == "add":
        w = target.strip().lower()
        if not w:
            return "Usage: `listen voicemod add <word>`"
        words = _load_words()
        if w not in words:
            words.append(w)
            _save_words(words)
        return f"Added `{w}` to voice moderation blocked words ({len(words)} total)."
    if mode == "remove":
        w = target.strip().lower()
        words = _load_words()
        if w not in words:
            return f"`{w}` is not in the voice moderation list."
        words.remove(w)
        _save_words(words)
        return f"Removed `{w}` from voice moderation blocked words ({len(words)} total)."
    if mode == "unmute":
        fm, _, _ = G["make_helpers"](msg.guild)
        m = fm(target)
        if not m:
            return f"Could not find `{target}`."
        await m.edit(mute=False, reason=f"voicemod unmute by {msg.author}")
        return f"Unmuted {m.mention} in voice."
    # status
    cfg = _load_cfg()
    words = _load_words()
    active = msg.guild.id in _active_sinks
    ch_text = ""
    if active and _active_sinks[msg.guild.id][0].channel:
        ch_text = f" in {_active_sinks[msg.guild.id][0].channel.mention}"
    listen_text = (
        f"transcribing with Groq{ch_text}; rotates every {VOICE_ROTATION_SECONDS}s"
        if active else "idle, auto-joins occupied channels"
    )
    missing = []
    if not HAS_VOICE_RECV:
        missing.append("`PyNaCl` / `discord-ext-voice-recv`")
    if not _find_groq_key():
        missing.append("Groq API key")
    deps = "ready" if not missing else "missing " + " and ".join(missing)
    return (
        f"**Voice moderation:** {'ON' if cfg.get('enabled') else 'OFF'} "
        f"({listen_text})\n"
        f"**Status:** {deps}\n"
        f"**Transcription:** Groq `{WHISPER_MODEL}`; Pomma doesn't save audio, but chunks are sent to Groq\n"
        f"**Blocked words:** {len(words)} (`state/voice_mod_words.json`)"
    )


def _route(orig: str, t: str):
    if re.fullmatch(r"(?:voice ?mod|voice moderation)(?: status)?", t):
        return "voicemod", {"mode": "status"}
    mm = re.fullmatch(r"(?:voice ?mod|voice moderation) (on|off|enable|disable)", t)
    if mm:
        return "voicemod", {"mode": "on" if mm.group(1) in ("on", "enable") else "off"}
    mm = re.fullmatch(r"(?:voice ?mod|voice moderation) (add|remove|delete) (.+)", t)
    if mm:
        return "voicemod", {"mode": "add" if mm.group(1) == "add" else "remove", "target": mm.group(2).strip()}
    mm = re.fullmatch(r"(?:voice ?mod|voice moderation) unmute (.+)", t)
    if mm:
        return "voicemod", {"mode": "unmute", "target": mm.group(1).strip()}
    return None


async def _on_ready():
    if not _load_cfg().get("enabled", True) or not HAS_VOICE_RECV or not _find_groq_key():
        return
    for guild in G["client"].guilds:
        channels = _occupied_voice_channels(guild)
        if channels:
            await _join_and_listen(channels[0])


def init(bot_globals: dict):
    global G
    G = bot_globals
    client = G["client"]
    client.extra.setdefault("on_voice_state_update", []).append(_on_voice_state_update)
    client.extra.setdefault("on_ready", []).append(_on_ready)
    G["ACTIONS"]["voicemod"] = act_voicemod
    G["EXTRA_ROUTES"].append(_route)
    _load_words()
    if HAS_VOICE_RECV and _find_groq_key():
        print("voicemod loaded (auto-join voice moderation ready)")
    else:
        print("voicemod loaded (install `pip install discord-ext-voice-recv` + libopus and configure Groq to activate)")
