import datetime
import typing as t
from contextlib import suppress

import discord
from discord import app_commands
from discord.ext import commands

from hom import utils
from hom.bot import Bot
from hom.config import Config
from hom.config import Constants
from hom.wom import ApiKeyDetails

API_KEY_REQUEST_DM = "Processing your Wise Old Man API key request"
API_KEY_REVOCATION_WARNING = (
    "Your API keys will be revoked if you leave the Wise Old Man Discord server. "
    "Please stay in the server so it is easier for us to contact you if needed."
)


def valid_discord_id(value: str) -> bool:
    return (
        value.isascii()
        and value.isdecimal()
        and 17 <= len(value) <= 20
        and not value.startswith("0")
        and int(value) < 2**64
    )


async def has_left(guild: discord.Guild, discord_id: str) -> bool:
    """Only Discord's Unknown Member response confirms absence."""
    try:
        await guild.fetch_member(int(discord_id))
    except discord.NotFound as error:
        if error.code != 10007:
            raise
        return True
    return False


def format_developer(discord_id: str, usernames: t.List[str]) -> str:
    target = f"<@{discord_id}>, `{discord_id}`"
    for username in usernames:
        safe_name = username.replace("`", "ˋ")
        target += f", `{safe_name}`"
    return target


def format_created(created_at: t.Optional[datetime.datetime]) -> str:
    return discord.utils.format_dt(created_at, style="D") if created_at else "Unknown"


def masked_key(suffix: str) -> str:
    return "•" * 8 + suffix[-4:]


def format_project_key(
    key: ApiKeyDetails, *, name_limit: int = 500, dropdown: bool = False
) -> str:
    name = " ".join(key.application.splitlines()).replace("`", "ˋ")
    mask = masked_key(key.suffix)
    if dropdown:
        # Option labels are plain text and limited to 100 characters.
        ending = f" ({mask})"
        return name[: 100 - len(ending)] + ending
    return f"`{name[:name_limit]}` (`{mask}`)"


def format_project(key: ApiKeyDetails, *, name_limit: int = 500) -> str:
    label = format_project_key(key, name_limit=name_limit)
    return f"Project: {label} {format_created(key.created_at)}"


async def send_revocation_log(
    guild: discord.Guild,
    target: str,
    projects: t.List[ApiKeyDetails],
    failed: int,
    moderator: str,
) -> bool:
    """Use the same project details and attribution for manual and automatic revocations."""
    channel = utils.get_channel(guild, Config.HOM_MOD_LOG_CHANNEL)
    if channel is None:
        return False

    heading = "**API Keys Revoked**" if projects else "**API Key Revocation Failed**"
    footer = f"\nDeveloper: {target}"
    if failed:
        footer += f"\nUnconfirmed revocations: {failed}"

    # Keep each project line intact across Discord's embed description limit.
    pages = [heading]
    for key in projects:
        line = format_project(key)
        if len(pages[-1]) + len(line) + len(footer) + 1 > 4096:
            pages.append(heading)
        pages[-1] += f"\n{line}"
    for page in pages:
        embed = discord.Embed(description=page + footer)
        embed.set_footer(text=f"Mod: {moderator}")
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return False
    return True


