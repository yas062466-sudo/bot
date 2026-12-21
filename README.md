# MobulaRGN Discord Bot

Railway-ready Discord bot rebrand of the supplied project. The existing SQLite database name, tables, server configuration keys, and old persistent component IDs are preserved so existing tickets, panels, and stored settings remain compatible.

## Deploy to Railway

1. Upload this folder to a GitHub repository and deploy it as a Railway service.
2. Add the environment variables below.
3. Enable **Server Members Intent** and **Message Content Intent** in the Discord Developer Portal.
4. Invite the bot with the `bot` and `applications.commands` scopes. Grant only the permissions the features you enable; do not grant Administrator by default.
5. Attach a Railway volume mounted at `/data` and set `DATA_DIR=/data`.
6. Start the service. In the target server, run `.diagnose`, then `.setup` and save a ticket category, staff role, private logs channel, and optional welcome channel. Then run `.sync` and publish the panel with `.ticketpanel` or `/panel`.

## Environment variables

| Variable | Required | Default | Purpose |
|---|---:|---|---|
| `DISCORD_TOKEN` | Yes | — | Bot token from Discord Developer Portal |
| `TARGET_GUILD_ID` | Recommended | `1576487675051909161` | Server where this bot's commands and features are enabled. Change this to the MobulaRGN server ID if it differs. |
| `MANAGER_ID` | Recommended | `1287071899737919549` | Discord user ID allowed to manage bot configuration |
| `DATA_DIR` | No | `data` | SQLite database directory; use `/data` with a Railway volume |
| `LOG_LEVEL` | No | `INFO` | Runtime log verbosity (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

The old target guild and manager IDs are retained as defaults from the supplied project. Update them if MobulaRGN uses a different server or manager account.

## Main commands

- **Setup and help:** `.help`, `.setup`, `.diagnose`, `.sync`, `/setup`, `/resync`
- **Tickets:** `.ticketpanel`, `/panel`, `/ticketpanel`, `/close`, `/ticket_claim`, `/ticket_release`, `/ticket_stats`, `/ticket_details`, `/ticket_priority`, `/ticket_state`, `/ticket_queue`, `/ticket_assign`, `/ticket_handoff`, `/ticket_dashboard`, `/my_tickets`
- **Moderation:** `.ban`, `.kick`, `.timeout`, `.untimeout`, `.warn`, `.warnings`, `.unwarn`, `.slowmode`, `.unban`, `.nickname`, `.purge` / `.clear`, `.lock`, `.unlock`, `.lockdown`, `.unlocklockdown`
- **Security:** `/security status`, `/security configure`, `/security trust`, `/security readiness`, `/security incidents`, `/security health`, `/security backup`, `/security review`, `/security raid_watch`
- **Community:** `.afk`, `.ping`, `.memberinfo`, `.membercount`, `.avatar`, `.serverinfo`, `.coinflip`, `.roll`, `.poll`, `.chatrevive`, `/rank`, `/leaderboard`
- **Esports:** `/roster`, `/roster_add`, `/roster_remove`, `/tryout`, `/match_add`, `/matches`, `/match_remove`, `/result_add`, `/team_stats`, `/cup create`

Use `.help` and `/commands_list` for the full registered command directory. `.diagnose` now checks the database integrity, target server, core bot permissions, enabled intents, and setup configuration. `.ping` reports gateway latency and a quick SQLite health check. `.memberinfo` provides a member lookup, and `.clear` is an alias for the guarded `.purge` command. Prefix command errors now return clearer permission, usage, and cooldown messages; private log delivery checks the bot's actual channel permissions before attempting to send. Some commands are intentionally restricted to the server owner, designated manager, staff role, or Discord permissions. Discord role hierarchy and bot permissions still apply.

## Important setup notes

- The bot requires **Message Content Intent** for prefix commands (`.` and `!`).
- The bot requires **Server Members Intent** for welcome and member-related features.
- Ticket creation requires View Channel, Manage Channels, and Manage Roles in the configured ticket category.
- Private ticket transcripts and security logs require a private log channel where the bot can view, send, embed, and attach files.
- Anti-nuke/security features should start in monitor mode and be tested in a private server before enabling containment or kick mode.
- Keep one Railway replica and a persistent `/data` volume. SQLite data is not durable if the volume is omitted.
- The old component IDs and database layout are intentionally retained for compatibility with already-posted panels and stored data.

## Validation

The Python source is syntax-compiled before packaging. The custom `.help` command is registered without conflicting with discord.py's built-in help command, and startup now gives a clear error if `DISCORD_TOKEN` is missing. Live Discord command execution, permissions, interactions, and Railway deployment cannot be verified without the bot token and access to the target server. After deployment, use `.diagnose` and `/security readiness`, then test each workflow in a private test channel.
