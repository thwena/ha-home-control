"""Music Assistant-wide playback coordination; no HA imports needed for unit tests."""

import asyncio
import logging

_LOGGER = logging.getLogger(__name__)

STOPPED_STATES = {"idle", "off", "standby", "on"}


class StopFailed(Exception):
    """A competing player could not be stopped."""


def group_members(state, entity_id):
    if state is None:
        return set()
    members = state.attributes.get("group_members")
    if not isinstance(members, (list, tuple)):
        return set()
    # HA member lists that include the coordinator put it first. Virtual
    # group players may instead report only their children.
    if entity_id in members and members[0] != entity_id:
        return set()
    return {member for member in members if isinstance(member, str)}


async def stop_conflicts(hass, players, target, *, settle=6):
    """Stop every reachable MA player before the selected destination starts.

    HA state and group membership are useful for stop ordering and confirmation,
    not for deciding whether an otherwise reachable player holds a provider
    stream. Even the selected player may have a stale Spotify session.
    """
    selected = hass.states.get(target)
    if selected is None or selected.state in {"unknown", "unavailable"}:
        raise StopFailed("Selected player is unavailable: " + target)

    # Stop groups first, then each reachable individual player, regardless of
    # the reported playback state. Never infer that idle means Spotify released.
    ordered = sorted(players, key=lambda item: (-len(group_members(hass.states.get(item), item)), item))
    _LOGGER.debug("Exclusive playback for %s: discovered %s", target, ordered)
    for entity_id in ordered:
        state = hass.states.get(entity_id)
        if state is None or state.state in {"unknown", "unavailable"}:
            continue
        _LOGGER.debug("Exclusive playback: Stop %s (reported state: %s)", entity_id, state.state)
        failure = None
        try:
            await hass.services.async_call("media_player", "media_stop", {"entity_id": entity_id}, blocking=True)
        except Exception as error:
            failure = error
            _LOGGER.warning("Exclusive playback Stop failed on %s", entity_id, exc_info=True)
        deadline = asyncio.get_running_loop().time() + settle
        while True:
            current = hass.states.get(entity_id)
            if current is not None and current.state in STOPPED_STATES:
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise StopFailed("Could not confirm Stop on " + entity_id) from failure
            await asyncio.sleep(0.2)
