# MobulaRGN — Railway Discord Bot

Configured for Discord server **1526348383521083422** (made by **yas**).
Includes the low-latency write-through cache, batched XP flusher, single-pass `on_message` pipeline, API RTT `/ping`, and the **MobulaRGN** Components V2 interactive help menu.

## Railway Deployment

1. Create a Railway project and deploy this `railway.zip`.
2. Add the variables from `.env.example`; set `DISCORD_TOKEN` to your bot token.
3. Attach a Railway Volume mounted at `/data`. The SQLite database is stored at `/data/esports.db`.
4. Deploy **one replica only** (SQLite WAL single-worker setup).
5. In the Discord Developer Portal, enable **Server Members Intent** and **Message Content Intent**.
6. Run `.sync` if slash commands do not appear after deployment.
