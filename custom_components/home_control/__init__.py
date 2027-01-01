"""Expose an allowlisted subset of Home Assistant to the Home Control server."""

import asyncio
from hashlib import sha256
from hmac import compare_digest
import json
import logging
import re

from aiohttp import web
import voluptuous as vol

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .exclusive import StopFailed, stop_conflicts

DOMAIN = "home_control"
_LOGGER = logging.getLogger(__name__)
CREDENTIAL_HEADER = "X-Home-Control-Token"
TOKEN_PATTERN = re.compile(r"[a-f0-9]{64}")
TEXT = vol.All(cv.string, vol.Length(min=1, max=100))
ACTION_SCHEMA = vol.Schema({
    vol.Required("service"): cv.service,
    vol.Required("entity_id"): cv.entity_id,
})


def _broker_config(settings):
    """Require fixed targets that belong to the action's domain."""
    for label, action in settings["actions"].items():
        domain = action["service"].split(".", 1)[0]
        if not action["entity_id"].startswith(f"{domain}."):
            raise vol.Invalid(f"Action {label!r} must target an entity in the service domain")
    return settings


CONFIG_SCHEMA = vol.Schema({
    DOMAIN: vol.All(
        vol.Schema({
            vol.Required("credential_sha256"): vol.Match(r"^[a-f0-9]{64}$"),
            vol.Optional("states", default=dict): {TEXT: cv.entity_id},
            vol.Optional("exclusive_music", default=False): bool,
            vol.Optional("actions", default=dict): {TEXT: ACTION_SCHEMA},
        }),
        _broker_config,
    )
}, extra=vol.ALLOW_EXTRA)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register endpoints with a dedicated credential and static permissions."""
    hass.data[DOMAIN] = {"yaml": config.get(DOMAIN), "music_lock": asyncio.Lock()}
    hass.http.register_view(StateView(hass))
    hass.http.register_view(ActionView(hass))
    hass.http.register_view(LightColorView(hass))
    hass.http.register_view(ClimateTemperatureView(hass))
    hass.http.register_view(MusicPlaybackView(hass))
    hass.http.register_view(MusicExclusiveView(hass))
    hass.http.register_view(MusicLibraryView(hass))
    hass.http.register_view(MusicShuffleView(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Allow the broker to use the integration entry's active settings."""
    hass.data[DOMAIN]["entry"] = entry
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Stop accepting the entry's credential when it is unloaded."""
    hass.data[DOMAIN].pop("entry", None)
    return True


class BrokerView(HomeAssistantView):
    """Authenticate without accepting a Home Assistant account token."""

    requires_auth = False

    def __init__(self, hass):
        self.hass = hass

    def require_action(self, request, service, entity_id):
        """Require an exact Home Assistant service and entity grant."""
        settings = self.authenticate(request)
        if {"service": service, "entity_id": entity_id} not in settings.get("actions", {}).values():
            raise web.HTTPForbidden()

    def authenticate(self, request):
        """Authenticate using the current entry or legacy YAML configuration."""
        broker = self.hass.data[DOMAIN]
        entry = broker.get("entry")
        settings = {**entry.data, **entry.options} if entry else broker.get("yaml")
        token = request.headers.get(CREDENTIAL_HEADER, "")
        if not settings or not TOKEN_PATTERN.fullmatch(token) or not compare_digest(
            sha256(token.encode("ascii")).hexdigest(), settings["credential_sha256"]
        ):
            raise web.HTTPUnauthorized()
        return settings


