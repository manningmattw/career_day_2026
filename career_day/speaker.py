import os
import time
import pynng
import msgpack
import threading
import pygame
import edge_tts
import io
import asyncio
import tomllib
import queue
from career_day.logger import setup_logger

SERVICE_NAME = "speaker"
logger = setup_logger(SERVICE_NAME)


class SpeakerService:
    """
    Audio output service responsible for Text-To-Speech (TTS) and sound effect playback.

    This service listens for commands from the React and Bot services. It uses a thread-safe
    queue to sequence audio playback, ensuring that TTS and sound effects do not overlap
    and play cleanly one after another.
    """

    def __init__(self) -> None:
        """
        Initializes the SpeakerService and its network/hardware connections.

        Args:
            None

        Returns:
            None

        Sets up Pynng subscribers to listen for audio commands. It initializes the Pygame
        mixer for MP3 playback and the edge_tts for natural text to speech rendering (requires
        internet connection). Starts background threads for heartbeats and audio sequencing.
        """
        try:
            with open("config.toml", "rb") as file:
                socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})
        except Exception:
            socket_config = {}

        react_data_pipe = socket_config.get("react_data", "ipc://career_day.react.data")
        bot_data_pipe = socket_config.get("bot_data", "ipc://career_day.bot.data")
        speaker_heartbeat_pipe = socket_config.get("speaker_heartbeat", "ipc://career_day.speaker.heartbeat")

        self.react_subscriber = pynng.Sub0()
        self.react_subscriber.recv_buffer_size = 10  # Drop old commands
        self.react_subscriber.dial(react_data_pipe, block=False)
        self.react_subscriber.subscribe(b"")
        self.react_subscriber.recv_timeout = 5

        self.bot_subscriber = pynng.Sub0()
        self.bot_subscriber.dial(bot_data_pipe, block=False)
        self.bot_subscriber.subscribe(b"")
        self.bot_subscriber.recv_timeout = 5

        self.heartbeat_publisher = pynng.Pub0()
        self.heartbeat_publisher.listen(speaker_heartbeat_pipe)

        self.running = True
        self.status = "OK"
        self.task_queue = queue.Queue()

        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()

        # Load Config
        self.config = self._load_config()

        # Audio thread to prevent blocking Pynng
        self.audio_thread = threading.Thread(target=self._audio_worker, daemon=True)
        self.audio_thread.start()

    def _load_config(self) -> dict:
        """
        Loads the speaker configuration from the central configuration file.

        Args:
            None

        Returns:
            dict: The configuration dictionary for the speaker service.
        """
        try:
            with open("config.toml", "rb") as file:
                return tomllib.load(file).get("speaker", {})
        except Exception as error:
            logger.error(f"Config load error: {error}", exc_info=True)
            return {}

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
                self.heartbeat_publisher.send(f"speaker:{self.status}".encode("utf-8"))
            except Exception:
                pass
            time.sleep(1.0)

    async def _speak(self, text: str, voice_name: str, rate: str, volume: str) -> None:
        tts_stream = edge_tts.Communicate(text, voice_name, rate=rate, volume=volume)

        speech = b""
        async for chunk in tts_stream.stream():
            if chunk["type"] == "audio":
                speech += chunk["data"]

        audio_file = io.BytesIO(speech)
        pygame.mixer.music.load(audio_file)
        pygame.mixer.music.play()

        while pygame.mixer.music.get_busy():
            await asyncio.sleep(0.1)

    def _audio_worker(self) -> None:
        """
        Background worker that sequences and plays audio tasks.

        Args:
            None

        Returns:
            None

        Continuously polls the thread-safe task queue. Depending on the task type,
        it either invokes the TTS engine to synthesize speech or the Pygame mixer
        to play an MP3 file. It blocks until the current audio is finished playing
        before moving on to the next task to prevent overlapping audio output.
        """
        # Engine Init MUST happen in this thread for reliability
        pygame.mixer.init()

        speaker_config = self.config.get("config", {})
        voice_name = speaker_config.get("voice_name", "en-US-EricNeural")
        rate = speaker_config.get("speech_rate", "+0%")
        volume = speaker_config.get("speech_volume", "+0%")

        while self.running:
            try:
                if (task := self.task_queue.get(timeout=0.5)) is None:
                    break

                task_type, arguments = task

                if task_type == "SPEAK":
                    text = arguments[0]
                    logger.debug(f"Saying: {text}")
                    asyncio.run(self._speak(text, voice_name, rate, volume))

                elif task_type == "SOUND":
                    path = arguments[0]

                    # Resolve ID if it exists in objects
                    objects = self.config.get("objects", {})
                    if path in objects:
                        path = objects[path].get("file", path)

                    if os.path.exists(path):
                        logger.debug(f"Playing: {path}")
                        pygame.mixer.music.load(path)
                        pygame.mixer.music.play()
                        while pygame.mixer.music.get_busy() and self.running:
                            time.sleep(0.1)
                    else:
                        logger.warning(f"Failed to play sound. File not found: {path}")
            except queue.Empty:
                pass
            except Exception as error:
                logger.error(f"Audio worker error: {error}", exc_info=True)
                pass

    def run(self) -> None:
        """
        Main execution loop for the SpeakerService.

        Args:
            None

        Returns:
            None

        Polls the Pynng subscribers for incoming commands. When a valid SPEAK or SOUND
        command is received, it extracts the arguments and places the request into the
        audio task queue for the background worker to process.
        """
        logger.info("Service listening for commands...")

        while self.running:
            message_received = False
            for subscriber in [self.react_subscriber, self.bot_subscriber]:
                try:
                    raw_data = subscriber.recv()
                    message_received = True
                    data = msgpack.unpackb(raw_data, raw=False)

                    message_type = data.get("type")
                    if message_type in ["SPEAK", "SOUND"]:
                        self.task_queue.put((message_type, data.get("args", [])))
                except pynng.Timeout:
                    pass

            if not message_received:
                time.sleep(0.01)


def main():
    service = SpeakerService()
    try:
        service.run()
    except KeyboardInterrupt:
        service.running = False


if __name__ == "__main__":
    main()
