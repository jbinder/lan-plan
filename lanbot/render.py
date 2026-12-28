"""Builds the embeds and button rows the bot posts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import astuple
from urllib.parse import urlsplit

import discord

from .components import CancelReason, FeedbackComment, GameNote, LanRate, LengthVote, Rate, SlotVote, SuggestionVote
from .service import (
    PHASE_LABEL,
    Feedback,
    Game,
    Idea,
    LENGTH_VERDICTS,
    MyVotes,
    PastLength,
    Phase,
    Play,
    PlayedGame,
    RankedGame,
    RatingSummary,
    Session,
    Slot,
    SuggestedGame,
    Tally,
    normalize,
)

# Average ratings from earlier LANs: {normalized name: (average, count)}.
PastRatings = dict[str, tuple[float, int]]
# Players' saved display names: {user id: name}.
Names = dict[int, str]
# Play times from earlier LANs: {normalized name: PastLength}.
PastLengths = dict[str, PastLength]

BLURPLE = discord.Colour.blurple()
GREEN = discord.Colour.green()
RED = discord.Colour.red()
GREY = discord.Colour.light_grey()

DESCRIPTION_LIMIT = 4000


def ts(unix: int, style: str = "f") -> str:
    """Discord timestamp: shown in each reader's own time zone."""
    return f"<t:{unix}:{style}>"


def slot_range(slot: Slot) -> str:
    return f"{ts(slot.starts_at, 'f')} – {ts(slot.ends_at, 't')}"


def clip(lines: list[str]) -> str:
    """Lines joined, cut to what fits in an embed description."""
    text = "\n".join(lines)
    if len(text) <= DESCRIPTION_LIMIT:
        return text
    return text[: DESCRIPTION_LIMIT - 2].rsplit("\n", 1)[0] + "\n…"


def esc(text: str) -> str:
    """Free text from players, shown as text: no masked links, bold or headings."""
    return discord.utils.escape_markdown(text)


def stars(average: float | None) -> str:
    return "no ratings yet" if average is None else f"⭐ {average:.1f}"


def past(game: Game, past_ratings: PastRatings) -> str:
    """` · ⭐ 4.2 earlier` if the game was rated at earlier LANs, else empty."""
    found = past_ratings.get(normalize(game.name))
    return f" · ⭐ {found[0]:.1f} earlier" if found else ""


def length_label(minutes: float) -> str:
    """90 -> "1 h 30 min", 120 -> "2 h", 45 -> "45 min"."""
    hours, rest = divmod(round(minutes), 60)
    if not hours:
        return f"{rest} min"
    return f"{hours} h" + (f" {rest} min" if rest else "")


def length_verdicts(votes: dict[str, int]) -> str:
    """"1× just right, 3× too long"; empty without votes."""
    return ", ".join(f"{votes[k]}× {label}" for k, label in LENGTH_VERDICTS.items() if votes.get(k))


def length_history(found: PastLength) -> str:
    """"1 h 50 min at 2 earlier LANs, 3× too long"; empty if nothing is known."""
    parts = []
    if found.minutes is not None:
        parts.append(f"{length_label(found.minutes)} at {found.lans} earlier LAN{'s' if found.lans != 1 else ''}")
    said = length_verdicts({k: getattr(found, k) for k in LENGTH_VERDICTS})
    if said:
        parts.append(said if parts else f"earlier: {said}")
    return ", ".join(parts)


def past_length(game: Game, past_lengths: PastLengths | None) -> str:
    """` · ⏱ 1 h 50 min at 2 earlier LANs` for lists, else empty."""
    found = (past_lengths or {}).get(normalize(game.name))
    text = length_history(found) if found else ""
    return f" · ⏱ {text}" if text else ""


STORE_NAMES = {
    "steampowered.com": "Steam",
    "steamcommunity.com": "Steam",
    "gog.com": "GOG",
    "epicgames.com": "Epic Games",
    "itch.io": "itch.io",
    "humblebundle.com": "Humble",
    "ea.com": "EA",
    "ubisoft.com": "Ubisoft",
    "battle.net": "Battle.net",
    "xbox.com": "Xbox",
}


def store_name(url: str) -> str:
    """"Steam", "GOG", … or the site's address, so nobody is fooled by a link."""
    try:
        host = (urlsplit(url).hostname or "").removeprefix("www.")
    except ValueError:
        return "link"
    for domain, name in STORE_NAMES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return host


