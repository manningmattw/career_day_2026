import pytest
import pynng
import msgpack
from unittest.mock import MagicMock, patch
from career_day.react import ReactService
from career_day.models import SourceEnum, StateEnum


@pytest.fixture
def mock_react_service():
    mock_socket = MagicMock()
    with (
        patch("career_day.react.TriggerManager") as _,
        patch("career_day.react.pynng.Pub0", return_value=mock_socket),
        patch("career_day.react.pynng.Sub0", return_value=mock_socket),
    ):
        service = ReactService()
        service.voice_subscriber = mock_socket
        service.stream_publisher = mock_socket
        service.heartbeat_publisher = mock_socket
        return service


def test_react_fires_trigger(mock_react_service):
    # Mock a trigger
    mock_trigger = MagicMock()
    mock_trigger.id = 1
    mock_trigger.name = "Test"
    mock_trigger.action.value = "RENDER"
    mock_trigger.action_context = "show_skeleton"
    mock_trigger.action_args = []
    mock_trigger.permanent_state = False

    mock_react_service.trigger_manager.map_device_to_source.return_value = SourceEnum.PRESENTER
    mock_react_service.trigger_manager.find_matches.return_value = [mock_trigger]
    mock_react_service.trigger_manager.advance.return_value = StateEnum.ACTIVE

    # Simulate receiving voice data
    data = {"text": "hello", "device": "mic"}
    raw_message_data = msgpack.packb(data)

    # Mock recv to return raw_message_data then raise pynng.Timeout to stop the drain loop
    mock_react_service.voice_subscriber.recv.side_effect = [raw_message_data, pynng.Timeout(msg="Timeout", errno=5)]

    # Stop loop after one processing
    def find_and_stop(*args, **kwargs):
        mock_react_service.running = False
        return [mock_trigger]

    mock_react_service.trigger_manager.find_matches.side_effect = find_and_stop

    mock_react_service.run()

    # Check if stream_publisher.send was called with the correct payload
    assert mock_react_service.stream_publisher.send.called
    sent_payload = msgpack.unpackb(mock_react_service.stream_publisher.send.call_args[0][0], raw=False)
    assert sent_payload["type"] == "RENDER"
    assert sent_payload["context"] == "show_skeleton"


def test_react_history_management(mock_react_service):
    # Send 6 phrases
    for i in range(6):
        mock_react_service.running = True
        data = {"text": f"phrase {i}", "device": "mic"}
        raw_message_data = msgpack.packb(data)
        mock_react_service.voice_subscriber.recv.side_effect = [raw_message_data, pynng.Timeout(msg="Timeout", errno=5)]

        # Stop loop after one processing
        def stop_loop(*args, **kwargs):
            mock_react_service.running = False
            return []

        mock_react_service.trigger_manager.find_matches.side_effect = stop_loop
        mock_react_service.run()

    # History should only have 5 items
    assert len(mock_react_service.history) == 5
    assert mock_react_service.history[0] == "phrase 1"
    assert mock_react_service.history[-1] == "phrase 5"
