#!/usr/bin/env python3
"""
upload_portal.py - Temporary Web Upload Portal & Embedded Async Server
Allows the AI agent (or bot.py on >20MB Telegram file errors) to spin up a
temporary, mobile/PC/tablet-friendly web page for uploading 1 or multiple large files.
Once uploaded and confirmed, immediately wakes up the AI agent to process them.
"""

import os
import re
import sys
import json
import time
import socket
import secrets
import sqlite3
import asyncio
import logging
import argparse
import mimetypes
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Dict, Any, List, Optional, Callable, Awaitable

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from config import BASE_DIR, WORKSPACE_DIR, TEMP_DIR
from auth_manager import auth_mgr

logger = logging.getLogger("upload_portal")

DB_PATH = str(BASE_DIR / "upload_portal.db")
UPLOADS_ROOT = WORKSPACE_DIR / "uploads"
PORT_FILE = TEMP_DIR / "upload_server_port.txt"
INTERNAL_SECRET_FILE = TEMP_DIR / "upload_internal_secret.txt"
DEFAULT_UPLOAD_PORT = int(os.getenv("UPLOAD_PORT", "8765"))

# Registered callback from bot.py: async def cb(chat_id: int, prompt: str, header: str = "", tg_msg_id: int = 0)
_agent_wakeup_callback: Optional[Callable[[int, str, str, int], Awaitable[None]]] = None
_web_runner = None
_active_port: int = DEFAULT_UPLOAD_PORT


def register_agent_wakeup_callback(cb: Callable[[int, str, str, int], Awaitable[None]]) -> None:
    """Register bot.py's background agent turn launcher."""
    global _agent_wakeup_callback
    _agent_wakeup_callback = cb