def _md_url(url: str) -> str:
    # A ")" would end the markdown link early.
    return url.replace("(", "%28").replace(")", "%29")


def named(game: Game | SuggestedGame, bold: bool = False) -> str:
    """The game's name, linked to where to get it if it has a link."""
    name = discord.utils.escape_markdown(game.name)
    text = f"**{name}**" if bold else name
    if not game.link:
        return text
    return f"[{text}]({_md_url(game.link)})"


def get_it(game: Game) -> str:
    return f"Get it: [{store_name(game.link)}]({_md_url(game.link)})" if game.link else ""


def details_line(game: Game) -> str:
    """🏷️ Strategy · 🔌 LAN, Online, Co-op · 👥 up to 8"""
    parts = []
    if game.genres:
        parts.append(f"🏷️ {discord.utils.escape_markdown(game.genres)}")
    if game.modes:
        parts.append(f"🔌 {discord.utils.escape_markdown(game.modes)}")
    if game.max_players:
        parts.append(f"👥 up to {game.max_players}")
    if game.play_minutes:
        parts.append(f"⏱ ~{length_label(game.play_minutes)}")
    return " · ".join(parts)


def brief(game: Game) -> str:
    """A short hint for lists: ` · Strategy · LAN · 👥 8`."""
    parts = []
    if game.genres:
        parts.append(discord.utils.escape_markdown(game.genres.split(",")[0].strip()))
    if game.modes and "LAN" in game.modes.split(", "):
        parts.append("LAN")
    if game.max_players:
        parts.append(f"👥 {game.max_players}")
    if game.play_minutes:
        parts.append(f"⏱ {length_label(game.play_minutes)}")
    return "".join(f" · {p}" for p in parts)


def message_link(session: Session, message_id: int) -> str:
    return f"https://discord.com/channels/{session.guild_id}/{session.channel_id}/{message_id}"


MAX_NAMES = 20


def who(user_id: int, names: Names) -> str:
    """A player's saved name as plain text, else a mention (never pinging).

    Discord's mobile app shows mentions of members it hasn't loaded as raw IDs,
    so a saved name is used wherever there is one.
    """
    name = names.get(user_id)
    # Escaping "<" keeps a nickname like "<@id>" from showing as someone else's mention.
    return esc(name).replace("<", "\\<") if name else f"<@{user_id}>"


def people(user_ids: list[int], names: Names) -> str:
    """Players by name, shortened for long lists."""
    shown = ", ".join(who(u, names) for u in user_ids[:MAX_NAMES])
    more = len(user_ids) - MAX_NAMES
    return shown + (f" +{more} more" if more > 0 else "")


# Up to this many named voters, a card shows one column per vote with a name per line;
# above it, one line per vote keeps the card from growing too tall.
COLUMN_VOTERS = 10


def vote_columns(tally: Tally, voters: dict[str, list[int]], names: Names) -> list[tuple[str, str]]:
    def column(kind: str) -> str:
        return "\n".join(who(u, names) for u in voters.get(kind, [])) or "-"

    return [
        (f"👍 Want ({tally.up})", column("up")),
        (f"👎 Meh ({tally.down})", column("down")),
        (f"⛔ Veto ({tally.veto})", "anonymous" if tally.veto else "-"),
    ]


def vote_lines(tally: Tally, voters: dict[str, list[int]], names: Names) -> list[str]:
    lines = []
    for kind, mark, count in (("up", "👍", tally.up), ("down", "👎", tally.down)):
        named = voters.get(kind)
        lines.append(f"{mark} **{count}**" + (f" · {people(named, names)}" if named else ""))
    lines.append(f"⛔ **{tally.veto}**")
    return lines


def earlier_play(play: Play) -> list[str]:
    """What players thought of a game at one earlier LAN, for its card."""
    said = ["🛑 cancelled"] if play.cancelled else []
    if play.rating.count:
        said.append(f"{stars(play.rating.average)} ({play.rating.count})")
    lines = [f"**{esc(play.lan)}**, {ts(play.starts_at, 'D')}" + (f": {' · '.join(said)}" if said else "")]
    if play.reasons:
        lines.append(f"Why{quotes(play.reasons)}")
    if play.notes:
        lines.append(f"📝 Notes{quotes(play.notes)}")
    return lines


