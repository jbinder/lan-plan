"""Slash commands."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Literal

import discord
from discord import app_commands

from . import render, service
from .service import Phase, UserError
from .timeparse import parse_end, parse_start

LINK_HELP = "Where to get it: pick a Steam/GOG match or paste any link."
PLAYERS_HELP = "Most players who can play together"
LENGTH_HELP = "Usual play time in minutes, e.g. 90; the game's time box takes this length"

# Module level: discord.py resolves command annotations in the module's globals.
SlotMinutes = app_commands.Range[int, service.MIN_SLOT_MINUTES, 1440]
Players = app_commands.Range[int, 1, service.MAX_PLAYERS]
Minutes = app_commands.Range[int, service.MIN_SLOT_MINUTES, service.MAX_PLAY_MINUTES]
GameList = Literal["played", "suggested"]


def register(bot) -> None:  # noqa: ANN001 - LanBot, imported lazily to avoid a cycle
    conn = bot.conn
    config = bot.config

    def is_admin(interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not isinstance(member, discord.Member):
            return False
        if member.guild_permissions.manage_guild:
            return True
        # A role ID can't be faked by creating another role with the same name.
        return bool(
            config.admin_role
            and any(config.admin_role in (r.name, str(r.id)) for r in member.roles)
        )

    def require_admin(interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member):
            raise UserError("This only works in a server.")
        if is_admin(interaction):
            return
        role_hint = f" or the **{config.admin_role}** role" if config.admin_role else ""
        raise UserError(f"Only admins can do this (Manage Server permission{role_hint}).")

    def session_of(interaction: discord.Interaction) -> service.Session:
        return service.require_open_session(conn, interaction.guild_id)

    def may_attach(interaction: discord.Interaction) -> bool:
        """Whether replies here can carry files; the command may be used outside the LAN's channel."""
        return interaction.app_permissions.attach_files

    def announcement(interaction: discord.Interaction, session: service.Session, **parts) -> dict:  # noqa: ANN003
        """Parts of a public reply that tags everyone."""
        return bot.tagged(session, interaction.app_permissions.mention_everyone, **parts)

    async def post(session: service.Session, **kwargs) -> discord.Message:  # noqa: ANN003
        channel = await bot.channel_for(session)
        if channel is None:
            raise UserError(f"I can't post in <#{session.channel_id}>. Check my permissions.")
        try:
            return await channel.send(**kwargs)
        except discord.Forbidden as exc:
            raise UserError(f"I can't post in <#{session.channel_id}>. Check my permissions.") from exc

    # --- /lan -------------------------------------------------------------

    lan = app_commands.Group(name="lan", description="Manage LAN sessions", guild_only=True)

    def parse_range(start: str, end: str | None, minutes: int) -> tuple[int, int]:
        """Start and end as unix times; without an end, the box lasts `minutes`."""
        starts = parse_start(start, config.timezone, datetime.now(timezone.utc))
        ends = parse_end(end, starts) if end else starts + timedelta(minutes=minutes)
        return int(starts.timestamp()), int(ends.timestamp())

    def parse_outline(
        session: service.Session | None,
        suggestions_end: str | None,
        lan_start: str | None,
        lan_end: str | None,
    ) -> dict[str, int]:
        """Unix times for the outline values given. A short end like `24:00`
        counts from the LAN's start (the one given, or the one already set)."""
        now = datetime.now(timezone.utc)
        values: dict[str, int] = {}
        if suggestions_end:
            values["suggestions_end"] = int(parse_start(suggestions_end, config.timezone, now).timestamp())
        start_dt = None
        if lan_start:
            start_dt = parse_start(lan_start, config.timezone, now)
            values["lan_start"] = int(start_dt.timestamp())
        elif session and session.lan_start:
            start_dt = datetime.fromtimestamp(session.lan_start, config.timezone)
        if lan_end:
            end_dt = parse_end(lan_end, start_dt) if start_dt else parse_start(lan_end, config.timezone, now)
            values["lan_end"] = int(end_dt.timestamp())
        return values

    OUTLINE_HELP = {
        "suggestions_end": "When suggestions close and planning starts, e.g. 26.12. 20:00 or 2026-12-26 20:00",
        "lan_start": "When the LAN (playing) starts, e.g. 27.12. 14:00; rebuilds the time boxes",
        "lan_end": "When the LAN ends, e.g. 24:00 or 28.12.2026 03:00; rebuilds the time boxes",
        "slot_minutes": "Length of each game's time box in minutes (default 60); rebuilds the time boxes",
    }

    OPEN_MODE_HELP = "Games can be suggested until the LAN ends, and all of them can be voted on (default: off)"

    @lan.command(name="create", description="Start a new LAN; suggestions open right away")
    @app_commands.describe(
        name="Name of the LAN, e.g. Winter LAN 2026",
        channel="Channel for suggestions, votes and ratings (default: this one)",
        ratings_public="Show who gave which rating (default: anonymous)",
        open_mode=OPEN_MODE_HELP,
        **OUTLINE_HELP,
    )
    async def lan_create(
        interaction: discord.Interaction,
        name: str,
        suggestions_end: str | None = None,
        lan_start: str | None = None,
        lan_end: str | None = None,
        slot_minutes: SlotMinutes | None = None,
        channel: discord.TextChannel | None = None,
        ratings_public: bool | None = None,
        open_mode: bool = False,
    ) -> None:
        require_admin(interaction)
        # Read the times before creating anything, so a typo doesn't leave a half-made LAN.
        times = parse_outline(None, suggestions_end, lan_start, lan_end)
        session = service.create_session(
            conn,
            interaction.guild_id,
            (channel or interaction.channel).id,
            name,
            config.ratings_public if ratings_public is None else ratings_public,
            int(time.time()),
        )
        if times or slot_minutes:
            try:
                session = service.set_outline(
                    conn, session, int(time.time()), config.slot_minutes,
                    slot_minutes=slot_minutes, **times,
                )
            except UserError:
                # Nothing refers to the LAN yet; remove it so the admin can simply retry.
                conn.execute("DELETE FROM sessions WHERE id = ?", (session.id,))
                raise
        session = service.set_open_mode(conn, session, open_mode, config.veto_threshold)
        embeds = [bot.outline_embed(session)]
        if service.slots(conn, session):
            embeds.append(bot.schedule_embed(session))
        saved = len(service.ideas(conn, session.guild_id))
        await interaction.response.send_message(**announcement(
            interaction, session,
            content=f"🖥️ **{session.name}** is open for suggestions in <#{session.channel_id}>!\n"
            "Suggest a game with `/suggest`, then vote with 👍 / 👎 under each one. "
            f"⛔ vetoes a game; everyone has {config.veto_limit} vetoes."
            + ("\n🔓 Open mode: you can also suggest games later, even while playing." if open_mode else "")
            + (f"\n💡 Games saved since the last LAN follow now: {saved}." if saved else ""),
            **bot.with_banner("suggest", may_attach(interaction), *embeds),
        ))
        await bot.tick()

    @lan.command(name="edit", description="Change the current LAN: name, times, time boxes, rating visibility or open mode")
    @app_commands.describe(
        name="New name of the LAN",
        ratings_public="Show who gave which rating",
        open_mode=OPEN_MODE_HELP,
        **OUTLINE_HELP,
    )
    async def lan_edit(
        interaction: discord.Interaction,
        name: str | None = None,
        suggestions_end: str | None = None,
        lan_start: str | None = None,
        lan_end: str | None = None,
        slot_minutes: SlotMinutes | None = None,
        ratings_public: bool | None = None,
        open_mode: bool | None = None,
    ) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        times = parse_outline(session, suggestions_end, lan_start, lan_end)
        if not times and not slot_minutes and ratings_public is None and open_mode is None and name is None:
            raise UserError("Give at least one thing to change. `/lan status` shows the current values.")
        old_name = session.name
        if name is not None:
            service.clean_lan_name(name)  # check before changing anything
        if times or slot_minutes:
            session = service.set_outline(
                conn, session, int(time.time()), config.slot_minutes, slot_minutes=slot_minutes, **times
            )
        if ratings_public is not None:
            session = service.set_ratings_public(conn, session, ratings_public)
        if open_mode is not None:
            session = service.set_open_mode(conn, session, open_mode, config.veto_threshold)
        if name is not None:
            session = service.rename_session(conn, session, name)
        embeds = [bot.outline_embed(session)]
        if (lan_start or lan_end or slot_minutes) and service.slots(conn, session):
            embeds.append(bot.schedule_embed(session))
        changes = []
        if name is not None:
            changes.append(f"renamed from {discord.utils.escape_markdown(old_name)}")
        if times or slot_minutes:
            changes.append("the outline")
        if ratings_public is not None:
            changes.append("ratings are now " + ("shown with names" if ratings_public else "anonymous"))
        if open_mode is not None:
            changes.append("open mode is now " + ("on: suggest games until the LAN ends" if open_mode else "off"))
        await interaction.response.send_message(
            f"✏️ Updated **{session.name}**: {', '.join(changes)}.", embeds=embeds
        )
        if open_mode is not None:
            await bot.refresh_open_votes(session)
        await bot.tick()

    @lan.command(name="plan", description="Close suggestions now and fill the game pool from the votes")
    async def lan_plan_now(interaction: discord.Interaction) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        parts = bot.enter_planning(session, may_attach(interaction))
        await interaction.response.send_message(**announcement(interaction, session, **parts))

    @lan.command(name="start", description="Start playing now; without time boxes, one is added per game and the end stays open")
    async def lan_start_now(interaction: discord.Interaction) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        parts = bot.enter_playing(session, may_attach(interaction), game_by_game=True)
        await interaction.response.send_message(**announcement(interaction, session, **parts))
        await bot.tick()

    @lan.command(name="end", description="End the LAN now and post the ratings summary")
    async def lan_end_now(interaction: discord.Interaction) -> None:
        require_admin(interaction)
        session, summary = bot.enter_ended(session_of(interaction), may_attach(interaction))
        posted = await interaction.response.send_message(**announcement(interaction, session, **summary))
        service.set_summary_message(conn, session, interaction.channel_id, posted.message_id)
        await bot.post_feedback(session)

    @lan.command(name="status", description="Show the current LAN and its phase")
    async def lan_status(interaction: discord.Interaction) -> None:
        session = session_of(interaction)
        games = conn.execute(
            "SELECT COUNT(*) FROM games WHERE session_id = ?", (session.id,)
        ).fetchone()[0]
        await interaction.response.send_message(
            embeds=[
                render.status(
                    session,
                    games,
                    len(service.pool(conn, session)),
                    len(service.slots(conn, session)),
                    bot.default_slot_minutes(session),
                ),
                bot.outline_embed(session),
            ],
            ephemeral=True,
        )

    @lan.command(name="feedback", description="Read the feedback on the last LAN (admins)")
    async def lan_feedback(interaction: discord.Interaction) -> None:
        require_admin(interaction)
        past = service.list_sessions(conn, interaction.guild_id)
        ended = [s for s in past if s.phase is Phase.ENDED]
        if not ended:
            raise UserError("No LAN has ended yet; feedback opens when one ends.")
        session = ended[0]
        await interaction.response.send_message(
            embed=render.feedback_report(
                session, service.feedback(conn, session), session.ratings_public, bot.names(session)
            ),
            ephemeral=True,
        )

    @lan.command(name="list", description="List the LANs on this server")
    async def lan_list(interaction: discord.Interaction) -> None:
        sessions = service.list_sessions(conn, interaction.guild_id)
        lines = [
            f"• **{render.esc(s.name)}**: {service.PHASE_LABEL[s.phase]}" for s in sessions
        ] or ["No LANs yet. Start one with `/lan create`."]
        await interaction.response.send_message(embed=discord.Embed(description=render.clip(lines)), ephemeral=True)

    bot.tree.add_command(lan)

    # --- suggestions ------------------------------------------------------

    def is_url(text: str) -> bool:
        return text.strip().casefold().startswith(("http://", "https://"))

    async def lookup(
        game: str | None, link: str | None, players: int | None = None, name: str | None = None,
        length: int | None = None,
    ) -> tuple[str | None, service.Details]:
        """The game's name and details, using Steam/GOG where a store link is involved.

        A pick from the game autocomplete carries only the store link, so the name
        comes from the store. A Steam or GOG link under `link` brings genres, modes
        and image along.
        """
        hit = None
        if game is not None and is_url(game):
            hit = await bot.stores.resolve(game) if bot.stores is not None else None
            if hit is None:
                raise UserError(
                    "I couldn't look that link up. Type the game's name instead, and put the link under `link`."
                )
            game = hit.title
        elif link and bot.stores is not None:
            hit = await bot.stores.resolve(link, name)  # None for other sites, which is fine
        details = service.Details(link=link or (hit.url if hit else None), max_players=players, play_minutes=length)
        if hit is not None:
            details = replace(details, genres=hit.genres, modes=hit.modes, image_url=hit.image_url)
        return game, details

    async def game_choices(
        session: service.Session | None, guild_id: int, current: str, skip: set[str] = frozenset(), label_taken: bool = True
    ) -> list[app_commands.Choice[str]]:
        """Known games of this server first, then matches from Steam and GOG."""
        names_here = (
            service.name_suggestions(conn, session, current, limit=50) if session
            else service.known_names(conn, guild_id, current, limit=50)
        )
        known = [
            (name, taken) for name, taken in names_here
            if service.normalize(name) not in skip
        ]
        result = [
            app_commands.Choice(name=f"{name} (already suggested)" if taken and label_taken else name, value=name)
            for name, taken in known[:15]
        ]
        typed = current.strip()
        if bot.stores is not None and len(typed) >= 3 and not is_url(typed):
            names = {service.normalize(name) for name, _ in known} | set(skip)
            for hit in await bot.stores.search(typed):
                if service.normalize(hit.title) not in names and len(hit.url) <= 100:
                    result.append(app_commands.Choice(name=f"🛒 {hit.store} · {hit.title}"[:100], value=hit.url))
        return result[:25]

    @bot.tree.command(name="suggest", description="Suggest a game for the LAN")
    @app_commands.describe(
        game="Name of the game, or pick a Steam/GOG match", link=LINK_HELP, players=PLAYERS_HELP,
        length=LENGTH_HELP,
    )
    @app_commands.guild_only()
    async def suggest(
        interaction: discord.Interaction, game: str, link: str | None = None, players: Players | None = None,
        length: Minutes | None = None,
    ) -> None:
        session = service.open_session(conn, interaction.guild_id)
        if session is not None:
            service.require_phase(session, *service.suggestion_phases(session))
        await interaction.response.defer(ephemeral=True)  # a store lookup can take a moment
        game, details = await lookup(game, link, players, length=length)
        if session is None:
            idea = service.add_idea(conn, interaction.guild_id, interaction.user.id, game, details)
            await interaction.followup.send(
                f"💡 Saved **{render.esc(idea.name)}** for the next LAN. Once it's open, the game is suggested there "
                "in your name. `/ideas list` shows all saved games.",
                ephemeral=True,
            )
            await bot.post_idea(interaction, idea, may_attach(interaction))
            return
        session = service.get_session(conn, session.id)  # the phase may have moved on meanwhile
        existing = service.find_game(conn, session, game)
        if existing is not None and existing.message_id and session.phase is Phase.SUGGEST:
            raise UserError(
                f"**{existing.name}** has already been suggested. Vote for it here: "
                f"{render.message_link(session, existing.message_id)}"
            )
        if existing is not None and session.open_mode and not existing.in_pool and session.phase is not Phase.SUGGEST:
            raise UserError(
                f"**{existing.name}** was suggested before, but isn't in the pool, e.g. because it was vetoed. "
                "An admin can add it with `/pool add`."
            )
        if existing is not None and session.open_mode and existing.message_id:
            state = "has already been played" if service.is_done(conn, existing) else "is already in the pool"
            raise UserError(f"**{existing.name}** {state}: {render.message_link(session, existing.message_id)}")
        new_game = service.suggest(conn, session, interaction.user.id, game, details)
        try:
            message = await bot.post_card(session, new_game)
        except discord.Forbidden as exc:
            raise UserError(f"I can't post in <#{session.channel_id}>. Check my permissions.") from exc
        await interaction.followup.send(f"Suggested **{new_game.name}**: {message.jump_url}", ephemeral=True)
        await bot.refresh_open_votes(service.get_session(conn, session.id))

    @suggest.autocomplete("game")
    async def suggest_autocomplete(interaction: discord.Interaction, current: str):  # noqa: ANN202
        return await game_choices(service.open_session(conn, interaction.guild_id), interaction.guild_id, current)

    async def link_choices(interaction: discord.Interaction, current: str):  # noqa: ANN202
        """Where to get the game typed in the `game` option: earlier link, Steam, GOG."""
        session = service.open_session(conn, interaction.guild_id)
        typed = current.strip()
        if typed.casefold().startswith(("http://", "https://")):
            return [app_commands.Choice(name=typed[:100], value=typed)] if len(typed) <= 100 else []
        name = str(getattr(interaction.namespace, "game", "") or "").strip()
        if is_url(name):  # a Steam/GOG pick brings its own link
            return []
        found: list[tuple[str, str]] = []
        game = service.find_game(conn, session, name) if name and session else None
        known = (game.link if game else None) or (
            service.earlier_details(conn, session, name).link if name and session else None
        )
        if known:
            found.append((f"Current: {render.store_name(known)} · {known}", known))
        if bot.stores is not None:
            for hit in await bot.stores.search(typed or name):
                found.append((f"{hit.store} · {hit.title}", hit.url))
        seen: set[str] = set()
        result = []
        for label, url in found:
            if url not in seen and len(url) <= 100:
                seen.add(url)
                result.append(app_commands.Choice(name=label[:100], value=url))
        return result[:25]

    suggest.autocomplete("link")(link_choices)

    game_group = app_commands.Group(
        name="game", description="Change or remove a game of this LAN, or see its history", guild_only=True
    )

    @game_group.command(name="edit", description="Rename a game or change its link, players or length (suggester or admins)")
    @app_commands.describe(
        game="A game of this LAN",
        name="New name",
        link="Where to get it. A Steam/GOG link also fills in genre, modes and image.",
        players=PLAYERS_HELP,
        length=LENGTH_HELP,
        remove_link="Remove the game's link",
        remove_players="Remove the number of players",
        remove_length="Remove the length; its time box then keeps the LAN's box length",
        refresh="Fill in genre, modes and image again from the game's Steam/GOG link",
    )
    async def game_edit(
        interaction: discord.Interaction,
        game: str,
        name: str | None = None,
        link: str | None = None,
        players: Players | None = None,
        length: Minutes | None = None,
        remove_link: bool = False,
        remove_players: bool = False,
        remove_length: bool = False,
        refresh: bool = False,
    ) -> None:
        session = session_of(interaction)
        await interaction.response.defer(ephemeral=True)  # a store lookup can take a moment
        # Check the right to edit before asking Steam or GOG anything.
        current = service.require_game_editor(conn, session, game, interaction.user.id, is_admin(interaction))
        if refresh and not link:
            link = current.link
            if not link:
                raise UserError("This game has no Steam or GOG link to look up. Give one under `link`.")
        _, details = await lookup(None, link, players, current.name, length)
        session = service.get_session(conn, session.id)  # the phase may have moved on meanwhile
        if refresh and not (details.genres or details.modes or details.image_url):
            raise UserError(
                "I couldn't get details from that link. Only Steam and GOG links work, and the stores "
                "may be unreachable right now; try again later."
            )
        changed = service.edit_game(
            conn, session, game, interaction.user.id, is_admin(interaction),
            new_name=name, details=details, remove_link=remove_link, remove_players=remove_players,
            remove_length=remove_length,
        )
        await bot.images.fetch(changed.image_url)
        summary = " · ".join(p for p in (render.get_it(changed), render.details_line(changed)) if p)
        await interaction.followup.send(f"✏️ **{changed.name}**" + (f": {summary}" if summary else ""), ephemeral=True)
        await bot.refresh_game(session, changed)

    @game_group.command(name="remove", description="Delete a game and its votes (who suggested it, or admins)")
    @app_commands.describe(game="A game of this LAN")
    async def game_remove(interaction: discord.Interaction, game: str) -> None:
        session = session_of(interaction)
        removed = service.remove_game(conn, session, game, interaction.user.id, is_admin(interaction))
        await interaction.response.send_message(f"🗑️ Removed **{removed.name}**.", ephemeral=True)
        await bot.forget_game(session, removed)

    @game_group.command(name="history", description="Show every time a game was played here, and how long it took")
    @app_commands.describe(game="A game played at this or an earlier LAN")
    async def game_history(interaction: discord.Interaction, game: str) -> None:
        name, plays = service.game_history(conn, interaction.guild_id, game, int(time.time()))
        await interaction.response.send_message(embed=render.game_history(name, plays), ephemeral=True)

    @game_history.autocomplete("game")
    async def played_games(interaction: discord.Interaction, current: str):  # noqa: ANN202
        return [
            app_commands.Choice(name=name, value=name)
            for name in service.played_names(conn, interaction.guild_id, current)
        ]

    async def lan_games(interaction: discord.Interaction, current: str):  # noqa: ANN202
        session = service.open_session(conn, interaction.guild_id)
        if session is None:
            return []
        return [
            app_commands.Choice(name=name, value=name)
            for name, taken in service.name_suggestions(conn, session, current, limit=200)
            if taken
        ][:25]

    game_edit.autocomplete("game")(lan_games)
    game_remove.autocomplete("game")(lan_games)
    game_edit.autocomplete("link")(link_choices)
    bot.tree.add_command(game_group)

    ideas = app_commands.Group(name="ideas", description="Games saved for the next LAN with /suggest", guild_only=True)

    @ideas.command(name="list", description="Show the games saved for the next LAN")
    async def ideas_list(interaction: discord.Interaction) -> None:
        saved = service.ideas(conn, interaction.guild_id)
        await interaction.response.send_message(
            embed=render.ideas(saved, service.names(conn, interaction.guild_id)), ephemeral=True
        )

    @ideas.command(name="remove", description="Remove a saved game (who suggested it, or admins)")
    @app_commands.describe(game="A game saved for the next LAN")
    async def ideas_remove(interaction: discord.Interaction, game: str) -> None:
        removed = service.remove_idea(conn, interaction.guild_id, game, interaction.user.id, is_admin(interaction))
        await interaction.response.send_message(f"🗑️ Removed **{render.esc(removed.name)}**.", ephemeral=True)
        await bot.forget_idea_card(removed)

    @ideas_remove.autocomplete("game")
    async def saved_games(interaction: discord.Interaction, current: str):  # noqa: ANN202
        return [
            app_commands.Choice(name=idea.name, value=idea.name)
            for idea in service.ideas(conn, interaction.guild_id)
            if service.normalize(current) in service.normalize(idea.name)
        ][:25]

    bot.tree.add_command(ideas)

    @bot.tree.command(name="games", description="List all games played on this server with ratings and notes, or all ever suggested")
    @app_commands.guild_only()
    @app_commands.describe(
        show="Games played, with ratings and notes, or all games ever suggested (default: played)",
        page="Which page, if there are several",
        for_everyone="Show the list to everyone (default: only you)",
    )
    async def games(
        interaction: discord.Interaction, show: GameList = "played", page: app_commands.Range[int, 1, 999] = 1,
        for_everyone: bool = False,
    ) -> None:
        now = int(time.time())
        if show == "suggested":
            pages = render.suggested_pages(service.all_suggested(conn, interaction.guild_id, now))
        else:
            pages = render.game_pages(service.all_played(conn, interaction.guild_id, now))
        await interaction.response.send_message(embed=pages[min(page, len(pages)) - 1], ephemeral=not for_everyone)

    @bot.tree.command(name="ranking", description="Show the suggested games, best first")
    @app_commands.guild_only()
    async def ranking(interaction: discord.Interaction) -> None:
        session = session_of(interaction)
        await interaction.response.send_message(
            embed=render.ranking(
                session,
                service.ranking(conn, session, config.veto_threshold),
                service.past_ratings(conn, session),
                service.past_lengths(conn, session),
            )
        )

    # --- pool -------------------------------------------------------------

    pool = app_commands.Group(name="pool", description="The games to vote on during the LAN", guild_only=True)

    @pool.command(name="show", description="Show the game pool")
    async def pool_show(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=bot.pool_embed(session_of(interaction)), ephemeral=True)

    @pool.command(name="add", description="Add any game to the pool, suggested or not (planning phase; open mode: any time)")
    @app_commands.describe(
        game="A suggested game, any other game, or a Steam/GOG match", link=LINK_HELP, players=PLAYERS_HELP,
        length=LENGTH_HELP,
    )
    async def pool_add(
        interaction: discord.Interaction, game: str, link: str | None = None, players: Players | None = None,
        length: Minutes | None = None,
    ) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        service.require_phase(session, *service.pool_phases(session))
        await interaction.response.defer(ephemeral=True)  # a store lookup can take a moment
        game, details = await lookup(game, link, players, length=length)
        session = service.get_session(conn, session.id)  # the phase may have moved on meanwhile
        added = service.pool_add(conn, session, interaction.user.id, game, config.pool_size, details)
        await interaction.followup.send(
            f"Added **{added.name}** to the pool.", embed=bot.pool_embed(session), ephemeral=True
        )
        await bot.refresh_open_votes(session)

    @pool.command(name="remove", description="Remove a game from the pool (planning phase; open mode: also while playing)")
    @app_commands.describe(game="A game in the pool")
    async def pool_remove(interaction: discord.Interaction, game: str) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        removed = service.pool_remove(conn, session, game)
        await interaction.response.send_message(
            f"Removed **{removed.name}** from the pool.", embed=bot.pool_embed(session), ephemeral=True
        )
        await bot.refresh_open_votes(session)

    def choices(names: list[str], current: str) -> list[app_commands.Choice[str]]:
        needle = current.casefold()
        return [app_commands.Choice(name=n, value=n) for n in names if needle in n.casefold()][:25]

    @pool_add.autocomplete("game")
    async def pool_add_autocomplete(interaction: discord.Interaction, current: str):  # noqa: ANN202
        session = service.open_session(conn, interaction.guild_id)
        if session is None:
            return []
        in_pool = {service.normalize(g.name) for g in service.pool(conn, session)}
        return await game_choices(session, session.guild_id, current, skip=in_pool, label_taken=False)

    pool_add.autocomplete("link")(link_choices)

    @pool_remove.autocomplete("game")
    async def pool_remove_autocomplete(interaction: discord.Interaction, current: str):  # noqa: ANN202
        session = service.open_session(conn, interaction.guild_id)
        if session is None:
            return []
        return choices([g.name for g in service.pool(conn, session)], current)

    bot.tree.add_command(pool)

    # --- slots ------------------------------------------------------------

    slot = app_commands.Group(name="slot", description="Time boxes for the games", guild_only=True)

    @slot.command(name="add", description="Add a time box for one game")
    @app_commands.describe(
        start="Start, e.g. 27.12. 14:00 or 2026-12-27 14:00",
        end="End, e.g. 17:00 (default: the LAN's time box length)",
    )
    async def slot_add(interaction: discord.Interaction, start: str, end: str | None = None) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        starts, ends = parse_range(start, end, bot.default_slot_minutes(session))
        added = service.add_slot(conn, session, starts, ends, int(time.time()))
        await interaction.response.send_message(
            f"Added a time box: {render.slot_range(added)}.", embed=bot.schedule_embed(session), ephemeral=True
        )

    @slot.command(name="edit", description="Move or resize a time box, e.g. when a game runs long")
    @app_commands.describe(
        number="The number shown in /slot list",
        start="New start, e.g. 27.12. 15:00 (keeps the length if no end is given)",
        end="New end, e.g. 17:30",
        shift_following="Move all later time boxes by the same amount (default: yes)",
    )
    async def slot_edit(
        interaction: discord.Interaction,
        number: app_commands.Range[int, 1, service.MAX_SLOTS],
        start: str | None = None,
        end: str | None = None,
        shift_following: bool = True,
    ) -> None:
        require_admin(interaction)
        if not start and not end:
            raise UserError("Give a new `start`, a new `end`, or both.")
        session = session_of(interaction)
        current = service.slots(conn, session)
        if not 1 <= number <= len(current):
            raise UserError(f"There is no time box #{number}.")
        old = current[number - 1]
        if start:
            starts, ends = parse_range(start, end, (old.ends_at - old.starts_at) // 60)
        else:
            old_start = datetime.fromtimestamp(old.starts_at, config.timezone)
            starts, ends = old.starts_at, int(parse_end(end, old_start).timestamp())
        service.edit_slot(conn, session, number, starts, ends, shift_following, int(time.time()))
        await interaction.response.send_message(
            f"Updated time box #{number}.", embed=bot.schedule_embed(session), ephemeral=True
        )

    @slot.command(name="next", description="Finish the running game early: rating and next vote now")
    async def slot_next(interaction: discord.Interaction) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        lead = config.vote_lead_minutes
        finished = service.finish_current(
            conn, session, int(time.time()), lead * 60, bot.default_slot_minutes(session)
        )
        await interaction.response.send_message(
            f"⏭️ The current game ends {render.ts(finished.ends_at, 'R')}; the next one starts "
            + ("when you use `/slot start`. " if session.game_by_game else "then. ")
            + "Rating and vote come now.",
            embed=bot.schedule_embed(session),
            ephemeral=True,
        )
        await bot.tick()

    @slot.command(name="stop", description="Game by game: the game is over now, so save how long it really took")
    @app_commands.describe(
        ended="When it ended, e.g. 22:15, if that was earlier (default: now)",
        number="The number shown in /slot list (default: the game started last)",
    )
    async def slot_stop(
        interaction: discord.Interaction,
        ended: str | None = None,
        number: app_commands.Range[int, 1, service.MAX_SLOTS] | None = None,
    ) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        ended_at = None
        if ended:
            started = [s for s in service.slots(conn, session) if s.resolved]
            if number:
                started = service.slots(conn, session)[number - 1:number]
            if started:  # else stop_game says that there's nothing to stop
                start = datetime.fromtimestamp(started[-1].starts_at, config.timezone)
                ended_at = int(parse_end(ended, start).timestamp())
        stopped = service.stop_game(conn, session, int(time.time()), number, ended_at)
        name = render.esc(service.get_game(conn, stopped.game_id).name)
        took = render.length_label((stopped.ends_at - stopped.starts_at) / 60)
        await interaction.response.send_message(
            f"⏹️ **{name}** ended {render.ts(stopped.ends_at, 't')}: played {took}.", ephemeral=True
        )
        if stopped.rating_message_id is not None:  # it shows the time played
            embed, view = bot.render_rating(session, stopped)
            await bot.edit_message(session, stopped.rating_message_id, embed=embed, view=view)
        await bot.tick()

    @slot.command(name="cancel", description="Stop the running game, e.g. for tech issues, and ask everyone what went wrong")
    @app_commands.describe(
        reason="What went wrong; shown to everyone, also when the game comes up at a later LAN",
        play_again="Put the game back in the votes for this LAN (default: no)",
    )
    async def slot_cancel(
        interaction: discord.Interaction,
        reason: app_commands.Range[str, 1, service.MAX_REASON_LENGTH] | None = None,
        play_again: bool = False,
    ) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        cancelled = service.cancel_game(
            conn, session, interaction.user.id, int(time.time()), config.vote_lead_minutes * 60,
            bot.default_slot_minutes(session), reason, play_again,
        )
        await interaction.response.send_message(
            "🛑 Cancelled. The next vote is open or comes now"
            + ("; start the next game with `/slot start`." if session.game_by_game else "."),
            ephemeral=True,
        )
        embed, view = bot.render_cancelled(session, cancelled)
        try:
            await post(session, **bot.tagged(
                session, await bot.can_tag(session), "🛑 The game was cancelled. What went wrong?", embed=embed, view=view
            ))
        finally:  # the game is cancelled either way, so the votes go on
            await bot.refresh_open_votes(session)
            await bot.tick()

    @slot.command(name="start", description="Game by game: start the vote's winner now, or a game you pick")
    @app_commands.describe(game="Start this game instead, whatever the votes say (default: the vote's winner)")
    async def slot_start(interaction: discord.Interaction, game: str | None = None) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        slot = service.start_next_game(conn, session, int(time.time()), bot.default_slot_minutes(session), game)
        chosen = service.get_game(conn, slot.chosen_game_id) if slot.chosen_game_id else None
        await interaction.response.send_message(
            f"▶️ **{render.esc(chosen.name)}** starts now." if chosen else "▶️ Vote closed, the game starts now.",
            ephemeral=True,
        )
        await bot.tick()

    slot_start.autocomplete("game")(lan_games)

    @slot.command(name="revote", description="Game by game: undo the start of the running game and vote again")
    async def slot_revote(interaction: discord.Interaction) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        game = service.reopen_vote(conn, session, int(time.time()))
        await interaction.response.send_message(**announcement(
            interaction, session,
            content=f"🔁 **{render.esc(game.name)}** doesn't start yet: we vote again. Everyone, please vote below; "
            "an admin then starts the game with `/slot start`.",
        ))
        await bot.tick()

    @slot.command(name="list", description="Show the schedule")
    async def slot_list(interaction: discord.Interaction) -> None:
        await interaction.response.send_message(embed=bot.schedule_embed(session_of(interaction)), ephemeral=True)

    @slot.command(name="remove", description="Remove a time box that hasn't started")
    @app_commands.describe(number="The number shown in /slot list")
    async def slot_remove(
        interaction: discord.Interaction, number: app_commands.Range[int, 1, service.MAX_SLOTS]
    ) -> None:
        require_admin(interaction)
        session = session_of(interaction)
        removed = service.remove_slot(conn, session, number)
        await interaction.response.send_message(
            f"Removed the time box {render.slot_range(removed)}.", embed=bot.schedule_embed(session), ephemeral=True
        )

    bot.tree.add_command(slot)

    # --- ratings ----------------------------------------------------------

    def open_or_latest(interaction: discord.Interaction) -> service.Session:
        """The open LAN, or else the last one, e.g. to rate missed games after it ended."""
        session = service.open_session(conn, interaction.guild_id)
        if session is None:
            past = service.list_sessions(conn, interaction.guild_id)
            if not past:
                raise UserError("No LANs yet.")
            session = past[0]
        return session

    @bot.tree.command(name="myvotes", description="See your own votes and ratings (only you see the answer)")
    @app_commands.guild_only()
    async def myvotes(interaction: discord.Interaction) -> None:
        session = open_or_latest(interaction)
        mine = service.my_votes(conn, session, interaction.user.id, config.veto_limit)
        await interaction.response.send_message(
            embed=render.my_votes(session, mine, config.veto_limit), ephemeral=True
        )

    @bot.tree.command(name="ratings", description="Show how the games played so far were rated")
    @app_commands.guild_only()
    async def ratings(interaction: discord.Interaction) -> None:
        session = open_or_latest(interaction)
        if session.phase in (Phase.SUGGEST, Phase.PLANNING):
            raise UserError(f"**{session.name}** hasn't started yet.")
        await interaction.response.send_message(
            embed=bot.ratings_embed(session),
            ephemeral=True,
        )
