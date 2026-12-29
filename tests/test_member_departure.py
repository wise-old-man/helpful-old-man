import unittest
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import call
from unittest.mock import patch

import discord

from hom.cogs.api_keys import send_revocation_log
from hom.cogs.support import Support
from hom.config import Config
from hom.config import Constants
from hom.wom import ApiKeyDetails
from hom.wom import DeveloperKeys


class MemberDeparture(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.support = Support(self.bot)
        self.guild = self.bot.get_guild.return_value
        self.guild.me.name = "Helpful Old Man"
        self.guild.fetch_member = AsyncMock(
            side_effect=discord.NotFound(Mock(status=404), {"code": 10007})
        )
        self.payload = Mock()
        self.payload.user = Mock(spec=discord.User, id=123456789012345678)
        self.payload.user.name = "example"
        self.user_id = str(self.payload.user.id)
        self.channel = Mock(id=Config.HOM_MOD_LOG_CHANNEL, send=AsyncMock())
        self.guild.channels = [self.channel]
        self.keys = [
            ApiKeyDetails("Project", "abcd", True, None),
            ApiKeyDetails("Master", "wxyz", True, None, True),
            ApiKeyDetails("Old", "1234", False, None),
        ]
        self.wom = self.bot.wom
        self.wom.developer_api_keys = AsyncMock(return_value=DeveloperKeys([], self.keys))
        self.wom.revoke_api_key = AsyncMock(
            side_effect=[key._replace(active=False) for key in self.keys if key.active]
        )

    async def run_departure(self):
        await self.support.revoke_departing_member_keys(self.payload)

    def cached_member(self, consumer=True):
        self.payload.user = Mock(spec=discord.Member, id=int(self.user_id))
        self.payload.user.name = "example"
        self.payload.user.mention = f"<@{self.user_id}>"
        self.payload.user.roles = [Mock(id=Config.HOM_API_CONSUMER_ROLE)] if consumer else []

    def departure_report(self, messages=1, color=Constants.ORANGE):
        self.assertEqual(self.channel.send.await_count, messages)
        embed = self.channel.send.await_args_list[0].kwargs["embed"]
        self.assertEqual(embed.title, "API Consumer left the server")
        self.assertEqual(embed.color.value, color)
        self.assertIn(
            f"<@{self.user_id}> has left the Discord server. They had the API Consumer role when they left.",
            embed.description,
        )
        self.assertEqual(embed.fields[0].value, "example")
        self.assertEqual(embed.fields[1].value, self.user_id)
        return embed

    def revocation_report(self, messages=1):
        self.assertEqual(self.channel.send.await_count, messages)
        embed = self.channel.send.await_args.kwargs["embed"]
        self.assertIsNone(embed.title)
        self.assertEqual(embed.footer.text, "Mod: Helpful Old Man")
        self.assertIn(
            f"Developer: <@{self.user_id}>, `{self.user_id}`, `example`", embed.description
        )
        self.assertNotIn("left the server", embed.description)
        return embed.description

    async def test_manual_and_automatic_log_match(self):
        await self.run_departure()
        automatic = self.revocation_report()
        self.channel.send.reset_mock()
        target = f"<@{self.user_id}>, `{self.user_id}`, `example`"
        await send_revocation_log(self.guild, target, self.keys[:2], 0, "moderator")
        self.channel.send.assert_awaited_once()
        manual = self.channel.send.await_args.kwargs["embed"]
        self.assertEqual(manual.description, automatic)
        self.assertEqual(manual.footer.text, "Mod: moderator")

    async def test_uncached_user_all_active_keys(self):
        await self.run_departure()
        self.wom.developer_api_keys.assert_awaited_once_with(self.user_id)
        self.assertEqual(
            self.wom.revoke_api_key.await_args_list,
            [call(self.user_id, "abcd"), call(self.user_id, "wxyz")],
        )
        report = self.revocation_report()
        self.assertIn("**API Keys Revoked**", report)
        self.assertIn("Project: `Project` (`********************abcd`)", report)
        self.assertIn("Project: `Master` (`********************wxyz`)", report)
        self.assertNotIn("Old", report)

    async def test_consumer_success(self):
        self.cached_member()
        await self.run_departure()
        notice = self.departure_report(messages=2)
        self.assertNotIn("no active", notice.description)
        self.assertIn("**API Keys Revoked**", self.revocation_report(messages=2))

    async def test_consumer_failed_revocations(self):
        self.cached_member()
        self.wom.revoke_api_key.side_effect = [None, None]
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        self.departure_report(messages=2)
        self.assertIn("**API Key Revocation Failed**", self.revocation_report(messages=2))

    async def test_non_consumer_success(self):
        self.cached_member(False)
        await self.run_departure()
        self.assertIn("**API Keys Revoked**", self.revocation_report())

    async def test_failed_lookup_for_consumer(self):
        self.cached_member()
        self.wom.developer_api_keys.return_value = None
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        notice = self.departure_report(color=Constants.RED)
        self.assertNotIn("no active", notice.description)
        self.assertIn("/list-api-keys", notice.fields[-1].value)

    async def test_all_revocations_failed_without_role(self):
        self.cached_member(False)
        self.wom.revoke_api_key.side_effect = [None, None]
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        report = self.revocation_report()
        self.assertIn("**API Key Revocation Failed**", report)
        self.assertIn("Unconfirmed revocations: 2", report)

    async def test_only_ambiguous_keys_without_role(self):
        self.keys[:] = [self.keys[0], self.keys[0]]
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_other_guild(self):
        self.guild.get_role.return_value = None
        await self.run_departure()
        self.wom.developer_api_keys.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_no_active_keys(self):
        self.keys[:] = self.keys[-1:]
        await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_role_departure_still_logged(self):
        self.keys.clear()
        self.cached_member()
        await self.run_departure()
        self.assertIn(
            "There were no active API keys to revoke.", self.departure_report().description
        )

    async def test_consumer_with_only_inactive_keys(self):
        self.keys[:] = self.keys[-1:]
        self.cached_member()
        await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.assertIn(
            "There were no active API keys to revoke.", self.departure_report().description
        )

    async def test_rejoined(self):
        self.guild.fetch_member.side_effect = None
        await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_rejoined_consumer(self):
        self.cached_member()
        self.guild.fetch_member.side_effect = None
        await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.departure_report()
        self.assertIn("rejoined", self.channel.send.await_args.kwargs["embed"].footer.text)

    async def test_unknown_guild_does_not_confirm_absence(self):
        self.guild.fetch_member.side_effect = discord.NotFound(Mock(status=404), {"code": 10004})
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.channel.send.assert_not_awaited()

    async def test_membership_failure_for_consumer(self):
        self.cached_member()
        self.guild.fetch_member.side_effect = discord.Forbidden(Mock(status=403), {})
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        self.wom.revoke_api_key.assert_not_awaited()
        self.assertIn(
            "Could not verify membership",
            self.departure_report(color=Constants.RED).fields[-1].value,
        )

    async def test_ambiguous_suffix_and_partial_failure(self):
        self.keys.extend([self.keys[0], ApiKeyDetails("Other", "5678", True, None)])
        self.wom.revoke_api_key.side_effect = [None, self.keys[-1]]
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        self.assertEqual(
            self.wom.revoke_api_key.await_args_list,
            [call(self.user_id, "wxyz"), call(self.user_id, "5678")],
        )
        report = self.revocation_report()
        self.assertIn("Project: `Other` (`********************5678`)", report)
        self.assertNotIn("********************abcd", report)
        self.assertNotIn("********************wxyz", report)
        self.assertIn("Unconfirmed revocations: 3", report)

    async def test_lookup_failure_still_notifies_open_ticket(self):
        ticket = Mock(send=AsyncMock(), delete=AsyncMock())
        self.guild.categories = [Mock(id=Config.HOM_TICKET_CATEGORY, text_channels=[ticket])]
        self.wom.developer_api_keys.return_value = None
        with patch(
            "hom.cogs.support.utils.get_user_by_original_message", return_value=self.payload.user
        ), self.assertLogs(level="WARNING"):
            for event, listener in self.support.get_listeners():
                if event == "on_raw_member_remove":
                    await listener(self.payload)
        self.channel.send.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()
        ticket.send.assert_awaited_once()
        ticket.delete.assert_not_awaited()
