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
        modal = api_key.ApiKeyModal(self.member.id)
        modal.project._value = project
        modal.description._value = description
        await modal.on_submit(self.interaction)

    async def confirm(self, regenerate=False):
        menu = api_key.KeyMenu(self.member.id, [self.active])
        button = menu.regenerate if regenerate else menu.revoke
        await button.callback(self.interaction)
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
        self.assertIn(menu.create, menu.children)
        await menu.create.callback(self.interaction)
        modal = self.interaction.response.send_modal.await_args.args[0]
        self.assertEqual((modal.project.max_length, modal.description.max_length), (25, 100))
        await self.submit()
        self.wom.create_api_key.assert_awaited_once_with(self.member.id, "developer", "Tracker")
        self.assertIn(self.secret, self.dm.edit.await_args.kwargs["content"])
        self.member.add_roles.assert_awaited_once()
        self.assertIn("Clan stats", self.log.await_args.args[1])
        self.assertIn("…abcd", self.log.await_args.args[1])
        self.assertNotIn(self.member.id, api_key._drafts)
        self.assert_private()

    async def test_navigation_and_additional_key_ticket(self):
        self.keys.extend([self.revoked, self.active, self.active._replace(suffix="5678")])
        menu = await self.open_menu()
        self.assertNotIn(menu.create, menu.children)
        self.assertIn(menu.regenerate, menu.children)
        self.assertEqual(menu.key, self.active)
        with patch("hom.utils.create_ticket_for_user") as ticket:
            await menu.create_another.callback(self.interaction)
            self.assertIn("additional project", ticket.await_args.args[1])
        menu = await self.open_menu()
        self.interaction.response.is_done.return_value = False
        await menu.next_key.callback(self.interaction)
        next_menu = self.interaction.response.edit_message.await_args.kwargs["view"]
        self.assertEqual(next_menu.key.suffix, "5678")
        await next_menu.next_key.callback(self.interaction)
        history = self.interaction.response.edit_message.await_args.kwargs["view"]
        self.assertNotIn(history.revoke, history.children)
        self.assertNotIn(history.create, history.children)

    async def test_no_changes_on_unavailable_lookup(self):
        self.wom.developer_api_keys.return_value = None
        self.assertIs(type(await self.open_menu()), api_key.KeyHelp)
        await self.submit()
        await self.confirm(True)
        self.wom.create_api_key.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_closed_dms_keep_private_draft_and_block_all_changes(self):
        self.member.send.side_effect = discord.Forbidden(Mock(status=403), "closed")
        await self.submit()
        self.assertEqual(api_key.ApiKeyModal(self.member.id).description.default, "Clan stats")
        self.assertIsNone(api_key.ApiKeyModal(999).project.default)
        self.keys.append(self.active)
        await self.confirm()
        await self.confirm(True)
        self.wom.create_api_key.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()
        self.assertIn(
            "Direct Messages", self.interaction.edit_original_response.await_args.kwargs["content"]
        )

    async def test_reject_blank_form_and_foreign_user(self):
        await self.submit(project="   ")
        await api_key.ApiKeyModal(999).on_submit(self.interaction)
        self.assertFalse(await api_key.KeyMenu(999, []).interaction_check(self.interaction))
        self.member.send.assert_not_awaited()
        self.wom.create_api_key.assert_not_awaited()

    async def test_block_stale_form_and_stale_or_ambiguous_revocations(self):
        self.keys.append(self.active)
        await self.submit()
        for keys in (
            [self.revoked],
            [self.active, self.active],
            [self.active._replace(application="Changed")],
            [self.active._replace(master=True)],
        ):
            self.keys[:] = keys
            await self.confirm(True)
        self.wom.create_api_key.assert_not_awaited()
        self.wom.revoke_api_key.assert_not_awaited()

    async def test_master_keys_cannot_be_managed(self):
        self.keys.append(self.active._replace(master=True))
        menu = await self.open_menu()
        for button in (menu.revoke, menu.regenerate, menu.create):
            self.assertNotIn(button, menu.children)

    async def test_revoke_only_selected_key(self):
        self.keys.extend([self.active, self.active._replace(suffix="5678")])
        await self.confirm()
        self.wom.revoke_api_key.assert_awaited_once_with(str(self.member.id), "1234")
        self.wom.create_api_key.assert_not_awaited()
        self.assertEqual(self.revocation_log.await_args.args[2], [self.revoked])

    async def test_regeneration_preserves_project_and_does_not_repeat_role(self):
        self.keys.append(self.active)
        self.member.roles = [self.member.guild.get_role.return_value]
        await self.confirm(True)
        self.wom.revoke_api_key.assert_awaited_once_with(str(self.member.id), "1234")
        self.wom.create_api_key.assert_awaited_once_with(self.member.id, "developer", "Tracker")
        self.member.add_roles.assert_not_awaited()
        self.assertIn(self.secret, self.dm.edit.await_args.kwargs["content"])
        self.assert_private()

    async def test_uncertain_revocation_never_creates_replacement(self):
        self.keys.append(self.active)
        self.wom.revoke_api_key.return_value = None
        await self.confirm(True)
        self.wom.create_api_key.assert_not_awaited()
        self.assertEqual(self.revocation_log.await_args.args[3], 1)

    async def test_failed_replacement_reports_revocation(self):
        self.keys.append(self.active)
        self.wom.create_api_key.return_value = None
        await self.confirm(True)
        result = self.interaction.edit_original_response.await_args.kwargs["content"]
        self.assertIn("was revoked", result)
        self.assertIn("Could not confirm", result)
        self.wom.create_api_key.assert_awaited_once()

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
        self.assertIn(self.secret, self.dm.edit.await_args.kwargs["content"])
        self.assert_private()

    async def test_regenerate_uses_developer_endpoints(self):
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
        respond(session.post, 201, {"key": self.secret, "details": dict(row, keySuffix="abcd")})
        await Support().api_key.callback(self.interaction)
        menu = self.interaction.edit_original_response.await_args.kwargs["view"]
        await menu.regenerate.callback(self.interaction)
        confirmation = self.interaction.response.edit_message.await_args.kwargs["view"]
        await confirmation.confirm.callback(self.interaction)
        self.assertEqual(
            [(name, args[0]) for name, args, _ in session.method_calls],
            [("get", path), ("get", path), ("delete", path + "/1234"), ("post", path)],
        )
        payload = session.post.call_args.kwargs["json"]
        self.assertEqual(payload["discordUsername"], self.member.name)
        self.assertEqual(payload["application"], "Tracker")
        self.assertIn(self.secret, self.dm.edit.await_args.kwargs["content"])
        self.assert_private()

    async def test_cancel_leaves_key_unchanged(self):
        self.keys.append(self.active)
        menu = await self.open_menu()
        await menu.revoke.callback(self.interaction)
        prompt = self.interaction.response.edit_message.await_args.kwargs["view"]
        await prompt.cancel.callback(self.interaction)
        self.assertTrue(prompt.is_finished())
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
