import pytest
import pynng
import time
from unittest.mock import MagicMock, patch
from career_day.main import main


@pytest.fixture
def mock_orchestrator_deps():
    with (
        patch("career_day.main.subprocess.Popen") as mock_popen,
        patch("career_day.main.pynng.Sub0") as mock_sub0,
        patch("career_day.main.time.sleep"),
        patch("career_day.main.argparse.ArgumentParser.parse_args") as mock_args,
    ):

        # Setup mocks
        mock_socket = MagicMock()
        mock_sub0.return_value = mock_socket

        mock_process = MagicMock()
        mock_process.poll.return_value = None  # Process is running
        mock_popen.return_value = mock_process

        mock_args.return_value.verbose = 0
        mock_args.return_value.aggressive = False

        yield {
            "popen": mock_popen,
            "sub0": mock_sub0,
            "socket": mock_socket,
            "process": mock_process,
            "args": mock_args,
        }


def test_main_launches_all_services(mock_orchestrator_deps):
    # We need to break the main loop or it will run forever
    # We'll raise a KeyboardInterrupt after a few iterations

    # Counter to stop after 1 heartbeat processing
    mock_orchestrator_deps["socket"].recv.side_effect = KeyboardInterrupt()

    with patch("sys.argv", ["main.py"]):
        main()

    # Verify all 6 services were launched
    # (video, voice, render, speaker, react, bot)
    assert mock_orchestrator_deps["popen"].call_count == 6

    # Check that it killed them in finally
    assert mock_orchestrator_deps["process"].kill.call_count == 6


def test_main_terminates_on_critical_service_failure(mock_orchestrator_deps):
    # Simulate 'render' (critical) failing
    # Render is the 3rd service launched (index 2)

    # Mock popen to return a failed process only for render
    mock_failed_process = MagicMock()
    mock_failed_process.poll.return_value = 1  # Crashed
    mock_failed_process.returncode = 1

    def side_effect(cmd, **kwargs):
        if "career_day.render" in cmd[2]:
            return mock_failed_process
        return MagicMock()  # Others are fine

    mock_orchestrator_deps["popen"].side_effect = side_effect

    # Mock hb to not block
    mock_orchestrator_deps["socket"].recv.side_effect = pynng.Timeout(msg="Timeout", errno=5)

    main()

    # Should have exited loop and reached finally
    # Verify it tried to kill whatever was launched
    assert mock_orchestrator_deps["process"].kill.called or mock_failed_process.kill.called


def test_main_terminates_on_heartbeat_timeout(mock_orchestrator_deps):
    # Mock hb to never return anything
    mock_orchestrator_deps["socket"].recv.side_effect = pynng.Timeout(msg="Timeout", errno=5)

    # We need to simulate time passing
    start_time = time.time()

    def mock_now():
        nonlocal start_time
        start_time += 31.0  # Exceed 30s grace
        return start_time

    with patch("career_day.main.time.time", side_effect=mock_now):
        main()

    # Should have exited due to heartbeat timeout
    assert mock_orchestrator_deps["process"].kill.called