def suggestion(
    game: Game,
    tally: Tally,
    vetoed: bool,
    voting_open: bool,
    earlier: Sequence[Play] = (),
    image: str | None = None,
    voters: dict[str, list[int]] | None = None,
    names: Names | None = None,
    lengths: PastLength | None = None,
) -> tuple[discord.Embed, discord.ui.View]:
    names = names or {}
    lines = [f"Suggested by {who(game.suggested_by, names)}"]
    if game.link:
        lines.append(get_it(game))
    if details_line(game):
        lines.append(details_line(game))
    voters = voters or {}
    # Suggested after the suggestion phase (open mode): there's only the live vote.
    live_only = not voting_open and tally == Tally()
    if live_only and game.in_pool:
        lines += ["", "🗳️ In the pool: vote for it in the live votes."]
    columns = not live_only and sum(len(v) for v in voters.values()) <= COLUMN_VOTERS
    if not columns and not live_only:
        lines += [""] + vote_lines(tally, voters, names)
    if vetoed:
        lines += ["", "⛔ **Vetoed:** out of the running."]
    if lengths and length_history(lengths):
        lines += ["", f"Play time: {length_history(lengths)}"]
    for play in earlier:
        lines += ["", *earlier_play(play)]
    embed = discord.Embed(
        title=f"🎮 {game.name}",
        url=game.link,
        description=clip(lines),
        colour=RED if vetoed else BLURPLE,
    )
    if columns:
        for name, value in vote_columns(tally, voters, names):
            embed.add_field(name=name, value=value, inline=True)
    if image:
        embed.set_image(url=image)
    view = discord.ui.View(timeout=None)
    for kind in () if live_only else ("up", "down", "veto"):
        view.add_item(SuggestionVote(game.id, kind, disabled=not voting_open))
    return embed, view


def ranking(
    session: Session, ranked: list[RankedGame], past_ratings: PastRatings, past_lengths: PastLengths | None = None
) -> discord.Embed:
    lines = []
    place = 0
    for r in ranked:
        if r.vetoed:
            continue
        place += 1
        lines.append(
            f"**{place}.** {named(r.game)}: {r.tally.score:+d} (👍 {r.tally.up} 👎 {r.tally.down})"
            + past(r.game, past_ratings) + brief(r.game) + past_length(r.game, past_lengths)
        )
    vetoed = [esc(r.game.name) for r in ranked if r.vetoed]
    if vetoed:
        lines += ["", "⛔ **Vetoed:** " + ", ".join(vetoed)]
    if not lines:
        lines = ["No suggestions yet. Use `/suggest`."]
    return discord.Embed(title=f"Ranking for {session.name}", description=clip(lines), colour=BLURPLE)


def pool(
    session: Session, games: list[Game], scores: dict[int, Tally], size: int | None,
    past_ratings: PastRatings,
    past_lengths: PastLengths | None = None,
) -> discord.Embed:
    """`size`: the most games the pool holds; None in open mode, where it isn't set by the admin."""
    lines = [
        f"• {named(g)} ({scores[g.id].score:+d}){past(g, past_ratings)}{brief(g)}{past_length(g, past_lengths)}"
        for g in games
    ] or ["The pool is empty. Add games with `/pool add`."]
    return discord.Embed(
        title=f"Game pool for {session.name} ({len(games) if size is None else f'{len(games)}/{size}'})",
        description=clip(lines),
        colour=BLURPLE,
    )


def schedule(session: Session, all_slots: list[Slot], games: dict[int, Game]) -> discord.Embed:
    lines = []
    for number, slot in enumerate(all_slots, start=1):
        if slot.game_id:
            what = f"**{esc(games[slot.game_id].name)}**" + (" (cancelled)" if slot.cancelled_at else "")
        elif slot.resolved:
            what = "no game left"
        elif slot.vote_open:
            what = "vote open"
        else:
            what = "to be voted"
        by_hand = session.game_by_game and session.phase is Phase.PLAYING and not slot.resolved
        lines.append(f"**#{number}** {'starts with `/slot start`' if by_hand else slot_range(slot)}: {what}")
    if not lines:
        lines = ["No time boxes yet. Add them with `/slot add`, or let `/lan start` add one per game."]
    elif session.game_by_game and session.phase is Phase.PLAYING:
        lines += ["", "The next time box is added once a game is picked."]
    return discord.Embed(title=f"Schedule for {session.name}", description=clip(lines), colour=BLURPLE)