class StateView(BrokerView):
    """Return the current state of a specifically allowed entity."""

    name = "api:home-control:state"
    url = "/api/home_control/v1/state/{entity_id}"

    async def get(self, request, entity_id):
        """Read the state without exposing the entity's other attributes."""
        settings = self.authenticate(request)
        if entity_id not in settings.get("states", {}).values():
            raise web.HTTPForbidden()
        state = self.hass.states.get(entity_id)
        if state is None:
            raise web.HTTPNotFound()
        result = {"state": state.state}
        if entity_id.startswith("media_player."):
            features = state.attributes.get("supported_features", 0)
            features = int(features) if isinstance(features, int) and not isinstance(features, bool) else 0
            capabilities = {
                "media_play": MediaPlayerEntityFeature.PLAY,
                "media_pause": MediaPlayerEntityFeature.PAUSE,
                "media_stop": MediaPlayerEntityFeature.STOP,
                "media_previous_track": MediaPlayerEntityFeature.PREVIOUS_TRACK,
                "media_next_track": MediaPlayerEntityFeature.NEXT_TRACK,
                "shuffle_set": MediaPlayerEntityFeature.SHUFFLE_SET,
                "volume_up": MediaPlayerEntityFeature.VOLUME_STEP | MediaPlayerEntityFeature.VOLUME_SET,
                "volume_down": MediaPlayerEntityFeature.VOLUME_STEP | MediaPlayerEntityFeature.VOLUME_SET,
                "play_media": MediaPlayerEntityFeature.PLAY_MEDIA,
            }
            members = state.attributes.get("group_members")
            readable = set(settings.get("states", {}).values())
            result["media"] = {
                "controls": [name for name, flag in capabilities.items() if features & flag],
                **({"group_members": [
                    member for member in members
                    if isinstance(member, str) and member.startswith("media_player.") and member in readable
                ]} if isinstance(members, (list, tuple)) else {}),
                **({"shuffle": shuffle} if type(shuffle := state.attributes.get("shuffle")) is bool else {}),
                **{key: value[:200] for key in ("media_title", "media_artist")
                   if isinstance(value := state.attributes.get(key), str)},
            }
        if entity_id.startswith("climate."):
            data = climate_temperature(state, self.hass.config.units.temperature_unit)
            if data:
                result["temperature"] = data
        if entity_id.startswith("light."):
            white = light_white(state, self.hass.states)
            if white:
                result["white"] = white
            brightness = light_brightness(state)
            if brightness is not None:
                result["brightness"] = {"current": brightness or None}
        return web.json_response(result, headers={"Cache-Control": "no-store"})


class ActionView(BrokerView):
    """Invoke an explicitly allowed Home Assistant action on its fixed target."""

    name = "api:home-control:action"
    url = "/api/home_control/v1/action/{domain}/{service}/{entity_id}"

    async def post(self, request, domain, service, entity_id):
        """Build service data entirely from the approved fixed target."""
        self.require_action(request, f"{domain}.{service}", entity_id)
        return await self.call(domain, service, {"entity_id": entity_id})

    async def call(self, domain, service, data):
        """Invoke the approved service."""

        try:
            await self.hass.services.async_call(
                domain, service, data, blocking=True
            )
        except Exception:
            # Log server-side context, never return provider exception text or service data.
            _LOGGER.exception("Home Control service failed: %s.%s on %s", domain, service, data.get("entity_id"))
            return web.json_response({"error": "service_execution_failed"}, status=502,
                                     headers={"Cache-Control": "no-store"})
        return web.json_response({"accepted": True}, headers={"Cache-Control": "no-store"})


def music_uri_match(value):
    if not isinstance(value, str) or len(value) > 180:
        return None
    match = re.fullmatch(
        r"([a-z][a-z0-9_]*):\/\/(playlist|album|artist|track|radio|audiobook|podcast|podcast_episode)\/[a-zA-Z0-9._~%:/+-]+",
        value,
    )
    return match if match and match[1] not in {"file", "http", "https", "ftp", "smb", "rtsp"} else None


class MusicLibraryView(BrokerView):
    """Browse the library associated with the exact allowed MA player."""

    name = "api:home-control:music-library"
    url = "/api/home_control/v1/music-library/{entity_id}"
    page_size = 25

    async def post(self, request, entity_id):
        self.require_action(request, "media_player.browse_media", entity_id)
        player = er.async_get(self.hass).async_get(entity_id)
        if not player or player.platform != "music_assistant" or not player.config_entry_id:
            raise web.HTTPNotFound()
        data = await read_parameters(request)
        kind = data.get("kind")
        query = data.get("query", "")
        page = data.get("page", 0)
        favorites = data.get("favorites", False)
        if (kind not in ("playlist", "album", "artist", "track", "radio")
                or not isinstance(query, str) or len(query) > 60
                or type(page) is not int or not 0 <= page <= 40000
                or type(favorites) is not bool
                or set(data) - {"kind", "query", "page", "favorites"}):
            raise web.HTTPBadRequest()
        params = {"config_entry_id": player.config_entry_id, "media_type": kind,
                  "limit": self.page_size, "offset": page * self.page_size}
        if favorites:
            params["favorite"] = True
        if query.strip():
            params["search"] = query.strip()
        try:
            result = await self.hass.services.async_call(
                "music_assistant", "get_library", params, blocking=True, return_response=True,
            )
        except Exception:
            _LOGGER.exception("Home Control Music Assistant library request failed for %s", entity_id)
            return web.json_response({"error": "service_execution_failed"}, status=502,
                                     headers={"Cache-Control": "no-store"})
        items = result.get("items", [])
        return web.json_response({
            "items": [{"name": str(item["name"])[:200], "uri": item["uri"]}
                      for item in items[:self.page_size]
                      if item.get("name") and music_uri_match(item.get("uri"))],
            "more": len(items) >= self.page_size and page < 40000,
        }, headers={"Cache-Control": "no-store"})


