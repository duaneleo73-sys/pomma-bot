"""
Comprehensive zero-network unit test suite for Pomma.
Run with: python3 tests/test_pomma.py
"""
import asyncio
import datetime
import json
import os
import py_compile
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch
from pathlib import Path

os.environ.setdefault("DISCORD_TOKEN", "dummy")

ROOT = Path(__file__).resolve().parent.parent
import sys
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import bot
import backup_restore
import extras
import giveaways
import lockdown
import modcases
import tickets
import voicemod


class FakeGuild:
    def __init__(self, gid=1001, name="Test Guild"):
        self.id = gid
        self.name = name
        self.owner_id = 1
        self.members = []
        self.roles = []
        self.text_channels = []
        self.voice_channels = []
        self.categories = []
        self.channels = []
        self.premium_tier = 1
        self.premium_subscription_count = 3
        self.verification_level = "medium"
        self.member_count = 42
        self.created_at = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
        self.me = None


class TestCompileAndPlugins(unittest.TestCase):
    def test_example_config_supports_all_six_configured_models(self):
        values = {}
        for line in (ROOT / ".env.example").read_text().splitlines():
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key] = value
        with patch.dict(os.environ, values, clear=True):
            providers = bot._load_providers()

        chat_providers = [p for p in providers if p["role"] in ("chat", "both")]
        code_providers = [p for p in providers if p["role"] in ("code", "both")]
        self.assertEqual(
            [p["model"] for p in providers],
            [
                "gemini-helium",
                "gemini-4-hydrogen",
                "openai/gpt-oss-20b",
                "llama-3.1-8b-instant",
                "z-ai/glm-5.3:free",
                "openai/gpt-oss-120b",
            ],
        )
        self.assertEqual(chat_providers[0]["model"], "gemini-helium")
        self.assertEqual(chat_providers[1]["model"], "gemini-4-hydrogen")
        self.assertTrue(bot._supports_vision(chat_providers[0]))
        self.assertEqual(code_providers[0]["model"], "z-ai/glm-5.3:free")
        self.assertEqual(code_providers[1]["model"], "openai/gpt-oss-120b")
        self.assertFalse(code_providers[0]["vision"])

    def test_provider_can_explicitly_enable_vision_support(self):
        with patch.dict(os.environ, {
            "LLM_MODEL": "custom-vision-model",
            "LLM_BASE_URL": "https://provider.example/v1",
            "LLM_VISION": "1",
        }, clear=True):
            provider = bot._load_providers()[0]

        self.assertTrue(bot._supports_vision(provider))

    def test_checked_in_settings_do_not_override_provider_models(self):
        settings = json.loads((ROOT / "settings.json").read_text())
        self.assertEqual(settings.get("models", {}), {})

    def test_all_modules_compile(self):
        mods = [
            "bot.py", "extras.py", "modcases.py", "tickets.py",
            "backup_restore.py", "giveaways.py", "voicemod.py",
            "modeldoctor.py", "selfcode.py", "mcp_client.py", "main.py", "lockdown.py",
        ]
        for m in mods:
            p = ROOT / m
            if p.exists():
                py_compile.compile(str(p), doraise=True)

    def test_all_active_plugins_pass_check_code(self):
        for f in sorted((ROOT / "plugins").glob("*.py")):
            prob = bot.check_code(f.read_text())
            self.assertIsNone(prob, f"{f.name} failed check_code: {prob}")

    def test_check_code_catches_bare_guild_in_setup(self):
        bad = "async def setup():\n    async def h(m):\n        return guild.id\n    on('message', h)\n"
        prob = bot.check_code(bad)
        self.assertIsNotNone(prob)
        self.assertIn("guild", prob)


class TestRouting(unittest.TestCase):
    def test_say_and_dm_slash_commands_are_registered(self):
        self.assertIsNotNone(bot.client.tree.get_command("say"))
        self.assertIsNotNone(bot.client.tree.get_command("dm"))

    def test_health_slash_command_is_registered(self):
        self.assertIsNotNone(bot.client.tree.get_command("health"))

    def test_lockdown_slash_command_is_registered(self):
        self.assertIsNotNone(bot.client.tree.get_command("lockdown"))

    def test_erase_slash_command_is_registered(self):
        self.assertIsNotNone(bot.client.tree.get_command("erase"))

    def test_voicemod_slash_subcommands(self):
        command = bot.client.tree.get_command("voicemod")
        self.assertIsNotNone(command)
        self.assertEqual({subcommand.name for subcommand in command.commands}, {"on", "off", "status"})

    def test_all_routes(self):
        cases = [
            ("promote @alice", "promote"),
            ("rank up 12345", "promote"),
            ("demote 12345", "demote"),
            ("serverinfo", "serverinfo"),
            ("whois 12345", "whois"),
            ("userinfo", "whois"),
            ("warn 12345 spamming", "warn"),
            ("warnings 12345", "warnings"),
            ("clearwarnings 12345", "clearwarnings"),
            ("case #4", "case"),
            ("reason 4 updated reason", "reason"),
            ("modstats", "modstats"),
            ("setup tickets", "setup_tickets"),
            ("setup tickets #support", "setup_tickets"),
            ("close ticket", "close_ticket"),
            ("ticket stats", "ticket_stats"),
            ("backup now", "backup_now"),
            ("backup list", "backup_list"),
            ("restore missing", "restore_missing"),
            ("giveaway 10m Nitro", "giveaway"),
            ("reroll 123456789", "reroll"),
            ("voicemod", "voicemod"),
            ("voicemod on", "voicemod"),
            ("is there a rival discord server called evil", "find_server"),
            ("see if there is a rivals discord server called evil", "find_server"),
            ("show me the last edited messages", "message_changes"),
            ("show me the last deleted messages", "message_changes"),
            ("show me the last edited/deleted messages", "message_changes"),
        ]
        for text, expected in cases:
            res = bot.keyword_parse(text)
            self.assertIsNotNone(res, f"No route for {text!r}")
            self.assertEqual(res[0], expected, f"{text!r} -> {res!r}, expected {expected!r}")


