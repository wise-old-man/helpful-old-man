import os
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

import discord

# Keep these tests independent of local bot credentials and Discord connections.
with patch.dict(
    os.environ,
    {
        "HOM_DISCORD_TOKEN": "test",
        "HOM_SUPPORT_CHANNEL": "1",
        "HOM_TICKET_CATEGORY": "1",
        "HOM_MOD_LOG_CHANNEL": "1",
        "HOM_PATREON_CHANNEL": "1",
        "HOM_QUESTIONS_CHANNEL": "1",
        "HOM_FLAG_CHANNEL": "1",
        "HOM_MOD_ROLE": "42",
        "HOM_GROUP_LEADER_ROLE": "1",
        "SHARED_ADMIN_PASSWORD": "test",
        "HOM_BASE_API_URL": "https://api.example.com",
        "HOM_BASE_WEBSITE_URL": "https://example.com",
        "HOM_API_KEY": "test",
    },
), patch("dotenv.load_dotenv"):
    from hom.cogs.group import ApproveDenyGroupRequest
    from hom.cogs.group import GroupActionConfirmation
    from hom.config import Config
    from hom.config import Constants


class GroupCodeConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.moderator = Mock(spec=discord.Member)
        self.moderator.id = 100
        self.moderator.roles = [SimpleNamespace(id=Config.HOM_MOD_ROLE)]
        self.ticket_user = Mock(spec=discord.Member)
        self.ticket_user.mention = "<@200>"
        self.dm = SimpleNamespace(edit=AsyncMock())
        self.ticket_user.send = AsyncMock(return_value=self.dm)
        self.wom = SimpleNamespace(
            get_group=AsyncMock(return_value={"name": "Prizzm"}),
            verify_group=AsyncMock(return_value=True),
            reset_group_code=AsyncMock(return_value={"newCode": "secret-code"}),
        )
        self.channel = Mock(spec=discord.TextChannel)
        self.channel.topic = f"Groups {Constants.ARROW} Verify my group"
        self.interaction = SimpleNamespace(
            channel=self.channel,
            guild=Mock(spec=discord.Guild),
            user=self.moderator,
            client=SimpleNamespace(wom=self.wom),
            response=SimpleNamespace(
                defer=AsyncMock(), edit_message=AsyncMock(), send_message=AsyncMock()
            ),
            followup=SimpleNamespace(send=AsyncMock()),
            message=None,
        )

    def confirmation(self):
        request = ApproveDenyGroupRequest("14439")
        self.addCleanup(request.stop)
        return GroupActionConfirmation(
            self.moderator.id,
            "Reset Group Code",
            lambda interaction: request._reset_group_code(
                interaction, "14439", "Prizzm", self.ticket_user
            ),
        )

    async def click(self, view, button):
        # Discord runs interaction_check before invoking a button callback.
        if await view.interaction_check(self.interaction):
            await button.callback(self.interaction)

    async def test_reset_only_opens_private_prompt_including_after_restart(self):
        for stored_id in ("14439", ""):
            with self.subTest(stored_id=stored_id):
                embed = discord.Embed()
                embed.add_field(name="ID", value="14439")
                self.interaction.message = SimpleNamespace(embeds=[embed])
                view = ApproveDenyGroupRequest(stored_id)
                with patch(
                    "hom.cogs.group._get_ticket_channel",
                    new=AsyncMock(return_value=self.channel),
                ), patch(
                    "hom.cogs.group.utils.get_user_by_original_message",
                    new=AsyncMock(return_value=self.ticket_user),
                ):
                    await view.reset_group_code.callback(self.interaction)
                kwargs = self.interaction.followup.send.call_args.kwargs
                self.assertTrue(kwargs["ephemeral"])
                self.assertEqual(kwargs["embed"].fields[0].value, "14439")
                self.assertEqual(kwargs["embed"].fields[1].value, "Prizzm")
                self.assertIn(self.ticket_user.mention, kwargs["embed"].description)
                self.assertIsInstance(kwargs["view"], GroupActionConfirmation)
                self.assertEqual(kwargs["view"].timeout, 60)
                self.wom.reset_group_code.assert_not_awaited()
                self.ticket_user.send.assert_not_awaited()
                kwargs["view"].stop()
                view.stop()

    async def test_both_actions_always_confirm_with_warning_for_mismatched_ticket_type(self):
        verify_topic = f"Groups {Constants.ARROW} Verify my group"
        reset_topic = f"Groups {Constants.ARROW} Reset my verification code"
        topics = (
            verify_topic,
            reset_topic,
            None,
            "Other",
            f"Competitions {Constants.ARROW} Reset my verification code",
        )
        for action, expected_topic in (
            ("verify_group", verify_topic),
            ("reset_group_code", reset_topic),
        ):
            for topic in topics:
                with self.subTest(action=action, topic=topic):
                    self.channel.topic = topic
                    self.interaction.followup.send.reset_mock()
                    self.wom.verify_group.reset_mock()
                    self.wom.reset_group_code.reset_mock()
                    self.ticket_user.send.reset_mock()
                    request = ApproveDenyGroupRequest("14439")
                    self.addCleanup(request.stop)
                    with patch(
                        "hom.cogs.group.utils.get_user_by_original_message",
                        new=AsyncMock(return_value=self.ticket_user),
                    ), patch("hom.cogs.group.utils.get_role", return_value=None), patch(
                        "hom.cogs.group.utils.send_log_message", new=AsyncMock()
                    ):
                        await getattr(request, action).callback(self.interaction)
                        kwargs = self.interaction.followup.send.call_args.kwargs
                        confirmation = kwargs["view"]
                        self.assertTrue(kwargs["ephemeral"])
                        self.assertIn(topic or "Unknown", kwargs["embed"].description)
                        self.assertEqual(
                            kwargs["embed"].title.startswith("❓"), topic != expected_topic
                        )
                        if topic == expected_topic:
                            self.assertEqual(
                                kwargs["embed"].title,
                                "Confirm group verification?"
                                if action == "verify_group"
                                else "Confirm group code reset?",
                            )
                        elif topic in (verify_topic, reset_topic):
                            self.assertIn("Did you mean to", kwargs["embed"].title)
                        else:
                            self.assertIn("anyway?", kwargs["embed"].title)
                        self.wom.verify_group.assert_not_awaited()
                        self.wom.reset_group_code.assert_not_awaited()
                        self.ticket_user.send.assert_not_awaited()
                        self.ticket_user.add_roles.assert_not_awaited()
                        await self.click(confirmation, confirmation.confirm)
                        # A prompt can only execute its action once.
                        await self.click(confirmation, confirmation.confirm)
                        getattr(self.wom, action).assert_awaited_once_with("14439")
                        other_action = (
                            "verify_group" if action == "reset_group_code" else "reset_group_code"
                        )
                        getattr(self.wom, other_action).assert_not_awaited()
                        if action == "verify_group":
                            self.ticket_user.send.assert_not_awaited()

    async def test_cancel_mismatched_verification_does_not_verify_or_assign_role(self):
        self.channel.topic = f"Groups {Constants.ARROW} Reset my verification code"
        request = ApproveDenyGroupRequest("14439")
        self.addCleanup(request.stop)
        with patch(
            "hom.cogs.group.utils.get_user_by_original_message",
            new=AsyncMock(return_value=self.ticket_user),
        ):
            await request.verify_group.callback(self.interaction)
        confirmation = self.interaction.followup.send.call_args.kwargs["view"]
        self.assertEqual(confirmation.confirm.label, "Confirm Verify Group")
        await self.click(confirmation, confirmation.cancel)
        await self.click(confirmation, confirmation.confirm)
        self.wom.verify_group.assert_not_awaited()
        self.ticket_user.add_roles.assert_not_awaited()

    async def test_non_moderator_cannot_open_prompt(self):
        self.moderator.roles = []
        view = ApproveDenyGroupRequest("14439")
        with patch(
            "hom.cogs.group._build_group_lookup_permission_message",
            new=AsyncMock(return_value="Permission denied"),
        ):
            await view.reset_group_code.callback(self.interaction)
        self.wom.get_group.assert_not_awaited()
        self.wom.reset_group_code.assert_not_awaited()
        self.assertNotIn("view", self.interaction.followup.send.call_args.kwargs)
        view.stop()

    async def test_confirm_resets_once_and_keeps_code_private(self):
        view = self.confirmation()
        await self.click(view, view.confirm)
        await self.click(view, view.confirm)
        self.wom.reset_group_code.assert_awaited_once_with("14439")
        self.ticket_user.send.assert_awaited_once()
        self.assertIn("secret-code", self.dm.edit.call_args.kwargs["content"])
        kwargs = self.interaction.followup.send.call_args.kwargs
        self.assertFalse(kwargs["ephemeral"])
        self.assertEqual(kwargs["embed"].title, "Reset Group Code")
        self.assertNotIn("secret-code", str(kwargs))
        self.assertIsNone(self.interaction.response.edit_message.call_args.kwargs["view"])

    async def test_cancel_prevents_reset_and_later_confirmation(self):
        view = self.confirmation()
        await self.click(view, view.cancel)
        await self.click(view, view.confirm)
        self.assertTrue(view.is_finished())
        self.wom.reset_group_code.assert_not_awaited()
        self.ticket_user.send.assert_not_awaited()
        self.assertIn(
            "cancelled", self.interaction.response.edit_message.call_args.kwargs["content"]
        )

    async def test_timeout_removes_buttons_without_reset(self):
        view = self.confirmation()
        view.message = SimpleNamespace(edit=AsyncMock())
        await view.on_timeout()
        self.assertIsNone(view.message.edit.call_args.kwargs["view"])
        self.assertIn("expired", view.message.edit.call_args.kwargs["content"])
        self.wom.reset_group_code.assert_not_awaited()
        self.ticket_user.send.assert_not_awaited()
        view.stop()

    async def test_expired_prompt_cannot_confirm(self):
        view = self.confirmation()
        view.stop()
        await self.click(view, view.confirm)
        self.wom.reset_group_code.assert_not_awaited()
        self.ticket_user.send.assert_not_awaited()

    async def test_other_moderator_cannot_confirm(self):
        view = self.confirmation()
        self.moderator.id = 101
        await self.click(view, view.confirm)
        self.wom.reset_group_code.assert_not_awaited()
        self.ticket_user.send.assert_not_awaited()
        view.stop()

    async def test_revoked_moderator_cannot_confirm(self):
        view = self.confirmation()
        self.moderator.roles = []
        await self.click(view, view.confirm)
        self.wom.reset_group_code.assert_not_awaited()
        self.ticket_user.send.assert_not_awaited()
        view.stop()

    async def test_dm_failure_stops_reset_and_reports_publicly(self):
        self.ticket_user.send.side_effect = discord.Forbidden(
            SimpleNamespace(status=403, reason="Forbidden"), "DMs disabled"
        )
        view = self.confirmation()
        await self.click(view, view.confirm)
        self.wom.reset_group_code.assert_not_awaited()
        kwargs = self.interaction.followup.send.call_args.kwargs
        self.assertFalse(kwargs["ephemeral"])
        self.assertIn("Failed to send DM", kwargs["embed"].description)

    async def test_api_failure_reports_privately(self):
        for result in (None, {}, {"newCode": None}):
            with self.subTest(result=result):
                self.wom.reset_group_code.return_value = result
                view = self.confirmation()
                await self.click(view, view.confirm)
                self.assertEqual(
                    self.dm.edit.call_args.kwargs["content"],
                    "Failed to generate a new verification code.",
                )
                self.assertTrue(self.interaction.followup.send.call_args.kwargs["ephemeral"])


if __name__ == "__main__":
    unittest.main()
