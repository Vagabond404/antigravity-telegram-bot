"""
command_manager.py - Dynamic Telegram Bot Command Manager for Antigravity Agent
Enables the AI agent and the user to create, list, execute, and delete custom Telegram commands.
Automatically synchronizes with Telegram's Bot API (set_my_commands) so commands appear in the menu.
Includes full support for Antigravity CLI workflows (/goal, /grill_me, /plan, /boost, /teamwork).
"""

import sys
import json
import re
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional, Tuple
from config import CUSTOM_COMMANDS_FILE

logger = logging.getLogger("command_manager")

# Telegram Bot API strict command name requirement: 1-32 characters, a-z, 0-9, underscore
COMMAND_NAME_REGEX = re.compile(r"^[a-z0-9_]{1,32}$")

# Built-in system commands protected from modification or deletion
PROTECTED_SYSTEM_COMMANDS: Dict[str, str] = {
    "start": "Start Antigravity Agent",
    "help": "Comprehensive command guide and manual",
    "settings": "Interactive Control Center (Model, Effort, Mode, MCP...)",
    "status": "System health, CLI status, tokens and resources",
    "usage": "Live Google Antigravity quotas, remaining % and countdowns",
    "quota": "Quota dashboard and token replenishment metrics",
    "tasks": "Manage scheduled tasks and recurring automations",
    "schedule": "Create or view scheduled tasks & timers",
    "models": "Select AI model in real time (agy models)",
    "effort": "Set thinking / reasoning level (low, medium, high, xhigh, max)",
    "mode": "Execution mode (auto-approve, accept-edits, plan)",
    "agents": "Multi-agent swarm and subagent management",
    "sessions": "Conversation history and session resume",
    "mcp": "Manage Antigravity CLI MCP servers",
    "plugins": "Manage Antigravity CLI plugins",
    "remote": "Antigravity remote control daemon",
    "workspace": "Inspect or switch active workspace directory",
    "commands": "Create or manage custom Telegram commands",
    "memory": "Explore local vector long-term memory (Mem0)",
    "remember": "Store permanent memory fact into Mem0",
    "forget": "Remove memory fact by its ID",
    "clear": "Start fresh conversation session",
    "abort": "Interrupt running task immediately",
    "services": "System health and service monitoring",
    "autoheal": "Autonomous log scanner & AI Auto-Heal",
    "users": "Manage users and access permissions",
    "groups": "Manage groups, stealth monitoring & custom missions",
    "language": "Set bot interface language (English / French)",
    "update": "Check and install GitHub & CLI updates",
    "update_cli": "Update Antigravity CLI to latest release",
}

