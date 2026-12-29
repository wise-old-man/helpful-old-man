import asyncio
import csv
import datetime
import io
import time
import typing as t
from collections import Counter

import discord
from discord import app_commands
from discord.ext import commands

from hom import utils
from hom.bot import Bot
from hom.config import Config
from hom.wom import ApiKeyDetails
from hom.wom import WomClient


def valid_discord_id(value: str) -> bool:
    return (
        value.isascii()
        and value.isdecimal()
        and 17 <= len(value) <= 20
        and not value.startswith("0")
        and int(value) < 2**64
    )


def read_discord_ids(data: bytes) -> t.List[str]:
    """Validate the complete CSV before checking members or modifying keys."""
    try:
        rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        header = next(rows, None) or []
        columns = [
            index
            for index, name in enumerate(header)
            if name.strip().casefold() in {"discordid", "discord_id", "requested_by"}
        ]
        if len(columns) != 1:
            raise ValueError(
                "Include exactly one Discord ID column (discordId, discord_id or requested_by)."
            )
        ids: t.Dict[str, None] = {}
        for row in rows:
            if not row:
                continue
            if len(row) != len(header):
                raise ValueError(f"Unexpected column count on line {rows.line_num}.")
            value = row[columns[0]].strip()
            if not value or value.casefold() == "null":
                continue
            if not valid_discord_id(value):
                raise ValueError(f"Invalid Discord ID on line {rows.line_num}.")
            ids[value] = None
    except (UnicodeDecodeError, csv.Error) as error:
        raise ValueError("Upload a valid UTF-8 CSV file.") from error
    if not ids:
        raise ValueError("The CSV contains no Discord IDs.")
    return list(ids)


class Leaver(t.NamedTuple):
    discord_id: str
    username: str
    suffixes: t.List[str]


async def has_left(guild: discord.Guild, discord_id: str) -> bool:
    """Only Discord's Unknown Member response confirms absence."""
    try:
        await guild.fetch_member(int(discord_id))
    except discord.NotFound as error:
        if error.code != 10007:
            raise
        return True
    return False


async def find_leavers(
    guild: discord.Guild, wom: WomClient, discord_ids: t.Sequence[str]
) -> t.List[Leaver]:
    leavers: t.List[Leaver] = []
    for discord_id in discord_ids:
        if guild.get_member(int(discord_id)) or not await has_left(guild, discord_id):
            continue
        developer = await wom.developer_api_keys(discord_id)
        if developer is None:
            raise ValueError(f"Could not check API keys for {discord_id}.")
        active = [key for key in developer.keys if key.active]
        counts = Counter(key.suffix for key in active)
        suffixes = [key.suffix for key in active if not key.master and counts[key.suffix] == 1]
        if suffixes:
            username = developer.usernames[0] if developer.usernames else "Unknown"
            leavers.append(Leaver(discord_id, username, suffixes))
    return leavers


def format_developer(discord_id: str, usernames: t.List[str]) -> str:
    target = f"<@{discord_id}>, `{discord_id}`"
    for username in usernames:
        safe_name = username.replace("`", "ˋ")
        target += f", `{safe_name}`"
    return target


def format_created(created_at: t.Optional[datetime.datetime]) -> str:
    return discord.utils.format_dt(created_at, style="D") if created_at else "Unknown"


def format_project(key: ApiKeyDetails) -> str:
    name = " ".join(key.application.splitlines()).replace("`", "ˋ")
    return f"Project: `{name[:500]}` (`…{key.suffix}`) {format_created(key.created_at)}"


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


