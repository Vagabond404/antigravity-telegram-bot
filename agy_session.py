"""
agy_session.py - Persistent Antigravity CLI Session Manager (stream-json)
Maintains a warm, persistent `agy` process running via stdin/stdout stream-json.
Eliminates process spawn/teardown overhead, enables prompt cache hits,
provides strict 1-turn-at-a-time request queueing, and guarantees crash-resilience.
"""

import os
import sys
import json
import signal
import asyncio
import logging
import subprocess
from pathlib import Path
from typing import Optional, Callable, Dict, Any, Tuple, List

import config
from config import BASE_DIR, IS_WINDOWS, find_agy_binary, record_conversation

logger = logging.getLogger("agy_session")

QUOTA_ERROR_KEYWORDS = [
    "resource_exhausted",
    "resource has been exhausted",
    "quota exceeded",
    "quota reached",
    "insufficient_quota",
    "rate_limit_exceeded",
    "rate limit exceeded",
    "rate limit",
    "rate-limit",
    "too many requests",
    "token limit exhausted",
    "token limit",
    "token quota",
    "capacity exhausted",
    "exhausted your capacity",
    "out of credits",
    "credit limit",
    "no credits remaining",
    "credits exhausted",
    "credit balance",
    "429",
    "crédit",
    "crédits",
    "épuisé",
    "quota dépassé",
    "capacité épuisée",
    "capacité",
    "veuillez patienter",
    "try again in",
    "resets in",
    "reset in",
]


def is_quota_error(error_msg: str) -> bool:
    if not error_msg:
        return False
    lower = str(error_msg).lower()
    return any(k in lower for k in QUOTA_ERROR_KEYWORDS)


CONNECTION_ERROR_KEYWORDS = [
    "stream idle timeout",
    "context deadline exceeded",
    "connection reset",
    "broken pipe",
    "connection refused",
    "network is unreachable",
    "transport error",
    "http2",
    "deadline_exceeded",
    "socket closed",
    "eof",
    "api error (attempt",
    "the stream was interrupted",
    "stream was interrupted",
    "stream interrupted",
    "the connection to the agent was interrupted",
    "connection to the agent was interrupted",
    "conversation update stream lost",
    "subscriber fell behind updates",
    "stalled for",
    "stream failed",
]

SAFETY_ERROR_KEYWORDS = [
    "blocked by content safety filters",
    "content safety filters",
    "prohibited use policy",
    "prohibited content",
    "sensitive words that violate",
    "sensitive words",
    "safety filter",
    "safety settings",
    "finish_reason: safety",
    "finishreason: safety",
    "candidate was blocked",
    "safety policy",
]


def is_safety_error(error_msg: str) -> bool:
    if not error_msg:
        return False
    lower = str(error_msg).lower()
    return any(k in lower for k in SAFETY_ERROR_KEYWORDS)


def is_connection_error(error_msg: str) -> bool:
    if not error_msg:
        return False
    lower = str(error_msg).lower()
    return any(k in lower for k in CONNECTION_ERROR_KEYWORDS)


