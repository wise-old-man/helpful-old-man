"""Private developer menu for the support channel."""

import asyncio
import typing as t
from contextlib import closing
from contextlib import suppress

import discord
from discord.ext import commands

from hom import utils
from hom.bot import Bot
from hom.cogs.api_keys import format_developer
from hom.cogs.api_keys import format_project
from hom.cogs.api_keys import issue_api_key
from hom.cogs.api_keys import send_revocation_log
from hom.config import Config
from hom.config import Constants
from hom.wom import ApiKeyDetails

Interaction = discord.Interaction[commands.Bot]
_busy: t.Set[int] = set()
_drafts: t.Dict[int, t.Tuple[str, str, asyncio.TimerHandle]] = {}


def clear_draft(user_id: int) -> None:
    draft = _drafts.pop(user_id, None)
    if draft:
        draft[2].cancel()


def manageable(key: ApiKeyDetails, keys: t.List[ApiKeyDetails]) -> bool:
    return (
        key.active
        and not key.master
        and key.suffix.isascii()
        and key.suffix.isalnum()
        and [k for k in keys if k.active and k.suffix == key.suffix] == [key]
    )


async def start_api_key_request(interaction: Interaction) -> None:
    if not isinstance(interaction.user, discord.Member) or interaction.user.bot:
        await interaction.response.send_message(
            "Only server members can use this menu.", ephemeral=True
        )
        return

    # A WOM lookup can outlast Discord's initial response deadline.
    await interaction.response.defer(ephemeral=True, thinking=True)
    developer = await t.cast(Bot, interaction.client).wom.developer_api_keys(
        str(interaction.user.id)
    )
    if developer is None:
        await interaction.edit_original_response(
            content="Could not load your API keys. Try again or ask a moderator.",
            view=KeyHelp(interaction.user.id),
        )
        return

    keys = sorted(developer.keys, key=lambda k: not k.active)
    await KeyMenu(interaction.user.id, keys).show(interaction)


class KeyHelp(discord.ui.View):
    def __init__(self, owner: int, *, timeout: int = 300) -> None:
        super().__init__(timeout=timeout)
        self.owner = owner

    async def interaction_check(self, interaction: discord.Interaction[t.Any]) -> bool:
        if (
            self.is_finished()
            or self.owner != interaction.user.id
            or interaction.channel_id != Config.HOM_SUPPORT_CHANNEL
        ):
            await interaction.response.send_message("This menu is unavailable.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Get Help", style=discord.ButtonStyle.secondary, row=1)
    async def help_ticket(
        self, interaction: Interaction, button: discord.ui.Button["KeyHelp"]
    ) -> None:
        await self.open_ticket(
            interaction, "Please tell us your project's name and what you need help with."
        )

    async def open_ticket(self, interaction: Interaction, instructions: str) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Opening your support ticket…", embed=None, view=None
        )
        await utils.create_ticket_for_user(
            interaction,
            f"{instructions} Never post your API key here.\n\n{Constants.FOOTER}",
            "Developer API Key",
        )
        await interaction.delete_original_response()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction: Interaction, _: discord.ui.Button["KeyHelp"]) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. No keys changed.", embed=None, view=None
        )


