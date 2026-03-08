import pytest
import msgpack
import numpy as np
from unittest.mock import MagicMock, patch, mock_open
from career_day.video import VideoService

MOCK_CONFIG_TOML = b"""
[video.config]
mediapipe_pose_model = "pose_landmarker_heavy.task"
"""


@pytest.fixture
def mock_video_service():
    mock_socket = MagicMock()
    with patch("builtins.open", mock_open(read_data=MOCK_CONFIG_TOML)):
        with (
            patch("mediapipe.tasks.python.vision.PoseLandmarker.create_from_options") as _,
            patch("career_day.video.pynng.Pub0", return_value=mock_socket),
        ):
            service = VideoService()
            service.stream_publisher = mock_socket
            service.heartbeat_publisher = mock_socket
            service.capture = MagicMock()
            return service


def test_video_connect_camera_success(mock_video_service):
    with patch("cv2.VideoCapture") as mock_cap_class:
        mock_cap = MagicMock()
        mock_cap.isOpened.return_value = True
        # Mock successful frame read with some brightness
        mock_cap.read.return_value = (True, np.ones((100, 100, 3), dtype=np.uint8) * 10)
        mock_cap_class.return_value = mock_cap

        assert mock_video_service._connect_camera() is True
        assert mock_video_service.capture == mock_cap


def test_video_processing_loop_one_iteration(mock_video_service):
    # Setup mock frame
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_video_service.capture.read.return_value = (True, frame)
    mock_video_service.capture.isOpened.return_value = True

    # Mock MediaPipe Result
    mock_lm = MagicMock()
    mock_lm.x, mock_lm.y, mock_lm.z, mock_lm.visibility = 0.5, 0.5, 0.0, 0.9
    mock_result = MagicMock()
    mock_result.pose_landmarks = [[mock_lm] * 33]  # 33 landmarks
    mock_video_service.landmarker.detect_for_video.return_value = mock_result

    # We need to break the loop
    def stop_loop(*args, **kwargs):
        mock_video_service.running = False
        return mock_result

    mock_video_service.landmarker.detect_for_video.side_effect = stop_loop

    with (
        patch("cv2.flip", return_value=frame),
        patch("cv2.resize", return_value=np.zeros((360, 640, 3), dtype=np.uint8)),
        patch("cv2.cvtColor", return_value=np.zeros((360, 640, 3), dtype=np.uint8)),
        patch("mediapipe.Image") as _,
    ):

        mock_video_service.run()

    # Verify ZMQ send was called
    assert mock_video_service.stream_publisher.send.called
    payload = msgpack.unpackb(mock_video_service.stream_publisher.send.call_args[0][0], raw=False)
    assert "ts" in payload
    assert len(payload["landmarks"]) == 33
    assert payload["landmarks"][0][0] == 0.5  # LM x coordinate


def test_video_smoothing_logic(mock_video_service):
    # Setup mock frame and MediaPipe
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    mock_video_service.capture.read.return_value = (True, frame)
    mock_video_service.capture.isOpened.return_value = True

    # Mock 2 iterations with different coordinates
    # Iteration 1: 0.5
    # Iteration 2: 0.6
    # Smoothed = 0.82 * 0.5 + 0.18 * 0.6 = 0.41 + 0.108 = 0.518

    def lm_at(val):
        m = MagicMock()
        m.x, m.y, m.z, m.visibility = val, val, val, val
        r = MagicMock()
        r.pose_landmarks = [[m] * 33]
        return r

    mock_video_service.landmarker.detect_for_video.side_effect = [lm_at(0.5), lm_at(0.6)]

    # Counter to stop after 2
    count = 0
    sent_payloads = []

    def capture_send(data):
        nonlocal count
        sent_payloads.append(msgpack.unpackb(data, raw=False))
        count += 1
        if count >= 2:
            mock_video_service.running = False

    mock_video_service.stream_publisher.send.side_effect = capture_send

    with (
        patch("cv2.flip", return_value=frame),
        patch("cv2.resize", return_value=np.zeros((360, 640, 3), dtype=np.uint8)),
        patch("cv2.cvtColor", return_value=np.zeros((360, 640, 3), dtype=np.uint8)),
        patch("mediapipe.Image") as _,
    ):

        mock_video_service.run()

    assert len(sent_payloads) == 2
    # Check smoothed value of first landmark X
    # Rounded because of float math
    assert round(sent_payloads[1]["landmarks"][0][0], 3) == 0.518
