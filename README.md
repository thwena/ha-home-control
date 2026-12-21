# Home Control Permissions

Home Assistant custom integration for the Home Control VM. Configure readable
entities and callable actions independently. Each action targets one exact entity.
The integration appears in configuration as **Home Control Permissions** and
does not register actions or entities in Home Assistant's picker.

## Install and configure

In HACS Marketplace, add this repository as a custom **Integration** and install
the latest numbered release. GitHub releases are published from the integration
manifest version on `main`.

Copy `custom_components/home_control` into your Home Assistant config directory.
On mgt-ops, generate a random credential and its digest:

```sh
python3 -c 'import hashlib,secrets; t=secrets.token_hex(32); print("Vault credential:",t); print("HA credential digest:",hashlib.sha256(t.encode()).hexdigest())'
```

Store the raw credential in your Home Control Vault as
`home_control_integration_token`. Store its digest in Home Assistant's
`secrets.yaml` as `home_control_credential_sha256`. In `configuration.yaml`:

```yaml
home_control:
  credential_sha256: !secret home_control_credential_sha256
  states:
    Office lights: light.office
    Garage door position: cover.garage
  actions:
    Turn on office lights:
      service: light.turn_on
      entity_id: light.office
    Turn off office lights:
      service: light.turn_off
      entity_id: light.office
    Close garage door:
      service: cover.close_cover
      entity_id: cover.garage
```

Replace the example entity IDs with yours. This sample gives the VM permission
to close the garage and read its position. An open action requires its own
explicit grant. The names in YAML identify the permissions for you. Use the
same descriptive labels in Home Control's room configuration if you want them
shown on the dashboard.

Restart Home Assistant after changing the configuration. Set
`home_control_ha_url` in the Home Control deployment variables to your Home
Assistant HTTPS base URL. Set `home_control_integration_token` in Vault and run
the Home Control playbook. The dedicated credential is accepted only by the
integration's API. It cannot authenticate to the general Home Assistant REST API.

## API

Requests carry `X-Home-Control-Token`. The permitted state route is
`GET /api/home_control/v1/state/{entity_id}`. The action route is
`POST /api/home_control/v1/action/{domain}/{service}/{entity_id}`.
Action parameters are set by Home Assistant; the request body cannot change
the target or add service data. Room access and the dashboard PIN are enforced
by Home Control. For a multi-step operation, expose a specific HA script using
`script.turn_on` and its `script.*` entity.
