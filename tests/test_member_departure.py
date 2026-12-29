import unittest
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import call
from unittest.mock import patch

import discord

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
        self.wom.revoke_api_key = AsyncMock()

    async def run_departure(self):
        await self.support.revoke_departing_member_keys(self.payload)

    def cached_member(self, consumer=True):
        self.payload.user = Mock(spec=discord.Member, id=int(self.user_id))
        self.payload.user.name = "example"
        self.payload.user.roles = [Mock(id=Config.HOM_API_CONSUMER_ROLE)] if consumer else []

    def report(self, title, role, color):
        self.channel.send.assert_awaited_once()
        embed = self.channel.send.await_args.kwargs["embed"]
        self.assertEqual(embed.title, title)
        self.assertEqual(embed.color.value, color)
        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(fields["Username"], "example")
        self.assertEqual(fields["User ID"], self.user_id)
        self.assertEqual(fields["API Consumer role"], role)
        return fields

    async def test_uncached_user_all_active_keys(self):
        await self.run_departure()
        self.wom.developer_api_keys.assert_awaited_once_with(self.user_id)
        self.assertEqual(
            self.wom.revoke_api_key.await_args_list,
            [call(self.user_id, "abcd"), call(self.user_id, "wxyz")],
        )
        fields = self.report("API Keys Automatically Revoked", "Unknown", Constants.ORANGE)
        self.assertEqual(fields["API keys revoked"], "2/2")

    async def test_consumer_success(self):
        self.cached_member()
        await self.run_departure()
        self.report("API Keys Automatically Revoked", "Yes", Constants.ORANGE)

    async def test_non_consumer_success(self):
        self.cached_member(False)
        await self.run_departure()
        self.report("API Keys Automatically Revoked", "No", Constants.ORANGE)

    async def test_failed_lookup_for_consumer(self):
        self.cached_member()
        self.wom.developer_api_keys.return_value = None
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        fields = self.report("API Key Lookup Failed", "Yes", Constants.RED)
        self.assertIn("/view-api-keys", fields["Manual review required"])

    async def test_all_revocations_failed_without_role(self):
        self.cached_member(False)
        self.wom.revoke_api_key.return_value = None
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        fields = self.report("API Key Revocation Failed", "No", Constants.RED)
        self.assertEqual(fields["API keys revoked"], "0/2")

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
        fields = self.report("API Consumer Left the Server", "Yes", 0xFEE75C)
        self.assertEqual(fields["Active API keys"], "0")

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
        self.report("API Consumer Left the Server", "Yes", 0xFEE75C)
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
        self.report("Membership Check Failed", "Yes", Constants.RED)

    async def test_ambiguous_suffix_and_partial_failure(self):
        self.keys.extend([self.keys[0], ApiKeyDetails("Other", "5678", True, None)])
        self.wom.revoke_api_key.side_effect = [None, self.keys[-1]]
        with self.assertLogs(level="WARNING"):
            await self.run_departure()
        self.assertEqual(
            self.wom.revoke_api_key.await_args_list,
            [call(self.user_id, "wxyz"), call(self.user_id, "5678")],
        )
        fields = self.report("API Key Revocation Failed", "Unknown", Constants.RED)
        self.assertEqual(fields["API keys revoked"], "1/4")
        self.assertIn("/view-api-keys", fields["Manual review required"])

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