def get_db(db_path: str = DB_PATH) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS upload_sessions (
            token TEXT PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL DEFAULT 0,
            context_prompt TEXT NOT NULL DEFAULT '',
            dest_dir TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',  -- pending, uploading, completed, expired, cancelled
            files_json TEXT NOT NULL DEFAULT '[]',
            user_note TEXT NOT NULL DEFAULT '',
            lang TEXT NOT NULL DEFAULT 'en',
            tg_msg_id INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            expires_at REAL NOT NULL
        );
    """)
    # Lightweight schema migration for existing DBs
    cols = {r[1] for r in conn.execute("PRAGMA table_info(upload_sessions)").fetchall()}
    if "lang" not in cols:
        conn.execute("ALTER TABLE upload_sessions ADD COLUMN lang TEXT NOT NULL DEFAULT 'en';")
    if "tg_msg_id" not in cols:
        conn.execute("ALTER TABLE upload_sessions ADD COLUMN tg_msg_id INTEGER NOT NULL DEFAULT 0;")
    conn.commit()
    return conn


def _sanitize_filename(name: str) -> str:
    base = Path(name or "file").name
    safe = re.sub(r"[^\w.\- ()]", "_", base).strip()
    return safe or f"upload_{int(time.time())}"


def _unique_dest_path(dest_dir: Path, filename: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    safe = _sanitize_filename(filename)
    candidate = dest_dir / safe
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        cand = dest_dir / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
        idx += 1


def create_upload_session(
    chat_id: int,
    context_prompt: str = "",
    user_id: int = 0,
    ttl_seconds: int = 3600,
    lang: str = "en",
) -> Dict[str, Any]:
    """Create a new temporary upload session in SQLite."""
    token = secrets.token_urlsafe(12)
    now = time.time()
    expires_at = now + max(60, int(ttl_seconds))
    dest_dir = UPLOADS_ROOT / f"session_{int(now)}_{token[:6]}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    clean_lang = "fr" if (lang or "en").lower().startswith("fr") else "en"

    conn = get_db()
    conn.execute(
        """
        INSERT INTO upload_sessions (token, chat_id, user_id, context_prompt, dest_dir, status, files_json, lang, tg_msg_id, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, 'pending', '[]', ?, 0, ?, ?)
        """,
        (token, int(chat_id), int(user_id or chat_id), context_prompt or "", str(dest_dir), clean_lang, now, expires_at),
    )
    conn.commit()
    conn.close()

    return {
        "token": token,
        "chat_id": int(chat_id),
        "user_id": int(user_id or chat_id),
        "context_prompt": context_prompt or "",
        "dest_dir": str(dest_dir),
        "lang": clean_lang,
        "expires_at": expires_at,
        "urls": build_upload_urls(token),
    }


def set_session_tg_msg_id(token: str, msg_id: int) -> None:
    conn = get_db()
    conn.execute("UPDATE upload_sessions SET tg_msg_id = ? WHERE token = ?", (int(msg_id), token))
    conn.commit()
    conn.close()


def cancel_session(token: str) -> bool:
    conn = get_db()
    cur = conn.execute("UPDATE upload_sessions SET status = 'cancelled' WHERE token = ? AND status != 'completed'", (token,))
    ok = cur.rowcount > 0
    conn.commit()
    conn.close()
    return ok


def get_session(token: str) -> Optional[Dict[str, Any]]:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "SELECT token, chat_id, user_id, context_prompt, dest_dir, status, files_json, user_note, lang, tg_msg_id, created_at, expires_at "
        "FROM upload_sessions WHERE token = ?",
        (token,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    try:
        files = json.loads(row[6] or "[]")
    except Exception:
        files = []
    return {
        "token": row[0],
        "chat_id": row[1],
        "user_id": row[2],
        "context_prompt": row[3],
        "dest_dir": row[4],
        "status": row[5],
        "files": files,
        "user_note": row[7] or "",
        "lang": row[8] or "en",
        "tg_msg_id": int(row[9] or 0),
        "created_at": row[10],
        "expires_at": row[11],
    }


def complete_session_and_build_prompt(token: str, note: str = "") -> Optional[Dict[str, Any]]:
    """Mark session completed and build the agent wakeup prompt with all uploaded files."""
    sess = get_session(token)
    if not sess or sess["status"] in ("completed", "cancelled"):
        return None

    clean_note = (note or sess.get("user_note") or "").strip()
    conn = get_db()
    conn.execute(
        "UPDATE upload_sessions SET status = 'completed', user_note = ? WHERE token = ?",
        (clean_note, token),
    )
    conn.commit()
    conn.close()

    files = sess.get("files", [])
    chat_id = sess["chat_id"]
    ctx_prompt = sess.get("context_prompt", "").strip()
    is_fr = (sess.get("lang", "en") == "fr")

    file_lines = []
    for idx, f in enumerate(files, 1):
        file_lines.append(
            f"  {idx}. `{f['name']}` — Path: `{f['path']}` ({_format_size(int(f.get('size', 0)))}, {f.get('mime', 'unknown')})"
        )
    files_block = "\n".join(file_lines) if file_lines else "  (No files)"

    note_block = f"\nAdditional user note:\n{clean_note}\n" if clean_note else ""
    wakeup_prompt = (
        f"[WEB UPLOAD PORTAL — {len(files)} FILE(S) RECEIVED]\n"
        f"The user has finished uploading {len(files)} file(s) via the temporary web upload portal.\n\n"
        f"Uploaded files on disk:\n{files_block}\n"
        f"{note_block}\n"
        f"User request:\n{ctx_prompt or 'Inspect and process the uploaded files.'}"
    )
    header = (
        f"📥 <b>{len(files)} fichier(s) importé(s)</b>\n\n"
        if is_fr else
        f"📥 <b>{len(files)} file(s) uploaded</b>\n\n"
    )
    return {
        "chat_id": chat_id,
        "wakeup_prompt": wakeup_prompt,
        "header": header,
        "tg_msg_id": sess.get("tg_msg_id", 0),
        "files_count": len(files),
    }


def _detect_lan_ip() -> Optional[str]:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(1.0)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    return None


def _detect_tailscale_ip() -> Optional[str]:
    try:
        out = subprocess.check_output(["tailscale", "ip", "-4"], stderr=subprocess.DEVNULL, timeout=2.0)
        ip = out.decode("utf-8", errors="ignore").strip().splitlines()[0].strip()
        if ip and "." in ip:
            return ip
    except Exception:
        pass
    return None


def get_active_port() -> int:
    if PORT_FILE.is_file():
        try:
            return int(PORT_FILE.read_text(encoding="utf-8").strip())
        except Exception:
            pass
    return _active_port


def build_upload_urls(token: str) -> Dict[str, Any]:
    port = get_active_port()
    public_base = os.getenv("UPLOAD_PUBLIC_URL", "").strip() or os.getenv("PUBLIC_BASE_URL", "").strip()
    urls: List[Dict[str, str]] = []

    if public_base:
        base = public_base.rstrip("/")
        urls.append({"label": "Public URL", "url": f"{base}/u/{token}"})

    ts_ip = _detect_tailscale_ip()
    if ts_ip:
        urls.append({"label": "Tailscale (Mobile / Remote)", "url": f"http://{ts_ip}:{port}/u/{token}"})

    lan_ip = _detect_lan_ip()
    if lan_ip:
        urls.append({"label": "Local Network / Wi-Fi (Phone / Tablet / PC)", "url": f"http://{lan_ip}:{port}/u/{token}"})

    urls.append({"label": "Localhost (This PC)", "url": f"http://localhost:{port}/u/{token}"})

    return {
        "primary": urls[0]["url"],
        "all": urls,
        "port": port,
    }


def _get_or_create_internal_secret() -> str:
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    if INTERNAL_SECRET_FILE.is_file():
        sec = INTERNAL_SECRET_FILE.read_text(encoding="utf-8").strip()
        if sec:
            return sec
    sec = secrets.token_hex(24)
    INTERNAL_SECRET_FILE.write_text(sec, encoding="utf-8")
    return sec


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.2f} MB"
    return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"


def _render_upload_page(session: Dict[str, Any]) -> str:
    import html as html_lib
    token = session["token"]
    is_fr = (session.get("lang", "en") == "fr")
    ctx = html_lib.escape(
        session.get("context_prompt")
        or ("Envoi de fichiers vers votre Agent IA Antigravity" if is_fr else "Upload files to your Antigravity AI Agent")
    )
    expires_ts = int(session["expires_at"])
    existing_files = json.dumps(session.get("files", []))
    is_completed = session.get("status") == "completed"

    t_title = "Antigravity — Envoi de Fichiers" if is_fr else "Antigravity — File Upload"
    t_badge_active = "⏳ Actif" if is_fr else "⏳ Active"
    t_ctx_label = "📋 Contexte :" if is_fr else "📋 Request Context:"
    t_drop_title = "Appuyez ou glissez vos fichiers ici" if is_fr else "Tap or drag & drop your files here"
    t_drop_sub = "Aucun plafond de 20 Mo • Multi-fichiers • Téléphone, Tablette & PC" if is_fr else "No 20 MB limit • Multi-file • Phone, Tablet & PC"
    t_note_label = "💬 Instructions complémentaires pour l'agent (optionnel) :" if is_fr else "💬 Additional instructions for the agent (optional):"
    t_note_ph = "Ex: Voici les fichiers à analyser ou compresser..." if is_fr else "e.g. Here are the files to transcribe or compress..."
    t_btn_idle = "🚀 Terminer et envoyer à l'Agent IA" if is_fr else "🚀 Finish & Send to AI Agent"
    t_done_h2 = "Fichiers transmis à l'Agent !" if is_fr else "Files Sent to AI Agent!"
    t_done_p = (
        "L'Agent IA a été notifié instantanément et reprend votre demande sur Telegram.<br>Vous pouvez fermer cette page."
        if is_fr else
        "The AI Agent has been notified and is processing your request on Telegram.<br>You can close this page."
    )
    t_uploading = "Envoi en cours" if is_fr else "Uploading"
    t_finish_n = ("Terminer et envoyer", "fichier") if is_fr else ("Finish & Send", "file")
    t_received = "Reçu" if is_fr else "Received"
    t_err = "Erreur" if is_fr else "Error"
    t_net_err = "Erreur réseau" if is_fr else "Network error"
    t_sending = "Transmission à l'Agent..." if is_fr else "Sending to AI Agent..."
    t_expired = "⛔ Expiré" if is_fr else "⛔ Expired"

    return f"""<!DOCTYPE html>
