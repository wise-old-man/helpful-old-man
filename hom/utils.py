import datetime
import functools
import io
import traceback
import typing as t

import discord
import requests
from discord import app_commands
from discord.ext import commands

from hom.config import Config
from hom.config import Constants

__all__ = (
    "archive_channel_messages",
    "build_support_embed",
    "create_ticket_for_user",
    "get_category",
    "get_channel",
    "get_country_name",
    "get_flag_emoji",
    "get_original_message",
    "get_role",
    "get_user_by_original_message",
    "get_user_ticket_channel",
    "mod_check",
    "send_log_message",
    "send_support_notice",
    "set_flag_autocomplete",
    "set_flag",
)

ViewT = t.TypeVar("ViewT", bound=discord.ui.View)


def _default_ticket_view() -> discord.ui.View:
    # Import lazily to avoid a module cycle during startup.
    from hom.cogs.views import SupportMessage

    return SupportMessage()


async def archive_channel_messages(channel: discord.TextChannel) -> str:
    data = ""

    try:
        async for message in channel.history(limit=None, oldest_first=True):
            datetime_info = datetime.datetime.strftime(message.created_at, "%b %d, %Y at %I:%M%p")
            datetime_info_timestamp = f"<t:{str(message.created_at.timestamp()).split('.')[0]}:F>"
            data += (
                f"{datetime_info} {datetime_info_timestamp}\n"
                f"{message.author.display_name.split('/')[0].strip()} - "
                f"{message.author.id}\n{message.clean_content}\n\n"
            )

    except:
        traceback.print_exc()
        pass

    return data


def build_support_embed(guild: discord.Guild) -> discord.Embed:
    questions_message = ""

    if questions_channel := get_channel(guild, Config.HOM_QUESTIONS_CHANNEL):
        questions_message = (
            "\n\nIf you'd like to ask a quick question, you may do so in the "
            f"{questions_channel.mention} channel."
        )

    button_synopsis = (
        f"\n\n**Groups** {Constants.ARROW} Help with group related things\n- Verify my group "
        "(for groups with 50+ members)\n- Reset my verification code\n- Remove me from a group\n"
        f"- Other\n\n**Competitions** {Constants.ARROW} Help with competition related things\n"
        "- Reset my verification code\n- Remove me from a competition\n- Other\n\n"
        f"**Players** {Constants.ARROW} Help with player related things\n"
        "- Opt out of all tracking\n- Approve a pending name change\n"
        "- Delete name change history\n- Other\n\n"
        f"**Patreon** {Constants.ARROW} Request help with Patreon "
        f"benefits\n\n**Developer API Key** {Constants.ARROW} Create or manage your API keys\n\n"
        f"**Other** {Constants.ARROW} Request assistance for all other inquiries"
    )

    footer = (
        "As a reminder, all moderators and admins in this server volunteer to help in their "
        "free time.\nWe appreciate your patience."
    )

    suffix = f"{button_synopsis}{questions_message}"
    embed = discord.Embed(
        title="Need help from one of our moderators?",
        color=Constants.BLUE,
        description=f"Select a support category below to request assistance.{suffix}",
    )

    embed.set_footer(text=footer)
    return embed


async def send_support_notice(
    interaction: discord.Interaction[commands.Bot], content: str
) -> None:
    """Schedule cleanup without delaying ticket creation or logging."""
    reply = await interaction.followup.send(content, ephemeral=True, wait=True)
    await reply.delete(delay=Constants.SUPPORT_REPLY_SECONDS)


