# Home Control Permissions

Home Assistant custom integration for the Home Control VM. Configure readable
entities and callable actions independently. Each action targets one exact entity.
The integration appears in configuration as **Home Control Permissions** and
does not register actions or entities in Home Assistant's picker.

## Install and configure

In HACS Marketplace, add this repository as a custom **Integration** and install
the latest numbered release. GitHub releases are published from the integration
manifest version on `main`.

After installing and restarting Home Assistant, open **Settings → Devices & services → Add integration** and select **Home Control Permissions**.

On mgt-ops, generate the dedicated credential with `python3 -c 'import secrets; print(secrets.token_hex(32))'`. Enter that value during HA setup and store the same value in the Home Control Ansible Vault as `home_control_integration_token`.

Open **Configure → Allowed entities**, then search for an entity to see its current state and action grants. Choose an entity to allow state reads and select its allowed actions in one form. To revoke that entity's access, turn off state reads and clear its actions. Permissions start empty and changes take effect when saved.

### Existing YAML configuration

YAML remains supported. To move to the UI, remove the existing `home_control:` block, restart HA, and recreate the permissions through **Configure**. For YAML deployments, keep the credential digest in `secrets.yaml` and use the following structure in `configuration.yaml`:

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

## Light color

`POST /api/home_control/v1/light-color/{entity_id}` accepts `{"rgb_color":[255,64,0]}` for a single light with a `light.turn_on` grant. The request cannot set another target or pass other service parameters.

## Diagnostics

Service failures return HTTP 502 with the fixed code `service_execution_failed`.
The Home Assistant system log includes the failed service and entity (or library
request), with the exception available only to server administrators. State reads
include supported media controls and group member IDs only when those entities
are already readable through the allowlist. No additional permissions are granted.