<html lang="{'fr' if is_fr else 'en'}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0">
<title>{t_title}</title>
<style>
  :root {{
    --bg: #0b0f19;
    --card: rgba(20, 27, 45, 0.88);
    --border: rgba(120, 150, 255, 0.18);
    --accent: #6366f1;
    --accent2: #22d3ee;
    --success: #10b981;
    --danger: #ef4444;
    --text: #f1f5f9;
    --muted: #94a3b8;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, sans-serif;
    background: radial-gradient(circle at top right, #1e1b4b, var(--bg) 55%);
    color: var(--text);
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 18px;
  }}
  .container {{
    width: 100%;
    max-width: 640px;
    background: var(--card);
    backdrop-filter: blur(16px);
    border: 1px solid var(--border);
    border-radius: 20px;
    padding: 26px;
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
  }}
  .header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    margin-bottom: 18px;
  }}
  .brand {{
    display: flex;
    align-items: center;
    gap: 10px;
    font-weight: 700;
    font-size: 1.15rem;
  }}
  .badge {{
    font-size: 0.78rem;
    padding: 4px 10px;
    border-radius: 999px;
    background: rgba(34, 211, 238, 0.12);
    color: var(--accent2);
    border: 1px solid rgba(34, 211, 238, 0.25);
    white-space: nowrap;
  }}
  .context-box {{
    background: rgba(15, 23, 42, 0.7);
    border-left: 3px solid var(--accent);
    padding: 12px 14px;
    border-radius: 10px;
    font-size: 0.92rem;
    color: #cbd5e1;
    margin-bottom: 18px;
    line-height: 1.45;
  }}
  .dropzone {{
    border: 2px dashed rgba(99, 102, 241, 0.45);
    border-radius: 16px;
    padding: 34px 18px;
    text-align: center;
    cursor: pointer;
    transition: all 0.2s ease;
    background: rgba(99, 102, 241, 0.05);
  }}
  .dropzone.dragover {{
    border-color: var(--accent2);
    background: rgba(34, 211, 238, 0.1);
    transform: scale(1.01);
  }}
  .dropzone-icon {{ font-size: 2.4rem; margin-bottom: 8px; }}
  .dropzone-title {{ font-weight: 600; font-size: 1.02rem; margin-bottom: 6px; }}
  .dropzone-sub {{ font-size: 0.84rem; color: var(--muted); }}
  .file-list {{
    margin-top: 18px;
    display: flex;
    flex-direction: column;
    gap: 10px;
    max-height: 300px;
    overflow-y: auto;
  }}
  .file-item {{
    background: rgba(15, 23, 42, 0.78);
    border: 1px solid rgba(148, 163, 184, 0.14);
    border-radius: 12px;
    padding: 11px 14px;
  }}
  .file-top {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 10px;
    margin-bottom: 6px;
  }}
  .file-name {{
    font-size: 0.9rem;
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }}
  .file-meta {{
    font-size: 0.78rem;
    color: var(--muted);
    white-space: nowrap;
  }}
  .bar-bg {{
    width: 100%;
    height: 6px;
    background: rgba(148, 163, 184, 0.16);
    border-radius: 999px;
    overflow: hidden;
  }}
  .bar-fill {{
    height: 100%;
    width: 0%;
    background: linear-gradient(90deg, var(--accent), var(--accent2));
    transition: width 0.15s ease;
  }}
  .bar-fill.done {{ background: var(--success); }}
  .bar-fill.err {{ background: var(--danger); }}
  .note-box {{ margin-top: 16px; }}
  .note-box label {{
    display: block;
    font-size: 0.84rem;
    color: var(--muted);
    margin-bottom: 6px;
  }}
  .note-box textarea {{
    width: 100%;
    min-height: 68px;
    background: rgba(15, 23, 42, 0.85);
    border: 1px solid rgba(148, 163, 184, 0.22);
    border-radius: 12px;
    color: var(--text);
    padding: 10px 12px;
    font-family: inherit;
    font-size: 0.92rem;
    resize: vertical;
  }}
  .actions {{ margin-top: 18px; display: flex; gap: 10px; flex-wrap: wrap; }}
  .btn {{
    flex: 1;
    min-width: 180px;
    padding: 14px 18px;
    border-radius: 12px;
    border: none;
    font-weight: 600;
    font-size: 0.98rem;
    cursor: pointer;
    transition: transform 0.12s ease, opacity 0.2s ease;
  }}
  .btn:active {{ transform: scale(0.98); }}
  .btn-primary {{
    background: linear-gradient(135deg, var(--accent), #4f46e5);
    color: white;
    box-shadow: 0 8px 24px rgba(99, 102, 241, 0.35);
  }}
  .btn-primary:disabled {{ opacity: 0.45; cursor: not-allowed; }}
  .done-screen {{
    text-align: center;
    padding: 28px 10px;
  }}
  .done-screen h2 {{ margin: 10px 0 8px; color: var(--success); }}
  .done-screen p {{ color: var(--muted); font-size: 0.94rem; line-height: 1.5; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <div class="brand">⚡ Antigravity Upload</div>
    <div class="badge" id="timerBadge">{t_badge_active}</div>
  </div>

  <div id="mainView" style="display: {'none' if is_completed else 'block'};">
    <div class="context-box">
      <strong>{t_ctx_label}</strong><br>{ctx}
    </div>

    <div class="dropzone" id="dropzone">
      <div class="dropzone-icon">📁</div>
      <div class="dropzone-title">{t_drop_title}</div>
      <div class="dropzone-sub">{t_drop_sub}</div>
      <input type="file" id="fileInput" multiple style="display:none;">
    </div>

    <div class="file-list" id="fileList"></div>

    <div class="note-box">
      <label for="userNote">{t_note_label}</label>
      <textarea id="userNote" placeholder="{t_note_ph}"></textarea>
    </div>

    <div class="actions">
      <button class="btn btn-primary" id="completeBtn" disabled>
        {t_btn_idle}
      </button>
    </div>
  </div>

  <div id="doneView" class="done-screen" style="display: {'block' if is_completed else 'none'};">
    <div style="font-size: 3rem;">✅</div>
    <h2>{t_done_h2}</h2>
    <p>{t_done_p}</p>
  </div>
</div>

<script>
const TOKEN = {json.dumps(token)};
const EXPIRES_AT = {expires_ts};
const existingFiles = {existing_files};
const dropzone = document.getElementById('dropzone');
const fileInput = document.getElementById('fileInput');
const fileList = document.getElementById('fileList');
const completeBtn = document.getElementById('completeBtn');
const timerBadge = document.getElementById('timerBadge');

let uploadedCount = existingFiles.length;
let activeUploads = 0;

function formatBytes(b) {{
  if (b < 1024) return b + ' B';
  if (b < 1048576) return (b / 1024).toFixed(1) + ' KB';
  if (b < 1073741824) return (b / 1048576).toFixed(2) + ' MB';
  return (b / 1073741824).toFixed(2) + ' GB';
}}

function updateCompleteBtn() {{
  completeBtn.disabled = !(uploadedCount > 0 && activeUploads === 0);
  if (activeUploads > 0) {{
    completeBtn.textContent = `⏳ {t_uploading} (${{activeUploads}})...`;
  }} else if (uploadedCount > 0) {{
    completeBtn.textContent = `🚀 {t_finish_n[0]} (${{uploadedCount}} {t_finish_n[1]}${{uploadedCount > 1 ? 's' : ''}})`;
  }} else {{
    completeBtn.textContent = {json.dumps(t_btn_idle)};
  }}
}}

function addExistingRow(f) {{
  const item = document.createElement('div');
  item.className = 'file-item';
  item.innerHTML = `
    <div class="file-top">
      <div class="file-name">✅ ${{f.name}}</div>
      <div class="file-meta">${{formatBytes(f.size || 0)}}</div>
    </div>
    <div class="bar-bg"><div class="bar-fill done" style="width:100%;"></div></div>
  `;
  fileList.appendChild(item);
}}

existingFiles.forEach(addExistingRow);
updateCompleteBtn();

function uploadFile(file) {{
  activeUploads++;
  updateCompleteBtn();

  const item = document.createElement('div');
  item.className = 'file-item';
  item.innerHTML = `
    <div class="file-top">
      <div class="file-name">📄 ${{file.name}}</div>
      <div class="file-meta">0% • ${{formatBytes(file.size)}}</div>
    </div>
    <div class="bar-bg"><div class="bar-fill"></div></div>
  `;
  fileList.appendChild(item);

  const meta = item.querySelector('.file-meta');
  const fill = item.querySelector('.bar-fill');
  const form = new FormData();
  form.append('file', file, file.name);

  const xhr = new XMLHttpRequest();
  xhr.open('POST', `/api/upload/${{TOKEN}}`, true);

  xhr.upload.onprogress = (e) => {{
    if (e.lengthComputable) {{
      const pct = Math.round((e.loaded / e.total) * 100);
      fill.style.width = pct + '%';
      meta.textContent = `${{pct}}% • ${{formatBytes(e.loaded)}} / ${{formatBytes(e.total)}}`;
    }}
  }};

  xhr.onload = () => {{
    activeUploads--;
    if (xhr.status >= 200 && xhr.status < 300) {{
      uploadedCount++;
      fill.style.width = '100%';
      fill.classList.add('done');
      meta.textContent = `✅ {t_received} • ${{formatBytes(file.size)}}`;
    }} else {{
      fill.classList.add('err');
      meta.textContent = `❌ {t_err} (${{xhr.status}})`;
    }}
    updateCompleteBtn();
  }};

  xhr.onerror = () => {{
    activeUploads--;
    fill.classList.add('err');
    meta.textContent = '❌ {t_net_err}';
    updateCompleteBtn();
  }};

  xhr.send(form);
}}

dropzone.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', (e) => {{
  Array.from(e.target.files).forEach(uploadFile);
  fileInput.value = '';
}});

