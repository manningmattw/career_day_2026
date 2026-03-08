import pytest
from unittest.mock import MagicMock, patch, mock_open
from career_day.render import RenderService

MOCK_CONFIG_TOML = b"""
[render.config]
resolution = "1920x1080"
[render.config.human.spotlight]
show_spotlight = true
default_color = "Solarized Light"
colors = [{ name = "Solarized Light", rgb = "(253, 246, 227)" }]
"""


@pytest.fixture
def mock_render_service():
    mock_socket = MagicMock()
    with patch("builtins.open", mock_open(read_data=MOCK_CONFIG_TOML)):
        # Mock pygame.init and display.set_mode to avoid opening a window
        with (
            patch("pygame.init"),
            patch("pygame.display.set_mode"),
            patch("pygame.display.set_caption"),
            patch("pygame.font.SysFont"),
            patch("pygame.transform.smoothscale"),
            patch("pygame.transform.scale"),
            patch("career_day.render.pynng.Pub0", return_value=mock_socket),
            patch("career_day.render.pynng.Sub0", return_value=mock_socket),
        ):
            service = RenderService()
            # Mock the sockets explicitly
            service.video_subscriber = mock_socket
            service.react_subscriber = mock_socket
            service.voice_subscriber = mock_socket
            service.bot_subscriber = mock_socket
            service.heartbeat_publisher = mock_socket
            service.screen = MagicMock()  # Mock the screen surface too
            return service


def test_render_handle_command(mock_render_service):
    # Test show_skeleton command
    payload = {"type": "RENDER", "context": "show_skeleton", "args": []}
    mock_render_service._handle_react_command(payload)
    assert mock_render_service.show_skeleton is True

    # Test set_bot_state command
    payload = {"type": "RENDER", "context": "set_bot_state", "args": ["angry"]}
    mock_render_service._handle_react_command(payload)
    assert mock_render_service.bot_state == "angry"


def test_render_calibration_mode(mock_render_service):
    # Test calibration_on command
    payload = {"type": "RENDER", "context": "calibration_on", "args": []}
    mock_render_service._handle_react_command(payload)
    assert mock_render_service.calibration_mode is True

    # Test calibration_off command
    payload = {"type": "RENDER", "context": "calibration_off", "args": []}
    mock_render_service._handle_react_command(payload)
    assert mock_render_service.calibration_mode is False


def test_render_auto_resolution(mock_render_service):
    with patch("pygame.display.Info") as mock_info:
        mock_info.return_value.current_w = 800
        mock_info.return_value.current_h = 600

        mock_render_service._script_auto_resolution()

        assert mock_render_service.width == 800
        assert mock_render_service.height == 600


def test_render_draw_bot_state_mapping(mock_render_service):
    # Test specific mappings
    mock_render_service.bot_state = "prank"

    mock_img = MagicMock()
    mock_img.get_size.return_value = (100, 100)

    with patch.object(mock_render_service, "_load_image", return_value=mock_img) as mock_load:
        with patch("pygame.transform.smoothscale") as _:
            mock_render_service._draw_bot()
            # "prank" maps to "bob__mean"
            mock_load.assert_called_with("career_day/assets/image/bob__mean.png", silent_fail=True)


def test_render_captions_toggle(mock_render_service):
    mock_render_service._script_captions_on()
    assert mock_render_service.show_captions is True

    mock_render_service._script_captions_off()
    assert mock_render_service.show_captions is False
    assert len(mock_render_service.active_captions) == 0
