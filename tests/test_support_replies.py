import unittest
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

from hom import utils
from hom.cogs.views import Support


class SupportReplies(unittest.IsolatedAsyncioTestCase):
    async def test_category_choices_expire_without_deleting_the_public_panel(self):
        panel = Support()
        for button in (
            panel.groups_instructions,
            panel.competitions_instructions,
            panel.players_instructions,
        ):
            with self.subTest(category=button.label):
                interaction = Mock(response=AsyncMock())
                await button.callback(interaction)
                reply = interaction.response.send_message.await_args.kwargs
                self.assertTrue(reply["ephemeral"])
                self.assertEqual(reply["delete_after"], 300)
                interaction.message.delete.assert_not_called()

    async def test_ticket_link_expires_without_deleting_the_ticket(self):
        interaction = Mock(followup=AsyncMock())
        with patch("hom.utils.get_user_ticket_channel") as lookup:
            ticket = await utils.create_ticket_for_user(interaction, "Help", "Other")
        self.assertIs(ticket, lookup.return_value)
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])
        interaction.followup.send.return_value.delete.assert_awaited_once_with(delay=300)
        ticket.delete.assert_not_called()