def slot_vote(
    number: int,
    slot: Slot,
    options: list[Game],
    counts: dict[int, int],
    past_ratings: PastRatings,
    winner: Game | None = None,
    past_lengths: PastLengths | None = None,
    open_mode: bool = False,
    by_hand: bool = False,
) -> tuple[discord.Embed, discord.ui.View | None]:
    """`by_hand`: game by game, where an admin starts the game and so closes the vote."""
    closed = winner is not None or slot.resolved
    waiting = by_hand and not closed
    lines = [f"Time box **#{number}**" + ("" if waiting else f": {slot_range(slot)}"), ""]
    if not options:
        lines.append("No games left in the pool.")
    for g in sorted(options, key=lambda g: (-counts.get(g.id, 0), g.name.casefold())):
        mark = "🏆 " if winner and g.id == winner.id else ""
        lines.append(
            f"{mark}{named(g)}: {counts.get(g.id, 0)}{past(g, past_ratings)}{brief(g)}{past_length(g, past_lengths)}"
        )
    if closed:
        lines += ["", f"Vote closed. Playing **{esc(winner.name)}**." if winner else "Vote closed."]
    else:
        if waiting:
            closes = f"when an admin starts the game with `/slot start`. Votes so far: **{sum(counts.values())}**"
        else:
            closes = ts(slot.starts_at, "R")
        lines += ["", f"Click a game to vote. The vote closes {closes}."]
        if open_mode:
            lines.append("Missing a game? Add it with `/suggest`.")
    embed = discord.Embed(
        title="🗳️ What do we play next?",
        description=clip(lines),
        colour=GREY if closed else BLURPLE,
    )
    if not options:
        return embed, None
    view = discord.ui.View(timeout=None)
    for g in options:
        view.add_item(
            SlotVote(
                slot.id, g.id, label=f"{g.name} · {counts.get(g.id, 0)}",
                disabled=closed, winner=bool(winner and g.id == winner.id),
            )
        )
    return embed, view


def banner(image: str) -> discord.Embed:
    """Just a picture, shown above the message's other embeds."""
    return discord.Embed(colour=BLURPLE).set_image(url=image)


def now_playing(game: Game, image: str | None) -> discord.Embed | None:
    """A small card for the game that starts: its details and image, if known."""
    if not (image or details_line(game) or game.link):
        return None
    embed = discord.Embed(title=game.name, url=game.link, description=details_line(game) or None, colour=GREEN)
    if image:
        embed.set_image(url=image)
    return embed


def announcement(number: int, slot: Slot, game: Game | None, moved_by: int = 0, open_mode: bool = False) -> str:
    """`moved_by`: seconds the later time boxes moved because the box was fitted to the game."""
    if game is None:
        text = f"⏰ Time box **#{number}** ({slot_range(slot)}) starts, but no games are left in the pool."
        return text + (" Suggest some for the next vote with `/suggest`." if open_mode else "")
    # The link and image follow in the now_playing card.
    text = f"🎮 Time box **#{number}** starts now: **{esc(game.name)}** until {ts(slot.ends_at, 't')}. Have fun!"
    if moved_by:
        sign = "+" if moved_by > 0 else "−"
        text += f"\n⏱ The time box fits the game's length; later time boxes move by {sign}{length_label(abs(moved_by) / 60)}."
    return text


