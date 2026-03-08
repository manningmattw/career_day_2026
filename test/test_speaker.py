import pytest
import pynng
import msgpack
from unittest.mock import MagicMock, patch
from career_day.speaker import SpeakerService


@pytest.fixture
def mock_speaker_service():
    mock_react_socket = MagicMock()
    mock_bot_socket = MagicMock()
    with (
        patch("pygame.mixer.init"),
        patch("career_day.speaker.pynng.Pub0", return_value=MagicMock()),
        patch("career_day.speaker.pynng.Sub0", side_effect=[mock_react_socket, mock_bot_socket, MagicMock()]),
    ):
        service = SpeakerService()
        service.react_subscriber = mock_react_socket
        service.bot_subscriber = mock_bot_socket
        service.heartbeat_publisher = MagicMock()
        # Kill the audio worker thread to avoid side effects
        service.running = False
        return service


def test_speaker_receives_speak_command(mock_speaker_service):
    payload = {"type": "SPEAK", "args": ["Hello World"]}
    raw_payload = msgpack.packb(payload)

    # Send message, then throw a Timeout to break the try/except loop
    mock_speaker_service.react_subscriber.recv.side_effect = [raw_payload, pynng.Timeout(msg="Timeout", errno=5)]
    # Mock bot to just timeout
    mock_speaker_service.bot_subscriber.recv.side_effect = pynng.Timeout(msg="Timeout", errno=5)

    mock_speaker_service.running = True

    # We need to break the main loop. Patching time.sleep is a good way to do this
    # since it's called at the end of the loop if no message is received
    def stop_running(*args, **kwargs):
        mock_speaker_service.running = False

    with patch("time.sleep", side_effect=stop_running):
        mock_speaker_service.run()

    # Check if task was put in queue
    assert not mock_speaker_service.task_queue.empty()
    task = mock_speaker_service.task_queue.get()
    assert task == ("SPEAK", ["Hello World"])


def test_speaker_receives_sound_command(mock_speaker_service):
    payload = {"type": "SOUND", "args": ["career_day/assets/sound/test.mp3"]}
    raw_payload = msgpack.packb(payload)

    mock_speaker_service.react_subscriber.recv.side_effect = pynng.Timeout(msg="Timeout", errno=5)
    mock_speaker_service.bot_subscriber.recv.side_effect = [raw_payload, pynng.Timeout(msg="Timeout", errno=5)]

    mock_speaker_service.running = True

    def stop_running(*args, **kwargs):
        mock_speaker_service.running = False

    with patch("time.sleep", side_effect=stop_running):
        mock_speaker_service.run()

    # Check if task was put in queue
    assert not mock_speaker_service.task_queue.empty()
    task = mock_speaker_service.task_queue.get()
    assert task == ("SOUND", ["career_day/assets/sound/test.mp3"])


def test_speaker_audio_worker_logic(mock_speaker_service):
    # Manually test the _audio_worker logic without the thread
    mock_speaker_service.tts = MagicMock()
    mock_speaker_service.task_queue.put(("SPEAK", ["Test Message"]))

    # We'll mock time.sleep to avoid waiting
    with patch("time.sleep"), patch("os.path.exists", return_value=True), patch("pygame.mixer.music"):
        # We need to make it run exactly once
        mock_speaker_service.running = True

        # We'll use a side effect to stop the loop after one task
        original_get = mock_speaker_service.task_queue.get

        def get_and_stop(*args, **kwargs):
            val = original_get(*args, **kwargs)
            mock_speaker_service.running = False
            return val

        with patch.object(mock_speaker_service.task_queue, "get", side_effect=get_and_stop):
            mock_speaker_service._audio_worker()

    mock_speaker_service.tts.say.assert_called_with("Test Message")
