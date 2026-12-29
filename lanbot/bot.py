"""The Discord client: button handlers and the scheduler for the playing phase."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import tasks

from . import render, service
from .components import ALL_DYNAMIC_ITEMS, CancelReasonModal, FeedbackModal, GameNoteModal
from .config import Config
from .service import PhaseChanged, Session, Slot, UserError
from .images import ImageCache
from .stores import StoreSearch

log = logging.getLogger(__name__)

TICK_SECONDS = 20
# After a LAN's channel can't be reached, leave that LAN alone for a while, so a
# deleted channel or missing permission doesn't cause a failed request every tick.
UNREACHABLE_PAUSE_SECONDS = 600
# How many saved ideas a new LAN takes over per scheduler round.
IDEAS_PER_ROUND = 10
# Announcements that follow each other this closely (e.g. "rate this game", then "vote for the
# next one") tag everyone only once.
TAG_PAUSE_SECONDS = 60
# Pictures for phase changes, drawn by assets/build_banners.py.
BANNERS = Path(__file__).parent / "banners"


class LanBot(discord.Client):
    def __init__(self, config: Config, conn: sqlite3.Connection) -> None:
        super().__init__(
            intents=discord.Intents.default(),
            # Names in messages never ping anyone. Only `tagged` allows @everyone, per message.
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.config = config
        self.conn = conn
        self.stores = StoreSearch() if config.store_lookup else None
        self.images = ImageCache(Path(config.db_path).parent / "images")
        self.tree = app_commands.CommandTree(self)
        self._started = False
        self._tick_lock = asyncio.Lock()
        self._unreachable_until: dict[int, float] = {}  # session id -> time
        self._tagged_at: dict[int, float] = {}  # session id -> time
        self.tree.on_error = self.on_app_command_error
        self.tree.interaction_check = self.remember_name

    async def setup_hook(self) -> None:
        from .commands import register  # avoids an import cycle

        self.add_dynamic_items(*ALL_DYNAMIC_ITEMS)
        register(self)
        if self.config.guild_id:
            guild = discord.Object(id=self.config.guild_id)
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            # Remove commands registered globally by an earlier start without
            # GUILD_ID; otherwise each command shows up twice in that server.
            self.tree.clear_commands(guild=None)
            await self.tree.sync()
        else:
            await self.tree.sync()
        self.scheduler.start()

    async def close(self) -> None:
        if self.stores is not None:
            await self.stores.close()
        await self.images.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Logged in as %s in %d server(s)", self.user, len(self.guilds))
        if self._started:
            return  # on_ready also fires after reconnects
        self._started = True
        if not self.config.guild_id:
            await self.remove_guild_commands()
        try:
            await self.fill_in_names()
        except Exception:
            log.exception("Couldn't look up player names")
        await self.update_old_cards()

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        """Removed from a server: end its open LAN, which can't post anything any more."""
        session = service.open_session(self.conn, guild.id)
        if session is not None:
            try:
                service.end_session(self.conn, session, int(time.time()))
                log.info("Ended LAN %r: the bot was removed from its server", session.name)
            except PhaseChanged:
                pass

    async def remove_guild_commands(self) -> None:
        """Drop commands an earlier start with GUILD_ID registered for one server.

        Without GUILD_ID the commands are global; old server-only copies would
        make each command show up twice there.
        """
        for guild in self.guilds:
            try:
                if await self.tree.fetch_commands(guild=guild):
                    await self.tree.sync(guild=guild)  # the tree has none for this server
                    log.info("Removed the server-only commands of %s", guild.name)
            except discord.HTTPException as exc:
                log.warning("Couldn't check the commands of %s: %s", guild.name, exc)

    # --- player names -----------------------------------------------------
    # Cards name players as plain text, since Discord's mobile app shows mentions
    # of members it hasn't loaded as raw IDs.

    async def remember_name(self, interaction: discord.Interaction) -> bool:
        """Save the name of whoever uses a command or button. Never blocks the interaction."""
        if interaction.guild_id and interaction.user:
            try:
                service.remember_name(
                    self.conn, interaction.guild_id, interaction.user.id, interaction.user.display_name
                )
            except Exception:
                log.exception("Couldn't save a player's name")
        return True

    def names(self, session: Session) -> render.Names:
        return service.names(self.conn, session.guild_id)

    async def fill_in_names(self) -> None:
        """Look up the names of players in recent LANs who haven't used the bot since names were saved."""
        found = 0
        for session in service.recent_sessions(self.conn, int(time.time()) - self.feedback_seconds):
            guild = self.get_guild(session.guild_id)
            if guild is None:
                continue
            for user_id in service.unnamed_players(self.conn, session):
                member = guild.get_member(user_id)
                if member is None:
                    try:
                        member = await guild.fetch_member(user_id)
                    except discord.NotFound:
                        continue  # left the server: stays a mention
                    except discord.HTTPException as exc:
                        log.warning("Couldn't look up players of %s: %s", guild.name, exc)
                        break
                service.remember_name(self.conn, guild.id, user_id, member.display_name)
                found += 1
        if found:
            log.info("Looked up %d player name(s)", found)

    # --- errors -----------------------------------------------------------

    @staticmethod
    async def reply_error(interaction: discord.Interaction, message: str) -> None:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        original = getattr(error, "original", error)
        if isinstance(original, UserError):
            await self.reply_error(interaction, str(original))
            return
        log.error("Command failed", exc_info=original)
        await self.reply_error(interaction, "Something went wrong. Check the bot's logs.")

    def session_for(self, interaction: discord.Interaction, session_id: int) -> Session:
        session = service.get_session(self.conn, session_id)
        if session.guild_id != interaction.guild_id:
            raise UserError("This button doesn't belong to this server.")
        return session

    async def _button(self, interaction: discord.Interaction, handler) -> None:  # noqa: ANN001
        await self.remember_name(interaction)
        try:
            await handler()
        except UserError as exc:
            await self.reply_error(interaction, str(exc))
        except Exception:
            log.exception("Button failed")
            await self.reply_error(interaction, "Something went wrong. Check the bot's logs.")

    # --- buttons ----------------------------------------------------------

    async def handle_suggestion_vote(
        self, interaction: discord.Interaction, game_id: int, kind: str
    ) -> None:
        async def run() -> None:
            game = service.get_game(self.conn, game_id)
            if game is None:
                raise UserError("That game no longer exists.")
            session = self.session_for(interaction, game.session_id)
            confirmation = service.cast_vote(
                self.conn, game, interaction.user.id, kind, self.config.veto_limit
            )
            attach = interaction.app_permissions.attach_files
            embed, view = self.render_suggestion(session, game, attach)
            await interaction.response.edit_message(
                embed=embed, view=view, **self.keep_image(game, interaction.message, attach)
            )
            service.mark_card_current(self.conn, game.id)
            await interaction.followup.send(confirmation, ephemeral=True)

        await self._button(interaction, run)

    async def handle_slot_vote(
        self, interaction: discord.Interaction, slot_id: int, game_id: int
    ) -> None:
        async def run() -> None:
            slot = service.get_slot(self.conn, slot_id)
            if slot is None:
                raise UserError("This vote no longer exists.")
            session = self.session_for(interaction, slot.session_id)
            confirmation = service.cast_slot_vote(self.conn, slot_id, interaction.user.id, game_id)
            embed, view = self.render_open_vote(session, slot)
            await interaction.response.edit_message(embed=embed, view=view)
            await interaction.followup.send(confirmation, ephemeral=True)

        await self._button(interaction, run)

    async def _rating_button(self, interaction: discord.Interaction, slot_id: int, save) -> None:  # noqa: ANN001
        """A button on a rating message: `save(slot_id, user_id, now, feedback_seconds)` stores
        the click and returns the confirmation; then the message is redrawn."""

        async def run() -> None:
            slot = service.get_slot(self.conn, slot_id)
            if slot is None:
                raise UserError("There is nothing to rate here.")
            session = self.session_for(interaction, slot.session_id)
            confirmation = save(slot_id, interaction.user.id, int(time.time()), self.feedback_seconds)
            embed, view = self.render_rating(session, slot)
            await interaction.response.edit_message(embed=embed, view=view)
            await interaction.followup.send(confirmation, ephemeral=True)
            await self.refresh_summary(session)

        await self._button(interaction, run)

    async def handle_rating(self, interaction: discord.Interaction, slot_id: int, stars: int) -> None:
        await self._rating_button(
            interaction, slot_id, lambda slot, user, now, window: service.rate(self.conn, slot, user, stars, now, window)
        )

    async def handle_length_vote(self, interaction: discord.Interaction, slot_id: int, verdict: str) -> None:
        await self._rating_button(
            interaction, slot_id,
            lambda slot, user, now, window: service.vote_length(self.conn, slot, user, verdict, now, window),
        )

    @property
    def feedback_seconds(self) -> int:
        return self.config.feedback_days * 86400

    async def handle_lan_rating(self, interaction: discord.Interaction, session_id: int, stars: int) -> None:
        async def run() -> None:
            session = self.session_for(interaction, session_id)
            confirmation = service.rate_lan(
                self.conn, session, interaction.user.id, stars, int(time.time()), self.feedback_seconds
            )
            embed, view = self.render_feedback(session)
            await interaction.response.edit_message(embed=embed, view=view)
            await interaction.followup.send(confirmation, ephemeral=True)

        await self._button(interaction, run)

    async def handle_feedback_button(self, interaction: discord.Interaction, session_id: int) -> None:
        async def run() -> None:
            session = self.session_for(interaction, session_id)
            # Check before opening the form, so nobody writes text that can't be saved.
            service.require_feedback_open(session, int(time.time()), self.feedback_seconds)
            await interaction.response.send_modal(
                FeedbackModal(
                    session.id,
                    service.own_comment(self.conn, session, interaction.user.id),
                    service.MAX_COMMENT_LENGTH,
                )
            )

        await self._button(interaction, run)

    async def handle_feedback_text(self, interaction: discord.Interaction, session_id: int, text: str) -> None:
        async def run() -> None:
            session = self.session_for(interaction, session_id)
            confirmation = service.comment_lan(
                self.conn, session, interaction.user.id, text, int(time.time()), self.feedback_seconds
            )
            await interaction.response.send_message(confirmation, ephemeral=True)
            # Update the counts on the feedback message the form was opened from.
            if interaction.message is not None:
                embed, view = self.render_feedback(session)
                try:
                    await interaction.message.edit(embed=embed, view=view)
                except discord.HTTPException:
                    log.warning("Couldn't update the feedback message of LAN %r", session.name)

        await self._button(interaction, run)

    async def handle_note_button(self, interaction: discord.Interaction, slot_id: int) -> None:
        async def run() -> None:
            slot = service.require_notes_open(self.conn, slot_id, int(time.time()), self.feedback_seconds)
            self.session_for(interaction, slot.session_id)
            own = dict(service.notes(self.conn, slot)).get(interaction.user.id, "")
            await interaction.response.send_modal(GameNoteModal(slot.id, own, service.MAX_NOTE_LENGTH))

        await self._button(interaction, run)

    async def handle_note_text(self, interaction: discord.Interaction, slot_id: int, text: str) -> None:
        async def run() -> None:
            now = int(time.time())
            slot = service.require_notes_open(self.conn, slot_id, now, self.feedback_seconds)
            session = self.session_for(interaction, slot.session_id)
            confirmation = service.give_note(
                self.conn, slot.id, interaction.user.id, text, now, self.feedback_seconds
            )
            await interaction.response.send_message(confirmation, ephemeral=True)
            if interaction.message is not None:
                embed, view = self.render_rating(session, slot)
                try:
                    await interaction.message.edit(embed=embed, view=view)
                except discord.HTTPException:
                    log.warning("Couldn't update a rating message in LAN %r", session.name)
            await self.refresh_summary(session)

        await self._button(interaction, run)

    async def handle_reason_button(self, interaction: discord.Interaction, slot_id: int) -> None:
        async def run() -> None:
            slot = service.require_reasons_open(self.conn, slot_id, int(time.time()), self.feedback_seconds)
            self.session_for(interaction, slot.session_id)
            own = dict(service.cancel_reasons(self.conn, slot)).get(interaction.user.id, "")
            await interaction.response.send_modal(CancelReasonModal(slot.id, own, service.MAX_REASON_LENGTH))

        await self._button(interaction, run)

    async def handle_reason_text(self, interaction: discord.Interaction, slot_id: int, text: str) -> None:
        async def run() -> None:
            now = int(time.time())
            slot = service.require_reasons_open(self.conn, slot_id, now, self.feedback_seconds)
            session = self.session_for(interaction, slot.session_id)
            confirmation = service.give_reason(
                self.conn, slot.id, interaction.user.id, text, now, self.feedback_seconds
            )
            await interaction.response.send_message(confirmation, ephemeral=True)
            if interaction.message is not None:
                embed, view = self.render_cancelled(session, slot)
                try:
                    await interaction.message.edit(embed=embed, view=view)
                except discord.HTTPException:
                    log.warning("Couldn't update the message of a cancelled game in LAN %r", session.name)

        await self._button(interaction, run)

    # --- rendering helpers ------------------------------------------------

    def render_cancelled(self, session: Session, slot: Slot):  # noqa: ANN201
        game = service.get_game(self.conn, slot.game_id)
        return render.cancelled(
            game, slot, service.cancel_reasons(self.conn, slot), session.ratings_public, self.names(session),
            play_again=not service.is_done(self.conn, game),
        )

    def render_suggestion(self, session: Session, game: service.Game, attach: bool = False):  # noqa: ANN201
        tally = service.tally(self.conn, game.id)
        return render.suggestion(
            game,
            tally,
            vetoed=tally.veto >= self.config.veto_threshold,
            voting_open=session.phase is service.Phase.SUGGEST,
            earlier=service.earlier_feedback(self.conn, session, game.name, int(time.time())),
            image=self.image_ref(game, attach),
            voters=service.voters(self.conn, game.id),
            names=self.names(session),
            lengths=service.past_lengths(self.conn, session).get(service.normalize(game.name)),
        )

    async def permissions_in(self, session: Session) -> discord.Permissions:
        """What the bot may do in the LAN's channel."""
        channel = await self.channel_for(session)
        guild = getattr(channel, "guild", None)
        return channel.permissions_for(guild.me) if guild else discord.Permissions.none()

    # --- tagging everyone -------------------------------------------------

    async def can_tag(self, session: Session) -> bool:
        return (await self.permissions_in(session)).mention_everyone

    def tagged(self, session: Session, allowed: bool, intro: str = "", **parts) -> dict:  # noqa: ANN003
        """Message parts for an announcement, with @everyone added so that nobody misses it.

        `allowed`: whether the bot has the permission; without it the tag would be dead text.
        `intro`: text for a message that only has an embed, since phone notifications show the text.
        """
        now = time.time()
        if not self.config.tag_everyone or not allowed or now - self._tagged_at.get(session.id, 0) < TAG_PAUSE_SECONDS:
            return parts
        self._tagged_at[session.id] = now
        return {
            **parts,
            "content": f"{parts.get('content') or intro}\n@everyone",
            "allowed_mentions": discord.AllowedMentions(everyone=True, users=False, roles=False, replied_user=False),
        }

    # --- game images ------------------------------------------------------
    # A cached image is sent along as an attachment and shown with attachment://.
    # Without a cached copy, or without the Attach Files permission, the store's
    # image link is used directly.

    async def can_attach(self, session: Session) -> bool:
        return (await self.permissions_in(session)).attach_files

    def image_ref(self, game: service.Game | service.Details, attach: bool) -> str | None:
        path = self.images.cached(game.image_url) if attach else None
        return f"attachment://{path.name}" if path else game.image_url

    def image_files(self, game: service.Game | service.Details, attach: bool) -> list[discord.File]:
        path = self.images.cached(game.image_url) if attach else None
        return [discord.File(path, filename=path.name)] if path else []

    def keep_image(self, game: service.Game, message: discord.Message | None, attach: bool) -> dict:
        """Upload the image again only if the message doesn't have it yet."""
        files = self.image_files(game, attach)
        if message is not None and [a.filename for a in message.attachments] == [f.filename for f in files]:
            return {}
        return {"attachments": files}

    # --- banners ----------------------------------------------------------
    # Always sent as attachments; without the Attach Files permission a message
    # goes out without its banner.

    def with_banner(self, name: str, attach: bool, *embeds: discord.Embed) -> dict:
        """Message parts: the embeds, below the banner if it can be attached."""
        if not attach:
            return {"embeds": list(embeds), "files": []}
        file = discord.File(BANNERS / f"{name}.png")
        return {"embeds": [render.banner(file.uri), *embeds], "files": [file]}

    def start_message(self, game: service.Game | None, attach: bool, first: bool) -> dict:
        """Message parts for a time box that starts: the game's picture, below a welcome if it's the LAN's first."""
        card = render.now_playing(game, self.image_ref(game, attach)) if game else None
        files = self.image_files(game, attach) if game else []
        embeds = [card] if card else []
        if first:
            parts = self.with_banner("welcome", attach, *embeds)
        elif game and not game.image_url:
            parts = self.with_banner("game", attach, *embeds)
        else:
            parts = {"embeds": embeds, "files": []}
        return {"embeds": parts["embeds"], "files": parts["files"] + files}

    def render_open_vote(self, session: Session, slot: Slot):  # noqa: ANN201
        return render.slot_vote(
            self.slot_number(session, slot),
            slot,
            service.candidates(self.conn, session),
            service.slot_vote_counts(self.conn, slot),
            service.past_ratings(self.conn, session),
            past_lengths=service.past_lengths(self.conn, session),
            open_mode=session.open_mode,
            by_hand=session.game_by_game,
        )

    def render_rating(self, session: Session, slot: Slot):  # noqa: ANN201
        game = service.get_game(self.conn, slot.game_id)
        return render.rating(
            self.slot_number(session, slot),
            game,
            service.rating_summary(self.conn, slot),
            session.ratings_public,
            slot,
            self.names(session),
            service.length_votes(self.conn, slot),
            service.notes(self.conn, slot),
        )

    def render_feedback(self, session: Session):  # noqa: ANN201
        return render.feedback_prompt(
            session,
            service.feedback(self.conn, session),
            service.feedback_closes_at(session, self.feedback_seconds),
            session.ratings_public,
            self.names(session),
        )

    def default_slot_minutes(self, session: Session) -> int:
        return session.slot_minutes or self.config.slot_minutes

    def pool_embed(self, session: Session) -> discord.Embed:
        games = service.pool(self.conn, session)
        scores = {g.id: service.tally(self.conn, g.id) for g in games}
        return render.pool(
            session, games, scores, None if session.open_mode else self.config.pool_size,
            service.past_ratings(self.conn, session),
            service.past_lengths(self.conn, session),
        )

    def schedule_embed(self, session: Session) -> discord.Embed:
        games = {
            g.id: g
            for g in map(service.Game.from_row, self.conn.execute(
                "SELECT * FROM games WHERE session_id = ?", (session.id,)
            ))
        }
        return render.schedule(session, service.slots(self.conn, session), games)

    def outline_embed(self, session: Session) -> discord.Embed:
        return render.outline(session, self.config.vote_lead_minutes)

    # --- phase changes (by command or by the outline) ---------------------

    def enter_planning(self, session: Session, attach: bool) -> dict:
        session = service.close_suggestions(
            self.conn, session, self.config.veto_threshold, self.config.pool_size
        )
        until = (
            f" until the LAN starts {render.ts(session.lan_start, 'R')}" if session.lan_start else ""
        )
        if session.open_mode:
            intro = (
                f"📋 Planning phase for **{session.name}**{until}.\n"
                "The suggested games are in the pool, except vetoed ones. Suggestions stay open: "
                "a game you add with `/suggest` goes straight into the pool. "
            )
        else:
            intro = (
                f"📋 Suggestions for **{session.name}** are closed. Planning phase{until}.\n"
                "The pool was filled from the votes. "
            )
        return {
            "content": (
                f"{intro}Admins can add any game with `/pool add`, "
                "suggested or not, remove games with `/pool remove`, and adjust the time boxes "
                "with `/slot edit`."
            ),
            **self.with_banner("planning", attach, self.pool_embed(session)),
        }

    def enter_playing(self, session: Session, attach: bool, game_by_game: bool = False) -> dict:
        """`game_by_game`: without any time boxes, start anyway and add one per game."""
        if game_by_game and not service.slots(self.conn, session):
            session = service.start_game_by_game(
                self.conn, session, int(time.time()), self.default_slot_minutes(session)
            )
        else:
            session = service.start_playing(self.conn, session)
        note = ""
        if session.game_by_game:
            end = f"it ends {render.ts(session.lan_end)}" if session.lan_end else "an admin ends it with `/lan end`"
            note = (
                f"\nThere's no fixed schedule: we go game by game until {end}. "
                "The vote is open now; once everyone has voted, an admin starts the game with `/slot start`."
            )
        # If the first time box starts right away, its welcome banner follows at once.
        waiting = session.game_by_game or service.slots(self.conn, session)[0].starts_at > time.time()
        return {
            "content": (
                f"🚀 **{session.name}** is starting! Near the end of each time box I'll ask you "
                "to rate the current game, then open the vote for the next one. "
                "No game is played twice."
                + ("\nYou can still add games to the votes with `/suggest`." if session.open_mode else "")
                + note
            ),
            **self.with_banner("ready", attach and waiting, self.schedule_embed(session)),
        }

    def enter_ended(self, session: Session, attach: bool) -> tuple[Session, dict]:
        """End the LAN. Returns the summary to post; post_feedback follows it."""
        session = service.end_session(self.conn, session, int(time.time()))
        return session, {
            "content": f"🏁 **{session.name}** is over. Thanks for playing!",
            **self.with_banner("ended", attach, self.ratings_embed(session)),
        }

    def ratings_embed(self, session: Session) -> discord.Embed:
        return render.ratings(
            session, service.played(self.conn, session), f"Ratings for {session.name}",
            service.note_counts(self.conn, session),
        )

    async def refresh_summary(self, session: Session) -> None:
        """Show new ratings and notes on the summary posted when the LAN ended."""
        if session.summary_message_id is None:
            return
        try:
            channel = self.get_partial_messageable(session.summary_channel_id)
            message = await channel.fetch_message(session.summary_message_id)
            # The banner is only there if it could be attached; its file stays with the message.
            banner = [render.banner("attachment://ended.png")] if len(message.embeds) > 1 else []
            await message.edit(embeds=[*banner, self.ratings_embed(session)])
        except discord.HTTPException:
            log.warning("Couldn't update the summary of LAN %r", session.name)

    async def post_feedback(self, session: Session) -> None:
        channel = await self.channel_for(session)
        if channel is None:
            return
        embed, view = self.render_feedback(session)
        message = await channel.send(embed=embed, view=view)
        service.set_feedback_message(self.conn, session, message.id)

    def slot_number(self, session: Session, slot: Slot) -> int:
        ids = [s.id for s in service.slots(self.conn, session)]
        return ids.index(slot.id) + 1

    async def channel_for(self, session: Session) -> discord.abc.Messageable | None:
        channel = self.get_channel(session.channel_id)
        if channel is None:
            try:
                channel = await self.fetch_channel(session.channel_id)
            except discord.HTTPException:
                log.warning("Can't reach channel %s of LAN %r", session.channel_id, session.name)
                self.pause(session)
                return None
        return channel

    def pause(self, session: Session) -> None:
        """Leave a LAN alone for a while after its channel failed us."""
        self._unreachable_until[session.id] = time.time() + UNREACHABLE_PAUSE_SECONDS

    async def refresh_game(self, session: Session, game: service.Game) -> None:
        """Show a changed game on its suggestion card and in an open live vote."""
        await self.redraw_card(session, game)
        await self.refresh_open_votes(session)

    async def redraw_card(self, session: Session, game: service.Game) -> bool:
        if not game.message_id:
            return False
        attach = await self.can_attach(session)
        embed, view = self.render_suggestion(session, game, attach)
        done = await self.edit_message(
            session, game.message_id, embed=embed, view=view, attachments=self.image_files(game, attach)
        )
        if done:
            service.mark_card_current(self.conn, game.id)
        return done

    async def update_old_cards(self) -> None:
        """Redraw cards of open LANs that still show an older layout (once per layout change)."""
        cards = service.outdated_cards(self.conn)
        for session, game in cards:
            try:
                await self.redraw_card(session, game)
            except Exception:
                log.exception("Couldn't redraw the card of %r", game.name)
        if cards:
            log.info("Redrew %d suggestion card(s) with the current layout", len(cards))

    async def forget_game(self, session: Session, game: service.Game) -> None:
        """Take a removed game's card down and drop it from an open live vote."""
        if game.message_id:
            channel = await self.channel_for(session)
            if channel is not None:
                try:
                    await channel.get_partial_message(game.message_id).delete()
                except discord.HTTPException:
                    log.warning("Couldn't delete the card of %r in LAN %r", game.name, session.name)
        await self.refresh_open_votes(session)

    async def refresh_open_votes(self, session: Session) -> None:
        if session.phase is not service.Phase.PLAYING:
            return
        for slot in service.slots(self.conn, session):
            if slot.vote_open:
                embed, view = self.render_open_vote(session, slot)
                await self.edit_message(session, slot.vote_message_id, embed=embed, view=view)

    async def edit_message(self, session: Session, message_id: int, **kwargs) -> bool:  # noqa: ANN003
        channel = await self.channel_for(session)
        if channel is None:
            return False
        try:
            await channel.get_partial_message(message_id).edit(**kwargs)
        except discord.HTTPException:
            log.warning("Couldn't edit message %s in LAN %r", message_id, session.name)
            return False
        return True

    # --- scheduler --------------------------------------------------------

    @tasks.loop(seconds=TICK_SECONDS)
    async def scheduler(self) -> None:
        await self.tick()

    @scheduler.before_loop
    async def before_scheduler(self) -> None:
        await self.wait_until_ready()

    async def tick(self) -> None:
        """One scheduler round. Never runs twice at once, and never raises.

        Commands call it too, right after a change; the lock keeps such a call
        and the timed loop from both acting on the same time box.
        """
        async with self._tick_lock:
            try:
                ids = [r["id"] for r in self.conn.execute("SELECT id FROM sessions WHERE phase != 'ended'")]
                ids += service.awaiting_feedback(self.conn, int(time.time()), self.feedback_seconds)
            except Exception:
                log.exception("Scheduler couldn't read the LANs")
                return
            for session_id in ids:
                if time.time() < self._unreachable_until.get(session_id, 0):
                    continue
                session = None
                try:
                    # Read fresh: commands may have changed it while earlier LANs were handled.
                    session = service.get_session(self.conn, session_id)
                    now = int(time.time())
                    if session.phase is service.Phase.ENDED:
                        await self.follow_feedback(session, now)
                        continue
                    session = await self.follow_outline(session, now)
                    if session.phase is service.Phase.PLAYING:
                        await self.run_session(session, now)
                        await self.remind_of_end(session, now)
                    elif session.phase is service.Phase.SUGGEST:
                        await self.take_ideas(session)
                except (discord.Forbidden, discord.NotFound) as exc:
                    log.warning("LAN %s can't post right now (%s); trying again later", session_id, exc)
                    self._unreachable_until[session_id] = time.time() + UNREACHABLE_PAUSE_SECONDS
                except Exception:
                    log.exception("Scheduler failed for LAN %r", session.name if session else session_id)

    async def follow_feedback(self, session: Session, now: int) -> None:
        """After the LAN: remind players a day before feedback closes, and say goodbye once it has.
        At night both wait until the morning, since nothing about them is urgent."""
        if service.is_night(now, self.config.timezone):
            return
        notice = service.due_feedback_notice(session, now, self.feedback_seconds)
        channel = await self.channel_for(session) if notice else None
        if channel is None:
            return
        if notice == "remind":
            closes = service.feedback_closes_at(session, self.feedback_seconds)
            parts = {"content": render.feedback_reminder(session, closes), "embed": self.ratings_embed(session)}
        else:
            parts = {"content": render.goodbye(
                session, service.played(self.conn, session), service.feedback(self.conn, session),
                service.open_session(self.conn, session.guild_id),
            )}
        await channel.send(**self.tagged(session, await self.can_tag(session), **parts))
        service.mark_feedback_notice(self.conn, session, notice)

    async def follow_outline(self, session: Session, now: int) -> Session:
        """Switch phases when the outline's times are reached, and announce it."""
        change = service.due_phase_change(
            session,
            service.slots(self.conn, session),
            now,
            self.config.vote_lead_minutes * 60,
            self.config.rating_grace_minutes * 60,
        )
        if change is None:
            return session
        channel = await self.channel_for(session)
        if channel is None:
            return session
        attach = await self.can_attach(session)
        can_tag = await self.can_tag(session)
        try:
            if change == "plan":
                await channel.send(**self.tagged(session, can_tag, **self.enter_planning(session, attach)))
            elif change == "start":
                await self.start_on_time(session, channel, attach)
            elif change == "end":
                session, summary = self.enter_ended(session, attach)
                try:
                    message = await channel.send(**self.tagged(session, can_tag, **summary))
                    service.set_summary_message(self.conn, session, session.channel_id, message.id)
                finally:
                    await self.post_feedback(session)  # even if the summary couldn't be sent
        except PhaseChanged:
            pass  # an admin was quicker; nothing left to announce
        return service.get_session(self.conn, session.id)

    async def post_card(self, session: Session, game: service.Game) -> discord.Message:
        """Post a new suggestion's card. Without a card nobody could vote on it, so if that fails
        the suggestion is undone."""
        try:
            await self.images.fetch(game.image_url)
            channel = await self.channel_for(session)
            if channel is None:
                raise UserError(f"I can't post in <#{session.channel_id}>. Check my permissions.")
            attach = await self.can_attach(session)
            embed, view = self.render_suggestion(session, game, attach)
            message = await channel.send(embed=embed, view=view, files=self.image_files(game, attach))
        except Exception:
            service.delete_game(self.conn, game)
            raise
        service.set_game_message(self.conn, game.id, message.id)
        return message

    async def post_idea(self, interaction: discord.Interaction, idea: service.Idea, attach: bool) -> None:
        """Show everyone in this channel a game that was saved for the next LAN."""
        guild_id = interaction.guild_id
        await self.images.fetch(idea.details.image_url)
        embed = render.idea_card(
            idea, service.idea_feedback(self.conn, guild_id, idea.name, int(time.time())),
            self.image_ref(idea.details, attach), service.names(self.conn, guild_id),
        )
        try:
            # As an answer to the command, so it also works where the bot itself can't post.
            message = await interaction.followup.send(
                embed=embed, files=self.image_files(idea.details, attach), ephemeral=False, wait=True
            )
        except discord.HTTPException:
            log.warning("Couldn't post the card of idea %d", idea.id)  # it's saved all the same
        else:
            service.set_idea_message(self.conn, idea, interaction.channel_id, message.id)

    async def forget_idea_card(self, idea: service.Idea) -> None:
        if idea.message_id is None:
            return
        try:
            await self.get_partial_messageable(idea.channel_id).get_partial_message(idea.message_id).delete()
        except discord.HTTPException:
            log.warning("Couldn't delete the card of idea %d", idea.id)

    async def take_ideas(self, session: Session) -> None:
        """Suggest the games saved while no LAN was open, in the name of who saved them.
        A few per round, so that other LANs don't have to wait."""
        posted = 0
        for idea in service.ideas(self.conn, session.guild_id):
            session = service.get_session(self.conn, session.id)  # it may move on while cards are posted
            if session.phase is not service.Phase.SUGGEST or posted >= IDEAS_PER_ROUND:
                return
            if service.find_game(self.conn, session, idea.name) is None:
                try:
                    game = service.suggest(self.conn, session, idea.suggested_by, idea.name, idea.details)
                except UserError:
                    continue  # that player's or the LAN's limit is reached: keep it for another LAN
                try:
                    await self.post_card(session, game)
                except (discord.Forbidden, discord.NotFound):
                    raise  # the channel can't be used: the scheduler tries again later
                except discord.HTTPException:
                    log.warning("Couldn't post the card of idea %d in LAN %r", idea.id, session.name)
                    continue
                posted += 1
            service.forget_idea(self.conn, idea)

    async def remind_of_end(self, session: Session, now: int) -> None:
        all_slots = service.slots(self.conn, session)
        slot = service.due_reminder(all_slots, now, self.config.end_reminder_minutes * 60)
        channel = await self.channel_for(session) if slot else None
        if channel is None:
            return
        vote = next((s.vote_message_id for s in all_slots if s.vote_open), None)
        text = render.end_reminder(session, slot, service.get_game(self.conn, slot.game_id), vote)
        await channel.send(**self.tagged(session, await self.can_tag(session), content=text))
        service.mark_reminded(self.conn, slot)

    async def start_on_time(self, session: Session, channel: discord.abc.Messageable, attach: bool) -> None:
        try:
            message = self.enter_playing(session, attach)
        except PhaseChanged:
            raise
        except UserError as exc:
            if not session.start_warned:
                service.mark_start_warned(self.conn, session)
                await channel.send(
                    f"⚠️ **{session.name}** should start now, but: {exc} "
                    "Fix it, then run `/lan start`."
                )
            return
        await channel.send(**self.tagged(session, await self.can_tag(session), **message))

    async def run_session(self, session: Session, now: int) -> None:
        service.add_next_box(self.conn, session, now, self.default_slot_minutes(session))
        all_slots = service.slots(self.conn, session)
        actions = service.due_actions(
            all_slots, now, self.config.vote_lead_minutes * 60, by_hand=session.game_by_game
        )
        if not actions:
            return
        channel = await self.channel_for(session)
        if channel is None:
            return
        can_tag = await self.can_tag(session)
        numbers = {s.id: i for i, s in enumerate(all_slots, start=1)}

        def times(boxes: list[Slot]) -> list[tuple[int, int, int]]:
            return [(b.id, b.starts_at, b.ends_at) for b in boxes]

        lengths = service.past_lengths(self.conn, session)
        for action in actions:
            slot = service.get_slot(self.conn, action.slot.id)
            if slot is None:
                continue  # removed meanwhile
            number = numbers[slot.id]
            if action.kind == "resolve":
                options = service.candidates(self.conn, session)
                counts = service.slot_vote_counts(self.conn, slot)
                before = service.slots(self.conn, session)
                winner = service.resolve_slot(
                    self.conn, slot, now=now, default_minutes=self.default_slot_minutes(session)
                )
                old_end = slot.ends_at
                slot = service.get_slot(self.conn, slot.id)
                # The box was fitted to the game's length. Game by game, no later boxes move.
                moved_by = 0 if session.game_by_game else slot.ends_at - old_end
                if slot.vote_message_id:
                    embed, view = render.slot_vote(
                        number, slot, options, counts, service.past_ratings(self.conn, session), winner, lengths
                    )
                    await self.edit_message(session, slot.vote_message_id, embed=embed, view=view)
                first = not any(s.resolved for s in before)
                attach = await self.can_attach(session)
                if winner is not None:
                    await self.images.fetch(winner.image_url)
                text = render.announcement(number, slot, winner, moved_by, session.open_mode)
                if winner is not None and session.game_by_game and not service.candidates(self.conn, session):
                    text += "\nThat's the last game in the pool. " + (
                        "Add more with `/suggest` to keep going." if session.open_mode
                        else "An admin can end the LAN with `/lan end`, or allow new suggestions with "
                        "`/lan edit open_mode:True`."
                    )
                if first:
                    text = f"🎉 Welcome to **{session.name}**!\n{text}"
                await channel.send(
                    **self.tagged(session, can_tag, content=text, **self.start_message(winner, attach, first))
                )
                if times(before) != times(service.slots(self.conn, session)):
                    return  # the schedule changed: plan the rest from the new times next round
            elif action.kind == "open_vote":
                options = service.candidates(self.conn, session)
                embed, view = render.slot_vote(
                    number, slot, options, {}, service.past_ratings(self.conn, session), past_lengths=lengths,
                    open_mode=session.open_mode, by_hand=session.game_by_game,
                )
                if view is None:  # no games to vote on
                    kwargs = {"embed": embed}
                else:
                    kwargs = self.tagged(session, can_tag, "🗳️ Which game is next?", embed=embed, view=view)
                message = await channel.send(**kwargs)
                service.set_vote_message(self.conn, slot, message.id)
                if service.candidates(self.conn, session) != options:  # suggested while it was being posted
                    await self.refresh_open_votes(session)
            elif action.kind == "rate" and slot.game_id is not None:
                embed, view = self.render_rating(session, slot)
                name = render.esc(service.get_game(self.conn, slot.game_id).name)
                message = await channel.send(
                    **self.tagged(session, can_tag, f"⭐ How was **{name}**?", embed=embed, view=view)
                )
                service.set_rating_message(self.conn, slot, message.id)
