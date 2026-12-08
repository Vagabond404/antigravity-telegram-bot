"""
config.py - Universal Cross-Platform Configuration Engine for Antigravity Telegram Bot
Supports Windows (10/11/Server), Linux (Ubuntu/Debian/Armbian/Oracle/Arch), and macOS.
Zero hardcoded personal data — 100% public-repository safe.
"""

import os
import sys
import json
import socket
import shutil
import logging
import tempfile
from pathlib import Path
from typing import Optional, Dict, Any, List
from dotenv import load_dotenv

logger = logging.getLogger("config")

IS_WINDOWS = (os.name == "nt")
IS_MACOS = (sys.platform == "darwin")
IS_LINUX = not IS_WINDOWS and not IS_MACOS

# Prioritize IPv4 (AF_INET) over IPv6 (AF_INET6) to prevent [Errno 101] Network is unreachable
# on Linux/Armbian boxes where IPv6 AAAA records exist (e.g. api.telegram.org) but IPv6 routing is absent.
_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_preferred_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    res = _orig_getaddrinfo(host, port, family, type, proto, flags)
    ipv4 = [r for r in res if r[0] == socket.AF_INET]
    ipv6 = [r for r in res if r[0] != socket.AF_INET]
    return ipv4 + ipv6 if ipv4 else res


socket.getaddrinfo = _ipv4_preferred_getaddrinfo

# Base directory: defaults to current script directory, or BOT_BASE_DIR if specified
_script_dir = Path(__file__).resolve().parent
BASE_DIR = Path(os.getenv("BOT_BASE_DIR", str(_script_dir))).resolve()
BASE_DIR.mkdir(parents=True, exist_ok=True)

ENV_FILE = BASE_DIR / ".env"
if ENV_FILE.exists():
    load_dotenv(ENV_FILE, override=True)
else:
    load_dotenv()

# Temporary directory for media downloads & transient files (cross-platform safe)
TEMP_DIR = BASE_DIR / "tmp"
TEMP_DIR.mkdir(parents=True, exist_ok=True)

# Default Compartmentalized Workspace directory for the agent (prevents touching outside personal folders)
_raw_ws = os.getenv("WORKSPACE_DIR", "").strip()
if _raw_ws and (not IS_WINDOWS or not _raw_ws.startswith("/")):
    _ws_candidate = Path(_raw_ws)
else:
    # Safe default: dedicated 'workspace' subfolder inside bot base directory
    _ws_candidate = BASE_DIR / "workspace"

try:
    _ws_candidate.mkdir(parents=True, exist_ok=True)
except Exception:
    _ws_candidate = BASE_DIR

WORKSPACE_DIR = _ws_candidate.resolve()


def is_path_safe_in_workspace(target_path: Path, workspace_dir: Optional[Path] = None, extra_dirs: Optional[List[Path]] = None) -> bool:
    """
    Verify whether target_path resides within the workspace or explicitly allowed extra directories.
    Protects user's system from accidental edits/reads outside the project sandbox.
    """
    ws = (workspace_dir or WORKSPACE_DIR).resolve()
    try:
        resolved = target_path.resolve()
        if resolved == ws or ws in resolved.parents:
            return True
        if extra_dirs:
            for ed in extra_dirs:
                ed_res = Path(ed).resolve()
                if resolved == ed_res or ed_res in resolved.parents:
                    return True
        return False
    except Exception:
        return False



