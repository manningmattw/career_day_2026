# career_day/react/models.py
import threading
import time
import tomllib
import pydantic
import yaml_rs
from enum import Enum
from typing import Any


class TriggerTypeEnum(Enum):
    """
    Enumeration for the types of sensory triggers.

    Currently supports voice triggers, with planned support for gestures.
    """

    HEARD_TALKING = "HEARD_TALKING"
    SAW_GESTURE = "SAW_GESTURE"


class ActionEnum(Enum):
    """
    Enumeration for the subsystems that can receive action commands.
    """

    RENDER = "RENDER"
    SPEAK = "SPEAK"
    SOUND = "SOUND"
    BOT = "BOT"


class SourceEnum(Enum):
    """
    Enumeration for the origin of a sensory event.

    Used to distinguish between the primary speaker (presenter) and background noise (audience).
    """

    PRESENTER = "PRESENTER"
    AUDIENCE = "AUDIENCE"
    AI = "AI"


class StateEnum(Enum):
    """
    Enumeration representing the lifecycle state of a trigger.
    """

    UNAVAILABLE = "UNAVAILABLE"
    ELIGIBLE = "ELIGIBLE"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"


class Trigger(pydantic.BaseModel):
    """
    Data model representing a single actionable rule.

    This model defines what conditions must be met for an action to occur,
    what that action is, and how its state is managed over time.
    """

    id: int
    name: str
    trigger_type: str
    trigger: list[str]
    action: ActionEnum
    action_context: str
    action_args: list[Any]
    allowed_sources: list[SourceEnum]
    dependencies: list[list[Any]] = None  # Using Any to handle [Trigger|int, StateEnum]
    cooldown_seconds: int = 0
    activation_count: int = 0
    max_activations: int = 1
    last_activation_at: float = 0.0
    last_completed_at: float = 0.0
    state: StateEnum = StateEnum.UNAVAILABLE
    permanent_state: bool = False


