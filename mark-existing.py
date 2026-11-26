"""
Popula o state.db marcando como 'seeded' todos os torrents que já existem
tanto no Transmission local quanto no Transmission remoto (seedbox),
opcionalmente filtrando por tracker.

Uso:
    # Ver todos os trackers presentes nos torrents locais
    .venv\Scripts\python.exe mark-existing.py --list-trackers

    # Simular sem gravar (filtrando por tracker)
    .venv\Scripts\python.exe mark-existing.py --tracker asc --dry-run

    # Gravar de verdade
    .venv\Scripts\python.exe mark-existing.py --tracker asc
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from server import TransmissionRPC, db_init, db_set, db_status, load_config, value, torrent_matches_tracker

ROOT = Path(__file__).resolve().parent

TORRENT_FIELDS = [
    "id", "hashString", "name", "downloadDir",
    "percentDone", "isFinished", "trackers",
]


def get_tracker_domains(torrent: dict) -> list[str]:
    """Retorna os hostnames únicos dos trackers de um torrent."""
    domains = []
    for tracker in value(torrent, "trackers", default=[]):
        announce = value(tracker, "announce", default="")
        if announce:
            try:
                domains.append(urlparse(announce).hostname or announce)
            except Exception:
                domains.append(announce)
    return list(dict.fromkeys(domains))  # deduplica mantendo ordem


def main() -> int:
    parser = argparse.ArgumentParser(description="Pré-popula state.db com torrents já sincronizados.")
    parser.add_argument("--tracker", metavar="TEXTO", help="Filtra torrents cujo tracker contém este texto (ex: asc, tracker.asc).")
    parser.add_argument("--list-trackers", action="store_true", help="Lista todos os trackers encontrados nos torrents locais e encerra.")
    parser.add_argument("--dry-run", action="store_true", help="Exibe o que seria gravado sem alterar o banco.")
    args = parser.parse_args()

    cfg = load_config()
    local_cfg   = cfg["local_transmission"]
    seed_cfg    = cfg["seedbox"]
    monitor_cfg = cfg.get("monitor", {})
    db_path     = ROOT / monitor_cfg.get("database", "state.db")

    local_rpc  = TransmissionRPC(local_cfg["url"], local_cfg.get("username", ""), local_cfg.get("password", ""))

    print("Buscando torrents no Transmission local...")
    # Sobrescreve o get_torrents padrão para incluir o campo trackers
    result = local_rpc.call("torrent-get", {"fields": TORRENT_FIELDS})
    local_torrents = result.get("torrents", [])
    print(f"  {len(local_torrents)} torrents encontrados.")

    # -- Modo listagem de trackers --
    if args.list_trackers:
        counts: dict[str, int] = {}
        for t in local_torrents:
            for domain in get_tracker_domains(t):
                counts[domain] = counts.get(domain, 0) + 1
        print()
        print(f"{'Tracker':<55} {'Torrents':>8}")
        print("-" * 65)
        for domain, count in sorted(counts.items(), key=lambda x: -x[1]):
            print(f"  {domain:<53} {count:>8}")
        print()
        print("Use --tracker com parte do hostname para filtrar (ex: --tracker asc).")
        return 0

    if not args.tracker:
        parser.error("Informe --tracker TEXTO ou use --list-trackers para ver os trackers disponíveis.")

    remote_rpc = TransmissionRPC(seed_cfg["rpc_url"], seed_cfg["username"], seed_cfg["rpc_password"])
    print("Buscando torrents no Transmission remoto...")
    remote_torrents = remote_rpc.get_torrents()
    print(f"  {len(remote_torrents)} torrents encontrados.")

    remote_hashes: dict[str, dict] = {
        str(value(t, "hashString", "hash_string", default="")).lower(): t
        for t in remote_torrents
    }

    conn = db_init(db_path)

    already  = 0
    marked   = 0
    missing  = 0
    filtered = 0

    for torrent in local_torrents:
        torrent_hash = str(value(torrent, "hashString", "hash_string", default="")).lower()
        name = value(torrent, "name", default="(sem nome)")

        if not torrent_hash:
            continue

        if not torrent_matches_tracker(torrent, args.tracker):
            filtered += 1
            continue

        if torrent_hash not in remote_hashes:
            missing += 1
            print(f"  [só local]  {name}")
            continue

        current_status = db_status(conn, torrent_hash)
        if current_status == "seeded":
            already += 1
            print(f"  [já no banco] {name}")
            continue

        remote_id = value(remote_hashes[torrent_hash], "id", default="?")
        if args.dry_run:
            print(f"  [dry-run] marcaria como seeded: {name}  (remote_id={remote_id})")
        else:
            db_set(conn, torrent_hash, name, "seeded", f"remote_id={remote_id},pre_populated=true")
            print(f"  [gravado] {name}  (remote_id={remote_id})")
        marked += 1

    conn.close()

    print()
    print("Resumo:")
    print(f"  Filtro usado             : --tracker {args.tracker}")
    print(f"  Torrents de outros trackers (ignorados): {filtered}")
    print(f"  Já estavam no banco      : {already}")
    print(f"  {'Seriam marcados' if args.dry_run else 'Marcados como seeded':<27}: {marked}")
    print(f"  Só no local (pendentes)  : {missing}")

    if args.dry_run:
        print()
        print("Modo dry-run: nada foi gravado. Rode sem --dry-run para gravar.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