dropzone.addEventListener('dragover', (e) => {{
  e.preventDefault();
  dropzone.classList.add('dragover');
}});
dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
dropzone.addEventListener('drop', (e) => {{
  e.preventDefault();
  dropzone.classList.remove('dragover');
  Array.from(e.dataTransfer.files).forEach(uploadFile);
}});

completeBtn.addEventListener('click', async () => {{
  completeBtn.disabled = true;
  completeBtn.textContent = {json.dumps("⏳ " + t_sending)};
  const note = document.getElementById('userNote').value || '';
  try {{
    const res = await fetch(`/api/complete/${{TOKEN}}`, {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ note }})
    }});
    if (res.ok) {{
      document.getElementById('mainView').style.display = 'none';
      document.getElementById('doneView').style.display = 'block';
    }} else {{
      alert('Erreur lors de la finalisation. Réessayez.');
      updateCompleteBtn();
    }}
  }} catch (err) {{
    alert('Erreur réseau : ' + err.message);
    updateCompleteBtn();
  }}
}});

setInterval(() => {{
  const rem = Math.max(0, EXPIRES_AT - Math.floor(Date.now() / 1000));
  const m = Math.floor(rem / 60);
  const s = rem % 60;
  timerBadge.textContent = rem > 0 ? `⏳ ${{m}}m ${{String(s).padStart(2, '0')}}s` : {json.dumps(t_expired)};
}}, 1000);
</script>
</body>
</html>"""


async def start_upload_server() -> int:
    """Start the embedded aiohttp upload & internal wake-up server."""
    global _web_runner, _active_port
    from aiohttp import web

    secret = _get_or_create_internal_secret()

    async def handle_health(request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "service": "antigravity-upload-portal"})

    async def handle_page(request: web.Request) -> web.Response:
        token = request.match_info["token"]
        sess = get_session(token)
        if not sess:
            return web.Response(text="<h2>404 — Lien d'envoi introuvable ou supprimé.</h2>", status=404, content_type="text/html")
        if time.time() > sess["expires_at"] and sess["status"] != "completed":
            return web.Response(text="<h2>⏳ Ce lien d'envoi temporaire a expiré.</h2>", status=410, content_type="text/html")
        return web.Response(text=_render_upload_page(sess), content_type="text/html")

    async def handle_upload(request: web.Request) -> web.Response:
        token = request.match_info["token"]
        sess = get_session(token)
        if not sess:
            return web.json_response({"ok": False, "error": "Session not found"}, status=404)
        if sess["status"] == "completed":
            return web.json_response({"ok": False, "error": "Session already completed"}, status=409)
        if time.time() > sess["expires_at"]:
            return web.json_response({"ok": False, "error": "Session expired"}, status=410)

        dest_dir = Path(sess["dest_dir"])
        reader = await request.multipart()
        uploaded: List[Dict[str, Any]] = []

        while True:
            part = await reader.next()
            if part is None:
                break
            if part.name != "file":
                continue
            orig_name = part.filename or f"upload_{int(time.time())}"
            dest_path = _unique_dest_path(dest_dir, orig_name)
            total_bytes = 0
            with open(dest_path, "wb") as f:
                while True:
                    chunk = await part.read_chunk(262144)  # 256 KB streaming chunks
                    if not chunk:
                        break
                    f.write(chunk)
                    total_bytes += len(chunk)

            mime_type, _ = mimetypes.guess_type(str(dest_path))
            uploaded.append({
                "name": dest_path.name,
                "original_name": orig_name,
                "path": str(dest_path.resolve()),
                "size": total_bytes,
                "mime": mime_type or "application/octet-stream",
            })

        if not uploaded:
            return web.json_response({"ok": False, "error": "No file received"}, status=400)

        conn = get_db()
        cur = conn.cursor()
        cur.execute("SELECT files_json FROM upload_sessions WHERE token = ?", (token,))
        row = cur.fetchone()
        current_files = json.loads(row[0] or "[]") if row else []
        current_files.extend(uploaded)
        cur.execute(
            "UPDATE upload_sessions SET status = 'uploading', files_json = ? WHERE token = ?",
            (json.dumps(current_files, ensure_ascii=False), token),
        )
        conn.commit()
        conn.close()
        return web.json_response({"ok": True, "uploaded": uploaded})

    async def handle_complete(request: web.Request) -> web.Response:
        token = request.match_info["token"]
        sess = get_session(token)
        if not sess:
            return web.json_response({"ok": False, "error": "Session not found"}, status=404)
        if sess["status"] == "completed":
            return web.json_response({"ok": True, "already_completed": True})

        note = ""
        try:
            body = await request.json()
            note = str(body.get("note", "")).strip()
        except Exception:
            pass

        result = complete_session_and_build_prompt(token, note=note)
        if not result:
            return web.json_response({"ok": True, "already_completed": True})

        if _agent_wakeup_callback and result["chat_id"]:
            asyncio.create_task(
                _agent_wakeup_callback(
                    result["chat_id"],
                    result["wakeup_prompt"],
                    result["header"],
                    result["tg_msg_id"],
                )
            )

        return web.json_response({"ok": True, "files_count": result["files_count"]})

    async def handle_internal_self_call(request: web.Request) -> web.Response:
        if request.headers.get("X-Internal-Secret") != secret:
            return web.json_response({"ok": False, "error": "Unauthorized"}, status=403)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "Invalid JSON"}, status=400)

        chat_id = int(data.get("chat_id") or auth_mgr.get_primary_admin_id() or 0)
        prompt = str(data.get("prompt", "")).strip()
        header = str(data.get("header", "")).strip()
        if not chat_id or not prompt:
            return web.json_response({"ok": False, "error": "Missing chat_id or prompt"}, status=400)

        if _agent_wakeup_callback:
            asyncio.create_task(_agent_wakeup_callback(chat_id, prompt, header, 0))
            return web.json_response({"ok": True, "dispatched": True})
        return web.json_response({"ok": False, "error": "No wakeup callback registered"}, status=503)

    app = web.Application(client_max_size=0)  # Unlimited upload size (streamed to disk)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/u/{token}", handle_page)
    app.router.add_post("/api/upload/{token}", handle_upload)
    app.router.add_post("/api/complete/{token}", handle_complete)
    app.router.add_post("/internal/self-call", handle_internal_self_call)

    _web_runner = web.AppRunner(app)
    await _web_runner.setup()

    port = DEFAULT_UPLOAD_PORT
    for candidate in (DEFAULT_UPLOAD_PORT, 0):
        try:
            site = web.TCPSite(_web_runner, "0.0.0.0", candidate)
            await site.start()
            # Retrieve actual bound port if 0 was used
            sockets = site._server.sockets if site._server else []
            if sockets:
                port = sockets[0].getsockname()[1]
            break
        except OSError:
            continue

    _active_port = port
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    PORT_FILE.write_text(str(port), encoding="utf-8")
    logger.info(f"Temporary Web Upload Portal listening on 0.0.0.0:{port}")
    return port


def main():
    parser = argparse.ArgumentParser(description="Antigravity Temporary Web Upload Portal CLI")
    sub = parser.add_subparsers(dest="command")

    p_create = sub.add_parser("create", help="Create a temporary upload page URL")
    p_create.add_argument("--context", "-c", default="", help="Context / instructions for what to do once files are uploaded")
    p_create.add_argument("--chat", type=int, default=0, help="Target Telegram Chat ID (defaults to TG_CURRENT_CHAT_ID or admin)")
    p_create.add_argument("--ttl", type=int, default=3600, help="Expiration in seconds (default: 3600)")
    p_create.add_argument("--json", action="store_true", help="Output JSON")

    p_status = sub.add_parser("status", help="Check an upload session status")
    p_status.add_argument("token", help="Session token")

    args = parser.parse_args()
    if args.command == "create":
        chat_id = args.chat or int(os.getenv("TG_CURRENT_CHAT_ID", "0") or 0) or (auth_mgr.get_primary_admin_id() or 0)
        sess = create_upload_session(chat_id=chat_id, context_prompt=args.context, ttl_seconds=args.ttl)
        if args.json:
            print(json.dumps(sess, indent=2, ensure_ascii=False))
            return
        print(f"✅ Temporary upload page created (expires in {args.ttl // 60} min):")
        for item in sess["urls"]["all"]:
            print(f"  • {item['label']}: {item['url']}")
        print(f"  • Destination folder: {sess['dest_dir']}")
        print("ℹ️ Once the user finishes uploading, the AI agent will be automatically woken up with the file paths.")
    elif args.command == "status":
        sess = get_session(args.token)
        print(json.dumps(sess, indent=2, ensure_ascii=False) if sess else "❌ Session not found.")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
