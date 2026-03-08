import pytest
import msgpack
import numpy as np
import json
import queue
from unittest.mock import MagicMock, patch, mock_open
from career_day.voice import VoiceService

MOCK_CONFIG_TOML = b"""
[react.config.sound_sources]
PRESENTER = ["USB Webcam"]
AUDIENCE = []

[sound.config]
min_rms_threshold = 100.0
min_trust_threshold = 0.1
ignored_words = ["uh", "um"]
vosk_model = "vosk-model-en"
"""


@pytest.fixture
def mock_voice_service():
    # Standard mocks for Pynng and Vosk
    mock_socket = MagicMock()
    mock_recognizer = MagicMock()
    mock_recognizer.AcceptWaveform.return_value = False
    mock_recognizer.Result.return_value = json.dumps({"text": ""})

    with (
        patch("career_day.voice.pynng.Pub0", return_value=mock_socket),
        patch("career_day.voice.Model"),
        patch("career_day.voice.KaldiRecognizer", return_value=mock_recognizer),
        patch("career_day.voice.sd") as mock_sd,
        patch("career_day.voice.threading.Thread"),
        patch("builtins.open", mock_open(read_data=MOCK_CONFIG_TOML)),
    ):

        # STOP THE MAGIC: Use real Python objects for the data
        fake_devices = [
            {"name": "System Default Mic", "max_input_channels": 1},
            {"name": "USB Webcam", "max_input_channels": 1},
        ]
        mock_sd.query_devices.return_value = fake_devices

        # Manually force the default device attributes to be concrete ints/lists
        mock_sd.default = MagicMock()
        mock_sd.default.device = [0, 0]

        # Mock the InputStream and make it active
        mock_stream = MagicMock()
        mock_stream.active = True
        mock_sd.InputStream.return_value = mock_stream

        service = VoiceService()
        service.audio_queue = queue.Queue()
        service.recognizer = mock_recognizer
        service.stream_publisher = mock_socket

        # Attach for test assertions
        service.mock_sd = mock_sd
        service.mock_rec = mock_recognizer
        service.mock_socket = mock_socket

        yield service


def test_voice_energy_filter_suppresses_noise(mock_voice_service):
    audio_data = np.zeros(4000, dtype=np.int16)

    def get_and_stop(*args, **kwargs):
        mock_voice_service.running = False
        return audio_data

    with patch.object(mock_voice_service.audio_queue, "get", side_effect=get_and_stop):
        mock_voice_service.stream = MagicMock()
        mock_voice_service.stream.active = True
        mock_voice_service.run()

    assert not mock_voice_service.mock_rec.AcceptWaveform.called


def test_voice_processes_valid_audio(mock_voice_service):
    audio_data = np.ones(4000, dtype=np.int16) * 1000

    # We MUST stop the loop AFTER the processing happens.
    # The loop is: while running -> get -> if AcceptWaveform -> send
    # If we stop in 'get', it runs the processing once then stops.

    def get_and_stop(*args, **kwargs):
        mock_voice_service.running = False
        return audio_data

    mock_voice_service.mock_rec.AcceptWaveform.return_value = True
    mock_voice_service.mock_rec.Result.return_value = json.dumps({"text": "hello world"})

    with patch.object(mock_voice_service.audio_queue, "get", side_effect=get_and_stop):
        mock_voice_service.stream = MagicMock()
        mock_voice_service.stream.active = True
        mock_voice_service.run()

    assert mock_voice_service.mock_rec.AcceptWaveform.called
    assert mock_voice_service.mock_socket.send.called

    # Verify content
    last_call = mock_voice_service.mock_socket.send.call_args[0][0]
    payload = msgpack.unpackb(last_call, raw=False)
    assert payload["text"] == "hello world"


def test_voice_ignored_words_filtering(mock_voice_service):
    audio_data = np.ones(4000, dtype=np.int16) * 1000

    def get_and_stop(*args, **kwargs):
        mock_voice_service.running = False
        return audio_data

    mock_voice_service.mock_rec.AcceptWaveform.return_value = True
    mock_voice_service.mock_rec.Result.return_value = json.dumps({"text": "uh hello world um"})

    with patch.object(mock_voice_service.audio_queue, "get", side_effect=get_and_stop):
        mock_voice_service.stream = MagicMock()
        mock_voice_service.stream.active = True
        mock_voice_service.run()

    assert mock_voice_service.mock_socket.send.called
    payload = msgpack.unpackb(mock_voice_service.mock_socket.send.call_args[0][0], raw=False)
    assert payload["text"] == "hello world"


def test_voice_connect_mic_success(mock_voice_service):
    """Verifies connection when a target device is found."""
    # Ensure targets contains what we are looking for
    mock_voice_service.targets = ["USB Webcam"]

    # Run the connection
    success = mock_voice_service._connect_mic()

    assert success is True
    assert "USB Webcam" in mock_voice_service.device_name


def test_voice_connect_mic_defaults_to_system_device(mock_voice_service):
    """Verifies fallback when no targets are configured."""
    mock_voice_service.targets = []

    # This will now:
    # 1. Find targets is empty.
    # 2. Grab index 0 from mock_sd.default.device.
    # 3. Grab fake_device from the list at index 0.
    # 4. Call InputStream(device=0).
    success = mock_voice_service._connect_mic()

    assert success is True
    assert mock_voice_service.device_name == "System Default Mic"
