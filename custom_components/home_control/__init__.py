"""Expose an allowlisted subset of Home Assistant to the Home Control server."""

from hashlib import sha256
from hmac import compare_digest
import re

from aiohttp import web
import voluptuous as vol

from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

DOMAIN = "home_control"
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
            vol.Optional("actions", default=dict): {TEXT: ACTION_SCHEMA},
        }),
        _broker_config,
    )
}, extra=vol.ALLOW_EXTRA)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register endpoints with a dedicated credential and static permissions."""
    hass.data[DOMAIN] = {"yaml": config.get(DOMAIN)}
    hass.http.register_view(StateView(hass))
    hass.http.register_view(ActionView(hass))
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
        return web.json_response({"state": state.state}, headers={"Cache-Control": "no-store"})


class ActionView(BrokerView):
    """Invoke an explicitly allowed Home Assistant action on its fixed target."""

    name = "api:home-control:action"
    url = "/api/home_control/v1/action/{domain}/{service}/{entity_id}"

    async def post(self, request, domain, service, entity_id):
        """Build service data entirely from the approved fixed target."""
        settings = self.authenticate(request)
        if {"service": f"{domain}.{service}", "entity_id": entity_id} not in settings.get("actions", {}).values():
            raise web.HTTPForbidden()
        try:
            await self.hass.services.async_call(
                domain, service, {"entity_id": entity_id}, blocking=True
            )
        except (HomeAssistantError, vol.Invalid) as error:
            raise web.HTTPBadGateway() from error
        return web.json_response({"accepted": True}, headers={"Cache-Control": "no-store"})