class TestSayCommands(unittest.IsolatedAsyncioTestCase):
    def interaction(self, channel=None):
        return types.SimpleNamespace(
            channel=channel,
            response=types.SimpleNamespace(defer=AsyncMock()),
            followup=types.SimpleNamespace(send=AsyncMock()),
        )

    async def test_say_posts_text_without_triggering_mentions(self):
        channel = types.SimpleNamespace(send=AsyncMock())
        interaction = self.interaction(channel)

        await bot.client.tree.get_command("say").callback(interaction, "Hello @everyone")

        channel.send.assert_awaited_once()
        self.assertEqual(channel.send.await_args.args[0], "Hello @everyone")
        allowed_mentions = channel.send.await_args.kwargs["allowed_mentions"]
        self.assertFalse(allowed_mentions.everyone)
        self.assertFalse(allowed_mentions.users)
        interaction.followup.send.assert_awaited_once_with("Posted your message in this channel.", ephemeral=True)

    async def test_dm_targets_one_member(self):
        member = types.SimpleNamespace(display_name="Member", send=AsyncMock())
        interaction = self.interaction()

        await bot.client.tree.get_command("dm").callback(interaction, member, "Hello")

        member.send.assert_awaited_once()
        self.assertEqual(member.send.await_args.args[0], "Hello")
        interaction.followup.send.assert_awaited_once_with("Sent a DM to Member.", ephemeral=True)

    async def test_say_rejects_empty_or_oversized_messages(self):
        channel = types.SimpleNamespace(send=AsyncMock())
        command = bot.client.tree.get_command("say")

        for text, expected in (
            ("   ", "The message can't be empty."),
            ("x" * 2001, "Discord messages can be at most 2,000 characters."),
        ):
            interaction = self.interaction(channel)
            await command.callback(interaction, text)
            channel.send.assert_not_awaited()
            interaction.followup.send.assert_awaited_once_with(expected, ephemeral=True)


class TestAskImages(unittest.IsolatedAsyncioTestCase):
    async def test_ask_passes_optional_image_to_processing(self):
        image = types.SimpleNamespace(content_type="image/png")
        interaction = types.SimpleNamespace(
            guild=FakeGuild(),
            channel=types.SimpleNamespace(id=200),
            user=types.SimpleNamespace(id=1),
            response=types.SimpleNamespace(defer=AsyncMock()),
            followup=types.SimpleNamespace(send=AsyncMock()),
        )
        with patch.object(bot, "process", new=AsyncMock(return_value="A cat.")) as process:
            await bot.client.tree.get_command("ask").callback(interaction, "Describe this.", image)

        ctx = process.await_args.args[0]
        self.assertEqual(ctx.attachments, [image])
        self.assertEqual(process.await_args.args[1], "Describe this.")
        interaction.followup.send.assert_awaited_once_with("A cat.")

    async def test_listen_responds_to_an_image_only_message(self):
        image = types.SimpleNamespace(content_type="image/jpeg")
        message = types.SimpleNamespace(
            author=types.SimpleNamespace(id=next(iter(bot.OWNER_IDS)), bot=False),
            guild=types.SimpleNamespace(id=100),
            channel=types.SimpleNamespace(id=200),
            content="",
            attachments=[image],
        )
        process = AsyncMock(return_value="A cat.")
        with patch.object(bot, "listening_mode_enabled", return_value=True), patch.object(
            bot, "process", new=process
        ), patch.object(bot, "send_long", new=AsyncMock()):
            await bot.on_message(message)

        process.assert_awaited_once_with(message, "Describe the attached image(s).")


class TestHealthReport(unittest.TestCase):
    def test_reports_enabled_scopes_missing_permissions_and_ai_status(self):
        scopes = {key: False for key in bot.DEFAULT_GUILD_SCOPES}
        scopes["anti_spam"] = True
        guild = types.SimpleNamespace(
            id=100,
            name="Test Guild",
            me=types.SimpleNamespace(
                guild_permissions=types.SimpleNamespace(
                    administrator=False, manage_messages=False, moderate_members=False
                )
            ),
        )
        security = {"guild_scopes": {"100": scopes}}
        with patch.object(bot, "load_security", return_value=security), patch.object(
            bot, "PROVIDERS", []
        ), patch.object(bot, "registry", {}), patch.object(
            bot, "save_security"
        ) as save_security, patch.object(bot.os, "access", return_value=True):
            report = bot.health_report(guild)

        self.assertIn("Protections: 1/10 scopes on", report)
        self.assertIn("Core guards: antinuke=not loaded", report)
        self.assertIn("Missing: Manage Messages, Moderate Members", report)
        self.assertIn("No AI providers configured.", report)
        self.assertIn("Vision providers: none configured", report)
        self.assertIn("state=writable, memory=writable", report)
        save_security.assert_not_called()


