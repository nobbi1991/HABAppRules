"""Test energy save switch rules."""

import collections
import sys
import unittest.mock

from HABApp.openhab.items import NumberItem, StringItem, SwitchItem

from habapp_rules.actors.config.energy_save_switch import EnergySaveSwitchConfig, EnergySaveSwitchItems, EnergySaveSwitchParameter
from habapp_rules.actors.energy_save_switch import EnergySaveSwitch
from habapp_rules.core.exceptions import HabAppRulesConfigurationError
from habapp_rules.system import PresenceState, SleepState
from tests.helper.graph_machines import create_state_graphs
from tests.helper.oh_item import add_mock_item, assert_item_value, item_state_change_event, send_command, set_item_state
from tests.helper.test_case_base import TestCaseBaseStateMachine
from tests.helper.timer import call_timeout


class TestEnergySaveSwitch(TestCaseBaseStateMachine):
    """Tests cases for testing energy save switch."""

    def setUp(self) -> None:
        """Setup test case."""
        super().setUp()

        add_mock_item(SwitchItem, "Unittest_Min_Switch")
        add_mock_item(StringItem, "Unittest_Min_State")

        add_mock_item(SwitchItem, "Unittest_Max_Switch")
        add_mock_item(StringItem, "Unittest_Max_State")
        add_mock_item(SwitchItem, "Unittest_Max_Manual")
        add_mock_item(SwitchItem, "Unittest_External_Request")

        add_mock_item(SwitchItem, "Unittest_Current_Switch")
        add_mock_item(StringItem, "Unittest_Current_State")
        add_mock_item(SwitchItem, "Unittest_Current_Manual")
        add_mock_item(NumberItem, "Unittest_Current")

        add_mock_item(SwitchItem, "Unittest_Run_Switch")
        add_mock_item(StringItem, "Unittest_Run_State")
        add_mock_item(SwitchItem, "Unittest_Run_Manual")
        add_mock_item(SwitchItem, "Unittest_Run_Request")
        add_mock_item(NumberItem, "Unittest_Run_Current")

        add_mock_item(StringItem, "Unittest_Presence_state")
        add_mock_item(StringItem, "Unittest_Sleep_state")

        self._config_min = EnergySaveSwitchConfig(items=EnergySaveSwitchItems(switch="Unittest_Min_Switch", state="Unittest_Min_State"))

        self._config_max_without_current = EnergySaveSwitchConfig(
            items=EnergySaveSwitchItems(
                switch="Unittest_Max_Switch", state="Unittest_Max_State", manual="Unittest_Max_Manual", external_request="Unittest_External_Request", presence_state="Unittest_Presence_state", sleeping_state="Unittest_Sleep_state"
            ),
            parameter=EnergySaveSwitchParameter(max_on_time=3600, hand_timeout=1800),
        )

        self._config_current = EnergySaveSwitchConfig(
            items=EnergySaveSwitchItems(switch="Unittest_Current_Switch", state="Unittest_Current_State", manual="Unittest_Current_Manual", current="Unittest_Current", presence_state="Unittest_Presence_state", sleeping_state="Unittest_Sleep_state"),
            parameter=EnergySaveSwitchParameter(current_threshold=0.1, extended_wait_for_current_time=142),
        )

        self._rule_min = EnergySaveSwitch(self._config_min)
        self._rule_max_without_current = EnergySaveSwitch(self._config_max_without_current)
        self._rule_with_current = EnergySaveSwitch(self._config_current)

    @unittest.skipIf(sys.platform != "win32", "Should only run on windows when graphviz is installed")
    def test_create_graph(self) -> None:  # pragma: no cover
        """Create state machine graph for documentation."""
        create_state_graphs(self._rule_min, "EnergySaveSwitch")

    def test_set_timeout(self) -> None:
        """Test set timeout."""
        self.assertEqual(self._rule_min.state_machine.states["Hand"].timeout, 0)
        self.assertEqual(self._rule_max_without_current.state_machine.states["Hand"].timeout, 1800)
        self.assertEqual(self._rule_with_current.state_machine.states["Hand"].timeout, 0)

        self.assertEqual(self._rule_min.state_machine.states["Auto"].states["WaitCurrentExtended"].timeout, 60)
        self.assertEqual(self._rule_max_without_current.state_machine.states["Auto"].states["WaitCurrentExtended"].timeout, 60)
        self.assertEqual(self._rule_with_current.state_machine.states["Auto"].states["WaitCurrentExtended"].timeout, 142)

    def test_get_initial_state(self) -> None:
        """Test get initial state."""
        TestCase = collections.namedtuple("TestCase", "current_above_threshold, manual, on_conditions_met, expected_state")

        test_cases = [
            # current below threshold
            TestCase(current_above_threshold=False, manual=None, on_conditions_met=False, expected_state="Auto_Off"),
            TestCase(current_above_threshold=False, manual=None, on_conditions_met=True, expected_state="Auto_On"),
            TestCase(current_above_threshold=False, manual=False, on_conditions_met=False, expected_state="Auto_Off"),
            TestCase(current_above_threshold=False, manual=False, on_conditions_met=True, expected_state="Auto_On"),
            TestCase(current_above_threshold=False, manual=True, on_conditions_met=False, expected_state="Manual"),
            TestCase(current_above_threshold=False, manual=True, on_conditions_met=True, expected_state="Manual"),
            # current above threshold
            TestCase(current_above_threshold=True, manual=None, on_conditions_met=False, expected_state="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, manual=None, on_conditions_met=True, expected_state="Auto_On"),
            TestCase(current_above_threshold=True, manual=False, on_conditions_met=False, expected_state="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, manual=False, on_conditions_met=True, expected_state="Auto_On"),
            TestCase(current_above_threshold=True, manual=True, on_conditions_met=False, expected_state="Manual"),
            TestCase(current_above_threshold=True, manual=True, on_conditions_met=True, expected_state="Manual"),
        ]

        with unittest.mock.patch.object(self._rule_max_without_current, "_get_on_off_conditions_met") as on_conditions_mock, unittest.mock.patch.object(self._rule_max_without_current, "_current_above_threshold") as current_above_threshold_mock:
            for test_case in test_cases:
                with self.subTest(test_case=test_case):
                    on_conditions_mock.return_value = test_case.on_conditions_met
                    current_above_threshold_mock.return_value = test_case.current_above_threshold

                    if test_case.manual is None:
                        self._rule_max_without_current._config.items.manual = None
                    else:
                        self._rule_max_without_current._config.items.manual = unittest.mock.MagicMock()
                        self._rule_max_without_current._config.items.manual.is_on.return_value = test_case.manual

                    self.assertEqual(test_case.expected_state, self._rule_max_without_current._get_initial_state())

    def test_current_above_threshold(self) -> None:
        """Test current above threshold."""
        TestCase = collections.namedtuple("TestCase", "current, threshold, expected_result")

        test_cases = [
            TestCase(current=None, threshold=0.1, expected_result=False),
            TestCase(current=None, threshold=0.1, expected_result=False),
            TestCase(current=None, threshold=0.1, expected_result=False),
            TestCase(current=0.0, threshold=0.1, expected_result=False),
            TestCase(current=0.1, threshold=0.1, expected_result=False),
            TestCase(current=0.2, threshold=0.1, expected_result=True),
        ]

        for test_case in test_cases:
            with self.subTest(test_case=test_case):
                if test_case.current is None:
                    self._rule_with_current._config.items.current = None
                else:
                    self._rule_with_current._config.items.current = unittest.mock.MagicMock(value=test_case.current)

                self._rule_with_current._config.parameter.current_threshold = test_case.threshold
                self.assertEqual(test_case.expected_result, self._rule_with_current._current_above_threshold())

    def test_auto_off_transitions(self) -> None:
        """Test auto off transitions."""
        TestCase = collections.namedtuple("TestCase", "external_req, sleeping_state, presence_state, expected_state")
        test_cases = [
            TestCase(external_req="OFF", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.ABSENCE, expected_state="Auto_Off"),
            TestCase(external_req="OFF", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.PRESENCE, expected_state="Auto_Off"),
            TestCase(external_req="OFF", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.ABSENCE, expected_state="Auto_Off"),
            TestCase(external_req="OFF", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.PRESENCE, expected_state="Auto_On"),
            TestCase(external_req="ON", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.ABSENCE, expected_state="Auto_On"),
            TestCase(external_req="ON", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.PRESENCE, expected_state="Auto_On"),
            TestCase(external_req="ON", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.ABSENCE, expected_state="Auto_On"),
            TestCase(external_req="ON", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.PRESENCE, expected_state="Auto_On"),
        ]

        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Min_State", "Auto_Off")

        for test_case in test_cases:
            with self.subTest(test_case=test_case):
                item_state_change_event("Unittest_External_Request", test_case.external_req)
                item_state_change_event("Unittest_Sleep_state", test_case.sleeping_state.value)
                item_state_change_event("Unittest_Presence_state", test_case.presence_state.value)

                assert_item_value("Unittest_Max_State", test_case.expected_state)
                assert_item_value("Unittest_Max_Switch", "ON" if test_case.expected_state == "Auto_On" else "OFF")

                assert_item_value("Unittest_Min_State", "Auto_Off")

    def test_auto_on_transitions(self) -> None:
        """Test auto on transitions."""
        # max on time
        self._rule_min.to_Auto_On()
        self._rule_max_without_current.to_Auto_On()
        self._rule_with_current.to_Auto_On()

        self.assertIsNone(self._rule_min._max_on_countdown)
        self.assertIsNotNone(self._rule_max_without_current._max_on_countdown)
        self.assertIsNone(self._rule_with_current._max_on_countdown)

        self._rule_min._cb_max_on_countdown()
        self._rule_max_without_current._cb_max_on_countdown()
        self._rule_with_current._cb_max_on_countdown()

        assert_item_value("Unittest_Min_State", "Auto_On")
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Current_State", "Auto_On")

        # off conditions met
        TestCase = collections.namedtuple("TestCase", "current_above_threshold, external_req, sleeping_state, presence_state, expected_state_max, expected_state_current")
        test_cases = [
            TestCase(current_above_threshold=False, external_req="OFF", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_Off", expected_state_current="Auto_Off"),
            TestCase(current_above_threshold=False, external_req="OFF", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_Off", expected_state_current="Auto_Off"),
            TestCase(current_above_threshold=False, external_req="OFF", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_Off", expected_state_current="Auto_Off"),
            TestCase(current_above_threshold=False, external_req="OFF", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_On", expected_state_current="Auto_On"),
            TestCase(current_above_threshold=False, external_req="ON", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_On", expected_state_current="Auto_Off"),
            TestCase(current_above_threshold=False, external_req="ON", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_On", expected_state_current="Auto_Off"),
            TestCase(current_above_threshold=False, external_req="ON", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_On", expected_state_current="Auto_Off"),
            TestCase(current_above_threshold=False, external_req="ON", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_On", expected_state_current="Auto_On"),
            TestCase(current_above_threshold=True, external_req="OFF", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_Off", expected_state_current="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, external_req="OFF", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_Off", expected_state_current="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, external_req="OFF", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_Off", expected_state_current="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, external_req="OFF", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_On", expected_state_current="Auto_On"),
            TestCase(current_above_threshold=True, external_req="ON", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_On", expected_state_current="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, external_req="ON", sleeping_state=SleepState.SLEEPING, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_On", expected_state_current="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, external_req="ON", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.ABSENCE, expected_state_max="Auto_On", expected_state_current="Auto_WaitCurrent"),
            TestCase(current_above_threshold=True, external_req="ON", sleeping_state=SleepState.AWAKE, presence_state=PresenceState.PRESENCE, expected_state_max="Auto_On", expected_state_current="Auto_On"),
        ]

        with unittest.mock.patch.object(self._rule_with_current, "_current_above_threshold", return_value=None) as mock_current_above_threshold:
            for test_case in test_cases:
                with self.subTest(test_case=test_case):
                    mock_current_above_threshold.return_value = test_case.current_above_threshold
                    self._rule_min.to_Auto_On()
                    self._rule_max_without_current.to_Auto_On()
                    self._rule_with_current.to_Auto_On()

                    item_state_change_event("Unittest_External_Request", test_case.external_req)
                    item_state_change_event("Unittest_Sleep_state", test_case.sleeping_state.value)
                    item_state_change_event("Unittest_Presence_state", test_case.presence_state.value)

                    assert_item_value("Unittest_Max_State", test_case.expected_state_max)
                    assert_item_value("Unittest_Max_Switch", "ON" if test_case.expected_state_max == "Auto_On" else "OFF")

                    assert_item_value("Unittest_Current_State", test_case.expected_state_current)
                    assert_item_value("Unittest_Current_Switch", "ON" if test_case.expected_state_current in {"Auto_On", "Auto_WaitCurrent"} else "OFF")

                    assert_item_value("Unittest_Min_State", "Auto_On")

    def test_auto_on_transitions_timeout(self) -> None:
        """Test auto on transitions with max_on_countdown."""
        # external request OFF
        item_state_change_event("Unittest_External_Request", "OFF")
        self._rule_max_without_current.to_Auto_On()
        self._rule_max_without_current._cb_max_on_countdown()
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Max_Switch", "OFF")

        # external request ON
        item_state_change_event("Unittest_External_Request", "ON")
        self._rule_max_without_current.to_Auto_On()
        self._rule_max_without_current._cb_max_on_countdown()
        assert_item_value("Unittest_Max_State", "Auto_On")
        assert_item_value("Unittest_Max_Switch", "ON")
        # external to off
        item_state_change_event("Unittest_External_Request", "OFF")
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Max_Switch", "OFF")

    def test_auto_wait_current_transitions(self) -> None:
        """Test Auto_WaitCurrent transitions."""
        # on conditions met
        self._rule_with_current.to_Auto_WaitCurrent()
        self._rule_with_current.on_conditions_met()
        assert_item_value("Unittest_Current_State", "Auto_On")
        assert_item_value("Unittest_Current_Switch", "ON")

        # current below threshold
        self._rule_with_current.to_Auto_WaitCurrent()
        self._rule_with_current.current_below_threshold()
        assert_item_value("Unittest_Current_State", "Auto_WaitCurrentExtended")
        assert_item_value("Unittest_Current_Switch", "ON")

        # max_on_countdown | external request off
        item_state_change_event("Unittest_External_Request", "OFF")
        self._rule_max_without_current.to_Auto_WaitCurrent()
        self._rule_max_without_current._cb_max_on_countdown()
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Max_Switch", "OFF")

        # max_on_countdown | external request on
        item_state_change_event("Unittest_External_Request", "ON")
        self._rule_max_without_current.to_Auto_WaitCurrent()
        self._rule_max_without_current._cb_max_on_countdown()
        assert_item_value("Unittest_Max_State", "Auto_WaitCurrent")
        assert_item_value("Unittest_Max_Switch", "ON")
        # external to off
        item_state_change_event("Unittest_External_Request", "OFF")
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Max_Switch", "OFF")

    def test_hand_transitions(self) -> None:
        """Test Hand transitions."""
        # max_on_countdown | external request off
        item_state_change_event("Unittest_External_Request", "OFF")
        self._rule_max_without_current.to_Hand()
        self._rule_max_without_current._cb_max_on_countdown()
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Max_Switch", "OFF")

        # max_on_countdown | external request on
        item_state_change_event("Unittest_External_Request", "ON")
        self._rule_max_without_current.to_Hand()
        self._rule_max_without_current._cb_max_on_countdown()
        assert_item_value("Unittest_Max_State", "Hand")
        assert_item_value("Unittest_Max_Switch", "ON")
        # external to off
        item_state_change_event("Unittest_External_Request", "OFF")
        assert_item_value("Unittest_Max_State", "Auto_Off")
        assert_item_value("Unittest_Max_Switch", "OFF")

        # hand timeout
        self._rule_max_without_current.to_Hand()
        call_timeout(self.transitions_timer_mock)
        assert_item_value("Unittest_Current_State", "Auto_Off")
        assert_item_value("Unittest_Current_Switch", "OFF")

        # manual off
        self._rule_max_without_current.to_Hand()
        item_state_change_event("Unittest_Current_Manual", "ON")
        assert_item_value("Unittest_Current_State", "Manual")
        assert_item_value("Unittest_Current_Switch", "OFF")

    def test_to_hand_transitions(self) -> None:
        """Test to Hand transitions."""
        for state in ["Auto_On", "Auto_WaitCurrent", "Auto_Off"]:
            with self.subTest(state=state):
                eval(f"self._rule_with_current.to_{state}()")  # ruff: ignore[suspicious-eval-usage]
                item_state_change_event("Unittest_Current_Switch", "OFF")
                item_state_change_event("Unittest_Current_Switch", "ON")
                assert_item_value("Unittest_Current_State", "Hand")

    def test_manual_transitions(self) -> None:
        """Test Manual transitions."""
        # manual off | on_off_conditions not met
        self._rule_with_current.to_Manual()
        item_state_change_event("Unittest_Current_Manual", "OFF")
        assert_item_value("Unittest_Current_State", "Auto_Off")

        # manual off | on_off_conditions met
        self._rule_with_current.to_Manual()
        item_state_change_event("Unittest_Presence_state", PresenceState.PRESENCE.value)
        item_state_change_event("Unittest_Sleep_state", SleepState.AWAKE.value)
        item_state_change_event("Unittest_Current_Manual", "OFF")
        assert_item_value("Unittest_Current_State", "Auto_On")

    def test_wait_current_extended_transitions(self) -> None:
        """Test WaitCurrentExtended transitions."""
        # on conditions met
        self._rule_with_current.to_Auto_WaitCurrentExtended()
        self._rule_with_current.on_conditions_met()
        assert_item_value("Unittest_Current_State", "Auto_On")

        # current above threshold
        self._rule_with_current.to_Auto_WaitCurrentExtended()
        send_command("Unittest_Current", 2)
        assert_item_value("Unittest_Current_State", "Auto_WaitCurrent")

        # extended timeout
        self._rule_with_current.to_Auto_WaitCurrentExtended()
        call_timeout(self.transitions_timer_mock)
        assert_item_value("Unittest_Current_State", "Auto_Off")

    def test_current_switch_off(self) -> None:
        """Test current switch off."""
        set_item_state("Unittest_Current_Switch", "ON")
        self._rule_with_current.to_Auto_WaitCurrent()
        item_state_change_event("Unittest_Current", 2)
        assert_item_value("Unittest_Current_State", "Auto_WaitCurrent")
        assert_item_value("Unittest_Current_Switch", "ON")

        item_state_change_event("Unittest_Current", 0.09)
        assert_item_value("Unittest_Current_State", "Auto_WaitCurrentExtended")
        assert_item_value("Unittest_Current_Switch", "ON")

    def _create_wait_for_run_rule(self, *, switch: str = "OFF", current: float | None = None, state: str | None = None, request: str = "OFF", manual: str = "OFF", **parameter: float | None) -> EnergySaveSwitch:
        """Create a rule with enabled wait for run function. The time can be set with self._time_mock.monotonic.return_value.

        Args:
            switch: initial state of the switch item
            current: initial value of the current item
            state: initial value of the state item
            request: initial state of the external request item
            manual: initial state of the manual item
            parameter: parameters which should be added / overwritten

        Returns:
            rule instance
        """
        time_patcher = unittest.mock.patch("habapp_rules.actors.energy_save_switch.time")
        self.addCleanup(time_patcher.stop)
        self._time_mock = time_patcher.start()
        self._time_mock.monotonic.return_value = 1000.0

        set_item_state("Unittest_Run_Switch", switch)
        set_item_state("Unittest_Run_State", state)
        set_item_state("Unittest_Run_Request", request)
        set_item_state("Unittest_Run_Manual", manual)
        set_item_state("Unittest_Run_Current", current)

        rule = EnergySaveSwitch(
            EnergySaveSwitchConfig(
                items=EnergySaveSwitchItems(switch="Unittest_Run_Switch", state="Unittest_Run_State", manual="Unittest_Run_Manual", external_request="Unittest_Run_Request", current="Unittest_Run_Current"),
                parameter=EnergySaveSwitchParameter(**({"current_threshold": 0.082, "max_wait_for_run_time": 36000} | parameter)),
            )
        )
        if rule._run_countdown is not None:
            # the scheduler can not be accessed from the simulated timer thread of call_timeout
            rule._run_countdown = unittest.mock.MagicMock()
        return rule

    def _set_current(self, current: float | None, elapsed: float = 0) -> None:
        """Change the current after some time.

        Args:
            current: new current
            elapsed: time in seconds which elapsed since the last change
        """
        self._time_mock.monotonic.return_value += elapsed
        item_state_change_event("Unittest_Run_Current", current)

    def _go_to_wait_for_run(self) -> None:
        """Bring the rule to Auto_WaitForRun by a programming peak of 3 seconds."""
        item_state_change_event("Unittest_Run_Request", "ON")
        self._set_current(0.382)
        self._set_current(0.079, elapsed=3)
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_WaitForRun", "ON")

    def _assert_run_rule(self, state: str, switch: str) -> None:
        """Assert state and switch of the wait for run rule.

        Args:
            state: expected state
            switch: expected switch value
        """
        assert_item_value("Unittest_Run_State", state)
        assert_item_value("Unittest_Run_Switch", switch)

    def test_wait_for_run_config(self) -> None:
        """Test config validation of max_wait_for_run_time."""
        items = {"switch": "Unittest_Min_Switch", "state": "Unittest_Min_State"}
        parameter = EnergySaveSwitchParameter(max_wait_for_run_time=100)

        with self.assertRaises(HabAppRulesConfigurationError):
            EnergySaveSwitchConfig(items=EnergySaveSwitchItems(**items), parameter=parameter)
        EnergySaveSwitchConfig(items=EnergySaveSwitchItems(**items, current="Unittest_Current"), parameter=parameter)

        for name in ("max_wait_for_run_time", "run_threshold", "min_run_time"):
            with self.subTest(name=name), self.assertRaises(HabAppRulesConfigurationError):
                EnergySaveSwitchParameter(**{name: 0})

    def test_wait_for_run_recording(self) -> None:
        """Test recorded programming of a washing machine."""
        TestCase = collections.namedtuple("TestCase", "max_wait_for_run_time, expected_state, expected_switch")

        for test_case in (TestCase(36000, "Auto_WaitForRun", "ON"), TestCase(None, "Auto_Off", "OFF")):
            with self.subTest(test_case=test_case):
                rule = self._create_wait_for_run_rule(max_wait_for_run_time=test_case.max_wait_for_run_time)
                self.assertEqual(test_case.max_wait_for_run_time or 0, rule.state_machine.get_state("Auto_WaitForRun").timeout)

                item_state_change_event("Unittest_Run_Request", "ON")
                self._set_current(0.080, elapsed=3)
                self._set_current(0.085, elapsed=18)
                self._set_current(0.382, elapsed=17)
                self._set_current(0.086, elapsed=3)
                self._set_current(0.079, elapsed=302)
                self._assert_run_rule("Auto_On", "ON")

                self._time_mock.monotonic.return_value += 600
                item_state_change_event("Unittest_Run_Request", "OFF")
                self._assert_run_rule(test_case.expected_state, test_case.expected_switch)
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)

    def test_wait_for_run_without_peak(self) -> None:
        """Test that the switch is switched off if there was no peak."""
        self._create_wait_for_run_rule()
        item_state_change_event("Unittest_Run_Request", "ON")
        self._set_current(0.2)
        self._set_current(None)
        self._set_current(0.08)
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_on_conditions(self) -> None:
        """Test Auto_WaitForRun to Auto_On and back."""
        self._create_wait_for_run_rule()
        self._go_to_wait_for_run()
        item_state_change_event("Unittest_Run_Request", "ON")
        self._assert_run_rule("Auto_On", "ON")
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_WaitForRun", "ON")

    def test_wait_for_run_full_run(self) -> None:
        """Test run in several phases, followed by the normal switch off."""
        rule = self._create_wait_for_run_rule()
        self._go_to_wait_for_run()

        countdown_mock = rule._run_countdown
        countdown_mock.reset_mock()
        self._set_current(8.7, elapsed=5000)
        countdown_mock.set_countdown.assert_called_once_with(177)
        countdown_mock.reset.assert_called_once()
        self._set_current(5, elapsed=50)  # still above the threshold -> the countdown must not be restarted
        countdown_mock.reset.assert_called_once()
        countdown_mock.stop.assert_not_called()
        self._set_current(0.1, elapsed=50)
        countdown_mock.stop.assert_called_once()
        self._assert_run_rule("Auto_WaitForRun", "ON")

        self._set_current(1, elapsed=1000)
        countdown_mock.set_countdown.assert_called_with(77)

        self._time_mock.monotonic.return_value += 77
        rule._cb_run_countdown()
        self._assert_run_rule("Auto_WaitCurrent", "ON")

        self._set_current(0.05, elapsed=2000)
        self._assert_run_rule("Auto_WaitCurrentExtended", "ON")
        call_timeout(self.transitions_timer_mock)
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_detected_by_falling_current(self) -> None:
        """Test run which is detected by the change event at the end of a phase."""
        TestCase = collections.namedtuple("TestCase", "current, expected_state")

        for test_case in (TestCase(0.1, "Auto_WaitCurrent"), TestCase(0.05, "Auto_WaitCurrentExtended")):
            with self.subTest(test_case=test_case):
                rule = self._create_wait_for_run_rule()
                self._go_to_wait_for_run()
                self._set_current(1)
                self._set_current(test_case.current, elapsed=177)
                self._assert_run_rule(test_case.expected_state, "ON")
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)

    def test_wait_for_run_detected_below_current_threshold(self) -> None:
        """Test that the extended wait starts without a further change event of the current."""
        rule = self._create_wait_for_run_rule(current_threshold=0.5)
        self._go_to_wait_for_run()
        self._set_current(0.3)
        rule._cb_run_countdown()
        self._assert_run_rule("Auto_WaitCurrentExtended", "ON")

    def test_run_detected_in_auto_on(self) -> None:
        """Test that a run in Auto_On is remembered."""
        rule = self._create_wait_for_run_rule()
        item_state_change_event("Unittest_Run_Request", "ON")
        self._set_current(2)
        rule._cb_run_countdown()
        self._assert_run_rule("Auto_On", "ON")
        self.assertTrue(rule._run_detected)

        self._set_current(0.05, elapsed=500)
        self._set_current(0.5, elapsed=500)
        self._set_current(0.05, elapsed=3)
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_timeout(self) -> None:
        """Test timeout of Auto_WaitForRun."""
        TestCase = collections.namedtuple("TestCase", "current, expected_state, expected_switch")

        for test_case in (TestCase(0.08, "Auto_Off", "OFF"), TestCase(0.1, "Auto_WaitCurrent", "ON")):
            with self.subTest(test_case=test_case):
                rule = self._create_wait_for_run_rule()
                self._go_to_wait_for_run()
                self._set_current(test_case.current)
                self.assertEqual(36000, self.transitions_timer_mock.call_args.args[0])
                call_timeout(self.transitions_timer_mock)
                self._assert_run_rule(test_case.expected_state, test_case.expected_switch)
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)

    def test_wait_for_run_max_on_time(self) -> None:
        """Test that max_on_time wins against waiting for the run."""
        # max on time is reached in Auto_WaitForRun
        rule = self._create_wait_for_run_rule(max_on_time=3600)
        self._go_to_wait_for_run()
        rule._cb_max_on_countdown()
        self._assert_run_rule("Auto_Off", "OFF")

        # max on time is reached while external request is ON
        item_state_change_event("Unittest_Run_Request", "ON")
        self._set_current(0.382)
        self._set_current(0.079, elapsed=3)
        rule._cb_max_on_countdown()
        self._assert_run_rule("Auto_On", "ON")
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_switched_off_by_hand(self) -> None:
        """Test that switching off by hand leads to Auto_Off and resets the detection."""
        rule = self._create_wait_for_run_rule()
        self._go_to_wait_for_run()
        item_state_change_event("Unittest_Run_Switch", "OFF")
        self._assert_run_rule("Auto_Off", "OFF")
        self.assertFalse(rule._peak_detected)

        # next request is not blocked and the old peak is forgotten
        item_state_change_event("Unittest_Run_Request", "ON")
        self._assert_run_rule("Auto_On", "ON")
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_Off", "OFF")

    def test_run_detection_reset(self) -> None:
        """Test reset of the run detection when the switch goes OFF."""
        rule = self._create_wait_for_run_rule()
        item_state_change_event("Unittest_Run_Request", "ON")
        self._set_current(2)
        self._set_current(0.05, elapsed=100)
        self._set_current(2)
        rule._cb_run_countdown()
        self.assertTrue(rule._run_detected)

        item_state_change_event("Unittest_Run_Switch", "OFF")
        self.assertFalse(rule._peak_detected)
        self.assertFalse(rule._run_detected)
        self.assertEqual(0, rule._run_time)
        self.assertIsNone(rule._run_phase_start)

        # late current value and late countdown are ignored while the switch is OFF
        self._set_current(1)
        rule._cb_run_countdown()
        self.assertFalse(rule._peak_detected)
        self.assertFalse(rule._run_detected)

        # current which is already high when the switch is turned ON
        item_state_change_event("Unittest_Run_Switch", "ON")
        self.assertTrue(rule._peak_detected)

        # outdated current from before the switch went OFF is ignored until the next change
        item_state_change_event("Unittest_Run_Switch", "OFF")
        item_state_change_event("Unittest_Run_Switch", "ON")
        self.assertFalse(rule._peak_detected)
        self._set_current(2)
        self.assertTrue(rule._peak_detected)

    def test_run_countdown(self) -> None:
        """Test that the scheduled countdown is started and detects the run."""
        config = EnergySaveSwitchConfig(
            items=EnergySaveSwitchItems(switch="Unittest_Current_Switch", state="Unittest_Current_State", current="Unittest_Current"),
            parameter=EnergySaveSwitchParameter(max_wait_for_run_time=100, min_run_time=42),
        )
        rule = EnergySaveSwitch(config)
        item_state_change_event("Unittest_Current_Switch", "ON")
        item_state_change_event("Unittest_Current", 2)

        job = rule._run_countdown._job
        self.assertEqual(42, job._delta.total("seconds"))
        self.assertIsNotNone(job.next_run)
        job.executor.execute()
        self.assertTrue(rule._run_detected)

    def test_run_detection_at_init(self) -> None:
        """Test that a constant high current is detected if the rule is started during a run."""
        rule = self._create_wait_for_run_rule(switch="ON", current=2)
        self._assert_run_rule("Auto_WaitCurrent", "ON")
        self.assertTrue(rule._peak_detected)
        rule._cb_run_countdown()
        self.assertTrue(rule._run_detected)
        self._assert_run_rule("Auto_WaitCurrent", "ON")

    def test_wait_for_run_restore_initial_state(self) -> None:
        """Test initial state if the rule is started while the state item contains Auto_WaitForRun."""
        TestCase = collections.namedtuple("TestCase", "switch, request, manual, current, max_wait_for_run_time, expected_state")

        test_cases = [
            # restored
            TestCase(switch="ON", request="OFF", manual="OFF", current=0.079, max_wait_for_run_time=36000, expected_state="Auto_WaitForRun"),
            TestCase(switch="ON", request="OFF", manual="OFF", current=None, max_wait_for_run_time=36000, expected_state="Auto_WaitForRun"),
            TestCase(switch="ON", request="OFF", manual="OFF", current=2, max_wait_for_run_time=36000, expected_state="Auto_WaitForRun"),
            # manual and ON conditions take precedence
            TestCase(switch="ON", request="OFF", manual="ON", current=0.079, max_wait_for_run_time=36000, expected_state="Manual"),
            TestCase(switch="ON", request="ON", manual="OFF", current=0.079, max_wait_for_run_time=36000, expected_state="Auto_On"),
            # switch is OFF
            TestCase(switch="OFF", request="OFF", manual="OFF", current=0.079, max_wait_for_run_time=36000, expected_state="Auto_Off"),
            TestCase(switch=None, request="OFF", manual="OFF", current=0.079, max_wait_for_run_time=36000, expected_state="Auto_Off"),
            # function is disabled
            TestCase(switch="ON", request="OFF", manual="OFF", current=0.079, max_wait_for_run_time=None, expected_state="Auto_Off"),
            TestCase(switch="ON", request="OFF", manual="OFF", current=2, max_wait_for_run_time=None, expected_state="Auto_WaitCurrent"),
        ]

        for test_case in test_cases:
            with self.subTest(test_case=test_case):
                rule = self._create_wait_for_run_rule(switch=test_case.switch, current=test_case.current, state="Auto_WaitForRun", request=test_case.request, manual=test_case.manual, max_wait_for_run_time=test_case.max_wait_for_run_time)
                self.assertEqual(test_case.expected_state, rule.state)
                self._assert_run_rule(test_case.expected_state, "OFF" if test_case.expected_state == "Auto_Off" else "ON")
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)

    def test_wait_for_run_restore_timeout(self) -> None:
        """Test that the timeout is started with the full time after a restore."""
        self.transitions_timer_mock.reset_mock()
        self._create_wait_for_run_rule(switch="ON", current=0.079, state="Auto_WaitForRun")
        self.transitions_timer_mock.assert_called_once()
        self.assertEqual(36000, self.transitions_timer_mock.call_args.args[0])
        self.transitions_timer_mock.return_value.start.assert_called_once()

        call_timeout(self.transitions_timer_mock)
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_restore_max_on_time(self) -> None:
        """Test that max_on_time is also active after a restore."""
        rule = self._create_wait_for_run_rule(switch="ON", current=0.079, state="Auto_WaitForRun", max_on_time=3600)
        self.assertIsNotNone(rule._max_on_countdown.next_run_datetime)
        rule._cb_max_on_countdown()
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_restore_run(self) -> None:
        """Test that a run after a restore leads to the normal switch off."""
        self._create_wait_for_run_rule(switch="ON", current=0.079, state="Auto_WaitForRun")
        self._set_current(2, elapsed=5000)
        self._set_current(0.05, elapsed=180)
        self._assert_run_rule("Auto_WaitCurrentExtended", "ON")
        call_timeout(self.transitions_timer_mock)
        self._assert_run_rule("Auto_Off", "OFF")

    def test_wait_for_run_restore_on_and_off_conditions(self) -> None:
        """Test that a restored rule still waits for the run after the ON conditions were met temporarily."""
        self._create_wait_for_run_rule(switch="ON", current=0.079, state="Auto_WaitForRun")
        item_state_change_event("Unittest_Run_Request", "ON")
        self._assert_run_rule("Auto_On", "ON")
        item_state_change_event("Unittest_Run_Request", "OFF")
        self._assert_run_rule("Auto_WaitForRun", "ON")

    def _enter_hand_or_manual(self, source_state: str) -> None:
        """Bring the rule to Hand or Manual, with the switch turned ON by hand.

        Args:
            source_state: state which should be entered (Hand or Manual)
        """
        if source_state == "Manual":
            item_state_change_event("Unittest_Run_Manual", "ON")
        item_state_change_event("Unittest_Run_Switch", "ON")
        self._assert_run_rule(source_state, "ON")

    def _leave_hand_or_manual(self, source_state: str) -> None:
        """Leave Hand by the timeout or Manual by switching off the manual item.

        Args:
            source_state: state which should be left (Hand or Manual)
        """
        if source_state == "Manual":
            item_state_change_event("Unittest_Run_Manual", "OFF")
        else:
            self.assertEqual(10800, self.transitions_timer_mock.call_args.args[0])
            call_timeout(self.transitions_timer_mock)

    def test_leave_hand_and_manual(self) -> None:
        """Test target state when Hand or Manual is left."""
        TestCase = collections.namedtuple("TestCase", "currents, request, switch, max_wait_for_run_time, expected_state")

        test_cases = [
            # ON conditions take precedence
            TestCase(currents=[0.05], request="ON", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_On"),
            TestCase(currents=[2], request="ON", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_On"),
            TestCase(currents=[0.382, 0.079], request="ON", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_On"),
            # programmed machine
            TestCase(currents=[0.382, 0.079], request="OFF", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_WaitForRun"),
            TestCase(currents=[0.382, 0.1], request="OFF", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_WaitForRun"),
            TestCase(currents=[0.382, 0.079], request="OFF", switch="ON", max_wait_for_run_time=None, expected_state="Auto_Off"),
            # current above threshold
            TestCase(currents=[0.1], request="OFF", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_WaitCurrent"),
            TestCase(currents=[2], request="OFF", switch="ON", max_wait_for_run_time=None, expected_state="Auto_WaitCurrent"),
            # current below threshold or unknown
            TestCase(currents=[0.079], request="OFF", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_Off"),
            TestCase(currents=[], request="OFF", switch="ON", max_wait_for_run_time=36000, expected_state="Auto_Off"),
            # switch was turned OFF, but the current was not updated
            TestCase(currents=[2], request="OFF", switch="OFF", max_wait_for_run_time=36000, expected_state="Auto_Off"),
            TestCase(currents=[2], request="OFF", switch="OFF", max_wait_for_run_time=None, expected_state="Auto_Off"),
        ]

        for source_state in ("Hand", "Manual"):
            for test_case in test_cases:
                with self.subTest(source_state=source_state, test_case=test_case):
                    rule = self._create_wait_for_run_rule(max_wait_for_run_time=test_case.max_wait_for_run_time, hand_timeout=10800)
                    self._enter_hand_or_manual(source_state)
                    for current in test_case.currents:
                        self._set_current(current, elapsed=3)
                    item_state_change_event("Unittest_Run_Request", test_case.request)
                    if test_case.switch == "OFF":
                        item_state_change_event("Unittest_Run_Switch", "OFF")
                    self._assert_run_rule(source_state, test_case.switch)

                    self._leave_hand_or_manual(source_state)
                    self._assert_run_rule(test_case.expected_state, "OFF" if test_case.expected_state == "Auto_Off" else "ON")
                    self.unload_rule(rule._switch_observer)
                    self.unload_rule(rule)

    def test_leave_hand_and_manual_after_run(self) -> None:
        """Test that a run in Hand or Manual is remembered, so there is no further waiting for a run."""
        for source_state in ("Hand", "Manual"):
            with self.subTest(source_state=source_state):
                rule = self._create_wait_for_run_rule(hand_timeout=10800)
                self._enter_hand_or_manual(source_state)
                self._set_current(2)
                self.assertTrue(rule._peak_detected)
                rule._cb_run_countdown()
                self.assertTrue(rule._run_detected)
                self._assert_run_rule(source_state, "ON")
                self._set_current(0.05, elapsed=5000)
                self._assert_run_rule(source_state, "ON")

                self._leave_hand_or_manual(source_state)
                self._assert_run_rule("Auto_Off", "OFF")
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)

    def test_leave_hand_and_manual_until_switch_off(self) -> None:
        """Test that the normal switch off follows after Hand or Manual was left with a running or programmed machine."""
        TestCase = collections.namedtuple("TestCase", "source_state, currents, expected_state")

        for test_case in (
            TestCase("Hand", [2], "Auto_WaitCurrent"),
            TestCase("Manual", [2], "Auto_WaitCurrent"),
            TestCase("Hand", [0.382, 0.079], "Auto_WaitForRun"),
            TestCase("Manual", [0.382, 0.079], "Auto_WaitForRun"),
        ):
            with self.subTest(test_case=test_case):
                rule = self._create_wait_for_run_rule(hand_timeout=10800)
                self._enter_hand_or_manual(test_case.source_state)
                for current in test_case.currents:
                    self._set_current(current, elapsed=3)
                if test_case.expected_state == "Auto_WaitCurrent":
                    rule._cb_run_countdown()
                self._leave_hand_or_manual(test_case.source_state)
                self._assert_run_rule(test_case.expected_state, "ON")

                if test_case.expected_state == "Auto_WaitForRun":
                    self.assertEqual(36000, self.transitions_timer_mock.call_args.args[0])
                    self._set_current(2, elapsed=5000)
                self._set_current(0.05, elapsed=5000)
                self._assert_run_rule("Auto_WaitCurrentExtended", "ON")
                call_timeout(self.transitions_timer_mock)
                self._assert_run_rule("Auto_Off", "OFF")
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)

    def test_leave_hand_and_manual_without_current(self) -> None:
        """Test that the behaviour without current item only depends on the ON conditions."""
        # the scheduler can not be accessed from the simulated timer thread of call_timeout
        self._rule_max_without_current._max_on_countdown = unittest.mock.MagicMock()

        for source_state in ("Hand", "Manual"):
            for request, expected_state, expected_switch in (("OFF", "Auto_Off", "OFF"), ("ON", "Auto_On", "ON")):
                with self.subTest(source_state=source_state, request=request):
                    item_state_change_event("Unittest_External_Request", "OFF")
                    self._rule_max_without_current.to_Auto_Off()
                    if source_state == "Manual":
                        item_state_change_event("Unittest_Max_Manual", "ON")
                    item_state_change_event("Unittest_Max_Switch", "ON")
                    assert_item_value("Unittest_Max_State", source_state)
                    item_state_change_event("Unittest_External_Request", request)

                    if source_state == "Manual":
                        item_state_change_event("Unittest_Max_Manual", "OFF")
                    else:
                        call_timeout(self.transitions_timer_mock)
                    assert_item_value("Unittest_Max_State", expected_state)
                    assert_item_value("Unittest_Max_Switch", expected_switch)

    def test_leave_manual_restarts_expired_max_on_time(self) -> None:
        """Test that max_on_time is started again when Manual is left, if it was reached in Manual."""
        TestCase = collections.namedtuple("TestCase", "expired, switch, request, expected_restart, expected_state")

        for test_case in (
            TestCase(expired=True, switch="ON", request="OFF", expected_restart=True, expected_state="Auto_WaitCurrent"),
            TestCase(expired=False, switch="ON", request="OFF", expected_restart=False, expected_state="Auto_WaitCurrent"),
            TestCase(expired=True, switch="OFF", request="OFF", expected_restart=False, expected_state="Auto_Off"),
            # the switch is switched off when the external request ends
            TestCase(expired=True, switch="ON", request="ON", expected_restart=False, expected_state="Auto_On"),
        ):
            with self.subTest(test_case=test_case):
                rule = self._create_wait_for_run_rule(max_on_time=3600)
                self._enter_hand_or_manual("Manual")
                self._set_current(0.1)
                item_state_change_event("Unittest_Run_Request", test_case.request)
                if test_case.expired:
                    rule._max_on_countdown._job.execute()
                    self._assert_run_rule("Manual", "ON")
                if test_case.switch == "OFF":
                    item_state_change_event("Unittest_Run_Switch", "OFF")

                previous_run = rule._max_on_countdown.next_run_datetime
                self.assertEqual(test_case.expired or test_case.switch == "OFF", previous_run is None)
                item_state_change_event("Unittest_Run_Manual", "OFF")
                if test_case.expected_restart:
                    self.assertIsNotNone(rule._max_on_countdown.next_run_datetime)
                else:
                    self.assertEqual(previous_run, rule._max_on_countdown.next_run_datetime)
                self._assert_run_rule(test_case.expected_state, "OFF" if test_case.expected_state == "Auto_Off" else "ON")

                if test_case.expected_restart:
                    rule._cb_max_on_countdown()
                    self._assert_run_rule("Auto_Off", "OFF")
                self.unload_rule(rule._switch_observer)
                self.unload_rule(rule)
