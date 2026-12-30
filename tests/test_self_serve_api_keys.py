import asyncio
import unittest
from unittest.mock import AsyncMock
from unittest.mock import Mock
from unittest.mock import patch

import discord

from hom import api_key
from hom.cogs.api_keys import ApiKeys
from hom.cogs.views import Support
from hom.config import Config
from hom.wom import ApiKeyDetails
from hom.wom import CreatedApiKey
from hom.wom import DeveloperKeys
from hom.wom import WomClient


class SelfServeKeys(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.member = Mock(spec=discord.Member, id=123456789012345678, bot=False, roles=[])
        self.member.name = "developer"
        self.member.mention = "<@123456789012345678>"
        self.dm = self.member.send.return_value
        self.interaction = Mock(user=self.member, channel_id=Config.HOM_SUPPORT_CHANNEL)
        self.interaction.guild = self.member.guild
        self.interaction.response = AsyncMock()
        self.interaction.response.is_done = Mock(return_value=True)
        self.interaction.delete_original_response = AsyncMock()
        self.interaction.edit_original_response = AsyncMock()
        self.wom = self.interaction.client.wom
        self.keys = []
        self.wom.developer_api_keys = AsyncMock(return_value=DeveloperKeys([], self.keys))
        self.secret = "sensitive-new-key-abcd"
        self.wom.create_api_key = AsyncMock(return_value=CreatedApiKey(self.secret, None))
        self.active = ApiKeyDetails("Tracker", "1234", True, None)
        self.revoked = self.active._replace(active=False)
        self.wom.revoke_api_key = AsyncMock(return_value=self.revoked)
        self.log = self.enterContext(patch("hom.utils.send_log_message"))
        self.revocation_log = self.enterContext(patch("hom.api_key.send_revocation_log"))
        self.addCleanup(api_key.clear_draft, self.member.id)

    async def open_menu(self):
        await Support().api_key.callback(self.interaction)
        self.interaction.response.defer.assert_awaited_with(ephemeral=True, thinking=True)
        self.wom.developer_api_keys.assert_awaited_with(str(self.member.id))
        return self.interaction.edit_original_response.await_args.kwargs["view"]

    async def submit(self, project="Tracker", description="Clan stats"):
        modal = api_key.ApiKeyModal(api_key.KeyMenu(self.member.id, []))
        modal.project._value = project
        modal.description._value = description
        await modal.on_submit(self.interaction)

    async def confirm(self):
        menu = api_key.KeyMenu(self.member.id, [self.active])
        await menu.revoke.callback(self.interaction)
        self.wom.revoke_api_key.assert_not_awaited()
        prompt = self.interaction.response.edit_message.await_args.kwargs["view"]
        await prompt.confirm.callback(self.interaction)

    def assert_private(self):
        for target in (
            self.interaction.edit_original_response,
            self.interaction.response,
            self.log,
            self.revocation_log,
        ):
            self.assertNotIn(self.secret, str(target.mock_calls))

    async def test_create_after_revocation_sends_only_dm_and_grants_role(self):
        self.keys.append(self.revoked)
        menu = await self.open_menu()
        text = self.interaction.edit_original_response.await_args.kwargs["embed"].description
        self.assertIn("You have no active keys", text)
        self.assertNotIn(self.revoked.suffix, text)
        self.assertFalse(menu.create.disabled)
        self.assertTrue(menu.revoke.disabled)
        await menu.create.callback(self.interaction)
        modal = self.interaction.response.send_modal.await_args.args[0]
        self.assertEqual((modal.project.max_length, modal.description.max_length), (100, 1000))
        await self.submit()
        self.wom.create_api_key.assert_awaited_once_with(self.member.id, "developer", "Tracker")
        dm_content = self.dm.edit.await_args.kwargs["content"]
        self.assertIn(f"||`{self.secret}`||", dm_content)
        self.assertIn(
            "Your API keys will be revoked if you leave the Wise Old Man Discord server. "
            "Please stay in the server so it is easier for us to contact you if needed.",
            dm_content,
        )
        self.member.add_roles.assert_awaited_once()
        self.assertIn("Clan stats", self.log.await_args.args[1])
        label = "`Tracker` (`••••••••abcd`)"
        self.assertIn(label, self.log.await_args.args[1])
        self.assertIn(label, self.dm.edit.await_args.kwargs["content"])
        self.assertIn(label, self.interaction.edit_original_response.await_args.kwargs["content"])
        self.assertNotIn(self.member.id, api_key._drafts)
        self.assert_private()

    async def test_maximum_project_details_fit_moderator_log(self):
        project = "P" * 100
        description = "*" * 1000
        await self.submit(project, description)
        self.wom.create_api_key.assert_awaited_once_with(self.member.id, "developer", project)
        message = self.log.await_args.args[1]
        self.assertIn(discord.utils.escape_markdown(description), message)
        self.assertLessEqual(len(message), 4096)

    async def test_four_buttons_and_active_key_states(self):
        for count in (0, 1, 4, 5, 6):
            keys = [self.active._replace(suffix=f"{i:04}") for i in range(count)]
            with self.subTest(count=len(keys)):
                menu = api_key.KeyMenu(self.member.id, keys)
                buttons = [b for row in menu.to_components() for b in row["components"]]
                self.assertEqual(
                    [b["label"] for b in buttons],
                    ["Create API Key", "Revoke API Key", "Open Support Ticket", "Cancel"],
                )
                self.assertEqual(
                    [b["disabled"] for b in buttons], [count >= 5, not keys, False, False]
                )
                self.assertEqual(menu.create.style, discord.ButtonStyle.success)
                self.assertEqual(menu.revoke.style, discord.ButtonStyle.danger)

    async def test_menu_only_shows_active_keys(self):
        self.keys.extend(
            [
                self.revoked._replace(suffix="0001"),
                self.active,
                self.revoked._replace(suffix="0002"),
                self.active._replace(suffix="5678"),
                self.revoked._replace(suffix="0003"),
                self.revoked._replace(suffix="0004"),
            ]
        )
        menu = await self.open_menu()
        text = self.interaction.edit_original_response.await_args.kwargs["embed"].description
        self.assertEqual(
            [line for line in text.splitlines() if line.startswith("Project:")],
            [f"Project: `Tracker` (`••••••••{suffix}`) Unknown" for suffix in ("1234", "5678")],
        )
        self.assertNotIn("Revoked", text)
        self.assertFalse(menu.create.disabled)

    async def test_choose_active_key_by_suffix_before_confirmation(self):
        other = self.active._replace(suffix="5678", application="A" * 100)
        self.keys.extend(
            [self.active, self.revoked, other, self.active._replace(master=True, suffix="9999")]
        )
        menu = await self.open_menu()
        await menu.revoke.callback(self.interaction)
        selector = self.interaction.response.edit_message.await_args.kwargs["view"]
        self.assertEqual(
            [option.value for option in selector.choose_key.options], ["1234", "5678", "9999"]
        )
        self.assertEqual(selector.choose_key.options[1].label, "A" * 85 + " (••••••••5678)")
        selector.choose_key._refresh_state(self.interaction, {"values": ["5678"]})
        await selector.choose_key.callback(self.interaction)
        self.wom.revoke_api_key.assert_not_awaited()
        confirmation = self.interaction.response.edit_message.await_args.kwargs["view"]
        self.assertEqual(confirmation.key, other)
        await confirmation.confirm.callback(self.interaction)
        self.wom.revoke_api_key.assert_awaited_once_with(str(self.member.id), "5678")

    async def test_overflow_is_shown_privately_without_navigation(self):
        self.keys.extend(
            self.active._replace(suffix=f"{i:04}", application="a" * 100) for i in range(26)
        )
        self.interaction.followup.send = AsyncMock()
        menu = await self.open_menu()
        self.assertEqual(len(menu.options), api_key.KEYS_PER_MENU)
        summary = self.interaction.edit_original_response.await_args.kwargs["embed"].description
        self.assertEqual(summary.count("a" * 100), api_key.KEYS_PER_MENU)
        extra = self.interaction.followup.send.await_args.kwargs
        self.assertTrue(extra["ephemeral"])
        self.assertIn("••••••••0025", extra["embed"].description)
        self.assertLessEqual(len(summary), 4096)

        await extra["view"].on_timeout()
        self.interaction.followup.send.return_value.delete.assert_awaited_once_with()
        self.interaction.edit_original_response.return_value.delete.assert_not_awaited()

    async def test_idle_menu_deletes_only_its_private_reply(self):
        menu = await self.open_menu()
        self.assertEqual(menu.timeout, 300)
        reply = self.interaction.edit_original_response.return_value
        reply.delete.assert_not_awaited()
        await menu.on_timeout()
        reply.delete.assert_awaited_once_with()
        self.interaction.message.delete.assert_not_called()

    async def test_moderator_single_key_confirmation_and_result(self):
        self.enterContext(patch("hom.cogs.api_keys.send_revocation_log", return_value=True))

        async def approve(view):
            view.confirmed = True
            return False

        self.keys.append(self.active)
        self.interaction.followup.send = AsyncMock()
        with patch("hom.utils.mod_check", return_value=True), patch(
            "hom.cogs.api_keys.RevokeConfirmation.wait", new=approve
        ):
            await ApiKeys.revoke_api_key.callback(
                ApiKeys(), self.interaction, str(self.member.id), "1234"
            )
        prompt = self.interaction.followup.send.await_args
        label = "`Tracker` (`••••••••1234`)"
        self.assertNotIn("••••••••1234", prompt.args[0])
        self.assertIn(label, prompt.kwargs["embed"].description)
        self.assertIn(label, self.interaction.edit_original_response.await_args.kwargs["content"])

    async def test_moderator_unknown_suffix(self):
        with patch("hom.utils.mod_check", return_value=True):
            await ApiKeys.revoke_api_key.callback(
                ApiKeys(), self.interaction, str(self.member.id), "abcd"
            )
        self.assertIn(
            "No active key matches `••••••••abcd`",
            self.interaction.edit_original_response.await_args.kwargs["content"],
        )
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_moderator_revocation_expires_without_a_countdown(self):
        self.keys.append(self.active)
        self.interaction.followup.send = AsyncMock()
        with patch("hom.utils.mod_check", return_value=True), patch(
            "hom.cogs.api_keys.RevokeConfirmation.wait", return_value=True
        ):
            await ApiKeys.revoke_api_key.callback(ApiKeys(), self.interaction, str(self.member.id))
        prompt = self.interaction.followup.send
        self.assertEqual(prompt.await_args.kwargs["view"].timeout, 300)
        self.assertIn("cannot be undone", prompt.await_args.args[0])
        self.assertNotRegex(prompt.await_args.args[0], r"seconds|minutes")
        prompt.return_value.delete.assert_awaited_once_with()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_revocation_timeout_clears_the_menu_without_revoking(self):
        self.keys.extend([self.active, self.active._replace(suffix="5678")])
        menu = await self.open_menu()
        await menu.revoke.callback(self.interaction)
        selection = self.interaction.response.edit_message.await_args.kwargs["view"]
        selection.choose_key._refresh_state(self.interaction, {"values": ["5678"]})
        await selection.choose_key.callback(self.interaction)
        prompt = self.interaction.response.edit_message.await_args.kwargs["view"]
        self.assertTrue(menu.is_finished())
        self.assertTrue(selection.is_finished())
        self.assertEqual(prompt.timeout, 300)
        text = self.interaction.response.edit_message.await_args.kwargs["content"]
        self.assertIn("permanently revokes", text)
        self.assertNotRegex(text, r"seconds|minutes")
        await prompt.on_timeout()
        self.interaction.edit_original_response.return_value.delete.assert_awaited_once_with()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_form_can_outlive_its_menu(self):
        menu = await self.open_menu()
        await menu.create.callback(self.interaction)
        modal = self.interaction.response.send_modal.await_args.args[0]
        menu.stop()
        await menu.on_timeout()
        self.interaction.edit_original_response.reset_mock(return_value=True)
        modal.project._value = "Tracker"
        modal.description._value = "Stats"
        await modal.on_submit(self.interaction)
        self.interaction.response.defer.assert_awaited_with(ephemeral=True, thinking=True)
        self.interaction.edit_original_response.return_value.delete.assert_awaited_once_with(
            delay=300
        )
        self.dm.delete.assert_not_awaited()

    async def test_expired_ticket_click_can_be_retried_without_duplicate_tickets(self):
        with patch("hom.utils.create_ticket_for_user") as ticket:
            menu = api_key.KeyMenu(self.member.id, [self.active])
            button = menu.help_ticket
            self.interaction.response.defer.side_effect = [
                discord.NotFound(
                    Mock(status=404), {"code": 10062, "message": "Unknown interaction"}
                ),
                None,
                None,
            ]
            await button.callback(self.interaction)
            ticket.assert_not_awaited()
            self.assertTrue(await menu.interaction_check(self.interaction))
            await button.callback(self.interaction)
            self.assertTrue(menu.is_finished())
            await button.callback(self.interaction)
            ticket.assert_awaited_once()
            self.wom.create_api_key.assert_not_awaited()

    async def test_no_changes_on_unavailable_lookup(self):
        self.wom.developer_api_keys.return_value = None
        self.assertIs(type(await self.open_menu()), api_key.KeyHelp)
        await self.submit()
        await self.confirm()
        self.wom.create_api_key.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_closed_dms_keep_private_draft_and_block_all_changes(self):
        self.member.send.side_effect = discord.Forbidden(Mock(status=403), "closed")
        await self.submit()
        self.assertEqual(
            api_key.ApiKeyModal(api_key.KeyMenu(self.member.id, [])).description.default,
            "Clan stats",
        )
        self.assertIsNone(api_key.ApiKeyModal(api_key.KeyMenu(999, [])).project.default)
        self.keys.append(self.active)
        await self.confirm()
        self.wom.create_api_key.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()
        self.interaction.edit_original_response.return_value.delete.assert_awaited_with(delay=300)
        self.assertIn(
            "Direct Messages", self.interaction.edit_original_response.await_args.kwargs["content"]
        )

    async def test_reject_blank_form_and_foreign_user(self):
        await self.submit(project="   ")
        await api_key.ApiKeyModal(api_key.KeyMenu(999, [])).on_submit(self.interaction)
        self.assertFalse(await api_key.KeyMenu(999, []).interaction_check(self.interaction))
        self.member.send.assert_not_awaited()
        self.wom.create_api_key.assert_not_awaited()

    async def test_block_stale_form_and_stale_or_ambiguous_revocations(self):
        self.keys.extend(self.active._replace(suffix=f"{i:04}") for i in range(5))
        await self.submit()
        for keys in (
            [self.revoked],
            [self.active, self.active],
            [self.active._replace(application="Changed")],
            [self.active._replace(master=True)],
        ):
            self.keys[:] = keys
            await self.confirm()
        self.wom.create_api_key.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_master_key_follows_the_normal_revocation_flow(self):
        key = self.active._replace(master=True)
        self.keys.append(key)
        self.wom.revoke_api_key.return_value = key._replace(active=False)
        menu = await self.open_menu()
        self.assertFalse(menu.create.disabled)
        self.assertFalse(menu.revoke.disabled)
        self.assertEqual(
            menu.summary().description,
            api_key.KeyMenu(self.member.id, [self.active]).summary().description,
        )
        await menu.revoke.callback(self.interaction)
        self.wom.revoke_api_key.assert_not_awaited()
        prompt = self.interaction.response.edit_message.await_args.kwargs["view"]
        await prompt.confirm.callback(self.interaction)
        self.wom.revoke_api_key.assert_awaited_once_with(str(self.member.id), key.suffix)
        self.assertEqual(self.revocation_log.await_args.args[2], [key._replace(active=False)])

    async def test_duplicate_suffix_still_requires_help_for_master_keys(self):
        self.keys.extend([self.active, self.active._replace(master=True)])
        menu = await self.open_menu()
        self.assertTrue(menu.revoke.disabled)
        self.assertIn("Ask a mod", menu.summary().description)

    async def test_revoke_only_selected_key(self):
        self.keys.extend([self.active, self.active._replace(suffix="5678")])
        await self.confirm()
        self.wom.revoke_api_key.assert_awaited_once_with(str(self.member.id), "1234")
        self.wom.create_api_key.assert_not_awaited()
        self.assertEqual(self.revocation_log.await_args.args[2], [self.revoked])
        self.assertIn("`Tracker` (`••••••••1234`)", self.dm.edit.await_args.kwargs["content"])

    async def test_uncertain_revocation_does_not_issue_a_key(self):
        self.keys.append(self.active)
        self.wom.revoke_api_key.return_value = None
        await self.confirm()
        self.wom.create_api_key.assert_not_awaited()
        self.assertEqual(self.revocation_log.await_args.args[3], 1)
        self.assertIn(
            "Could not confirm revocation of the API key for `Tracker` (`••••••••1234`)",
            self.dm.edit.await_args.kwargs["content"],
        )

    async def test_unconfirmed_creation_is_not_retried(self):
        self.wom.create_api_key.return_value = None
        await self.submit()
        self.wom.create_api_key.assert_awaited_once()
        self.wom.revoke_api_key.assert_not_awaited()
        self.assertIn(
            "Could not confirm",
            self.interaction.edit_original_response.await_args.kwargs["content"],
        )

    async def test_failed_delivery_is_logged_without_secret(self):
        self.dm.edit.side_effect = discord.Forbidden(Mock(status=403), "closed")
        await self.submit()
        self.member.add_roles.assert_not_awaited()
        self.assertIn("DM delivery failed", self.log.await_args.args[1])
        self.assert_private()

    async def test_concurrent_submissions_only_issue_once(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def lookup(_):
            started.set()
            await release.wait()
            return DeveloperKeys([], [])

        self.wom.developer_api_keys.side_effect = lookup
        first = asyncio.create_task(self.submit())
        await asyncio.wait_for(started.wait(), 2)
        await self.submit()
        release.set()
        await first
        self.wom.create_api_key.assert_awaited_once()

    async def test_reassign_preserves_ticket_path(self):
        self.interaction.channel_id = Config.HOM_SUPPORT_CHANNEL + 1
        with patch("hom.utils.update_ticket_for_user") as update:
            await Support().api_key.callback(self.interaction)
            self.assertEqual(update.await_args.args[2], "Developer API Key")
        self.wom.developer_api_keys.assert_not_awaited()

    async def test_moderator_creation_still_works(self):
        self.interaction.user = Mock()
        with patch("hom.utils.mod_check", return_value=True):
            await ApiKeys.create_api_key.callback(
                ApiKeys(), self.interaction, "Tracker", self.member
            )
        self.assertEqual(self.log.await_args.kwargs["mod"], self.interaction.user)
        self.assertIn(
            "`Tracker` (`••••••••abcd`)",
            self.interaction.edit_original_response.await_args.kwargs["embed"].description,
        )
        self.assertIn(f"||`{self.secret}`||", self.dm.edit.await_args.kwargs["content"])
        self.assert_private()

    async def test_revoke_uses_developer_endpoints(self):
        session = Mock()
        self.interaction.client.wom = WomClient(session)
        member_id = str(self.member.id)
        path = f"{Config.HOM_BASE_API_URL}/developers/{member_id}/api-keys"
        row = dict(
            discordId=member_id,
            developer=self.member.name,
            application="Tracker",
            keySuffix="1234",
            master=False,
            active=True,
            createdAt="2026-01-01T00:00:00Z",
        )

        def respond(method, status, body):
            response = Mock(status=status, json=AsyncMock(return_value=body))
            method.return_value = AsyncMock()
            method.return_value.__aenter__.return_value = response

        respond(session.get, 200, [row])
        respond(session.delete, 200, dict(row, active=False))
        await Support().api_key.callback(self.interaction)
        menu = self.interaction.edit_original_response.await_args.kwargs["view"]
        await menu.revoke.callback(self.interaction)
        confirmation = self.interaction.response.edit_message.await_args.kwargs["view"]
        await confirmation.confirm.callback(self.interaction)
        self.assertEqual(
            [(name, args[0]) for name, args, _ in session.method_calls],
            [("get", path), ("get", path), ("delete", path + "/1234")],
        )
        session.post.assert_not_called()

    async def test_cancel_leaves_key_unchanged(self):
        self.keys.append(self.active)
        menu = await self.open_menu()
        await menu.revoke.callback(self.interaction)
        prompt = self.interaction.response.edit_message.await_args.kwargs["view"]
        await prompt.cancel.callback(self.interaction)
        self.assertTrue(prompt.is_finished())
        self.assertEqual(
            self.interaction.response.edit_message.await_args.kwargs["delete_after"], 300
        )
        self.wom.revoke_api_key.assert_not_awaited()
        self.member.send.assert_not_awaited()

    async def test_role_or_log_failure_keeps_successful_delivery(self):
        self.member.add_roles.side_effect = discord.Forbidden(Mock(status=403), "role")
        self.log.side_effect = discord.Forbidden(Mock(status=403), "log")
        await self.submit()
        self.wom.create_api_key.assert_awaited_once()
        result = self.interaction.edit_original_response.await_args.kwargs["content"]
        self.assertIn("sent by DM", result)
        self.assertIn("API Consumer", result)
        self.assertIn("moderator log", result)
        self.assert_private()