def find_agy_binary(configured_path: Optional[str] = None) -> Optional[str]:
    """
    Locate the Antigravity CLI ('agy' / 'agy.exe') binary across Windows, Linux, and macOS.
    Checks:
      1. Explicitly configured path or AGY_BIN_PATH env variable
      2. System PATH via shutil.which
      3. Standard Windows installation directories (%LOCALAPPDATA%\\agy\\bin\\agy.exe)
      4. Standard Unix installation directories (~/.local/bin/agy, /usr/local/bin/agy)
    """
    candidates: List[str] = []
    if configured_path:
        candidates.append(configured_path.strip())
    env_bin = os.getenv("AGY_BIN_PATH", "").strip()
    if env_bin:
        candidates.append(env_bin)

    for c in candidates:
        if not c:
            continue
        # Avoid Unix hardcoded default on Windows
        if IS_WINDOWS and c.startswith("/"):
            continue
        resolved = shutil.which(c)
        if resolved:
            return resolved
        p = Path(c)
        if p.is_file():
            return str(p.resolve())

    # Search standard PATH
    for name in ("agy.exe", "agy") if IS_WINDOWS else ("agy",):
        found = shutil.which(name)
        if found:
            return found

    # Search known platform-specific locations
    search_paths: List[Path] = []
    if IS_WINDOWS:
        local_app_data = os.getenv("LOCALAPPDATA", "")
        user_profile = os.getenv("USERPROFILE", str(Path.home()))
        if local_app_data:
            search_paths.append(Path(local_app_data) / "agy" / "bin" / "agy.exe")
            search_paths.append(Path(local_app_data) / "Programs" / "agy" / "agy.exe")
        search_paths.append(Path(user_profile) / ".local" / "bin" / "agy.exe")
        search_paths.append(Path(user_profile) / "AppData" / "Local" / "agy" / "bin" / "agy.exe")
    else:
        home = Path.home()
        search_paths.extend([
            home / ".local" / "bin" / "agy",
            Path("/usr/local/bin/agy"),
            Path("/root/.local/bin/agy"),
            Path("/usr/bin/agy"),
            Path("/opt/antigravity/bin/agy"),
        ])

    for sp in search_paths:
        try:
            if sp.is_file():
                return str(sp.resolve())
        except Exception:
            continue

    return None


TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
_raw_user = os.getenv("ALLOWED_USER_ID", "").strip()
ALLOWED_USER_ID = int(_raw_user) if _raw_user.isdigit() else 0

AGY_BIN_PATH = find_agy_binary() or ("agy.exe" if IS_WINDOWS else "agy")

# Locales Directory for Dynamic Translation Persistence
LOCALES_DIR = BASE_DIR / "locales"
LOCALES_DIR.mkdir(parents=True, exist_ok=True)

# Account Tier Definitions for Google Antigravity
ACCOUNT_TIER_AUTO = "auto"
ACCOUNT_TIER_FREE = "free"
ACCOUNT_TIER_PRO = "pro"
ACCOUNT_TIER_ULTRA = "ultra"
VALID_ACCOUNT_TIERS = [ACCOUNT_TIER_AUTO, ACCOUNT_TIER_FREE, ACCOUNT_TIER_PRO, ACCOUNT_TIER_ULTRA]

# Antigravity AI Model Families (distinct quota categories)
MODEL_FAMILIES: Dict[str, List[str]] = {
    "gemini": [
        "gemini-3.8-flash-low",
        "gemini-3.8-flash-medium",
        "gemini-3.8-flash-high",
    ],
    "hydrogen": [
        "gemini-4-hydrogen-low",
        "gemini-4-hydrogen-medium",
        "gemini-4-hydrogen-high",
        "gemini-4-hydrogen-xhigh",
    ],
    "neon": [
        "gemini-4-neon-low",
        "gemini-4-neon-medium",
        "gemini-4-neon-high",
        "gemini-4-neon-xhigh",
    ],
    "carbon": [
        "gemini-4-carbon-low",
        "gemini-4-carbon-medium",
        "gemini-4-carbon-high",
        "gemini-4-carbon-xhigh",
    ],
    "argon": [
        "gemini-4-argon-low",
        "gemini-4-argon-medium",
        "gemini-4-argon-high",
    ],
    "orchestrator": [
        "gemini-pro-orchestrator-neon",
        "gemini-pro-orchestrator",
        "gemini-pro-orchestrator-argon",
        "gemini-pro-orchestrator-g1-pro",
    ],
    "claude": [
        "claude-sonnet-5-5-low",
        "claude-sonnet-5-5-medium",
        "claude-sonnet-5-5-high",
        "claude-opus-5-5-low",
        "claude-opus-5-5-medium",
        "claude-opus-5-5-high",
    ],
    "other": [
        "gpt-oss-120b-medium",
    ],
}


def get_model_family(model_name: str) -> str:
    """Return the Antigravity model family ('gemini', 'hydrogen', 'neon', 'carbon', 'argon', 'orchestrator', 'claude', or 'other')."""
    m = (model_name or "").lower()
    if "orchestrator" in m:
        return "orchestrator"
    if "hydrogen" in m:
        return "hydrogen"
    if "neon" in m:
        return "neon"
    if "carbon" in m:
        return "carbon"
    if "argon" in m:
        return "argon"
    if "claude" in m:
        return "claude"
    if "flash" in m or "gemini" in m:
        return "gemini"
    return "other"


