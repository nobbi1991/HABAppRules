import logging
import typing

import HABApp.core.events
from HABApp.openhab.definitions.things import ThingStatusEnum
from HABApp.openhab.events import ItemCommandEvent, ItemStateChangedEvent, ItemStateUpdatedEvent, ThingStatusInfoChangedEvent
from HABApp.openhab.events.event_filters import ItemStateChangedEventFilter

from habapp_rules.actors.state_observer import StateObserverDimmer, StateObserverNumber
from habapp_rules.core.helper import send_if_different
from habapp_rules.core.state_machine_rule import HierarchicalStateMachineWithTimeout, StateMachineRule
from habapp_rules.media.config.sonos import ContentPlayUri, ContentTuneIn, SonosConfig
from habapp_rules.system import PresenceState

LOGGER = logging.getLogger(__name__)

_KNOWN_CONTENT_TYPES = ContentTuneIn | ContentPlayUri


class Sonos(StateMachineRule):
    """Rule for controlling and observing Sonos players."""

    states: typing.ClassVar = [
        {"name": "PowerOff"},
        {"name": "Booting", "timeout": 300, "on_timeout": "timeout_booting"},
        {"name": "Standby"},
        {"name": "Starting", "timeout": 20, "on_timeout": "timeout_starting"},
        {
            "name": "Playing",
            "initial": "Init",
            "children": [
                {"name": "Init"},
                {"name": "UnknownContent"},
                {"name": "TuneIn"},
                {"name": "PlayUri"},
                {"name": "LineIn"},
            ],
        },
    ]

    trans: typing.ClassVar = [
        # power switch
        {"trigger": "power_on", "source": "PowerOff", "dest": "Booting"},
        {"trigger": "power_off", "source": ["Booting", "Standby", "Playing"], "dest": "PowerOff"},
        {"trigger": "timeout_booting", "source": "Booting", "dest": "PowerOff"},
        # sonos thing
        {"trigger": "thing_online", "source": ["PowerOff", "Booting"], "dest": "Standby"},
        # player
        {"trigger": "player_start", "source": ["Standby", "Starting"], "dest": "Playing"},
        {"trigger": "player_end", "source": ["Playing"], "dest": "Standby"},
        # starting
        {"trigger": "timeout_starting", "source": "Starting", "dest": "Standby"},
    ]

    def __init__(self, config: SonosConfig) -> None:
        """Initialize sonos rule.

        Args:
            config: config
        """
        self._config = config

        StateMachineRule.__init__(self, self._config.items.state, self._config.items.sonos_player.name)

        # favorite id
        self._started_through_favorite_id = False
        self._favorite_id_observer = StateObserverNumber(self._config.items.favorite_id.name, cb_manual=self._cb_favorite_id) if self._config.items.favorite_id is not None else None

        # volume
        self._volume_observer = (
            StateObserverDimmer(self._config.items.sonos_volume.name, cb_on=self._cb_volume_changed, cb_off=self._cb_volume_changed, cb_change=self._cb_volume_changed, value_tolerance=0.5) if self._config.items.sonos_volume is not None else None
        )
        self._countdown_volume_lock = self.run.countdown(self._config.parameter.lock_time_volume, self._cb_countdown_volume_lock) if self._config.parameter.lock_time_volume is not None else None
        self._volume_locked = False

        # init state machine
        self._previous_state: str | None = None
        self.state_machine = HierarchicalStateMachineWithTimeout(model=self, states=self.states, transitions=self.trans, ignore_invalid_triggers=True, after_state_change="_update_openhab_state", initial=self._get_initial_state())
        self._set_timeouts()

        # callbacks
        self._config.items.sonos_thing.listen_event(self._cb_thing, HABApp.core.events.EventFilter(ThingStatusInfoChangedEvent))
        self._config.items.sonos_player.listen_event(self._cb_player, ItemStateChangedEventFilter())

        if self._config.items.power_switch is not None:
            self._config.items.power_switch.listen_event(self._cb_power_switch, ItemStateChangedEventFilter())
        if self._config.items.current_track_uri is not None:
            self._config.items.current_track_uri.listen_event(self._cb_current_track_uri, ItemStateChangedEventFilter())
        if self._config.items.presence_state is not None:
            self._config.items.presence_state.listen_event(self._cb_presence_state, ItemStateChangedEventFilter())

        # log init finished
        self._post_init()

    def _set_timeouts(self) -> None:
        """Set timeouts of state machine."""
        self._set_state_timeout("Booting", self._config.parameter.booting_timeout)
        self._set_state_timeout("Starting", self._config.parameter.starting_timeout)

    def _get_initial_state(self, default_value: str = "") -> str:  # ruff: ignore[unused-method-argument]
        """Get initial state of state machine.

        Args:
            default_value: default / initial state

        Returns:
            if OpenHAB item has a state it will return it, otherwise return the given default value
        """
        if self._config.items.sonos_thing.status != ThingStatusEnum.ONLINE:
            if self._config.items.power_switch is None or not self._config.items.power_switch.is_on():
                # power_switch item is not set, or is set, but off
                return "PowerOff"
            # power_switch item is set, and is on
            return "Booting"
        if self._config.items.sonos_player.value == "PLAY":
            return "Playing_Init"
        return "Standby"

    def on_enter_Booting(self) -> None:  # ruff: ignore[invalid-function-name]
        """Callback which is triggered if "Booting" state is entered."""
        if self._config.items.sonos_thing.status == ThingStatusEnum.ONLINE:
            self._set_state("Standby")

    def on_enter_Starting(self) -> None:  # ruff: ignore[invalid-function-name]
        """Callback which is triggered if "Starting" state is entered."""
        if self._config.items.sonos_player.value == "PLAY":
            self.trigger("player_start")

    def on_enter_Playing_Init(self) -> None:  # ruff: ignore[invalid-function-name]
        """Go to child state if playing_init state is entered."""
        track_uri = self._config.items.current_track_uri.value

        if not track_uri or not isinstance(track_uri, str):
            self._instance_logger.warning(f"Track URI is not a string or is empty: {track_uri}")
            self._set_state("Playing_UnknownContent")

        elif track_uri.startswith("x-file-cifs:"):
            self._set_state("Playing_PlayUri")

        elif any(sub_url in track_uri.lower() for sub_url in ("tunein", "streamtheworld.com")):
            self._set_state("Playing_TuneIn")

        elif track_uri.startswith("x-sonos-htastream:"):
            self._set_state("Playing_LineIn")

        else:
            self._set_state("Playing_UnknownContent")

    def _update_openhab_state(self) -> None:
        """Update OpenHAB state item and other states.

        This should method should be set to "after_state_change" of the state machine.
        """
        if self.state != self._previous_state:
            super()._update_openhab_state()
            self._instance_logger.debug(f"State change: {self._previous_state} -> {self.state}")

            self._set_outputs()
            self._previous_state = self.state

    def _set_outputs(self) -> None:
        """Set output states."""
        known_content = self._check_if_known_content()

        self._set_start_volume(known_content)
        self._set_outputs_display_text(known_content)
        self._set_outputs_favorite_id(known_content)

    def _set_outputs_display_text(self, known_content: _KNOWN_CONTENT_TYPES | None = None) -> None:
        """Set display text."""
        if self._config.items.display_string is None:
            return

        display_str = "Unknown"

        if self.state == "PowerOff":
            display_str = "Off"
        elif self.state == "Booting":
            display_str = "Booting"
        elif self.state == "Standby":
            display_str = "Standby"
        elif self.state == "Starting":
            display_str = f"[{known_content.display_text}]" if known_content else "Starting"
        elif self.state == "Playing_LineIn":
            display_str = "TV"
        elif self.state.startswith("Playing_"):
            display_str = known_content.display_text if known_content is not None else "Playing"

        send_if_different(self._config.items.display_string, display_str)

    def _set_outputs_favorite_id(self, known_content: _KNOWN_CONTENT_TYPES | None = None) -> None:
        """Set favorite id."""
        if self._favorite_id_observer is None:
            return

        if self.state.startswith("Playing_"):
            fav_id = getattr(known_content, "favorite_id", None) or self._config.parameter.favorite_id_unknown_content
            self._favorite_id_observer.send_command(fav_id)

        elif self.state == "PowerOff" or (self.state == "Standby" and (self._previous_state is None or self._previous_state.startswith("Playing_"))):
            self._favorite_id_observer.send_command(0)

        elif self.state == "Standby" and self._previous_state == "Booting" and self._started_through_favorite_id:
            # this is used to set the favorite content after booting. E.g. if booted through favorite id (user pressed favorite button and Sonos was in PowerOff state)
            if (fav_content := self._get_favorite_content_by_id()) is None:
                self._instance_logger.warning(f"Favorite ID {self._config.items.favorite_id_as_int} is not known. Can not set favorite content after booting.")
            else:
                self._set_favorite_content(fav_content)

    def _check_if_known_content(self) -> _KNOWN_CONTENT_TYPES | None:
        """Check if the current content is a known content.

        Returns:
            known content object if known, otherwise None
        """
        if self._config.items.favorite_id_as_int is not None and (fav_content := self._config.parameter.get_known_content_by_favorite_id(self._config.items.favorite_id_as_int)):
            return fav_content

        if self.state == "Playing_PlayUri" and (uri_content := self._config.parameter.check_if_known_play_uri(self._config.items.current_track_uri.value)):
            return uri_content

        if self._config.items.tune_in_station_id is None or self._config.items.tune_in_station_id.value is None:
            return None

        if self.state == "Playing_TuneIn" and (tune_in_content := self._config.parameter.check_if_known_tune_in(int(self._config.items.tune_in_station_id.value))):
            return tune_in_content

        return None

    def _set_start_volume(self, known_content: _KNOWN_CONTENT_TYPES | None) -> None:
        """Set start volume."""
        if self._volume_observer is None or self._volume_locked or (not self.state.startswith("Playing_") and self.state != "Starting"):
            return

        start_volume = known_content.start_volume if known_content else None

        if start_volume is None:
            if self.state == "Playing_TuneIn":
                start_volume = self._config.parameter.start_volume_tune_in
            elif self.state == "Playing_LineIn":
                start_volume = self._config.parameter.start_volume_line_in
            elif self.state == "Playing_UnknownContent":
                start_volume = self._config.parameter.start_volume_unknown

        if start_volume is not None:
            self._volume_observer.send_command(start_volume)

    def _get_favorite_content_by_id(self, fav_id: int | None = None) -> ContentTuneIn | ContentPlayUri | None:
        """Get favorite content instance by favorite ID.

        Args:
            fav_id: favorite ID. If not given, the value will be taken from the OH item

        Returns:
            instance of ContentTuneIn or ContentPlayUri (or None if not found)
        """
        if self._config.items.favorite_id is None:
            return None

        fav_id = fav_id if fav_id is not None else self._config.items.favorite_id_as_int
        return next((content for content in self._config.parameter.known_content if content.favorite_id == fav_id), None)

    def _set_favorite_content(self, fav_content: _KNOWN_CONTENT_TYPES) -> None:
        """Set favorite content.

        Args:
            fav_content: instance of ContentTuneIn or ContentPlayUri which should be set
        """
        self.trigger("to_Starting")
        if self.state == "Starting":  # to ensure correct display text, also if firstly fav X was started and during "Starting" state the favorite id was changed to Y
            self._set_outputs_display_text(self._check_if_known_content())

        if isinstance(fav_content, ContentTuneIn) and self._config.items.tune_in_station_id is not None:
            self._config.items.tune_in_station_id.oh_send_command(str(fav_content.tune_in_id))
        elif isinstance(fav_content, ContentPlayUri) and self._config.items.play_uri is not None:
            self._config.items.play_uri.oh_send_command(str(fav_content.uri))

    def _cb_power_switch(self, event: ItemStateChangedEvent) -> None:
        """Callback if the power switch was changed.

        Args:
            event: event which triggered this event
        """
        if event.value == "ON":
            self.trigger("power_on")
        else:
            self.trigger("power_off")

    def _cb_thing(self, event: ThingStatusInfoChangedEvent) -> None:
        """Callback if the sonos thing state changed.

        Args:
            event: event which triggered this event
        """
        if event.status == ThingStatusEnum.ONLINE:
            self.trigger("thing_online")

    def _cb_player(self, event: ItemStateChangedEvent) -> None:
        """Callback if the player / controller changed the state.

        Args:
            event: event which triggered this event
        """
        if event.value == "PLAY":
            self.trigger("player_start")
        else:
            self.trigger("player_end")

    def _cb_volume_changed(self, _: ItemStateChangedEvent | ItemCommandEvent | ItemStateUpdatedEvent) -> None:
        """Callback if the volume changed."""
        if self._countdown_volume_lock is not None:
            self._volume_locked = True
            self._countdown_volume_lock.reset()

    def _cb_countdown_volume_lock(self) -> None:
        self._volume_locked = False

    def _cb_favorite_id(self, event: ItemStateChangedEvent | ItemCommandEvent | ItemStateUpdatedEvent) -> None:
        """Callback if the favorite id changed.

        Args:
            event: event which triggered this event
        """
        if event.value == -1:  # unknown content
            return

        if event.value == 0:  # fav id 0 -> stop
            if self.state.startswith("Playing_"):
                self._config.items.sonos_player.oh_send_command("PAUSE")
            return

        fav_content = self._get_favorite_content_by_id(event.value)

        if fav_content is None:
            self._instance_logger.warning(f"Favorite ID {event.value} is not known.")
            return

        if self.state.startswith("Playing_") or self.state in {"Standby", "Starting"}:
            self._instance_logger.debug("fav ID changed. Setting content.")
            self._config.items.sonos_player.set_value("PAUSE")  # set state before sending command to avoid wrong transitions from "Starting" state to Playing_
            self._config.items.favorite_id.set_value(event.value)  # ty: ignore[missing-union-attribute] # _cb_favorite_id is only called if favorite_id-item is configured
            self._config.items.sonos_player.oh_send_command("PAUSE")
            self._set_favorite_content(fav_content)

        if self.state == "PowerOff":
            if self._config.items.power_switch is not None:
                self._started_through_favorite_id = True
                self._config.items.power_switch.oh_send_command("ON")
            else:
                self._instance_logger.warning(f"Favorite ID changed at PowerOff-state to {event.value}. No Power switch item is configured  -> can not start SONOS.")

    def _cb_current_track_uri(self, event: ItemStateChangedEvent) -> None:
        """Callback if the track URI changed.

        Args:
            event: event which triggered this event
        """
        if event.value and (self.state in {"Playing_TuneIn", "Playing_PlayUri"} or (self.state == "Standby" and "tunein" not in event.value.lower())):
            self._instance_logger.debug(f"Track URI changed in '{self.state}' state. Set state to 'Starting'.")
            self.trigger("to_Starting")

    def _cb_presence_state(self, event: ItemStateChangedEvent) -> None:
        """Callback if the presence state changed.

        Args:
            event: event which triggered this event
        """
        if event.value != PresenceState.PRESENCE.value and self._config.items.favorite_id is not None:
            send_if_different(self._config.items.favorite_id, 0)