DEFAULT_CUSTOM_COMMANDS: Dict[str, Dict[str, Any]] = {
    "goal": {
        "description": "Execute deep autonomous long-running task until completion",
        "template": (
            "[AUTONOMOUS GOAL / LONG-RUNNING TASK]\n"
            "You are in deep autonomous mode (/goal). Accomplish this task exhaustively, "
            "methodically, verify every step, test your work and do not stop until the objective "
            "is 100% achieved.\n\n"
            "Task / Goal:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
            "timeout": 0,
            "multi_agent": True,
        },
        "created_by": "system",
    },
    "grill_me": {
        "description": "Clarify and architect a project via interactive interview",
        "template": (
            "[INTERVIEW & DESIGN MODE / GRILL-ME]\n"
            "The user wants to design and architect a project. "
            "Ask targeted questions one by one, explore technical tradeoffs, "
            "provide reasoned recommendations and validate decisions before code implementation.\n\n"
            "Project Scope:\n{prompt}"
        ),
        "overrides": {
            "mode": "accept-edits",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "plan": {
        "description": "Generate detailed step-by-step architectural and implementation plan",
        "template": (
            "[ARCHITECTURAL PLANNING MODE / PLAN]\n"
            "Analyze the request below and produce a structured, comprehensive and verifiable action plan "
            "before any major modification.\n\n"
            "Subject:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "high",
        },
        "created_by": "system",
    },
    "boost": {
        "description": "Activate maximum reasoning effort and multi-perspective verification",
        "template": (
            "[BOOST MODE / MAXIMUM REASONING & RIGOROUS VERIFICATION]\n"
            "Engage deep thinking, examine the problem from multiple perspectives, "
            "leverage research subagents if helpful, and rigorously verify every result.\n\n"
            "Problem / Mission:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "max",
            "multi_agent": True,
            "timeout": 0,
        },
        "created_by": "system",
    },
    "teamwork": {
        "description": "Orchestrate a team of autonomous subagents in parallel",
        "template": (
            "[MULTI-AGENT MODE / TEAMWORK ORCHESTRATION]\n"
            "To accomplish this complex mission, break down the work and use your subagent tools "
            "(`invoke_subagent`, `define_subagent`, `manage_subagents`, `send_message`) to delegate "
            "research, implementation, and verification in parallel, then synthesize the final result.\n\n"
            "Team Mission:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
            "multi_agent": True,
            "timeout": 0,
        },
        "created_by": "system",
    },
    "swarm": {
        "description": "Deploy an autonomous collaborative Swarm on the shared message board",
        "template": (
            "[NATIVE SWARM MODE / PARALLEL COLLABORATIVE BOARD]\n"
            "You are the Swarm Coordinator. You must NOT perform the heavy execution work yourself. "
            "Split the mission into distinct, non-overlapping tasks. Name the swarm with `swarm(action='title', ...)`, "
            "spawn dedicated workers (`swarm(action='add', ...)`), pin each worker to its optimal model "
            "(e.g. `gemini-4-hydrogen` for code, `gemini-4-neon` for research, `gemini-4-carbon` or `claude-opus-5-5` for verification) "
            "and assign isolated workspaces (`workspace: 'share'` or `'branch'`). "
            "Deliver the unified final synthesis to the user upon completion.\n\n"
            "Swarm Mission:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
            "multi_agent": True,
            "timeout": 0,
        },
        "created_by": "system",
    },
    "drill_me": {
        "description": "Deep interactive interview & technical drill-down before coding",
        "template": (
            "[INTERACTIVE DRILL-ME / ARCHITECTURE INTERVIEW]\n"
            "Before writing any code, conduct a focused interactive interview with the user. "
            "Ask targeted questions one by one to clarify requirements, edge cases, constraints, "
            "and technical tradeoffs. Provide clear recommendations and validate every key decision.\n\n"
            "Topic / Scope:\n{prompt}"
        ),
        "overrides": {
            "mode": "accept-edits",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "verify": {
        "description": "Run build/test checks, fix failures, and loop until all green",
        "template": (
            "[VERIFICATION LOOP / VERIFY]\n"
            "Run the project's linters, type checks, and test suite. For every failure, "
            "diagnose the root cause, apply a clean fix, and re-run verification until everything passes.\n\n"
            "Verification Target:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
        },
        "created_by": "system",
    },
    "qa": {
        "description": "End-to-end QA testing of the app, API, or CLI and bug fixing",
        "template": (
            "[QA TESTING & BUG FIX MODE / QA]\n"
            "Test the application, API, or CLI thoroughly end-to-end (edge cases, error handling, UX, regressions). "
            "Fix any bugs discovered and verify the fixes with concrete test runs.\n\n"
            "QA Scope:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
        },
        "created_by": "system",
    },
    "review": {
        "description": "Thorough code review for bugs, security, performance, and bloat",
        "template": (
            "[SENIOR CODE REVIEW MODE / REVIEW]\n"
            "Perform a rigorous code review of the target code or recent changes. "
            "Check correctness, edge cases, security, concurrency, performance, test coverage, and unnecessary complexity. "
            "Report concrete findings with exact file paths and line references.\n\n"
            "Review Target:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "high",
        },
        "created_by": "system",
    },
    "debug": {
        "description": "Systematic root-cause debugging: reproduce, isolate, fix, verify",
        "template": (
            "[SYSTEMATIC DEBUGGING MODE / DEBUG]\n"
            "Do not guess. Reproduce the issue first, inspect logs and stack traces, "
            "isolate the exact root cause, implement a minimal targeted fix, and verify it passes.\n\n"
            "Bug / Symptom:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
        },
        "created_by": "system",
    },
    "security": {
        "description": "Security audit (OWASP Top 10, secrets, injections, auth, permissions)",
        "template": (
            "[SECURITY AUDIT MODE / SECURITY]\n"
            "Audit the target code or system for vulnerabilities: secret leaks, SQL/command injection, "
            "XSS/CSRF/SSRF, authentication/authorization flaws, path traversal, and unsafe defaults. "
            "Provide severity-ranked findings and actionable remediations.\n\n"
            "Audit Scope:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "high",
        },
        "created_by": "system",
    },
    "spec": {
        "description": "Turn vague intent into a precise, executable technical specification",
        "template": (
            "[SPECIFICATION MODE / SPEC]\n"
            "Transform the user's idea into a clear, unambiguous, executable technical specification "
            "covering architecture, data models, APIs/interfaces, edge cases, and acceptance criteria.\n\n"
            "Intent / Idea:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "high",
        },
        "created_by": "system",
    },
    "research": {
        "description": "Deep read-only codebase and web research without modifying files",
        "template": (
            "[DEEP RESEARCH MODE / RESEARCH]\n"
            "Investigate thoroughly using codebase search, file reads, and web search. "
            "Do NOT modify project files. Deliver a concise, well-cited synthesis.\n\n"
            "Research Question:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "high",
        },
        "created_by": "system",
    },
    "ponytail": {
        "description": "Smallest, cleanest solution with zero bloat or over-engineering",
        "template": (
            "[PONYTAIL MODE / MINIMAL & ZERO-BLOAT]\n"
            "Solve this with the smallest, simplest, cleanest change that fully solves the problem. "
            "Avoid over-engineering, extra abstractions, or unnecessary dependencies.\n\n"
            "Task:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "double_check": {
        "description": "Execute on default model, then loop with a Pro/flagship reviewer until approved",
        "template": (
            "[MAKER-CHECKER VERIFICATION LOOP / DOUBLE-CHECK]\n"
            "Follow this strict 2-agent quality loop using your current default model as the Maker:\n"
            "1. IMPLEMENT: Complete the user's request thoroughly on your current model.\n"
            "2. SUBMIT TO REVIEWER: As soon as you finish, invoke a dedicated reviewer subagent using "
            "`invoke_subagent(TypeName='self', Role='Senior Flagship Reviewer', Model='pro', Prompt=...)` "
            "(or if in Swarm mode, a worker pinned to `claude-opus-5-5` or `gemini-4-carbon`). "
            "Send the reviewer a complete summary of the project, all modified/created file paths, "
            "and test/command outputs.\n"
            "3. CRITIQUE & FIX LOOP: Instruct the reviewer to read the actual files, run checks if needed, "
            "and list every bug, edge case, missing requirement, or regression. "
            "If the reviewer reports ANY issue, fix it yourself, re-verify, and reply to the SAME reviewer "
            "via `send_message` with the updated summary.\n"
            "4. REPEAT: Continue this Maker -> Reviewer -> Fix loop until the reviewer explicitly replies `APPROVED`.\n"
            "Only then present the final verified result and reviewer verdict to the user.\n\n"
            "Mission:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "multi_agent": True,
            "timeout": 0,
        },
        "created_by": "system",
    },
    "tdd": {
        "description": "Strict Test-Driven Development: failing test -> minimal fix -> refactor -> green",
        "template": (
            "[TEST-DRIVEN DEVELOPMENT MODE / TDD]\n"
            "Follow strict Red-Green-Refactor: (1) write a failing test reproducing the requirement/bug, "
            "(2) run it to confirm failure, (3) implement the minimal code to pass, "
            "(4) refactor cleanly and re-run the full test suite until green.\n\n"
            "Task:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
        },
        "created_by": "system",
    },
    "refactor": {
        "description": "Clean up & simplify code without changing behavior, keeping tests green",
        "template": (
            "[SAFE REFACTORING MODE / REFACTOR]\n"
            "Improve code structure, readability, and eliminate duplication without altering external behavior. "
            "Run tests before and after to guarantee zero regressions.\n\n"
            "Refactoring Target:\n{prompt}"
        ),
        "overrides": {
            "mode": "auto-approve",
            "effort": "high",
        },
        "created_by": "system",
    },
    "explain": {
        "description": "Clear, structured explanation of code, architecture, or errors (read-only)",
        "template": (
            "[EXPLANATION MODE / EXPLAIN]\n"
            "Inspect the relevant files/logs and explain clearly how it works, step by step, "
            "citing exact file paths and symbols. Do NOT modify any files.\n\n"
            "Question / Target:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "compact": {
        "description": "Summarize current session state & persist key facts to memory",
        "template": (
            "[CONTEXT COMPACTION / COMPACT]\n"
            "Produce a concise, high-density summary of our current session and project state: "
            "(1) decisions made, (2) files modified/created, (3) current status & test results, "
            "(4) remaining next steps. Save any durable architectural or user facts via `mem.py`.\n\n"
            "Focus / Extra Notes:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "handoff": {
        "description": "Generate a complete self-contained handoff brief for a fresh session",
        "template": (
            "[SESSION HANDOFF BRIEF / HANDOFF]\n"
            "Create a complete, self-contained handoff document so a fresh session or another agent "
            "can resume immediately with zero context loss. Include: objective, architecture, "
            "exact file paths changed, commands/tests run, known issues, and immediate next actions. "
            "Persist key project facts via `mem.py`.\n\n"
            "Handoff Context:\n{prompt}"
        ),
        "overrides": {
            "mode": "plan",
            "effort": "high",
        },
        "created_by": "system",
    },
    "fast": {
        "description": "On-the-fly preset: Gemini 4 Hydrogen (Low) for instant responses",
        "template": "{prompt}",
        "overrides": {
            "model": "gemini-4-hydrogen-low",
            "effort": "low",
        },
        "created_by": "system",
    },
    "ultra": {
        "description": "On-the-fly preset: Gemini 4 Carbon (High) for maximum reasoning",
        "template": "{prompt}",
        "overrides": {
            "model": "gemini-4-carbon-high",
            "effort": "high",
        },
        "created_by": "system",
    },
    "claude": {
        "description": "On-the-fly preset: Claude Sonnet 5.5 (Medium) for this turn",
        "template": "{prompt}",
        "overrides": {
            "model": "claude-sonnet-5-5-medium",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "opus": {
        "description": "On-the-fly preset: Claude Opus 5.5 (High) for this turn",
        "template": "{prompt}",
        "overrides": {
            "model": "claude-opus-5-5-high",
            "effort": "high",
        },
        "created_by": "system",
    },
    "neon": {
        "description": "On-the-fly preset: Gemini 4 Neon (Medium) for this turn",
        "template": "{prompt}",
        "overrides": {
            "model": "gemini-4-neon-medium",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "hydrogen": {
        "description": "On-the-fly preset: Gemini 4 Hydrogen (Medium) for this turn",
        "template": "{prompt}",
        "overrides": {
            "model": "gemini-4-hydrogen-medium",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "carbon": {
        "description": "On-the-fly preset: Gemini 4 Carbon (Medium) for this turn",
        "template": "{prompt}",
        "overrides": {
            "model": "gemini-4-carbon-medium",
            "effort": "medium",
        },
        "created_by": "system",
    },
    "orchestrator": {
        "description": "On-the-fly preset: Orchestrator (Neon) for this turn",
        "template": "{prompt}",
        "overrides": {
            "model": "gemini-pro-orchestrator-neon",
            "effort": "medium",
        },
        "created_by": "system",
    },
}

COMMAND_ALIASES: Dict[str, str] = {
    "code_review": "review",
    "security_review": "security",
    "sec": "security",
    "dbg": "debug",
    "critic": "double_check",
    "peer_review": "double_check",
    "check_loop": "double_check",
    "orch": "orchestrator",
}


class CommandManager:
    def __init__(self, filepath: Path = CUSTOM_COMMANDS_FILE):
        self.filepath = filepath
        self.commands: Dict[str, Dict[str, Any]] = {}
        self.load()

    def load(self) -> None:
        if self.filepath.exists():
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    self.commands = json.load(f)
                updated = False
                for k, v in DEFAULT_CUSTOM_COMMANDS.items():
                    if k not in self.commands:
                        self.commands[k] = v.copy()
                        updated = True
                if updated:
                    self.save()
            except Exception as e:
                logger.error(f"Error loading custom commands from {self.filepath}: {e}")
                self.commands = {k: v.copy() for k, v in DEFAULT_CUSTOM_COMMANDS.items()}
        else:
            self.commands = {k: v.copy() for k, v in DEFAULT_CUSTOM_COMMANDS.items()}
            self.save()

    def save(self) -> None:
        try:
            self.filepath.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.filepath.with_suffix(".tmp")
            with open(temp_path, "w", encoding="utf-8") as f:
                json.dump(self.commands, f, indent=2, ensure_ascii=False)
            temp_path.replace(self.filepath)
        except Exception as e:
            logger.error(f"Error saving custom commands to {self.filepath}: {e}")

    @staticmethod
    def normalize_name(name: str) -> str:
        clean = name.strip().lstrip("/").lower()
        clean = clean.replace("-", "_")
        return COMMAND_ALIASES.get(clean, clean)

    def extract_all_inline_commands(self, text: str) -> Tuple[List[str], str]:
        """
        Detect ALL registered custom/workflow/preset commands anywhere in a prompt
        (e.g. '/double_check /tdd /claude build auth module').
        Returns (list_of_normalized_command_names, cleaned_prompt).
        """
        if not text:
            return [], ""
        available = self.list_commands()
        if not available:
            return [], text

        matched_cmds: List[str] = []
        spans_to_remove: List[Tuple[int, int]] = []

        for match in re.finditer(r"(?<!\S)/([a-zA-Z0-9_-]+)(?:@\w+)?(?!\S)", text):
            raw_cmd = match.group(1)
            norm = self.normalize_name(raw_cmd)
            if norm in available:
                if norm not in matched_cmds:
                    matched_cmds.append(norm)
                spans_to_remove.append((match.start(), match.end()))

        if not spans_to_remove:
            return [], text

        parts: List[str] = []
        last_idx = 0
        for start, end in spans_to_remove:
            parts.append(text[last_idx:start])
            last_idx = end
        parts.append(text[last_idx:])
        cleaned = "".join(parts)
        cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
        return matched_cmds, cleaned

    def extract_inline_command(self, text: str) -> Optional[Tuple[str, str]]:
        """
        Detect a registered custom/workflow command anywhere in a prompt.
        Returns (normalized_command_name, cleaned_prompt) or None if not found.
        """
        cmds, cleaned = self.extract_all_inline_commands(text)
        if not cmds:
            return None
        return cmds[0], cleaned

    def format_combined_commands_prompt(
        self,
        cmd_names: List[str],
        user_prompt: str,
    ) -> Tuple[str, Dict[str, Any]]:
        """
        Combine multiple commands (e.g. workflow + model preset) into a single
        merged prompt and overrides dictionary.
        """
        merged_overrides: Dict[str, Any] = {}
        workflow_templates: List[str] = []
        clean_user_prompt = (user_prompt or "").strip() or "Execute this command."

        for name in cmd_names:
            cmd = self.get_command(name)
            if not cmd:
                continue
            ov = cmd.get("overrides") or {}
            merged_overrides.update(ov)

            tpl = (cmd.get("template") or "{prompt}").strip()
            if tpl != "{prompt}":
                workflow_templates.append(tpl)

        if not workflow_templates:
            return clean_user_prompt, merged_overrides

        if len(workflow_templates) == 1:
            tpl = workflow_templates[0]
            formatted = tpl.replace("{prompt}", clean_user_prompt) if "{prompt}" in tpl else f"{tpl}\n\n{clean_user_prompt}"
            return formatted, merged_overrides

        instruction_blocks = [tpl.replace("{prompt}", "").strip() for tpl in workflow_templates if tpl.replace("{prompt}", "").strip()]
        combined = "\n\n---\n\n".join(instruction_blocks) + f"\n\nTask / Mission:\n{clean_user_prompt}"
        return combined, merged_overrides

    def validate_name(self, name: str) -> Tuple[bool, str]:
        norm = self.normalize_name(name)
        if not norm:
            return False, "Le nom de commande ne peut pas être vide."
        if not COMMAND_NAME_REGEX.match(norm):
            return (
                False,
                f"Nom de commande '{norm}' invalide : 1 à 32 caractères alphanumériques ou underscore (_).",
            )
        if norm in PROTECTED_SYSTEM_COMMANDS:
            return False, f"'/{norm}' est une commande système protégée."
        return True, norm

    def add_command(
        self,
        name: str,
        description: str,
        template: str,
        overrides: Optional[Dict[str, Any]] = None,
        created_by: str = "user",
    ) -> Tuple[bool, str]:
        valid, norm_or_err = self.validate_name(name)
        if not valid:
            return False, norm_or_err

        norm_name = norm_or_err
        desc = description.strip()
        if not desc:
            return False, "La description de la commande ne peut pas être vide."
        if len(desc) > 256:
            desc = desc[:253] + "..."

        tpl = template.strip()
        if not tpl:
            return False, "Le template de prompt ne peut pas être vide."
        if "{prompt}" not in tpl:
            tpl += "\n\nDemande :\n{prompt}"

        self.commands[norm_name] = {
            "description": desc,
            "template": tpl,
            "overrides": overrides or {},
            "created_by": created_by,
        }
        self.save()
        logger.info(f"Custom command registered: /{norm_name} - {desc}")
        return True, f"Commande /{norm_name} enregistrée avec succès."

    def remove_command(self, name: str) -> Tuple[bool, str]:
        norm_name = self.normalize_name(name)
        if norm_name in PROTECTED_SYSTEM_COMMANDS:
            return False, f"Impossible de supprimer '/{norm_name}' : c'est une commande système protégée."

        if norm_name not in self.commands:
            return False, f"La commande '/{norm_name}' n'existe pas."

        del self.commands[norm_name]
        self.save()
        logger.info(f"Custom command removed: /{norm_name}")
        return True, f"Commande /{norm_name} supprimée avec succès."

    def get_command(self, name: str) -> Optional[Dict[str, Any]]:
        norm_name = self.normalize_name(name)
        return self.commands.get(norm_name)

    def list_commands(self) -> Dict[str, Dict[str, Any]]:
        return dict(self.commands)

    def get_all_telegram_commands(self) -> List[Tuple[str, str]]:
        result: List[Tuple[str, str]] = []
        for name, desc in PROTECTED_SYSTEM_COMMANDS.items():
            result.append((name, desc[:256]))

        for name, data in self.commands.items():
            if name not in PROTECTED_SYSTEM_COMMANDS:
                result.append((name, data.get("description", "Commande personnalisée")[:256]))

        return result[:100]  # Telegram API limit is 100 commands

    def format_command_prompt(self, name: str, user_text: str) -> Tuple[str, Dict[str, Any]]:
        cmd_data = self.get_command(name)
        if not cmd_data:
            return user_text, {}

        template = cmd_data.get("template", "{prompt}")
        prompt_content = user_text.strip() or "(Aucun argument supplémentaire fourni)"
        enhanced = template.replace("{prompt}", prompt_content)
        overrides = cmd_data.get("overrides", {})
        return enhanced, overrides


command_mgr = CommandManager()


def main():
    import argparse

    parser = argparse.ArgumentParser(description="Antigravity Dynamic Telegram Commands Manager")
    subparsers = parser.add_subparsers(dest="action", help="Action to perform")

    subparsers.add_parser("list", help="List all custom and system commands")

    add_parser = subparsers.add_parser("add", help="Add or update a custom command")
    add_parser.add_argument("name", help="Command name (e.g. goal, grill_me)")
    add_parser.add_argument("description", help="Short description for Telegram menu")
    add_parser.add_argument("template", help="Prompt template (use {prompt} for argument)")
    add_parser.add_argument("--mode", choices=["auto-approve", "accept-edits", "plan"], help="Execution mode override")
    add_parser.add_argument("--effort", choices=["auto", "low", "medium", "high", "xhigh", "max"], help="Thinking effort override")
    add_parser.add_argument("--timeout", type=int, help="Timeout in seconds (0 = infinite)")

    rm_parser = subparsers.add_parser("remove", help="Remove a custom command")
    rm_parser.add_argument("name", help="Command name to remove")

    get_parser = subparsers.add_parser("get", help="Get details of a command")
    get_parser.add_argument("name", help="Command name")

    args = parser.parse_args()

    if args.action == "list":
        print("\n--- Commandes Système Protégées ---")
        for k, v in PROTECTED_SYSTEM_COMMANDS.items():
            print(f"/{k:15} : {v}")

        print("\n--- Commandes Personnalisées Dynamiques ---")
        cmds = command_mgr.list_commands()
        if not cmds:
            print("(Aucune commande personnalisée)")
        for k, v in cmds.items():
            overrides_str = f" [overrides: {v.get('overrides')}]" if v.get("overrides") else ""
            print(f"/{k:15} : {v['description']}{overrides_str}")
        print()

    elif args.action == "add":
        overrides = {}
        if args.mode:
            overrides["mode"] = args.mode
        if args.effort:
            overrides["effort"] = args.effort
        if args.timeout is not None:
            overrides["timeout"] = args.timeout

        ok, msg = command_mgr.add_command(args.name, args.description, args.template, overrides, created_by="cli")
        print(f"[{'OK' if ok else 'ERREUR'}] {msg}")
        sys.exit(0 if ok else 1)

    elif args.action == "remove":
        ok, msg = command_mgr.remove_command(args.name)
        print(f"[{'OK' if ok else 'ERREUR'}] {msg}")
        sys.exit(0 if ok else 1)

    elif args.action == "get":
        cmd = command_mgr.get_command(args.name)
        if cmd:
            print(json.dumps(cmd, indent=2, ensure_ascii=False))
        else:
            print(f"Commande '{args.name}' introuvable.")
            sys.exit(1)

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
