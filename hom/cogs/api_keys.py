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

MAX_CSV_BYTES = 1024 * 1024
MAX_DEVELOPERS = 5000


def read_developers(data: bytes) -> t.List[str]:
    """Validate the entire CSV before making any changes; preserve exact names."""
    if len(data) > MAX_CSV_BYTES:
        raise ValueError("The CSV must be no larger than 1 MiB.")
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")), strict=True)
        if not reader.fieldnames or reader.fieldnames.count("developer") != 1:
            raise ValueError("The CSV must contain a developer column.")
        developers: t.Dict[str, None] = {}
        for row in reader:
            developer = row.get("developer")
            if not developer or None in row:
                raise ValueError("Every CSV row must contain a non-empty developer value.")
            developers[developer] = None
            if len(developers) > MAX_DEVELOPERS:
                raise ValueError(f"The CSV may contain at most {MAX_DEVELOPERS} developers.")
        if not developers:
            raise ValueError("The CSV contains no developers.")
        return sorted(developers, key=lambda name: (name.casefold(), name))
    except (UnicodeDecodeError, csv.Error) as error:
        raise ValueError("Upload a valid UTF-8 CSV with a developer column.") from error


def member_names(member: discord.Member) -> t.Set[str]:
    names = {member.name}
    if member.discriminator != "0":
        names.add(str(member))
    return names


def match_developers(
    developers: t.List[str], members: t.List[discord.Member]
) -> t.Dict[str, t.List[discord.Member]]:
    matches: t.Dict[str, t.List[discord.Member]] = {name: [] for name in developers}
    for member in members:
        for name in member_names(member):
            if name in matches:
                matches[name].append(member)
    return matches


async def find_role_addition_dates(
    guild: discord.Guild,
    role_id: int,
    user_ids: t.Set[int],
    before: datetime.datetime,
) -> t.Dict[int, datetime.datetime]:
    """Find the earliest retained addition of the selected role for each matched user."""
    dates: t.Dict[int, datetime.datetime] = {}
    if not user_ids:
        return dates
    async for entry in guild.audit_logs(
        limit=None,
        action=discord.AuditLogAction.member_role_update,
        before=before,
        oldest_first=True,
    ):
        if entry.target is None:
            continue
        user_id = int(entry.target.id)
        if user_id not in user_ids:
            continue
        added_roles: t.List[discord.Role] = getattr(entry.after, "roles", [])
        if not any(role.id == role_id for role in added_roles):
            continue
        previous = dates.get(user_id)
        if previous is None or entry.created_at < previous:
            dates[user_id] = entry.created_at
    return dates