class KeyMenu(KeyHelp):
    def __init__(self, owner: int, keys: t.List[ApiKeyDetails], index: int = 0) -> None:
        super().__init__(owner)
        self.keys = keys
        self.index = index
        self.key = keys[index] if keys else None
        if any(k.active for k in keys):
            self.remove_item(self.create)
        else:
            self.remove_item(self.create_another)
        if self.key is None or not manageable(self.key, keys):
            self.remove_item(self.regenerate)
            self.remove_item(self.revoke)
        if len(keys) < 2:
            self.remove_item(self.previous)
            self.remove_item(self.next_key)
        self.previous.disabled = index == 0
        self.next_key.disabled = index >= len(keys) - 1

    async def show(self, interaction: Interaction) -> None:
        text = "Full keys are only sent by DM. Leaving this server revokes your keys."
        if self.key:
            status = "Active" if self.key.active else "Revoked"
            text += f"\n\n**{status}** · {self.index + 1} of {len(self.keys)}\n{format_project(self.key)}"
            if self.key.active and not manageable(self.key, self.keys):
                text += "\nThis key needs moderator assistance. Open a ticket for help."
        if not any(k.active for k in self.keys):
            text += "\n\nYou have no active keys. Choose **Create Key** to register a project."
        embed = discord.Embed(title="Your API keys", description=text)
        if interaction.response.is_done():
            await interaction.edit_original_response(embed=embed, view=self)
        else:
            await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Previous", row=2)
    async def previous(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        self.stop()
        await KeyMenu(self.owner, self.keys, self.index - 1).show(interaction)

    @discord.ui.button(label="Next", row=2)
    async def next_key(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        self.stop()
        await KeyMenu(self.owner, self.keys, self.index + 1).show(interaction)

    @discord.ui.button(label="Create Key", style=discord.ButtonStyle.success, row=0)
    async def create(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        await interaction.response.send_modal(ApiKeyModal(self.owner))

    @discord.ui.button(label="Create Another", style=discord.ButtonStyle.success, row=0)
    async def create_another(
        self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]
    ) -> None:
        await self.open_ticket(
            interaction,
            "Please describe your additional project and why you need more than one API key.",
        )

    @discord.ui.button(label="Regenerate", style=discord.ButtonStyle.primary, row=0)
    async def regenerate(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        await self.prompt(interaction, regenerate=True)

    @discord.ui.button(label="Revoke", style=discord.ButtonStyle.danger, row=0)
    async def revoke(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        await self.prompt(interaction, regenerate=False)

    async def prompt(self, interaction: Interaction, *, regenerate: bool) -> None:
        assert self.key
        self.stop()
        warning = "This permanently revokes the selected key."
        if regenerate:
            warning += " HOM will then create a replacement and DM it to you. If that fails, the old key stays revoked."
        await interaction.response.edit_message(
            content=f"{format_project(self.key)}\n{warning} Confirm within 60 seconds.",
            embed=None,
            view=KeyConfirmation(self.owner, self.key, regenerate),
            allowed_mentions=discord.AllowedMentions.none(),
        )


class KeyConfirmation(KeyHelp):
    def __init__(self, owner: int, key: ApiKeyDetails, regenerate: bool) -> None:
        super().__init__(owner, timeout=60)
        self.remove_item(self.help_ticket)
        self.key = key
        self.regenerate = regenerate
        self.confirm.label = "Confirm Regeneration" if regenerate else "Confirm Revocation"

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.danger, row=1)
    async def confirm(
        self, interaction: Interaction, _: discord.ui.Button["KeyConfirmation"]
    ) -> None:
        self.stop()
        await interaction.response.defer()
        await apply_request(
            interaction, self.key.application, selected=self.key, regenerate=self.regenerate
        )


class ApiKeyModal(discord.ui.Modal, title="Request an API key"):
    project: discord.ui.TextInput["ApiKeyModal"] = discord.ui.TextInput(
        label="Project name", max_length=25
    )
    description: discord.ui.TextInput["ApiKeyModal"] = discord.ui.TextInput(
        label="Project description", style=discord.TextStyle.paragraph, max_length=100
    )

    def __init__(self, owner: int) -> None:
        super().__init__(timeout=900)
        self.owner = owner
        draft = _drafts.get(owner)
        if draft:
            self.project.default, self.description.default = draft[:2]

    async def on_submit(self, interaction: discord.Interaction[t.Any]) -> None:
        if (
            interaction.user.id != self.owner
            or interaction.channel_id != Config.HOM_SUPPORT_CHANNEL
        ):
            await interaction.response.send_message("This form is unavailable.", ephemeral=True)
            return
        # The form was opened from a private component. Replace that menu on submit.
        await interaction.response.defer()
        project, description = self.project.value.strip(), self.description.value.strip()
        if not project or not description:
            await interaction.edit_original_response(
                content="Please enter a project name and description.", embed=None, view=None
            )
            return
        clear_draft(self.owner)
        timer = asyncio.get_running_loop().call_later(900, clear_draft, self.owner)
        _drafts[self.owner] = (project, description, timer)
        await apply_request(interaction, project, description=description)


async def apply_request(
    interaction: Interaction,
    project: str,
    *,
    description: t.Optional[str] = None,
    selected: t.Optional[ApiKeyDetails] = None,
    regenerate: bool = False,
) -> None:
    member = interaction.user
    if not isinstance(member, discord.Member) or member.bot or member.id in _busy:
        await interaction.edit_original_response(
            content="Request unavailable. Reopen Developer API Key.", view=None
        )
        return

    # Serialize submissions across all of this member's menus in this bot process.
    _busy.add(member.id)
    try:
        dm = await open_dm(interaction, member)
        if dm is None:
            return
        result = await change_key(
            interaction, member, dm, project, description, selected, regenerate
        )
        await interaction.edit_original_response(content=result, embed=None, view=None)
    finally:
        _busy.discard(member.id)


async def open_dm(interaction: Interaction, member: discord.Member) -> t.Optional[discord.Message]:
    try:
        return await member.send("Checking your Wise Old Man API key request…")
    except discord.HTTPException:
        embed = discord.Embed(title="How to enable server DMs", color=Constants.BLUE)
        embed.set_image(url="attachment://enable-dms.png")
        with closing(discord.File("hom/assets/enable-dms.png")) as file:
            await interaction.edit_original_response(
                content="I couldn't DM you. No key was changed. Enable **Direct Messages** in this server's **Privacy Settings** and try again.",
                embed=embed,
                attachments=[file],
                view=None,
            )
        return None


async def change_key(
    interaction: Interaction,
    member: discord.Member,
    dm: discord.Message,
    project: str,
    description: t.Optional[str],
    selected: t.Optional[ApiKeyDetails],
    regenerate: bool,
) -> str:
    wom = t.cast(Bot, interaction.client).wom
    discord_id = str(member.id)

    async def notice(message: str) -> str:
        with suppress(discord.HTTPException):
            await dm.edit(content=message)
        return message

    # Never trust a menu snapshot after the user has had time to change their keys.
    developer = await wom.developer_api_keys(discord_id)
    if developer is None:
        return await notice("Could not load your keys. No changes made. Please try again.")
    if selected is None:
        if any(k.active for k in developer.keys):
            return await notice(
                "You already have an active key. Reopen Developer API Key to manage it."
            )
    elif not manageable(selected, developer.keys):
        return await notice("That key is unavailable or ambiguous. Reopen Developer API Key.")

    warnings: t.List[str] = []
    messages: t.List[str] = []
    if selected:
        revoked = await wom.revoke_api_key(discord_id, selected.suffix)
        logged = await send_revocation_log(
            member.guild,
            format_developer(discord_id, [member.name]),
            [revoked] if revoked else [],
            int(revoked is None),
            f"{member.name} (self)",
        )
        if not logged:
            warnings.append("Could not write to the moderator log.")
        if revoked is None:
            return await notice(
                " ".join(["Revocation unconfirmed. Check your keys before retrying.", *warnings])
            )
        messages.append(f"Key ending in …{selected.suffix} was revoked.")
        if not regenerate:
            return await notice(" ".join(messages + warnings))

    details, issues = await issue_api_key(
        interaction, member, project, dm, self_service=True, description=description
    )
    if details:
        clear_draft(member.id)
        messages.append(f"Key ending in …{details.suffix} was sent by DM.")
    else:
        issues.append("Please contact a moderator if you need help.")
    return " ".join(messages + warnings + issues)