# State & Configuration Files
SETTINGS_FILE = BASE_DIR / "settings.json"
CUSTOM_COMMANDS_FILE = BASE_DIR / "custom_commands.json"
CONVERSATIONS_FILE = BASE_DIR / "conversations.json"
TRANSIENT_MSGS_FILE = TEMP_DIR / "tg_transient_msgs.json"
TURN_SENT_FILES_FILE = TEMP_DIR / "tg_turn_sent_files.json"

DEFAULT_SETTINGS: Dict[str, Any] = {
    "agent_name": os.getenv("AGENT_NAME", "Antigravity Agent"),
    "mode": "auto-approve",           # "auto-approve" (--dangerously-skip-permissions), "accept-edits", "plan"
    "model": "auto",                  # Dynamically synced with `agy models` (auto-routes flash for speed / argon for code)
    "account_tier": "auto",           # "auto" (auto-detect), "free", "pro", "ultra"
    "effort": "auto",                 # "auto", "low", "medium", "high", "xhigh", "max"
    "timeout": 600,                   # Timeout in seconds (0 = infinite)
    "sandbox": False,                 # Run with --sandbox terminal restrictions
    "multi_agent": True,              # Enable multi-agent / subagent swarm capabilities
    "agent_profile": "",              # Optional --agent flag value
    "remote_control": False,          # Enable --remote-control session flag
    "verbosity": "normal",            # "compact", "normal", "detailed"
    "auto_send_files": True,          # Automatically send generated files/images/videos/audio to Telegram
    "workspace_dir": str(WORKSPACE_DIR),
    "extra_dirs": [],                 # Additional directories passed via --add-dir
    "custom_instructions": "",        # Optional custom system prompt instructions set from Telegram
    "agent_creation_autonomy": "ask", # "ask" (prompt with buttons), "auto" (creates & notifies), "off" (blocked)
}


def load_settings() -> Dict[str, Any]:
    if SETTINGS_FILE.exists():
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                merged = {**DEFAULT_SETTINGS, **data}
                # Ensure workspace_dir is valid on current OS
                ws = merged.get("workspace_dir", "")
                if not ws or (IS_WINDOWS and ws.startswith("/")) or not Path(ws).exists():
                    merged["workspace_dir"] = str(WORKSPACE_DIR)
                return merged
        except Exception as e:
            logger.error(f"Error loading settings: {e}")
    return DEFAULT_SETTINGS.copy()


def save_settings(new_settings: Dict[str, Any]) -> bool:
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(new_settings, f, indent=2, ensure_ascii=False)
        tmp.replace(SETTINGS_FILE)
        return True
    except Exception as e:
        logger.error(f"Error saving settings: {e}")
        return False


def update_env_var(key: str, value: str) -> bool:
    """Safely add or update a key=value pair in the .env file."""
    try:
        lines: List[str] = []
        found = False
        if ENV_FILE.exists():
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                lines = f.readlines()

        new_lines: List[str] = []
        for line in lines:
            if line.strip().startswith(f"{key}="):
                new_lines.append(f"{key}={value}\n")
                found = True
            else:
                new_lines.append(line)
        if not found:
            if new_lines and not new_lines[-1].endswith("\n"):
                new_lines[-1] += "\n"
            new_lines.append(f"{key}={value}\n")

        with open(ENV_FILE, "w", encoding="utf-8") as f:
            f.writelines(new_lines)
        os.environ[key] = str(value)
        return True
    except Exception as e:
        logger.error(f"Error updating .env key {key}: {e}")
        return False


def update_allowed_user(user_id: int) -> None:
    global ALLOWED_USER_ID
    ALLOWED_USER_ID = int(user_id)
    update_env_var("ALLOWED_USER_ID", str(user_id))