def rating(
    number: int,
    game: Game,
    summary: RatingSummary,
    public: bool,
    slot: Slot,
    names: Names | None = None,
    lengths: dict[str, int] | None = None,
    notes: Sequence[tuple[int, str]] = (),
) -> tuple[discord.Embed, discord.ui.View]:
    lines = [
        f"Time box **#{number}** {'ended' if slot.stopped else 'ends'} {ts(slot.ends_at, 'R')}. How was it?",
        "",
        f"{stars(summary.average)} from {summary.count} "
        f"player{'s' if summary.count != 1 else ''}",
    ]
    if public and summary.by_user:
        lines += [""] + [f"{who(user, names or {})} {'⭐' * s}" for user, s in summary.by_user]
    elif summary.by_user:
        # by_user is sorted by stars, which would give the ratings away: list the players by name.
        raters = sorted((user for user, _ in summary.by_user), key=lambda u: ((names or {}).get(u, "").casefold(), u))
        lines.append(f"Rated by {people(raters, names or {})}")
    said = [f"{lengths[k]}× {label}" for k, label in LENGTH_VERDICTS.items() if (lengths or {}).get(k)]
    lines += [
        "",
        f"⏱ Played {length_label((slot.ends_at - slot.starts_at) / 60)}"
        + (f": {', '.join(said)}" if said else ". Was that too short or too long?"),
        "",
        "You can change your rating until the feedback round after the LAN closes.",
    ]
    if notes:
        lines += ["", "📝 **Notes**"]
    for user, note in notes:
        lines.append(f"• {f'{who(user, names or {})}: ' if public else ''}{esc(note)}")
    embed = discord.Embed(title=f"⭐ Rate {game.name}", description=clip(lines), colour=GREEN)
    view = discord.ui.View(timeout=None)
    for value in range(1, 6):
        view.add_item(Rate(slot.id, value))
    for verdict in LENGTH_VERDICTS:
        view.add_item(LengthVote(slot.id, verdict))
    view.add_item(GameNote(slot.id))
    return embed, view


MAX_QUOTES = 5


def quotes(texts: Sequence[str]) -> str:
    """`: "crashed on start", "no LAN server"`; empty without texts."""
    shown = ", ".join(f'"{esc(t)}"' for t in texts[:MAX_QUOTES])
    more = f" and {len(texts) - MAX_QUOTES} more" if len(texts) > MAX_QUOTES else ""
    return f": {shown}{more}" if shown else ""


def cancelled(
    game: Game, slot: Slot, reasons: list[tuple[int, str]], public: bool, names: Names | None = None,
    play_again: bool = False,
) -> tuple[discord.Embed, discord.ui.View]:
    """Tells everyone a game was cancelled and asks what went wrong."""
    lines = [
        f"Stopped after {length_label((slot.cancelled_at - slot.starts_at) / 60)}. "
        + ("You can vote for it again." if play_again else "It's out of the votes for this LAN."),
        "",
        "What went wrong? Your answers are shown when the game comes up at a later LAN.",
    ]
    if reasons:
        lines.append("")
    for user, reason in reasons:
        lines.append(f"• {f'{who(user, names or {})}: ' if public else ''}{esc(reason)}")
    embed = discord.Embed(title=f"🛑 {game.name} was cancelled"[:256], description=clip(lines), colour=RED)
    view = discord.ui.View(timeout=None)
    view.add_item(CancelReason(slot.id))
    return embed, view


def ratings(
    session: Session, played: list[tuple[Slot, Game, RatingSummary]], title: str, notes: dict[int, int] | None = None
) -> discord.Embed:
    """`notes`: {slot id: number of notes}."""
    ordered = sorted(played, key=lambda p: (p[2].average is None, -(p[2].average or 0)))
    lines = [
        f"**{i}.** {esc(game.name)}: "
        + ("🛑 cancelled" if slot.cancelled_at and not summary.count else f"{stars(summary.average)} ({summary.count})")
        + (f" · 📝 {notes[slot.id]}" if notes and slot.id in notes else "")
        + (f" · [rate]({message_link(session, slot.rating_message_id)})" if slot.rating_message_id else "")
        for i, (slot, game, summary) in enumerate(ordered, start=1)
    ] or ["No games played yet."]
    return discord.Embed(title=title, description=clip(lines), colour=GREEN)


