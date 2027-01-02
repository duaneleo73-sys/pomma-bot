# Pomma

Owner-only Discord agent with ONE command: `listen`. No Claude/OpenAI key needed.

## Setup
1. Create a bot at https://discord.com/developers, copy the token.
2. Bot page: enable ALL Privileged Gateway Intents (Presence, Server Members, Message Content).
3. Invite it with the Administrator permission (needed for it to "do everything").
4. `pip install -r requirements.txt`
5. Copy `.env.example` to `.env`; fill in DISCORD_TOKEN and an LLM block.
6. `python bot.py`

Put the bot's role at the top of the role list.

## Usage
listen lock the entire server              <- instant shortcut
listen unlock everything
listen list the locked channels             <- checks @everyone's effective posting permissions
listen show the last edited/deleted messages
listen kill thread creation for every role
listen membercount
listen create a channel called memes under Fun and make it nsfw   <- LLM writes code
listen ban everyone who joined in the last hour
listen give the Mods role to everyone with the Helper role

## How "everything" works
Shortcuts handle the common stuff instantly. Everything else goes to your LLM,
which writes discord.py code; the bot shows it, you reply "yes", it runs.
If the code errors, the error is fed back to the LLM and it retries.

## Which LLM?
Small local models (3B) write bad code. Use qwen2.5-coder:7b or bigger with
Ollama, or a free hosted tier (Groq, Gemini). Model names/limits on free tiers
change, so check each provider's docs.

## Safety
Generated code runs with the bot's full permissions. Only the user IDs listed in OWNER_IDS (hardcoded in bot.py) can use it.
Keep CONFIRM_CODE=1 unless you trust your model. A wrong guess can delete channels or ban people.

## Questions, memory and saved systems
- Plain questions ("listen explain what you just did") get a plain-text answer.
- The bot remembers the recent conversation in each channel.
- Ongoing things (antinuke, automod, welcome messages) are saved to `plugins/` and reload on restart.
  `listen systems` lists them. Core protection is restored at startup; older generated systems are kept inactive in `plugins/archive/`.
- On startup, the core protections automatically arm: antinuke, antibot, antiraid, and automod.
  Spam messages are deleted and the sender is timed out for 10, 30, then 60 minutes; spam never triggers a kick or ban.
- Automod also blocks scam links, unauthorized invites, configured blocked words, excessive caps, and pings to a member named Pomma. It detects cross-channel near-duplicate spam despite punctuation, accents, or invisible Unicode. When a chat-capable LLM is configured, it checks suspicious messages and URLs for spam or clear phishing/malware indicators, using the next configured provider if one is unavailable; links inside embeds are included. AI uncertainty does not override local rules, and ordinary links still need to be on the server's `/safedomain` allowlist.
- Recognized Tenor/Giphy and `.gif` URLs are ignored by link blocking; the separate GIF-block toggle still removes them when enabled.
- `/setup` opens per-server scope toggles for link/GIF blocking, spam, raid, bad-word, Pomma ping, antinuke, stay-gone protection, staff-impersonation alerts, and timeout appeals. `/badword` manages that server's blocked-word list.
- Automatic moderation actions are also saved as inactive `automod` cases, so `/warnings @member` and `/case <id>` can show their reasons, action results, and strike number alongside manual moderation history.
- Raid shields restore the channel permissions they changed after five minutes with no new joins. New joins during the shield restart that timer; existing channel permission values are snapshotted so prior locks remain in place.
- `/safedomain` manages server-specific link exceptions. An allowed domain also covers its subdomains, while known scam patterns and Discord invites stay blocked.
- Timed-out members can use `/appeal` once per pending case. Automod DMs timeout users with instructions to run the command in Pomma's DM and include the server ID. Appeals go to the configured moderation log or directly to the server owner; moderators can approve to remove the timeout or deny it. `/setup` can turn appeals off.
- Staff-name lookalikes trigger a security alert for review. This check does not automatically punish a member.
- `/sethome` makes the current chat the fallback destination for security notices. `/sessions` shows recent commands for the current server.
- CONFIRM_CODE=risky (default) only asks "yes" before code that changes things.
  Use `always` to be asked every time, `never` to skip it.