class TriggerManager:
    """
    Central authority for trigger state management and matching.

    This class loads trigger definitions, manages their lifecycle states based on
    dependencies and cooldowns, and performs phrase matching against incoming sensory data.
    It uses a reentrant lock to ensure thread safety when accessed by different parts of the React service.
    """

    def __init__(self):
        """
        Initializes the TriggerManager.

        Args:
            None

        Returns:
            None

        Creates the synchronization lock, loads triggers and configuration from disk,
        and resolves inter-trigger dependencies.
        """
        self._lock = threading.RLock()
        self.triggers = self._load_triggers()
        self.config = self._load_config()
        self._resolve_dependencies()

    def _load_triggers(self) -> dict[int, Trigger]:
        """
        Loads trigger definitions from the YAML configuration file.

        Args:
            None

        Returns:
            dict[int, Trigger]: A dictionary mapping trigger IDs to Trigger objects.

        Reads 'career_day/triggers.yaml', parses the YAML content, and instantiates
        a Trigger pydantic model for each entry found under the 'triggers' key.
        """
        try:
            with open("career_day/triggers.yaml", "r") as file:
                content = file.read()
                trigger_configs = yaml_rs.loads(content).get("triggers", [])
            return {trigger_data["id"]: Trigger(**trigger_data) for trigger_data in trigger_configs}
        except FileNotFoundError:
            print("[React.Models] ERROR: triggers.yaml not found.")
            return {}

    def _load_config(self) -> dict:
        """
        Loads configuration from the main TOML file.

        Args:
            None

        Returns:
            dict: The configuration dictionary for the react service.

        Reads 'config.toml' and extracts the 'react.config' section to govern
        behavior such as hardware source mapping.
        """
        try:
            with open("config.toml", "rb") as file:
                return tomllib.load(file).get("react", {}).get("config", {})
        except Exception:
            return {}

    def _resolve_dependencies(self):
        """
        Connects dependency IDs to actual Trigger objects.

        Args:
            None

        Returns:
            None

        Iterates through all loaded triggers and updates their 'dependencies' list.
        If a dependency references another trigger by ID, it replaces that integer ID
        with a direct reference to the corresponding Trigger object to allow for
        faster state lookups during runtime.
        """
        with self._lock:
            for trigger in self.triggers.values():
                if not trigger.dependencies:
                    continue

                resolved = []
                for dependency in trigger.dependencies:
                    if isinstance(dependency, list) and len(dependency) == 2:
                        dependency_id, target_state = dependency
                        dependency_object = self.triggers.get(dependency_id)
                        resolved.append([dependency_object or dependency_id, target_state])
                trigger.dependencies = resolved

    def map_device_to_source(self, device_name: str) -> SourceEnum:
        """
        Maps a microphone/hardware name to a SourceEnum based on configuration.

        Args:
            device_name (str): The raw hardware name of the audio input device.

        Returns:
            SourceEnum: The classification of the source (PRESENTER or AUDIENCE).

        Checks the incoming device name against the tags defined in the config.toml.
        If both PRESENTER and AUDIENCE configs are empty, it defaults to assuming
        every device belongs to the PRESENTER to ensure plug-and-play functionality.
        Otherwise, it performs a word-based match to classify the source.
        """
        sound_sources = self.config.get("sound_sources", {})
        device_name_lower = device_name.lower()
        device_words = set(device_name_lower.split())

        # If both configs are completely empty or missing, default everything to PRESENTER
        presenter_tags = sound_sources.get("PRESENTER", [])
        audience_tags = sound_sources.get("AUDIENCE", [])
        if not presenter_tags and not audience_tags:
            return SourceEnum.PRESENTER

        # Check if device_name contains any of the tags as full words
        for source_type in ["PRESENTER", "AUDIENCE"]:
            target_tags = [tag.lower() for tag in sound_sources.get(source_type, [])]
            if any(tag in device_words for tag in target_tags):
                return SourceEnum[source_type]

        return SourceEnum.AUDIENCE  # Default fallback

    def can_repeat(self, trigger_id: int) -> bool:
        """
        Determines if a completed trigger is eligible to be fired again.

        Args:
            trigger_id (int): The unique identifier of the trigger to check.

        Returns:
            bool: True if the trigger can be activated again, False otherwise.

        Evaluates the trigger's current state, activation count against its maximum
        allowed activations, and verifies that its cooldown period has elapsed since
        the last activation.
        """
        with self._lock:
            trigger = self.triggers.get(trigger_id)
            if not trigger:
                return False

            cannot_repeat = any(
                [
                    trigger.state == StateEnum.UNAVAILABLE,
                    trigger.activation_count >= trigger.max_activations,
                    time.time() - trigger.last_activation_at < trigger.cooldown_seconds,
                ]
            )
            return not cannot_repeat

    def conditions_met(self, trigger_id: int) -> bool:
        """
        Checks if all dependencies for a trigger are in their required states.

        Args:
            trigger_id (int): The unique identifier of the trigger to evaluate.

        Returns:
            bool: True if all dependency conditions are met or if there are no dependencies.

        Iterates through the list of dependencies for the specified trigger. For each
        dependency, it compares the current state of the referenced trigger against
        the target state required for the dependent trigger to advance.
        """
        with self._lock:
            trigger = self.triggers.get(trigger_id)
            if not trigger or not trigger.dependencies:
                return True

            for dep, target_state in trigger.dependencies:
                # Support both Trigger objects and raw IDs for flexibility
                current_state = dep.state if hasattr(dep, "state") else StateEnum.UNAVAILABLE
                # Handle string-to-enum comparison if target_state is string
                if isinstance(target_state, str):
                    target_state = StateEnum[target_state]

                if current_state != target_state:
                    return False
            return True

    def can_advance(self, trigger_id: int) -> bool:
        """
        Determines if a trigger is allowed to transition to its next logical state.

        Args:
            trigger_id (int): The unique identifier of the trigger to check.

        Returns:
            bool: True if the state transition is permitted, False otherwise.

        Acts as a routing function based on the current state. If the trigger is
        UNAVAILABLE, it checks if conditions are met. If it is COMPLETED, it checks
        if it can repeat. For other states, advancement is generally permitted.
        """
        with self._lock:
            trigger = self.triggers.get(trigger_id)
            if not trigger:
                return False

            match trigger.state:
                case StateEnum.COMPLETED:
                    return self.can_repeat(trigger_id)
                case StateEnum.UNAVAILABLE:
                    return self.conditions_met(trigger_id)
                case _:
                    return True

    def advance(self, trigger_id: int) -> StateEnum | None:
        """
        Main state transition function for triggers.

        Args:
            trigger_id (int): The unique identifier of the trigger to advance.

        Returns:
            StateEnum | None: The new state of the trigger, or None if the trigger does not exist.

        Attempts to move the trigger forward in its lifecycle (e.g., UNAVAILABLE -> ELIGIBLE,
        ELIGIBLE -> ACTIVE). It enforces rules by calling `can_advance` before making any
        changes. It also handles updating activation counts and timestamps when moving
        into the ACTIVE or COMPLETED states.
        """
        with self._lock:
            trigger = self.triggers.get(trigger_id)
            if not trigger:
                return None

            if not self.can_advance(trigger_id):
                return trigger.state

            match trigger.state:
                case StateEnum.UNAVAILABLE | StateEnum.COMPLETED:
                    trigger.state = StateEnum.ELIGIBLE

                case StateEnum.ELIGIBLE:
                    if not trigger.permanent_state:
                        trigger.state = StateEnum.ACTIVE
                    trigger.activation_count += 1
                    trigger.last_activation_at = time.time()

                case StateEnum.ACTIVE:
                    trigger.state = StateEnum.COMPLETED
                    trigger.last_completed_at = time.time()

            return trigger.state

    def find_matches(self, normalized_history: str, source: SourceEnum) -> list[Trigger]:
        """
        Finds triggers whose phrase criteria are satisfied by the recent text history.

        Args:
            normalized_history (str): A lowercase string containing the recently heard words.
            source (SourceEnum): The origin of the audio (PRESENTER or AUDIENCE).

        Returns:
            list[Trigger]: A list of Trigger objects that have matched the input criteria.

        Iterates through all triggers to find those that are allowed for the given source.
        It then performs a fuzzy subset match: checking if all words defining a trigger's
        phrase exist anywhere within the normalized history string, regardless of exact order.
        """
        matches = []
        with self._lock:
            for trigger in self.triggers.values():
                # Source Filter
                if source not in trigger.allowed_sources:
                    continue

                # Phrase Match (Fuzzy Subset Match)
                # Instead of exact substring "Turn on Skeleton", we check if all words
                # of a trigger phrase exist in the recent history window.
                history_words = set(normalized_history.split())
                for phrase in trigger.trigger:
                    trigger_words = set(phrase.lower().split())
                    if trigger_words.issubset(history_words):
                        matches.append(trigger)
                        break  # One phrase matched, no need to check others for this trigger
        return matches