async def create_ticket_for_user(
    interaction: discord.Interaction[commands.Bot],
    instructions: str,
    button_label: t.Optional[str],
    example_url: t.Optional[str] = None,
    view: t.Optional[discord.ui.View] = None,
) -> discord.TextChannel:
    assert interaction.guild

    existing_ticket_channel = get_user_ticket_channel(interaction.guild, interaction.user)
    if existing_ticket_channel:
        msg_content = f":envelope:  Click [here]({existing_ticket_channel.jump_url}) to view your open ticket."
        await send_support_notice(interaction, msg_content)
        return existing_ticket_channel

    channel_name = f"help-{interaction.user.display_name[:15]}"
    tickets_category = get_category(interaction.guild, Config.HOM_TICKET_CATEGORY)
    bot_member = interaction.guild.me
    if not (mod_role := get_role(interaction.guild, Config.HOM_MOD_ROLE)):
        await interaction.followup.send("The moderator role is missing from the server.")
        raise RuntimeError(f"Couldn't find mod role with ID: {Config.HOM_MOD_ROLE}")

    new_text_channel = await interaction.guild.create_text_channel(
        name=channel_name,
        category=tickets_category,
        reason=f"{interaction.user.display_name} ({interaction.user.id}) has opened a ticket.",
        topic=button_label or "Unknown (This is a bug)",
        overwrites={
            mod_role: discord.PermissionOverwrite(read_messages=True),
            bot_member: discord.PermissionOverwrite(read_messages=True),
            t.cast(discord.Member, interaction.user): discord.PermissionOverwrite(
                read_messages=True, mention_everyone=False
            ),
            interaction.guild.default_role: discord.PermissionOverwrite(
                read_messages=False,
                mention_everyone=False,
                read_message_history=True,
                attach_files=True,
                add_reactions=True,
                embed_links=True,
            ),
        },
    )

    content = (
        ":envelope:  We have created a support ticket for you, click [here]"
        f"({new_text_channel.jump_url}) to view."
    )

    embed = discord.Embed(description=instructions, title=button_label)
    embed.set_footer(
        text=(
            "This channel is only visible to you and our moderators. If your questions have been "
            "answered, feel free to close the ticket."
        )
    )
    ticket_view = view or _default_ticket_view()
    if example_url:
        file = discord.File(f"hom/assets/{example_url}", filename=example_url)
        embed.set_image(url=f"attachment://{example_url}")
        await new_text_channel.send(
            f"{interaction.user.mention}", embed=embed, view=ticket_view, file=file
        )
    else:
        await new_text_channel.send(f"{interaction.user.mention}", embed=embed, view=ticket_view)

    await send_support_notice(interaction, content)

    log_content = (
        f"({new_text_channel.topic}) Ticket opened for user:\n`{interaction.user.display_name}`, `{interaction.user.name}`, `{interaction.user.id}`"
        f"- {interaction.user.mention}"
    )

    assert interaction.client.user
    await send_log_message(interaction, log_content, mod=interaction.client.user)
    return new_text_channel


def get_category(guild: discord.Guild, category_id: int) -> t.Optional[discord.CategoryChannel]:
    # The builtin `next` short circuits as soon as it finds a match reducing iterations
    return next((c for c in guild.categories if c.id == category_id), None)


def get_channel(
    guild: t.Optional[discord.Guild], channel_id: int
) -> t.Optional[discord.TextChannel]:
    return (
        t.cast(
            discord.TextChannel,
            next((c for c in guild.channels if c.id == channel_id), None),
        )
        if guild
        else None
    )


def get_country_name(country: str) -> t.Optional[str]:
    for key, val in Constants.COUNTRIES.items():
        if val == country:
            return key

    return None


def get_flag_emoji(country: str) -> str:
    if country == "null":
        flag_emoji = ":flag_white:"
    elif country == "GB_ENG":
        flag_emoji = ":england:"
    elif country == "GB_NIR":
        flag_emoji = ":flag_gb:"
    elif country == "GB_SCT":
        flag_emoji = ":scotland:"
    elif country == "GB_WLS":
        flag_emoji = ":wales:"
    else:
        flag_emoji = f":flag_{country.lower()}:"

    return flag_emoji


async def get_original_message(
    channel: discord.TextChannel,
) -> t.Optional[discord.Message]:
    messages = [message async for message in channel.history(limit=1, oldest_first=True)]
    return messages[0] if messages else None


def get_role(guild: discord.Guild, role_id: int) -> t.Optional[discord.Role]:
    return next((r for r in guild.roles if r.id == role_id), None)


async def get_user_by_original_message(
    channel: discord.TextChannel,
) -> t.Optional[t.Union[discord.Member, discord.User]]:
    messages = [message async for message in channel.history(limit=1, oldest_first=True)]
    mentions = messages[0].mentions if messages else None
    return mentions[0] if mentions else None


def get_user_ticket_channel(
    guild: discord.Guild, user: t.Union[discord.User, discord.Member]
) -> t.Optional[discord.TextChannel]:
    if category := get_category(guild, Config.HOM_TICKET_CATEGORY):
        for channel in category.channels:
            user_perms = channel.overwrites_for(user)

            if user_perms.view_channel:
                return t.cast(discord.TextChannel, channel)

    return None


