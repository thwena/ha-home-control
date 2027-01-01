"""Broker regressions; run with Home Assistant installed in the test environment."""
import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.exceptions import HomeAssistantError
from aiohttp import web

from custom_components.home_control import ActionView, StateView, MusicExclusiveView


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


class ExclusiveBrokerTests(IsolatedAsyncioTestCase):
    def setUp(self):
        BrokerTests.setUp(self)
        self.garage = "media_player.garage"
        self.unrelated = "media_player.television"
        self.settings = self.hass.data["home_control"]["yaml"]
        self.settings["exclusive_music"] = True
        self.settings["actions"]["play group"] = {"service": "media_player.media_play", "entity_id": self.group}
        self.settings["actions"]["play office"] = {"service": "media_player.media_play", "entity_id": self.member}
        self.hass.data["home_control"]["music_lock"] = asyncio.Lock()
        for entity in (self.group, self.member, self.garage, self.unrelated):
            self.hass.states[entity] = SimpleNamespace(state="idle", attributes={})
        self.registry = SimpleNamespace(entities={
            entity: SimpleNamespace(entity_id=entity, platform="music_assistant" if entity != self.unrelated else "other", disabled_by=None)
            for entity in (self.group, self.member, self.garage, self.unrelated)
        })

    def resume_request(self):
        async def chunks(_size):
            yield b'{"operation":"resume"}'
        return SimpleNamespace(headers=self.request.headers, content=SimpleNamespace(iter_chunked=chunks))

    async def test_opt_in_discovery_and_last_play_wins(self):
        self.hass.states[self.garage].state = "playing"
        self.hass.states[self.unrelated].state = "playing"
        calls = []
        first_started = asyncio.Event()
        release_first = asyncio.Event()

        async def service(domain, action, data, *, blocking):
            entity = data["entity_id"]
            calls.append((action, entity))
            if action == "media_play" and entity == self.group:
                first_started.set()
                await release_first.wait()
            self.hass.states[entity].state = "idle" if action == "media_stop" else "playing"

        self.hass.services.async_call.side_effect = service
        view = MusicExclusiveView(self.hass)
        with patch("custom_components.home_control.er.async_get", return_value=self.registry):
            first = asyncio.create_task(view.post(self.resume_request(), self.group))
            await first_started.wait()
            second = asyncio.create_task(view.post(self.resume_request(), self.member))
            await asyncio.sleep(0)
            release_first.set()
            results = await asyncio.gather(first, second)
        self.assertEqual([r.status for r in results], [200, 200])
        self.assertEqual(calls, [
            ("media_stop", self.garage), ("media_stop", self.member), ("media_stop", self.group), ("media_play", self.group),
            ("media_stop", self.garage), ("media_stop", self.member), ("media_stop", self.group), ("media_play", self.member),
        ])
        self.assertEqual(self.hass.states[self.unrelated].state, "playing")

    async def test_no_target_grant_means_no_global_stop(self):
        self.hass.states[self.member].state = "playing"
        with patch("custom_components.home_control.er.async_get", return_value=self.registry):
            with self.assertRaises(web.HTTPForbidden):
                await MusicExclusiveView(self.hass).post(self.resume_request(), self.garage)
        self.hass.services.async_call.assert_not_awaited()

    async def test_opt_out_returns_fallback_without_any_service_call(self):
        self.settings["exclusive_music"] = False
        response = await MusicExclusiveView(self.hass).post(self.resume_request(), self.group)
        self.assertEqual(json.loads(response.text), {"exclusive": False})
        self.hass.services.async_call.assert_not_awaited()