async def issue_api_key(
    interaction: discord.Interaction[commands.Bot],
    requester: discord.Member,
    project: str,
    dm: discord.Message,
    *,
    self_service: bool = False,
    description: t.Optional[str] = None,
) -> t.Tuple[t.Optional[ApiKeyDetails], t.List[str]]:
    """Deliver the secret only to the preflight DM and return masked details."""
    bot = t.cast(Bot, interaction.client)
    created = await bot.wom.create_api_key(requester.id, requester.name, project)
    if created is None:
        try:
            await dm.edit(content="Could not confirm API key creation. Contact a moderator.")
        except discord.HTTPException:
            pass
        if self_service:
            return None, [
                "Could not confirm key creation. Check Developer API Key before retrying."
            ]
        return None, [
            "Could not confirm key creation. Check the developer’s keys before retrying."
        ]

    key = created.key
    warnings: t.List[str] = []
    details = ApiKeyDetails(project, key[-4:], True, created.created_at)
    label = format_project_key(details)
    title = "API Key Created (self)" if self_service else "API Key Created"
    secret = f"||`{key}`||"
    message = (
        f"**{title}**\n{format_project(details)}\n"
        f"Requested by: {requester.mention}, `{requester.id}`, `{requester.name}`"
    )
    if description:
        message += "\nDescription: " + discord.utils.escape_markdown(
            " ".join(description.splitlines())
        )
    dm_content = (
        f"Wise Old Man API key for {label}:\n{secret}\n\n"
        "<https://docs.wiseoldman.net/api#rate-limits--api-keys>"
    )
    if self_service:
        dm_content += f"\n\n{API_KEY_REVOCATION_WARNING}"
    try:
        await dm.edit(
            content=dm_content,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException:
        warnings.append(
            f"API key for {label} was created but DM delivery failed. "
            "Revoke that key before retrying."
        )
        message += "\nDM delivery failed."
        delivered = False
    else:
        delivered = True
        role = requester.guild.get_role(Config.HOM_API_CONSUMER_ROLE)
        if role is None:
            warnings.append("The API Consumer role is not configured correctly.")
        elif role not in requester.roles:
            try:
                await requester.add_roles(role, reason="Received a Wise Old Man API key")
            except discord.HTTPException:
                warnings.append(
                    "Could not assign the API Consumer role. A moderator can add it manually."
                )

    try:
        logged = await utils.send_log_message(
            interaction,
            message,
            mod=interaction.client.user if self_service else interaction.user,
            use_mod_username=True,
        )
    except discord.HTTPException:
        logged = None
    if logged is None:
        warnings.append("Could not write to the moderator log.")

    return details if delivered else None, warnings


class RevokeConfirmation(discord.ui.View):
    def __init__(self, moderator_id: int) -> None:
        super().__init__(timeout=Constants.SUPPORT_REPLY_SECONDS)
        self.moderator_id = moderator_id
        self.confirmed = False

    async def interaction_check(self, interaction: discord.Interaction[t.Any]) -> bool:
        if self.is_finished() or interaction.user.id != self.moderator_id:
            await interaction.response.send_message(
                "This prompt is unavailable.",
                ephemeral=True,
                delete_after=Constants.SUPPORT_REPLY_SECONDS,
            )
            return False
        return await utils.mod_check(interaction)

    @discord.ui.button(label="Revoke all", style=discord.ButtonStyle.danger)
    async def confirm(
        self,
        interaction: discord.Interaction[commands.Bot],
        _: discord.ui.Button["RevokeConfirmation"],
    ) -> None:
        self.confirmed = True
        self.stop()
        await interaction.response.defer()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(
        self,
        interaction: discord.Interaction[commands.Bot],
        _: discord.ui.Button["RevokeConfirmation"],
    ) -> None:
        self.stop()
        await interaction.response.defer()


class ApiKeys(commands.Cog):
    @app_commands.guild_only()  # type: ignore
    @app_commands.describe(
        discord_id="Discord user ID of the developer",
        show_inactive="Include revoked keys alongside active keys (default: False).",
    )
    @app_commands.command(
        name="list-api-keys",
        description="[Mod 🔒]: Show a developer's projects and API key suffixes in this channel.",
    )
    async def list_api_keys(
        self,
        interaction: discord.Interaction[commands.Bot],
        discord_id: str,
        show_inactive: bool = False,
    ) -> None:
        if not await utils.mod_check(interaction, ephemeral=False):
            return

        discord_id = discord_id.strip()
        if not valid_discord_id(discord_id):
            await interaction.response.send_message("Enter a numeric Discord user ID.")
            return

        await interaction.response.defer(thinking=True)
        developer = await t.cast(Bot, interaction.client).wom.developer_api_keys(discord_id)
        if developer is None:
            await interaction.edit_original_response(content="Could not retrieve API keys.")
            return

        target = format_developer(discord_id, developer.usernames)
        mentions = discord.AllowedMentions.none()
        keys = [key for key in developer.keys if key.active or show_inactive]
        if not keys:
            message = "No API keys found" if show_inactive else "No active API keys"
            await interaction.edit_original_response(
                content=f"{message} for {target}.", allowed_mentions=mentions
            )
            return

        header = f"Developer: {target}"
        pages = [header]
        for active, label in ((True, "Active"), (False, "Revoked")):
            section = f"\n\n**{label}**"
            for key in keys:
                if key.active != active:
                    continue
                line = "\n" + format_project(key)
                if len(pages[-1]) + len(section) + len(line) > 4096:
                    pages.append(header)
                    section = f"\n\n**{label}**"
                pages[-1] += section + line
                section = ""

        for index, page in enumerate(pages):
            embed = discord.Embed(title="API Keys", description=page)
            if index == 0:
                await interaction.edit_original_response(embed=embed, allowed_mentions=mentions)
            else:
                await interaction.followup.send(embed=embed, allowed_mentions=mentions)

    @app_commands.guild_only()  # type: ignore
    @app_commands.describe(
        discord_id="Discord user ID of the developer whose keys to revoke",
        suffix="Last four characters of one key. Omit to revoke all active keys.",
    )
    @app_commands.command(
        name="revoke-api-key",
        description="[Mod 🔒]: Revoke one or all active API keys for a Discord user.",
    )
    async def revoke_api_key(
        self,
        interaction: discord.Interaction[commands.Bot],
        discord_id: str,
        suffix: t.Optional[app_commands.Range[str, 4, 4]] = None,
    ) -> None:
        if not await utils.mod_check(interaction):
            return

        discord_id = discord_id.strip()
        if not valid_discord_id(discord_id):
            await interaction.response.send_message(
                "Enter a numeric Discord user ID.", ephemeral=True
            )
            return

        if suffix is not None and not (len(suffix) == 4 and suffix.isascii() and suffix.isalnum()):
            await interaction.response.send_message(
                "Enter the last four letters or digits of the key.", ephemeral=True
            )
            return

        await interaction.response.defer(thinking=True)
        wom = t.cast(Bot, interaction.client).wom
        developer = await wom.developer_api_keys(discord_id)
        if developer is None:
            await interaction.delete_original_response()
            await interaction.followup.send(
                "Could not retrieve API keys. No keys were revoked.", ephemeral=True
            )
            return
        keys = [key for key in developer.keys if key.active]
        target = format_developer(discord_id, developer.usernames)

        view = RevokeConfirmation(interaction.user.id)
        if suffix is not None:
            keys = [key for key in keys if key.suffix == suffix]
            if len(keys) != 1:
                reason = "Multiple active keys match" if keys else "No active key matches"
                await interaction.edit_original_response(
                    content=f"{reason} `{masked_key(suffix)}` for {target}. No keys were revoked.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            view.confirm.label = "Revoke key"
            question = f"Revoke this API key for {target}?"
        elif not keys:
            await interaction.edit_original_response(
                content=f"No active API keys for {target}.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        else:
            question = f"Revoke all active API keys for {target}? **{len(keys)}** active."

        # Keep the original command reply public and the confirmation buttons private.
        await interaction.edit_original_response(content="Awaiting moderator confirmation")
        pages = [""]
        for key in keys:
            line = format_project(key)
            if len(pages[-1]) + len(line) + 1 > 4096:
                pages.append("")
            pages[-1] += line + "\n"

        # Show all selected keys before enabling confirmation on the last page.
        for page in pages[:-1]:
            preview = await interaction.followup.send(
                embed=discord.Embed(description=page), ephemeral=True, wait=True
            )
            await preview.delete(delay=Constants.SUPPORT_REPLY_SECONDS)
        prompt = await interaction.followup.send(
            f"{question} This cannot be undone.",
            embed=discord.Embed(description=pages[-1]),
            view=view,
            ephemeral=True,
            wait=True,
        )
        expired = await view.wait()
        if expired or not view.confirmed:
            await interaction.delete_original_response()
            if expired:
                with suppress(discord.NotFound):
                    await prompt.delete()
            else:
                await prompt.edit(
                    content="Cancelled. No keys were revoked.", embed=None, view=None
                )
                await prompt.delete(delay=Constants.SUPPORT_REPLY_SECONDS)
            return

        await prompt.delete()
        await interaction.edit_original_response(content="Revoking API keys")
        projects: t.List[ApiKeyDetails] = []
        for key in keys:
            revoked = await wom.revoke_api_key(discord_id, key.suffix)
            if revoked is not None:
                projects.append(revoked)

        result = f"Revoked {len(projects)} of {len(keys)} active API keys for {target}."
        failed = len(keys) - len(projects)
        warnings: t.List[str] = []
        if failed:
            warnings.append(
                "Some revocations could not be confirmed. Run /revoke-api-key again to check."
            )

        assert interaction.guild
        if not await send_revocation_log(
            interaction.guild, target, projects, failed, interaction.user.name
        ):
            warnings.append("Could not write to the moderator log.")
        if projects:
            if suffix is not None:
                date = format_created(projects[0].created_at)
                label = format_project_key(projects[0])
                replies = [f"Revoked the API key for {label} ({date}). Developer: {target}."]
            else:
                replies = [result]
                for key in projects:
                    line = format_project(key)
                    if len(replies[-1]) + len(line) + 1 > 2000:
                        replies.append(line)
                    else:
                        replies[-1] += f"\n{line}"
            mentions = discord.AllowedMentions.none()
            await interaction.edit_original_response(content=replies[0], allowed_mentions=mentions)
            for reply in replies[1:]:
                await interaction.followup.send(reply, allowed_mentions=mentions)
        else:
            await interaction.delete_original_response()
            warnings.insert(0, result)
        if warnings:
            await interaction.followup.send(" ".join(warnings), ephemeral=True)

    @app_commands.guild_only()  # type: ignore
    @app_commands.describe(project="Project name", requester="Developer who will receive the key")
    @app_commands.command(
        name="create-api-key",
        description="[Mod 🔒]: Create a Wise Old Man API key and DM it to the developer.",
    )
    async def create_api_key(
        self,
        interaction: discord.Interaction[commands.Bot],
        project: app_commands.Range[str, 1, 100],
        requester: discord.Member,
    ) -> None:
        if not await utils.mod_check(interaction):
            return

        project = project.strip()
        if not project or requester.bot:
            await interaction.response.send_message(
                "Provide a project name and select a human developer.", ephemeral=True
            )
            return

        # Discord preserves the initial response visibility when editing the embed.
        await interaction.response.defer(thinking=True)

        async def private_error(reason: str) -> None:
            await interaction.delete_original_response()
            await interaction.followup.send(reason, ephemeral=True)

        try:
            dm = await requester.send(API_KEY_REQUEST_DM)
        except discord.HTTPException:
            await private_error(
                f"Could not DM {requester.mention}. Ask them to enable DMs. No key was created.",
            )
            return

        details, warnings = await issue_api_key(interaction, requester, project, dm)
        if details is None:
            await private_error(" ".join(warnings))
            return

        timestamp = format_created(details.created_at)
        label = format_project_key(details)
        await interaction.edit_original_response(
            embed=discord.Embed(
                color=0x64D85B,
                description=(
                    f"✅ API key created for {label} ({timestamp}). "
                    f"A DM has been sent to {requester.mention}."
                ),
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if warnings:
            await interaction.followup.send(" ".join(warnings), ephemeral=True)


async def setup(bot: Bot) -> None:
    await bot.add_cog(ApiKeys())
