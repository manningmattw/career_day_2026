import os
import time
import cv2
import pynng
import msgpack
import threading
import numpy as np
import tomllib
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision
from career_day.logger import setup_logger

SERVICE_NAME = "video"
logger = setup_logger(SERVICE_NAME)


class VideoService:
    """
    Computer vision service that captures camera frames and extracts body pose landmarks.

    This service continuously reads from the primary camera, scales the image for performance,
    and runs it through the MediaPipe Pose Landmarker model. It applies an exponential
    moving average to the landmark coordinates to smooth out jitter, and publishes the
    resulting data over a ZeroMQ stream for the RenderService to visualize.
    """

    def __init__(self):
        """
        Initializes the VideoService, its network connections, and the vision models.

        Args:
            None

        Returns:
            None

        Sets up the ZeroMQ publisher for sending high-frequency pose data. It loads
        the camera mirroring setting and the specific MediaPipe model path from the
        central TOML configuration. Starts a background thread to send health heartbeats
        immediately so the orchestrator doesn't timeout while the heavy ML models load.
        """
        try:
            with open("config.toml", "rb") as file:
                config_toml = tomllib.load(file)
                config = config_toml.get("video", {}).get("config", {})
                self.model_file = config.get("mediapipe_pose_model", "pose_landmarker_heavy.task")
                self.mirror_camera = config.get("mirror_camera", False)
                socket_config = config_toml.get("pynng", {}).get("config", {}).get("sockets", {})
        except Exception:
            self.model_file = "pose_landmarker_heavy.task"
            self.mirror_camera = False
            socket_config = {}

        video_stream_pipe = socket_config.get("video_stream", "ipc://career_day.video.stream")
        video_heartbeat_pipe = socket_config.get("video_heartbeat", "ipc://career_day.video.heartbeat")

        # Heartbeat (PUB) - Start immediately
        self.heartbeat_publisher = pynng.Pub0()
        self.heartbeat_publisher.listen(video_heartbeat_pipe)
        self.running = True
        self.status = "WAITING"
        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()

        # Data Stream (PUB)
        self.stream_publisher = pynng.Pub0()
        self.stream_publisher.send_buffer_size = 1  # Only keep latest frame
        self.stream_publisher.listen(video_stream_pipe)

        # MediaPipe Setup
        model_path = os.path.join("career_day", "data", "mediapipe", self.model_file)
        base_options = python.BaseOptions(model_asset_path=model_path)
        options = vision.PoseLandmarkerOptions(
            base_options=base_options,
            running_mode=vision.RunningMode.VIDEO,
            min_pose_detection_confidence=0.5,
            min_pose_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        self.landmarker = vision.PoseLandmarker.create_from_options(options)

        self.capture = None
        self.failed_cameras = set()

    def _heartbeat_loop(self) -> None:
        """
        Continuous loop that broadcasts the service's health status.

        Args:
            None

        Returns:
            None

        Runs in a background thread and sends a heartbeat pulse every second
        to ensure the orchestrator doesn't terminate the process.
        """
        while self.running:
            try:
                self.heartbeat_publisher.send(f"video:{self.status}".encode("utf-8"))
            except Exception:
                pass
            time.sleep(1.0)

    def _connect_camera(self):
        """
        Attempts to find and connect to a valid video capture device.

        Args:
            None

        Returns:
            bool: True if a camera was successfully connected, False otherwise.

        Iterates through potential camera indices (0-5) attempting to open them via OpenCV.
        To filter out "virtual" or broken cameras that return black screens, it captures
        several frames and verifies the mean pixel brightness is above a minimum threshold.
        Configures the camera to use MJPG at 720p resolution for optimal performance.
        """
        for index in range(6):
            camera_capture = cv2.VideoCapture(index)
            if camera_capture.isOpened():
                # Read a few frames to let auto-exposure adjust
                success = False
                for _ in range(5):
                    success, frame = camera_capture.read()
                    if success and frame is not None and np.mean(frame) > 2.0:
                        camera_capture.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                        camera_capture.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
                        camera_capture.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
                        self.capture = camera_capture
                        logger.info(f"Connected to camera index {index}")
                        self.failed_cameras.clear()
                        return True
                    time.sleep(0.1)

                if not success:
                    if index not in self.failed_cameras:
                        logger.warning(f"Camera index {index} found but failed to read valid frames (too dark?)")
                        self.failed_cameras.add(index)
                camera_capture.release()
        return False

    def run(self):
        """
        Main execution loop for the VideoService.

        Args:
            None

        Returns:
            None

        Continuously polls the camera for new frames. It scales the frames down for
        faster processing and passes them to the MediaPipe model. The resulting 3D
        landmark coordinates are exponentially smoothed to reduce physical jitter,
        packed into a MessagePack payload, and published to the ZMQ data stream.
        """
        logger.info("Starting capture loop...")

        # Smoothing setup
        smoothing_alpha = 0.82
        smoothed_landmarks = None
        last_retry_log = 0

        while self.running:
            if self.capture is None or not self.capture.isOpened():
                self.status = "WAITING"
                if not self._connect_camera():
                    if time.time() - last_retry_log > 10.0:
                        logger.debug("Searching for camera...")
                        last_retry_log = time.time()
                    time.sleep(2.0)
                    continue

            self.status = "OK"
            success, frame = self.capture.read()

            if not success or frame is None:
                self.capture.release()
                self.capture = None
                continue

            # Process
            if self.mirror_camera:
                processed_frame = cv2.flip(frame, 1)
            else:
                processed_frame = frame

            scaled_frame = cv2.resize(processed_frame, (640, 360))
            frame_rgb = cv2.cvtColor(scaled_frame, cv2.COLOR_BGR2RGB)
            timestamp_milliseconds = int(time.time() * 1000)

            mediapipe_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=frame_rgb)
            result = self.landmarker.detect_for_video(mediapipe_image, timestamp_milliseconds)

            if result.pose_landmarks:
                raw_pose_landmarks = result.pose_landmarks[0]
                current_coordinates = np.array(
                    [[landmark.x, landmark.y, landmark.z, landmark.visibility] for landmark in raw_pose_landmarks]
                )

                if smoothed_landmarks is None:
                    smoothed_landmarks = current_coordinates
                else:
                    smoothed_landmarks = (smoothing_alpha * smoothed_landmarks) + (
                        (1.0 - smoothing_alpha) * current_coordinates
                    )

                # Pack losslessly
                payload = {"ts": timestamp_milliseconds, "landmarks": smoothed_landmarks.tolist()}

                try:
                    self.stream_publisher.send(msgpack.packb(payload, use_bin_type=True))
                except pynng.exceptions.NNGException:
                    pass

        self.landmarker.close()
        if self.capture:
            self.capture.release()


def main():
    service = VideoService()
    try:
        service.run()
    except KeyboardInterrupt:
        service.running = False


if __name__ == "__main__":
    main()
