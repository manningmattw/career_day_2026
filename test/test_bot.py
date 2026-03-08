import pytest
import pynng
import msgpack
from unittest.mock import MagicMock, patch, mock_open
from career_day.bot import BotService

MOCK_CONFIG_TOML = b"""
[bot.config]
trigger_words = ["bob"]
big_word_threshold = 6
english_to_gen_alpha = { "presentation" = "rizz" }
gen_alpha_replacements = ["skibidi", "rizz"]
system_prompt = "Test prompt"
"""


@pytest.fixture
def mock_bot_service():
    mock_stream_pub = MagicMock()
    mock_hb_pub = MagicMock()
    mock_voice_sub = MagicMock()
    mock_react_sub = MagicMock()

    # We can mock pynng.Pub0 and Sub0 using side_effect to return different mocks
    pub_mocks = [mock_hb_pub, mock_stream_pub]  # Order of initialization: hb then stream
    sub_mocks = [mock_voice_sub, mock_react_sub]  # Order of initialization: voice then react

    with patch("builtins.open", mock_open(read_data=MOCK_CONFIG_TOML)):
        with (
            patch("career_day.bot.genai.Client"),
            patch("career_day.bot.load_dotenv"),
            patch.dict("os.environ", {"GEMINI_API_KEY": "test_key"}),
            patch("career_day.bot.pynng.Pub0", side_effect=pub_mocks),
            patch("career_day.bot.pynng.Sub0", side_effect=sub_mocks),
        ):

            service = BotService()
            # Mock the sockets explicitly to bypass the real ones just in case
            service.stream_publisher = mock_stream_pub
            service.heartbeat_publisher = mock_hb_pub
            service.voice_subscriber = mock_voice_sub
            service.react_subscriber = mock_react_sub
            return service


def test_bot_process_voice_translation(mock_bot_service):
    # Test that big words are replaced with gen-alpha slang
    text = "This is a extraordinary presentation"
    # "extraordinary" is longer than threshold 6

    mock_bot_service._process_voice_translation(text)

    # Check that commands were sent to the renderer
    calls = mock_bot_service.stream_publisher.send.call_args_list
    assert len(calls) > 0

    # Verify at least one word was replaced
    sent_words = []
    for call in calls:
        payload = msgpack.unpackb(call[0][0], raw=False)
        if payload["type"] == "RENDER" and payload["context"] == "add_bot_caption":
            sent_words.append(payload["args"][0])

    assert any(w in ["skibidi", "rizz"] for w in sent_words)


def test_bot_parse_state_tags(mock_bot_service):
    # Mock LLM response with a tag
    mock_response = MagicMock()
    mock_response.text = "[CONFUSED] I don't understand."
    mock_bot_service.client.models.generate_content.return_value = mock_response

    # Trigger processing
    mock_bot_service._process_voice_normal("bob what is 1+1")

    # Check that RENDER set_bot_state was called with "confused"
    # Note: It's called twice, once for initial thinking, once for the answer
    found_confused = False
    for call in mock_bot_service.stream_publisher.send.call_args_list:
        payload = msgpack.unpackb(call[0][0], raw=False)
        if payload["context"] == "set_bot_state" and payload["args"] == ["confused"]:
            found_confused = True

    assert found_confused


def test_bot_mode_switch(mock_bot_service):
    # Simulate a mode switch command from React
    payload = {"type": "BOT", "context": "set_mode", "args": ["translation"]}
    raw_payload = msgpack.packb(payload)

    mock_bot_service.react_subscriber.recv.side_effect = [raw_payload, pynng.Timeout(msg="Timeout", errno=5)]
    mock_bot_service.voice_subscriber.recv.side_effect = pynng.Timeout(msg="Timeout", errno=5)
    mock_bot_service.running = True

    def stop_running(*args, **kwargs):
        mock_bot_service.running = False

    with patch("time.sleep", side_effect=stop_running):
        mock_bot_service.run()

    assert mock_bot_service.mode == "translation"
