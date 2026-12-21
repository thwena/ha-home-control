"""Set up and manage Home Control Permissions in Home Assistant."""

from hashlib import sha256

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import DOMAIN, TOKEN_PATTERN

TOKEN_SCHEMA = vol.Schema({
    vol.Required("credential"): selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    ),
})
NAME_SCHEMA = vol.Schema({
    vol.Required("label"): str,
    vol.Required("entity_id"): selector.EntitySelector(),
})


def digest(credential):
    """Validate the dedicated credential and retain only its digest."""
    if TOKEN_PATTERN.fullmatch(credential):
        return sha256(credential.encode("ascii")).hexdigest()
    return None


class HomeControlConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Create a single Home Control Permissions configuration entry."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        if self.hass.data.get(DOMAIN, {}).get("yaml"):
            return self.async_abort(reason="yaml_configured")
        errors = {}
        if user_input is not None:
            credential = digest(user_input["credential"])
            if credential:
                return self.async_create_entry(
                    title="Home Control Permissions",
                    data={"credential_sha256": credential},
                )
            errors["credential"] = "invalid_credential"
        return self.async_show_form(step_id="user", data_schema=TOKEN_SCHEMA, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return HomeControlOptionsFlow()


class HomeControlOptionsFlow(config_entries.OptionsFlow):
    """Edit permitted reads and exact action targets."""

    async def async_step_init(self, user_input=None):
        return self.async_show_menu(
            step_id="init",
            menu_options=["add_state", "add_action", "remove_state", "remove_action", "rotate"],
        )

    def _permissions(self, key):
        return dict(self.config_entry.options.get(key, {}))

    def _save(self, key, value):
        return self.async_create_entry(title="", data={**self.config_entry.options, key: value})

    def _entity_errors(self, user_input, key):
        label = user_input["label"].strip()
        if not label or len(label) > 100:
            return {"label": "invalid_label"}
        if label in self._permissions(key):
            return {"label": "duplicate_label"}
        if self.hass.states.get(user_input["entity_id"]) is None:
            return {"entity_id": "unknown_entity"}
        return {}

    async def async_step_add_state(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = self._entity_errors(user_input, "states")
            if not errors:
                states = self._permissions("states")
                states[user_input["label"].strip()] = user_input["entity_id"]
                return self._save("states", states)
        return self.async_show_form(step_id="add_state", data_schema=NAME_SCHEMA, errors=errors)

    async def async_step_add_action(self, user_input=None):
        errors = {}
        if user_input is not None:
            errors = self._entity_errors(user_input, "actions")
            if not errors:
                self.action_label = user_input["label"].strip()
                self.action_entity = user_input["entity_id"]
                return await self.async_step_select_action()
        return self.async_show_form(step_id="add_action", data_schema=NAME_SCHEMA, errors=errors)

    async def async_step_select_action(self, user_input=None):
        domain = self.action_entity.split(".", 1)[0]
        choices = sorted(f"{domain}.{service}" for service in self.hass.services.async_services().get(domain, {}))
        if not choices:
            return self.async_abort(reason="no_actions")
        if user_input is not None and user_input["service"] in choices:
            actions = self._permissions("actions")
            actions[self.action_label] = {"service": user_input["service"], "entity_id": self.action_entity}
            return self._save("actions", actions)
        return self.async_show_form(
            step_id="select_action",
            data_schema=vol.Schema({vol.Required("service"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=choices)
            )}),
        )

    async def _remove(self, key, step, user_input):
        permissions = self._permissions(key)
        if not permissions:
            return self.async_abort(reason="no_permissions")
        if user_input is not None and user_input["label"] in permissions:
            del permissions[user_input["label"]]
            return self._save(key, permissions)
        return self.async_show_form(
            step_id=step,
            data_schema=vol.Schema({vol.Required("label"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=sorted(permissions))
            )}),
        )

    async def async_step_remove_state(self, user_input=None):
        return await self._remove("states", "remove_state", user_input)

    async def async_step_remove_action(self, user_input=None):
        return await self._remove("actions", "remove_action", user_input)

    async def async_step_rotate(self, user_input=None):
        errors = {}
        if user_input is not None:
            credential = digest(user_input["credential"])
            if credential:
                return self._save("credential_sha256", credential)
            errors["credential"] = "invalid_credential"
        return self.async_show_form(step_id="rotate", data_schema=TOKEN_SCHEMA, errors=errors)
