import unittest
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

import discord

from hom.cogs.group import ApproveDenyGroupRequest
from hom.config import Config
from hom.config import Constants


class GroupConfirmation(unittest.IsolatedAsyncioTestCase):
    async def test_confirm_is_green_only_for_matching_ticket(self):
        verify = f"Groups {Constants.ARROW} Verify my group"
        reset = f"Groups {Constants.ARROW} Reset my verification code"
        actions = ApproveDenyGroupRequest("123")
        interaction = Mock()
        interaction.user = Mock(spec=discord.Member, roles=[Mock(id=Config.HOM_MOD_ROLE)])
        interaction.channel = Mock(spec=discord.TextChannel)
        interaction.response.defer = AsyncMock()
        interaction.followup.send = AsyncMock()
        interaction.client.wom.get_group = AsyncMock(return_value={"name": "Example"})

        with patch(
            "hom.cogs.group.utils.get_user_by_original_message",
            return_value=Mock(spec=discord.Member),
        ):
            for action, expected_topic in (
                (actions.verify_group, verify),
                (actions.reset_group_code, reset),
            ):
                for topic in (verify, reset, "Other", None):
                    with self.subTest(action=action.label, topic=topic):
                        interaction.channel.topic = topic
                        interaction.followup.send.reset_mock()
                        await action.callback(interaction)
                        prompt = interaction.followup.send.await_args.kwargs
                        style = (
                            discord.ButtonStyle.success
                            if topic == expected_topic
                            else discord.ButtonStyle.danger
                        )
                        self.assertEqual(prompt["view"].confirm.style, style)
                        self.assertEqual(prompt["view"].timeout, 300)
                        self.assertIsNone(prompt["embed"].footer.text)
                        await prompt["view"].on_timeout()
                        interaction.followup.send.return_value.delete.assert_awaited_once_with()
                        self.assertEqual(
                            prompt["embed"].title.startswith("❓"), topic != expected_topic
                        )
