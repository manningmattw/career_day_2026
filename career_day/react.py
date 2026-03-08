import time
import pynng
import msgpack
import threading
import tomllib
from career_day.models import TriggerManager, StateEnum, Trigger
from career_day.logger import setup_logger

SERVICE_NAME = "react"
logger = setup_logger(SERVICE_NAME)


class ReactService:
    """
    Central logic service that maps incoming sensory events to system actions.

    This service acts as the 'brain' of the system. It listens for transcribed
    voice events, maintains a sliding window of recent speech history, and evaluates
    this history against a set of predefined triggers managed by the TriggerManager.
    If a trigger's conditions are met, it dispatches the corresponding commands
    to the appropriate output services (render, speaker, bot).
    """

    def __init__(self) -> None:
        """
        Initializes the ReactService and its network connections.

        Args:
            None

        Returns:
            None

        Sets up Pynng subscribers to listen for voice data and publishers to
        dispatch action commands. It also initializes the TriggerManager to handle
        rule evaluation and state, and starts a background heartbeat thread.
        """
        try:
            with open("config.toml", "rb") as file:
                socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})
        except Exception:
            socket_config = {}

        voice_stream_pipe = socket_config.get("voice_stream", "ipc://career_day.voice.stream")
        react_data_pipe = socket_config.get("react_data", "ipc://career_day.react.data")
        react_heartbeat_pipe = socket_config.get("react_heartbeat", "ipc://career_day.react.heartbeat")

        # Subscriptions
        self.voice_subscriber = pynng.Sub0()
        self.voice_subscriber.recv_buffer_size = 10  # Drop old voice events
        self.voice_subscriber.dial(voice_stream_pipe, block=False)
        self.voice_subscriber.subscribe(b"")
        self.voice_subscriber.recv_timeout = 10

        # Publishers
        self.stream_publisher = pynng.Pub0()
        self.stream_publisher.send_buffer_size = 10  # Drop old commands
        self.stream_publisher.listen(react_data_pipe)

        self.heartbeat_publisher = pynng.Pub0()
        self.heartbeat_publisher.listen(react_heartbeat_pipe)

        self.running = True
        self.status = "OK"

        self.trigger_manager = TriggerManager()
        self.history = []  # simple history array for recent phrases
        self.mic_connected_notified = False

        self.heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self.heartbeat_thread.start()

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
                self.heartbeat_publisher.send(f"react:{self.status}".encode("utf-8"))
            except Exception:
                pass
            time.sleep(1.0)

    def run(self) -> None:
        """
        Main execution loop for the ReactService.

        Args:
            None

        Returns:
            None

        Continuously polls the voice subscriber for new transcriptions. Includes an
        overload protection mechanism that drains the Pynng socket to only process
        the most recent event if the queue backs up. It updates the sliding history
        window, evaluates triggers, and fires them if eligible.
        """
        logger.info("Service listening for voice events...")

        while self.running:
            # Garbage Filter / Overload Protection:
            # Drain the entire queue and only process the most recent event
            # if multiple events are backed up.
            raw_message_data = None
            try:
                while True:
                    # We use a non-blocking recv or a very short timeout to drain
                    self.voice_subscriber.recv_timeout = 0
                    raw_message_data = self.voice_subscriber.recv()
            except pynng.Timeout:
                # Restore timeout for the normal blocking sleep
                self.voice_subscriber.recv_timeout = 500

            if raw_message_data is None:
                # If we didn't drain anything, wait up to 500ms for a new message
                try:
                    raw_message_data = self.voice_subscriber.recv()
                except pynng.Timeout:
                    continue

            if raw_message_data is None:
                continue

            data = msgpack.unpackb(raw_message_data, raw=False)
            logger.debug(f"Received voice data: {data}")

            # If we get a connected status or valid text, clear the warning icon
            if not self.mic_connected_notified:
                if data.get("status") == "connected" or data.get("text"):
                    logger.info("Microphone connection detected. Clearing warning.")
                    self.mic_connected_notified = True
                    payload = {
                        "type": "RENDER",
                        "context": "clear_mic_warning",
                        "args": [],
                    }
                    self.stream_publisher.send(msgpack.packb(payload, use_bin_type=True))

            text = data.get("text", "").lower().strip()
            if not text:
                continue

            device_name = data.get("device", "Unknown")
            source = self.trigger_manager.map_device_to_source(device_name)

            # Manage history (keep last 5 phrases)
            self.history.append(text)
            if len(self.history) > 5:
                self.history.pop(0)

            history_string = " ".join(self.history)

            matches = self.trigger_manager.find_matches(history_string, source)
            for trigger in matches:
                new_state = self.trigger_manager.advance(trigger.id)
                if new_state in [StateEnum.ACTIVE, StateEnum.ELIGIBLE]:
                    self._fire_trigger(trigger)

    def _fire_trigger(self, trigger: Trigger) -> None:
        """
        Dispatches the action associated with a successfully matched trigger.

        Args:
            trigger (Trigger): The Trigger object whose conditions have been met.

        Returns:
            None

        Packages the trigger's action type, context, and arguments into a MessagePack
        payload and broadcasts it over the stream publisher. Also clears the phrase
        history if the trigger is marked as requiring a permanent state reset.
        """
        command_type = trigger.action.value  # "RENDER", "SPEAK", "SOUND"

        payload = {
            "type": command_type,
            "context": trigger.action_context,
            "args": trigger.action_args,
            "trigger_id": trigger.id,
        }

        logger.debug(f"Fired {command_type} for '{trigger.name}'")
        self.stream_publisher.send(msgpack.packb(payload, use_bin_type=True))

        if trigger.permanent_state:
            self.history.clear()


def main() -> None:
    service = ReactService()
    try:
        service.run()
    except KeyboardInterrupt:
        service.running = False


if __name__ == "__main__":
    main()
