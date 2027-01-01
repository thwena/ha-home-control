"""Broker regressions; run with Home Assistant installed in the test environment."""
import hashlib
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.exceptions import HomeAssistantError
from aiohttp import web

from custom_components.home_control import ActionView, StateView


class BrokerTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.group = "media_player.whole_house"
        self.member = "media_player.office"
        token = "a" * 64
        settings = {
            "credential_sha256": hashlib.sha256(token.encode()).hexdigest(),
            "states": {"group": self.group, "office": self.member},
            "actions": {"pause": {"service": "media_player.media_pause", "entity_id": self.member}},
        }
        self.request = SimpleNamespace(headers={"X-Home-Control-Token": token})
        self.hass = SimpleNamespace(
            data={"home_control": {"yaml": settings}},
            states={self.group: SimpleNamespace(state="playing", attributes={
                "supported_features": int(MediaPlayerEntityFeature.PAUSE | MediaPlayerEntityFeature.STOP),
                "group_members": [self.group, self.member, "media_player.private", None],
            })},
            services=SimpleNamespace(async_call=AsyncMock()),
        )

    async def test_group_members_filtered_to_readable_entities(self):
        response = await StateView(self.hass).get(self.request, self.group)
        data = json.loads(response.text)
        self.assertEqual(data["media"]["group_members"], [self.group, self.member])
        self.assertIn("media_stop", data["media"]["controls"])

    async def test_service_failure_is_logged_and_sanitized(self):
        self.hass.services.async_call.side_effect = HomeAssistantError("private provider failure")
        with self.assertLogs("custom_components.home_control", level="ERROR") as logs:
            response = await ActionView(self.hass).post(self.request, "media_player", "media_pause", self.member)
        self.assertEqual(response.status, 502)
        self.assertEqual(json.loads(response.text), {"error": "service_execution_failed"})
        self.assertIn(self.member, logs.output[0])
        self.assertNotIn("private provider failure", response.text)

    async def test_missing_permission_does_not_call_service(self):
        with self.assertRaises(web.HTTPForbidden):
            await ActionView(self.hass).post(self.request, "media_player", "media_pause", self.group)
        self.hass.services.async_call.assert_not_awaited()
