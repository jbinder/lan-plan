<img src="assets/logo.svg" alt="" width="96" align="right">

# LAN.plan

A self-hosted Discord bot for planning which games to play at a LAN party. Each LAN goes through four phases:

1. **💡 Suggestion:** players suggest games and vote 👍 / 👎 / ⛔ on each one. Picking a game from Steam or GOG fills in its name, store link, genre, multiplayer modes and image.
2. **📋 Planning:** the best games fill the game pool. Admins fine-tune the pool and the schedule of time boxes.
3. **🎮 Playing:** near the end of each time box, everyone rates the current game, then votes for the next one. No game is played twice.
4. **🏁 Ended:** players rate the whole LAN, write feedback and rate games they missed.

With [open mode](#open-mode), players can also suggest games while playing.

The bot switches phases on time and announces each one, or admins switch by hand. Ratings and links carry over to later LANs, and each Discord server's data is kept separate.

The image is about 60 MB and the bot uses around 35–50 MB of RAM.

![Four messages from the bot: a suggested game with votes, the live vote for the next game, a rating with notes, and the summary at the end of a LAN](assets/screenshot.png)

*Example with made-up players.*

## Try it

To try LAN.plan without hosting it, add the hosted test instance to your server:

**[Add LAN.plan to your server](https://discord.com/oauth2/authorize?client_id=1584229217309032594&scope=bot+applications.commands&permissions=248832)**

Then run `/lan create` in the channel where the bot should post.

- **No guarantees:** this is a hobby instance for trying things out. It runs the latest code, may be down, restarted or reset at any time, and its data may be lost. For a real LAN, [host your own](#setup); it's one `docker compose` command.
- **Times:** the times you enter are read as German time (`Europe/Berlin`). Discord shows them to everyone in their own time zone.
- **What it stores:** your server's ID and the LAN's channel, LAN names and times, the games with their details, and the Discord user IDs of whoever suggested, voted or rated, along with the written feedback. It also keeps each player's display name on your server, so cards can show names on every device. It can't read the content of your server's messages. Each server's data is kept apart. Removing the bot doesn't delete the data; [open an issue](https://github.com/jbinder/lan-plan/issues) if you'd like it removed.
- **Store lookups:** game names typed into the autocomplete are looked up on Steam and GOG from the server the bot runs on.

## Setup

You only need Docker with Compose.

1. **Create the bot in Discord.** Go to <https://discord.com/developers/applications> and click **New Application**. The name you give it is the name people see (for example `LAN.plan`).
   - **Bot → Reset Token:** copy the token. Discord shows it only once.
   - **Bot → Privileged Gateway Intents:** leave them all off; the bot doesn't need them.
   - **Optional, under General Information:** an app icon (`assets/logo-512.png`), a description and tags. Upload the icon under **Bot → Icon** as well.
2. **Keep it private (optional).** To make sure only you can add the bot to servers, set **Installation → Install Link** to **None** first, then turn off **Bot → Public Bot**. Discord refuses the second step while an install link is set. A new application isn't listed anywhere either way.
3. **Invite the bot to your server.** Under **OAuth2 → URL Generator**, tick the scopes **bot** and **applications.commands**, and the bot permissions **View Channels**, **Send Messages**, **Embed Links**, **Attach Files**, **Read Message History** and **Mention Everyone**. Open the generated URL, pick your server and click **Authorize**. Or use this link with your **General Information → Application ID**:

   ```
   https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot+applications.commands&permissions=248832
   ```

   **Attach Files** lets the bot post game images from its own cache; without it, cards show the images from the stores' servers instead, and phase changes come without a banner. **Mention Everyone** lets it tag @everyone in [announcements](#announcements); without it, they come without the tag. Only servers where you have **Manage Server** are offered. This works while the bot is private too, because you own it.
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

The database is saved to `./data/lanbot.sqlite3` on the host, so it survives restarts and updates, and game images are cached in `./data/images/`. To back it up, copy the `data` folder.

**Changing `.env`:** run `docker compose up -d --force-recreate` so the bot picks up the new settings.

**Several servers:** one bot can be on several servers. Their data is kept apart (see [Across LANs and servers](#across-lans-and-servers)), and the settings in `.env` apply to all of them.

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
| `ADMIN_ROLE` | none | A role that may run admin commands, by name or (safer, since names can be copied) by role ID. Members with the **Manage Server** permission always can. |
| `VETO_LIMIT` | `2` | Vetoes each player gets per LAN. |
| `VETO_THRESHOLD` | `1` | How many vetoes knock a game out. |
| `POOL_SIZE` | `20` | Most games in the pool (max 25). [Open mode](#open-mode) doesn't use it. |
| `VOTE_LEAD_MINUTES` | `30` | How many minutes before a time box ends the vote for the next one opens. The playing phase also starts this early, so the first vote is open before the LAN begins. |
| `END_REMINDER_MINUTES` | `5` | How many minutes before a time box ends the bot reminds everyone. `0` turns it off. |
| `TAG_EVERYONE` | `true` | Tag @everyone in [announcements](#announcements), in servers where the bot has the **Mention Everyone** permission. |
| `FEEDBACK_DAYS` | `7` | How long after the LAN ends players can still give feedback and rate games they missed. |
| `RATING_GRACE_MINUTES` | `30` | With an outline, how long ratings stay open after the last game before the LAN ends on its own. |
| `RATINGS_PUBLIC` | `false` | The default for new LANs: show who gave which rating. You can change it per LAN. |
| `GUILD_ID` | none | Registers commands only for this server, instantly. Commands then work nowhere else, so leave it empty once the bot is on several servers. |
| `STORE_LOOKUP` | `true` | Offer Steam and GOG matches for games and links, with genre, modes and image. Set to `false` to never contact them. |

## How a LAN runs

### Setting up a LAN

An admin sets up a LAN with one command, in the channel where the bot should post:

```
/lan create name:Winter LAN suggestions_end:26.12. 20:00 lan_start:27.12. 14:00 lan_end:24:00 slot_minutes:60
```

This gives the following outline, and the bot posts an announcement with a banner at each change:

| Phase | When | Admin | Everyone |
|---|---|---|---|
| 💡 Suggestion | from `/lan create` until `suggestions_end` | `/game edit`, `/game remove` | `/suggest`, vote with the buttons, `/ranking`, `/myvotes` |
| 📋 Planning | until `VOTE_LEAD_MINUTES` before `lan_start` | `/pool add`, `/pool remove`, `/slot …` | `/pool show`, `/slot list` |
| 🎮 Playing | `lan_start` to `lan_end`, in time boxes fitted to each game's length | `/slot edit` when a game runs long, `/slot next` to finish one early, `/slot cancel` if one doesn't work, `/slot start`, `/slot stop` and `/slot revote` when going [game by game](#game-by-game) | vote for the next game, rate each game, `/ratings`, `/myvotes` |
| 🏁 Ended | `RATING_GRACE_MINUTES` after the last game | `/lan feedback` | rate the LAN, write feedback, rate missed games |

- **Only one LAN at a time per server.** Most commands only work once a LAN exists.
- **Suggesting between LANs:** without an open LAN, `/suggest` saves the game as an idea and shows everyone a card in the channel where it was used. The next LAN takes all ideas over once it's created, each with a card and in the name of the player who had it. `/ideas list` shows them, and `/ideas remove` deletes one with its card (whoever suggested it, or admins).
- **All times are optional.** If a time is left out, that phase change waits for an admin to run `/lan plan`, `/lan start` or `/lan end`. These commands also work before the planned time.
- **Time boxes:** `lan_start`, `lan_end` and `slot_minutes` split the LAN into time boxes, e.g. 14:00 to 24:00 in 1-hour boxes. If the time doesn't divide evenly, the last box is shorter.
- **No schedule:** you can also leave the times out and go [game by game](#game-by-game).
- **Changing things later:** `/lan edit` takes the same options as `/lan create` (name, times, `slot_minutes`, `ratings_public`, `open_mode`) and changes only what you give it. New times or box lengths rebuild the time boxes until playing starts. The channel can't be changed, because the messages already posted stay where they are.
- **Status:** `/lan status` shows the outline and where the LAN stands. `/lan list` lists this server's LANs.
- **Time formats:** `2026-12-27 14:00`, `27.12.2026 14:00` or `27.12. 14:00`. An end can also be just `17:00`, which means the next day if it's before the start, or `24:00` for midnight.

### Open mode

Off by default. Turn it on with `open_mode:True` in `/lan create`, or at any time with `/lan edit`. Then:

- **Suggestions stay open until the LAN ends.** A game suggested during planning or playing goes straight into the pool, and into the live vote if one is open. It gets a card too, but without 👍 / 👎 / ⛔, since those close with the suggestion phase.
- **All suggested games are in the pool,** also those with a negative score. Only vetoed games stay out; an admin can still bring one in with `/pool add`.
- **At most 25 unplayed games:** Discord allows 25 buttons per message, so `POOL_SIZE` isn't used and the pool takes 25. If more were suggested before planning, the best 25 get in. When the pool is full, new suggestions have to wait until a game is played or removed.
- **Changing games:** whoever suggested a game can use `/game edit` and `/game remove` until the LAN ends, as long as it's in the pool (so a vetoed game can't be removed and suggested again), and admins can use `/pool add` and `/pool remove` while playing too. A game that has been played can't be removed.
- **Switching during a LAN:** turning it on after suggestions closed also adds the suggested games that didn't make the pool, unless they're vetoed. Turning it off closes suggestions and leaves the pool as it is.

### Game by game

If there are no time boxes, `/lan start` starts the LAN right away in the planning phase:

- The vote for the first game opens at once and stays open, so everyone can vote. The vote message shows how many have.
- An admin starts the winning game with `/slot start`. Its time box takes the game's length, or the LAN's box length if it has none.
- To skip the vote, pick a game yourself: `/slot start game:…`. This works at any time, also while a game is running (it ends then) and when no vote is open. It takes any game of the LAN, also one that was played already or isn't in the pool. An open vote closes and its votes don't count.
- `VOTE_LEAD_MINUTES` before the box ends, or right away with `/slot next`, the rating and the next vote are posted. The next game again waits for `/slot start`, which also ends a game that's still running.
- When you've finished playing, `/slot stop` saves how long the game really took, also if it ran past its time box. The rating shows that time, and later LANs learn it. If the rating and the next vote aren't posted yet, they come right away. Forgot it? `/slot stop ended:22:15` enters the time afterwards, and `number:…` picks an earlier game of the LAN. Stop the last game before `/lan end`.
- Started too early? `/slot revote` undoes the start and opens a new vote. The game can be picked again. This works until its rating is posted.
- The end stays open: the LAN runs until `/lan end`. If a `lan_end` is set, or added later with `/lan edit`, it ends then.
- When no games are left, the bot waits. With [open mode](#open-mode), the next suggestion opens a new vote.

This only happens with the command. If `lan_start` is set but there are no time boxes, the bot posts a warning at that time and waits for `/lan start`.

### 1. 💡 Suggestion

- **Suggesting:** `/suggest game:… [link:…] [players:…] [length:…]` posts a card for the game with vote buttons. The game name autocompletes from games already suggested and from earlier LANs, which avoids duplicates, and below them from 🛒 Steam and GOG. Suggesting a game that's already on the list replies with a link to its card instead. Each player can suggest up to 10 games per LAN, and a LAN holds up to 100.
- **Game details:** picking a Steam or GOG match, or giving a Steam/GOG link, fills in the official name, the store link, the genre, how it can be played together (LAN, Online, Split screen, Co-op, PvP) and an image for the card. The store image is downloaded once, in the largest version that still shows the game's title, and kept in `data/images/`; clicking it in Discord opens it in full size. For games added without these details, `/game edit game:… refresh:True` fetches them from the game's Steam or GOG link. Steam and GOG don't say how many players a game supports, so `players` is entered by hand. The ranking, pool and live vote show the genre, LAN support and players next to each game.
- **Game length:** `length` is how long the game is usually played, in minutes (5 to 1440), e.g. 180 for a strategy game and 45 for a shooter. When the game is picked during the LAN, its time box takes this length (see [Playing](#3--playing)). Lengths are learned: a game played at an earlier LAN on this server starts with the time it really took there, rounded to 5 minutes, and its card shows that time along with what players said about it ("1 h 50 min at 2 earlier LANs, 3× too long"). The ranking, pool and live vote show the length too. `/game edit length:…` changes it, `remove_length:true` removes it; without a length the game's box keeps the LAN's box length.
- **Links:** the optional link says where to get the game. Its autocomplete looks up the game's name on Steam and GOG, but you can paste any http(s) link instead. Links are shown with the store's name, or the site's address for other sites, so it's clear where they lead. The bot only contacts Steam's and GOG's own addresses, and only downloads images from their image servers.
- **Voting:** 👍 and 👎 under each card. Clicking your current choice again removes it, and clicking another choice switches your vote. Each player has one vote per game. The card shows who voted 👍 and 👎 (by their name on the server, as plain text that never pings and shows the same on desktop and mobile), so you can spot your own vote: in one column per vote for up to 10 voters, and in one line per vote above that, so the card doesn't grow too tall. Vetoes only show their count.
- **Your own votes:** `/myvotes` shows you, and only you, which games you haven't voted on yet, your 👍 / 👎 / ⛔ votes and how many vetoes you have left. Each game links to its card.
- **Vetoes:** ⛔ is a strong vote against. Each player has `VETO_LIMIT` vetoes per LAN (2 by default), and `VETO_THRESHOLD` vetoes (1 by default) knock a game out.
- **Earlier feedback:** a game played at earlier LANs shows on its card what players thought each time: the LAN and its date, the rating, the notes and, if it was cancelled, why. Each LAN keeps its own ratings and notes, so you can see how opinions change. The card shows the last three times; `/game history` shows all of them.
- **Fixing games:** `/game edit` renames a game or changes its link, players or length, and updates its card. `/game remove` deletes a game with its votes and its card, for example a typo or a duplicate; vetoes on it are given back. Whoever suggested a game can do both during this phase; admins can do it at any time.
- **Ranking:** `/ranking` lists the games by score (👍 − 👎), with vetoed games at the end.

### 2. 📋 Planning

- **The pool:** when planning starts, the pool is filled with games that aren't vetoed and have a score of 0 or more, best first, up to `POOL_SIZE`. Only pool games can be voted on during the LAN.
- **Adjusting the pool:** admins use `/pool add` and `/pool remove`. `/pool add` takes any game, also one nobody suggested, with an optional link, players and length. `/pool show` shows the pool with scores and earlier ratings.
- **The schedule:** `/slot list` shows the time boxes. Admins change them with:
  - `/slot edit number:3 end:16:30` changes one box. By default (`shift_following:true`) every later box moves by the same amount. Give `start` alone to move a box and keep its length.
  - `/slot add start:… [end]` adds a box. Without `end`, it lasts the LAN's box length.
  - `/slot remove number:…` removes a box, which leaves a break.
- **Starting:** the playing phase starts `VOTE_LEAD_MINUTES` before the LAN, so the vote for the first game is open in time. If the pool is empty or there are no time boxes, the bot posts a warning once and waits for `/lan start`, which also works [without time boxes](#game-by-game).

### 3. 🎮 Playing

- **Live vote:** the vote for the first time box opens when the playing phase starts. The vote message has a button for each pool game not played yet, with earlier ratings next to the names. Each player has one vote; clicking it again removes it.
- **Winner:** when a time box starts, the vote closes and the bot announces the game, with its link and picture (a "Game on!" banner if it has none). The LAN's first game comes with a welcome banner. The game with the most votes wins. A tie goes to the better pre-LAN score, then to chance. With no votes at all, the best remaining pre-LAN game wins. No game is played twice.
- **The box fits the game:** if the winner has a length, its time box takes that length and every later box moves by the difference, so breaks keep their length. Boxes moved past the LAN's end are dropped and the last one ends with the LAN; time freed by a shorter game gets new boxes of the LAN's box length. The announcement says when later boxes moved.
- **Rate, then vote:** `VOTE_LEAD_MINUTES` before a time box ends, the bot first posts the rating for the current game (1–5 ⭐), then opens the vote for the next box. The rating also asks whether the time was ⏱ too short, 👌 just right or 🐢 too long; later LANs show the answers next to the game's length.
- **Reminder:** `END_REMINDER_MINUTES` before a time box ends, the bot posts a reminder with a link to the open vote. If the end moves later, it reminds again.
- **Notes:** ✍️ **Add a note** under the rating opens a form for up to 200 characters, e.g. "more fun in teams". Everyone can see the notes: under the rating, on the game's card when it's suggested at a later LAN, and in `/game history`. They're shown without names unless `ratings_public` is on, in which case the rating message names the writers. Each player has one note per game and can change or empty it until feedback closes.
- **Game history:** `/game history game:…` lists every time a game was played on this server, at this and earlier LANs, with the date, how long it took, its rating and what players said about the length. It works without an open LAN too. The duration is that of the time box, so if a game runs long, extend its box with `/slot edit` while you play, or use `/slot stop` when you've finished (only [game by game](#game-by-game)).
- **All games:** `/games` lists every game played on this server, best rated first, with how often and how long it was played, the notes and why games were cancelled. `/games show:suggested` lists every game ever suggested instead, played or not, with its votes, rating and link. Only you see it, unless you add `for_everyone:True`.
- **Ratings:** the rating message shows who has rated, so you can see whether you did, but not who gave how many stars. With `ratings_public` on, it shows each player's stars too. Names never ping anyone (only [announcements](#announcements) tag @everyone). Each rating can be changed until feedback closes. `/ratings` shows all games played so far; `/myvotes` shows your pick in the open live vote and the games you haven't rated yet, with links.
- **When a game runs long or ends early:** `/slot edit` changes the end of the running box, and the later boxes shift with it. `/slot next` finishes the running game early: the rating and the next vote come right away, and the next game starts `VOTE_LEAD_MINUTES` later. Either way, the time the game really took is what later LANs learn. They learn only from boxes that were fitted to a game's length or changed while it ran, since an untouched default box says nothing about the game, and not from boxes cut short by the LAN's end or by ending the LAN early.
- **When a game doesn't work:** `/slot cancel [reason:…] [play_again:True]` stops the running game, for example because of technical problems. The bot posts that it was cancelled, with a **What went wrong?** button where everyone can answer in up to 200 characters. The answers are shown to everyone, without names unless `ratings_public` is on, and appear on the game's card when it's suggested at a later LAN and in `/game history`. A cancelled game isn't rated, doesn't count for learned lengths, and is out of the votes for this LAN unless `play_again` is on. The next vote opens right away; with a schedule, the next game starts at most `VOTE_LEAD_MINUTES` later. To remove a time box that hasn't started, use `/slot remove`.
- **Restarts are fine:** the bot keeps its state in the database and catches up on any time boxes it missed.

### 4. 🏁 Ended

- **End of the LAN:** `RATING_GRACE_MINUTES` after the last game, or with `/lan end`, the bot posts a summary of all games and their ratings. It stays up to date: new ratings and notes appear there while feedback is open.
- **Missed games:** the summary links to every game's rating message, so players can rate games they missed for `FEEDBACK_DAYS` (7 by default).
- **Before feedback closes:** a day before, the bot reminds everyone, with links to all games. Once it has closed, a last message thanks everyone, names the best rated games and looks forward to the next LAN. Between 22:00 and 10:00 (in the time zone set with `TZ`), both messages wait until 10:00; feedback still closes on time.
- **Feedback:** the bot posts a feedback message with 1–5 ⭐ for the whole LAN and a **Write feedback** button that opens a form of up to 1000 characters. Admins read it with `/lan feedback`. Written feedback is anonymous unless `ratings_public` is on.

### Announcements

The bot tags @everyone, so that nobody misses it, when:

- a LAN opens for suggestions, moves to planning, starts or ends,
- a vote opens or is repeated, and a game starts, is about to end, can be rated or was cancelled,
- feedback closes in a day, and once it has closed.

Messages less than a minute apart tag only once, for example a rating followed by the next vote. Suggested games, changes by admins and replies only you see never tag anyone.

The bot needs the **Mention Everyone** permission for this. If you invited it without, turn it on for the bot's role under **Server Settings → Roles**, or only for the LAN's channel in the channel's permissions. To stop the tags in one server, take the permission away; to stop them everywhere, set `TAG_EVERYONE=false`.

### Across LANs and servers

- **Carry-over:** each LAN is its own session, but ratings and game details (link, genre, modes, image, players) carry over. A game rated at earlier LANs shows its average when it's suggested again: on its card, in the ranking, in the pool and in the live vote.
- **Several servers:** each server's LANs, games, votes, ratings and feedback are kept apart. Carry-over only happens within the same server.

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
- `lanbot/images.py`: the game image cache
- `lanbot/banners/`: the banners for phase changes. To change one, edit `assets/build_banners.py` and run it (needs `rsvg-convert` and the font Adwaita Sans).

## License

[MIT](LICENSE)
