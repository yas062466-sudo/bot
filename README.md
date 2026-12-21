# MobulaRGN — Railway Discord Bot

Configured for Discord server **1526348383521083422**. This package keeps the existing MobulaRGN feature set and improves startup reliability, database durability, server configuration and deployment setup.

## Included systems

- Ticket/application panel with player, support, staff and business intake; private transcripts; claims, priorities, workflow, handoffs, notes and queue tools.
- Moderation: ban, kick, timeout, warnings, untimeout, purge, slowmode, lock/unlock and emergency lockdown.
- Security: audit-log monitoring, trusted users, incident history, permission review, snapshots and optional containment. Punitive security modes remain owner-configured; monitor-only is the safe default.
- Community: welcome messages, verification, AFK, keyword auto-responses, automod, join-surge alerts, XP and leaderboards.
- Esports: roster, tryouts, matches, results, team stats and tournament registrations.
- Prefix commands (`.` and `!`) plus slash commands where supported.

## Railway deployment

1. Create a Railway project and deploy this ZIP/repository.
2. Add the variables from `.env.example`; set `DISCORD_TOKEN` to your bot token.
3. Attach a Railway Volume mounted at `/data`. The SQLite database is stored at `/data/esports.db`.
4. Deploy one replica only. SQLite is designed for this single-worker setup; do not run multiple replicas against the same database.
5. In the Discord Developer Portal, enable **Server Members Intent** and **Message Content Intent**.
6. Invite the bot with the permissions needed for the features you use. At minimum, ticket operations need View Channels, Send Messages, Read Message History, Manage Channels, Manage Roles and Embed Links. Security auditing also needs View Audit Log. Place the bot role above the staff/member roles it must manage.

## First setup

The package seeds these existing server IDs only if the database has no saved value:

- Ticket category: `1573378133929885846`
- Staff role: `1573378060181446677`
- Private logs channel: `1573384305818996827`

Use `.setup` or `/setup` to review and save the category, staff role, logs channel and welcome channel. If any seeded ID no longer exists, select the correct object in setup.

Then run `.diagnose`, `/security readiness`, and `.ticketpanel` in the desired channel. Run `.sync` if slash commands do not appear after deployment.

## Important safety defaults

- Anti-nuke starts disabled until configured. Start with `/security configure` in **Monitor only** mode and review `/security readiness` before enabling containment or kick responses.
- Automatic deleted-channel recovery is disabled by default; enable it only after reviewing `/security` settings.
- The bot does not automatically assign roles on join.
- Use a private logs channel. The bot refuses to send sensitive logs to a channel visible to `@everyone`.

## Troubleshooting

- `DISCORD_TOKEN is missing`: add the Railway variable and redeploy.
- Slash commands missing: check the target guild ID, bot invite scopes (`bot` and `applications.commands`), then run `.sync`.
- Ticket creation fails: run `.diagnose`; check category/staff/log IDs and bot role hierarchy.
- No welcome messages: set the welcome channel with `.welcome channel #channel` and check the Members Intent.
- Database resets after redeploy: mount a persistent Railway Volume at `/data` and set `DATA_DIR=/data`.

## Validation note

The Python source is syntax-compiled during packaging. A live Discord login, permissions test, command sync and Railway deployment require your bot token and server, so those cannot be verified from this package build.
