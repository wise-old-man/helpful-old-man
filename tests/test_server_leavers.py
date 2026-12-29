import unittest
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

import discord

from hom.cogs.api_keys import ApiKeys
from hom.cogs.api_keys import read_discord_ids
from hom.wom import ApiKeyDetails
from hom.wom import DeveloperKeys

LEFT = "123456789012345678"
PRESENT = "223456789012345678"


def unknown_member():
    return discord.NotFound(Mock(status=404), {"code": 10007})


class ServerLeavers(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = ApiKeys()
        self.interaction = Mock()
        self.interaction.response.defer = AsyncMock()
        self.interaction.edit_original_response = AsyncMock()
        self.guild = self.interaction.guild
        self.guild.get_member.return_value = None
        self.guild.fetch_member = AsyncMock(side_effect=[unknown_member(), Mock()])
        self.wom = self.interaction.client.wom
        self.wom.developer_api_keys = AsyncMock(
            return_value=DeveloperKeys(
                ["alice"],
                [
                    ApiKeyDetails("Active", "abcd", True, None),
                    ApiKeyDetails("Revoked", "1234", False, None),
                    ApiKeyDetails("Master", "5678", True, None, True),
                    ApiKeyDetails("Duplicate", "9999", True, None),
                    ApiKeyDetails("Duplicate", "9999", True, None),
                ],
            )
        )
        self.wom.revoke_api_key = AsyncMock()

    async def invoke(self, ids=(LEFT, PRESENT, LEFT), **kwargs):
        data = ("discordId\n" + "\n".join(ids)).encode()
        file = Mock(size=len(data), read=AsyncMock(return_value=data))
        with patch("hom.cogs.api_keys.utils.mod_check", return_value=True):
            await self.cog.revoke_server_leavers.callback(
                self.cog, self.interaction, file, **kwargs
            )
        self.assertFalse(self.cog.running_guilds)

    async def test_missing_or_invalid_ids_abort(self):
        for ids in [(), (LEFT, "invalid")]:
            await self.invoke(ids=ids, apply=True)
            self.guild.fetch_member.assert_not_awaited()
            self.wom.revoke_api_key.assert_not_awaited()
            self.assertIn(
                "No keys were revoked",
                self.interaction.edit_original_response.await_args.kwargs["content"],
            )

    def test_csv_exports(self):
        for column in ["discordId", "discord_id", "requested_by"]:
            data = f"project,{column}\na,{LEFT}\nb,null\nc,\nd,{LEFT}\ne,{PRESENT}"
            self.assertEqual(read_discord_ids(data.encode("utf-8-sig")), [LEFT, PRESENT])

    def test_ambiguous_or_malformed_csv(self):
        for data in [b"discordId,requested_by", b"username", b"discordId\n1,2", b"\xff"]:
            with self.assertRaises(ValueError):
                read_discord_ids(data)

    def test_parameters(self):
        file, apply = self.cog.revoke_server_leavers.parameters
        self.assertEqual(file.name, "discord_ids")
        self.assertTrue(file.required)
        self.assertEqual(file.type, discord.AppCommandOptionType.attachment)
        self.assertEqual(apply.name, "apply")
        self.assertIs(apply.default, False)

    async def test_preview_default(self):
        await self.invoke()
        self.interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        self.wom.developer_api_keys.assert_awaited_once_with(LEFT)
        reply = self.interaction.edit_original_response.await_args.kwargs
        self.assertIn(LEFT, reply["content"])
        self.assertIn("alice", reply["content"])
        self.assertNotIn(PRESENT, reply["content"])
        self.assertIsNone(reply["view"])
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_unrelated_not_found_aborts(self):
        self.guild.fetch_member.side_effect = discord.NotFound(Mock(status=404), {"code": 10004})
        await self.invoke(apply=True)
        self.wom.developer_api_keys.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_failed_api_lookup_aborts(self):
        self.wom.developer_api_keys.return_value = None
        await self.invoke(apply=True)
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_cancel(self):
        with patch("hom.cogs.api_keys.RevokeConfirmation.wait", return_value=True):
            await self.invoke(apply=True)
        self.wom.revoke_api_key.assert_not_awaited()

    async def confirmed(self, recheck):
        self.guild.fetch_member.side_effect = [unknown_member(), Mock(), recheck]
        with patch("hom.cogs.api_keys.RevokeConfirmation") as confirmation, patch(
            "hom.cogs.api_keys.utils.send_log_message"
        ) as log:
            confirmation.return_value.wait = AsyncMock(return_value=False)
            confirmation.return_value.confirmed = True
            await self.invoke(apply=True)
            log.assert_awaited_once()

    async def test_apply_only_eligible_keys(self):
        await self.confirmed(unknown_member())
        self.wom.revoke_api_key.assert_awaited_once_with(LEFT, "abcd")

    async def test_rejoined(self):
        await self.confirmed(Mock())
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_failed_recheck(self):
        await self.confirmed(discord.Forbidden(Mock(status=403), {}))
        self.wom.revoke_api_key.assert_not_awaited()