class MusicShuffleView(ActionView):
    """Set shuffle on a permitted media player."""

    name = "api:home-control:music-shuffle"
    url = "/api/home_control/v1/music-shuffle/{entity_id}"

    async def post(self, request, entity_id):
        if not entity_id.startswith("media_player."):
            raise web.HTTPNotFound()
        self.require_action(request, "media_player.shuffle_set", entity_id)
        data = await read_parameters(request)
        if set(data) != {"shuffle"} or type(data["shuffle"]) is not bool:
            raise web.HTTPBadRequest()
        return await self.call("media_player", "shuffle_set", {
            "entity_id": entity_id, "shuffle": data["shuffle"],
        })


class MusicPlaybackView(ActionView):
    """Start one configured Music Assistant URI on an allowed player."""

    name = "api:home-control:music-playback"
    url = "/api/home_control/v1/music-playback/{entity_id}"

    async def post(self, request, entity_id):
        if not entity_id.startswith("media_player."):
            raise web.HTTPNotFound()
        self.require_action(request, "media_player.play_media", entity_id)
        data = await read_parameters(request)
        media_id = data.get("media_id")
        pre_roll = data.get("pre_roll", False)
        match = music_uri_match(media_id)
        library = data.get("library", False)
        if (not match or type(pre_roll) is not bool or type(library) is not bool
                or set(data) - {"media_id", "pre_roll", "library"}):
            raise web.HTTPBadRequest()
        if library:
            self.require_action(request, "media_player.browse_media", entity_id)
            player = er.async_get(self.hass).async_get(entity_id)
            if not player or player.platform != "music_assistant":
                raise web.HTTPNotFound()
        if pre_roll:
            script = "script.living_room_play_music_with_preroll"
            self.require_action(request, "script.turn_on", script)
            return await self.call("script", "turn_on", {
                "entity_id": script, "variables": {"media_id": media_id},
            })
        return await self.call("media_player", "play_media", {
            "entity_id": entity_id, "media_content_id": media_id, "media_content_type": match[2],
        })


