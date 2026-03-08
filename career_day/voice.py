import os
import time
import pynng
import msgpack
import threading
import sounddevice as sd
import numpy as np
import tomllib
import json
import queue
from vosk import Model, KaldiRecognizer
from career_day.logger import setup_logger

SERVICE_NAME = "voice"
logger = setup_logger(SERVICE_NAME)


class VoiceService:
    """
    Audio input and speech-to-text (STT) service.

    This service connects to a configured microphone, captures raw audio blocks,
    and processes them through a local Vosk acoustic model. It applies energy-based
    filtering to ignore background noise and publishes transcribed text over a
    ZeroMQ stream for the React and Bot services to consume.
    """

    def __init__(self):
        """
        Initializes the VoiceService, its network connections, and the STT model.

        Args:
            None

        Returns:
            None

        Sets up the ZeroMQ publisher for sending voice event payloads. It loads
        the audio configuration (like RMS thresholds and ignored words) and the
        specific Vosk model from the central TOML file. Starts a background thread
        to send health heartbeats immediately so the orchestrator doesn't timeout
        while the heavy ML models load.
        """
        try:
            with open("config.toml", "rb") as file:
                config_toml = tomllib.load(file)
                socket_config = config_toml.get("pynng", {}).get("config", {}).get("sockets", {})
        except Exception:
            socket_config = {}

        voice_stream_pipe = socket_config.get("voice_stream", "ipc://career_day.voice.stream")
        voice_heartbeat_pipe = socket_config.get("voice_heartbeat", "ipc://career_day.voice.heartbeat")

        self.heartbeat_publisher = pynng.Pub0()
        self.heartbeat_publisher.listen(voice_heartbeat_pipe)
        self.running = True
        self.status = "WAITING"
        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()

        self.stream_publisher = pynng.Pub0()
        self.stream_publisher.send_buffer_size = 10  # Drop old voice events if react is slow
        self.stream_publisher.listen(voice_stream_pipe)

        self.stream = None
        self.device_name = "Unknown"
        self.failed_devices = set()

        # Load Config
        try:
            with open("config.toml", "rb") as file:
                config_toml = tomllib.load(file)

                config = config_toml.get("react", {}).get("config", {}).get("sound_sources", {})
                self.targets = config.get("PRESENTER", []) + config.get("AUDIENCE", [])

                config = config_toml.get("sound", {}).get("config", {})
                self.min_rms = config.get("min_rms_threshold", 200.0)
                self.min_trust = config.get("min_trust_threshold", 0.2)
                self.ignored_words = {word.lower().strip() for word in config.get("ignored_words", [])}
                self.model_dir = config.get("vosk_model", "vosk-model-en")
        except Exception:
            self.min_rms = 200.0
            self.min_trust = 0.2
            self.ignored_words = set()
            self.model_dir = "vosk-model-en"
            self.targets = []

        # Load Vosk
        logger.info("Loading acoustic model...")
        model_path = os.path.join("career_day", "data", "vosk", self.model_dir)
        self.vosk_model = Model(model_path)
        self.recognizer = KaldiRecognizer(self.vosk_model, 16000)
        self.recognizer.SetPartialWords(False)  # No partials needed anymore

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
                self.heartbeat_publisher.send(f"voice:{self.status}".encode("utf-8"))
            except Exception:
                pass
            time.sleep(1.0)

    def _audio_callback(self, indata, frames, time_info, status):
        """
        Called asynchronously by sounddevice for every new block of audio.

        Args:
            indata (numpy.ndarray): The raw audio data captured by the microphone.
            frames (int): The number of frames in the audio block.
            time_info (dict): A dictionary containing timing information.
            status (sounddevice.CallbackFlags): Status flags indicating overflows/underflows.

        Returns:
            None

        Copies the audio buffer, flattens it, converts it to 16-bit integers,
        and places it into the thread-safe audio queue for the main loop to process.
        Ignores status warnings to prevent console spam.
        """
        if status:
            pass  # Ignore overflow warnings to prevent console spam
        # Send raw audio directly to processing queue
        audio_numpy = indata.copy().flatten().astype(np.int16)
        try:
            self.audio_queue.put_nowait(audio_numpy)
        except queue.Full:
            pass

    def _connect_mic(self):
        """
        Attempts to find and connect to a valid audio capture device.

        Args:
            None

        Returns:
            bool: True if a microphone was successfully connected, False otherwise.

        Queries all system audio devices. If specific target names were loaded from the
        configuration, it attempts to match them. Otherwise, it falls back to the
        system's default input device. It then opens a sounddevice InputStream configured
        for 16kHz, mono, 16-bit audio.
        """
        devices = sd.query_devices()

        if not devices:
            return False

        if not self.targets:
            if (default_mic_id := sd.default.device[0] if sd.default.device else None) is None:
                return False

            device = devices[default_mic_id]

        for target in self.targets:
            device = (
                [d for d in devices if target.lower() in d["name"].lower() and d["max_input_channels"] > 0] + [None]
            )[0]
            if device:
                break

        if device:
            index = devices.index(device)
            device_name = device["name"]

            try:
                self.stream = sd.InputStream(
                    samplerate=16000,
                    blocksize=4000,
                    dtype="int16",
                    channels=1,
                    device=index,
                    callback=self._audio_callback,
                )

                self.stream.start()
                self.device_name = device_name

                logger.info(f"Connected to: {self.device_name}")

                self.failed_devices.clear()

                return True

            except Exception as error:
                if device_name not in self.failed_devices:
                    logger.error(f"Failed to connect {device_name}: {error}", exc_info=True)
                    self.failed_devices.add(device_name)
        return False

    def run(self):
        """
        Main execution loop for the VoiceService.

        Args:
            None

        Returns:
            None

        Continuously polls the thread-safe audio queue for new buffers. It calculates
        the Root Mean Square (RMS) energy of the buffer. If the energy is below the
        configured threshold, it skips the expensive Vosk processing (Overload Protection).
        Otherwise, it feeds the audio to the recognizer. When a phrase is completed, it
        filters out ignored words, calculates a trust score, and publishes the payload
        via ZeroMQ.
        """
        logger.info("Starting audio loop...")
        chunk_rms_buffer = []
        if not hasattr(self, "audio_queue"):
            self.audio_queue = queue.Queue(maxsize=10)  # Small buffer
        last_retry_log = 0.0
        last_pulse_time = 0.0

        while self.running:
            if self.stream is None or not self.stream.active:
                self.status = "WAITING"
                if not self._connect_mic():
                    if time.time() - last_retry_log > 10.0:
                        logger.debug("Searching for microphone...")
                        last_retry_log = time.time()
                    time.sleep(2.0)
                    continue

            self.status = "OK"

            # Periodic Pulse to notify React that mic is alive even if quiet
            if time.time() - last_pulse_time > 5.0:
                pulse_payload = {
                    "ts": int(time.time() * 1000),
                    "text": "",
                    "device": self.device_name,
                    "status": "connected"
                }
                try:
                    self.stream_publisher.send(msgpack.packb(pulse_payload, use_bin_type=True))
                    last_pulse_time = time.time()
                except Exception:
                    pass

            try:
                # Read from our internal thread-safe queue instead of blocking hardware
                audio_numpy = self.audio_queue.get(timeout=2.0)

                # Overload Protection: If queue is getting backed up, skip frames
                if self.audio_queue.qsize() > 5:
                    logger.warning("Audio queue backing up. Skipping frame.")
                    continue

                current_rms = float(np.sqrt(np.mean(audio_numpy.astype(np.float32) ** 2)))

                # Energy Filter: 
                # If it's pure noise (below threshold) AND we aren't currently 
                # in the middle of a phrase, skip processing to save CPU.
                if current_rms < self.min_rms and not chunk_rms_buffer:
                    continue
                
                # If we get here, we are either starting a phrase, continuing one, 
                # or sending silence to FINISH one.
                chunk_rms_buffer.append(current_rms)

                # Convert to bytes for Vosk
                audio_bytes = audio_numpy.tobytes()

                if self.recognizer.AcceptWaveform(audio_bytes):
                    result = json.loads(self.recognizer.Result())
                    text = result.get("text", "").strip()

                    # Filter
                    words = text.split()
                    while words and words[0].lower().strip() in self.ignored_words:
                        words.pop(0)
                    while words and words[-1].lower().strip() in self.ignored_words:
                        words.pop()

                    cleaned_text = " ".join(words)
                    peak_rms = max(chunk_rms_buffer) if chunk_rms_buffer else 0.0
                    trust = min(1.0, peak_rms / 10000.0)

                    if cleaned_text and peak_rms > self.min_rms and trust >= self.min_trust:
                        payload = {
                            "ts": int(time.time() * 1000),
                            "text": cleaned_text,
                            "device": self.device_name,
                            "trust": round(trust, 2),
                        }
                        logger.debug(f"TALKING: {cleaned_text} (Trust: {trust:.2f}, RMS: {peak_rms:.1f})")
                        self.stream_publisher.send(msgpack.packb(payload, use_bin_type=True))
                    else:
                        self.recognizer.Reset()

                    chunk_rms_buffer.clear()

            except Exception as error:
                logger.error(f"Stream error: {error}", exc_info=True)
                if self.stream:
                    self.stream.stop()
                    self.stream.close()
                    self.stream = None

        if self.stream:
            self.stream.close()


def main():
    service = VoiceService()
    try:
        service.run()
    except KeyboardInterrupt:
        service.running = False


if __name__ == "__main__":
    main()
