"""Private developer menu for the support channel."""

import asyncio
import typing as t
from contextlib import closing
from contextlib import suppress

import discord
from discord.ext import commands

from hom import utils
from hom.bot import Bot
from hom.cogs.api_keys import API_KEY_REQUEST_DM
from hom.cogs.api_keys import format_developer
from hom.cogs.api_keys import format_project
from hom.cogs.api_keys import format_project_key
from hom.cogs.api_keys import issue_api_key
from hom.cogs.api_keys import send_revocation_log
from hom.config import Constants
from hom.wom import ApiKeyDetails

Interaction = discord.Interaction[commands.Bot]
MAX_ACTIVE_KEYS = 5
# Leave room for full project names, masks, dates and warnings in a 4096-character embed.
KEYS_PER_MENU = 22
_busy: t.Set[int] = set()
_drafts: t.Dict[int, t.Tuple[str, str, asyncio.TimerHandle]] = {}


def clear_draft(user_id: int) -> None:
    draft = _drafts.pop(user_id, None)
    if draft:
        draft[2].cancel()


def manageable(key: ApiKeyDetails, keys: t.List[ApiKeyDetails]) -> bool:
    return key.active and [k for k in keys if k.active and k.suffix == key.suffix] == [key]


async def start_api_key_request(interaction: Interaction) -> None:
    if not isinstance(interaction.user, discord.Member) or interaction.user.bot:
        await interaction.response.send_message(
            "Only server members can use this menu.",
            ephemeral=True,
            delete_after=Constants.SUPPORT_REPLY_SECONDS,
        )
        return

    # A WOM lookup can outlast Discord's initial response deadline.
    await interaction.response.defer(ephemeral=True, thinking=True)
    developer = await t.cast(Bot, interaction.client).wom.developer_api_keys(
        str(interaction.user.id)
    )
    if developer is None:
        help_view = KeyHelp(interaction.user.id)
        help_view.reply = await interaction.edit_original_response(
            content="Could not load your API keys. Try again or ask a moderator.",
            view=help_view,
        )
        return

    # WOM returns newest first. Send overflow immediately, without navigation buttons.
    active = [key for key in developer.keys if key.active]
    for start in range(0, max(1, len(active)), KEYS_PER_MENU):
        menu = KeyMenu(interaction.user.id, active, start)
        embed = menu.summary()
        if start == 0:
            menu.reply = await interaction.edit_original_response(embed=embed, view=menu)
        else:
            menu.reply = await interaction.followup.send(
                embed=embed, view=menu, ephemeral=True, wait=True
            )


class KeyHelp(discord.ui.View):
    def __init__(self, owner: int) -> None:
        super().__init__(timeout=Constants.SUPPORT_REPLY_SECONDS)
        self.owner = owner
        self.reply: t.Optional[discord.Message] = None

    async def on_timeout(self) -> None:
        if self.reply is not None:
            with suppress(discord.NotFound):
                await self.reply.delete()

    async def interaction_check(self, interaction: discord.Interaction[t.Any]) -> bool:
        if self.is_finished() or self.owner != interaction.user.id:
            await interaction.response.send_message(
                "This menu is unavailable.",
                ephemeral=True,
                delete_after=Constants.SUPPORT_REPLY_SECONDS,
            )
            return False
        return True

    @discord.ui.button(label="Open Support Ticket", style=discord.ButtonStyle.secondary, row=0)
    async def help_ticket(
        self, interaction: Interaction, button: discord.ui.Button["KeyHelp"]
    ) -> None:
        instructions = "Please tell us your project's name and what you need help with."
        # Keep the private menu available for another click if Discord rejects this one.
        try:
            await interaction.response.defer()
        except discord.NotFound as error:
            if error.code != 10062:
                raise
            return

        # Two clicks can both pass interaction_check while the first is being acknowledged.
        if self.is_finished():
            return
        self.stop()
        await interaction.edit_original_response(
            content="Opening your support ticket…", embed=None, view=None
        )
        await utils.create_ticket_for_user(
            interaction,
            f"{instructions} Never post your API key here.\n\n{Constants.FOOTER}",
            "Developer API Key",
        )
        await interaction.delete_original_response()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=2)
    async def cancel(self, interaction: Interaction, _: discord.ui.Button["KeyHelp"]) -> None:
        self.stop()
        await interaction.response.edit_message(
            content="Cancelled. No keys changed.",
            embed=None,
            view=None,
            delete_after=Constants.SUPPORT_REPLY_SECONDS,
        )


