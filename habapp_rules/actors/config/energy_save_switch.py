"""Config models for energy_save_switch rules."""

import pydantic
import typing_extensions
from HABApp.openhab.items import NumberItem, StringItem, SwitchItem

from habapp_rules.core.pydantic_base import ConfigBase, ItemBase, ParameterBase


class EnergySaveSwitchItems(ItemBase):
    """Item config for EnergySaveSwitch rule."""

    switch: SwitchItem = pydantic.Field(..., description="switch item, which will be handled")
    state: StringItem = pydantic.Field(..., description="item to store the current state of the state machine")
    manual: SwitchItem | None = pydantic.Field(default=None, description="item to switch to manual mode and disable the automatic functions")
    presence_state: StringItem | None = pydantic.Field(default=None, description="presence state set via habapp_rules.presence.Presence")
    sleeping_state: StringItem | None = pydantic.Field(default=None, description="sleeping state set via habapp_rules.system.sleep.Sleep")
    external_request: SwitchItem | None = pydantic.Field(default=None, description="item to request ON state from external. This request will overwrite the target state of presence / sleeping.")
    current: NumberItem | None = pydantic.Field(default=None, description="item which measures the current")


class EnergySaveSwitchParameter(ParameterBase):
    """Parameter config for EnergySaveSwitch rule."""

    max_on_time: int | None = pydantic.Field(default=None, description="maximum on time in seconds. None means no timeout. If the external request item is ON, the timeout will be extended till the external request is OFF.")
    hand_timeout: int | None = pydantic.Field(default=None, description="Fallback time from hand to automatic mode in seconds. None means no timeout.")
    current_threshold: float = pydantic.Field(default=0.030, description="threshold in Ampere.")
    extended_wait_for_current_time: int = pydantic.Field(default=60, description="Extended time to wait time before switch off the relay in seconds. If current goes above threshold, it will jump back to ON state.", gt=0)
    max_wait_for_run_time: int | None = pydantic.Field(
        default=None, description="Maximum time in seconds to wait for the run of a machine with a preselected start, after the ON conditions ended. None disables the function. If set, the current item is mandatory.", gt=0
    )
    run_threshold: float = pydantic.Field(default=0.2, description="Threshold in Ampere. Current above this value counts as programming peak / run. Only used if max_wait_for_run_time is set.", gt=0)
    min_run_time: int = pydantic.Field(default=180, description="Accumulated time in seconds above run_threshold from which it is a real run. Only used if max_wait_for_run_time is set.", gt=0)


class EnergySaveSwitchConfig(ConfigBase):
    """Config for EnergySaveSwitch rule."""

    items: EnergySaveSwitchItems = pydantic.Field(..., description="Config items for power switch rule")
    parameter: EnergySaveSwitchParameter = pydantic.Field(default=EnergySaveSwitchParameter(), description="Config parameter for power switch rule")

    @pydantic.model_validator(mode="after")
    def validate_model(self) -> typing_extensions.Self:
        """Validate model.

        Returns:
            validated model

        Raises:
            AssertionError: if 'parameter.max_wait_for_run_time' is set but 'items.current' is missing
        """
        if self.parameter.max_wait_for_run_time is not None and self.items.current is None:
            msg = "max_wait_for_run_time is set, but the current item is missing!"
            raise AssertionError(msg)
        return self
