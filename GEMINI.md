# PROJECT OVERVIEW: AR-ENHANCED PRESENTATION SYSTEM (2026 EDITION)

## 1. SYSTEM GOAL AND AUDIENCE

This is a simple presentation application to showcase the Software Engineering career, so assume that the code may be viewed in the presentation and this project shared in a public repository online at some point. Therefore it should still adhere to software engineering and system design best standards.

A real-time AR overlay for live presentations using Python. The system layers dynamic assets and a Clumsy Helper robot over the presenter. The target audience is elementary school children. All content and interactions must be age-appropriate, using G-rated humor and clear language.

The presenter is the main object tracked. The system listens for high-priority (usually just the presenter) vocal cues, which triggers events and actions to take place.

## 2. Instructions that always apply to every request

### 2.1) Never wipe and replace code. Always show a diff of the changes from old to new for every file. Diffs may not be important to you, but to a human softare engineer, they are critically important and incredibly valuable. This is literally the most important rule.

### 2.2) Every request should follow a rigid process:

#### 2.2.1) check git status and see if there are uncommitted changes. If so, stop and ask the user to commit the current state.

#### 2.2.2) Digest what is being asked

#### 2.2.3) Research how to fulfill the request
	- read the current code
	- read the most current documentation on the internet, preferrably from official sources
	- when recommending a new module, outline several similar modules and understand the differences between them to state the reason why you are choosing that specific module
#### 2.2.4) Outline the plan
	- Give the plan a name
		- it will be used as a one-liner git commit message later
		- it has to be short, and can fit in a file name
	- file by file, describe the work, give examples of changes to be made, explain why that change is needed
	- no code/files should be altered without the human softare engineer confirming the plan
	- document the plan in the .aicache directory as a TODO checklist, call it `TODO_<timestamp>_<plan_name>.md`
#### 2.2.5) Ask for feedback
	- if there are changes to the plan being requested, update the plan and ask for feedback again.
	- if the human software engineer agrees with the plan, they will tell you to proceed
#### 2.2.6) Prep to make changes
	- Make a historic copy of the files that will be altered (keeping the document structure intact) in `aicache\TODO-<timestamp>-<plan_name>\`, as redundancy for git
#### 2.2.7) Make the changes
	- **Always follow rule 2.1: never wipe and replace code!**
	- For every new function, write the function, then write at least one test for the function.
	- All imports (unless you have signoff from the human software engineer) should be at the top of the file. Organize imports:
		- Three sections of imports: Python builtins first, then project imports, and finally installed third-party imports. Put an empty line between each import section
		- Each section should be in alphabetical order, with lines starting with `import` alphabetized first then lines starting with `from` second.
		- two blank lines should always follow the imports or before any blocks of code (function/class definitions)
	- Run black
	- Run flake8, appease any errors
	- Run pytest, fix code/tests as necessary
#### 2.2.8) When done, ask for review of the work
	- display a final git diff of your changes from the last commit (if git is setup)
	- display your proposed git message
		- use that plan name from earlier for the commit message title
		- the message format should be `<title>\n- <summary item>\n- <summary item>\n...`
	- if changes requested:
		- go back to 2.2.7 and repeat thse steps
	- If accepted:
		- rename your  `.aicache\TODO_<timestamp>_<plan_name>` directory and markdown file to `.aicache\DONE_<timestamp>_<plan_name>`
		- clean up any test files that were used during the development but were not intended to be committed
			- move them to `.aicache` if you want to save them or delete them
		- offer to git commit, do not push the commit, though.

## 3. Architecture

### 3.1 File Structure

- career_day/
	- main.py - *The Orchestrator; launches and monitors all other services.*
	- logger.py - *Unified logging utility for all processes.*
	- bot.py - *AI Autonomous logic; interfaces with Gemini LLM.*
	- react.py - *The central "Brain"; maps voice phrases to system actions.*
	- models.py - *Core data models for Triggers and State management.*
	- render.py - *The "Eyes"; Pygame-based AR rendering and asset management.*
	- speaker.py - *The "Voice"; handles TTS and sound effect playback.*
	- video.py - *The "Sight"; captures camera feed and processes MediaPipe Pose.*
	- voice.py - *The "Ears"; captures microphone feed and processes Vosk STT.*
- test/ - *Mirrors the `career_day` logic for unit and integration tests.*

### 3.2 Communication Mesh

The system uses a direct **Pynng** mesh over OS-native named pipes.
- **Data Streams (`.stream`)**: High-frequency data like Pose Landmarks (5506) and Voice Transcriptions (5516).
- **Command Streams (`.data`)**: Asynchronous instructions from Bot (5370) or React (5371).
- **Heartbeats (`.heartbeat`)**: Health signals sent from services to the Orchestrator (`career_day.main`).

## 4. SYSTEM DESIGN NOTES
*Last Updated: 2026-03-07*

### 4.1 Multi-Process Isolation
Each core module in `career_day/` represents a standalone service. This is critical for:
- **Parallelism**: Vision and Speech processing run on separate CPU cores.
- **Stability**: A crash in `bot` (LLM timeout) or `voice` (mic disconnect) does not freeze the `render` window.
- **Independent Testing**: Each module can be launched and tested in isolation by simulating the expected Pynng inputs.

### 4.2 State & Memory
- **Trigger Cooldowns**: Managed in `models.py`. Ensure triggers don't fire rapidly in succession (especially important in noisy classrooms).
- **Visual State**: Managed in `render.py`. The renderer tracks current settings, outfits, and bot animations based on incoming commands.
- **Bot Context**: `bot.py` tracks conversation state and mode (Normal vs. Translation).

### 4.3 Classroom Resilience (Lessons Learned)
- **Audio Sensitivity**: Use `min_rms_threshold` in `config.toml` to filter out background noise from children.
- **Hotspot Lag**: The `bot` service should provide immediate visual feedback (e.g., "confused" face) while waiting for LLM responses over slow networks.
- **Mirroring**: Video coordinates are typically mirrored for the presenter's convenience; ensure the renderer accounts for this when drawing overlays.

### 4.4 Pipe Assignments & IPC
Always refer to `EVENT_BUS.md` for the specific named pipe mapping. When adding new services, follow the `ipc://career_day.{service}.{type}` convention to avoid conflicts.
