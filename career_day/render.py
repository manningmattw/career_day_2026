import os
import time
import pynng
import msgpack
import threading
import pygame
import tomllib
from career_day.logger import setup_logger

SERVICE_NAME = "render"
logger = setup_logger(SERVICE_NAME)


class RenderService:
    """
    Visual output service responsible for drawing the Augmented Reality (AR) overlay.

    This service receives high-frequency pose data from the video service, parsed voice
    commands (for captions), and control commands from the React and Bot services. It
    uses PyGame to render a composite visual layer including backgrounds, floating UI
    elements (captions, text blocks), an animated AI avatar, and interactive tracking
    visualizations (skeleton and spotlight) anchored to the user's physical body.
    """

    def __init__(self) -> None:
        """
        Initializes the RenderService, PyGame display, and Pynng network connections.

        Args:
            None

        Returns:
            None

        Sets up the necessary Pynng subscribers to listen for video frames, react triggers,
        voice transcriptions (for captions), and bot commands. It initializes the PyGame
        engine, parses the resolution from the TOML configuration, and creates the main
        drawing surface. It also preloads the required fonts and initializes the state
        variables for the various visual layers.
        """
        self.config_path = "config.toml"
        self.last_config_modify_time = 0
        self.config = self._load_config()

        try:
            with open("config.toml", "rb") as file:
                socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})
        except Exception:
            socket_config = {}

        video_stream_pipe = socket_config.get("video_stream", "ipc://career_day.video.stream")
        react_data_pipe = socket_config.get("react_data", "ipc://career_day.react.data")
        voice_stream_pipe = socket_config.get("voice_stream", "ipc://career_day.voice.stream")
        bot_data_pipe = socket_config.get("bot_data", "ipc://career_day.bot.data")
        render_heartbeat_pipe = socket_config.get("render_heartbeat", "ipc://career_day.render.heartbeat")

        # Subscriptions
        self.video_subscriber = pynng.Sub0()
        self.video_subscriber.recv_buffer_size = 1  # Only keep newest frame
        self.video_subscriber.dial(video_stream_pipe, block=False)
        self.video_subscriber.subscribe(b"")
        self.video_subscriber.recv_timeout = 5

        self.react_subscriber = pynng.Sub0()
        self.react_subscriber.dial(react_data_pipe, block=False)
        self.react_subscriber.subscribe(b"")
        self.react_subscriber.recv_timeout = 5

        # Voice subscription for captions
        self.voice_subscriber = pynng.Sub0()
        self.voice_subscriber.recv_buffer_size = 10
        self.voice_subscriber.dial(voice_stream_pipe, block=False)
        self.voice_subscriber.subscribe(b"")
        self.voice_subscriber.recv_timeout = 5

        # Bot subscription
        self.bot_subscriber = pynng.Sub0()
        self.bot_subscriber.dial(bot_data_pipe, block=False)
        self.bot_subscriber.subscribe(b"")
        self.bot_subscriber.recv_timeout = 5

        # Publishers
        self.heartbeat_publisher = pynng.Pub0()
        self.heartbeat_publisher.listen(render_heartbeat_pipe)

        self.running = True
        self.status = "OK"

        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()

        # Supress pygame hello message
        os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "hide"
        pygame.init()
        resolution_string = self.config.get("config", {}).get("resolution", "1920x1080")
        parsed_width, parsed_height = map(int, resolution_string.split("x"))
        self.width = parsed_width
        self.height = parsed_height

        # Start windowed by default, allow F11 to toggle
        self.screen = pygame.display.set_mode((self.width, self.height), pygame.HWSURFACE | pygame.DOUBLEBUF)
        pygame.display.set_caption("Career Day 2026: AR Output")
        self.clock = pygame.time.Clock()
        self.is_fullscreen = False

        self.current_landmarks = None
        self.show_skeleton = False  # Force off unless explicitly triggered

        self._apply_config_vars()

        # Action Scripts State
        self.current_setting_image = None
        self.current_pay_image = None
        self.current_shirt_image = None
        self.current_text_block = None

        # Connectivity State
        self.mic_connected = False

        # Bob State
        self.bot_state = "hidden"  # hidden, idle, talking, confused, angry, mean
        self.bot_animation_frame = 0

        self.image_cache = {}

        self.show_captions = False
        self.active_captions = []
        self.calibration_mode = False
        try:
            self.caption_font = pygame.font.SysFont("Ubuntu Mono", 64, bold=True)
        except Exception:
            self.caption_font = pygame.font.SysFont("monospace", 64, bold=True)

        # Command Registry
        self.command_registry = {
            "show_skeleton": self._script_show_skeleton,
            "hide_skeleton": self._script_hide_skeleton,
            "show_spotlight": self._script_show_spotlight,
            "hide_spotlight": self._script_hide_spotlight,
            "captions_on": self._script_captions_on,
            "captions_off": self._script_captions_off,
            "calibration_on": self._script_calibration_on,
            "calibration_off": self._script_calibration_off,
            "show_setting": self._script_show_setting,
            "clear_setting": self._script_clear_setting,
            "show_pay": self._script_show_pay,
            "clear_pay": self._script_clear_pay,
            "clear_images": self._script_clear_images,
            "show_text": self._script_show_text,
            "clear_text": self._script_clear_text,
            "set_bot_state": self._script_set_bot_state,
            "add_bot_caption": self._script_add_bot_caption,
            "clear_mic_warning": self._script_clear_mic_warning,
        }

        # Pose connections
        self.pose_connections = [
            (11, 12),
            (11, 13),
            (13, 15),
            (12, 14),
            (14, 16),
            (11, 23),
            (12, 24),
            (23, 24),
            (23, 25),
            (25, 27),
            (24, 26),
            (26, 28),
        ]

    def _parse_rgb(self, rgb_string: str) -> tuple[int, int, int]:
        """
        Parses a string representation of an RGB color into a tuple of integers.

        Args:
            rgb_string (str): The color string formatted as '(R, G, B)'.

        Returns:
            tuple[int, int, int]: A tuple containing the Red, Green, and Blue integer values.
        """
        try:
            cleaned_string = rgb_string.replace("(", "").replace(")", "").replace(" ", "")
            return tuple(map(int, cleaned_string.split(",")))
        except Exception:
            return (253, 246, 227)

    def _apply_config_vars(self) -> None:
        """
        Applies runtime configuration variables extracted from the TOML settings.

        Args:
            None

        Returns:
            None

        Updates the internal state variables governing the visual appearance,
        such as whether to draw the spotlight by default and the chosen spotlight color.
        """
        spotlight_config = self.config.get("config", {}).get("human", {}).get("spotlight", {})
        self.show_spotlight = spotlight_config.get("show_spotlight", True)

        # Find default color in the list
        default_color_name = spotlight_config.get("default_color", "Solarized Light")
        colors = spotlight_config.get("colors", [])
        self.current_color = (253, 246, 227)
        for color_config in colors:
            if color_config.get("name") == default_color_name:
                self.current_color = self._parse_rgb(color_config.get("rgb", "(253, 246, 227)"))
                break

    def _load_config(self) -> dict:
        """
        Loads the rendering configuration from the central configuration file.

        Args:
            None

        Returns:
            dict: The configuration dictionary mapping for the render service.
        """
        try:
            if os.path.exists(self.config_path):
                self.last_config_modify_time = os.path.getmtime(self.config_path)
                with open(self.config_path, "rb") as config_file:
                    return tomllib.load(config_file).get("render", {})
        except Exception as error:
            logger.error(f"Config load error: {error}", exc_info=True)
        return {}

    def _check_config_reload(self) -> None:
        """
        Checks if the configuration file has been modified and live-reloads it.

        Args:
            None

        Returns:
            None

        This method allows adjusting visual parameters (like colors or text styles)
        during a live presentation without requiring a full restart of the system.
        """
        try:
            if os.path.exists(self.config_path):
                modify_time = os.path.getmtime(self.config_path)
                if modify_time > self.last_config_modify_time:
                    logger.debug("Config file change detected. Reloading...")
                    self.config = self._load_config()
                    self._apply_config_vars()
        except Exception:
            pass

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
                self.heartbeat_publisher.send(f"render:{self.status}".encode("utf-8"))
            except Exception:
                pass
            time.sleep(1.0)

    # --- Action Scripts ---

    def _script_show_skeleton(self) -> None:
        """Turns on the drawing of the debug skeleton."""
        self.show_skeleton = True
        logger.debug("Script: Skeleton ON")

    def _script_hide_skeleton(self) -> None:
        """Turns off the drawing of the debug skeleton."""
        self.show_skeleton = False
        logger.debug("Script: Skeleton OFF")

    def _script_show_spotlight(self) -> None:
        """Turns on the drawing of the body-anchored spotlight."""
        self.show_spotlight = True
        logger.debug("Script: Spotlight ON")

    def _script_hide_spotlight(self) -> None:
        """Turns off the drawing of the body-anchored spotlight."""
        self.show_spotlight = False
        logger.debug("Script: Spotlight OFF")

    def _script_captions_on(self) -> None:
        """Enables the rendering of floating speech captions."""
        self.show_captions = True
        logger.debug("Script: Captions ON")

    def _script_captions_off(self) -> None:
        """Disables the rendering of floating speech captions and clears active ones."""
        self.show_captions = False
        self.active_captions.clear()
        logger.debug("Script: Captions OFF")

    def _script_calibration_on(self) -> None:
        """Activates calibration mode, drawing pink corner squares to align the projector."""
        self.calibration_mode = True
        logger.debug("Script: Calibration ON")

    def _script_calibration_off(self) -> None:
        """Deactivates calibration mode, restoring normal AR rendering."""
        self.calibration_mode = False
        logger.debug("Script: Calibration OFF")

    def _script_clear_mic_warning(self) -> None:
        """Removes the microphone disconnected warning icon."""
        self.mic_connected = True
        logger.debug("Script: Clear Mic Warning")

    def _script_auto_resolution(self) -> None:
        """
        Detects the native display resolution and resizes the PyGame window accordingly.

        Args:
            None

        Returns:
            None
        """
        info = pygame.display.Info()
        self.width = info.current_w
        self.height = info.current_h
        logger.debug(f"Script: Auto-Resolution detected {self.width}x{self.height}")
        flags = pygame.HWSURFACE | pygame.DOUBLEBUF
        if self.is_fullscreen:
            flags |= pygame.FULLSCREEN
        self.screen = pygame.display.set_mode((self.width, self.height), flags)

    def _load_image(self, path: str, silent_fail: bool = False) -> pygame.Surface | None:
        """
        Loads an image from the filesystem, caching it for future use.

        Args:
            path (str): The file path to the image.
            silent_fail (bool, optional): If True, suppresses error logs on failure. Defaults to False.

        Returns:
            pygame.Surface | None: The loaded image surface, or None if it failed to load.
        """
        if path not in self.image_cache:
            if not os.path.exists(path):
                if not silent_fail:
                    logger.warning(f"Image not found: {path}")
                return None
            try:
                loaded_image = pygame.image.load(path).convert_alpha()
                self.image_cache[path] = loaded_image
            except Exception as error:
                logger.error(f"Failed to load image {path}: {error}", exc_info=True)
                return None
        return self.image_cache[path]

    def _script_show_setting(self, name_or_id: str) -> None:
        """
        Loads and displays a background setting and its associated presenter outfit.

        Args:
            name_or_id (str): The logical ID of the setting or a direct base name.

        Returns:
            None
        """
        self._script_clear_images()

        # Resolve ID if it exists in objects
        objects = self.config.get("objects", {})
        if name_or_id in objects:
            setting_path = objects[name_or_id].get("file")
            # For settings, shirt is usually paired
            shirt_id = f"shirt__{name_or_id}"
            shirt_path = objects.get(shirt_id, {}).get("file", f"career_day/assets/image/shirt__{name_or_id}.png")
        else:
            setting_path = f"career_day/assets/image/setting__{name_or_id}.png"
            shirt_path = f"career_day/assets/image/shirt__{name_or_id}.png"

        self.current_setting_image = self._load_image(setting_path)
        self.current_shirt_image = self._load_image(shirt_path)
        logger.debug(f"Script: Show Setting and Outfit {name_or_id}")

    def _script_clear_setting(self) -> None:
        """Removes the currently displayed background setting."""
        self.current_setting_image = None
        logger.debug("Script: Clear Setting")

    def _script_show_pay(self, name_or_id: str) -> None:
        """
        Loads and displays a graphic related to compensation or job statistics.

        Args:
            name_or_id (str): The logical ID or base name of the pay graphic.

        Returns:
            None
        """
        # Resolve ID if it exists in objects
        objects = self.config.get("objects", {})
        if name_or_id in objects:
            path = objects[name_or_id].get("file")
        else:
            path = f"career_day/assets/image/pay__{name_or_id}.png"

        self.current_pay_image = self._load_image(path)
        logger.debug(f"Script: Show Pay {name_or_id}")

    def _script_clear_pay(self) -> None:
        """Removes the currently displayed pay graphic."""
        self.current_pay_image = None
        logger.info("Script: Clear Pay")

    def _script_clear_images(self) -> None:
        """Clears all currently active static image overlays (setting, pay, shirt)."""
        self.current_setting_image = None
        self.current_pay_image = None
        self.current_shirt_image = None
        logger.info("Script: Clear Images")

    def _script_show_text(self, config_dictionary: dict | None = None) -> None:
        """
        Displays a floating block of text on the screen.

        Args:
            config_dictionary (dict, optional): Dictionary containing 'text', 'size', 'color', and 'font'.

        Returns:
            None
        """
        if config_dictionary is None:
            config_dictionary = {}
        self.current_text_block = config_dictionary
        logger.debug("Script: Show Text")

    def _script_clear_text(self) -> None:
        """Removes the currently displayed text block."""
        self.current_text_block = None
        logger.debug("Script: Clear Text")

    def _draw_text_block(self) -> None:
        """
        Handles the rendering and word-wrapping of the active text block.

        Args:
            None

        Returns:
            None

        Extracts the configuration for the current text block, splits the text into words,
        calculates line breaks based on the available screen width, and blits the resulting
        text surfaces to the main screen.
        """
        if not self.current_text_block:
            return

        text = self.current_text_block.get("text", "")
        if not text:
            return

        # Configuration options with defaults
        size = self.current_text_block.get("size", 48)
        color = self.current_text_block.get("color", [255, 255, 255])
        font_name = self.current_text_block.get("font", "monospace")

        try:
            font = pygame.font.SysFont(font_name, size, bold=True)
        except Exception:
            font = pygame.font.SysFont("monospace", size, bold=True)

        target_width = self.width // 3
        # In a 1080x1080 equivalent space, target_height is same as target_width
        target_height = target_width
        x_position = self.width - target_width - 50
        y_position = (self.height - target_height) // 2

        # Simple word wrap
        words = text.split(" ")
        lines = []
        current_line = []
        for word in words:
            test_line = current_line + [word]
            test_surface = font.render(" ".join(test_line), True, color)
            if test_surface.get_width() > target_width:
                if not current_line:  # word is longer than line
                    lines.append([word])
                else:
                    lines.append(current_line)
                    current_line = [word]
            else:
                current_line = test_line
        if current_line:
            lines.append(current_line)

        # Render lines centered vertically in the box
        total_height = len(lines) * font.get_linesize()
        current_y_position = y_position + (target_height - total_height) // 2

        for line in lines:
            line_surface = font.render(" ".join(line), True, color)
            # Center horizontally in the box
            line_x_position = x_position + (target_width - line_surface.get_width()) // 2
            self.screen.blit(line_surface, (line_x_position, current_y_position))
            current_y_position += font.get_linesize()

    def _script_set_bot_state(self, state: str) -> None:
        """
        Updates the emotional/animation state of the AI avatar (Bob).

        Args:
            state (str): The desired state (e.g., 'idle', 'talking', 'happy', 'easter_egg').

        Returns:
            None
        """
        self.bot_state = state

    def _script_add_bot_caption(self, text: str) -> None:
        """
        Proxy method to add a new flying caption word to the screen.

        Args:
            text (str): The word to display.

        Returns:
            None
        """
        self._add_caption(text)

    def _add_caption(self, text: str) -> None:
        """
        Creates and positions a new CaptionWord object for rendering.

        Args:
            text (str): The text content of the caption.

        Returns:
            None

        Spawns a new caption element on the right side of the screen. If other captions
        are already active, it ensures the new caption spawns a safe distance behind
        the preceding one to prevent visual overlap.
        """

        class CaptionWord:
            def __init__(self, text_string, font, x_position, y_position):
                self.surface = font.render(text_string, True, (255, 255, 255))
                self.rect = self.surface.get_rect(topleft=(x_position, y_position))
                self.speed = 10

            def update(self):
                self.rect.x -= self.speed

        new_word = CaptionWord(text, self.caption_font, self.width, 50)
        if self.active_captions:
            last_word = self.active_captions[-1]
            if new_word.rect.left < last_word.rect.right + 30:
                new_word.rect.left = last_word.rect.right + 30
        self.active_captions.append(new_word)

    # ----------------------

    def _handle_react_command(self, payload: dict) -> None:
        """
        Routes incoming 'RENDER' commands to the appropriate script functions.

        Args:
            payload (dict): The unpacked MessagePack dictionary containing command data.

        Returns:
            None

        Checks the payload type, and if it targets the renderer, it looks up the
        requested context in the command registry and executes the bound function.
        """
        if payload.get("type") == "RENDER":
            # Context maps directly to the registry keys now
            context = payload.get("context")
            arguments = payload.get("args", [])

            if context in self.command_registry:
                self.command_registry[context](*arguments)
            else:
                logger.warning(f"Unknown render command script: {context}")

    def run(self) -> None:
        """
        Main execution loop for the RenderService.

        Args:
            None

        Returns:
            None

        Continuously processes incoming Pynng events from the video, voice, react, and bot
        subsystems. It handles window events (like closing or toggling fullscreen), manages
        live configuration reloads, and calls the various drawing routines (bot, human, captions)
        at a locked framerate of 30 FPS.
        """
        logger.info("Starting display loop...")

        # Live reload check and Auto-Resolution
        if self.config.get("config", {}).get("resolution") == "auto":
            self._script_auto_resolution()

        while self.running:
            self._check_config_reload()

            for event in pygame.event.get():
                if event.type == pygame.QUIT or (event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE):
                    self.running = False
                elif event.type == pygame.KEYDOWN and event.key == pygame.K_F11:
                    self.is_fullscreen = not self.is_fullscreen
                    flags = pygame.HWSURFACE | pygame.DOUBLEBUF
                    if self.is_fullscreen:
                        flags |= pygame.FULLSCREEN
                    self.screen = pygame.display.set_mode((self.width, self.height), flags)

            # Drain Pynng Sockets
            # 1. Video
            try:
                raw_data = self.video_subscriber.recv()
                data = msgpack.unpackb(raw_data, raw=False)
                self.current_landmarks = data.get("landmarks")
            except pynng.Timeout:
                pass

            # 2. React
            try:
                while True:
                    raw_data = self.react_subscriber.recv()
                    data = msgpack.unpackb(raw_data, raw=False)
                    self._handle_react_command(data)
            except pynng.Timeout:
                pass

            # 3. Voice (for captions)
            try:
                while True:
                    raw_data = self.voice_subscriber.recv()
                    data = msgpack.unpackb(raw_data, raw=False)
                    if self.show_captions:
                        text = data.get("text", "")
                        if text:
                            for word in text.split():
                                self._add_caption(word)
            except pynng.Timeout:
                pass

            # Draw
            self.screen.fill((0, 0, 0))

            if self.calibration_mode:
                # 4 Bright Pink Squares in absolute corners
                pink_color = (255, 0, 255)
                square_size = 20
                pygame.draw.rect(self.screen, pink_color, (0, 0, square_size, square_size))  # Top Left
                pygame.draw.rect(
                    self.screen, pink_color, (self.width - square_size, 0, square_size, square_size)
                )  # Top Right
                pygame.draw.rect(
                    self.screen, pink_color, (0, self.height - square_size, square_size, square_size)
                )  # Bottom Left
                pygame.draw.rect(
                    self.screen,
                    pink_color,
                    (self.width - square_size, self.height - square_size, square_size, square_size),
                )  # Bottom Right
            else:
                # Layer 0.1: Setting (Background)
                if self.current_setting_image:
                    scaled_background = pygame.transform.scale(self.current_setting_image, (self.width, self.height))
                    self.screen.blit(scaled_background, (0, 0))

                # Layer 0.5: Pay Graphic (Right Side)
                if self.current_pay_image:
                    image_width, image_height = self.current_pay_image.get_size()
                    target_width = self.width // 3
                    target_height = int(image_height * (target_width / image_width))
                    scaled_pay = pygame.transform.smoothscale(self.current_pay_image, (target_width, target_height))
                    x_position = self.width - target_width - 50
                    y_position = (self.height - target_height) // 2
                    self.screen.blit(scaled_pay, (x_position, y_position))

                if self.current_text_block:
                    self._draw_text_block()

                if self.current_landmarks:
                    self._draw_human()

                if self.show_captions:
                    for caption_word in self.active_captions:
                        caption_word.update()
                        self.screen.blit(caption_word.surface, caption_word.rect)
                    self.active_captions = [word for word in self.active_captions if word.rect.right > 0]

                self._draw_bot()

                if not self.mic_connected:
                    self._draw_mic_warning()

            pygame.display.flip()
            self.clock.tick(30)  # Lock to 30fps

    def _draw_mic_warning(self) -> None:
        """
        Renders a microphone disconnected warning icon at the top left.

        Args:
            None

        Returns:
            None
        """
        path = "career_day/assets/image/microphone-not-connected.png"
        loaded_image = self._load_image(path, silent_fail=True)
        if loaded_image:
            image_width, image_height = loaded_image.get_size()
            target_height = 100
            target_width = int(image_width * (target_height / image_height))
            scaled_image = pygame.transform.smoothscale(loaded_image, (target_width, target_height))
            self.screen.blit(scaled_image, (20, 20))

    def _draw_bot(self) -> None:
        """
        Renders the AI avatar (Bob) onto the screen.

        Args:
            None

        Returns:
            None

        Determines the correct sprite to draw based on the current `bot_state`.
        If the bot is talking, it randomly toggles through mouth animation frames
        to simulate speech. It also includes an 'easter_egg' mode that applies
        a shifting rainbow hue over the sprite.
        """
        if self.bot_state == "hidden":
            return

        import random

        # Primary state to image mapping per user request
        bot_images = {
            "idle": "bob__happy",
            "happy": "bob__happy",
            "confused": "bob__confused",
            "reacting": "bob__confused",
            "talking": "bob__talking1",
            "responding": "bob__talking1",
            "prank": "bob__mean",
            "mean": "bob__mean",
            "angry": "bob__angry",
            "told_off": "bob__angry",
            "easter_egg": "bob__happy",
        }

        # Determine the base image name
        image_name = bot_images.get(self.bot_state)

        # Fallback for unknown states
        if not image_name:
            image_name = "bob__happy"

        # These states are active when Bob is speaking, so we animate them
        if self.bot_state in ["talking", "responding", "happy", "confused", "angry", "mean", "easter_egg"]:
            # Animate mouth by picking a random frame every 5 frames (~6fps)
            if self.bot_animation_frame % 5 == 0:
                self.current_talking_frame = random.choice(["bob__talking1", "bob__talking2", "bob__talking3"])

            if not hasattr(self, "current_talking_frame"):
                self.current_talking_frame = "bob__talking1"

            if self.bot_state in ["talking", "responding", "easter_egg"]:
                image_name = self.current_talking_frame

        self.bot_animation_frame += 1

        path = f"career_day/assets/image/{image_name}.png"
        loaded_image = self._load_image(path, silent_fail=True)
        if loaded_image:
            image_width, image_height = loaded_image.get_size()
            target_height = int(self.height * 0.4)  # 40% of screen height
            target_width = int(image_width * (target_height / image_height))
            scaled_image = pygame.transform.smoothscale(loaded_image, (target_width, target_height))

            if self.bot_state == "easter_egg":
                import colorsys

                # Hue shifts through the rainbow every 0.5 seconds
                hue = (time.time() * 2.0) % 1.0
                rgb = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
                color = (int(rgb[0] * 255), int(rgb[1] * 255), int(rgb[2] * 255))

                # Multiply the color across the image to tint it while preserving alpha
                tint_surface = pygame.Surface((target_width, target_height), pygame.SRCALPHA)
                tint_surface.fill(color + (255,))
                scaled_image.blit(tint_surface, (0, 0), special_flags=pygame.BLEND_RGBA_MULT)

            x_position = self.width - target_width - 20
            y_position = self.height - target_height - 20
            self.screen.blit(scaled_image, (x_position, y_position))

    def _draw_human(self) -> None:
        """
        Renders the tracking visualization over the presenter's body.

        Args:
            None

        Returns:
            None

        Extracts 3D pose landmarks and translates them to 2D screen coordinates.
        Depending on the configuration, it draws either a simple debug skeleton
        using lines, or a series of stylized, colored ellipses representing a
        'spotlight' that tracks the presenter's torso and arms. Also handles rendering
        the 'shirt' graphic anchored to the shoulders.
        """
        import math

        landmarks = self.current_landmarks

        # Load Config Values
        spotlight_config = self.config.get("config", {}).get("human", {}).get("spotlight", {})
        minimum_width = spotlight_config.get("body_min_width", 300)
        head_x_padding = spotlight_config.get("body_and_head_X_padding", 0.8)
        head_y_padding = spotlight_config.get("body_and_head_Y_padding", 0.4)
        arm_length_padding = spotlight_config.get("arm_length_padding", 0.0)
        arm_width_padding = spotlight_config.get("arm_width_padding", 1.4)

        if self.show_spotlight:
            # Spotlight (Layer 1)
            left_shoulder = landmarks[11]
            right_shoulder = landmarks[12]
            nose = landmarks[0]

            center_x = int(((left_shoulder[0] + right_shoulder[0]) / 2) * self.width)
            eye_y = min(landmarks[1][1], landmarks[4][1])
            head_top_y = (eye_y * self.height) - ((nose[1] - eye_y) * self.height)
            mid_shoulder_y = ((left_shoulder[1] + right_shoulder[1]) / 2) * self.height
            target_top_y = head_top_y - ((mid_shoulder_y - head_top_y) * head_y_padding)
            radius_y = self.height - target_top_y

            shoulder_distance = math.hypot(
                (left_shoulder[0] - right_shoulder[0]) * self.width,
                (left_shoulder[1] - right_shoulder[1]) * self.height,
            )
            target_width = max(minimum_width, int(shoulder_distance * (1.0 + head_x_padding)))

            if target_width > 0 and radius_y > 0:
                rect = (center_x - target_width // 2, self.height - int(radius_y), target_width, int(2 * radius_y))
                pygame.draw.ellipse(self.screen, self.current_color, rect)

            for start_index, end_index in [(11, 13), (13, 15), (12, 14), (14, 16)]:
                start_node = landmarks[start_index]
                end_node = landmarks[end_index]
                if start_node[3] > 0.5 and end_node[3] > 0.5:
                    start_x = int(start_node[0] * self.width)
                    start_y = int(start_node[1] * self.height)
                    end_x = int(end_node[0] * self.width)
                    end_y = int(end_node[1] * self.height)
                    center_x_arm = (start_x + end_x) / 2
                    center_y_arm = (start_y + end_y) / 2
                    arm_length = math.hypot(end_x - start_x, end_y - start_y)
                    arm_angle = math.degrees(math.atan2(-(end_y - start_y), end_x - start_x))
                    arm_width = int(arm_length * (1.0 + arm_length_padding))
                    arm_height = int(30 * (1.0 + arm_width_padding))

                    if arm_width > 0 and arm_height > 0:
                        surface_rect = pygame.Rect(0, 0, arm_width, arm_height)
                        arm_surface = pygame.Surface(surface_rect.size, pygame.SRCALPHA)
                        pygame.draw.ellipse(arm_surface, self.current_color, (0, 0, arm_width, arm_height))
                        rotated_surface = pygame.transform.rotate(arm_surface, arm_angle)
                        new_rect = rotated_surface.get_rect(center=(center_x_arm, center_y_arm))
                        self.screen.blit(rotated_surface, new_rect.topleft)

        # Shirt (Layer 1.5)
        if self.current_shirt_image:
            left_shoulder = landmarks[11]
            right_shoulder = landmarks[12]
            center_x = int(((left_shoulder[0] + right_shoulder[0]) / 2) * self.width)
            center_y_top = int(((left_shoulder[1] + right_shoulder[1]) / 2) * self.height)

            shoulder_distance = math.hypot(
                (left_shoulder[0] - right_shoulder[0]) * self.width,
                (left_shoulder[1] - right_shoulder[1]) * self.height,
            )
            target_width = max(100, int(shoulder_distance * 2.0))

            image_width, image_height = self.current_shirt_image.get_size()
            target_height = int(image_height * (target_width / image_width))

            scaled_shirt = pygame.transform.smoothscale(self.current_shirt_image, (target_width, target_height))
            rect = scaled_shirt.get_rect(midtop=(center_x, center_y_top))
            self.screen.blit(scaled_shirt, rect.topleft)

        # Skeleton (Layer 2)
        if self.show_skeleton:
            for start_index, end_index in self.pose_connections:
                start_node = landmarks[start_index]
                end_node = landmarks[end_index]
                if start_node[3] > 0.5 and end_node[3] > 0.5:
                    start_pos = (int(start_node[0] * self.width), int(start_node[1] * self.height))
                    end_pos = (int(end_node[0] * self.width), int(end_node[1] * self.height))
                    pygame.draw.line(self.screen, (220, 20, 20), start_pos, end_pos, 5)

            for landmark in landmarks:
                if landmark[3] > 0.5:
                    pygame.draw.circle(
                        self.screen, (0, 0, 255), (int(landmark[0] * self.width), int(landmark[1] * self.height)), 6
                    )


def main() -> None:
    """
    Entry point for the render process.

    Args:
        None

    Returns:
        None
    """
    service = RenderService()
    try:
        service.run()
    except KeyboardInterrupt:
        service.running = False


if __name__ == "__main__":
    main()