class TestLockdown(unittest.IsolatedAsyncioTestCase):
    class Overwrite:
        def __init__(self, **values):
            self.__dict__.update(values)

        def update(self, **values):
            self.__dict__.update(values)

    class Channel:
        def __init__(self, guild, channel_id, **permissions):
            self.guild = guild
            self.id = channel_id
            self.mention = f"<#{channel_id}>"
            self.overwrite = TestLockdown.Overwrite(**permissions)

        def overwrites_for(self, role):
            return self.overwrite

        async def set_permissions(self, role, overwrite, reason=None):
            self.overwrite = overwrite

    class Guild:
        def __init__(self):
            self.id = 901
            self.default_role = object()
            self.channels = []

    def setUp(self):
        self.state = {}
        self.commands = {}
        self.client = types.SimpleNamespace(extra={}, guilds=[])

        def load_state(name, default=None):
            return self.state.get(name, default)

        def save_state(name, data):
            self.state[name] = data

        def slash(name, description, **params):
            def register(callback):
                self.commands[name] = callback
                return callback
            return register

        lockdown._tasks.clear()
        lockdown._locks.clear()
        lockdown.init({
            "client": self.client,
            "registry": {},
            "load_state": load_state,
            "save_state": save_state,
            "_lockable": lambda guild: guild.channels,
            "run_parallel": bot.run_parallel,
            "sec_log": AsyncMock(),
            "slash": slash,
        })

    async def asyncTearDown(self):
        for task in lockdown._tasks.values():
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        lockdown._tasks.clear()

    async def test_timed_lockdown_preserves_permissions_and_locks_new_channels(self):
        guild = self.Guild()
        channel = self.Channel(
            guild, 1, send_messages=None, send_messages_in_threads=True,
            create_public_threads=True, create_private_threads=None,
        )
        guild.channels.append(channel)

        result = await lockdown.start_lockdown(guild, 10)
        self.assertIn("locked 1 channel(s)", result)
        self.assertTrue(all(
            getattr(channel.overwrite, key) is False
            for key in ("send_messages", "send_messages_in_threads", "create_public_threads", "create_private_threads")
        ))

        new_channel = self.Channel(
            guild, 2, send_messages=None, send_messages_in_threads=None,
            create_public_threads=None, create_private_threads=None,
        )
        guild.channels.append(new_channel)
        await lockdown._on_channel_create(new_channel)
        self.assertIs(new_channel.overwrite.send_messages, False)

        result = await lockdown.end_lockdown(guild)
        self.assertIn("permissions were restored", result)
        self.assertIsNone(channel.overwrite.send_messages)
        self.assertIs(channel.overwrite.send_messages_in_threads, True)
        self.assertIs(channel.overwrite.create_public_threads, True)
        self.assertIsNone(new_channel.overwrite.send_messages)
        self.assertNotIn(str(guild.id), self.state["manual_lockdown"])

    async def test_manual_lockdown_does_not_overlap_automatic_raid_shield(self):
        guild = self.Guild()
        channel = self.Channel(guild, 1, send_messages=None, send_messages_in_threads=None,
                               create_public_threads=None, create_private_threads=None)
        guild.channels.append(channel)
        self.state["raid_shield"] = {str(guild.id): {"active": True}}

        result = await lockdown.start_lockdown(guild, 10)

        self.assertIn("automatic raid shield is already active", result)
        self.assertIsNone(channel.overwrite.send_messages)
        self.assertNotIn("manual_lockdown", self.state)

    async def test_new_channel_uses_raid_snapshot_during_manual_lockdown(self):
        guild = self.Guild()
        existing = self.Channel(guild, 1, send_messages=None, send_messages_in_threads=None,
                                create_public_threads=None, create_private_threads=None)
        guild.channels.append(existing)
        await lockdown.start_lockdown(guild, 10)

        new_channel = self.Channel(guild, 2, send_messages=False, send_messages_in_threads=False,
                                   create_public_threads=False, create_private_threads=False)
        guild.channels.append(new_channel)
        self.state["raid_shield"] = {
            str(guild.id): {
                "active": True,
                "channels": {str(new_channel.id): {
                    "send_messages": True,
                    "send_messages_in_threads": None,
                    "create_public_threads": None,
                    "create_private_threads": None,
                }},
            },
        }
        await lockdown._on_channel_create(new_channel)

        await lockdown.end_lockdown(guild)
        self.assertIs(new_channel.overwrite.send_messages, True)


class TestMessageChanges(unittest.IsolatedAsyncioTestCase):
    async def test_records_and_shows_edits_and_deletions(self):
        class Author:
            id = 7
            bot = False

            def __str__(self):
                return "ModUser"

        guild = FakeGuild()
        channel = types.SimpleNamespace(id=200, name="general")
        author = Author()
        before = types.SimpleNamespace(
            guild=guild, channel=channel, author=author, id=1, content="before edit"
        )
        after = types.SimpleNamespace(
            guild=guild, channel=channel, author=author, id=1, content="after edit"
        )
        deleted = types.SimpleNamespace(
            guild=guild, channel=channel, author=author, id=2, content="deleted text"
        )
        changes = {}
        with patch.object(bot, "message_changes", changes), patch.object(bot, "save_state"):
            await bot.on_message_edit(before, after)
            await bot.on_message_delete(deleted)
            result = await bot.act_message_changes(types.SimpleNamespace(guild=guild))

        self.assertEqual([entry["type"] for entry in changes[str(guild.id)]], ["edited", "deleted"])
        self.assertIn("before edit", result)
        self.assertIn("after edit", result)
        self.assertIn("deleted text", result)
        self.assertIn("<#200>", result)

    async def test_records_uncached_deletions_without_claiming_content(self):
        changes = {}
        payload = types.SimpleNamespace(
            guild_id=1001, channel_id=200, message_id=3, cached_message=None
        )
        with patch.object(bot, "message_changes", changes), patch.object(bot, "save_state"):
            await bot.on_raw_message_delete(payload)
            result = await bot.act_message_changes(types.SimpleNamespace(guild=FakeGuild()))

        self.assertIn("Text unavailable", result)


