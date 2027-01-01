"""Dependency-free tests of the stop coordinator, using actual source."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase

# The package __init__ requires Home Assistant; the pure coordinator does not.
spec = importlib.util.spec_from_file_location(
    "exclusive", Path(__file__).parents[1] / "custom_components/home_control/exclusive.py"
)
exclusive = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exclusive)


def state(value, members=()):
    return SimpleNamespace(state=value, attributes={"group_members": list(members)})


class ExclusiveTests(IsolatedAsyncioTestCase):
    def fixture(self, states, fail=None, group_stop=None):
        calls = []
        async def call(domain, service, data, blocking):
            entity = data["entity_id"]
            assert (domain, service, blocking) == ("media_player", "media_stop", True)
            calls.append(entity)
            if entity == fail:
                raise RuntimeError("provider refused stop")
            states[entity] = state("idle")
            if entity == group_stop:
                states["media_player.bedroom"] = state("idle")
        return SimpleNamespace(states=states, services=SimpleNamespace(async_call=call)), calls

    async def test_new_garage_and_paused_office_are_stopped_but_offline_and_unrelated_are_not(self):
        states = {
            "media_player.whole_house": state("idle"),
            "media_player.office": state("paused"),
            "media_player.garage": state("playing"),
            "media_player.thwena": state("unavailable"),
            "media_player.living_room": state("idle"),
            "media_player.other": state("playing"),
        }
        hass, calls = self.fixture(states)
        await exclusive.stop_conflicts(hass, set(states) - {"media_player.other"}, "media_player.whole_house")
        self.assertEqual(calls, ["media_player.garage", "media_player.living_room", "media_player.office", "media_player.whole_house"])
        self.assertEqual(states["media_player.other"].state, "playing")

    async def test_group_stops_before_all_members_including_idle(self):
        states = {
            "media_player.whole_house": state("playing", ["media_player.bedroom"]),
            "media_player.bedroom": state("playing"),
            "media_player.office": state("idle"),
        }
        hass, calls = self.fixture(states, group_stop="media_player.whole_house")
        await exclusive.stop_conflicts(hass, set(states), "media_player.office")
        self.assertEqual(calls, ["media_player.whole_house", "media_player.bedroom", "media_player.office"])

    async def test_active_selected_group_and_members_are_stopped(self):
        states = {
            "media_player.whole_house": state("playing", ["media_player.bedroom"]),
            "media_player.bedroom": state("playing"),
            "media_player.garage": state("playing"),
        }
        hass, calls = self.fixture(states)
        await exclusive.stop_conflicts(hass, set(states), "media_player.whole_house")
        self.assertEqual(calls, ["media_player.whole_house", "media_player.bedroom", "media_player.garage"])

    async def test_idle_group_does_not_protect_independent_playback_on_member(self):
        states = {
            "media_player.whole_house": state("idle", ["media_player.office"]),
            "media_player.office": state("playing"),
        }
        hass, calls = self.fixture(states)
        await exclusive.stop_conflicts(hass, set(states), "media_player.whole_house")
        self.assertEqual(calls, ["media_player.whole_house", "media_player.office"])

    async def test_failure_is_not_treated_as_stop(self):
        states = {"media_player.office": state("playing"), "media_player.whole_house": state("idle")}
        hass, calls = self.fixture(states, fail="media_player.office")
        with self.assertRaises(exclusive.StopFailed):
            await exclusive.stop_conflicts(hass, set(states), "media_player.whole_house", settle=0)
        self.assertEqual(calls, ["media_player.office"])

    async def test_unavailable_destination_leaves_all_other_players_alone(self):
        states = {"media_player.office": state("playing"), "media_player.garage": state("unavailable")}
        hass, calls = self.fixture(states)
        with self.assertRaises(exclusive.StopFailed):
            await exclusive.stop_conflicts(hass, set(states), "media_player.garage")
        self.assertEqual(calls, [])

    async def test_all_idle_players_are_stopped_even_if_state_has_not_updated(self):
        states = {"media_player.office": state("idle"), "media_player.garage": state("idle")}
        hass, calls = self.fixture(states)
        await exclusive.stop_conflicts(hass, set(states), "media_player.garage")
        self.assertEqual(calls, ["media_player.garage", "media_player.office"])

    async def test_follower_does_not_protect_the_old_group_coordinator(self):
        states = {
            "media_player.whole_house": state("playing", ["media_player.whole_house", "media_player.office"]),
            "media_player.office": state("playing", ["media_player.whole_house", "media_player.office"]),
        }
        hass, calls = self.fixture(states)
        await exclusive.stop_conflicts(hass, set(states), "media_player.office")
        self.assertEqual(calls, ["media_player.whole_house", "media_player.office"])