## Memory of commands
Every command (shortcuts, code, answers, cancels, failures) is saved to `memory.jsonl` and survives restarts.
- `listen history` (or `listen what have you done`) shows the last 10 commands.
- `listen clear history`, `/reset`, and `/erase` wipe the saved command log and conversation memory for all servers.
- The AI also sees the recent ones, so "undo that" or "what did you just do" works.

## Honeypot
`listen make a honeypot` creates a channel at the top of the server. Anyone who posts there is banned
(`...honeypot that kicks` / `...that times out` for the softer versions). You, the server owner and admins
are exempt. Remove it with `listen remove honeypot`. The bot needs Ban Members and a role above the people it punishes.

## What it asks about
CONFIRM_CODE=risky (default): safe things (new channels/roles, messages, renames, locks) just run.
Risky things get a plain-English explanation (no code) and wait for "yes": deleting, banning, kicking, timeouts,
permission/role changes, hitting many members/channels at once, honeypots and other always-on systems, big purges.
Reply "code" to the question to see the code first. "always" asks before any change; "never" never asks.

## Speed and smarts
- Bulk jobs (lock server, thread toggle, mass role/ban work) run in parallel and skip things already done.
- The model is warmed up at startup. Questions use a short fast path; actions use the stronger prompt.
- Generated code is checked before it runs (syntax, made-up names) and the model must fix it first.
- Built-in security suite:
  - `listen make an antinuke`: Wick-style antinuke with **quarantine** mode by default (strips all manageable roles, saves them to `state/quarantine.json`, assigns `Quarantined`, disconnects from voice, and protects the `Quarantined` role itself). Watches channel/role create & delete, dangerous role permission grants, bans, kicks, webhooks, prunes, emoji deletes, and rogue bots.
  - `listen antinuke mode quarantine` / `listen antinuke mode ban`: switch between quarantine and instant ban.
  - `listen setup quarantine` / `listen quarantine @user [reason]` / `listen unquarantine @user` / `listen quarantined`: manage quarantine manually and restore saved roles.
  - `listen make an antibot`: immediately bans any non-whitelisted bot added by a non-trusted user, and bans the adder (configurable in `security.json`).
  - `listen make an antiraid`: auto-locks channels and bans/kicks raiders during join bursts, stops single-message and cumulative mention floods, message floods (deleting the user's recent burst across channels), and webhook spam.
  - `listen arm security` / `listen remove security` / `listen security status`: enable, disable, or inspect all three together.
  - `listen whitelist @user` / `listen unwhitelist @user` / `listen whitelist`: exempt trusted staff or bots.
  - `listen set log channel #channel`: send security alert embeds there (defaults to DMing the server owner).
  - `listen ban all bots`: ban every bot except Pomma and whitelisted bots (asks confirmation first).
  - Slash version: `/security`.
  - Remove individually with `listen remove antinuke`, `listen remove antibot`, or `listen remove antiraid`.
- Optional `LLM_CODE_MODEL` in .env uses a stronger model just for writing code.

## Several AI providers
`.env` can hold `LLM_*` through `LLM6_*`. The bot tries eligible providers in order and skips any that are busy, overloaded
or rate-limited (for a while), so one provider having a bad moment doesn't stall the bot. `LLM_RACE=1` asks all of
them at once and uses the first answer. Risky-action explanations now come from the same reply that writes the
code, so they cost no extra wait.

## Choosing smarter models
The example config uses Gemini Helium and Hydrogen for chat, with Groq chat backups. It uses OpenRouter's
`z-ai/glm-5.3:free` as the first code provider and Groq GPT-OSS 120B as a code fallback.
`LLMn_ROLE=chat|code|both` keeps code-only models out of chat and
automod link checks. Free endpoints can be rate-limited or unavailable; Pomma tries the next eligible provider.
OpenRouter receives the prompts sent to its model, so only configure it if you are comfortable sending those
requests to that service. Image attachments sent with `/ask` or while listening are also passed to the configured
vision-capable model. Gemini models are detected automatically; for another model that accepts OpenAI-compatible
`image_url` input, set its provider's `LLMx_VISION=1`. Image requests skip models not marked as vision-capable.
Put provider keys in the host's private `.env` or environment settings, never in chat
or a committed file. If a model name stops working, check the provider's current catalog.

## Slash commands
Type `/` in your server. /ask, /approve, /deny, /approvals, /model, /reset, /erase, /retry, /history, /systems,
/remove_system, /context, /compress, /debug, /health, /lockdown, /agents, /bg, /btw, /restart, /commands.
Use `/ask`'s optional `image` field to ask about a picture, or attach an image to a message while `/listen` is active.
Pomma supports PNG, JPEG, WebP, and GIF images up to 8 MB, with at most four images per request. Image understanding
requires an image-capable configured model.
`/health` is an owner-only, read-only audit of this server's protection toggles, core guard listeners, required bot
permissions, AI provider eligibility/backoff, runtime status, and local state-directory access. It does not change
server settings; role hierarchy and per-channel overrides still need to be checked separately.
`/say text` posts a message in the current channel; `/dm member text` sends a DM to one selected member.
Both are owner-only, allow one message of up to 2,000 characters, and suppress mention notifications.
For a temporary, restart-safe emergency lock, the owner-only `/lockdown` command supports `action:start minutes:30`,
`action:status`, and `action:end`. It locks `@everyone` from posting or opening threads in text/forum channels,
saves each channel's previous permission values, locks new channels created during the incident, and restores the
saved values automatically after 1–1,440 minutes. Staff role overrides remain effective. It won't start while an
automatic raid shield is already active.
Most slash commands only work for the users in OWNER_IDS. `/appeal` is available to members with an active timeout so they can request a review. When you invite the bot, tick BOTH the `bot` and
`applications.commands` scopes (OAuth2 > URL Generator), or the slash commands won't show up.
/approvals and /model changes are saved in settings.json and survive restarts.

## /model
`/model` lists the AI models in order. `/model use:LLM2` puts that provider first (pick from the dropdown).
`/model use:LLM model:gemini-4-hydrogen` sets a different model id on a provider and tests it straight away:
a bad name is rolled back, a busy one is kept. `code_model:` sets the model used for writing code.
`/model reset:True` goes back to what .env says. Changes are saved in settings.json.

## Skills (saved playbooks)
- `listen save that as raid mode` saves your last request. `listen save the last 3 as raid mode` saves three.
- `listen make a skill called raid mode that locks the server and sets slowmode to 30` saves a description.
- `listen run raid mode` (or just `listen raid mode`) runs it. Risky steps still ask first.
- `listen skills` lists them, `listen forget skill raid mode` deletes one.
- Slash versions: /skills, /skill, /skill_save, /skill_add, /skill_remove. Saved in skills.json.

## More systems
- Automod deletes scam/phishing links, unauthorized invites, excessive caps, configured blocked words (`state/automod_words.json`), spam bursts, and pings to Pomma. Spam gets 10/30/60 minute timeouts by strike; other rule violations are deleted and reach a timeout on strike 3.
- `listen modlog`: logs deleted/edited messages, joins/leaves, bans, and unbans to your security log channel.
- `listen show the last edited/deleted messages`: shows recent edits and deletions from this server. Pomma keeps up to 25 changes per server locally; uncached deletions show that their text is unavailable.
- `listen welcome #channel`: welcomes new human members in that channel.
- `listen autorole @role`: gives a role to new human members automatically.
- `listen backup server` / `listen backup`: saves a snapshot of roles, categories, and channels to `backups/<guild_id>.json`.

## MCP (Model Context Protocol)
MCP servers give the bot extra tools (web pages, files, memory, git...). Connected tool names, descriptions, and required arguments are shown to the AI. The bot recalls relevant `llm` skills as guidance for matching requests, but it only runs a saved playbook when you ask.
can be called from generated code with `await mcp_call(server, tool, args)`. That counts as risky, so it asks first.

From Discord (or `/mcp`):
- `listen mcp add fetch uvx mcp-server-fetch`        reads web pages (needs `uv` on the bot's computer)
- `listen mcp add memory npx -y @modelcontextprotocol/server-memory`   (needs Node.js)
- `listen mcp add files npx -y @modelcontextprotocol/server-filesystem /path/to/a/folder`
- `listen mcp add git uvx mcp-server-git --repository /path/to/repo`
- `listen mcp add docs https://mcp.context7.com/mcp`   a remote server, no install
- `listen mcp` lists them, `listen mcp tools` lists tools, `listen mcp reload` reconnects everything
- `listen mcp call fetch.fetch {"url": "https://example.com"}` runs one tool directly
- `listen mcp remove fetch`

Adding a local server runs its command on the bot's computer, so the bot asks first (unless approvals are off).
Keep secrets (API keys) out of chat: put `env` / `headers` in `mcp.json` by hand instead of `--env` / `--header`.
`mcp.json` holds the saved list (stdio or HTTP JSON-RPC 2.0, no extra dependencies):
```json
{ "mcpServers": { "fetch": { "command": "uvx", "args": ["mcp-server-fetch"] } } }
```

## Plugin state
Always-on plugins can persist JSON data across restarts using `load_state(name)` and `save_state(name, data)` (stored in `state/`).

## Built-in Extension Modules
- **Moderation Cases & Warnings (`modcases.py`)**: `listen warn @user <reason>` (auto-timeouts at 3 and 5 active warnings), `listen warnings @user`, `listen clearwarnings @user`, `listen case <id>`, `listen reason <id> <new>`, `listen modstats [@user]`, plus `/warn`, `/warnings`, `/clearwarnings`, `/case`.
- **Support Tickets (`tickets.py`)**: `listen setup tickets [#channel]` posts a persistent **Open Ticket** button panel (creates private `#ticket-0001` channels with **Claim** / **Close** buttons and saves transcripts to `state/transcripts/`). Also `listen close ticket` and `listen ticket stats`.
- **Auto-Backup & Restore (`backup_restore.py`)**: automatic 6-hour snapshots (roles, categories, channels, and role overwrites; keeps last 5 per server), plus `listen backup now`, `listen backup list`, and `listen restore missing` (recreates only missing items, never deletes existing ones).
- **Giveaways (`giveaways.py`)**: `listen giveaway <duration> <prize>` / `/giveaway` (persistent **Join Giveaway** button + automatic winner draw surviving restarts) and `listen reroll <message_id>`.
- **Staff & Info (`extras.py`)**: `listen promote @member` / `/promote`, `listen serverinfo` / `/serverinfo`, `listen whois @member` / `/whois`.
- **Voice Moderation (`voicemod.py`)**: `/voicemod on`, `/voicemod off`, and `/voicemod status` control voice watch. It auto-joins occupied channels without a moderator, posts a voice-chat notice before listening, and pauses when a moderator joins. Speech is transcribed with Groq Whisper (`whisper-large-v3-turbo`). Audio chunks are sent to Groq and aren't saved by Pomma; only flagged transcripts go to the moderation log, and severe matches can server-mute the speaker. Install optional dependencies on the bot host with `pip install discord-ext-voice-recv` (it installs PyNaCl transitively) plus libopus (`brew install opus` on macOS), and configure `GROQ_API_KEY` or a Groq provider.

## Tests
Run the zero-network unit test suite with:
```bash
python3 tests/test_pomma.py
```
