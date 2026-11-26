# seedbox-sync

Monitors a local [Transmission](https://transmissionbt.com/) instance for completed torrents and automatically uploads them to a remote seedbox via SFTP, registering the torrent in the seedbox's Transmission for verification and seeding.

## How it works

```
Local Transmission  →  SFTP upload  →  Seedbox Transmission
  (completed)         (with resume)      (verify + seed)
```

1. Polls local Transmission for completed torrents
2. Skips torrents that don't match the configured tracker filter(s)
3. Uploads files to the seedbox via SFTP (resumes interrupted uploads automatically)
4. Adds the torrent to the seedbox's Transmission, triggers verification, then starts seeding
5. Records completion in a local SQLite database to avoid re-uploading
6. Removes the torrent from local Transmission after a successful upload

## Requirements

- Python 3.10+
- Local Transmission (3.x or 4.x)
- SSH/SFTP access to a seedbox running Transmission

## Setup

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

Copy-Item config.example.json config.json
# Edit config.json with your credentials
```

Before the first run, establish SSH known hosts:

```powershell
ssh your_user@your_seedbox_host
```

Accept the host key when prompted (`yes`). Paramiko uses OpenSSH's `known_hosts` and rejects unknown hosts.

## Configuration

```json
{
  "local_transmission": {
    "url": "http://127.0.0.1:9091/transmission/rpc",
    "username": "",
    "password": ""
  },
  "seedbox": {
    "host": "your_seedbox_host",
    "ssh_port": 22,
    "rpc_url": "http://your_seedbox_host:PORT/transmission/rpc",
    "username": "your_username",
    "ssh_password": "your_ssh_password",
    "rpc_password": "your_transmission_password",
    "remote_download_dir": "~/downloads/transmission"
  },
  "monitor": {
    "interval_seconds": 60,
    "database": "state.db",
    "tracker_filters": ["my-tracker.com"]
  }
}
```

### tracker_filters

Controls which torrents are synced based on their tracker announce URL. Each entry is a case-insensitive substring match.

```json
// Sync only from one tracker
"tracker_filters": ["my-tracker.com"]

// Sync from multiple trackers
"tracker_filters": ["tracker-a.com", "tracker-b.org"]

// Sync all torrents regardless of tracker
"tracker_filters": []
```

## Usage

```powershell
# Single pass — useful for testing
.\.venv\Scripts\python.exe server.py --once

# Continuous mode (polls every interval_seconds)
.\.venv\Scripts\python.exe server.py
```

Logs are written to `logs/sync.log` with automatic rotation (5 MB per file, 7 files retained). Files older than 7 days are deleted on startup.

## Running as a background service (Windows)

Registers the process in Task Scheduler to start at logon and restart automatically on failure.

```powershell
# Install (run once)
.\install-task.ps1

# Remove
.\install-task.ps1 -Remove

# Monitor logs in real time
Get-Content -Path "logs\sync.log" -Wait -Tail 50
```

## Pre-populating the state database

If torrents already exist on both local and seedbox Transmission, use `mark-existing.py` to mark them as synced and skip re-uploading.

```powershell
# See all tracker domains in local Transmission
.\.venv\Scripts\python.exe mark-existing.py --list-trackers

# Dry run
.\.venv\Scripts\python.exe mark-existing.py --tracker my-tracker.com --dry-run

# Write to database
.\.venv\Scripts\python.exe mark-existing.py --tracker my-tracker.com
```

## Security notes

- `config.json` contains plaintext credentials — it is excluded from version control via `.gitignore`
- SSH uses OpenSSH `known_hosts` with `RejectPolicy` — unknown hosts are rejected
- All remote file paths are validated against `../` traversal before upload
- Local Transmission RPC should bind only to `127.0.0.1`
