# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

This is a Windows-to-seedbox sync service. It monitors a local Transmission instance for completed torrents, uploads the data via SFTP to a remote seedbox (Ultra.cc), and registers the torrent in the remote Transmission for verification and seeding.

## Setup

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item config.example.json config.json
# Edit config.json with credentials
```

Before the first run, establish SSH known hosts manually:
```powershell
ssh <user>@<remote_host>
```

## Running

```powershell
# Single pass (useful for testing)
.\.venv\Scripts\python.exe server.py --once

# Continuous mode (default 60s interval)
.\.venv\Scripts\python.exe server.py
```

There are no automated tests or linters configured.

## Architecture

**Entry point:** `server.py` — polling loop that calls `sync_torrents()` on each interval.

**Key modules:**

- `transmission_rpc.py` — Dual-mode Transmission client. Tries legacy RPC first, falls back to JSON-RPC (Transmission 4.1+). Auto-detects and caches the working mode. Handles case-insensitive field names for cross-version compatibility.
- `sftp.py` — Paramiko SSH/SFTP client. Uses OpenSSH `known_hosts` with `RejectPolicy` (unknown hosts are rejected). Uploads use atomic rename via `.part` temp files.
- `state.py` — SQLite (`state.db`) tracking which torrents have been synced, preventing redundant uploads. Uses `ON CONFLICT...DO UPDATE` for idempotent writes.
- `config.py` — Loads `config.json` with local/remote Transmission credentials, SFTP credentials, polling interval, and `tracker_filters` (list of tracker substrings; empty = sync all).

**Sync flow:**
1. Query local Transmission for completed torrents
2. Verify source files exist locally (guards against Radarr/Sonarr data loss)
3. Check `state.db` to skip already-synced torrents
4. Add torrent to remote Transmission (paused)
5. Upload files via SFTP
6. Trigger verification and start seeding remotely
7. Record completion in `state.db`

Per-torrent exceptions are caught and logged without stopping the loop — one failed torrent doesn't block others.

## Security Notes

- All torrent file paths are validated against `../` traversal and absolute path injection before SFTP upload.
- `config.json` contains plaintext credentials — protect it at the OS level.
- Local Transmission RPC should bind only to `127.0.0.1`.
- Logs are written to `logs/sync.log`.
