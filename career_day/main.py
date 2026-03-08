import sys
import os
import time
import pynng
import subprocess
import argparse
import tomllib
from career_day.logger import setup_logger

SERVICE_NAME = "main"

# Prepare environment
process_environment = os.environ.copy()
process_environment["PYTHONPATH"] = os.getcwd()
# Force python output to be unbuffered to avoid pipe read delays
process_environment["PYTHONUNBUFFERED"] = "1"

# Launch logger server
logger_process = subprocess.Popen([sys.executable, "-m", "career_day.logger"], env=process_environment)

# logger client
logger = setup_logger(SERVICE_NAME)


def main(aggressive: bool = False) -> None:
    """
    Central orchestrator for the AR Presentation System.

    Args:
        aggressive (bool, optional): [False] Terminate if subsystems wait too long for data.

    Returns:
        None

    This function serves as the primary entry point and supervisor for the entire application.
    It parses command-line arguments to configure execution modes (like '--aggressive' or '-v').
    It then sequentially launches all necessary microservices ('video', 'voice', 'render',
    'speaker', 'react', 'bot') as separate subprocesses to bypass the Python Global Interpreter Lock (GIL)
    and achieve true parallelism.

    After launching the services, it enters a continuous monitoring loop where it subscribes to a
    Pynng heartbeat mesh over OS-native named pipes. It tracks the status ('OK', 'WAITING') and
    last-seen timestamp of each service. If a critical service crashes, hangs indefinitely in a
    waiting state (when in aggressive mode), or fails to send heartbeats within a 30-second grace
    period, the orchestrator initiates a scorched-earth termination sequence, killing all child
    processes to ensure a clean exit and prevent zombie processes.
    """
    logger.info("Starting Zero-Broker Direct IPC Mesh...")

    # The subsystems to launch
    services = ["video", "voice", "react", "render", "speaker", "bot"]
    critical_services = ["render"]

    # Load Pynng socket config
    try:
        with open("config.toml", "rb") as file:
            socket_config = tomllib.load(file).get("pynng", {}).get("config", {}).get("sockets", {})
    except Exception:
        socket_config = {}

    heartbeat_subscriber = pynng.Sub0()
    heartbeat_subscriber.subscribe(b"")
    heartbeat_subscriber.recv_timeout = 0  # Non-blocking

    for service_name in services:
        pipe_address = socket_config.get(f"{service_name}_heartbeat", f"ipc://career_day.{service_name}.heartbeat")
        # Pynng on Windows maps ipc://... to Named Pipes
        heartbeat_subscriber.dial(pipe_address, block=False)

    processes = []

    # Track states
    last_heartbeat = {service_name: time.time() for service_name in services}
    status = {service_name: "STARTING" for service_name in services}
    wait_start_time = {service_name: None for service_name in services}

    try:
        # Launch sequence
        for service_name in services:
            logger.info(f"Launching {service_name}...")
            command = [sys.executable, "-m", f"career_day.{service_name}"]
            if aggressive:
                command += ["--aggressive"]

            process = subprocess.Popen(command, env=process_environment)
            processes.append((service_name, process))
            time.sleep(0.5)

        logger.info("All microservices launched. Monitoring heartbeats...")

        while True:
            # Non-blocking receive to drain all pending heartbeats
            try:
                while True:
                    message_bytes = heartbeat_subscriber.recv()
                    message = message_bytes.decode("utf-8")
                    if ":" in message:
                        current_service_name, status_value = message.split(":", 1)
                        if current_service_name in last_heartbeat:
                            last_heartbeat[current_service_name] = time.time()

                            if status_value != status[current_service_name]:
                                logger.debug(f"{current_service_name.upper()} status changed: {status_value}")
                                status[current_service_name] = status_value
                                if status_value == "WAITING":
                                    wait_start_time[current_service_name] = time.time()
                                else:
                                    wait_start_time[current_service_name] = None
            except pynng.Timeout:
                pass  # Queue empty

            # Health Checks
            current_time = time.time()
            for current_service_name, process in processes:
                # 1. Is it a critical service and main isn't launched in aggressive mode
                if current_service_name not in critical_services and not aggressive:
                    continue

                # 2. Did the process crash?
                if process.poll() is not None:
                    logger.critical(f"FATAL: {current_service_name} died unexpectedly (Code: {process.returncode}).")
                    return  # Exit triggers finally block

                # 3. Did it stop beating? (Give 30s grace period for startup/load spikes)
                if current_time - last_heartbeat[current_service_name] > 30.0:
                    logger.critical(f"FATAL: {current_service_name} missed heartbeats for 30 seconds.")
                    return

                # 4. Aggressive wait termination
                if aggressive and status[current_service_name] == "WAITING" and wait_start_time[current_service_name]:
                    if current_time - wait_start_time[current_service_name] > 120.0:  # 2 minutes
                        logger.critical(f"FATAL: {current_service_name} has been WAITING for > 2 minutes.")
                        return

            time.sleep(0.1)  # Prevent CPU hogging in main loop

    except KeyboardInterrupt:
        logger.info("KeyboardInterrupt. Shutting down.")
    except Exception as error:
        logger.error(f"Exception occurred: {error}", exc_info=True)
    finally:
        logger.info("Orchestrating scorched earth termination...")
        for current_service_name, process in processes:
            try:
                process.kill()  # Hard kill, no graceful exit needed, OS handles pipe cleanup
            except Exception:
                pass
                # try:
                #     process.kill()  # Hard kill, no graceful exit needed, OS handles pipe cleanup
                # except Exception:
                #     pass
        heartbeat_subscriber.close()
        logger.info("Done.")
        logger_process.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AR Presentation Main Controller")
    parser.add_argument("--aggressive", action="store_true", help="Terminate if subsystems wait too long for data.")
    args = parser.parse_args()

    main(args.aggressive)