def load_conversations() -> List[Dict[str, Any]]:
    """Load recent Antigravity CLI conversation history metadata."""
    if CONVERSATIONS_FILE.exists():
        try:
            with open(CONVERSATIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return data
        except Exception as e:
            logger.warning(f"Error loading conversations: {e}")
    return []


def record_conversation(
    conversation_id: str,
    prompt_preview: str,
    model: str,
    tokens: int = 0
) -> None:
    """Record or update a conversation entry in conversations.json (keeps last 25)."""
    if not conversation_id:
        return
    import datetime
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    convs = load_conversations()
    existing = next((c for c in convs if c.get("id") == conversation_id), None)
    clean_preview = " ".join(prompt_preview.strip().split())[:80]
    if existing:
        existing["updated_at"] = now_str
        existing["model"] = model
        existing["turns"] = int(existing.get("turns", 1)) + 1
        existing["total_tokens"] = int(existing.get("total_tokens", 0)) + int(tokens)
        if clean_preview and not existing.get("title"):
            existing["title"] = clean_preview
    else:
        convs.insert(0, {
            "id": conversation_id,
            "title": clean_preview or "Nouvelle session",
            "model": model,
            "created_at": now_str,
            "updated_at": now_str,
            "turns": 1,
            "total_tokens": int(tokens),
        })
    convs = convs[:25]
    try:
        with open(CONVERSATIONS_FILE, "w", encoding="utf-8") as f:
            json.dump(convs, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning(f"Error saving conversations: {e}")


# Curated catalog of Recommended MCP Servers for Antigravity Telegram Agent
_NPX_CMD = "npx.cmd" if (IS_WINDOWS and shutil.which("npx.cmd")) else "npx"

RECOMMENDED_MCP_SERVERS: List[Dict[str, Any]] = [
    {
        "id": "playwright",
        "title": "Playwright MCP (Browser Navigation & Screenshots)",
        "description": "Full headless browser control (clicks, forms, single-page JS apps, screenshots) — Official Microsoft",
        "command": _NPX_CMD,
        "args": ["-y", "@playwright/mcp@latest", "--headless"],
        "env_key": None,
        "default_selected": True,
    },
    {
        "id": "firecrawl",
        "title": "Firecrawl MCP (Web Scraping & Markdown Extraction)",
        "description": "Converts any web page into clean Markdown, crawls full sites and extracts structured web data",
        "command": _NPX_CMD,
        "args": ["-y", "firecrawl-mcp"],
        "env_key": "FIRECRAWL_API_KEY",
        "env_prompt": "Firecrawl API key (optional, from firecrawl.dev — Press Enter to configure later)",
        "default_selected": True,
    },
    {
        "id": "docker",
        "title": "Docker MCP (Containers, Logs & Docker Stacks)",
        "description": "Control Docker containers, images, volumes, networks, and logs directly through Telegram",
        "command": _NPX_CMD,
        "args": ["-y", "@quantgeekdev/docker-mcp"],
        "env_key": None,
        "default_selected": True,
    },
    {
        "id": "context7",
        "title": "Context7 MCP (Real-Time Code Documentation)",
        "description": "Injects up-to-date official documentation for any library or framework (React, FastAPI, PyTorch, etc.)",
        "command": _NPX_CMD,
        "args": ["-y", "@upstash/context7-mcp"],
        "env_key": None,
        "default_selected": True,
    },
    {
        "id": "sequential-thinking",
        "title": "Sequential Thinking MCP (Advanced Multi-Step Reasoning)",
        "description": "Structured problem decomposition with dynamic thought revisitation and branching logic",
        "command": _NPX_CMD,
        "args": ["-y", "@modelcontextprotocol/server-sequential-thinking"],
        "env_key": None,
        "default_selected": True,
    },
    {
        "id": "github",
        "title": "GitHub MCP (Repositories, Pull Requests, Issues & Code)",
        "description": "Complete management of GitHub repositories, branches, commits, Issues, and Pull Requests",
        "command": _NPX_CMD,
        "args": ["-y", "@modelcontextprotocol/server-github"],
        "env_key": "GITHUB_PERSONAL_ACCESS_TOKEN",
        "env_prompt": "GitHub Personal Access Token (optional — Press Enter to skip)",
        "default_selected": False,
    },
]


def ensure_default_skill_installed() -> Optional[str]:
    """
    Ensure the built-in `telegram-bot-mastery` skill and `AGENTS.md` rules are installed both:
      1. In the repository workspace (`.agents/skills/telegram-bot-mastery/SKILL.md`)
      2. Globally in `~/.gemini/config/skills/telegram-bot-mastery/SKILL.md`
    so the AI agent always knows how to master the Telegram bot regardless of its active CWD.
    """
    repo_skill = BASE_DIR / ".agents" / "skills" / "telegram-bot-mastery" / "SKILL.md"
    if not repo_skill.is_file():
        return None

    try:
        global_skill_dir = Path.home() / ".gemini" / "config" / "skills" / "telegram-bot-mastery"
        global_skill_dir.mkdir(parents=True, exist_ok=True)
        global_skill_file = global_skill_dir / "SKILL.md"
        shutil.copy2(repo_skill, global_skill_file)
        return str(global_skill_file)
    except Exception as e:
        logger.debug(f"Could not sync global skill: {e}")
        return str(repo_skill)