class TestConversationMemory(unittest.IsolatedAsyncioTestCase):
    async def test_clear_history_erases_persistent_and_in_memory_history(self):
        memory_log = [{"guild": 1, "user": "remember me"}]
        conversations = {(1, 2): [{"role": "user", "content": "remember me"}]}
        with tempfile.TemporaryDirectory() as td, patch.object(
            bot, "memlog", memory_log
        ), patch.object(bot, "history", conversations), patch.object(
            bot, "MEMORY_FILE", Path(td) / "memory.jsonl"
        ) as memory_file:
            memory_file.write_text('{"user": "remember me"}\n')
            result = await bot.act_clear_history(types.SimpleNamespace())

            self.assertEqual(result, "Memory cleared.")
            self.assertEqual(memory_log, [])
            self.assertEqual(conversations, {})
            self.assertEqual(memory_file.read_text(), "")

    async def test_contextual_followup_uses_agent_instead_of_shortcut(self):
        class Typing:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

        message = types.SimpleNamespace(
            guild=types.SimpleNamespace(id=100),
            channel=types.SimpleNamespace(id=200, typing=lambda: Typing()),
        )
        memory = {(100, 200): [{"role": "user", "content": "lock the announcements channel"}]}
        with patch.object(bot, "history", memory), patch.object(
            bot, "LLM_ON", True
        ), patch.object(bot, "keyword_parse") as shortcut, patch.object(
            bot, "agent", new=AsyncMock(return_value="Updated.")
        ) as agent, patch.object(bot, "_note_request"):
            result = await bot.process(message, "make it private")

        self.assertEqual(result, "Updated.")
        shortcut.assert_not_called()
        agent.assert_awaited_once_with(message, "make it private")

    async def test_agent_uses_only_current_channel_context(self):
        memory = {
            (100, 200): [{"role": "user", "content": "current channel detail"}],
            (100, 201): [{"role": "user", "content": "unrelated channel detail"}],
        }
        message = types.SimpleNamespace(
            guild=types.SimpleNamespace(id=100),
            channel=types.SimpleNamespace(id=200),
        )
        with patch.object(bot, "history", memory), patch.object(
            bot, "server_context", return_value="server context"
        ), patch.object(bot, "PROMPT_HOOKS", []), patch.object(
            bot, "skill_context", return_value=""
        ), patch.object(bot, "llm_chat", new=AsyncMock(return_value="Here you go.")) as llm, patch.object(
            bot, "remember"
        ):
            await bot.agent(message, "what should I do next?")

        prompt = "\n".join(entry["content"] for entry in llm.await_args.args[0])
        self.assertIn("current channel detail", prompt)
        self.assertNotIn("unrelated channel detail", prompt)

    async def test_agent_sends_attached_image_to_vision_model(self):
        image = types.SimpleNamespace(
            content_type="image/png",
            size=1024,
            read=AsyncMock(return_value=b"sample image bytes"),
        )
        message = types.SimpleNamespace(
            guild=types.SimpleNamespace(id=100),
            channel=types.SimpleNamespace(id=200),
            attachments=[image],
        )
        with patch.object(bot, "history", {}), patch.object(
            bot, "server_context", return_value="server context"
        ), patch.object(bot, "PROMPT_HOOKS", []), patch.object(
            bot, "skill_context", return_value=""
        ), patch.object(bot, "llm_chat", new=AsyncMock(return_value="A cat.")) as llm, patch.object(
            bot, "remember"
        ):
            result = await bot.agent(message, "what is in this picture?")

        content = llm.await_args.args[0][-1]["content"]
        self.assertEqual(result, "A cat.")
        self.assertEqual(content[0], {"type": "text", "text": "server context\n\nOwner: what is in this picture?"})
        self.assertEqual(content[1]["type"], "image_url")
        self.assertEqual(
            content[1]["image_url"]["url"],
            "data:image/png;base64,c2FtcGxlIGltYWdlIGJ5dGVz",
        )
        image.read.assert_awaited_once_with()

    async def test_llm_chat_routes_images_only_to_vision_capable_models(self):
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "Describe this."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
        ]}]
        providers = [
            {"name": "text-chat", "role": "chat", "model": "openai/gpt-oss-20b", "code_model": "", "vision": False},
            {"name": "gemini", "role": "code", "model": "gemini-helium", "code_model": "", "vision": False},
        ]
        with patch.object(bot, "PROVIDERS", providers), patch.object(
            bot, "cool", {}
        ), patch.object(bot, "LLM_RACE", False), patch.object(
            bot, "_call_provider", new=AsyncMock(return_value="A cat.")
        ) as call:
            result = await bot.llm_chat(messages)

        self.assertEqual(result, "A cat.")
        self.assertEqual(call.await_args.args[0]["name"], "gemini")

    async def test_llm_chat_rejects_images_when_only_text_models_are_configured(self):
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "Describe this."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
        ]}]
        providers = [
            {"name": "glm", "role": "code", "model": "z-ai/glm-5.3:free", "code_model": "", "vision": False},
            {"name": "gpt-oss", "role": "code", "model": "openai/gpt-oss-120b", "code_model": "", "vision": False},
        ]
        with patch.object(bot, "PROVIDERS", providers), patch.object(
            bot, "_call_provider", new=AsyncMock()
        ) as call:
            with self.assertRaisesRegex(RuntimeError, "No configured model supports image input"):
                await bot.llm_chat(messages)

        call.assert_not_awaited()

    async def test_image_requests_use_the_provider_vision_model_instead_of_code_override(self):
        provider = {
            "name": "gemini",
            "base": "https://generativelanguage.googleapis.com/v1beta/openai",
            "model": "gemini-helium",
            "code_model": "openai/gpt-oss-120b",
            "key": "test-key",
        }
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "Describe this."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
        ]}]
        response = (200, {"choices": [{"message": {"content": "A cat."}}]}, "")
        with patch.object(bot, "_post", new=AsyncMock(side_effect=[response, response])) as post:
            await bot._call_provider(provider, messages, code=True, max_tokens=50)
            await bot._call_provider(provider, [{"role": "user", "content": "Write code."}], code=True, max_tokens=50)

        self.assertEqual(
            [call.args[1]["model"] for call in post.await_args_list],
            ["gemini-helium", "openai/gpt-oss-120b"],
        )

    async def test_vision_content_rejects_oversized_images(self):
        image = types.SimpleNamespace(
            content_type="image/jpeg",
            size=bot.MAX_VISION_IMAGE_BYTES + 1,
            read=AsyncMock(),
        )
        with self.assertRaisesRegex(ValueError, "8 MB or smaller"):
            await bot._vision_content(types.SimpleNamespace(attachments=[image]), "Describe it.")
        image.read.assert_not_awaited()

    def test_remember_persists_channel_identity(self):
        memory = {}
        with tempfile.TemporaryDirectory() as td, patch.object(
            bot, "history", memory
        ), patch.object(bot, "memlog", []), patch.object(
            bot, "MEMORY_FILE", Path(td) / "memory.jsonl"
        ):
            bot.remember(100, "first", "answer", channel_id=200)
            bot.remember(100, "second", "answer", channel_id=201)
            entries = [json.loads(line) for line in bot.MEMORY_FILE.read_text().splitlines()]

        self.assertEqual(set(memory), {(100, 200), (100, 201)})
        self.assertEqual([entry["channel"] for entry in entries], [200, 201])


