"""Persistent buttons. Their custom ids carry what they act on, so they keep
working after the bot restarts. The callbacks hand over to the bot's handlers."""

from __future__ import annotations

import discord

VOTE_BUTTONS = {
    "up": ("👍", "Want", discord.ButtonStyle.success),
    "down": ("👎", "Meh", discord.ButtonStyle.secondary),
    "veto": ("⛔", "Veto", discord.ButtonStyle.danger),
}


class SuggestionVote(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:v:(?P<game>\d+):(?P<kind>up|down|veto)",
):
    def __init__(self, game_id: int, kind: str, disabled: bool = False) -> None:
        emoji, label, style = VOTE_BUTTONS[kind]
        super().__init__(
            discord.ui.Button(
                emoji=emoji,
                label=label,
                style=style,
                disabled=disabled,
                custom_id=f"lan:v:{game_id}:{kind}",
            )
        )
        self.game_id = game_id
        self.kind = kind

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["game"]), match["kind"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_suggestion_vote(interaction, self.game_id, self.kind)


class SlotVote(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:s:(?P<slot>\d+):(?P<game>\d+)",
):
    def __init__(
        self, slot_id: int, game_id: int, label: str = "", disabled: bool = False,
        winner: bool = False,
    ) -> None:
        super().__init__(
            discord.ui.Button(
                label=label[:80] or "vote",
                style=discord.ButtonStyle.success if winner else discord.ButtonStyle.primary,
                disabled=disabled,
                custom_id=f"lan:s:{slot_id}:{game_id}",
            )
        )
        self.slot_id = slot_id
        self.game_id = game_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["slot"]), int(match["game"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_slot_vote(interaction, self.slot_id, self.game_id)


class Rate(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:r:(?P<slot>\d+):(?P<stars>[1-5])",
):
    def __init__(self, slot_id: int, stars: int, disabled: bool = False) -> None:
        super().__init__(
            discord.ui.Button(
                label=f"{stars} ⭐",
                style=discord.ButtonStyle.secondary,
                disabled=disabled,
                custom_id=f"lan:r:{slot_id}:{stars}",
            )
        )
        self.slot_id = slot_id
        self.stars = stars

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["slot"]), int(match["stars"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_rating(interaction, self.slot_id, self.stars)


LENGTH_BUTTONS = {
    "short": ("⏱", "Too short"),
    "right": ("👌", "Just right"),
    "long": ("🐢", "Too long"),
}


class LengthVote(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:l:(?P<slot>\d+):(?P<verdict>short|right|long)",
):
    """Under the rating: was the game's time box too short, right or too long?"""

    def __init__(self, slot_id: int, verdict: str) -> None:
        emoji, label = LENGTH_BUTTONS[verdict]
        super().__init__(
            discord.ui.Button(
                emoji=emoji,
                label=label,
                style=discord.ButtonStyle.secondary,
                row=1,
                custom_id=f"lan:l:{slot_id}:{verdict}",
            )
        )
        self.slot_id = slot_id
        self.verdict = verdict

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["slot"]), match["verdict"])

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_length_vote(interaction, self.slot_id, self.verdict)


class LanRate(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:f:(?P<session>\d+):(?P<stars>[1-5])",
):
    def __init__(self, session_id: int, stars: int) -> None:
        super().__init__(
            discord.ui.Button(
                label=f"{stars} ⭐",
                style=discord.ButtonStyle.secondary,
                custom_id=f"lan:f:{session_id}:{stars}",
            )
        )
        self.session_id = session_id
        self.stars = stars

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["session"]), int(match["stars"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_lan_rating(interaction, self.session_id, self.stars)


class FeedbackComment(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:c:(?P<session>\d+)",
):
    def __init__(self, session_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                emoji="✍️",
                label="Write feedback",
                style=discord.ButtonStyle.primary,
                custom_id=f"lan:c:{session_id}",
            )
        )
        self.session_id = session_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["session"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_feedback_button(interaction, self.session_id)


class FeedbackModal(discord.ui.Modal, title="Feedback for the LAN"):
    def __init__(self, session_id: int, current: str, max_length: int) -> None:
        super().__init__()
        self.session_id = session_id
        self.text = discord.ui.TextInput(
            label="What was good? What should change?",
            style=discord.TextStyle.paragraph,
            default=current or None,
            required=False,
            max_length=max_length,
        )
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_feedback_text(interaction, self.session_id, self.text.value)


class CancelReason(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:x:(?P<slot>\d+)",
):
    """Under a cancelled game: opens a form to say what went wrong."""

    def __init__(self, slot_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                emoji="✍️",
                label="What went wrong?",
                style=discord.ButtonStyle.primary,
                custom_id=f"lan:x:{slot_id}",
            )
        )
        self.slot_id = slot_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["slot"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_reason_button(interaction, self.slot_id)


class CancelReasonModal(discord.ui.Modal, title="What went wrong?"):
    def __init__(self, slot_id: int, current: str, max_length: int) -> None:
        super().__init__()
        self.slot_id = slot_id
        self.text = discord.ui.TextInput(
            label="Shown to everyone, also at later LANs",
            placeholder="e.g. crashed on start, no LAN server, too few licences",
            default=current or None,
            required=False,
            max_length=max_length,
        )
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_reason_text(interaction, self.slot_id, self.text.value)


class GameNote(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"lan:n:(?P<slot>\d+)",
):
    """Under the rating: opens a form to write a note about the game."""

    def __init__(self, slot_id: int) -> None:
        super().__init__(
            discord.ui.Button(
                emoji="✍️",
                label="Add a note",
                style=discord.ButtonStyle.primary,
                row=1,
                custom_id=f"lan:n:{slot_id}",
            )
        )
        self.slot_id = slot_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):  # noqa: ANN001
        return cls(int(match["slot"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_note_button(interaction, self.slot_id)


class GameNoteModal(discord.ui.Modal, title="Your note about the game"):
    def __init__(self, slot_id: int, current: str, max_length: int) -> None:
        super().__init__()
        self.slot_id = slot_id
        self.text = discord.ui.TextInput(
            label="Shown to everyone, also at later LANs",
            placeholder="e.g. more fun in teams, set up the server before",
            style=discord.TextStyle.paragraph,
            default=current or None,
            required=False,
            max_length=max_length,
        )
        self.add_item(self.text)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await interaction.client.handle_note_text(interaction, self.slot_id, self.text.value)


ALL_DYNAMIC_ITEMS = (
    SuggestionVote, SlotVote, Rate, LengthVote, LanRate, FeedbackComment, CancelReason, GameNote,
)
