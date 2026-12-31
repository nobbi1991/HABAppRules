"""Test power rules."""

import collections
import unittest.mock

from HABApp.openhab.items import NumberItem, SwitchItem
from HABApp.rule.scheduler.job_ctrl import CountdownJobControl
from whenever import Instant, patch_current_time

from habapp_rules.sensors.config.current_switch import CurrentSwitchConfig, CurrentSwitchItems, CurrentSwitchParameter
from habapp_rules.sensors.current_switch import CurrentSwitch
from tests.helper.oh_item import (
    add_mock_item,
    assert_item_value,
    item_state_change_event,
)
from tests.helper.test_case_base import TestCaseBaseStateMachine


class TestCurrentSwitch(TestCaseBaseStateMachine):
    """Tests cases for testing CurrentSwitch rule."""

    def setUp(self) -> None:
        """Setup test case."""
        super().setUp()

        add_mock_item(NumberItem, "Unittest_Current", None)
        add_mock_item(SwitchItem, "Unittest_Switch_1", None)
        add_mock_item(SwitchItem, "Unittest_Switch_2", None)
        add_mock_item(SwitchItem, "Unittest_Switch_extended", None)

        self._rule_1 = CurrentSwitch(
            CurrentSwitchConfig(
                items=CurrentSwitchItems(
                    current="Unittest_Current",
                    switch="Unittest_Switch_1",
                )
            )
        )

        self._rule_2 = CurrentSwitch(
            CurrentSwitchConfig(
                items=CurrentSwitchItems(
                    current="Unittest_Current",
                    switch="Unittest_Switch_2",
                ),
                parameter=CurrentSwitchParameter(threshold=1),
            )
        )

        self._rule_extended = CurrentSwitch(
            CurrentSwitchConfig(
                items=CurrentSwitchItems(
                    current="Unittest_Current",
                    switch="Unittest_Switch_extended",
                ),
                parameter=CurrentSwitchParameter(extended_time=60),
            )
        )

    def test_init(self) -> None:
        """Test __init__."""
        assert_item_value("Unittest_Switch_1", None)
        assert_item_value("Unittest_Switch_2", None)
        assert_item_value("Unittest_Switch_extended", None)

        self.assertIsNone(self._rule_1._extended_countdown)
        self.assertIsNone(self._rule_2._extended_countdown)
        self.assertIsInstance(self._rule_extended._extended_countdown, CountdownJobControl)
        self.assertIsNone(self._rule_extended._extended_countdown.next_run_datetime)

    def test_countdown_end(self) -> None:
        """Test countdown end."""
        with unittest.mock.patch("habapp_rules.sensors.current_switch.send_if_different") as send_if_different_mock:
            self._rule_extended._countdown_end()

        send_if_different_mock.assert_called_once_with(self._rule_extended._config.items.switch, "OFF")

    def test_current_changed_without_extended_time(self) -> None:
        """Test current changed without extended time."""
        TestCase = collections.namedtuple("TestCase", "current, expected_1, expected_2")

        test_cases = [
            TestCase(0, "OFF", "OFF"),
            TestCase(0.2, "OFF", "OFF"),
            TestCase(0.201, "ON", "OFF"),
            TestCase(1, "ON", "OFF"),
            TestCase(1.001, "ON", "ON"),
            TestCase(1.001, "ON", "ON"),
            TestCase(1, "ON", "OFF"),
            TestCase(0.200, "OFF", "OFF"),
            TestCase(0, "OFF", "OFF"),
            TestCase(-10000, "OFF", "OFF"),
        ]

        for test_case in test_cases:
            with self.subTest(test_case=test_case):
                item_state_change_event("Unittest_Current", test_case.current)

                assert_item_value("Unittest_Switch_1", test_case.expected_1)
                assert_item_value("Unittest_Switch_2", test_case.expected_2)

    def test_current_changed_with_extended_time(self) -> None:
        """Test current changed with extended time."""
        with unittest.mock.patch.object(self._rule_extended, "_extended_countdown", next_run_datetime=None) as countdown_mock:
            # below threshold
            item_state_change_event("Unittest_Current", 0.1)
            assert_item_value("Unittest_Switch_extended", None)
            countdown_mock.stop.assert_not_called()
            countdown_mock.reset.assert_not_called()

            # above threshold
            item_state_change_event("Unittest_Current", 0.3)
            assert_item_value("Unittest_Switch_extended", "ON")
            countdown_mock.stop.assert_called_once()
            countdown_mock.reset.assert_not_called()

            # below threshold
            countdown_mock.stop.reset_mock()
            item_state_change_event("Unittest_Current", 0.1)
            assert_item_value("Unittest_Switch_extended", "ON")
            countdown_mock.stop.assert_not_called()
            countdown_mock.reset.assert_called_once()

    def _create_rule_with_countdown(self, current: float, switch_state: str) -> CurrentSwitch:
        """Create a rule with an extended time of 600 seconds.

        Args:
            current: initial current
            switch_state: initial state of the switch

        Returns:
            the created rule
        """
        add_mock_item(NumberItem, "Unittest_Current_Countdown", current)
        add_mock_item(SwitchItem, "Unittest_Switch_Countdown", switch_state)

        return CurrentSwitch(
            CurrentSwitchConfig(
                items=CurrentSwitchItems(
                    current="Unittest_Current_Countdown",
                    switch="Unittest_Switch_Countdown",
                ),
                parameter=CurrentSwitchParameter(extended_time=600),
            )
        )

    @staticmethod
    def _execute_countdown_if_due(rule: CurrentSwitch) -> None:
        """Execute the countdown job if its time is reached, like the scheduler does it.

        Args:
            rule: rule for which the countdown should be checked
        """
        job = rule._extended_countdown._job
        if job.next_run is not None and job.next_run <= Instant.now():
            job.execute()

    def test_extended_time_recording(self) -> None:
        """Test that a fluctuating standby current does not extend the time (recording from 2026-12-31)."""
        with patch_current_time(Instant.from_utc(2026, 12, 31, 18, 55, 59), keep_ticking=False) as time_mock:
            rule = self._create_rule_with_countdown(0.0, "OFF")
            item_state_change_event("Unittest_Current_Countdown", 0.382)
            assert_item_value("Unittest_Switch_Countdown", "ON")

            # 18:56:02 -> countdown starts
            time_mock.shift(seconds=3)
            item_state_change_event("Unittest_Current_Countdown", 0.086)

            # 19:01:04 -> countdown is not started again
            time_mock.shift(seconds=302)
            item_state_change_event("Unittest_Current_Countdown", 0.079)

            # 19:06:01 -> one second before the end
            time_mock.shift(seconds=297)
            self._execute_countdown_if_due(rule)
            assert_item_value("Unittest_Switch_Countdown", "ON")

            # 19:06:02
            time_mock.shift(seconds=1)
            self._execute_countdown_if_due(rule)
            assert_item_value("Unittest_Switch_Countdown", "OFF")

    def test_extended_time_full_time_after_value_above_threshold(self) -> None:
        """Test that a value above the threshold stops the countdown and the next fall starts it with the full time."""
        with patch_current_time(Instant.from_utc(2026, 12, 31, 18), keep_ticking=False) as time_mock:
            rule = self._create_rule_with_countdown(0.3, "ON")
            item_state_change_event("Unittest_Current_Countdown", 0.1)

            time_mock.shift(seconds=500)
            item_state_change_event("Unittest_Current_Countdown", 0.3)
            self.assertIsNone(rule._extended_countdown.next_run_datetime)

            time_mock.shift(seconds=500)
            self._execute_countdown_if_due(rule)
            assert_item_value("Unittest_Switch_Countdown", "ON")
            item_state_change_event("Unittest_Current_Countdown", 0.1)

            time_mock.shift(seconds=599)
            self._execute_countdown_if_due(rule)
            assert_item_value("Unittest_Switch_Countdown", "ON")

            time_mock.shift(seconds=1)
            self._execute_countdown_if_due(rule)
            assert_item_value("Unittest_Switch_Countdown", "OFF")

    def test_extended_time_start_with_switch_on(self) -> None:
        """Test that the countdown starts at init if the switch is ON, and that it can be started again after it ended."""
        with patch_current_time(Instant.from_utc(2026, 12, 31, 18), keep_ticking=False) as time_mock:
            rule = self._create_rule_with_countdown(0.1, "ON")

            for _ in range(2):
                time_mock.shift(seconds=599)
                self._execute_countdown_if_due(rule)
                assert_item_value("Unittest_Switch_Countdown", "ON")

                time_mock.shift(seconds=1)
                self._execute_countdown_if_due(rule)
                assert_item_value("Unittest_Switch_Countdown", "OFF")
                self.assertIsNone(rule._extended_countdown.next_run_datetime)

                # next cycle
                item_state_change_event("Unittest_Current_Countdown", 0.3)
                assert_item_value("Unittest_Switch_Countdown", "ON")
                item_state_change_event("Unittest_Current_Countdown", 0.1)
