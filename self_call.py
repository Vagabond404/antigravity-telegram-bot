#!/usr/bin/env python3
"""
self_call.py - Autonomous Agent Self-Invocation CLI
Allows the AI agent to send a real background prompt to itself (immediately or scheduled),
triggering a full reasoning turn with Mem0 memory, tools, live streaming, and bespoke output
instead of sending static/pre-written template messages.
"""

import os
import sys
import json
import argparse
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from auth_manager import auth_mgr
from scheduler_manager import add_task, get_task
from upload_portal import get_active_port, _get_or_create_internal_secret


def trigger_immediate_self_call(chat_id: int, prompt: str, header: str = "") -> bool:
    """Trigger an immediate background agent turn via the embedded local HTTP endpoint."""
    port = get_active_port()
    secret = _get_or_create_internal_secret()
    url = f"http://127.0.0.1:{port}/internal/self-call"
    payload = json.dumps({
        "chat_id": int(chat_id),
        "prompt": prompt,
        "header": header,
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "X-Internal-Secret": secret,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return 200 <= resp.status < 300
    except Exception as e:
        print(f"⚠️ Erreur lors de l'auto-appel immédiat ({e}). Programmation en tâche imminente...", file=sys.stderr)
        return False


def main():
    parser = argparse.ArgumentParser(description="Antigravity Autonomous Agent Self-Invocation CLI")
    parser.add_argument("prompt", help="Full reasoning prompt/instructions for your future self")
    parser.add_argument("--when", "-w", default="", help="Optional schedule expr (e.g. 'in 10m', '08:00', '0 9 * * *'). Omit for immediate background turn.")
    parser.add_argument("--name", "-n", default="Auto-Invocation IA", help="Short descriptive name")
    parser.add_argument("--chat", "-c", type=int, default=0, help="Target Telegram Chat ID (defaults to TG_CURRENT_CHAT_ID or primary admin)")
    args = parser.parse_args()

    chat_id = args.chat or int(os.getenv("TG_CURRENT_CHAT_ID", "0") or 0) or (auth_mgr.get_primary_admin_id() or 0)
    if not chat_id:
        print("❌ Impossible de déterminer le chat_id cible.")
        sys.exit(1)

    if args.when.strip():
        tid = add_task(
            name=args.name,
            schedule_expr=args.when.strip(),
            payload=args.prompt,
            action_type="prompt",
            chat_id=chat_id,
        )
        task = get_task(tid)
        if task:
            print(f"✅ Auto-appel programmé (#{tid} '{args.name}') pour '{args.when}' (Chat {chat_id}).")
            print("ℹ️ L'agent se réveillera avec toute sa mémoire et ses outils pour réfléchir et rédiger une réponse sur mesure.")
        else:
            print("❌ Erreur lors de la planification de l'auto-appel.")
            sys.exit(1)
    else:
        ok = trigger_immediate_self_call(chat_id=chat_id, prompt=args.prompt)
        if ok:
            print(f"✅ Auto-appel immédiat déclenché en arrière-plan pour le chat {chat_id}.")
        else:
            # Fallback: schedule in 5 seconds via scheduler DB
            tid = add_task(
                name=args.name,
                schedule_expr="in 5s",
                payload=args.prompt,
                action_type="prompt",
                chat_id=chat_id,
            )
            print(f"✅ Auto-appel mis en file d'attente (#{tid}) pour exécution imminente.")


if __name__ == "__main__":
    main()
