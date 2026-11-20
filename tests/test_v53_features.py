import asyncio
import json
from pathlib import Path

import aiohttp
import pytest

import config
import agent_runner
import ui_helpers
import upload_portal
import scheduler_manager


def test_neon_model_support():
    assert config.get_model_family("gemini-4-neon-high") == "neon"
    assert config.get_model_family("gemini-pro-orchestrator-neon") == "orchestrator"
    assert agent_runner.resolve_effort_flag("gemini-4-neon", "xhigh") == "xhigh"
    assert agent_runner.resolve_effort_flag("gemini-4-neon", "max") == "high"
    assert "xhigh" in ui_helpers.get_supported_effort_levels("gemini-4-neon")
    assert "gemini-4-neon" in ui_helpers.BASE_MODEL_LABELS
    assert "gemini-pro-orchestrator-neon" in ui_helpers.BASE_MODEL_LABELS


def test_upload_portal_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(upload_portal, "DB_PATH", str(tmp_path / "up.db"))
    monkeypatch.setattr(upload_portal, "UPLOADS_ROOT", tmp_path / "uploads")
    monkeypatch.setattr(upload_portal, "PORT_FILE", tmp_path / "port.txt")
    monkeypatch.setattr(upload_portal, "INTERNAL_SECRET_FILE", tmp_path / "secret.txt")
    monkeypatch.setattr(upload_portal, "DEFAULT_UPLOAD_PORT", 0)

    woke_up = []

    async def fake_wakeup(chat_id: int, prompt: str, header: str = "", tg_msg_id: int = 0):
        woke_up.append((chat_id, prompt, header, tg_msg_id))

    upload_portal.register_agent_wakeup_callback(fake_wakeup)

    async def scenario():
        port = await upload_portal.start_upload_server()
        sess = upload_portal.create_upload_session(chat_id=12345, context_prompt="Process test files")
        token = sess["token"]

        async with aiohttp.ClientSession() as client:
            # 1. GET upload page
            async with client.get(f"http://127.0.0.1:{port}/u/{token}") as resp:
                assert resp.status == 200
                html_body = await resp.text()
                assert "Antigravity Upload" in html_body

            # 2. POST multipart file
            form = aiohttp.FormData()
            form.add_field("file", b"hello neon world", filename="sample.txt", content_type="text/plain")
            async with client.post(f"http://127.0.0.1:{port}/api/upload/{token}", data=form) as resp:
                assert resp.status == 200
                data = await resp.json()
                assert data["ok"] is True
                assert len(data["uploaded"]) == 1
                assert Path(data["uploaded"][0]["path"]).read_bytes() == b"hello neon world"

            # 3. POST complete
            async with client.post(
                f"http://127.0.0.1:{port}/api/complete/{token}",
                json={"note": "Please summarize"},
            ) as resp:
                assert resp.status == 200
                comp = await resp.json()
                assert comp["ok"] is True

            await asyncio.sleep(0.05)

            # 4. Internal self-call endpoint
            secret = upload_portal._get_or_create_internal_secret()
            async with client.post(
                f"http://127.0.0.1:{port}/internal/self-call",
                headers={"X-Internal-Secret": secret},
                json={"chat_id": 12345, "prompt": "Think about my day"},
            ) as resp:
                assert resp.status == 200

            await asyncio.sleep(0.05)

        if upload_portal._web_runner:
            await upload_portal._web_runner.cleanup()

    asyncio.run(scenario())
    assert len(woke_up) == 2
    assert woke_up[0][0] == 12345
    assert "sample.txt" in woke_up[0][1]
    assert "Please summarize" in woke_up[0][1]
    assert woke_up[1][1] == "Think about my day"


def test_scheduler_uses_registered_agent_callback(tmp_path, monkeypatch):
    db_file = str(tmp_path / "sched.db")
    monkeypatch.setattr(scheduler_manager, "DB_PATH", db_file)

    called = []

    async def fake_turn(chat_id: int, prompt: str, header: str = ""):
        called.append((chat_id, prompt, header))
        return True, "Custom bespoke response"

    scheduler_manager.register_agent_turn_callback(fake_turn)
    tid = scheduler_manager.add_task(
        name="Bespoke Check",
        schedule_expr="in 10m",
        payload="Check my memory and summarize",
        action_type="prompt",
        chat_id=999,
        db_path=db_file,
    )
    task = scheduler_manager.get_task(tid, db_path=db_file)
    ok, res = asyncio.run(scheduler_manager.execute_task_now(task, application=None))
    assert ok is True
    assert res == "Custom bespoke response"
    assert len(called) == 1
    assert called[0][0] == 999
    assert "Check my memory and summarize" in called[0][1]


def test_import_files_keyword_and_default_english(tmp_path, monkeypatch):
    import bot
    monkeypatch.setattr(upload_portal, "DB_PATH", str(tmp_path / "up2.db"))
    monkeypatch.setattr(upload_portal, "UPLOADS_ROOT", tmp_path / "uploads2")

    found, cleaned = bot._extract_import_files_command(
        "Please transcribe these audio files and compress them /import_files"
    )
    assert found is True
    assert cleaned == "Please transcribe these audio files and compress them"
    assert "/import_files" not in cleaned

    found2, cleaned2 = bot._extract_import_files_command("/import_files Summarize these PDFs")
    assert found2 is True
    assert cleaned2 == "Summarize these PDFs"

    found3, cleaned3 = bot._extract_import_files_command("Normal message without command")
    assert found3 is False
    assert cleaned3 == "Normal message without command"

    sess = upload_portal.create_upload_session(chat_id=42, context_prompt=cleaned)
    assert sess["lang"] == "en"
    html = upload_portal._render_upload_page(sess)
    assert "Tap or drag &amp; drop" in html or "Tap or drag & drop" in html
    assert "Finish & Send to AI Agent" in html

