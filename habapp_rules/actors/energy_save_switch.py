"""Energy save switch rules."""

import logging
import threading
import time
import typing

from HABApp.openhab.events import ItemCommandEvent, ItemStateChangedEvent, ItemStateUpdatedEvent
from HABApp.openhab.events.event_filters import ItemStateChangedEventFilter

from habapp_rules.actors.config.energy_save_switch import EnergySaveSwitchConfig
from habapp_rules.actors.state_observer import StateObserverSwitch
from habapp_rules.core.state_machine_rule import HierarchicalStateMachineWithTimeout, StateMachineRule
from habapp_rules.system import PresenceState, SleepState

LOGGER = logging.getLogger(__name__)


class EnergySaveSwitch(StateMachineRule):
    """Rules class to manage energy save switches.

    # Items:
    Switch    Switch              "Switch"        {channel="..."}
    Switch    Switch_State        "State"

    # Config:
    config = EnergySaveSwitchConfig(
            items=EnergySaveSwitchItems(
                    switch="Switch",
                    state="Switch_State"
            )
    ))

    # Rule init:
    EnergySaveSwitch(config)

    # Machines with a preselected start (e.g. washing machine):
    If the parameter max_wait_for_run_time is set, the switch stays ON (state Auto_WaitForRun) when the ON conditions end after a
    programming peak was measured, but the machine did not run yet. After the run, the switch is switched off as usual.
    """

    states: typing.ClassVar = [
        {"name": "Manual"},
        {"name": "Hand", "timeout": 0, "on_timeout": ["_auto_hand_timeout"]},
        {
            "name": "Auto",
            "initial": "Init",
            "children": [
                {"name": "Init"},
                {"name": "On"},
                {"name": "Off"},
                {"name": "WaitForRun", "timeout": 0, "on_timeout": ["wait_for_run_timeout"]},
                {"name": "WaitCurrent"},
                {"name": "WaitCurrentExtended", "timeout": 0, "on_timeout": ["extended_wait_timeout"]},
            ],
        },
    ]

    trans: typing.ClassVar = [
        # manual
        {"trigger": "manual_on", "source": ["Auto", "Hand"], "dest": "Manual"},
        {"trigger": "manual_off", "source": "Manual", "dest": "Auto"},
        # hand | switching off while waiting for the run is a deliberate power cut, which must not block the next request
        {"trigger": "hand_detected", "source": "Auto_WaitForRun", "dest": "Auto_Off"},
        {"trigger": "hand_detected", "source": "Auto", "dest": "Hand"},
        {"trigger": "_auto_hand_timeout", "source": "Hand", "dest": "Auto"},
        # sleeping presence conditions
        {"trigger": "on_conditions_met", "source": ["Auto_Off", "Auto_WaitForRun", "Auto_WaitCurrent", "Auto_WaitCurrentExtended"], "dest": "Auto_On"},
        {"trigger": "off_conditions_met", "source": "Auto_On", "dest": "Auto_WaitForRun", "conditions": "_waiting_for_run"},
        {"trigger": "off_conditions_met", "source": "Auto_On", "dest": "Auto_Off", "unless": "_current_above_threshold"},
        {"trigger": "off_conditions_met", "source": "Auto_On", "dest": "Auto_WaitCurrent", "conditions": "_current_above_threshold"},
        # wait for run
        {"trigger": "run_detected", "source": "Auto_WaitForRun", "dest": "Auto_WaitCurrent"},
        {"trigger": "wait_for_run_timeout", "source": "Auto_WaitForRun", "dest": "Auto_WaitCurrent", "conditions": "_current_above_threshold"},
        {"trigger": "wait_for_run_timeout", "source": "Auto_WaitForRun", "dest": "Auto_Off", "unless": "_current_above_threshold"},
        # switch off
        {"trigger": "current_below_threshold", "source": "Auto_WaitCurrent", "dest": "Auto_WaitCurrentExtended"},
        {"trigger": "current_above_threshold", "source": "Auto_WaitCurrentExtended", "dest": "Auto_WaitCurrent"},
        {"trigger": "extended_wait_timeout", "source": "Auto_WaitCurrentExtended", "dest": "Auto_Off"},
        {"trigger": "max_on_countdown", "source": ["Auto_On", "Auto_WaitForRun", "Auto_WaitCurrent", "Hand"], "dest": "Auto_Off"},
    ]

    def __init__(self, config: EnergySaveSwitchConfig) -> None:
        """Init of energy save switch.

        Args:
            config: energy save switch config
        """
        self._config = config
        self._switch_observer = StateObserverSwitch(config.items.switch.name, self._cb_hand, self._cb_hand)

        StateMachineRule.__init__(self, self._config.items.state, self._config.items.switch.name)

        # init state machine
        self._previous_state: str | None = None
        self.state_machine = HierarchicalStateMachineWithTimeout(model=self, states=self.states, transitions=self.trans, ignore_invalid_triggers=True, after_state_change="_update_openhab_state", initial=self._get_initial_state())

        self._max_on_countdown = self.run.countdown(self._config.parameter.max_on_time, self._cb_max_on_countdown) if self._config.parameter.max_on_time is not None else None  # type:ignore[reportCallIssue]
        self._switch_off_after_external_req = False

        # peak / run detection | callbacks are executed in different threads
        self._run_detection_lock = threading.Lock()
        self._peak_detected = False
        self._run_detected = False
        self._run_time = 0.0  # accumulated time above run_threshold of all finished phases
        self._run_phase_start: float | None = None  # start of the current phase above run_threshold
        self._current_outdated = False  # True if the current was not updated since the switch went OFF
        self._run_countdown = self.run.countdown(self._config.parameter.min_run_time, self._cb_run_countdown) if self._config.parameter.max_wait_for_run_time is not None else None

        self._set_timeouts()

        if self.state == "Auto_WaitForRun":
            # restored after a restart | the state must be entered again, because the timeout is not started for the initial state
            self._peak_detected = True
            self.trigger("to_Auto_WaitForRun")
            if self._max_on_countdown is not None:
                # the switch is already ON, so there is no change event which starts the countdown
                self._max_on_countdown.reset()

        # callbacks
        self._config.items.switch.listen_event(self._cb_switch, ItemStateChangedEventFilter())

        if self._config.items.manual is not None:
            self._config.items.manual.listen_event(self._cb_manual, ItemStateChangedEventFilter())
        if self._config.items.presence_state is not None:
            self._config.items.presence_state.listen_event(self._cb_presence_state, ItemStateChangedEventFilter())
        if self._config.items.sleeping_state is not None:
            self._config.items.sleeping_state.listen_event(self._cb_sleeping_state, ItemStateChangedEventFilter())
        if self._config.items.external_request is not None:
            self._config.items.external_request.listen_event(self._cb_external_request, ItemStateChangedEventFilter())
        if self._config.items.current is not None:
            self._config.items.current.listen_event(self._cb_current_changed, ItemStateChangedEventFilter())

        self._post_init()
        self._update_run_detection()

    def _set_timeouts(self) -> None:
        """Set timeouts."""
        self._set_state_timeout("Hand", self._config.parameter.hand_timeout or 0)
        self._set_state_timeout("Auto_WaitForRun", self._config.parameter.max_wait_for_run_time or 0)
        self._set_state_timeout("Auto_WaitCurrentExtended", self._config.parameter.extended_wait_for_current_time)

    def _get_initial_state(self, default_value: str = "") -> str:  # ruff: ignore[unused-method-argument]
        """Get initial state of state machine.

        Args:
          default_value: default / initial state

        Returns:
          initial state, based on the items and the config
        """
        if self._config.items.manual is not None and self._config.items.manual.is_on():
            return "Manual"

        if self._get_on_off_conditions_met():
            return "Auto_On"
        if self._config.parameter.max_wait_for_run_time is not None and self._config.items.state.value == "Auto_WaitForRun" and self._config.items.switch.is_on():
            return "Auto_WaitForRun"
        if self._current_above_threshold():
            return "Auto_WaitCurrent"
        return "Auto_Off"

    def _update_openhab_state(self) -> None:
        """Update OpenHAB state item and other states.

        This should method should be set to "after_state_change" of the state machine.
        """
        if self.state != self._previous_state:
            super()._update_openhab_state()
            self._instance_logger.debug(f"State change: {self._previous_state} -> {self.state}")

            self._set_switch_state()
            self._previous_state = self.state

    def on_enter_Auto_Init(self) -> None:  # ruff: ignore[invalid-function-name]
        """Callback, which is called on enter of init state."""
        if self._get_on_off_conditions_met():
            self.trigger("to_Auto_On")
        elif self._config.items.switch.is_on() and self._waiting_for_run():
            self.trigger("to_Auto_WaitForRun")
        elif self._config.items.switch.is_on() and self._current_above_threshold():
            # the switch is checked, because the current might be outdated if the switch was turned OFF by hand
            self.trigger("to_Auto_WaitCurrent")
        else:
            self.trigger("to_Auto_Off")

    def _set_switch_state(self) -> None:
        """Set switch state."""
        if self.state == "Auto_On":
            self._switch_observer.send_command("ON")
        elif self.state == "Auto_Off":
            self._switch_observer.send_command("OFF")

    def _current_above_threshold(self) -> bool:
        """Current is above threshold.

        Returns:
            True if current is above threshold
        """
        if self._config.items.current is None or self._config.items.current.value is None:
            return False

        return self._config.items.current.value > self._config.parameter.current_threshold

    def _waiting_for_run(self) -> bool:
        """Check if the machine was programmed, but did not run yet.

        Returns:
            True if a current peak, but no real run was detected since the switch was turned on
        """
        return self._peak_detected and not self._run_detected

    def _update_run_detection(self) -> None:
        """Update peak and run detection with the present switch state and current."""
        if self._run_countdown is None:
            return

        with self._run_detection_lock:
            if self._run_detected:
                return

            current = self._config.items.current.value if self._config.items.current is not None and not self._current_outdated else None
            above_threshold = self._config.items.switch.is_on() and current is not None and current > self._config.parameter.run_threshold

            if above_threshold and self._run_phase_start is None:
                self._peak_detected = True
                self._run_phase_start = time.monotonic()
                # the countdown is needed because a constant current does not create change events
                self._run_countdown.set_countdown(self._config.parameter.min_run_time - self._run_time)
                self._run_countdown.reset()

            elif not above_threshold and self._run_phase_start is not None:
                self._run_countdown.stop()
                self._run_time += time.monotonic() - self._run_phase_start
                self._run_phase_start = None
                self._run_detected = self._run_time >= self._config.parameter.min_run_time

            run_detected = self._run_detected

        if run_detected:
            self._handle_run_detected()

    def _handle_run_detected(self) -> None:
        """Leave the waiting state after a real run was detected. Must not be called with acquired lock, because it triggers transitions."""
        if self.trigger("run_detected") and not self._current_above_threshold():
            # there might be no further change event of the current
            self.trigger("current_below_threshold")

    def _reset_run_detection(self) -> None:
        """Reset peak and run detection."""
        if self._run_countdown is None:
            return

        with self._run_detection_lock:
            self._run_countdown.stop()
            self._peak_detected = False
            self._run_detected = False
            self._run_time = 0.0
            self._run_phase_start = None
            self._current_outdated = True

    def _get_on_off_conditions_met(self) -> bool:
        """Check if on/off conditions are met.

        Returns:
            True if switch should be ON, else False
        """
        external_req = self._config.items.external_request is not None and self._config.items.external_request.is_on()
        present = self._config.items.presence_state is not None and self._config.items.presence_state == PresenceState.PRESENCE.value
        awake = self._config.items.sleeping_state is not None and self._config.items.sleeping_state == SleepState.AWAKE.value

        return external_req or (present and awake)

    def _conditions_changed(self) -> None:
        """Sleep, presence or external state changed."""
        if self._get_on_off_conditions_met():
            self.trigger("on_conditions_met")
        else:
            self.trigger("off_conditions_met")

    def _cb_max_on_countdown(self) -> None:
        """Callback which is triggered if max on time is reached."""
        if self._max_on_countdown:
            if self._config.items.external_request is not None and self._config.items.external_request.is_on():
                self._switch_off_after_external_req = True
            else:
                self.trigger("max_on_countdown")

    def _restart_expired_max_on_countdown(self) -> None:
        """Start the max on countdown again if it was reached in Manual, where it is ignored. Otherwise the on time would not be limited after leaving Manual."""
        if self._max_on_countdown is None or self._switch_off_after_external_req or not self._config.items.switch.is_on():
            return

        if self._max_on_countdown.next_run_datetime is None:
            self._max_on_countdown.reset()

    def _cb_run_countdown(self) -> None:
        """Callback which is triggered if the accumulated time above run_threshold reached min_run_time."""
        with self._run_detection_lock:
            if self._run_phase_start is None or self._run_detected:
                return
            self._run_detected = True

        self._handle_run_detected()

    def _cb_switch(self, event: ItemStateChangedEvent) -> None:
        """Callback which is triggered if switch changed.

        Args:
          event: event which triggered this callback
        """
        if self._max_on_countdown is not None:
            if event.value == "ON":
                self._max_on_countdown.reset()
            else:
                self._max_on_countdown.stop()

        if event.value == "OFF":
            self._reset_run_detection()
        else:
            self._update_run_detection()

    def _cb_hand(self, _: ItemStateChangedEvent | ItemCommandEvent | ItemStateUpdatedEvent) -> None:
        """Callback, which is triggered by the state observer if a manual change was detected."""
        self.trigger("hand_detected")

    def _cb_manual(self, event: ItemStateChangedEvent) -> None:
        """Callback, which is triggered if the manual switch has a state change event.

        Args:
          event: trigger event
        """
        if event.value == "ON":
            self.trigger("manual_on")
        else:
            self._restart_expired_max_on_countdown()
            self.trigger("manual_off")

    def _cb_presence_state(self, _: ItemStateChangedEvent) -> None:
        """Callback which is triggered if presence_state changed."""
        self._conditions_changed()

    def _cb_sleeping_state(self, _: ItemStateChangedEvent) -> None:
        """Callback which is triggered if sleeping state changed."""
        self._conditions_changed()

    def _cb_external_request(self, event: ItemStateChangedEvent) -> None:
        """Callback which is triggered if external request changed."""
        if event.value == "OFF" and self._switch_off_after_external_req:
            self.trigger("to_Auto_Off")
        else:
            self._conditions_changed()
        self._switch_off_after_external_req = False

    def _cb_current_changed(self, _: ItemStateChangedEvent) -> None:
        """Callback which is triggered if the current value changed."""
        self._current_outdated = False
        self._update_run_detection()

        if self.state == "Auto_WaitCurrent" and not self._current_above_threshold():
            self.trigger("current_below_threshold")

        if self.state == "Auto_WaitCurrentExtended" and self._current_above_threshold():
            self.trigger("current_above_threshold")