def _build_agy_env(extra_env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Build environment variables for `agy` subprocesses across CLI and systemd."""
    env = {
        **os.environ,
        "TERM": "dumb",
        "NO_COLOR": "1",
        "PYTHONUNBUFFERED": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HOME": os.environ.get("HOME") or str(Path.home()),
    }
    if extra_env:
        env.update(extra_env)
    if not IS_WINDOWS:
        env.setdefault("SSH_CONNECTION", "1")
        env.setdefault("NODE_OPTIONS", "--dns-result-order=ipv4first")
    return env


class AgySession:
    """
    Manages a single long-lived `agy` process communicating via NDJSON (stream-json).
    Thread-safe and async-safe request queueing ensures only 1 turn executes at a time.
    """

    def __init__(self, session_key: str = "default", default_workspace: Optional[Path] = None):
        self.session_key = session_key
        self._process: Optional[asyncio.subprocess.Process] = None
        self._lock = asyncio.Lock()
        self._turn_in_progress: bool = False
        self._current_model: str = ""
        self._current_mode: str = "auto-approve"
        self._current_effort: str = "auto"
        self._current_workspace: Path = default_workspace or config.WORKSPACE_DIR
        self._active_conversation_id: Optional[str] = None
        self._has_active_session: bool = False
        self._needs_restart: bool = False

        # Session metrics
        self.last_usage: Dict[str, Any] = {}
        self.session_total_tokens: int = 0
        self.session_turns: int = 0

        # Background reader task
        self._stdout_reader_task: Optional[asyncio.Task] = None
        self._stderr_reader_task: Optional[asyncio.Task] = None
        self._event_queue: asyncio.Queue[Optional[dict]] = asyncio.Queue()
        self._stderr_buffer: List[str] = []
        self._is_aborted: bool = False

    @property
    def is_alive(self) -> bool:
        return self._process is not None and self._process.returncode is None

    @property
    def is_running(self) -> bool:
        return self._turn_in_progress

    @property
    def active_conversation_id(self) -> Optional[str]:
        return self._active_conversation_id

    @property
    def has_active_session(self) -> bool:
        return self._has_active_session

    @has_active_session.setter
    def has_active_session(self, val: bool) -> None:
        self._has_active_session = bool(val)

    def set_conversation(self, conversation_id: str) -> None:
        self._active_conversation_id = conversation_id.strip() if conversation_id else None
        self._has_active_session = bool(self._active_conversation_id)
        logger.info(f"Switched session conversation to: {self._active_conversation_id}")

    def reset_session(self) -> None:
        self._has_active_session = False
        self._active_conversation_id = None
        self._needs_restart = True
        self.last_usage = {}
        self.session_total_tokens = 0
        self.session_turns = 0
        logger.info(f"Agy persistent session ({self.session_key}) reset.")

    async def reset(self) -> None:
        """Reset session state and cleanly terminate running agy subprocess."""
        self.reset_session()
        await self._stop_process()

    async def ensure_warm_process(self, settings: dict, force_restart: bool = False) -> bool:
        """
        Start or verify the warm `agy` background process.
        Restarts if configuration changed (e.g. model or mode) or reset requested.
        """
        model = settings.get("model", "gemini-4-hydrogen-medium")
        if model == "auto" or not model:
            model = "gemini-4-hydrogen-medium"
        mode = settings.get("mode", "auto-approve")
        effort = settings.get("effort", "auto")
        ws_dir = Path(settings.get("workspace_dir", str(config.WORKSPACE_DIR)))

        needs_restart = (
            force_restart
            or self._needs_restart
            or not self.is_alive
            or (self._current_model and self._current_model != model)
            or (self._current_mode and self._current_mode != mode)
            or (self._current_workspace and self._current_workspace != ws_dir)
        )

        if not needs_restart:
            return True

        await self._stop_process()

        bin_path = find_agy_binary(config.AGY_BIN_PATH)
        if not bin_path:
            logger.error("Antigravity binary (agy) not found!")
            return False

        cmd = [
            bin_path,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--model",
            model,
            "--print-timeout",
            "0s",
            "--print",
            "",
        ]

        if mode == "auto-approve":
            cmd.append("--dangerously-skip-permissions")
        elif mode == "plan":
            cmd.extend(["--mode", "plan"])
        else:
            cmd.extend(["--mode", "accept-edits"])

        if settings.get("sandbox", False):
            cmd.append("--sandbox")

        if effort and effort != "auto" and effort in ("low", "medium", "high", "xhigh", "max"):
            cmd.extend(["--effort", effort])

        if self._active_conversation_id:
            cmd.extend(["--conversation", self._active_conversation_id])

        ws = ws_dir if ws_dir.exists() else config.WORKSPACE_DIR

        extra_env: Dict[str, str] = {}
        if settings.get("user_id"):
            extra_env["AGY_USER_ID"] = str(settings["user_id"])
        if settings.get("chat_id"):
            extra_env["TG_TARGET_CHAT_ID"] = str(settings["chat_id"])
        if settings.get("bot_token"):
            extra_env["TG_BOT_TOKEN"] = str(settings["bot_token"])

        popen_kwargs: Dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": str(ws),
            "env": _build_agy_env(extra_env),
        }
        if IS_WINDOWS:
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True

        try:
            logger.info(f"Spawning warm agy session: {' '.join(cmd)}")
            proc = await asyncio.create_subprocess_exec(*cmd, **popen_kwargs)
            self._process = proc
            self._current_model = model
            self._current_mode = mode
            self._current_effort = effort
            self._current_workspace = ws
            self._stderr_buffer = []

            # Launch async stream reader tasks
            self._event_queue = asyncio.Queue(maxsize=10000)
            self._stdout_reader_task = asyncio.create_task(self._stdout_loop(proc))
            self._stderr_reader_task = asyncio.create_task(self._stderr_loop(proc))

            # Wait for init event with a short timeout
            init_event = await self._wait_for_init_event(timeout=15.0)
            if init_event:
                conv_id = init_event.get("conversation_id")
                if conv_id and not self._active_conversation_id:
                    self._active_conversation_id = conv_id
                logger.info(f"Warm agy session initialized successfully (conv_id={conv_id})")
                return True
            else:
                logger.warning("No init event received from agy session; proceeding anyway.")
                return True

        except Exception as e:
            logger.error(f"Failed to start warm agy session: {e}")
            await self._stop_process()
            return False

    async def _wait_for_init_event(self, timeout: float = 15.0) -> Optional[dict]:
        """Read until the first 'init' event or timeout, stashing non-init items."""
        t_end = asyncio.get_event_loop().time() + timeout
        stash: List[dict] = []
        found_init = None
        while asyncio.get_event_loop().time() < t_end:
            try:
                item = await asyncio.wait_for(self._event_queue.get(), timeout=0.5)
                if item is None:
                    break
                if item.get("event") == "init":
                    found_init = item
                    break
                stash.append(item)
            except asyncio.TimeoutError:
                if not self.is_alive:
                    break
                continue

        # Put back non-init items so they are processed in order
        for it in stash:
            await self._event_queue.put(it)

        return found_init

    async def _stdout_loop(self, proc: asyncio.subprocess.Process):
        """Continuously read NDJSON lines from stdout and dispatch to queue."""
        try:
            while proc.returncode is None and proc.stdout:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                raw_str = line_bytes.decode("utf-8", errors="replace").strip()
                if not raw_str:
                    continue
                try:
                    data = json.loads(raw_str)
                    await self._event_queue.put(data)
                except json.JSONDecodeError:
                    # Non-json output fallback
                    await self._event_queue.put({"event": "raw_output", "text": raw_str})
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"Agy session stdout loop ended: {e}")
        finally:
            await self._event_queue.put(None)

    async def _stderr_loop(self, proc: asyncio.subprocess.Process):
        """Continuously collect stderr messages."""
        try:
            while proc.returncode is None and proc.stderr:
                err_bytes = await proc.stderr.readline()
                if not err_bytes:
                    break
                err_str = err_bytes.decode("utf-8", errors="replace").strip()
                if err_str:
                    self._stderr_buffer.append(err_str)
                    if len(self._stderr_buffer) > 200:
                        self._stderr_buffer.pop(0)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"Agy session stderr loop ended: {e}")

    async def _stop_process(self):
        """Terminate active agy process cleanly."""
        self._needs_restart = False
        for t in (self._stdout_reader_task, self._stderr_reader_task):
            if t and not t.done():
                t.cancel()

        proc = self._process
        self._process = None
        self._turn_in_progress = False

        if proc is not None and proc.returncode is None:
            logger.info(f"Terminating agy session process PID={proc.pid}...")
            try:
                if IS_WINDOWS:
                    try:
                        kill_proc = await asyncio.create_subprocess_exec(
                            "taskkill", "/F", "/T", "/PID", str(proc.pid),
                            stdout=asyncio.subprocess.DEVNULL,
                            stderr=asyncio.subprocess.DEVNULL,
                        )
                        await asyncio.wait_for(kill_proc.wait(), timeout=3.0)
                    except Exception:
                        pass
                    if proc.returncode is None:
                        proc.kill()
                else:
                    try:
                        pgid = os.getpgid(proc.pid)
                        os.killpg(pgid, signal.SIGINT)
                        await asyncio.sleep(0.2)
                        if proc.returncode is None:
                            os.killpg(pgid, signal.SIGKILL)
                    except Exception:
                        if proc.returncode is None:
                            proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except Exception as e:
                logger.debug(f"Process termination detail: {e}")

    async def stop(self):
        """Terminate active agy subprocess cleanly."""
        await self._stop_process()

    async def abort(self) -> bool:
        """Interrupt and abort current execution immediately."""
        self._is_aborted = True
        try:
            self._event_queue.put_nowait(None)
        except Exception:
            pass
        if not self._turn_in_progress and not self.is_alive:
            return False
        logger.warning("User requested turn abort. Stopping persistent agy session...")
        await self._stop_process()
        self._turn_in_progress = False
        return True

    async def execute_turn(
        self,
        prompt: str,
        settings: dict,
        on_update: Optional[Callable] = None,
        on_tool_call: Optional[Callable] = None,
        on_tool_result: Optional[Callable] = None,
        timeout: float = 600.0,
    ) -> Tuple[str, bool, bool]:
        """
        Execute one prompt turn on the persistent agy process.
        Returns: (final_response_text, is_success, is_quota_error)
        """
        async with self._lock:
            self._turn_in_progress = True
            self._is_aborted = False
            self._stderr_buffer.clear()
            try:
                from config import TURN_SENT_FILES_FILE
                TURN_SENT_FILES_FILE.unlink(missing_ok=True)
            except Exception:
                pass
            try:
                ok = await self.ensure_warm_process(settings)
                if not ok or not self.is_alive or not self._process or not self._process.stdin:
                    return ("❌ Impossible d'initialiser la session Antigravity CLI.", False, False)

                # Format user input payload according to agy stream-json spec
                input_payload = {
                    "event": "user",
                    "message": {
                        "content": prompt
                    }
                }
                raw_payload = json.dumps(input_payload, ensure_ascii=False) + "\n"

                # Send turn payload
                self._process.stdin.write(raw_payload.encode("utf-8"))
                await self._process.stdin.drain()

                accumulated_text: List[str] = []
                final_response: str = ""
                got_success = False
                current_action = "🧠 Analyzing..."
                pending_tools: Dict[str, Dict[str, Any]] = {}
                active_tool_name: str = ""
                active_tool_start_time: Optional[float] = None
                t_start = asyncio.get_event_loop().time()
                ui_last_rendered = ""

                # Background task to push periodic UI updates
                ui_active = True

                async def ui_push_task():
                    nonlocal ui_last_rendered
                    while ui_active:
                        try:
                            await asyncio.sleep(3.5)
                            if on_update:
                                full = "".join(accumulated_text).strip()
                                if full != ui_last_rendered or current_action:
                                    ui_last_rendered = full
                                    await on_update(full, current_action)
                        except asyncio.CancelledError:
                            break
                        except Exception as ex:
                            logger.debug(f"UI push task non-fatal: {ex}")

                ui_task = asyncio.create_task(ui_push_task())

                try:
                    while True:
                        if self._is_aborted:
                            return ("🛑 Execution stopped by user.", False, False)

                        now = asyncio.get_event_loop().time()
                        total_elapsed = now - t_start

                        # Global timeout enforcement (only if timeout > 0, 0 = infinite)
                        if timeout > 0 and total_elapsed >= timeout:
                            await self.abort()
                            return (f"⏱️ Turn execution timeout ({int(timeout)}s).", False, False)

                        # Check if any active tool has been hanging with zero progress
                        if active_tool_start_time is not None:
                            tool_elapsed = now - active_tool_start_time
                            # Passive file reading tools watchdog (read_file, view_file)
                            if active_tool_name in ("read_file", "view_file"):
                                file_limit = min(timeout, 180.0) if timeout > 0 else 180.0
                                if tool_elapsed >= file_limit:
                                    logger.warning(f"File reading tool '{active_tool_name}' hanging for {tool_elapsed:.1f}s. Aborting turn...")
                                    await self.abort()
                                    return (f"⏱️ File tool timed out ({active_tool_name} > {int(file_limit)}s). Turn aborted.", False, False)
                            else:
                                # Active execution commands (run_command, etc.):
                                # Respect the configured turn timeout (from /settings). If timeout is 0 (infinite), allow unlimited execution.
                                cmd_limit = float(timeout) if timeout > 0 else 0.0
                                if cmd_limit > 0 and tool_elapsed >= cmd_limit:
                                    logger.warning(f"Command '{active_tool_name}' hanging for {tool_elapsed:.1f}s (> {cmd_limit}s). Aborting turn...")
                                    await self.abort()
                                    limit_str = f"{int(cmd_limit // 3600)}h" if cmd_limit >= 3600 else f"{int(cmd_limit)}s"
                                    return (
                                        f"⏱️ Tool execution timed out ({active_tool_name} > {limit_str}). "
                                        "Command aborted to protect host system resources.",
                                        False,
                                        False,
                                    )

                        # Determine poll wait time
                        remaining_time = (timeout - total_elapsed) if timeout > 0 else 5.0
                        wait_sec = min(max(1.0, remaining_time), 5.0)
                        try:
                            event = await asyncio.wait_for(self._event_queue.get(), timeout=wait_sec)
                        except asyncio.TimeoutError:
                            if not self.is_alive:
                                break
                            continue

                        if event is None:
                            # Stream EOF
                            break

                        evt_type = event.get("event")

                        if evt_type == "init":
                            cid = event.get("conversation_id")
                            if cid:
                                self._active_conversation_id = cid

                        elif evt_type == "step_update":
                            su = event.get("step_update", {})
                            stype = su.get("step_type", "")
                            state = su.get("state", "")
                            sindex = su.get("step_index", 0)
                            step_cid = su.get("conversation_id", "")
                            is_subagent = bool(
                                step_cid
                                and self._active_conversation_id
                                and step_cid != self._active_conversation_id
                            )
                            subagent_model = su.get("model", "")
                            sub_prefix = f"🤖 [Sous-Agent {subagent_model}] " if (is_subagent and subagent_model) else ("🤖 [Sous-Agent] " if is_subagent else "")

                            if stype == "agent_response":
                                delta = su.get("text_delta", "")
                                thinking = su.get("thinking_delta", "") or su.get("thinking", "")
                                if delta and not is_subagent:
                                    accumulated_text.append(delta)
                                    current_action = ""
                                    active_tool_start_time = None
                                    active_tool_name = ""
                                elif thinking:
                                    current_action = f"{sub_prefix}🧠 Réflexion approfondie en cours..."
                                elif state == "ACTIVE" and not accumulated_text:
                                    current_action = f"{sub_prefix}🧠 Analyse & Réflexion..."

                            elif stype == "tool":
                                tool_name = su.get("tool_name") or su.get("tool_info", {}).get("name", "outil")
                                tool_info = su.get("tool_info", {}) or {}
                                tool_args = tool_info.get("parameters", {}) or tool_info.get("args", {}) or {}
                                call_id = f"{step_cid[:6]}_{sindex}" if step_cid else f"step_{sindex}"

                                if state == "ACTIVE":
                                    current_action = self._format_tool_action(tool_name, tool_args, sub_prefix)
                                    pending_tools[call_id] = {"name": tool_name, "args": tool_args}
                                    active_tool_name = tool_name
                                    active_tool_start_time = asyncio.get_event_loop().time()
                                    if on_tool_call:
                                        try:
                                            await on_tool_call(tool_name, tool_args, call_id)
                                        except Exception:
                                            pass

                                elif state == "DONE":
                                    output = tool_info.get("output", "") or tool_info.get("result", "") or ""
                                    is_err = su.get("is_error", False)
                                    p_tool = pending_tools.pop(call_id, {})
                                    tool_name = p_tool.get("name", tool_name)
                                    tool_args = p_tool.get("args", tool_args)
                                    current_action = ""
                                    if not pending_tools:
                                        active_tool_start_time = None
                                        active_tool_name = ""
                                    else:
                                        active_tool_start_time = asyncio.get_event_loop().time()
                                    if on_tool_result:
                                        try:
                                            await on_tool_result(tool_name, tool_args, str(output)[:500], call_id, is_err)
                                        except Exception:
                                            pass

                        elif evt_type == "result":
                            res = event.get("result", {})
                            status = res.get("status")
                            cid = res.get("conversation_id")
                            if cid:
                                self._active_conversation_id = cid

                            usage = res.get("usage", {})
                            if usage:
                                self.last_usage = usage
                                total_tok = int(usage.get("total_tokens", 0))
                                self.session_total_tokens += total_tok
                                self.session_turns += int(res.get("num_turns", 1))
                                record_conversation(
                                    conversation_id=self._active_conversation_id or "warm_session",
                                    prompt_preview=prompt[:120],
                                    model=self._current_model,
                                    tokens=total_tok,
                                )
                                try:
                                    from quota_manager import quota_mgr
                                    quota_mgr.record_usage(
                                        model=self._current_model or "agy",
                                        total_tokens=total_tok,
                                        input_tokens=int(usage.get("input_tokens", 0)),
                                        output_tokens=int(usage.get("output_tokens", 0)),
                                        thinking_tokens=int(usage.get("thinking_tokens", 0)),
                                    )
                                except Exception:
                                    pass

                            if status == "SUCCESS":
                                resp = res.get("response", "")
                                if resp:
                                    final_response = resp
                                else:
                                    final_response = "".join(accumulated_text).strip()
                                got_success = True
                                break
                            elif status == "ERROR":
                                err = res.get("error", "")
                                if is_quota_error(err):
                                    # Clear active conversation id on quota failure so fallback model doesn't inherit a corrupted trajectory
                                    self._active_conversation_id = None
                                    return (err, False, True)

                                # Check if deliverable files were already dispatched to Telegram during this turn
                                has_sent_deliverables = False
                                try:
                                    from config import TURN_SENT_FILES_FILE
                                    if TURN_SENT_FILES_FILE.exists():
                                        sent_list = json.loads(TURN_SENT_FILES_FILE.read_text(encoding="utf-8"))
                                        if sent_list:
                                            has_sent_deliverables = True
                                except Exception:
                                    pass

                                accumulated = "".join(accumulated_text).strip()
                                if has_sent_deliverables or len(accumulated) > 120:
                                    logger.warning(
                                        f"Turn ended with stream warning/error ('{err[:80]}'), but deliverables were sent or {len(accumulated)} chars produced. "
                                        "Recycling session and returning success."
                                    )
                                    await self._stop_process()
                                    self._has_active_session = False
                                    return (accumulated or "✅ Action completed with deliverable files sent.", True, False)

                                if is_safety_error(err):
                                    logger.warning(
                                        f"Content safety filter triggered: {err[:80]}. "
                                        "Stopping tainted agy process to clear corrupted trajectory..."
                                    )
                                    await self._stop_process()
                                    self._has_active_session = False
                                    self._active_conversation_id = None
                                    self._needs_restart = True
                                    return (err, False, False)

                                if is_connection_error(err):
                                    logger.warning(f"Connection dropped / stream idle timeout detected: {err}. Stopping stale process...")
                                    await self._stop_process()
                                    self._has_active_session = False
                                    return (err, False, False)
                                return (f"Antigravity Error: {err}", False, False)

                        elif evt_type == "raw_output":
                            raw_txt = event.get("text", "")
                            if raw_txt and not raw_txt.startswith("{"):
                                accumulated_text.append(raw_txt + "\n")

                finally:
                    ui_active = False
                    if not ui_task.done():
                        ui_task.cancel()

                if self._is_aborted:
                    return ("🛑 Execution stopped by user.", False, False)

                final_text = final_response or "".join(accumulated_text).strip()
                if got_success or final_text:
                    self._has_active_session = True
                    return (final_text or "✅ Action completed successfully.", True, False)

                if self._is_aborted:
                    return ("🛑 Execution stopped by user.", False, False)

                stderr_text = "\n".join(self._stderr_buffer).strip()
                err_msg = stderr_text or "The agy process stopped without response."
                if is_quota_error(err_msg):
                    self._active_conversation_id = None
                    return (err_msg, False, True)
                if is_safety_error(err_msg):
                    logger.warning(f"Safety error detected in stderr: {err_msg[:80]}. Stopping process...")
                    await self._stop_process()
                    self._has_active_session = False
                    self._active_conversation_id = None
                    self._needs_restart = True
                    return (err_msg, False, False)
                if is_connection_error(err_msg):
                    logger.warning(f"Connection dropped in stderr: {err_msg}. Stopping stale process...")
                    await self._stop_process()
                    self._has_active_session = False
                    return (err_msg, False, False)
                return (f"⚠️ CLI Error: {err_msg}", False, False)

            except Exception as e:
                if self._is_aborted:
                    return ("🛑 Execution stopped by user.", False, False)
                logger.error(f"Exception during execute_turn: {e}", exc_info=True)
                return (f"❌ Unexpected Error: {e}", False, False)
            finally:
                self._turn_in_progress = False
                self._is_aborted = False

    @staticmethod
    def _format_tool_action(tool_name: str, tool_args: dict, prefix: str = "") -> str:
        if tool_name == "run_command":
            cmd_line = tool_args.get("CommandLine", "")
            return f"{prefix}⚙️ Command: {cmd_line[:60]}"
        if tool_name in ("view_file", "read_file"):
            fpath = str(tool_args.get("Path") or tool_args.get("AbsolutePath", "")).replace("\\", "/")
            return f"{prefix}📄 Reading: {fpath.split('/')[-1]}"
        if tool_name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
            fpath = str(tool_args.get("Path") or tool_args.get("TargetFile", "")).replace("\\", "/")
            return f"{prefix}✏️ Writing: {fpath.split('/')[-1]}"
        if tool_name == "manage_task":
            act = tool_args.get("Action", "status")
            return f"{prefix}⏱️ Task Manager ({act})"
        if tool_name == "schedule":
            return f"{prefix}⏰ Scheduling Task"
        if tool_name == "search_marketplace":
            return f"{prefix}🛍️ Marketplace Search"
        if tool_name == "ask_question":
            return f"{prefix}❓ Asking Question"
        if tool_name == "search_web":
            q = tool_args.get("query", "")
            return f"{prefix}🔍 Web Search: {q[:45]}"
        if tool_name == "read_url_content":
            u = tool_args.get("Url", "")
            return f"{prefix}🌐 Fetching URL: {u[:45]}"
        if tool_name == "generate_image":
            p = tool_args.get("ImageName") or tool_args.get("Prompt", "")
            return f"{prefix}🎨 Image Generation: {str(p)[:40]}"
        if tool_name == "invoke_subagent":
            subs = tool_args.get("Subagents", [])
            if isinstance(subs, list) and subs:
                roles = ", ".join(str(s.get("Role", s.get("TypeName", "Agent"))) for s in subs[:3])
                return f"🤖 Invoking Subagent(s): {roles}"
            return "🤖 Invoking Subagent(s) in parallel..."
        if tool_name == "define_subagent":
            name = tool_args.get("name", "custom")
            return f"🧩 Defining Subagent: {name}"
        if tool_name == "manage_subagents":
            act = tool_args.get("Action", "list")
            return f"🤖 Managing Subagents ({act})..."
        if tool_name == "send_message":
            rec = str(tool_args.get("Recipient", ""))[:12]
            return f"💬 Messaging Subagent ({rec})..."
        if tool_name == "call_mcp_tool":
            srv = tool_args.get("ServerName", "MCP")
            tname = tool_args.get("ToolName", "")
            return f"{prefix}🔌 MCP [{srv}]: {tname}"
        if tool_name.startswith("browser_"):
            return f"{prefix}🌐 Browser: {tool_name.replace('browser_', '')}"
        return f"{prefix}🔧 Tool: {tool_name}"


class AgySessionPool:
    """Pool of warm agy processes keyed by user_id or workspace."""

    def __init__(self):
        self._sessions: Dict[str, AgySession] = {}
        self._lock = asyncio.Lock()

    def get_session(self, session_key: str = "default", default_workspace: Optional[Path] = None) -> AgySession:
        if session_key not in self._sessions:
            self._sessions[session_key] = AgySession(
                session_key=session_key,
                default_workspace=default_workspace,
            )
        return self._sessions[session_key]

    async def abort_all(self):
        for s in list(self._sessions.values()):
            try:
                await s.abort()
            except Exception:
                pass

    async def reset_session(self, session_key: str):
        if session_key in self._sessions:
            s = self._sessions[session_key]
            s.reset_session()
            await s._stop_process()

    async def close_all(self):
        for s in list(self._sessions.values()):
            try:
                await s._stop_process()
            except Exception:
                pass
        self._sessions.clear()


session_pool = AgySessionPool()
agy_session = session_pool.get_session("default")