class RevokeConfirmation(discord.ui.View):
    def __init__(self, moderator_id: int) -> None:
        super().__init__(timeout=60)
        self.moderator_id = moderator_id
        self.confirmed = False

    async def interaction_check(self, interaction: discord.Interaction[t.Any]) -> bool:
        if self.is_finished() or interaction.user.id != self.moderator_id:
            await interaction.response.send_message("This prompt is unavailable.", ephemeral=True)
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
    def __init__(self) -> None:
        self.running_guilds: t.Set[int] = set()

    @app_commands.guild_only()  # type: ignore
    @app_commands.describe(
        discord_id="Discord user ID of the developer",
        show_inactive="Include revoked keys alongside active keys (default: False).",
    )
    @app_commands.command(
        name="view-api-keys",
        description="[Mod 🔒]: Show a developer's projects and API key suffixes in this channel.",
    )
    async def view_api_keys(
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
                    content=f"{reason} `…{suffix}` for {target}. No keys were revoked.",
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                return
            view.confirm.label = "Revoke key"
            question = f"Revoke only the API key ending in `…{suffix}` for {target}?"
        elif not keys:
            await interaction.edit_original_response(
                content=f"No active API keys for {target}.",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return
        else:
            question = f"Revoke all active API keys for {target}? **{len(keys)}** active."

        # Keep the original command reply public and the confirmation buttons private.
        await interaction.edit_original_response(content="Awaiting moderator confirmation…")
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
            await preview.delete(delay=60)
        prompt = await interaction.followup.send(
            f"{question} This cannot be undone. Confirm within 60 seconds.",
            embed=discord.Embed(description=pages[-1]),
            view=view,
            ephemeral=True,
            wait=True,
        )
        expired = await view.wait()
        if expired or not view.confirmed:
            status = "Confirmation expired" if expired else "Cancelled"
            await interaction.delete_original_response()
            await prompt.edit(content=f"{status}. No keys were revoked.", embed=None, view=None)
            return

        await prompt.delete()
        await interaction.edit_original_response(content="Revoking API keys…")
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
                replies = [f"Revoked the API key ending in `…{suffix}` ({date}) for {target}."]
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
            dm = await requester.send("Generating API key...")
        except discord.HTTPException:
            await private_error(
                f"Could not DM {requester.mention}. Ask them to enable DMs. No key was created.",
            )
            return

        bot = t.cast(Bot, interaction.client)
        created = await bot.wom.create_api_key(requester.id, requester.name, project)
        if created is None or len(created.key) <= 4:
            try:
                await dm.edit(content="Could not confirm API key creation. Contact a moderator.")
            except discord.HTTPException:
                pass
            await private_error(
                "Could not confirm key creation. Check the developer’s keys before retrying.",
            )
            return

        key = created.key
        timestamp = format_created(created.created_at)
        name = discord.utils.escape_markdown(project)
        warnings: t.List[str] = []
        details = ApiKeyDetails(project, key[-4:], True, created.created_at)
        code_project = project.replace("`", "ˋ")
        message = (
            f"**API Key Created**\n{format_project(details)}\n"
            f"Requested by: {requester.mention}, `{requester.id}`, `{requester.name}`"
        )
        try:
            await dm.edit(
                content=(
                    f"Wise Old Man API key for `{code_project}`:\n`{key}`\n\n"
                    "<https://docs.wiseoldman.net/api#rate-limits--api-keys>"
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            warnings.append("Key created but DM delivery failed. Revoke the key before retrying.")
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
                    warnings.append("Could not assign the API Consumer role. Assign it manually.")

        try:
            logged = await utils.send_log_message(
                interaction, message, mod=interaction.user, use_mod_username=True
            )
        except discord.HTTPException:
            logged = None
        if logged is None:
            warnings.append("Could not write to the moderator log.")

        if not delivered:
            await private_error(" ".join(warnings))
            return

        await interaction.edit_original_response(
            embed=discord.Embed(
                color=0x64D85B,
                description=(
                    f'✅ API key created for "{name}" (`…{key[-4:]}`, {timestamp}). '
                    f"A DM has been sent to {requester.mention}."
                ),
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if warnings:
            await interaction.followup.send(" ".join(warnings), ephemeral=True)

    @app_commands.guild_only()  # type: ignore
    @app_commands.describe(
        discord_ids="UTF-8 CSV with a discordId, discord_id or requested_by column (up to 1 MiB).",
        apply="Request confirmation to revoke the listed keys. Defaults to preview only.",
    )
    @app_commands.command(
        name="revoke-server-leavers",
        description="[Mod 🔒]: Preview or revoke API keys for users who left this server.",
    )
    async def revoke_server_leavers(
        self,
        interaction: discord.Interaction[commands.Bot],
        discord_ids: discord.Attachment,
        apply: bool = False,
    ) -> None:
        if not await utils.mod_check(interaction):
            return
        assert interaction.guild
        guild = interaction.guild
        if guild.id in self.running_guilds:
            await interaction.response.send_message(
                "A server leaver check is already running.", ephemeral=True
            )
            return
        self.running_guilds.add(guild.id)
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            try:
                if discord_ids.size > 1024 * 1024:
                    raise ValueError("Upload a CSV no larger than 1 MiB.")
                ids = read_discord_ids(await discord_ids.read())
                leavers = await asyncio.wait_for(
                    find_leavers(guild, t.cast(Bot, interaction.client).wom, ids), timeout=300
                )
            except (discord.HTTPException, asyncio.TimeoutError, ValueError) as error:
                reason = (
                    str(error)
                    if isinstance(error, ValueError)
                    else "Could not download the CSV or complete the membership checks."
                )
                await interaction.edit_original_response(content=f"{reason} No keys were revoked.")
                return
            await self.review_leavers(interaction, leavers, apply)
        finally:
            self.running_guilds.discard(guild.id)

    async def review_leavers(
        self,
        interaction: discord.Interaction[commands.Bot],
        leavers: t.List[Leaver],
        apply: bool,
    ) -> None:
        if not leavers:
            await interaction.edit_original_response(
                content="No server leavers with eligible active keys."
            )
            return

        count = sum(len(user.suffixes) for user in leavers)
        heading = f"API keys to revoke: {count}. Server leavers: {len(leavers)}."
        lines = [
            f"{user.discord_id} ({' '.join(user.username.split())}) — keys: {len(user.suffixes)}"
            for user in leavers
        ]
        view = RevokeConfirmation(interaction.user.id) if apply else None
        heading += (
            " Confirm within 60 seconds. This cannot be undone."
            if apply
            else " Preview only. No keys were revoked."
        )
        report = "\n".join(lines)
        attachments: t.List[discord.File] = []
        if len(heading) + len(report) + 10 <= 2000:
            heading += "\n```\n" + report.replace("`", "ˋ") + "\n```"
        else:
            attachments.append(discord.File(io.BytesIO(report.encode()), filename="leavers.txt"))
        await interaction.edit_original_response(
            content=heading,
            attachments=attachments,
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        if view is None:
            return
        if await view.wait() or not view.confirmed:
            await interaction.edit_original_response(
                content="Cancelled or expired. No keys were revoked.", view=None, attachments=[]
            )
            return

        assert interaction.guild
        await interaction.edit_original_response(
            content="Rechecking membership and revoking keys…", view=None, attachments=[]
        )
        wom = t.cast(Bot, interaction.client).wom
        revoked = 0
        results: t.List[str] = []
        deadline = time.monotonic() + 420
        for user in leavers:
            try:
                if time.monotonic() >= deadline:
                    break
                absent = await has_left(interaction.guild, user.discord_id)
            except (discord.HTTPException, asyncio.TimeoutError):
                results.append(f"{user.discord_id}: membership check failed, skipped")
                continue
            if not absent:
                results.append(f"{user.discord_id}: rejoined, skipped")
                continue
            confirmed = 0
            for suffix in user.suffixes:
                if time.monotonic() >= deadline:
                    break
                if await wom.revoke_api_key(user.discord_id, suffix) is not None:
                    confirmed += 1
            revoked += confirmed
            results.append(f"{user.discord_id}: {confirmed}/{len(user.suffixes)} confirmed")

        summary = f"Confirmed {revoked} of {count} API key revocations for server leavers."
        if len(results) < len(leavers):
            summary += f" Time limit reached. {len(leavers) - len(results)} users not processed."
        if revoked < count:
            summary += " Run a new preview to check remaining keys."
        pages = [summary]
        for line in results:
            if len(pages[-1]) + len(line) + 1 > 1900:
                pages.append("")
            pages[-1] += "\n" + line
        for index, page in enumerate(pages):
            if index == 0:
                await interaction.edit_original_response(content=page)
            else:
                await interaction.followup.send(page, ephemeral=True)
            try:
                logged = await utils.send_log_message(
                    interaction,
                    "**Server leaver API keys**\n" + page,
                    mod=interaction.user,
                    use_mod_username=True,
                )
            except discord.HTTPException:
                logged = None
            if logged is None:
                await interaction.followup.send(
                    "Could not write to the moderator log.", ephemeral=True
                )


async def setup(bot: Bot) -> None:
    await bot.add_cog(ApiKeys())
