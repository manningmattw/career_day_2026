# Setup Guide: AR Presentation System (2026 Edition)

This guide will help you prepare, install, and run the AR Presentation System.

## 1. Prerequisites

### System Requirements
- **OS**: Windows 10 or 11 (64-bit).
- **Python**: 3.12.x (Recommended: Use [uv](https://github.com/astral-sh/uv) for high-performance dependency management).
- **Hardware**:
  - Webcam (1080p recommended).
  - Microphone (USB Headset recommended for noise isolation).
  - GPU (Optional but recommended for MediaPipe acceleration).

### External Assets
The system requires several large model files that are not stored in Git:
1. **Vosk Models**: Download `vosk-model-en-us-0.22` and place it in `career_day/data/vosk/vosk-model-en/`.
2. **MediaPipe Task**: Download `pose_landmarker_heavy.task` and place it in `career_day/data/mediapipe/pose_landmarker_heavy.task`.
3. **Images/Sounds**: Ensure `career_day/assets/image/` and `career_day/assets/sound/` are populated with the presentation assets.

## 2. Installation

Using `uv` (recommended):
```powershell
# Clone the repository
git clone <repo-url>
cd career_day_2026

# Create virtual environment and install dependencies
uv sync
```

Using standard `pip`:
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -e .
```

## 3. Configuration

1. **Environment Variables**: Create a `.env` file in the root directory.
   ```env
   GEMINI_API_KEY=your_api_key_here
   ```
2. **Settings**: Adjust `config.toml` for your specific environment (e.g., `min_rms_threshold` for noisy rooms).

## 4. Running the Application

Launch the central orchestrator:
```powershell
python -m career_day.main
```
*Note: This will automatically spawn all sub-processes (video, voice, render, speaker, react, bot).*

### Command Line Flags
- **`--aggressive`**: Terminates the entire system if any subsystem remains in a "WAITING" state for too long (e.g., waiting for a camera or mic that never connects). Useful for strict environments where hanging is unacceptable.
- **`-v` or `--verbose`**: Increases output verbosity for debugging. Can be stacked (e.g., `-vv`) for more detailed logs.

---

## 5. Architectural Rationale

### Why Windows-Specific?
While Python is cross-platform, this system is optimized for Windows for several critical reasons:
- **Speech Synthesis (TTS)**: The `edge_tts` engine utilizes the free Microsoft Edge text to speech naturalization models (requires internet connection) for quick and natural, customizable voice profiles. To see a list of available voices, run `edge_tts --list_voices`.
- **Pynng & IPC**: Windows does not support standard POSIX IPC sockets natively in the same way Linux does. To ensure reliability across all Windows environments without suffering from Ephemeral Port exhaustion, we utilize Pynng (NNG) to create a robust Inter-Process Communication mesh using Windows Named Pipes (`ipc://...`).
- **Hardware Drivers**: The specific camera and microphone handling (via `opencv` and `sounddevice`) is tuned for Windows driver behavior to minimize latency.

### Why Multi-Process Architecture?
Unlike a standard threaded application, this system breaks every core module into its own independent process. This is a strategic engineering choice for the 2026 edition:

1. **Bypassing the GIL**: Python’s Global Interpreter Lock (GIL) prevents multiple threads from executing Python bytecodes at once. Because Vision (MediaPipe) and Speech (Vosk) are CPU-intensive, running them in separate processes allows true parallelism on multi-core CPUs.
2. **I/O Isolation**: Hardware calls (waiting for a camera frame or a microphone buffer) are "blocking." If the microphone hangs, it will not freeze the video feed or the AI logic.
3. **Resilience**: If the `bot` service crashes due to a network timeout on a phone hotspot, the `main` orchestrator can detect it and restart only that service without interrupting the live AR overlay.
4. **Memory Management**: High-performance AR rendering can lead to memory fragmentation. By isolating the renderer, we ensure its memory space remains clean and performant throughout a long presentation.
