# Career Day 2026: Event Bus Architecture

This document details the Pynng Event Bus topology, named pipe assignments, and command protocols for the AR Presentation System (2026 Edition).

## 1. Communication Overview

The system operates as a mesh of independent microservices communicating via **Pynng (NNG - Nanomsg Next Generation)**. This architecture bypasses the Python Global Interpreter Lock (GIL) by running each subsystem in its own process.

### Why Pynng over PyZMQ?
Initially, the project utilized PyZMQ over TCP loopback (`127.0.0.1`). However, this led to critical failures during live presentations due to **Ephemeral Port Exhaustion/Overlap**. Windows background services or hotspot drivers would often silently claim these TCP ports, blocking the inter-process communication (IPC) and crashing the application.

Pynng solves this by providing native **Named Pipes** on Windows (`ipc://...`). 
* **Zero Port Conflicts:** Named pipes do not use the TCP/IP stack, meaning they can never conflict with network traffic, hotspots, or VPNs.
* **Security & Reliability:** IPC via named pipes is inherently restricted to the local machine, preventing local firewall interference while providing faster, more reliable data transfer between Python processes.

### Pipe Assignments (IPC)

All pipes follow the standard naming convention: `ipc://career_day.{service_name}.{type}`
- **Data (`.data`)**: Used for COMMAND/ACTION/RESULT or similar information that allows higher caching.
- **Stream (`.stream`)**: Used for high-output information, like raw video tracking or voice transcription.
- **Heartbeat (`.heartbeat`)**: Used for service health monitoring.

| Pipe Path | Protocol | Publisher (Listen) | Subscriber (Dial) | Description |
| :--- | :--- | :--- | :--- | :--- |
| `career_day.video.stream` | PUB/SUB | `career_day.video` | `career_day.render` | **Video Stream**: Smoothed pose landmarks and timestamp. |
| `career_day.voice.stream` | PUB/SUB | `career_day.voice` | `career_day.render`, `career_day.react`, `career_day.bot` | **Voice Stream**: Transcribed text, trust scores, and metadata. |
| `career_day.bot.data` | PUB/SUB | `career_day.bot` | `career_day.render`, `career_day.speaker` | **Bot Commands**: AI-generated speech and visual state changes. |
| `career_day.react.data` | PUB/SUB | `career_day.react` | `career_day.render`, `career_day.speaker`, `career_day.bot` | **React Commands**: Trigger-based actions (Spotlight, Outfits, Captions). |
| `career_day.logs` | PUSH/PULL| `career_day.logger` (Listen)| All Services (Dial) | **Logging Queue**: Unified stream for all process logs. |

### Heartbeat Mesh (Health Monitoring)

The `career_day.main` orchestrator monitors the health of all services via dedicated heartbeat pipes. Services publish their status (e.g., `OK`, `WAITING`) every second.

| Pipe Path | Service | Publisher (Listen) | Subscriber (Dial) |
| :--- | :--- | :--- | :--- |
| `career_day.video.heartbeat` | **Video** | `career_day.video` | `career_day.main` |
| `career_day.voice.heartbeat` | **Voice** | `career_day.voice` | `career_day.main` |
| `career_day.render.heartbeat` | **Render** | `career_day.render` | `career_day.main` |
| `career_day.speaker.heartbeat`| **Speaker**| `career_day.speaker`| `career_day.main` |
| `career_day.react.heartbeat`  | **React**  | `career_day.react`  | `career_day.main` |
| `career_day.bot.heartbeat`    | **Bot**    | `career_day.bot`    | `career_day.main` |

---

## 2. Command Protocols

All data sent over the pipes is serialized using **MessagePack (msgpack)** for high performance and low latency.

### 2.1 Video Stream
**Payload Structure:**
```python
{
    "ts": int,              # Unix timestamp in milliseconds
    "landmarks": list[list] # Smoothed [x, y, z, visibility] coordinates (33 points)
}
```

### 2.2 Voice Stream
**Payload Structure:**
```python
{
    "ts": int,      # Unix timestamp in milliseconds
    "text": str,    # Cleaned transcription
    "device": str,  # Name of input hardware
    "trust": float  # Confidence score (0.0 to 1.0)
}
```

### 2.3 Command Streams (Data)
Used for `RENDER`, `SPEAK`, and `SOUND` actions.

**Standard Payload:**
```python
{
    "type": str,      # Action type: "RENDER", "SPEAK", "SOUND", or "BOT"
    "context": str,   # Specific script/function to call (e.g., "show_spotlight")
    "args": list,     # Arguments for the function
    "trigger_id": str # (Optional) ID of the trigger that fired the command
}
```

**Common Contexts:**
- `RENDER`: `show_skeleton`, `hide_skeleton`, `show_spotlight`, `show_setting`, `show_text`, `set_bot_state`, `add_bot_caption`.
- `SPEAK`: Args contain a list with one string to be synthesized.
- `SOUND`: Args contain a list with the path to the MP3 file.
- `BOT`: `set_mode` (switches between `normal` and `translation` logic).

---

## 3. Reliability Notes

1. **Buffer Limits:** 
   - Video/Voice streams use a small receive buffer size (e.g., 1 to 10) to ensure the system doesn't lag if a consumer falls behind. We prefer dropping a frame over delaying the presentation.
2. **Aggressive Termination:** 
   - `career_day.main` will forcefully kill all subsystems if any critical service (Render) dies or stops pulsing heartbeats for more than 30 seconds.