def game_history(name: str, plays: list[Play]) -> discord.Embed:
    """Every time a game was played on this server, newest first, with how long each took."""
    lines = []
    finished = [p.minutes for p in plays if not p.running and not p.cancelled]
    if finished:
        times = "once" if len(finished) == 1 else f"{len(finished)} times"
        average = sum(finished) / len(finished)
        lines += [f"Played {times}, {length_label(average)}{' on average' if len(finished) > 1 else ''}.", ""]
    for play in plays:
        if play.running:
            when, took = ts(play.starts_at, "f"), "running now"
        else:
            when, took = f"{ts(play.starts_at, 'f')} – {ts(play.ends_at, 't')}", length_label(play.minutes)
        if play.cancelled:
            took = f"cancelled after {took}"
        parts = [f"**{took}**", when, esc(play.lan)]
        if play.rating.count:
            parts.append(f"{stars(play.rating.average)} ({play.rating.count})")
        said = length_verdicts(play.lengths)
        lines.append(("🛑 " if play.cancelled else "⏱ ") + " · ".join(parts + ([said] if said else [])))
        if play.reasons:
            lines.append(f"Why{quotes(play.reasons)}")
        if play.notes:
            lines.append(f"📝 Notes{quotes(play.notes)}")
    return discord.Embed(title=f"History of {name}"[:256], description=clip(lines), colour=GREEN)


def game_pages(games: list[PlayedGame]) -> list[discord.Embed]:
    """All games played on a server with their ratings and notes, in as many pages as they need."""
    entries = []
    for place, game in enumerate(games, start=1):
        entry = [f"**{place}. {esc(game.name)}**: {_played(game)}"]
        for play in game.plays[:3]:
            if play.cancelled:
                entry.append(f"🛑 {ts(play.starts_at, 'd')} cancelled{quotes(play.reasons)}")
            if play.notes:
                entry.append(f"📝 {ts(play.starts_at, 'd')}{quotes(play.notes)}")
        entries.append(clip(entry))
    return _pages("🎮 Games we've played", entries, "No games played yet.", "/games", "\n\n")


def suggested_pages(games: list[SuggestedGame]) -> list[discord.Embed]:
    """All games ever suggested on a server, played or not, in as many pages as they need."""
    entries = []
    for game in games:
        parts = [named(game, bold=True)]
        if game.lans:
            votes = f": 👍 {game.up} 👎 {game.down}" if game.up or game.down else ""
            parts.append(f"at {game.lans} LAN{'s' if game.lans != 1 else ''}{votes}")
        if game.saved:
            parts.append("💡 saved for the next LAN")
        parts.append(_played(game.played) if game.played else "not played yet")
        entries.append("• " + " · ".join(parts))
    return _pages(
        f"📚 All games ever suggested ({len(games)})", entries, "No games suggested yet. Add one with `/suggest`.",
        "/games show:suggested", "\n",
    )


def _played(game: PlayedGame) -> str:
    """"⭐ 4.5 (4) · played 2 times, 1 h 30 min"."""
    average, count = game.rating
    text = stars(average) + (f" ({count})" if count else "")
    finished = [p.minutes for p in game.plays if not p.running and not p.cancelled]
    if finished:
        times = "once" if len(finished) == 1 else f"{len(finished)} times"
        text += f" · played {times}, {length_label(sum(finished) / len(finished))}"
    return text


def _pages(title: str, entries: list[str], empty: str, command: str, separator: str) -> list[discord.Embed]:
    pages: list[list[str]] = [[]]
    size = 0
    for text in entries:
        if pages[-1] and size + len(text) + len(separator) > DESCRIPTION_LIMIT:
            pages.append([])
            size = 0
        pages[-1].append(text)
        size += len(text) + len(separator)
    embeds = [discord.Embed(title=title, description=separator.join(p) or empty, colour=GREEN) for p in pages]
    if len(embeds) > 1:
        for number, embed in enumerate(embeds, start=1):
            embed.set_footer(text=f"Page {number} of {len(embeds)}: {command} page:{number % len(embeds) + 1}")
    return embeds


def idea_card(idea: Idea, earlier: Sequence[Play], image: str | None, names: Names) -> discord.Embed:
    """Tells everyone about a game suggested while no LAN is open. There's nothing to vote on yet."""
    game = Game(0, 0, idea.name, idea.suggested_by, None, False, *astuple(idea.details))
    lines = [f"Suggested by {who(idea.suggested_by, names)}"]
    if game.link:
        lines.append(get_it(game))
    if details_line(game):
        lines.append(details_line(game))
    lines += ["", "💡 Saved for the next LAN. You can vote on it once that's open. Add your own ideas with `/suggest`."]
    for play in earlier:
        lines += ["", *earlier_play(play)]
    embed = discord.Embed(title=f"🎮 {idea.name}", url=game.link, description=clip(lines), colour=BLURPLE)
    if image:
        embed.set_image(url=image)
    return embed


