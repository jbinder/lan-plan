<img src="assets/logo.svg" alt="" width="96" align="right">

# LAN.plan

A self-hosted Discord bot for planning which games to play at a LAN party.

- **Outline:** when you set up a LAN, you can give it times: when suggestions close, and when the LAN starts and ends. The bot then switches phases on time and announces each one. Without times, admins switch phases by hand.
- **Suggestion phase:** players suggest games and vote 👍 / 👎 under each one. ⛔ vetoes a game out of the running (2 vetoes per player by default).
- **Where to get it:** each game can have an optional link to a store or website. While you type it, the bot offers matching games from Steam and GOG.
- **Schedule:** a LAN has a start and an end, split into time boxes of a set length, e.g. 14:00 to 24:00 in 1-hour boxes. Each box can be moved, resized, removed or added afterwards. If a game runs long, the later boxes shift with it.
- **Planning phase:** the best games fill the game pool automatically. Admins adjust the pool, including adding games nobody suggested, and the schedule.
- **Playing phase:** near the end of each time box, the bot first asks everyone to rate the current game with 1–5 stars, then opens the vote for the next game. The winner is announced when its time box starts. No game is played twice.
- **Feedback:** when the LAN ends, players rate the whole LAN and can write feedback in a short form. Games they missed rating can still be rated for a week.
- **Sessions:** each LAN is its own session, but ratings carry over. A game rated at earlier LANs shows its average when it's suggested again, in the ranking, in the pool and in the live vote. `/suggest` autocompletes from games already suggested and from earlier LANs, which avoids duplicates.

The image is about 60 MB and the bot uses around 35–50 MB of RAM.

## Setup

You only need Docker with Compose.

1. **Create the bot in Discord.** Go to <https://discord.com/developers/applications> and click **New Application**. The name you give it is the name people see (for example `LAN.plan`).
   - **Bot → Reset Token:** copy the token. Discord shows it only once.
   - **Bot → Privileged Gateway Intents:** leave them all off; the bot doesn't need them.
   - **Optional, under General Information:** an app icon (`assets/logo-512.png`), a description and tags. Upload the icon under **Bot → Icon** as well.
2. **Keep it private (optional).** To make sure only you can add the bot to servers, set **Installation → Install Link** to **None** first, then turn off **Bot → Public Bot**. Discord refuses the second step while an install link is set. A new application isn't listed anywhere either way.
3. **Invite the bot to your server.** Under **OAuth2 → URL Generator**, tick the scopes **bot** and **applications.commands**, and the bot permissions **View Channels**, **Send Messages**, **Embed Links** and **Read Message History**. Open the generated URL, pick your server and click **Authorize**. Or use this link with your **General Information → Application ID**:

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot+applications.commands&permissions=84992
   ```

   Only servers where you have **Manage Server** are offered. This works while the bot is private too, because you own it.
4. **Configure it:**

   ```sh
   cp .env.example .env
   ```

   Put your token after `DISCORD_TOKEN=`. For a single server, also set `GUILD_ID` so the commands appear right away. To get the ID, turn on **User Settings → Advanced → Developer Mode** in Discord, then right-click your server's icon and choose **Copy Server ID**.
5. **Start it:**

   ```sh
   docker compose up -d --build
   docker compose logs -f
   ```

   The log should end with `Logged in as LAN.plan#1234 in 1 server(s)`. A `401 Unauthorized` means the token is wrong. The two `voice will NOT be supported` warnings are harmless; the bot doesn't use voice.
6. **Try it.** Type `/lan create` in your server. If the commands don't show up, reload Discord with Ctrl+R. Without `GUILD_ID`, they can take up to an hour the first time.

   For a quick test run, give it times a few minutes ahead and short time boxes, for example `/lan create name:Test suggestions_end:16:30 lan_start:16:45 lan_end:18:00 slot_minutes:15`, and set `VOTE_LEAD_MINUTES=3` in `.env`. `/lan plan`, `/lan start` and `/lan end` skip ahead to the next phase whenever you don't want to wait.

The database is saved to `./data/lanbot.sqlite3` on the host, so it survives restarts and updates. To back it up, copy that file.

**Changing `.env`:** run `docker compose up -d --force-recreate` so the bot picks up the new settings.

**Several servers:** one bot can be on several servers. Each server's LANs, games, votes, ratings and feedback are kept apart, and earlier ratings and links only carry over within the same server. The settings in `.env` apply to all of them.

**Updating:** run `docker compose up -d --build` again after pulling new code.

**If your host user isn't uid 1000** (check with `id`), set it so the bot can write to `./data`:

```sh
PUID=$(id -u) PGID=$(id -g) docker compose up -d --build
```

You can also put `PUID=…` and `PGID=…` in a `.env` file.

## Settings

Everything is optional. See `.env.example` for the full list.

| Variable | Default | Meaning |
|---|---|---|
| `TZ` | `Europe/Berlin` | Time zone for the times you enter. Discord shows times to each player in their own time zone. |
| `SLOT_MINUTES` | `60` | The default length of a game's time box. |
| `ADMIN_ROLE` | none | A role that may run admin commands. Members with the **Manage Server** permission always can. |
| `VETO_LIMIT` | `2` | Vetoes each player gets per LAN. |
| `VETO_THRESHOLD` | `1` | How many vetoes knock a game out. |
| `POOL_SIZE` | `20` | Most games in the pool (max 25). |
| `VOTE_LEAD_MINUTES` | `30` | How many minutes before a time box ends the vote for the next one opens. The playing phase also starts this early, so the first vote is open before the LAN begins. |
| `FEEDBACK_DAYS` | `7` | How long after the LAN ends players can still give feedback and rate games they missed. |
| `RATING_GRACE_MINUTES` | `30` | With an outline, how long ratings stay open after the last game before the LAN ends on its own. |
| `RATINGS_PUBLIC` | `false` | The default for new LANs: show who gave which rating. You can change it per LAN. |
| `GUILD_ID` | none | Registers commands only for this server, instantly. Commands then work nowhere else, so leave it empty once the bot is on several servers. |
| `STORE_LOOKUP` | `true` | Offer Steam and GOG matches for game links. Set to `false` to never contact them. |

