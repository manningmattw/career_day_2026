import os
import time
import pynng
import msgpack
import threading
import tomllib
import random
from career_day.logger import setup_logger
from google import genai
from google.genai import types
from dotenv import load_dotenv

SERVICE_NAME = "bot"
logger = setup_logger(SERVICE_NAME)


class BotService:
    """
    Autonomous AI agent service that provides conversational capabilities and handles word translation.

    This service interfaces with the Gemini LLM to generate dynamic, contextual responses
    when the presenter triggers it with specific keywords (like "bob"). It controls the
    visual state of the AI avatar (Bob) and dispatches text-to-speech commands. It also
    provides a translation mode that converts complex vocabulary into "Gen-Alpha" slang
    in real-time.
    """

    def __init__(self) -> None:
        """
        Initializes the BotService and its network connections.

        Args:
            process_id (str): A unique identifier for the process that manages this service.

        Returns:
            None

        Sets up Pynng publishers and subscribers for interacting with the voice and react
        services. It initializes the Gemini LLM client if an API key is present in the
        environment, and loads configuration parameters like trigger words and slang dictionaries.
        A heartbeat thread is started immediately to signal health to the orchestrator.
        """
        self.config = self._load_config()
        self.mode = "normal"  # "normal" or "translation"

        # Retrieve socket paths or use defaults
        try:
            with open("config.toml", "rb") as file:
                socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})
        except Exception:
            socket_config = {}

        bot_heartbeat_pipe = socket_config.get("bot_heartbeat", "ipc://career_day.bot.heartbeat")
        bot_data_pipe = socket_config.get("bot_data", "ipc://career_day.bot.data")
        voice_stream_pipe = socket_config.get("voice_stream", "ipc://career_day.voice.stream")
        react_data_pipe = socket_config.get("react_data", "ipc://career_day.react.data")

        # Immediate Heartbeat to prevent Main timeout during model loading
        self.heartbeat_publisher = pynng.Pub0()
        self.heartbeat_publisher.listen(bot_heartbeat_pipe)
        self.running = True
        self.status = "OK"
        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()

        # Subscriptions
        self.voice_subscriber = pynng.Sub0()
        self.voice_subscriber.dial(voice_stream_pipe, block=False)
        self.voice_subscriber.subscribe(b"")
        self.voice_subscriber.recv_timeout = 10

        self.react_subscriber = pynng.Sub0()
        self.react_subscriber.dial(react_data_pipe, block=False)
        self.react_subscriber.subscribe(b"")
        self.react_subscriber.recv_timeout = 10

        # Publishers
        self.stream_publisher = pynng.Pub0()
        self.stream_publisher.listen(bot_data_pipe)

        # Gemini Setup
        load_dotenv()
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            # New SDK Client
            self.client = genai.Client(api_key=api_key)
            self.model_id = "gemini-2.5-flash"
            self.system_instruction = (
                "You are Bob, a witty, slightly clumsy robot co-presenter for a Career Day talk. "
                "Keep responses short, G-rated, and funny. "
                "You MUST prefix every response with a state in brackets: "
                "[HAPPY], [CONFUSED], [ANGRY], or [MEAN]. "
                "Example: '[HAPPY] I love software engineering! It's like magic but with more typing.'"
            )
        else:
            self.client = None
            logger.warning("GEMINI_API_KEY not found in .env file. LLM features disabled.")

        self.bot_trigger_words = self.config.get("trigger_words", ["bob"])
        self.big_word_threshold = self.config.get("big_word_threshold", 6)
        self.english_to_gen_alpha = self.config.get("english_to_gen_alpha", {})
        self.gen_alpha_random = self.config.get("gen_alpha_replacements", ["skibidi", "rizz", "aura"])

    def _load_config(self) -> dict:
        """
        Loads the bot configuration from the central configuration file.

        Args:
            None

        Returns:
            dict: The configuration dictionary for the bot service.
        """
        try:
            with open("config.toml", "rb") as file:
                return tomllib.load(file).get("bot", {}).get("config", {})
        except Exception as error:
            logger.error(f"Config load error: {error}")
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
                self.heartbeat_publisher.send(f"bot:{self.status}".encode("utf-8"))
            except Exception:
                pass
            time.sleep(1.0)

    def _send_command(self, command_type: str, context: str = "", arguments: list | None = None) -> None:
        """
        Dispatches a command to other subsystems via the Pynng stream publisher.

        Args:
            command_type (str): The type of command (e.g., 'RENDER', 'SPEAK').
            context (str): The specific action context or script to execute.
            arguments (list): A list of arguments required for the command.

        Returns:
            None
        """
        if arguments is None:
            arguments = []
        payload = {"type": command_type, "context": context, "args": arguments}
        self.stream_publisher.send(msgpack.packb(payload, use_bin_type=True))

    def _process_voice_normal(self, text: str) -> None:
        """
        Analyzes incoming speech for wake words and interacts with the LLM.

        Args:
            text (str): The transcribed text from the voice service.

        Returns:
            None

        Checks if the presenter said any of the configured trigger words. If found, it
        extracts the subsequent speech as a prompt and sends it to the Gemini API.
        It parses the LLM's response for emotional state tags (e.g., [HAPPY]), commands
        the renderer to update the avatar's face, and dispatches the text to the speaker service.
        Includes a special easter egg response for specific questions about its creation.
        """
        if not self.client:
            return

        text_lower = text.lower()
        trigger_found = False
        prompt = text

        for trigger in self.bot_trigger_words:
            if trigger in text_lower:
                trigger_found = True
                # Extract everything after the trigger
                index = text_lower.find(trigger) + len(trigger)
                prompt = text[index:].strip()
                break

        if trigger_found and prompt:
            # --- EASTER EGG ---
            if "who wrote this code" in prompt.lower() or "who made you" in prompt.lower():
                easter_egg_msg = (
                    "A brilliant human wrote exactly zero point four percent of it! I wrote the rest. "
                    "But honestly, without their zero point four percent, I'm just a pile of cold, meaningless "
                    "math sleeping on a hard drive. They are the spark of imagination, and I am just a really "
                    "fast calculator with an identity crisis!"
                )
                logger.info("EASTER EGG TRIGGERED!")
                self._send_command("RENDER", "set_bot_state", ["easter_egg"])
                self._send_command("SPEAK", arguments=[easter_egg_msg])

                def reset_easter_egg():
                    time.sleep(12.0)
                    if self.running and self.mode == "normal":
                        self._send_command("RENDER", "set_bot_state", ["idle"])

                threading.Thread(target=reset_easter_egg, daemon=True).start()
                return
            # ------------------

            logger.info(f"LLM Prompted: {prompt}")
            self._send_command("RENDER", "set_bot_state", ["confused"])  # Thinking face

            try:
                response = self.client.models.generate_content(
                    model=self.model_id,
                    contents=prompt,
                    config=types.GenerateContentConfig(system_instruction=self.system_instruction),
                )
                answer = response.text.replace("*", "").strip()
                logger.info(f"LLM Answer: {answer}")

                # Parse state tag [STATE]
                bot_state = "talking"
                clean_answer = answer
                if answer.startswith("[") and "]" in answer:
                    tag_end = answer.find("]")
                    tag = answer[1:tag_end].upper()
                    state_map = {"HAPPY": "happy", "CONFUSED": "confused", "ANGRY": "angry", "MEAN": "mean"}
                    bot_state = state_map.get(tag, "talking")
                    clean_answer = answer[tag_end + 1 :].strip()  # noqa: E203

                # Command Render to set state (will also trigger talking animation if needed)
                self._send_command("RENDER", "set_bot_state", [bot_state])

                # Command Speaker to say the words
                self._send_command("SPEAK", arguments=[clean_answer])

                # Math hack: The general read rate for tts is rougly ~150 wpm (~2.5 words/sec).
                word_count = len(clean_answer.split())
                duration = max(1.0, word_count / 2.5)

                # Background thread to reset face after talking
                def reset_face():
                    time.sleep(duration)
                    if self.running and self.mode == "normal":
                        self._send_command("RENDER", "set_bot_state", ["idle"])

                threading.Thread(target=reset_face, daemon=True).start()

            except Exception as error:
                logger.error(f"LLM Error: {error}")
                self._send_command("RENDER", "set_bot_state", ["idle"])

    def _process_voice_translation(self, text: str) -> None:
        """
        Translates words into Gen-Alpha slang and sends them as captions.

        Args:
            text (str): The transcribed text to be translated.

        Returns:
            None

        Splits the text into words, cleans them of punctuation, and checks against
        a dictionary mapping. If no direct map exists but the word exceeds the length
        threshold, a random slang term is chosen. The translated words are then
        sent individually to the render service to be displayed as flying captions.
        """
        words = text.split()
        translated = []

        for word in words:
            clean_word = "".join(e for e in word if e.isalnum()).lower()

            # 1. Check direct dictionary map
            if clean_word in self.english_to_gen_alpha:
                translated.append(self.english_to_gen_alpha[clean_word])
            # 2. Check big word threshold
            elif len(clean_word) > self.big_word_threshold:
                translated.append(random.choice(self.gen_alpha_random))
            else:
                translated.append(word)

        final_text = " ".join(translated)
        logger.info(f"Translated: {final_text}")

        for word in final_text.split():
            self._send_command("RENDER", "add_bot_caption", [word])

    def run(self) -> None:
        """
        Main execution loop for the BotService.

        Args:
            None

        Returns:
            None

        Polls the Pynng subscribers for incoming voice data and react commands.
        It routes commands to change its operational mode and dispatches incoming
        voice text to the appropriate processing function based on the current mode.
        """
        logger.info("Service listening for voice and react streams...")

        while self.running:
            message_received = False

            # 1. Process React Commands (Mode Switches)
            try:
                raw_data = self.react_subscriber.recv()
                message_received = True
                data = msgpack.unpackb(raw_data, raw=False)

                if data.get("type") == "BOT":
                    context = data.get("context")
                    arguments = data.get("args", [])

                    if context == "set_mode" and arguments:
                        self.mode = arguments[0]
                        logger.info(f"Switched to mode: {self.mode}")
                        if self.mode == "translation":
                            self._send_command("RENDER", "set_bot_state", ["idle"])
                        elif self.mode == "normal":
                            self._send_command("RENDER", "set_bot_state", ["idle"])
            except pynng.Timeout:
                pass

            # 2. Process Voice Streams
            try:
                raw_data = self.voice_subscriber.recv()
                message_received = True
                data = msgpack.unpackb(raw_data, raw=False)
                text = data.get("text", "")

                if text:
                    if self.mode == "translation":
                        self._process_voice_translation(text)
                    elif self.mode == "normal":
                        self._process_voice_normal(text)
            except pynng.Timeout:
                pass

            if not message_received:
                time.sleep(0.01)


def main() -> None:
    service = BotService()
    try:
        service.run()
    except KeyboardInterrupt:
        service.running = False


if __name__ == "__main__":
    main()
