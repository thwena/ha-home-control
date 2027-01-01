"""Music Assistant-wide playback coordination; no HA imports needed for unit tests."""

import asyncio

SESSION_STATES = {"playing", "buffering", "paused"}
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


async def stop_conflicts(hass, players, target, *, settle=6, previous=None):
    """Stop other known MA sessions, including paused queues.

    Use the server's registry-derived player set, not caller-supplied entity IDs.
    A currently active selected group owns its reported member sessions; never
    send a member command that would stop that selected group.
    """
    selected = hass.states.get(target)
    if selected is None or selected.state in {"unknown", "unavailable"}:
        raise StopFailed("Selected player is unavailable: " + target)
    protected = {target}
    if selected.state in {"playing", "buffering"}:
        protected |= group_members(selected, target) & players

    # Groups first: stopping the group should stop its members as well. Re-read
    # each member immediately before acting rather than relying on the snapshot.
    ordered = sorted(players - protected, key=lambda item: (-len(group_members(hass.states.get(item), item)), item))
    for entity_id in ordered:
        state = hass.states.get(entity_id)
        if state is None or state.state in {"unknown", "unavailable"}:
            continue
        if state.state not in SESSION_STATES and entity_id != previous:
            continue
        # A just-accepted earlier play may not have reached HA state yet.
        # Explicitly stop that recent destination before starting a new one.
        failure = None
        try:
            await hass.services.async_call("media_player", "media_stop", {"entity_id": entity_id}, blocking=True)
        except Exception as error:
            failure = error
        deadline = asyncio.get_running_loop().time() + settle
        while True:
            current = hass.states.get(entity_id)
            if current is not None and current.state in STOPPED_STATES:
                break
            if asyncio.get_running_loop().time() >= deadline:
                raise StopFailed("Could not confirm Stop on " + entity_id) from failure
            await asyncio.sleep(0.2)
