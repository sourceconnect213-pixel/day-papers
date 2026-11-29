#!/usr/bin/env python3
"""Telegram + Google Drive sync for ICT PHY day papers (PHY 33 onwards).

  python scripts/phy_pipeline.py drive-bootstrap  # copy complete PHY pairs already in Drive into sources/phy-auto
  python scripts/phy_pipeline.py telegram         # download new PHY question + marking PDFs from the channel
  python scripts/phy_pipeline.py drive-sync       # upload raw PDFs + crops to the existing Drive folders

Secrets come only from environment variables (GitHub Actions secrets):
TELEGRAM_API_ID, TELEGRAM_API_HASH, TELEGRAM_SESSION, GOOGLE_OAUTH_JSON (or GOOGLE_SERVICE_ACCOUNT_JSON).
"""
from __future__ import annotations

import asyncio
import io
import json
import mimetypes
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "sources" / "phy-auto"
ASSETS = ROOT / "assets"
REPORT = Path(os.environ.get("PHY_PIPELINE_REPORT", "/tmp/phy-new.json"))
FIRST_AUTO_PAPER = 33
CHANNEL = os.environ.get("TELEGRAM_CHANNEL", "ictfromabc28").lstrip("@")
HISTORY_LIMIT = int(os.environ.get("TELEGRAM_HISTORY_LIMIT", "400"))

# Existing Drive folders (IDs are not secrets; override with env vars if moved).
RAW_PARENT_ID = os.environ.get("DRIVE_PHY_RAW_PARENT_ID", "1Kc222cVzPKEGYfLZ8jkoB_1KUTVhqepc")   # ICT/Days Paper
CROP_PARENT_ID = os.environ.get("DRIVE_PHY_CROP_PARENT_ID", "1IK-bTGJ9tA7BRgxGml4iQMeAq2fy7TSo")  # Day Papers Cropped Images
FOLDER_MIME = "application/vnd.google-apps.folder"
PHY_RE = re.compile(r"(?i)\bPHY[\s_-]*0*(\d{1,3})\b")


# ---------------------------------------------------------------- helpers
def floor() -> int:
    """Highest PHY paper that already has both PDFs in the repository."""
    best = FIRST_AUTO_PAPER - 1
    for path in SOURCES.glob("PHY*_MARKING.pdf"):
        m = re.fullmatch(r"PHY(\d+)_MARKING", path.stem)
        if m and (SOURCES / f"PHY{m.group(1)}.pdf").exists():
            best = max(best, int(m.group(1)))
    return best


def validate_pdf(path: Path) -> None:
    if not path.exists() or path.stat().st_size < 1000 or path.read_bytes()[:5] != b"%PDF-":
        raise RuntimeError(f"Not a valid PDF: {path}")


def add_to_report(numbers: list[int], source: str) -> None:
    data = json.loads(REPORT.read_text()) if REPORT.exists() else {"papers": []}
    for n in numbers:
        if n not in data["papers"]:
            data["papers"].append(n)
    data["papers"].sort()
    data.setdefault("sources", {})[source] = numbers
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(data, indent=2) + "\n")


def drive_service():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from drive_auth import drive_credentials
    from googleapiclient.discovery import build

    creds = drive_credentials()
    if creds is None:
        return None
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def list_children(service, parent_id: str, folders_only: bool = False) -> list[dict]:
    q = f"'{parent_id}' in parents and trashed = false"
    if folders_only:
        q += f" and mimeType = '{FOLDER_MIME}'"
    rows, token = [], None
    while True:
        res = service.files().list(q=q, fields="nextPageToken,files(id,name,mimeType)",
                                   pageSize=1000, pageToken=token, spaces="drive").execute()
        rows += res.get("files", [])
        token = res.get("nextPageToken")
        if not token:
            return rows


def ensure_folder(service, parent_id: str, name: str) -> str:
    for row in list_children(service, parent_id, folders_only=True):
        # Reuse folders whose names differ only by spaces/case ("PHY 33 " == "phy 33").
        if row["name"].strip().casefold() == name.strip().casefold():
            return row["id"]
    created = service.files().create(
        body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent_id]}, fields="id"
    ).execute()
    print(f"Drive: created folder {name}")
    return created["id"]


def upload(service, parent_id: str, local: Path, name: str) -> None:
    from googleapiclient.http import MediaFileUpload

    media = MediaFileUpload(str(local), mimetype=mimetypes.guess_type(name)[0] or "application/octet-stream")
    existing = [r for r in list_children(service, parent_id) if r["name"] == name]
    if existing:
        service.files().update(fileId=existing[0]["id"], media_body=media).execute()
        print(f"Drive: updated {name}")
    else:
        service.files().create(body={"name": name, "parents": [parent_id]}, media_body=media, fields="id").execute()
        print(f"Drive: uploaded {name}")