async def update_ticket_for_user(
    interaction: discord.Interaction[commands.Bot],
    instructions: str,
    button_label: t.Optional[str],
    example_url: t.Optional[str] = None,
    view: t.Optional[discord.ui.View] = None,
) -> t.Optional[discord.Message]:
    assert interaction.guild
    assert isinstance(interaction.channel, discord.TextChannel)

    if not (message := await get_original_message(interaction.channel)):
        await send_support_notice(
            interaction, f"{Constants.DENIED} Could not get original message."
        )
        return None

    og_user = message.mentions[0]
    await interaction.channel.edit(topic=button_label or "Unknown (This is a bug)")
    embed = discord.Embed(description=instructions, title=button_label)
    embed.set_footer(
        text=(
            "This channel is only visible to you and our moderators. If your questions have been "
            "answered, feel free to close the ticket."
        )
    )
    ticket_view = view or _default_ticket_view()
    if example_url:
        file = discord.File(f"hom/assets/{example_url}", filename=example_url)
        embed.set_image(url=f"attachment://{example_url}")
        await message.edit(embed=embed, attachments=[file])
        file = discord.File(f"hom/assets/{example_url}", filename=example_url)
        await interaction.channel.send(
            (f"Hey {og_user.mention}, please check the updated instructions."),
            embed=embed,
            view=ticket_view,
            file=file,
        )
    else:
        await interaction.channel.send(
            (f"Hey {og_user.mention}, please check the updated instructions."),
            embed=embed,
            view=ticket_view,
        )

    await interaction.edit_original_response(content="Updated ticket for user.", view=None)
    log_content = (
        f"({interaction.channel.topic}) Ticket updated for user:\n``{interaction.user.display_name}`` "
        f"- {interaction.user.mention}"
    )

    assert interaction.client.user
    await send_log_message(interaction, log_content, mod=interaction.client.user)
    return message


async def mod_check(
    interaction: discord.Interaction[commands.Bot], *, ephemeral: bool = True
) -> bool:
    assert isinstance(interaction.user, discord.Member)

    if not any(r.id == Config.HOM_MOD_ROLE for r in interaction.user.roles):
        denied = f"{Constants.DENIED} You are not allowed to do that."
        if interaction.response.is_done():
            await interaction.followup.send(denied, ephemeral=ephemeral)
        else:
            await interaction.response.send_message(denied, ephemeral=ephemeral)

        return False

    return True


async def send_log_message(
    interaction: discord.Interaction[commands.Bot],
    content: str,
    mod: t.Union[discord.User, discord.ClientUser, discord.Member, None] = None,
    channel: t.Optional[discord.TextChannel] = None,
    title: t.Optional[str] = None,
    use_mod_username: bool = False,
) -> t.Optional[discord.Message]:
    assert interaction.guild

    log_channel = get_channel(interaction.guild, Config.HOM_MOD_LOG_CHANNEL)
    embed = discord.Embed(title=title, description=content)
    if mod:
        embed.set_footer(text=f"Mod: {mod.name if use_mod_username else mod.display_name}")

    file: t.Optional[discord.File] = None

    if channel:
        archived_data = await archive_channel_messages(channel)
        timestamp = datetime.datetime.now().strftime("_%Y_%m_%d_%Hh_%Mm_%Ss")
        file_name = f"{channel}" + timestamp + ".txt"
        buf = io.BytesIO(bytes(archived_data, "utf-8"))
        file = discord.File(buf, filename=file_name)

    if log_channel:
        send = functools.partial(log_channel.send, embed=embed)
        return await (send(file=file) if file else send())

    return None


async def set_flag_autocomplete(
    interaction: discord.Interaction[commands.Bot], current: str
) -> t.List[app_commands.Choice[str]]:
    countries = [
        app_commands.Choice(name=country, value=Constants.COUNTRIES[country])
        for country in Constants.COUNTRIES.keys()
        if current.lower() in country.lower()
    ]
    return countries[:25]


def set_flag(username: str, country: str) -> requests.models.Response:
    url = f"{Config.HOM_BASE_API_URL}/players/{username}/country"
    headers = Constants.HEADERS
    json = {
        "country": country if country != "null" else None,
        "adminPassword": Config.SHARED_ADMIN_PASSWORD,
    }
    response = requests.put(url, headers=headers, json=json)
    return response
