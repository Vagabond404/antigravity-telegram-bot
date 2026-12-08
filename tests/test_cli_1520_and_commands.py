import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_runner import to_base_model_id as runner_base_id
from command_manager import CommandManager
from config import get_model_family
from ui_helpers import to_base_model_id as ui_base_id, get_supported_effort_levels


def test_cli_1520_model_normalization_and_families():
    for fn in (runner_base_id, ui_base_id):
        assert fn("gemini-pro-orchestrator") == "gemini-pro-orchestrator"
        assert fn("gemini-pro-orchestrator-argon") == "gemini-pro-orchestrator-argon"
        assert fn("gemini-pro-orchestrator-neon") == "gemini-pro-orchestrator-neon"
        assert fn("gemini-4-hydrogen-medium") == "gemini-4-hydrogen"
        assert fn("gemini-4-neon-xhigh") == "gemini-4-neon"
        assert fn("gemini-4-carbon-high") == "gemini-4-carbon"
        assert fn("claude-opus-5-5-medium") == "claude-opus-5-5"

    assert get_model_family("gemini-pro-orchestrator") == "orchestrator"
    assert get_model_family("gemini-pro-orchestrator-argon") == "orchestrator"
    assert get_model_family("gemini-4-hydrogen-medium") == "hydrogen"
    assert "high" in get_supported_effort_levels("gemini-pro-orchestrator")
    assert "high" in get_supported_effort_levels("gemini-pro-orchestrator-argon")


def test_new_prompt_commands_and_inline_extraction(tmp_path: Path):
    cmd_file = tmp_path / "custom_commands.json"
    mgr = CommandManager(filepath=cmd_file)
    cmds = mgr.list_commands()

    for expected in (
        "goal", "grill_me", "drill_me", "plan", "boost", "teamwork",
        "swarm", "verify", "qa", "review", "debug", "security", "spec",
        "research", "ponytail", "double_check", "tdd", "refactor", "explain",
        "compact", "handoff", "fast", "ultra", "claude", "opus", "neon",
        "hydrogen", "carbon", "orchestrator",
    ):
        assert expected in cmds

    assert mgr.extract_inline_command("Fais moi cette feature /double_check") == (
        "double_check",
        "Fais moi cette feature",
    )
    assert mgr.extract_inline_command("Code ce module /critic") == (
        "double_check",
        "Code ce module",
    )
    assert mgr.extract_inline_command("Résume la session /compact") == (
        "compact",
        "Résume la session",
    )
    assert mgr.extract_inline_command("/handoff pour reprendre plus tard") == (
        "handoff",
        "pour reprendre plus tard",
    )

    # Combined commands: workflow + model preset
    combo_cmds, combo_prompt = mgr.extract_all_inline_commands("/plan /claude crée l'API REST")
    assert combo_cmds == ["plan", "claude"]
    assert combo_prompt == "crée l'API REST"
    merged_text, merged_ov = mgr.format_combined_commands_prompt(combo_cmds, combo_prompt)
    assert "[ARCHITECTURAL PLANNING MODE / PLAN]" in merged_text
    assert "crée l'API REST" in merged_text
    assert merged_ov["mode"] == "plan"
    assert merged_ov["model"] == "claude-sonnet-5-5-medium"

    # Combined commands: multiple workflows + model preset
    multi_cmds, multi_prompt = mgr.extract_all_inline_commands("/double_check /tdd /fast module paiement")
    assert multi_cmds == ["double_check", "tdd", "fast"]
    assert multi_prompt == "module paiement"
    multi_text, multi_ov = mgr.format_combined_commands_prompt(multi_cmds, multi_prompt)
    assert "[MAKER-CHECKER VERIFICATION LOOP / DOUBLE-CHECK]" in multi_text
    assert "[TEST-DRIVEN DEVELOPMENT MODE / TDD]" in multi_text
    assert "module paiement" in multi_text
    assert multi_ov["model"] == "gemini-4-hydrogen-low"
    assert multi_ov["multi_agent"] is True

    # Pure model preset (no wrapper)
    fast_cmds, fast_prompt = mgr.extract_all_inline_commands("/fast quelle heure est-il ?")
    fast_text, fast_ov = mgr.format_combined_commands_prompt(fast_cmds, fast_prompt)
    assert fast_text == "quelle heure est-il ?"
    assert fast_ov["model"] == "gemini-4-hydrogen-low"

    assert mgr.extract_inline_command("Aide moi à concevoir cette app /drill_me") == (
        "drill_me",
        "Aide moi à concevoir cette app",
    )
    assert mgr.extract_inline_command("/verify tous les tests") == (
        "verify",
        "tous les tests",
    )
    assert mgr.extract_inline_command("Fais une revue /code_review") == (
        "review",
        "Fais une revue",
    )
    # Must not trigger on filesystem paths
    assert mgr.extract_inline_command("Lis le fichier /usr/local/bin/plan/script.py") is None


def test_split_message_aggregation_and_fast_path():
    import bot

    assert bot._join_text_chunks([(12, "part2"), (11, "part1")]) == "part1\npart2"
    assert bot._join_text_chunks([(1, "line1\n"), (2, "line2")]) == "line1\nline2"

    async def _run():
        dispatched = []

        async def fake_dispatch(upd, ctx, text):
            dispatched.append((upd.message.message_id, text))

        def make_update(msg_id: int, text: str):
            return SimpleNamespace(
                effective_chat=SimpleNamespace(id=999),
                effective_user=SimpleNamespace(id=42),
                message=SimpleNamespace(message_id=msg_id, text=text),
            )

        # 1. Short message -> immediate dispatch
        await bot._buffer_or_dispatch_text(make_update(1, "hello"), None, "hello", fake_dispatch)
        assert dispatched == [(1, "hello")]

        # 2. Long split message (>= 3200 chars) + tail chunk -> aggregated into 1 turn
        dispatched.clear()
        chunk1 = "A" * 3500
        chunk2 = "B" * 200
        await bot._buffer_or_dispatch_text(make_update(10, chunk1), None, chunk1, fake_dispatch)
        await bot._buffer_or_dispatch_text(make_update(11, chunk2), None, chunk2, fake_dispatch)
        assert dispatched == []
        await asyncio.sleep(1.0)
        assert len(dispatched) == 1
        assert dispatched[0][0] == 10
        assert dispatched[0][1] == f"{chunk1}\n{chunk2}"

    asyncio.run(_run())