def valid_discord_id(value: str) -> bool:
    return (
        value.isascii()
        and value.isdecimal()
        and 17 <= len(value) <= 20
        and not value.startswith("0")
        and int(value) < 2**64
    )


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
            try:
                logged = await utils.send_log_message(
                    interaction, page + footer, mod=interaction.user, use_mod_username=True
                )
            except discord.HTTPException:
                logged = None
            if logged is None:
                warnings.append("Could not write to the moderator log.")
                break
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
        developers="UTF-8 CSV containing a developer column (for example devs.csv).",
        api_consumer_role="The API Consumer role to check and assign to matched users.",
        dry_run="Preview matches without updating keys (default: True). Set False to apply updates.",
        counts_only="Show category totals instead of individual usernames (default: False).",
    )
    @app_commands.command(
        name="link-user-api-keys",
        description="[Mod 🔒]: Link Discord users to their API keys.",
    )
    async def link_user_api_keys(
        self,
        interaction: discord.Interaction[commands.Bot],
        developers: discord.Attachment,
        api_consumer_role: discord.Role,
        dry_run: bool = True,
        counts_only: bool = False,
    ) -> None:
        await interaction.response.defer(ephemeral=True, thinking=True)

        if not await utils.mod_check(interaction):
            return

        assert interaction.guild
        guild = interaction.guild
        if not guild.me.guild_permissions.view_audit_log:
            await interaction.followup.send(
                "I need the View Audit Log permission to run this command. "
                "No API keys or roles were changed.",
                ephemeral=True,
            )
            return
        role_id = api_consumer_role.id
        if guild.get_role(role_id) is None:
            await interaction.followup.send(
                "The selected API Consumer role is no longer available in this server.",
                ephemeral=True,
            )
            return
        if guild.id in self.running_guilds:
            await interaction.followup.send(
                "A linking run is already in progress.", ephemeral=True
            )
            return

        self.running_guilds.add(guild.id)
        try:
            await self.link_users(interaction, developers, guild, role_id, dry_run, counts_only)
        finally:
            self.running_guilds.discard(guild.id)

    async def link_users(
        self,
        interaction: discord.Interaction[commands.Bot],
        attachment: discord.Attachment,
        guild: discord.Guild,
        role_id: int,
        dry_run: bool = True,
        counts_only: bool = False,
    ) -> None:
        started_at = datetime.datetime.now(datetime.timezone.utc)
        try:
            if attachment.size > MAX_CSV_BYTES:
                raise ValueError("The CSV must be no larger than 1 MiB.")
            developers = read_developers(await attachment.read())
        except (ValueError, discord.HTTPException) as error:
            message = (
                str(error) if isinstance(error, ValueError) else "Could not download the CSV."
            )
            await interaction.followup.send(message, ephemeral=True)
            return

        async def fetch_members() -> t.List[discord.Member]:
            return [member async for member in guild.fetch_members(limit=None)]

        try:
            members = await asyncio.wait_for(fetch_members(), timeout=120)
        except (discord.HTTPException, discord.ClientException, asyncio.TimeoutError):
            await interaction.followup.send(
                "Could not fetch the server members. Check the bot's Server Members Intent. "
                "No API keys were changed.",
                ephemeral=True,
            )
            return

        matches = match_developers(developers, members)
        matched_ids = {candidates[0].id for candidates in matches.values() if len(candidates) == 1}
        try:
            role_dates = await asyncio.wait_for(
                find_role_addition_dates(guild, role_id, matched_ids, started_at), timeout=120
            )
        except (discord.HTTPException, asyncio.TimeoutError):
            await interaction.followup.send(
                "Could not read the server audit log. Check the bot's View Audit Log permission. "
                "No API keys or roles were changed.",
                ephemeral=True,
            )
            return
        bot = t.cast(Bot, interaction.client)
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["developer", "status", "developerDiscordId", "updatedCount"])
        linked = updated = skipped = 0
        role_added: t.Set[int] = set()
        role_needed: t.Set[int] = set()
        role_actions: t.Dict[str, str] = {}
        creation_dates: t.Dict[str, str] = {}
        users_with_dates: t.Set[int] = set()
        users_without_dates: t.Set[int] = set()
        stopped = False
        deadline = time.monotonic() + 600
        for developer in developers:
            candidates = matches[developer]
            if stopped or time.monotonic() >= deadline:
                stopped = True
                writer.writerow([developer, "not_processed", "", ""])
                continue
            if len(candidates) != 1:
                skipped += 1
                status = "no_username_match" if not candidates else "ambiguous_username"
                writer.writerow([developer, status, "", ""])
                continue
            try:
                member = await guild.fetch_member(candidates[0].id)
            except discord.NotFound:
                skipped += 1
                writer.writerow([developer, "member_left", "", ""])
                continue
            except discord.HTTPException:
                stopped = True
                writer.writerow([developer, "member_fetch_failed", "", ""])
                continue
            if developer not in member_names(member):
                skipped += 1
                writer.writerow([developer, "username_changed", "", ""])
                continue
            role_date = role_dates.get(member.id)
            if role_date is not None:
                creation_dates[developer] = role_date.isoformat(timespec="milliseconds").replace(
                    "+00:00", "Z"
                )
                users_with_dates.add(member.id)
            else:
                users_without_dates.add(member.id)
            if not any(role.id == role_id for role in member.roles):
                if member.id in role_added:
                    role_actions[developer] = "added_earlier_in_run"
                elif dry_run:
                    role_needed.add(member.id)
                    role_actions[developer] = "would_add"
                else:
                    role = guild.get_role(role_id)
                    if role is None:
                        stopped = True
                        writer.writerow([developer, "role_unavailable", member.id, ""])
                        role_actions[developer] = "failed"
                        continue
                    try:
                        await member.add_roles(role, reason="Linking API key developer from CSV")
                    except discord.HTTPException:
                        skipped += 1
                        writer.writerow([developer, "role_add_failed", member.id, ""])
                        role_actions[developer] = "failed_or_unconfirmed"
                        continue
                    role_added.add(member.id)
                    role_actions[developer] = "added"
            else:
                role_actions[developer] = "already_has_role"
            if dry_run:
                linked += 1
                writer.writerow([developer, "would_link", member.id, ""])
                continue
            if developer in creation_dates:
                count = await bot.wom.link_developer_api_keys(
                    developer, member.id, created_at=creation_dates[developer]
                )
            else:
                count = await bot.wom.link_developer_api_keys(developer, member.id)
            if count is None:
                # A timeout may follow a committed update. Stop without blindly retrying.
                stopped = True
                writer.writerow([developer, "api_failed_or_unconfirmed", member.id, ""])
            elif count == 0:
                skipped += 1
                writer.writerow([developer, "no_api_keys_found", member.id, 0])
            else:
                linked += 1
                updated += count
                writer.writerow([developer, "linked", member.id, count])

        notice = (
            "Stopped early; see the report for failed or unprocessed rows. " if stopped else ""
        )
        if dry_run:
            summary = (
                f"**Dry run:** {linked} users would be linked; {skipped} skipped. "
                f"Would add the API Consumer role to {len(role_needed)} users. "
                "No API keys were changed and no roles were added. This checks server matches; "
                "it does not check whether those developers have keys in the database."
            )
        else:
            summary = (
                f"Linked {linked} developers ({updated} API key rows); skipped {skipped}. "
                f"Added the API Consumer role to {len(role_added)} users. "
                "Updates include revoked keys and replace any previous developerDiscordId values."
            )
        summary += (
            f"\nAudit log: {len(users_with_dates)} matched users have a role-addition date; "
            f"{len(users_without_dates)} have no retained date (createdAt left unchanged). "
            "Dates use the earliest retained addition of the selected role as a creation-date estimate. "
            "Discord retains audit entries for 45 days."
        )
        rows = list(csv.reader(io.StringIO(output.getvalue())))
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(rows[0] + ["roleAction", "createdAt"])
        writer.writerows(
            row + [role_actions.get(row[0], "not_checked"), creation_dates.get(row[0], "")]
            for row in rows[1:]
        )
        csv_content = output.getvalue()
        skipped_lines: t.List[str] = []
        reasons = {
            "no_username_match": "not found in server (possibly renamed or left)",
            "ambiguous_username": "multiple username matches",
            "member_left": "no longer in server",
            "member_fetch_failed": "could not recheck member",
            "username_changed": "username changed during this run",
            "role_add_failed": "could not add API Consumer role; keys not updated",
            "role_unavailable": "API Consumer role no longer exists",
            "no_api_keys_found": "no API keys found for this developer",
            "api_failed_or_unconfirmed": "API update failed or could not be confirmed",
            "not_processed": "not processed because the run stopped early",
        }
        status_counts: t.Counter[str] = Counter()
        for row in csv.DictReader(io.StringIO(csv_content)):
            status_counts[row["status"]] += 1
            if row["status"] in {"linked", "would_link"}:
                continue
            if counts_only:
                continue
            name = discord.utils.escape_markdown(row["developer"][:200].replace("\n", "\\n"))
            skipped_lines.append(f"- {name}: {reasons[row['status']]}")
        if counts_only:
            summary += "\n\n**Result counts:**\n" + "\n".join(
                f"- {reason[0].upper() + reason[1:]}: {status_counts[status]}"
                for status, reason in reasons.items()
            )
        report = discord.File(
            io.BytesIO(csv_content.encode("utf-8-sig")), filename="api-key-link-results.csv"
        )
        try:
            await interaction.followup.send(
                notice + summary,
                file=report,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        finally:
            report.close()
        if skipped_lines:
            message = "**Users not linked:**\n"
            for line in skipped_lines:
                if len(message) + len(line) + 1 > 1900:
                    await interaction.followup.send(
                        message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
                    )
                    message = "**Users not linked (continued):**\n"
                message += line + "\n"
            await interaction.followup.send(
                message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )


async def setup(bot: Bot) -> None:
    await bot.add_cog(ApiKeys())
