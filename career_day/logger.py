import logging
import logging.handlers
import os
import sys
import time
import tomllib
import queue
import atexit
import msgpack
import pynng


def _get_level_from_string(level_str: str, default: int) -> int:
    """Helper to safely convert string to logging level."""
    level_map = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
        "CRITICAL": logging.CRITICAL,
    }
    return level_map.get(level_str.upper(), default)


def _get_log_socket_address():
    address = "ipc://career_day.logs"

    if os.path.exists("config.toml"):
        with open("config.toml", "rb") as file:
            socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})

        if log_server := socket_config.get("log_server"):
            address = log_server

    return address


class MsgpackNNGHandler(logging.Handler):
    """Sends log records over NNG IPC using msgpack serialization."""

    def __init__(self, service_name: str, address: str):
        super().__init__()
        self.sock = pynng.Push0(dial=address, block_on_dial=False)
        self.service_name = service_name

        self.fields = [
            "name",
            "msg",
            "levelname",
            "levelno",
            "pathname",
            "lineno",
            "funcName",
            "created",
            "threadName",
            "processName",
        ]

    def emit(self, record):
        try:
            # Format the record on the client side (includes time, service name, and tracebacks)
            # If there's an exception, format it and append to the message
            if record.exc_info and not record.exc_text:
                record.exc_text = self.formatException(record.exc_info)
            
            formatted_msg = self.format(record)

            # Build the data packet
            data = {
                'name': record.name,
                'msg': record.getMessage(), # Send raw message
                'args': None, # Arguments already applied in getMessage()
                'levelname': record.levelname,
                'levelno': record.levelno,
                'pathname': record.pathname,
                'lineno': record.lineno,
                'funcName': record.funcName,
                'exc_text': record.exc_text, # Send the formatted traceback
                'app_id': self.service_name # Inject the process identifier
            }

            self.sock.send(msgpack.packb(data, use_bin_type=True))

        except Exception:
            self.handleError(record)

    def close(self):
        self.sock.close()
        super().close()


def setup_queue_handler(service_name: str, address: str, formatter: logging.Formatter) -> logging.Handler:
    log_queue = queue.Queue(-1)
    nng_handler = MsgpackNNGHandler(service_name, address)
    nng_handler.setFormatter(formatter)

    # Run the NNG communication in a background thread
    listener = logging.handlers.QueueListener(log_queue, nng_handler)
    listener.start()

    handler = logging.handlers.QueueHandler(log_queue)
    handler.setFormatter(formatter)

    # Ensure background thread flushes on exit
    atexit.register(listener.stop)

    return handler


def setup_console_handler(service_name: str, config: dict) -> logging.Handler | None:
    """
    Sets up a console handler for the given logger.

    Args:
        service_name (str): The name of the microservice to create the logger for.
        config (dict): The loaded TOML config dictionary.
        logger (logging.Logger): The logger instance to add the handler to.

    Returns:
        logging.Handler | None
    """
    console_config = config.get("console", {})

    if not console_config.get("logging", True):
        return

    handler = logging.StreamHandler(sys.stdout)

    level = _get_level_from_string(console_config.get("log_level", "INFO"), logging.INFO)
    handler.setLevel(level)

    return handler


def setup_file_handler(service_name: str, config: dict) -> None:
    """
    Sets up a file handler for the given logger.

    Args:
        service_name (str): The name of the microservice to create the logger for.
        config (dict): The loaded TOML config dictionary.
        logger (logging.Logger): The logger instance to add the handler to.

    Returns:
        None
    """
    file_config = config.get("file", {})

    if not file_config.get("logging", True):
        return

    is_main = service_name == "main"

    log_services = file_config.get("log_services", True)

    directory = file_config.get("log_directory", "logs")
    services_directory = file_config.get("log_services_directory", "logs")

    directory = services_directory if not is_main and log_services else directory

    file_pattern = file_config.get("log_file_pattern", "{project_name}_{timestamp}_{service_name}")
    services_file_pattern = file_config.get("log_services_file_pattern", "{project_name}_{timestamp}_{service_name}")

    file_pattern = services_file_pattern if not is_main and log_services else file_pattern
    timestamp = time.strftime("%Y%m%d")

    # Base filename without extension or increment
    base_filename = file_pattern.format(timestamp=timestamp, service_name=service_name)
    if base_filename.endswith(".log"):
        base_filename = base_filename[:-4]

    import glob

    # Count existing logs for this pattern to determine the next increment
    existing_logs = glob.glob(os.path.join(directory, f"{base_filename}*.log"))
    increment = len(existing_logs) + 1

    filename = f"{base_filename}_{increment}.log"
    filepath = os.path.join(directory, filename)

    handler = logging.FileHandler(filepath, encoding="utf-8")

    level = _get_level_from_string(file_config.get("log_level", "DEBUG"), logging.DEBUG)
    handler.setLevel(level)

    return handler


def setup_logger(service_name: str, as_client: bool = True) -> logging.Logger:
    """
    Sets up a dedicated file logger and console logger for a microservice
    based on the configuration in config.toml.

    Args:
        service_name (str): The name of the microservice to create the logger for.
        process_id (str): A unique identifier for the process managing service.

    Returns:
        logging.Logger: A configured logger instance with both file and console handlers.

    This function initializes a standard Python logger that writes logs to a uniquely
    named file within a designated directory, depending on configuration settings.
    It supports routing logs to individual files per service or combining them. It
    also attaches a StreamHandler to output logs directly to standard output (sys.stdout).
    """
    logger = logging.getLogger("career_day")
    logger.setLevel(logging.DEBUG)  # Capture everything at root
    logging_config = {}
    address = "ipc://career_day.logs"

    if os.path.exists("config.toml"):
        with open("config.toml", "rb") as file:
            logging_config = tomllib.load(file).get("logger", {}).get("config", {})
            socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})

            if log_server := socket_config.get("log_server"):
                address = log_server

    # client_formatter = logging.Formatter(f"[%(asctime)s] [{service_name.upper()}] %(message)s", datefmt="%H:%M:%S")
    client_formatter = logging.Formatter("[%(asctime)s] [" + service_name.upper() + "] %(message)s", datefmt="%H:%M:%S")
    formatter = client_formatter if as_client else logging.Formatter("%(message)s")

    if as_client and (queue_handler := setup_queue_handler(service_name, address, formatter)):
        logger.addHandler(queue_handler)

        return logger

    formatter = logging.Formatter("%(message)s")

    if console_handler := setup_console_handler(service_name, logging_config):
        console_handler.setFormatter(formatter)
        logger.addHandler(console_handler)

    if not as_client and (file_handler := setup_file_handler(service_name, logging_config)):
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)

    return logger


def run_log_server():
    """The central 'App' that listens for logs and writes them to disk/console."""
    # Setup the physical output (File/Console)
    server_logger = setup_logger("logger", as_client=False)
    address = _get_log_socket_address()

    with pynng.Pull0(listen=address) as sock:
        while True:
            try:
                raw = sock.recv()
                data = msgpack.unpackb(raw, raw=False)

                # Reconstruct the record and inject app_id for the formatter
                record = logging.makeLogRecord(data)
                record.app_id = data.get("app_id", "unknown")

                # Handle the record via the server's logging config
                logging.getLogger(record.name).handle(record)

            except KeyboardInterrupt:
                break

            except Exception as e:
                server_logger.error(f"Server Error: {e}")


if __name__ == "__main__":
    # If run directly: python logging_ipc.py
    run_log_server()