class MusicExclusiveView(ActionView):
    """Start playback after an explicitly opted-in global MA Stop handoff."""

    name = "api:home-control:music-exclusive"
    url = "/api/home_control/v1/music-exclusive/{entity_id}"

    def eligible_players(self):
        registry = er.async_get(self.hass)
        return {
            entry.entity_id for entry in registry.entities.values()
            if entry.platform == "music_assistant"
            and entry.entity_id.startswith("media_player.")
            and entry.disabled_by is None
        }

    async def post(self, request, entity_id):
        # No new permission for reading or playing arbitrary players. When the
        # administrator opts out, the client may use the original explicit path.
        settings = self.authenticate(request)
        if not settings.get("exclusive_music", False) or entity_id not in self.eligible_players():
            return web.json_response({"exclusive": False}, headers={"Cache-Control": "no-store"})

        body = await read_parameters(request)
        operation = body.get("operation")
        if operation == "resume" and set(body) == {"operation"}:
            service = "media_play"
            params = {"entity_id": entity_id}
            domain = "media_player"
        elif operation == "play":
            media_id = body.get("media_id")
            match = music_uri_match(media_id)
            library = body.get("library", False)
            pre_roll = body.get("pre_roll", False)
            if (not match or type(library) is not bool or type(pre_roll) is not bool
                    or library and pre_roll
                    or set(body) - {"operation", "media_id", "library", "pre_roll"}):
                raise web.HTTPBadRequest()
            service = "play_media"
            domain = "media_player"
            params = {"entity_id": entity_id, "media_content_id": media_id, "media_content_type": match[2]}
        else:
            raise web.HTTPBadRequest()

        def authorize():
            self.require_action(request, "media_player." + service, entity_id)
            if operation == "play" and library:
                self.require_action(request, "media_player.browse_media", entity_id)
            if operation == "play" and pre_roll:
                self.require_action(request, "script.turn_on", "script.living_room_play_music_with_preroll")

        authorize()
        # One queue across all browser clients; later Play requests run after
        # earlier ones and replace their playback, not race separate Stops.
        async with self.hass.data[DOMAIN]["music_lock"]:
            settings = self.authenticate(request)
            if not settings.get("exclusive_music", False):
                return web.json_response({"exclusive": False}, headers={"Cache-Control": "no-store"})
            authorize()
            players = self.eligible_players()
            if entity_id not in players:
                raise web.HTTPConflict()
            try:
                async with asyncio.timeout(45):
                    broker = self.hass.data[DOMAIN]
                    now = asyncio.get_running_loop().time()
                    last = broker.get("music_last_started")
                    previous = last[0] if last and now - last[1] <= 20 else None
                    await stop_conflicts(self.hass, players, entity_id, previous=previous)
                    # Record the attempt before invoking Play: it can be accepted
                    # by the provider even when the response is lost or delayed.
                    broker["music_last_started"] = (entity_id, asyncio.get_running_loop().time())
                    try:
                        if operation == "play" and pre_roll:
                            # Invoke the same fixed, allowlisted script synchronously.
                            # script.turn_on would return before the delayed playback.
                            return await self.call("script", "living_room_play_music_with_preroll", {"media_id": media_id})
                        return await self.call(domain, service, params)
                    finally:
                        broker["music_last_started"] = (entity_id, asyncio.get_running_loop().time())
            except StopFailed:
                _LOGGER.exception("Home Control exclusive playback could not stop competing playback for %s", entity_id)
                return web.json_response({"error": "exclusive_stop_failed"}, status=502,
                                         headers={"Cache-Control": "no-store"})
            except TimeoutError:
                _LOGGER.warning("Home Control exclusive playback timed out for %s", entity_id)
                return web.json_response({"error": "exclusive_timeout"}, status=504,
                                         headers={"Cache-Control": "no-store"})


async def read_parameters(request):
    """Read the small, fixed-shape bodies used by parameterized actions."""
    body = bytearray()
    async for chunk in request.content.iter_chunked(256):
        body.extend(chunk)
        if len(body) > 256:
            raise web.HTTPRequestEntityTooLarge(max_size=256, actual_size=len(body))
    try:
        data = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise web.HTTPBadRequest() from error
    if not isinstance(data, dict):
        raise web.HTTPBadRequest()
    return data


def native_white(state):
    """Return native color-temperature limits in Kelvin."""
    if state is None or state.state in {"unknown", "unavailable"}:
        return None
    attrs = state.attributes
    if "color_temp" not in (attrs.get("supported_color_modes") or ()):
        return None
    minimum = attrs.get("min_color_temp_kelvin")
    maximum = attrs.get("max_color_temp_kelvin")
    if type(minimum) is not int or type(maximum) is not int or not 0 < minimum <= maximum:
        return None
    kelvin = attrs.get("color_temp_kelvin")
    return {
        "min": minimum,
        "max": maximum,
        "current": kelvin if type(kelvin) is int and minimum <= kelvin <= maximum else None,
    }


def light_white(state, states):
    """Use the light's range, or the common range of its group members."""
    result = native_white(state)
    if result or state is None or state.state in {"unknown", "unavailable"}:
        return result
    members = state.attributes.get("entity_id")
    if not isinstance(members, (list, tuple)):
        return None
    ranges = [
        limits for entity_id in members
        if isinstance(entity_id, str) and entity_id.startswith("light.")
        and entity_id != state.entity_id
        and (limits := native_white(states.get(entity_id))) is not None
    ]
    if not ranges:
        return None
    minimum = max(limits["min"] for limits in ranges)
    maximum = min(limits["max"] for limits in ranges)
    return {"min": minimum, "max": maximum, "current": None} if minimum <= maximum else None