# ---------------------------------------------------------------- commands
def drive_bootstrap() -> None:
    service = drive_service()
    if service is None:
        print("Drive bootstrap skipped: no Google Drive secret set.")
        return
    from googleapiclient.http import MediaIoBaseDownload

    folders = {}
    for row in list_children(service, RAW_PARENT_ID, folders_only=True):
        m = re.fullmatch(r"(?i)PHY\s*0*(\d{1,3})", row["name"].strip())
        if m:
            folders[int(m.group(1))] = row["id"]

    got, n = [], floor() + 1
    while n in folders:
        pair = {}
        for row in list_children(service, folders[n]):
            m = PHY_RE.search(row["name"])
            if m and int(m.group(1)) == n and row["name"].lower().endswith(".pdf"):
                pair["marking" if "marking" in row["name"].lower() else "question"] = row["id"]
        if set(pair) != {"question", "marking"}:
            print(f"Drive PHY {n}: only {sorted(pair)} present — stopping.")
            break
        SOURCES.mkdir(parents=True, exist_ok=True)
        for kind, fid in pair.items():
            dst = SOURCES / (f"PHY{n}_MARKING.pdf" if kind == "marking" else f"PHY{n}.pdf")
            buf = io.BytesIO()
            dl = MediaIoBaseDownload(buf, service.files().get_media(fileId=fid))
            done = False
            while not done:
                _, done = dl.next_chunk()
            dst.write_bytes(buf.getvalue())
            validate_pdf(dst)
        print(f"Drive PHY {n}: copied question + marking PDFs into the repository")
        got.append(n)
        n += 1
    add_to_report(got, "drive")


async def _telegram() -> None:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    api_id = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    # Pasted secrets often pick up spaces or line breaks; a session string never contains any.
    session = "".join(os.environ.get("TELEGRAM_SESSION", "").split())
    if not (api_id and api_hash and session):
        raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH / TELEGRAM_SESSION secrets are missing")

    start = floor()
    print(f"Telegram @{CHANNEL}: repository has PHY up to {start}")
    client = TelegramClient(StringSession(session), int(api_id), api_hash)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise RuntimeError("TELEGRAM_SESSION is not authorized")
        found: dict[int, dict] = {}
        async for msg in client.iter_messages(CHANNEL, limit=HISTORY_LIMIT):
            f = getattr(msg, "file", None)
            if not getattr(msg, "document", None) or not f:
                continue
            name = (f.name or "").strip()
            if (f.mime_type or "").lower() != "application/pdf" and not name.lower().endswith(".pdf"):
                continue
            text = f"{name}\n{msg.raw_text or ''}"
            m = PHY_RE.search(text)
            if not m or int(m.group(1)) <= start:
                continue
            kind = "marking" if re.search(r"(?i)\bmarking\b", text) else "question"
            found.setdefault(int(m.group(1)), {}).setdefault(kind, msg)  # newest first

        got, n = [], start + 1
        while set(found.get(n, {})) == {"question", "marking"}:
            SOURCES.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory() as td:
                for kind, dst_name in (("question", f"PHY{n}.pdf"), ("marking", f"PHY{n}_MARKING.pdf")):
                    tmp = Path(td) / dst_name
                    await client.download_media(found[n][kind], file=str(tmp))
                    validate_pdf(tmp)
                    (SOURCES / dst_name).write_bytes(tmp.read_bytes())
            print(f"Telegram PHY {n}: downloaded question + marking PDFs")
            got.append(n)
            n += 1
        if not got:
            print(f"No complete new PHY pair yet (next expected PHY {n}).")
        add_to_report(got, "telegram")
    finally:
        await client.disconnect()


def drive_sync() -> None:
    service = drive_service()
    papers = json.loads(REPORT.read_text()).get("papers", []) if REPORT.exists() else []
    if service is None or not papers:
        print("Drive sync: nothing to upload." if service else "Drive sync skipped: no Google Drive secret set.")
        return
    report = json.loads((ROOT / "phy-auto-report.json").read_text())
    published = {p["n"]: p for p in report["published"]}
    for n in papers:
        raw = ensure_folder(service, RAW_PARENT_ID, f"PHY {n:02d}")
        upload(service, raw, SOURCES / f"PHY{n}.pdf", f"2028 PHY {n}.pdf")
        upload(service, raw, SOURCES / f"PHY{n}_MARKING.pdf", f"2028 PHY {n} MARKING.pdf")
        paper = published.get(n)
        if not paper:
            print(f"PHY {n}: crops not verified, so only the raw PDFs were uploaded.")
            continue
        crop_root = ensure_folder(service, CROP_PARENT_ID, f"PHY {n:02d}")
        folder = f"phy-{n:02d}"
        for q in range(1, len(paper["a"]) + 1):
            qdir = ensure_folder(service, crop_root, f"Q{q:02d}")
            upload(service, qdir, ASSETS / "questions" / folder / f"q-{q:02d}.jpg", "question.jpg")
            parts = paper["parts"].get(str(q), 1)
            if parts == 1:
                upload(service, qdir, ASSETS / "markings" / folder / f"q-{q:02d}.jpg", "marking.jpg")
            else:
                for k in range(1, parts + 1):
                    upload(service, qdir, ASSETS / "markings" / folder / f"q-{q:02d}-{k:02d}.jpg", f"marking-{k:02d}.jpg")
        print(f"Drive: PHY {n:02d} raw PDFs + {len(paper['a'])} cropped questions synced")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "drive-bootstrap":
        drive_bootstrap()
    elif cmd == "telegram":
        asyncio.run(_telegram())
    elif cmd == "drive-sync":
        drive_sync()
    else:
        sys.exit(__doc__)