def ideas(saved: list[Idea], names: Names) -> discord.Embed:
    lines = [
        f"• {f'[{esc(i.name)}]({_md_url(i.details.link)})' if i.details.link else esc(i.name)}, "
        f"by {who(i.suggested_by, names)}"
        for i in saved
    ] or ["Nothing saved yet. Add a game with `/suggest`."]
    return discord.Embed(title="💡 Ideas for the next LAN", description=clip(lines), colour=BLURPLE)


def end_reminder(session: Session, slot: Slot, game: Game, vote_message_id: int | None) -> str:
    text = f"⏳ **{esc(game.name)}** ends {ts(slot.ends_at, 'R')}."
    if session.game_by_game:
        text += " Playing longer is fine: an admin uses `/slot stop` when you've finished."
    else:
        text += " Need more time? An admin can change it with `/slot edit`."
    if vote_message_id:
        text += f"\n🗳️ [Vote for the next game]({message_link(session, vote_message_id)})"
    return text


VOTE_GROUPS = (
    (None, "🔲 Not voted yet"),
    ("up", "👍 Up"),
    ("down", "👎 Down"),
    ("veto", "⛔ Veto"),
)


def my_votes(session: Session, mine: MyVotes, veto_limit: int) -> discord.Embed:
    """A player's own votes and ratings, sent only to them. Names link to where to vote."""

    def card(game: Game) -> str:
        return f"[{esc(game.name)}]({message_link(session, game.message_id)})"

    lines: list[str] = []
    voting_open = session.phase is Phase.SUGGEST
    if mine.votes:
        if not voting_open:
            lines += ["*Voting on suggestions is closed; these are the votes you gave.*", ""]
        for kind, label in VOTE_GROUPS:
            if kind is None and session.open_mode and not voting_open:
                continue  # games suggested later never had this vote
            games = [g for g, vote in mine.votes if vote == kind]
            if games:
                lines += [f"**{label}** ({len(games)})", ", ".join(card(g) for g in games), ""]
        if voting_open:
            lines += [f"Vetoes left: **{mine.vetoes_left}** of {veto_limit}", ""]
    for number, slot, pick in mine.live:
        link = message_link(session, slot.vote_message_id)
        choice = f"**{esc(pick.name)}**" if pick else "not voted yet"
        lines += [f"🗳️ **Live vote, time box #{number}:** {choice} · [vote]({link})", ""]
    if mine.ratings:
        lines.append("**⭐ Your ratings**")
        for number, slot, game, given in mine.ratings:
            rate = f" · [rate]({message_link(session, slot.rating_message_id)})" if slot.rating_message_id else ""
            lines.append(f"#{number} {esc(game.name)}: {'⭐' * given if given else 'not rated yet'}{rate}")
    if not lines:
        lines = ["Nothing to vote on yet. Suggest a game with `/suggest`."]
    return discord.Embed(title=f"Your votes for {session.name}", description=clip(lines), colour=BLURPLE)


def status(
    session: Session, games: int, pool_size: int, slot_count: int, slot_minutes: int
) -> discord.Embed:
    embed = discord.Embed(title=f"🖥️ {session.name}", colour=BLURPLE)
    embed.add_field(name="Phase", value=PHASE_LABEL[session.phase])
    embed.add_field(name="Channel", value=f"<#{session.channel_id}>")
    embed.add_field(name="Suggestions", value=str(games))
    embed.add_field(name="Pool", value=str(pool_size))
    embed.add_field(name="Time boxes", value=f"{slot_count} (default length {slot_minutes} min)")
    embed.add_field(name="Ratings", value="with names" if session.ratings_public else "anonymous")
    embed.add_field(name="Open mode", value="on" if session.open_mode else "off")
    return embed


