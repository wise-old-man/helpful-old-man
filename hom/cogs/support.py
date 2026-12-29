import asyncio
import logging
import re
import typing as t
from collections import Counter

import discord
from discord import AppCommandType
from discord import app_commands
from discord.ext import commands

from hom import utils
from hom.bot import Bot
from hom.cogs import views
from hom.cogs.api_keys import format_developer
from hom.cogs.api_keys import has_left
from hom.cogs.api_keys import send_revocation_log
from hom.config import Config
from hom.config import Constants
from hom.wom import ApiKeyDetails

__all__ = ("Support",)


class Support(commands.GroupCog, name="support"):
    def __init__(self, bot: Bot) -> None:
        super().__init__()
        self.bot = bot
        self.support_footer = (
            "As a reminder, all moderators and admins in this server volunteer to help in their "
            "free time.\nWe appreciate your patience."
        )

        self.bot.tree.add_command(
            app_commands.ContextMenu(
                name="Support Redirect",
                callback=self.support_redirect,
                type=AppCommandType.message,
            )
        )

        self.bot.tree.add_command(
            app_commands.ContextMenu(
                name="Awaiting Response",
                callback=self.awaiting_response,
                type=AppCommandType.message,
            )
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        channel = message.channel
        if (
            message.author.bot
            or not isinstance(channel, discord.TextChannel)
            or channel.category_id != Config.HOM_TICKET_CATEGORY
            or not channel.overwrites_for(message.author).view_channel
        ):
            return

        # Discord can omit blocked pings from the resolved mentions.
        if message.raw_role_mentions or re.search(r"(?<!\w)@(?:here|everyone)\b", message.content):
            await channel.send(
                "> As a reminder, all moderators and admins in this server volunteer to assist "
                "in their free time. We appreciate your patience."
            )

    @commands.Cog.listener("on_raw_member_remove")
    async def revoke_departing_member_keys(self, payload: discord.RawMemberRemoveEvent) -> None:
        guild = self.bot.get_guild(payload.guild_id)
        # Scope automatic revocation to the server with our configured moderator role.
        if guild is None or guild.get_role(Config.HOM_MOD_ROLE) is None:
            return

        user = payload.user
        discord_id = str(user.id)
        had_role = isinstance(user, discord.Member) and any(
            role.id == Config.HOM_API_CONSUMER_ROLE for role in user.roles
        )
        description = (
            f"{user.mention} has left the Discord server. "
            "They had the API Consumer role when they left."
        )
        embed = discord.Embed(
            title="API Consumer left the server",
            description=description,
            color=Constants.ORANGE,
        )
        embed.add_field(name="Username", value=user.name)
        embed.add_field(name="User ID", value=discord_id)

        projects = None
        suffixes: t.List[str] = []
        developer = await self.bot.wom.developer_api_keys(discord_id)
        if developer is None:
            logging.warning("API key lookup failed for departing user %s", discord_id)
            embed.colour = discord.Colour(Constants.RED)
            embed.add_field(
                name="Manual review required",
                value="Unable to retrieve API keys. Check `/list-api-keys`.",
                inline=False,
            )
        else:
            suffixes = [key.suffix for key in developer.keys if key.active]
            if not suffixes:
                embed.description = description + "\n\nThere were no active API keys to revoke."
            else:
                projects = await self.revoke_departure_keys(guild, discord_id, suffixes, embed)

        if had_role:
            await self.log_consumer_departure(guild, discord_id, embed)
        if projects is not None and developer is not None:
            target = format_developer(discord_id, developer.usernames or [user.name])
            failed = len(suffixes) - len(projects)
            if not await send_revocation_log(guild, target, projects, failed, guild.me.name):
                logging.warning("Could not log automatic API key revocations for %s", discord_id)

    async def log_consumer_departure(
        self, guild: discord.Guild, discord_id: str, embed: discord.Embed
    ) -> None:
        log_channel = utils.get_channel(guild, Config.HOM_MOD_LOG_CHANNEL)
        if log_channel is None:
            logging.warning("Missing moderator log for departure %s: %s", discord_id, embed.title)
            return
        try:
            await log_channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logging.exception("Could not log departure %s: %s", discord_id, embed.title)

    async def revoke_departure_keys(
        self,
        guild: discord.Guild,
        discord_id: str,
        suffixes: t.List[str],
        embed: discord.Embed,
    ) -> t.Optional[t.List[ApiKeyDetails]]:
        """Return confirmed projects, or None when no revocation was attempted."""
        try:
            if not await has_left(guild, discord_id):
                embed.set_footer(text="Member rejoined. No API keys were revoked.")
                return None
        except (discord.HTTPException, asyncio.TimeoutError):
            logging.warning("Could not verify membership for departing user %s", discord_id)
            embed.colour = discord.Colour(Constants.RED)
            embed.add_field(
                name="Manual review required",
                value="Could not verify membership. No keys were revoked. Check `/list-api-keys`.",
                inline=False,
            )
            return None

        # WOM cannot distinguish active keys sharing a suffix for the same user.
        unique = [suffix for suffix, count in Counter(suffixes).items() if count == 1]
        projects: t.List[ApiKeyDetails] = []
        for suffix in unique:
            revoked = await self.bot.wom.revoke_api_key(discord_id, suffix)
            if revoked is not None:
                projects.append(revoked)

        failed = len(suffixes) - len(projects)
        if failed:
            logging.warning(
                "Confirmed %s of %s revocations for departing user %s",
                len(projects),
                len(suffixes),
                discord_id,
            )
        if not unique:
            embed.set_footer(text="Ambiguous API key suffixes. Check /list-api-keys.")
            return None
        return projects

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload: discord.RawMemberRemoveEvent) -> None:
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return

        user = payload.user
        # Identify tickets by their original message; departure may remove access overrides.
        category = utils.get_category(guild, Config.HOM_TICKET_CATEGORY)
        if category is None:
            return
        for channel in category.text_channels:
            try:
                owner = await utils.get_user_by_original_message(channel)
                if owner is not None and owner.id == user.id:
                    await channel.send(
                        f"{user.mention} has left the Discord server.",
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
            except discord.HTTPException:
                logging.exception(
                    "Could not check or notify ticket %s on member departure", channel.id
                )

    @commands.has_role(Config.HOM_MOD_ROLE)
    @commands.command(name="sync")
    async def sync(self, ctx: commands.Context[commands.Bot]) -> None:
        await self.bot.tree.sync()
        await ctx.channel.send("Commands synced!")

    @app_commands.guild_only()  # type: ignore
    @app_commands.describe(channel="The channel to send the embed to.")
    @app_commands.command(
        name="send", description="[Mod 🔒]: Send the support embed to a specified channel."
    )
    async def send(
        self, interaction: discord.Interaction[commands.Bot], channel: discord.TextChannel
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        assert interaction.guild

        if not await utils.mod_check(interaction):
            return None

        embed = utils.build_support_embed(interaction.guild)
        message = await channel.send(embed=embed, view=views.Support())
        await utils.send_support_notice(interaction, f"Done! {message.jump_url}")

    @app_commands.guild_only()  # type: ignore
    @app_commands.command(name="reassign", description="[Mod 🔒]: Reassign a help channel.")
    async def reassign(self, interaction: discord.Interaction[commands.Bot]) -> None:
        await interaction.response.defer(ephemeral=True)
        assert interaction.guild

        if not await self.guard_mods_channels(
            interaction, "This command can only be used within a help channel."
        ):
            return None

        await interaction.followup.send(view=views.Support())

    async def category_check(
        self, interaction: discord.Interaction[commands.Bot], message: str, *, invert: bool = False
    ) -> bool:
        assert isinstance(interaction.channel, discord.TextChannel)
        if not interaction.channel.category:
            return False

        category_match = interaction.channel.category.id == Config.HOM_TICKET_CATEGORY
        if invert:
            category_match = not category_match

        if not category_match:
            await utils.send_support_notice(interaction, f"{Constants.DENIED} {message}")

        return category_match

    async def get_og_user(
        self, interaction: discord.Interaction[commands.Bot]
    ) -> t.Optional[t.Union[discord.User, discord.Member]]:
        assert isinstance(interaction.channel, discord.TextChannel)

        if not (user := await utils.get_user_by_original_message(interaction.channel)):
            await utils.send_support_notice(
                interaction, f"{Constants.DENIED} Could not determine ticket owner."
            )

        return user

    async def guard_mods_channels(
        self,
        interaction: discord.Interaction[commands.Bot],
        category_message: str,
        *,
        invert: bool = False,
    ) -> bool:
        if not await utils.mod_check(interaction):
            return False

        if not await self.category_check(interaction, category_message, invert=invert):
            return False

        return True

    async def awaiting_response(
        self, interaction: discord.Interaction[commands.Bot], message: discord.Message
    ) -> None:
        await interaction.response.defer(ephemeral=True)

        if not await self.guard_mods_channels(
            interaction, "This option can only be used within a help channel."
        ):
            return None

        if not (og_user := await self.get_og_user(interaction)):
            return None

        assert isinstance(message.channel, discord.TextChannel)
        await utils.send_support_notice(interaction, "Pinging user to check the channel.")
        await message.channel.send(
            (
                f"Hey {og_user.mention}, just checking to see if you still need assistance.\n\n"
                "*If you no longer need assistance or your questions/concerns were resolved, feel "
                "free to close the ticket.*"
            ),
            view=views.SupportMessage(),
        )
        topic = (message.channel.topic or "").casefold()
        if "opt out" in topic:
            await message.channel.send(
                "Opt out status will not persist if you name change unless you report them "
                "on the wise old man website here: https://wiseoldman.net/names\n\n"
                "It also does not prevent people from looking at your official osrs hiscores."
            )
        if "api key" in topic:
            await message.channel.send(
                "Your API keys will be revoked if you leave the Wise Old Man Discord server. "
                "Please stay in the server so it is easier for us to contact you if needed."
            )

    async def support_redirect(
        self, interaction: discord.Interaction[commands.Bot], message: discord.Message
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        assert interaction.guild

        if not await self.guard_mods_channels(
            interaction, "Please continue using this channel to assist the user.", invert=True
        ):
            return None

        channel = utils.get_channel(interaction.guild, Config.HOM_SUPPORT_CHANNEL)
        if not channel:
            await utils.send_support_notice(
                interaction, "Couldn't find support channel, this is a bug."
            )
            return None

        await message.reply(
            f"{message.author.mention} To allow us to assist you as soon as possible, please "
            f"check out {channel.mention}."
        )

        await utils.send_support_notice(
            interaction,
            f"{message.author.mention} has been redirected to {channel.mention}.",
        )


async def setup(bot: Bot) -> None:
    await bot.add_cog(Support(bot))
