import pytest
import time
from unittest.mock import patch, mock_open
from career_day.models import TriggerManager, SourceEnum, StateEnum

# Sample Trigger Data for Mocking
MOCK_TRIGGERS_YAML = """
triggers:
  - id: 1
    name: "Test Trigger 1"
    trigger_type: "HEARD_TALKING"
    trigger: ["hello world"]
    action: "RENDER"
    action_context: "show_skeleton"
    action_args: []
    allowed_sources: ["PRESENTER"]
    max_activations: 2
    cooldown_seconds: 1
  - id: 2
    name: "Dependent Trigger"
    trigger_type: "HEARD_TALKING"
    trigger: ["start"]
    action: "SPEAK"
    action_context: "say_hi"
    action_args: ["Hi!"]
    allowed_sources: ["PRESENTER"]
    dependencies: [[1, "COMPLETED"]]
"""

MOCK_CONFIG_TOML = b"""
[react.config.sound_sources]
PRESENTER = ["headset", "mic"]
AUDIENCE = ["room"]
"""


@pytest.fixture
def mock_trigger_manager():
    with patch("builtins.open", mock_open(read_data=MOCK_TRIGGERS_YAML)) as mock_file:
        # We need a custom mock_open that handles both string (yaml) and bytes (toml)
        def side_effect(path, mode="r", *args, **kwargs):
            if "triggers.yaml" in str(path):
                return mock_open(read_data=MOCK_TRIGGERS_YAML).return_value
            if "config.toml" in str(path):
                return mock_open(read_data=MOCK_CONFIG_TOML).return_value
            return mock_file.return_value

        mock_file.side_effect = side_effect
        manager = TriggerManager()
        return manager


def test_trigger_manager_loads_triggers(mock_trigger_manager):
    assert len(mock_trigger_manager.triggers) == 2
    assert mock_trigger_manager.triggers[1].name == "Test Trigger 1"


def test_map_device_to_source(mock_trigger_manager):
    assert mock_trigger_manager.map_device_to_source("Blue headset") == SourceEnum.PRESENTER
    assert mock_trigger_manager.map_device_to_source("room audio") == SourceEnum.AUDIENCE
    assert mock_trigger_manager.map_device_to_source("unknown") == SourceEnum.AUDIENCE


def test_trigger_advance_cycle(mock_trigger_manager):
    trigger_id = 1
    trigger = mock_trigger_manager.triggers[trigger_id]

    # Start: UNAVAILABLE
    assert trigger.state == StateEnum.UNAVAILABLE

    # UNAVAILABLE -> ELIGIBLE
    state = mock_trigger_manager.advance(trigger_id)
    assert state == StateEnum.ELIGIBLE

    # ELIGIBLE -> ACTIVE
    state = mock_trigger_manager.advance(trigger_id)
    assert state == StateEnum.ACTIVE
    assert trigger.activation_count == 1

    # ACTIVE -> COMPLETED
    state = mock_trigger_manager.advance(trigger_id)
    assert state == StateEnum.COMPLETED


def test_trigger_cooldown(mock_trigger_manager):
    trigger_id = 1
    # Move to COMPLETED first
    for _ in range(3):
        mock_trigger_manager.advance(trigger_id)

    # Should not be able to advance immediately (cooldown is 1s)
    assert not mock_trigger_manager.can_advance(trigger_id)

    # Wait for cooldown
    time.sleep(1.1)
    assert mock_trigger_manager.can_advance(trigger_id)


def test_trigger_max_activations(mock_trigger_manager):
    trigger_id = 1
    # Trigger 1 has max_activations: 2
    # Cycle 1
    for _ in range(3):
        mock_trigger_manager.advance(trigger_id)
    # Cycle 2
    time.sleep(1.1)
    for _ in range(3):
        mock_trigger_manager.advance(trigger_id)

    # Should not be able to repeat anymore
    assert not mock_trigger_manager.can_repeat(trigger_id)


def test_trigger_dependencies(mock_trigger_manager):
    trigger_id_1 = 1
    trigger_id_2 = 2

    # Trigger 2 depends on Trigger 1 being COMPLETED
    assert not mock_trigger_manager.conditions_met(trigger_id_2)

    # Cycle Trigger 1 to COMPLETED
    for _ in range(3):
        mock_trigger_manager.advance(trigger_id_1)

    assert mock_trigger_manager.conditions_met(trigger_id_2)
    assert mock_trigger_manager.can_advance(trigger_id_2)


def test_find_matches(mock_trigger_manager):
    # Match "hello world"
    history = "the robot says hello world to everyone"
    matches = mock_trigger_manager.find_matches(history, SourceEnum.PRESENTER)
    assert len(matches) == 1
    assert matches[0].id == 1

    # Wrong source should not match
    matches_wrong_source = mock_trigger_manager.find_matches(history, SourceEnum.AUDIENCE)
    assert len(matches_wrong_source) == 0

    # Subset match (out of order words)
    history_out_of_order = "world says hello"
    matches_subset = mock_trigger_manager.find_matches(history_out_of_order, SourceEnum.PRESENTER)
    assert len(matches_subset) == 1