def outline(session: Session, vote_lead_minutes: int) -> discord.Embed:
    """When each phase runs. Times not set are switched by an admin."""
    by_hand = "until an admin moves on"
    suggestions = f"until {ts(session.suggestions_end)}" if session.suggestions_end else by_hand
    if session.open_mode:
        suggestions += "\nOpen mode: you can still suggest games after that, until the LAN ends."
    if session.lan_start:
        planning = f"until {ts(session.lan_start - vote_lead_minutes * 60)}"
        playing = f"{ts(session.lan_start)} – {ts(session.lan_end) if session.lan_end else 'open end'}"
        playing += f"\nThe vote for the first game opens {vote_lead_minutes} min before."
    else:
        planning = by_hand
        playing = f"until {ts(session.lan_end)}" if session.lan_end else "start and end set by an admin"
    embed = discord.Embed(title=f"🗓️ Outline for {session.name}", colour=BLURPLE)
    for phase, text in (
        (Phase.SUGGEST, "💡 Suggestions: " + suggestions),
        (Phase.PLANNING, "📋 Planning: " + planning),
        (Phase.PLAYING, "🎮 Playing: " + playing),
    ):
        marker = " ← now" if session.phase is phase else ""
        name, _, value = text.partition(": ")
        embed.add_field(name=name + marker, value=value, inline=False)
    return embed


def feedback_prompt(
    session: Session, fb: Feedback, closes_at: int, public: bool, names: Names | None = None
) -> tuple[discord.Embed, discord.ui.View]:
    lines = [
        "How was the LAN? Rate it and tell us what to keep or change.",
        "Missed rating a game? Use the **rate** links above.",
        "",
        f"{stars(fb.average)} from {fb.count} player{'s' if fb.count != 1 else ''}"
        f" · {len(fb.comments)} written",
    ]
    if public and fb.by_user:
        lines += [""] + [f"{who(user, names or {})} {'⭐' * s}" for user, s in fb.by_user]
    lines += ["", f"Feedback closes {ts(closes_at, 'R')}."]
    embed = discord.Embed(title=f"💬 Feedback for {session.name}", description=clip(lines), colour=GREEN)
    view = discord.ui.View(timeout=None)
    for value in range(1, 6):
        view.add_item(LanRate(session.id, value))
    view.add_item(FeedbackComment(session.id))
    return embed, view


def feedback_reminder(session: Session, closes_at: int) -> str:
    text = (
        f"⏰ Feedback for **{session.name}** closes {ts(closes_at, 'R')}. Last chance to rate the games and add "
        "your notes! `/myvotes` shows what you haven't rated yet."
    )
    if session.feedback_message_id:
        text += f"\n💬 [Rate the whole LAN]({message_link(session, session.feedback_message_id)})"
    return text


def goodbye(session: Session, played: list[tuple[Slot, Game, RatingSummary]], fb: Feedback, next_lan: Session | None) -> str:
    """The very last message of a LAN, once its feedback has closed."""
    lines = [f"🙏 Feedback for **{session.name}** is closed. Thank you all for playing, voting and rating!"]
    games = {game.id for slot, game, _ in played if not slot.cancelled_at}
    facts = [f"We played {len(games)} game{'s' if len(games) != 1 else ''}"] if games else []
    if fb.count:
        facts.append(f"you gave the LAN {stars(fb.average)}" if facts else f"You gave the LAN {stars(fb.average)}")
    if facts:
        lines.append(" and ".join(facts) + ".")
    best = max((s.average for _, _, s in played if s.count), default=None)
    if best is not None:
        names = list(dict.fromkeys(esc(game.name) for _, game, s in played if s.average == best))
        shown = ", ".join(names[:MAX_QUOTES]) + (f" and {len(names) - MAX_QUOTES} more" if len(names) > MAX_QUOTES else "")
        lines.append(f"🏆 Best rated: **{shown}** ({stars(best)})")
    if next_lan:
        lines.append(f"\n**{esc(next_lan.name)}** is already open. We look forward to seeing you there! 🎮")
    else:
        lines.append(
            "\nWe look forward to the next one! 🎮 Got an idea for a game? `/suggest` saves it for the next LAN."
        )
    return "\n".join(lines)


def feedback_report(session: Session, fb: Feedback, public: bool, names: Names | None = None) -> discord.Embed:
    """For admins: the LAN rating and the written feedback."""
    lines = [f"{stars(fb.average)} from {fb.count} player{'s' if fb.count != 1 else ''}", ""]
    if not fb.comments:
        lines.append("No written feedback yet.")
    for user, comment in fb.comments:
        quoted = "\n".join("> " + line for line in comment.splitlines())
        lines += [f"{who(user, names or {})}:" if public else "Anonymous:", quoted, ""]
    return discord.Embed(title=f"💬 Feedback for {session.name}", description=clip(lines), colour=GREEN)