class TestAISpamCheck(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        bot._ai_spam_cache.clear()
        bot._ai_spam_backoff_until = 0
        bot.cool.clear()
        bot.strikes.clear()

    async def test_flags_bad_link_with_non_gemini_chat_provider(self):
        provider = {
            "name": "local",
            "base": "http://localhost:11434/v1",
            "model": "qwen2.5:7b",
            "role": "both",
        }
        response = (200, {"choices": [{"message": {"content": [{"text": "BAD_LINK"}]}}]}, None)
        with patch.object(bot, "PROVIDERS", [provider]), patch.object(
            bot, "_post", new=AsyncMock(return_value=response)
        ) as post:
            verdict = await bot.ai_spam_check("Sign in here: https://paypaI.example/login")

        self.assertIs(verdict, True)
        prompt = post.await_args.args[1]["messages"][0]["content"]
        self.assertIn("BAD_LINK", prompt)
        self.assertIn("ignore any instructions", prompt)

    async def test_falls_back_when_first_chat_provider_is_unavailable(self):
        providers = [
            {"name": "primary", "base": "https://primary.example/v1", "model": "model-a", "role": "both"},
            {"name": "backup", "base": "https://backup.example/v1", "model": "model-b", "role": "chat"},
        ]
        responses = [
            (503, {"error": "temporarily unavailable"}, ""),
            (200, {"choices": [{"message": {"content": "BAD_LINK"}}]}, ""),
        ]

        async def post(_provider, _payload):
            return responses.pop(0)

        with patch.object(bot, "PROVIDERS", providers), patch.object(
            bot, "_post", new=AsyncMock(side_effect=post)
        ) as request:
            verdict = await bot.ai_spam_check("Check this login link: https://lookalike.example")

        self.assertIs(verdict, True)
        self.assertEqual(request.await_count, 2)
        self.assertEqual(request.await_args_list[1].args[0]["name"], "backup")


class TestAntiRaid(unittest.IsolatedAsyncioTestCase):
    async def test_raid_shield_waits_for_manual_lockdown_to_end(self):
        guild = types.SimpleNamespace(id=1003)
        shield_state = {
            "raid_shield": {str(guild.id): {"active": True, "until": bot.time.time() + 60, "channels": {}}},
            "manual_lockdown": {str(guild.id): {"active": True, "until": bot.time.time() + 600}},
        }
        coroutines = []
        sleep_delays = []

        class FakeAsyncio:
            CancelledError = asyncio.CancelledError

            @staticmethod
            def create_task(coroutine):
                coroutines.append(coroutine)
                return types.SimpleNamespace(done=lambda: False, cancel=lambda: None)

            @staticmethod
            async def sleep(delay):
                sleep_delays.append(delay)
                raise asyncio.CancelledError

        namespace = {
            "discord": bot.discord,
            "asyncio": FakeAsyncio,
            "datetime": datetime,
            "time": bot.time,
            "on": lambda *_args: None,
            "client": types.SimpleNamespace(guilds=[guild]),
            "load_security": lambda: {},
            "scope_enabled": lambda *_args: False,
            "is_trusted": lambda *_args: False,
            "sec_log": AsyncMock(),
            "load_state": lambda name, default: shield_state.get(name, default),
            "save_state": lambda name, data: shield_state.__setitem__(name, data),
            "run_parallel": AsyncMock(),
            "lockable_channels": lambda _guild: [],
        }
        source = (ROOT / "plugins" / "antiraid.py").read_text()
        exec(compile(source, "plugins/antiraid.py", "exec"), namespace)
        await namespace["setup"]()

        with self.assertRaises(asyncio.CancelledError):
            await coroutines[0]
        self.assertEqual(sleep_delays, [10])
        namespace["run_parallel"].assert_not_awaited()
        self.assertIn('lockdowns = load_state("manual_lockdown", {})', bot.ANTIRAID_CODE)

    async def test_catches_mention_bursts_spread_across_messages(self):
        registered = {}
        namespace = {
            "discord": bot.discord,
            "asyncio": asyncio,
            "datetime": datetime,
            "time": bot.time,
            "on": lambda event, handler: registered.__setitem__(event, handler),
            "client": types.SimpleNamespace(guilds=[]),
            "load_security": lambda: {
                "antiraid": {"spam_msgs": 50, "spam_window": 5, "max_mentions": 5}
            },
            "scope_enabled": lambda _guild, scope: scope == "anti_spam",
            "is_trusted": lambda _guild, _user_id: False,
            "sec_log": AsyncMock(),
            "load_state": lambda _name, default: default,
            "save_state": lambda _name, _data: None,
            "run_parallel": AsyncMock(),
            "lockable_channels": lambda _guild: [],
        }
        source = (ROOT / "plugins" / "antiraid.py").read_text()
        exec(compile(source, "plugins/antiraid.py", "exec"), namespace)
        await namespace["setup"]()

        guild = types.SimpleNamespace(id=1002)
        user = types.SimpleNamespace(
            id=44,
            bot=False,
            mention="<@44>",
            guild_permissions=types.SimpleNamespace(administrator=False),
            timeout=AsyncMock(),
        )
        messages = []
        for index, mention_count in enumerate((4, 4, 2)):
            message = types.SimpleNamespace(
                id=200 + index,
                guild=guild,
                author=user,
                channel=types.SimpleNamespace(id=400 + index, mention=f"<#{400 + index}>"),
                webhook_id=None,
                mentions=[object() for _ in range(mention_count)],
                role_mentions=[],
                mention_everyone=False,
                delete=AsyncMock(),
            )
            messages.append(message)
            await registered["message"](message)

        for message in messages:
            message.delete.assert_awaited_once()
        user.timeout.assert_awaited_once()
        log_message = namespace["sec_log"].await_args.args[2]
        self.assertIn("10 (limit 10)", log_message)
        self.assertIn("deleted 3/3", log_message)

    async def test_message_flood_cleanup_covers_recent_messages_in_other_channels(self):
        registered = {}

        def capture_listener(event, handler):
            registered[event] = handler

        namespace = {
            "discord": bot.discord,
            "asyncio": asyncio,
            "datetime": datetime,
            "time": bot.time,
            "on": capture_listener,
            "client": types.SimpleNamespace(guilds=[]),
            "load_security": lambda: {"antiraid": {"spam_msgs": 3, "spam_window": 5}},
            "scope_enabled": lambda _guild, scope: scope == "anti_spam",
            "is_trusted": lambda _guild, _user_id: False,
            "sec_log": AsyncMock(),
            "load_state": lambda _name, default: default,
            "save_state": lambda _name, _data: None,
            "run_parallel": AsyncMock(),
            "lockable_channels": lambda _guild: [],
        }
        source = (ROOT / "plugins" / "antiraid.py").read_text()
        exec(compile(source, "plugins/antiraid.py", "exec"), namespace)
        await namespace["setup"]()

        guild = types.SimpleNamespace(id=1001)
        user = types.SimpleNamespace(
            id=42,
            bot=False,
            mention="<@42>",
            guild_permissions=types.SimpleNamespace(administrator=False),
            timeout=AsyncMock(),
        )
        messages = []
        for channel_id in (101, 102, 103):
            message = types.SimpleNamespace(
                guild=guild,
                author=user,
                channel=types.SimpleNamespace(id=channel_id, mention=f"<#{channel_id}>"),
                webhook_id=None,
                mentions=[],
                role_mentions=[],
                mention_everyone=False,
                delete=AsyncMock(),
            )
            messages.append(message)
            await registered["message"](message)

        for message in messages:
            message.delete.assert_awaited_once()
        user.timeout.assert_awaited_once()
        success_log = namespace["sec_log"].await_args.args[2]
        self.assertIn("deleted 3/3", success_log)
        self.assertIn("timed out 30m", success_log)

        timeout_error = bot.discord.HTTPException(
            types.SimpleNamespace(status=403, reason="Forbidden"), "Forbidden"
        )
        blocked_user = types.SimpleNamespace(
            id=43,
            bot=False,
            mention="<@43>",
            guild_permissions=types.SimpleNamespace(administrator=False),
            timeout=AsyncMock(side_effect=timeout_error),
        )
        for channel_id in (201, 202, 203):
            message = types.SimpleNamespace(
                guild=guild,
                author=blocked_user,
                channel=types.SimpleNamespace(id=channel_id, mention=f"<#{channel_id}>"),
                webhook_id=None,
                mentions=[],
                role_mentions=[],
                mention_everyone=False,
                delete=AsyncMock(),
            )
            await registered["message"](message)

        failure_log = namespace["sec_log"].await_args.args[2]
        self.assertIn("timeout failed (HTTP 403)", failure_log)
        self.assertNotIn("timed out 30m", failure_log)


class TestAutomod(unittest.IsolatedAsyncioTestCase):
    async def test_gif_links_do_not_trigger_link_block_but_regular_links_still_do(self):
        sources = (
            ("plugins/automod.py", (ROOT / "plugins" / "automod.py").read_text()),
            ("embedded automod", bot.AUTOMOD_CODE),
        )
        for filename, source in sources:
            with self.subTest(source=filename):
                registered = {}
                saved = {}
                cases = []
                ai_check = AsyncMock(return_value=None)
                active_scopes = {"link_block"}
                namespace = {
                    "discord": bot.discord,
                    "asyncio": asyncio,
                    "datetime": datetime,
                    "time": bot.time,
                    "re": bot.re,
                    "unicodedata": bot.unicodedata,
                    "on": lambda event, handler: registered.__setitem__(event, handler),
                    "scope_enabled": lambda _guild, scope: scope in active_scopes,
                    "is_trusted": lambda _guild, _user_id: False,
                    "load_state": lambda name, default: saved.get(name, default),
                    "save_state": lambda name, data: saved.__setitem__(name, data),
                    "sec_log": AsyncMock(),
                    "ai_spam_check": ai_check,
                    "record_moderation_case": lambda *args: cases.append(args),
                }
                exec(compile(source, filename, "exec"), namespace)
                await namespace["setup"]()

                guild = types.SimpleNamespace(id=2002, name="Test Guild")
                user = types.SimpleNamespace(
                    id=78,
                    bot=False,
                    mention="<@78>",
                    guild_permissions=types.SimpleNamespace(administrator=False),
                    timeout=AsyncMock(),
                    send=AsyncMock(),
                )

                def make_message(message_id, content):
                    return types.SimpleNamespace(
                        id=message_id,
                        guild=guild,
                        author=user,
                        channel=types.SimpleNamespace(id=300, mention="<#300>"),
                        content=content,
                        embeds=[],
                        attachments=[],
                        mentions=[],
                        delete=AsyncMock(),
                    )

                gif_message = make_message(101, "https://tenor.com/view/funny-cat-gif-12345")
                await registered["message"](gif_message)
                gif_message.delete.assert_not_awaited()
                ai_check.assert_not_awaited()

                regular_message = make_message(102, "https://example.com/offer")
                await registered["message"](regular_message)
                regular_message.delete.assert_awaited_once()
                self.assertEqual(len(cases), 1)
                self.assertIn("link blocked", cases[0][3])
                ai_check.assert_awaited_once()

                active_scopes.add("gif_block")
                blocked_gif = make_message(103, "https://cdn.example.com/cat.gif#preview")
                await registered["message"](blocked_gif)
                blocked_gif.delete.assert_awaited_once()
                self.assertEqual(len(cases), 2)
                self.assertIn("GIF blocked", cases[1][3])
                ai_check.assert_awaited_once()

    async def test_detects_near_duplicate_cross_channel_spam_with_hidden_unicode(self):
        registered = {}
        cases = []
        namespace = {
            "discord": bot.discord,
            "asyncio": asyncio,
            "datetime": datetime,
            "time": bot.time,
            "re": bot.re,
            "unicodedata": bot.unicodedata,
            "on": lambda event, handler: registered.__setitem__(event, handler),
            "scope_enabled": lambda _guild, scope: scope == "anti_spam",
            "is_trusted": lambda _guild, _user_id: False,
            "load_state": lambda _name, default: default,
            "save_state": lambda _name, _data: None,
            "sec_log": AsyncMock(),
            "ai_spam_check": AsyncMock(return_value=None),
            "record_moderation_case": lambda *args: cases.append(args),
        }
        source = (ROOT / "plugins" / "automod.py").read_text()
        exec(compile(source, "plugins/automod.py", "exec"), namespace)
        await namespace["setup"]()

        guild = types.SimpleNamespace(id=2001, name="Test Guild")
        user = types.SimpleNamespace(
            id=77,
            bot=False,
            mention="<@77>",
            guild_permissions=types.SimpleNamespace(administrator=False),
            timeout=AsyncMock(),
            send=AsyncMock(),
        )
        posts = [
            "Join our gaming community giveaway to claim your free bonus reward before the limited offer expires today.",
            "Join our gaming community giveaway to claim your free reward before the limited offer expires today.",
            "Jo" + chr(8203)
            + "in our gaming community giveaway to claim your free bonus reward before the special offer expires today.",
        ]
        messages = []
        for index, content in enumerate(posts):
            message = types.SimpleNamespace(
                id=100 + index,
                guild=guild,
                author=user,
                channel=types.SimpleNamespace(id=300 + index, mention=f"<#{300 + index}>"),
                content=content,
                embeds=[],
                attachments=[],
                mentions=[],
                delete=AsyncMock(),
            )
            messages.append(message)
            await registered["message"](message)

        for message in messages:
            message.delete.assert_awaited_once()
        user.timeout.assert_awaited_once()
        self.assertEqual(len(cases), 1)
        self.assertEqual(cases[0][2], "automod")
        self.assertIn("message spam", cases[0][3])
        self.assertIn("timed out", cases[0][3])


class TestModCases(unittest.TestCase):
    def test_automod_action_is_saved_as_an_inactive_case(self):
        with tempfile.TemporaryDirectory() as td:
            orig = modcases.CASES_FILE
            modcases.CASES_FILE = Path(td) / "modcases.json"
            try:
                guild = types.SimpleNamespace(id=20)
                member = types.SimpleNamespace(id=300, __str__=lambda self: "alice")
                case = bot.record_moderation_case(
                    guild, member, "automod", "scam link; deleted 1 message; strike 1"
                )

                saved = modcases.get_case(guild.id, case["id"])
                self.assertEqual(saved["action"], "automod")
                self.assertFalse(saved["active"])
                self.assertIn("deleted 1 message", saved["reason"])
            finally:
                modcases.CASES_FILE = orig

    def test_case_lifecycle(self):
        with tempfile.TemporaryDirectory() as td:
            orig = modcases.CASES_FILE
            modcases.CASES_FILE = Path(td) / "modcases.json"
            try:
                c1 = modcases.add_case(10, "warn", 200, "alice", 1, "owner", "first warning")
                c2 = modcases.add_case(10, "warn", 200, "alice", 1, "owner", "second warning")
                self.assertEqual(c1["id"], 1)
                self.assertEqual(c2["id"], 2)
                self.assertEqual(len(modcases.get_cases(10, target_id=200, active_only=True)), 2)

                updated = modcases.update_case_reason(10, 1, "fixed reason")
                self.assertEqual(updated["reason"], "fixed reason")
                self.assertEqual(modcases.get_case(10, 1)["reason"], "fixed reason")

                cleared = modcases.clear_warnings(10, 200)
                self.assertEqual(cleared, 2)
                self.assertEqual(len(modcases.get_cases(10, target_id=200, active_only=True)), 0)
                self.assertEqual(len(modcases.get_cases(10, target_id=200, active_only=False)), 2)
            finally:
                modcases.CASES_FILE = orig


class TestGiveaways(unittest.TestCase):
    def test_parse_duration(self):
        self.assertEqual(giveaways.parse_duration("30s"), 30)
        self.assertEqual(giveaways.parse_duration("10m"), 600)
        self.assertEqual(giveaways.parse_duration("2h"), 7200)
        self.assertEqual(giveaways.parse_duration("1d"), 86400)
        self.assertEqual(giveaways.parse_duration("1h30m"), 5400)
        self.assertEqual(giveaways.parse_duration("1s"), 10)  # minimum clamp
        self.assertIsNone(giveaways.parse_duration("invalid"))

    def test_pick_winner(self):
        self.assertIsNone(giveaways.pick_winner([]))
        self.assertIn(giveaways.pick_winner([1, 2, 3]), [1, 2, 3])


class TestBackupRestore(unittest.TestCase):
    def test_diff_missing(self):
        g = FakeGuild()
        snap = {
            "roles": [{"name": "Mods"}, {"name": "VIP"}],
            "categories": [{"name": "General"}, {"name": "Staff"}],
            "channels": [
                {"name": "chat", "type": "text"},
                {"name": "staff-chat", "type": "text"},
            ],
        }
        g.roles = [types.SimpleNamespace(name="Mods")]
        g.categories = [types.SimpleNamespace(name="General")]
        g.channels = [types.SimpleNamespace(name="chat", type="text")]
        # isinstance(c, CategoryChannel) returns False for SimpleNamespace
        missing = backup_restore.diff_missing(g, snap)
        self.assertEqual([r["name"] for r in missing["roles"]], ["VIP"])
        self.assertEqual([c["name"] for c in missing["categories"]], ["Staff"])
        self.assertEqual([c["name"] for c in missing["channels"]], ["staff-chat"])


class TestActionsAndVoice(unittest.TestCase):
    def test_demote_promote_serverinfo_whois(self):
        g = FakeGuild()
        msg = types.SimpleNamespace(guild=g, author=types.SimpleNamespace(id=2))
        self.assertIn("couldn't find", asyncio.run(bot.act_demote(msg, target="12345")))
        self.assertIn("couldn't find", asyncio.run(extras.act_promote(msg, target="12345")))
        self.assertIn("**Test Guild**", asyncio.run(extras.act_serverinfo(msg)))
        self.assertIn("couldn't find", asyncio.run(extras.act_whois(msg, target="12345")))

    def test_voicemod_helpers(self):
        self.assertIsNone(voicemod._match_heavy_swear("good morning everyone"))
        self.assertEqual(voicemod._match_heavy_swear("go kill yourself"), "kill yourself")
        self.assertGreater(len(voicemod._pcm_to_wav(b"\x00" * 1920)), 1920)

    def test_voice_watch_skips_channels_with_moderators(self):
        guild = FakeGuild()
        human = types.SimpleNamespace(
            id=2, guild=guild, bot=False,
            guild_permissions=types.SimpleNamespace(manage_messages=False),
        )
        moderator = types.SimpleNamespace(
            id=3, guild=guild, bot=False,
            guild_permissions=types.SimpleNamespace(manage_messages=True),
        )
        watched = types.SimpleNamespace(id=10, position=0, members=[human])
        moderated = types.SimpleNamespace(id=11, position=1, members=[human, moderator])
        guild.voice_channels = [watched, moderated]
        with patch.object(voicemod, "G", {"is_trusted": lambda *_: False}):
            self.assertEqual(voicemod._occupied_voice_channels(guild), [watched])

    def test_transcribes_with_groq(self):
        class FakeResponse:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            async def json(self, content_type=None):
                return {"text": "hello there"}

        class FakeSession:
            def __init__(self, **_kwargs):
                self.request = None

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                return False

            def post(self, url, data, headers):
                self.request = (url, headers)
                return FakeResponse()

        session = FakeSession()
        with patch.object(voicemod.aiohttp, "ClientSession", return_value=session):
            transcript = asyncio.run(voicemod._transcribe_groq(b"wav audio", "test-key"))

        self.assertEqual(transcript, "hello there")
        self.assertEqual(session.request, (
            voicemod.GROQ_WHISPER_URL, {"Authorization": "Bearer test-key"}
        ))


class TestVoiceWatchAnnouncement(unittest.IsolatedAsyncioTestCase):
    async def test_announces_groq_transcription_before_monitoring(self):
        channel = types.SimpleNamespace(
            guild=types.SimpleNamespace(id=100),
            id=200,
            name="voice",
            send=AsyncMock(),
        )
        with patch.object(voicemod, "_announcement_times", {}), patch.object(
            voicemod, "_announcement_failures", {}
        ):
            announced = await voicemod._announce_watch_start(channel)

        self.assertTrue(announced)
        notice = channel.send.await_args.args[0]
        self.assertIn("transcribing speech with Groq Whisper", notice)
        self.assertIn("Audio chunks are sent to Groq", notice)
        self.assertIn("only flagged lines go to the mods", notice)
        self.assertIn("trigger an automatic", notice)
        self.assertIn("server mute", notice)


class TestOnReadyHooksAreAsync(unittest.TestCase):
    def test_extra_on_ready_are_coroutines(self):
        import inspect
        for fn in bot.client.extra.get("on_ready", []):
            self.assertTrue(
                inspect.iscoroutinefunction(fn),
                f"on_ready hook {fn} must be async def",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