class KeyMenu(KeyHelp):
    def __init__(self, owner: int, active: t.List[ApiKeyDetails], start: int = 0) -> None:
        super().__init__(owner)
        # Discord allows up to 25 options. Check suffix uniqueness across the whole account.
        self.active = active[start : start + KEYS_PER_MENU]
        self.options = {k.suffix: k for k in self.active if manageable(k, active)}
        self.create.disabled = len(active) >= MAX_ACTIVE_KEYS
        self.revoke.disabled = not self.options
        # Discord adds inherited buttons first. Place support after the key actions.
        self.remove_item(self.help_ticket)
        self.add_item(self.help_ticket)

    def summary(self) -> discord.Embed:
        sections = ["Full keys are only sent by DM. Leaving this server revokes your keys."]
        if self.active:
            lines = ["**Active**"]
            for key in self.active:
                line = format_project(key, name_limit=100)
                if key.suffix not in self.options:
                    line += " · Ask a mod"
                lines.append(line)
            sections.append("\n".join(lines))
        else:
            sections.append(
                "You have no active keys. Choose **Create API Key** to register a project."
            )
        return discord.Embed(title="Your API keys", description="\n\n".join(sections))

    @discord.ui.button(label="Create API Key", style=discord.ButtonStyle.success, row=0)
    async def create(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        await interaction.response.send_modal(ApiKeyModal(self))

    @discord.ui.button(label="Revoke API Key", style=discord.ButtonStyle.danger, row=0)
    async def revoke(self, interaction: Interaction, _: discord.ui.Button["KeyMenu"]) -> None:
        if len(self.active) == 1:
            await KeyConfirmation.show(interaction, self.active[0], self.reply)
        else:
            selection = KeySelection(self.owner, self.options)
            selection.reply = self.reply
            await interaction.response.edit_message(view=selection)
        self.stop()


class KeySelection(KeyHelp):
    def __init__(self, owner: int, options: t.Dict[str, ApiKeyDetails]) -> None:
        super().__init__(owner)
        self.remove_item(self.help_ticket)
        self.options = options
        for key in options.values():
            self.choose_key.add_option(
                label=format_project_key(key, dropdown=True), value=key.suffix
            )

    @discord.ui.select(cls=discord.ui.Select, placeholder="Choose a key to revoke", row=1)
    async def choose_key(
        self, interaction: Interaction, select: discord.ui.Select["KeySelection"]
    ) -> None:
        await KeyConfirmation.show(interaction, self.options[select.values[0]], self.reply)
        self.stop()


class KeyConfirmation(KeyHelp):
    def __init__(self, owner: int, key: ApiKeyDetails) -> None:
        super().__init__(owner)
        self.remove_item(self.help_ticket)
        self.key = key

    @classmethod
    async def show(
        cls, interaction: Interaction, key: ApiKeyDetails, reply: t.Optional[discord.Message]
    ) -> None:
        prompt = cls(interaction.user.id, key)
        prompt.reply = reply
        await interaction.response.edit_message(
            content=f"{format_project(key)}\nThis permanently revokes the selected key.",
            embed=None,
            view=prompt,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Confirm Revocation", style=discord.ButtonStyle.danger, row=2)
    async def confirm(
        self, interaction: Interaction, _: discord.ui.Button["KeyConfirmation"]
    ) -> None:
        self.stop()
        await interaction.response.defer()
        await apply_request(interaction, self.key.application, selected=self.key)


class ApiKeyModal(discord.ui.Modal, title="Request an API key"):
    project: discord.ui.TextInput["ApiKeyModal"] = discord.ui.TextInput(
        label="Project name", max_length=100
    )
    description: discord.ui.TextInput["ApiKeyModal"] = discord.ui.TextInput(
        label="Project description", style=discord.TextStyle.paragraph, max_length=1000
    )

    def __init__(self, menu: KeyMenu) -> None:
        super().__init__(timeout=900)
        self.menu = menu
        self.owner = menu.owner
        draft = _drafts.get(self.owner)
        if draft:
            self.project.default, self.description.default = draft[:2]

    async def on_submit(self, interaction: discord.Interaction[t.Any]) -> None:
        if interaction.user.id != self.owner:
            await interaction.response.send_message(
                "This form is unavailable.",
                ephemeral=True,
                delete_after=Constants.SUPPORT_REPLY_SECONDS,
            )
            return
        # The form can outlive its menu. Use a new private reply if the menu expired.
        expired = self.menu.is_finished()
        self.menu.stop()
        await interaction.response.defer(ephemeral=True, thinking=expired)
        project, description = self.project.value.strip(), self.description.value.strip()
        if not project or not description:
            await finish_request(interaction, "Please enter a project name and description.")
            return
        clear_draft(self.owner)
        timer = asyncio.get_running_loop().call_later(900, clear_draft, self.owner)
        _drafts[self.owner] = (project, description, timer)
        await apply_request(interaction, project, description=description)


async def finish_request(interaction: Interaction, content: str) -> None:
    reply = await interaction.edit_original_response(content=content, embed=None, view=None)
    await reply.delete(delay=Constants.SUPPORT_REPLY_SECONDS)


async def apply_request(
    interaction: Interaction,
    project: str,
    *,
    description: t.Optional[str] = None,
    selected: t.Optional[ApiKeyDetails] = None,
) -> None:
    member = interaction.user
    if not isinstance(member, discord.Member) or member.id in _busy:
        await finish_request(interaction, "Request unavailable. Reopen Developer API Key.")
        return

    # Serialize submissions across all of this member's menus in this bot process.
    _busy.add(member.id)
    try:
        dm = await open_dm(interaction, member)
        if dm is None:
            return
        result = await change_key(interaction, member, dm, project, description, selected)
        await finish_request(interaction, result)
    finally:
        _busy.discard(member.id)


async def open_dm(interaction: Interaction, member: discord.Member) -> t.Optional[discord.Message]:
    try:
        return await member.send(API_KEY_REQUEST_DM)
    except discord.HTTPException:
        embed = discord.Embed(title="How to enable server DMs", color=Constants.BLUE)
        embed.set_image(url="attachment://enable-dms.png")
        with closing(discord.File("hom/assets/enable-dms.png")) as file:
            reply = await interaction.edit_original_response(
                content="I couldn't DM you. No key was changed. Enable **Direct Messages** in this server's **Privacy Settings** and try again.",
                embed=embed,
                attachments=[file],
                view=None,
            )
        await reply.delete(delay=Constants.SUPPORT_REPLY_SECONDS)
        return None


async def change_key(
    interaction: Interaction,
    member: discord.Member,
    dm: discord.Message,
    project: str,
    description: t.Optional[str],
    selected: t.Optional[ApiKeyDetails],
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
        if sum(k.active for k in developer.keys) >= MAX_ACTIVE_KEYS:
            return await notice(
                f"You have reached the limit of {MAX_ACTIVE_KEYS} active keys. "
                "Open a support ticket if you need another key."
            )
        details, warnings = await issue_api_key(
            interaction, member, project, dm, self_service=True, description=description
        )
        if details is None:
            return " ".join(warnings)
        clear_draft(member.id)
        return " ".join([f"API key for {format_project_key(details)} was sent by DM.", *warnings])

    if not manageable(selected, developer.keys):
        return await notice("That key is unavailable or ambiguous. Reopen Developer API Key.")

    revoked = await wom.revoke_api_key(discord_id, selected.suffix)
    logged = await send_revocation_log(
        member.guild,
        format_developer(discord_id, [member.name]),
        [revoked] if revoked else [],
        int(revoked is None),
        f"{member.name} (self)",
    )
    if revoked is None:
        result = (
            f"Could not confirm revocation of the API key for {format_project_key(selected)}. "
            "Check your keys before retrying."
        )
    else:
        result = f"API key for {format_project_key(selected)} was revoked."
    if not logged:
        result += " Could not write to the moderator log."
    return await notice(result)