def light_brightness(state):
    """Return the current brightness percent, or zero when it is not reported."""
    if state is None or state.state in {"unknown", "unavailable"}:
        return None
    modes = state.attributes.get("supported_color_modes") or ()
    if not any(mode in modes for mode in ("brightness", "color_temp", "hs", "rgb", "rgbw", "rgbww", "white", "xy")):
        return None
    raw = state.attributes.get("brightness")
    return max(1, round(raw * 100 / 255)) if type(raw) is int and 1 <= raw <= 255 else 0


class LightColorView(ActionView):
    """Set RGB on one light with an explicit light.turn_on grant."""

    name = "api:home-control:light-color"
    url = "/api/home_control/v1/light-color/{entity_id}"

    async def post(self, request, entity_id):
        """Accept either RGB or native white temperature for the fixed light."""
        self.require_action(request, "light.turn_on", entity_id)
        data = await read_parameters(request)
        if set(data) == {"brightness_pct"}:
            value = data["brightness_pct"]
            if light_brightness(self.hass.states.get(entity_id)) is None:
                raise web.HTTPConflict(reason="Brightness is unavailable for this light")
            if type(value) is not int or not 1 <= value <= 100:
                raise web.HTTPBadRequest(reason="Brightness must be from 1 to 100 percent")
            return await self.call("light", "turn_on", {"entity_id": entity_id, "brightness_pct": value})
        if set(data) == {"color_temp_kelvin"}:
            limits = light_white(self.hass.states.get(entity_id), self.hass.states)
            kelvin = data["color_temp_kelvin"]
            if not limits:
                raise web.HTTPConflict(reason="Native white temperature is unavailable for this light")
            if type(kelvin) is not int or not limits["min"] <= kelvin <= limits["max"]:
                raise web.HTTPBadRequest(reason="Kelvin value is outside this light's supported range")
            return await self.call("light", "turn_on", {"entity_id": entity_id, "color_temp_kelvin": kelvin})
        rgb = data.get("rgb_color")
        if (
            not isinstance(rgb, list)
            or len(rgb) != 3
            or any(type(channel) is not int or not 0 <= channel <= 255 for channel in rgb)
            or set(data) != {"rgb_color"}
        ):
            raise web.HTTPBadRequest(reason="Expected three RGB channels from 0 to 255")
        return await self.call("light", "turn_on", {"entity_id": entity_id, "rgb_color": rgb})


def climate_temperature(state, unit):
    """Return a valid single setpoint or auto-mode range."""
    if state is None or state.state in {"unavailable", "unknown"}:
        return None
    attrs = state.attributes
    minimum = attrs.get("min_temp")
    maximum = attrs.get("max_temp")
    if not all(type(value) in (int, float) for value in (minimum, maximum)):
        return None
    result = {
        "current": attrs.get("current_temperature"),
        "min": minimum,
        "max": maximum,
        "unit": unit,
    }
    if state.state == "heat_cool":
        low = attrs.get("target_temp_low")
        high = attrs.get("target_temp_high")
        if not all(type(value) in (int, float) for value in (low, high)):
            return None
        if not minimum <= low < high <= maximum:
            return None
        return {**result, "low": low, "high": high}

    target = attrs.get("temperature")
    if type(target) not in (int, float) or not minimum <= target <= maximum:
        return None
    return {**result, "target": target}


class ClimateTemperatureView(ActionView):
    """Set the permitted thermostat's single target or auto-mode range."""

    name = "api:home-control:climate-temperature"
    url = "/api/home_control/v1/climate-temperature/{entity_id}"

    async def post(self, request, entity_id):
        self.require_action(request, "climate.set_temperature", entity_id)
        data = await read_parameters(request)
        limits = climate_temperature(self.hass.states.get(entity_id), self.hass.config.units.temperature_unit)
        if not limits:
            raise web.HTTPConflict(reason="This thermostat has no available temperature targets")
        fields = {"target_temp_low", "target_temp_high"} if "low" in limits else {"temperature"}
        if set(data) != fields:
            raise web.HTTPConflict(reason="Thermostat mode changed. Refresh and try again.")
        if any(type(value) not in (int, float) or not limits["min"] <= value <= limits["max"]
               for value in data.values()):
            raise web.HTTPBadRequest(reason="Temperature is outside the thermostat's allowed range")
        if "low" in limits and data["target_temp_low"] >= data["target_temp_high"]:
            raise web.HTTPBadRequest(reason="Heating target must be below cooling target")
        return await self.call("climate", "set_temperature", {"entity_id": entity_id, **data})