## How a LAN runs

Set up a LAN with one command:

```
/lan create name:Winter LAN suggestions_end:26.12. 20:00 lan_start:27.12. 14:00 lan_end:24:00 slot_minutes:60
```

This gives the following outline, and the bot posts an announcement at each change:

| Phase | When | Admin | Everyone |
|---|---|---|---|
| 💡 Suggestion | from `/lan create` until `suggestions_end` | | `/suggest game:…`, vote with the buttons, `/ranking` |
| 📋 Planning | until `VOTE_LEAD_MINUTES` before `lan_start` | `/pool add` (any game), `/pool remove`, `/slot edit` | `/pool show`, `/slot list` |
| 🎮 Playing | `lan_start` to `lan_end`, in time boxes of `slot_minutes` | `/slot edit` when a game runs long | vote for the next game, rate each game afterwards, `/ratings` |
| 🏁 Ended | `RATING_GRACE_MINUTES` after the last game | `/lan feedback` reads the feedback | rate the LAN, write feedback, rate missed games, `/ratings` |

All the times are optional:

- **Missing times:** if a time is left out, that phase change waits for an admin to run `/lan plan`, `/lan start` or `/lan end`.
- **Switching early:** these commands also work before the planned time.
- **Changing things later:** `/lan edit` takes the same options as `/lan create` (name, times, `slot_minutes`, `ratings_public`) and changes only what you give it. The channel can't be changed, because the messages already posted stay where they are.
- **Seeing the outline:** `/lan status` shows the outline and where the LAN stands.
- **If the LAN can't start on time** because the pool is empty or there are no time boxes, the bot posts a warning once and waits for `/lan start`.

**Time boxes:**

- **Creating them:** a `lan_start`, `lan_end` or `slot_minutes` given to `/lan create` or `/lan edit` splits the LAN into time boxes, replacing the existing ones. This works until playing starts. If the time doesn't divide evenly, the last box is shorter. Changing only `suggestions_end` leaves the boxes alone.
- `/slot edit number:3 end:16:30` changes one box. By default (`shift_following:true`) every later box moves by the same amount. Give `start` alone to move a box and keep its length. During the LAN, a running game can only have its end changed.
- `/slot add start:… [end]` adds a box. Without `end`, it lasts the LAN's box length.
- `/slot remove number:…` removes a box, which leaves a break.
- `/slot list` shows the schedule.

Times can be written as `2026-12-27 14:00`, `27.12.2026 14:00` or `27.12. 14:00`. An end can also be just `17:00`, which means the next day if it's before the start, or `24:00` for midnight.

How each phase works:

- **Pre-LAN voting:** clicking your current choice again removes it, and clicking another choice switches your vote. Each player has one vote per game.
- **Building the pool:** when planning starts, the pool is filled with games that aren't vetoed and have a score (👍 − 👎) of 0 or more, best first, up to `POOL_SIZE`.
- **Live vote:** the vote for the first time box opens when the playing phase starts. Each later vote opens `VOTE_LEAD_MINUTES` before the current time box ends, right after the rating for the current game is posted. The game with the most votes wins. A tie goes to the better pre-LAN score, then to chance. With no votes at all, the best remaining pre-LAN game wins.
- **Ratings:** each rating can be changed until feedback closes, `FEEDBACK_DAYS` after the LAN ends. The end summary links to every game's rating message. Ratings are anonymous unless `ratings_public` is on, in which case names are shown without pinging anyone.
- **Feedback:** after the LAN, the bot posts a feedback message with 1–5 ⭐ for the whole LAN and a **Write feedback** button that opens a form of up to 1000 characters. Admins read it with `/lan feedback`. Written feedback is anonymous unless `ratings_public` is on.
- **Links:** `/suggest`, `/pool add` and `/game edit` take an optional link. The link autocomplete looks up the game's name on Steam and GOG, but you can paste any http(s) link instead. A game keeps its link from earlier LANs on the same server. To change or remove a link, use `/game edit`. Links are shown with the store's name, or the site's address for other sites, so it's clear where they lead. The bot never opens these links itself.
- **Duplicates:** `/suggest` autocompletes from known games. Suggesting a game that's already on the list replies with a link to its suggestion so you can vote there instead.
- **Fixing games:** `/game edit` renames a game or changes its link, and updates its card and an open live vote. `/game remove` deletes a game with its votes and its card, for example a typo or a duplicate; vetoes on it are given back. Whoever suggested a game can do both while suggestions are open; admins can do it at any time. A game that has already been picked for a time box can be renamed but not removed.
- **Other commands:** `/lan status` and `/lan list`.

The bot keeps its state in the database, so a restart in the middle of a LAN is fine. It catches up on any time boxes it missed.

## Development

```sh
python -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest
```

The code is split into these modules:

- `lanbot/service.py`: all the rules, with no Discord code, tested in `tests/`
- `lanbot/db.py`: the SQLite schema
- `lanbot/bot.py`: button handlers and the scheduler
- `lanbot/commands.py`: the slash commands
- `lanbot/render.py`: the messages
- `lanbot/stores.py`: the Steam and GOG lookup

## License

[MIT](LICENSE)
