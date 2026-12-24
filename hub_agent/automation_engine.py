import asyncio
import json
import logging
import os
from typing import Dict, List, Any, Optional
from datetime import datetime

logger = logging.getLogger("HubAgent.AutomationEngine")

# Local storage path
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
AUTOMATIONS_FILE = os.path.join(DATA_DIR, "automations.json")


def _values_equal(a: Any, b: Any) -> bool:
    if a == b:
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return str(a).strip().lower() == str(b).strip().lower()
    try:
        return float(a) == float(b)
    except (ValueError, TypeError):
        return str(a) == str(b)


# Supported comparison operators
OPERATORS = {
    "==": _values_equal,
    "!=": lambda a, b: not _values_equal(a, b),
    ">":  lambda a, b: float(a) > float(b),
    "<":  lambda a, b: float(a) < float(b),
    ">=": lambda a, b: float(a) >= float(b),
    "<=": lambda a, b: float(a) <= float(b),
}


class AutomationEngine:
    """
    Home Assistant-style automation engine.
    
    Supports:
    - Multiple triggers (OR logic)
    - Multiple conditions (AND logic)
    - Sequential actions with control flow (choose, if-then, delay, condition)
    - Async action execution with real delay support
    - Per-automation task tracking to prevent duplicate runs
    """

    def __init__(self):
        self._rules: List[dict] = []
        self._device_states: Dict[str, dict] = {}  # Cache of last known device states
        self._mqtt_client = None
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None
        self._running_tasks: Dict[str, asyncio.Task] = {}
        self._time_monitor_task: Optional[asyncio.Task] = None

    def set_mqtt_client(self, mqtt_client):
        """Set MQTT client for publishing commands directly."""
        self._mqtt_client = mqtt_client

    def set_event_loop(self, loop: asyncio.AbstractEventLoop):
        """Set the asyncio event loop and start the time trigger monitor once."""
        self._event_loop = loop
        if self._time_monitor_task is None or self._time_monitor_task.done():
            self._time_monitor_task = loop.create_task(self._monitor_time_triggers())

    def stop(self):
        """Cancel background time monitor and any running automation tasks."""
        if self._time_monitor_task and not self._time_monitor_task.done():
            self._time_monitor_task.cancel()
        for task in list(self._running_tasks.values()):
            if not task.done():
                task.cancel()
        self._running_tasks.clear()

    def load(self, automations):
        """
        Load (or replace) automation rules and persist to disk.
        Only enabled automations are kept for evaluation.

        Args:
            automations: list of automation dicts from the backend.
        """
        all_rules = automations or []
        self._rules = [r for r in all_rules if r.get("enabled", True)]

        # Cancel in-flight tasks for rules that were disabled or removed
        active_ids = {r.get("id", r.get("name", "unknown")) for r in self._rules}
        for rule_id in list(self._running_tasks.keys()):
            if rule_id not in active_ids:
                task = self._running_tasks.pop(rule_id, None)
                if task and not task.done():
                    task.cancel()

        logger.info(f"Loaded {len(self._rules)} enabled automation(s) (of {len(all_rules)} total)")
        self.save_to_disk()

    def save_to_disk(self):
        """Atomically persist current rules to local JSON file."""
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp_path = f"{AUTOMATIONS_FILE}.tmp"
            fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(self._rules, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, AUTOMATIONS_FILE)
            logger.info(f"Saved {len(self._rules)} automation(s) to {AUTOMATIONS_FILE}")
        except Exception as e:
            logger.error(f"Failed to save automations to disk: {e}")

    def load_from_disk(self) -> bool:
        """Load enabled rules from local JSON file. Returns True if successful."""
        if not os.path.exists(AUTOMATIONS_FILE):
            logger.info("No local automations file found")
            return False
        try:
            with open(AUTOMATIONS_FILE, "r") as f:
                loaded = json.load(f)
            if isinstance(loaded, list):
                self._rules = [r for r in loaded if isinstance(r, dict) and r.get("enabled", True)]
            else:
                self._rules = []
            logger.info(f"Loaded {len(self._rules)} enabled automation(s) from local file")
            return True
        except Exception as e:
            logger.error(f"Failed to load automations from disk: {e}")
            return False

    @property
    def rules(self):
        return list(self._rules)

    def update_device_state(self, ieee_address: str, state: dict):
        """Update cached device state and evaluate automations."""
        if not isinstance(state, dict):
            return
        prev_state = dict(self._device_states.get(ieee_address, {}))
        if ieee_address not in self._device_states:
            self._device_states[ieee_address] = {}
        self._device_states[ieee_address].update(state)

        # Evaluate triggers against this state change
        self._evaluate_on_state_change(ieee_address, state, prev_state)

    async def _monitor_time_triggers(self):
        """Check time pattern triggers once per wall-clock second."""
        last_checked_second: Optional[str] = None
        while True:
            try:
                now = datetime.now()
                current_sec = now.strftime("%Y-%m-%d %H:%M:%S")
                if current_sec != last_checked_second:
                    last_checked_second = current_sec
                    self._check_time_triggers(now)

                # Calculate sleep time to align with next second
                to_sleep = max(0.05, 1.0 - (now.microsecond / 1_000_000))
                await asyncio.sleep(to_sleep)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in time trigger monitor: {e}")
                await asyncio.sleep(1)

    def _check_time_triggers(self, now: datetime):
        """Evaluate time triggers for all rules against current time."""
        for rule in self._rules:
            rule_id = rule.get("id", rule.get("name", "unknown"))

            # Skip if this automation is already running
            existing = self._running_tasks.get(rule_id)
            if existing and not existing.done():
                continue

            # Check if any time-based trigger matches
            if self._matches_time_trigger(rule, now):
                # Check conditions (AND logic)
                if not self._check_conditions(rule):
                    continue

                logger.info(f"Time trigger matched for '{rule.get('name')}' — scheduling execution")
                self._schedule_actions(rule_id, rule.get("name", "?"), rule.get("actions", []))

    def _matches_time_trigger(self, rule: dict, now: datetime) -> bool:
        """Check if any time-based trigger matches 'now'."""
        triggers = rule.get("triggers", [])
        for trigger in triggers:
            t_type = trigger.get("type")
            if t_type == "time_pattern":
                if self._check_single_time_pattern(trigger, now):
                    return True
            elif t_type == "time":
                if self._check_single_time_trigger(trigger, now):
                    return True
        return False

    def _check_single_time_trigger(self, trigger: dict, now: datetime) -> bool:
        """Check if a specific time trigger matches (HH:MM or HH:MM:SS)."""
        at_time = trigger.get("at")
        if not at_time or not isinstance(at_time, str):
            return False

        parts = at_time.strip().split(":")
        if len(parts) == 2:
            parts.append("00")
        if len(parts) != 3:
            return False
        try:
            normalized = f"{int(parts[0]):02d}:{int(parts[1]):02d}:{int(parts[2]):02d}"
        except ValueError:
            return False

        return normalized == now.strftime("%H:%M:%S")

    def _check_single_time_pattern(self, trigger: dict, now: datetime) -> bool:
        """Check if a single time_pattern trigger matches."""
        hours = trigger.get("hours")
        minutes = trigger.get("minutes")
        seconds = trigger.get("seconds")

        # Default omitted seconds to 0 when hours or minutes is specified
        # so e.g. minutes="/5" fires once at :00 instead of 60 times
        if (seconds is None or str(seconds).strip() == "") and (
            (hours is not None and str(hours).strip() != "")
            or (minutes is not None and str(minutes).strip() != "")
        ):
            seconds = "0"

        return (
            self._match_time_part(hours, now.hour) and
            self._match_time_part(minutes, now.minute) and
            self._match_time_part(seconds, now.second)
        )

    def _match_time_part(self, pattern: Any, current: int) -> bool:
        """Match a time part (hour/minute/second) against a pattern."""
        if pattern is None or pattern == "":
            return True

        s_pattern = str(pattern).strip()

        if s_pattern == "*":
            return True

        if s_pattern.startswith("/"):
            try:
                divisor = int(s_pattern[1:])
                if divisor <= 0:
                    return False
                return current % divisor == 0
            except ValueError:
                return False

        # Exact match (number)
        try:
            return int(s_pattern) == current
        except ValueError:
            return False

    def _evaluate_on_state_change(self, ieee_address: str, state: dict, prev_state: dict):
        """
        Evaluate all automations when a device state changes.
        Triggered automations are scheduled for async execution.
        """
        for rule in self._rules:
            try:
                rule_id = rule.get("id", rule.get("name", "unknown"))

                # Skip if this automation is already running
                existing = self._running_tasks.get(rule_id)
                if existing and not existing.done():
                    continue

                # Check if any trigger matches this state change (OR logic)
                if not self._check_triggers(rule, ieee_address, state, prev_state):
                    continue

                # Check if all conditions are satisfied (AND logic)
                if not self._check_conditions(rule):
                    logger.debug(f"Automation '{rule.get('name')}' triggered but conditions not met")
                    continue

                logger.info(f"Automation '{rule.get('name')}' triggered and conditions met — scheduling execution")

                # Schedule async action execution on the event loop
                self._schedule_actions(rule_id, rule.get("name", "?"), rule.get("actions", []))

            except Exception as e:
                logger.error(f"Error evaluating automation '{rule.get('name', '?')}': {e}")

    def _schedule_actions(self, rule_id: str, rule_name: str, actions: List[dict]):
        """Schedule async action execution on the event loop."""
        if not self._event_loop:
            logger.error("No event loop set — cannot execute actions asynchronously")
            self._execute_actions_sync(actions)
            return

        def _start():
            task = self._event_loop.create_task(
                self._execute_actions_async(rule_id, rule_name, actions)
            )
            self._running_tasks[rule_id] = task

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        if running_loop is self._event_loop:
            _start()
        else:
            self._event_loop.call_soon_threadsafe(_start)

    def _check_triggers(self, rule: dict, ieee_address: str, state: dict, prev_state: dict) -> bool:
        """Check if any trigger matches (OR logic)."""
        triggers = rule.get("triggers", [])

        for trigger in triggers:
            trigger_type = trigger.get("type")

            if trigger_type == "state":
                if self._check_state_trigger(trigger, ieee_address, state, prev_state):
                    return True
            elif trigger_type == "device_state_changed":
                if self._check_device_state_changed_trigger(trigger, ieee_address, state, prev_state):
                    return True
            # Time triggers handled separately by scheduler

        return False

    def _check_device_state_changed_trigger(
        self, trigger: dict, ieee_address: str, state: dict, prev_state: dict
    ) -> bool:
        """Check if a watched entity's value actually changed compared to prev_state."""
        if trigger.get("device_id") != ieee_address:
            return False

        entity = trigger.get("entity")
        if entity:
            if entity not in state or entity not in prev_state:
                return False
            return not _values_equal(prev_state[entity], state[entity])

        # No specific entity: fire only if at least one reported key changed from a known previous state
        if not prev_state:
            return False
        return any(
            k in prev_state and not _values_equal(prev_state[k], v)
            for k, v in state.items()
        )

    def _check_state_trigger(
        self, trigger: dict, ieee_address: str, state: dict, prev_state: dict
    ) -> bool:
        """Check if a state trigger matches (rising-edge to prevent flapping)."""
        if trigger.get("device_id") != ieee_address:
            return False

        entity = trigger.get("entity")
        operator = trigger.get("operator")
        threshold = trigger.get("value")

        if not all([entity, operator is not None, threshold is not None]):
            return False

        current_value = state.get(entity)
        if current_value is None:
            return False

        op_func = OPERATORS.get(operator)
        if not op_func:
            logger.warning(f"Unknown operator '{operator}' in trigger")
            return False

        try:
            now_matches = op_func(current_value, threshold)
        except (ValueError, TypeError) as e:
            logger.warning(f"Error comparing {current_value} {operator} {threshold}: {e}")
            return False

        if not now_matches:
            return False

        # Rising-edge check: do not re-fire if the previous state already satisfied the trigger
        if entity in prev_state and prev_state[entity] is not None:
            try:
                if op_func(prev_state[entity], threshold):
                    return False
            except (ValueError, TypeError):
                pass

        return True
    
    def _check_conditions(self, rule: dict) -> bool:
        """Check if all conditions are satisfied (AND logic)."""
        conditions = rule.get("conditions", [])
        
        if not conditions:
            return True  # No conditions = always pass
        
        for condition in conditions:
            if not self._check_single_condition(condition):
                return False
        
        return True
    
    def _check_single_condition(self, condition: dict) -> bool:
        """Check a single condition against cached device states."""
        cond_type = condition.get("type")
        
        if cond_type == "state":
            device_id = condition.get("device_id")
            entity = condition.get("entity")
            operator = condition.get("operator")
            value = condition.get("value")
            
            if not all([device_id, entity, operator is not None, value is not None]):
                return False
            
            # Get cached state
            device_state = self._device_states.get(device_id, {})
            current_value = device_state.get(entity)
            
            if current_value is None:
                return False
            
            op_func = OPERATORS.get(operator)
            if not op_func:
                return False
            
            try:
                return op_func(current_value, value)
            except (ValueError, TypeError):
                return False
        
        return False
    
    async def _execute_actions_async(self, rule_id: str, rule_name: str, actions: List[dict]):
        """Execute action sequence asynchronously, supporting real delays."""
        try:
            logger.info(f"▶ Starting action sequence for '{rule_name}'")
            await self._run_action_list(actions)
            logger.info(f"✔ Completed action sequence for '{rule_name}'")
        except asyncio.CancelledError:
            logger.info(f"⏹ Cancelled action sequence for '{rule_name}'")
            raise
        except Exception as e:
            logger.error(f"Error executing actions for '{rule_name}': {e}")
        finally:
            self._running_tasks.pop(rule_id, None)

    async def _run_action_list(self, actions: List[dict]):
        """Run a list of actions sequentially (async)."""
        for action in actions:
            action_type = action.get("type")
            
            if action_type == "device_action":
                self._publish_device_action(action)
            
            elif action_type == "delay":
                try:
                    seconds = max(0.0, float(action.get("seconds", 0)))
                except (ValueError, TypeError):
                    logger.warning(f"Invalid delay seconds: {action.get('seconds')!r}")
                    seconds = 0.0
                if seconds > 0:
                    logger.info(f"⏳ Waiting {seconds}s...")
                    await asyncio.sleep(seconds)
                    logger.info("⏳ Delay complete")
            
            elif action_type == "choose":
                await self._run_choose(action)
            
            elif action_type == "if":
                await self._run_if(action)
            
            elif action_type == "condition":
                if not self._check_condition_action(action):
                    logger.info("Condition action failed, stopping sequence")
                    break
            
            else:
                logger.warning(f"Unknown action type: {action_type}")

    def _execute_actions_sync(self, actions: List[dict]):
        """Fallback synchronous execution (no delay support)."""
        for action in actions:
            action_type = action.get("type")
            if action_type == "device_action":
                self._publish_device_action(action)
            elif action_type == "delay":
                logger.warning(f"Delay skipped (no event loop): {action.get('seconds', 0)}s")
            elif action_type == "condition":
                if not self._check_condition_action(action):
                    break
    
    def _publish_device_action(self, action: dict):
        """Build and publish an MQTT command from a device_action."""
        device_id = action.get("device_id")
        entity = action.get("entity", "state")
        value = action.get("value")
        
        if not device_id or value is None:
            return

        if not isinstance(device_id, str) or any(ch in device_id for ch in ("/", "+", "#", "\x00")) or device_id.strip().lower() == "bridge":
            logger.warning(f"Rejected invalid MQTT device_id in automation action: {device_id!r}")
            return
        
        if not self._mqtt_client:
            logger.error("No MQTT client set — cannot publish action")
            return
        
        topic = f"zigbee2mqtt/{device_id}/set"
        payload = json.dumps({entity: value})
        logger.info(f"Automation action → {topic}: {payload}")
        self._mqtt_client.publish(topic, payload)
    
    async def _run_choose(self, action: dict):
        """Execute choose block: test conditions and run first matching choice."""
        choices = action.get("choices", [])
        default = action.get("default", [])
        
        for choice in choices:
            choice_conditions = choice.get("conditions", [])
            if self._check_conditions({"conditions": choice_conditions}):
                await self._run_action_list(choice.get("sequence", []))
                return
        
        # No choice matched, execute default
        await self._run_action_list(default)
    
    async def _run_if(self, action: dict):
        """Execute if-then-else block."""
        conditions = action.get("conditions", [])
        then_actions = action.get("then", [])
        else_actions = action.get("else", [])
        
        if self._check_conditions({"conditions": conditions}):
            await self._run_action_list(then_actions)
        else:
            await self._run_action_list(else_actions)
    
    def _check_condition_action(self, action: dict) -> bool:
        """Check if condition action passes."""
        conditions = action.get("conditions", [])
        return self._check_conditions({"conditions": conditions})
