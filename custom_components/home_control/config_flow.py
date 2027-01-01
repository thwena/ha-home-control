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

    def _grants(self):
        options = self.config_entry.options
        states = set(options.get("states", {}).values())
        actions = {
            (action["entity_id"], action["service"])
            for action in options.get("actions", {}).values()
        }
        return states, actions

    async def async_step_init(self, user_input=None):
        states, actions = self._grants()
        targets = states | {entity for entity, _ in actions}
        return self.async_show_menu(
            step_id="init",
            menu_options=(["edit_existing"] if targets else []) + ["add_entity", "exclusive_music", "rotate"],
            description_placeholders={"entity_count": str(len(targets))},
        )

    async def async_step_edit_existing(self, user_input=None):
        states, actions = self._grants()
        choices = sorted(states | {entity for entity, _ in actions})
        if user_input is not None and user_input["entity_id"] in choices:
            self.entity_id = user_input["entity_id"]
            return await self.async_step_edit_permissions()
        return self.async_show_form(
            step_id="edit_existing",
            data_schema=vol.Schema({vol.Required("entity_id"): selector.SelectSelector(
                selector.SelectSelectorConfig(options=[
                    {"value": entity, "label": self._entity_label(entity)} for entity in choices
                ], mode=selector.SelectSelectorMode.DROPDOWN)
            )}),
        )

    def _entity_label(self, entity):
        state = self.hass.states.get(entity)
        return f"{state.name} ({entity})" if state and state.name != entity else entity

    async def async_step_add_entity(self, user_input=None):
        errors = {}
        if user_input is not None:
            entity = user_input["entity_id"]
            if self.hass.states.get(entity) is not None:
                self.entity_id = entity
                return await self.async_step_edit_permissions()
            errors["entity_id"] = "unknown_entity"
        return self.async_show_form(
            step_id="add_entity",
            data_schema=vol.Schema({vol.Required("entity_id"): selector.EntitySelector()}),
            errors=errors,
        )

    async def async_step_edit_permissions(self, user_input=None):
        entity = self.entity_id
        states, actions = self._grants()
        selected = {service for target, service in actions if target == entity}
        domain = entity.split(".", 1)[0]
        choices = selected | {
            f"{domain}.{service}"
            for service in self.hass.services.async_services().get(domain, {})
        }
        errors = {}
        if user_input is not None:
            requested = set(user_input.get("actions", []))
            if requested <= choices and (not (requested - selected) or self.hass.states.get(entity) is not None):
                states.discard(entity)
                if user_input["read_state"]:
                    states.add(entity)
                actions = {(target, service) for target, service in actions if target != entity}
                actions.update((entity, service) for service in requested)
                return self.async_create_entry(title="", data={
                    **self.config_entry.options,
                    "states": {target: target for target in sorted(states)},
                    "actions": {
                        f"{target} / {service}": {"entity_id": target, "service": service}
                        for target, service in sorted(actions)
                    },
                })
            errors["base"] = "invalid_actions"
        fields = {vol.Required("read_state", default=entity in states): bool}
        if choices:
            fields[vol.Optional("actions", default=sorted(selected))] = selector.SelectSelector(
                selector.SelectSelectorConfig(options=sorted(choices), multiple=True)
            )
        return self.async_show_form(
            step_id="edit_permissions",
            data_schema=vol.Schema(fields),
            description_placeholders={"entity": entity},
            errors=errors,
        )

    async def async_step_exclusive_music(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data={
                **self.config_entry.options, "exclusive_music": user_input["exclusive_music"],
            })
        return self.async_show_form(
            step_id="exclusive_music",
            data_schema=vol.Schema({
                vol.Required("exclusive_music", default=self.config_entry.options.get("exclusive_music", False)): bool,
            }),
        )

    async def async_step_rotate(self, user_input=None):
        errors = {}
        if user_input is not None:
            credential = digest(user_input["credential"])
            if credential:
                return self.async_create_entry(title="", data={**self.config_entry.options, "credential_sha256": credential})
            errors["credential"] = "invalid_credential"
        return self.async_show_form(step_id="rotate", data_schema=TOKEN_SCHEMA, errors=errors)
