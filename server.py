from __future__ import annotations

import argparse
import base64
import json
import logging
import logging.handlers
import posixpath
import sqlite3
import sys
import time
from pathlib import Path, PurePosixPath
from typing import Any

import paramiko
import requests


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)


def setup_logging() -> None:
    # Rotação: máximo 5 MB por arquivo, mantém 7 arquivos (~35 MB total)
    file_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "sync.log",
        maxBytes=5 * 1024 * 1024,
        backupCount=7,
        encoding="utf-8",
    )

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            file_handler,
            logging.StreamHandler(sys.stdout),
        ],
    )

    # Remove arquivos de log com mais de 7 dias
    cutoff = time.time() - 7 * 24 * 3600
    for f in LOG_DIR.glob("sync.log*"):
        if f.stat().st_mtime < cutoff:
            f.unlink()
            logging.info("Log antigo removido: %s", f.name)


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(
            f"Não encontrei {CONFIG_PATH}. Copie config.example.json para config.json."
        )
    with CONFIG_PATH.open("r", encoding="utf-8") as f:
        cfg = json.load(f)
    return cfg


class TransmissionRPC:
    """Cliente compatível com o RPC legado e o JSON-RPC do Transmission 4.1+."""

    def __init__(self, url: str, username: str = "", password: str = "", timeout: int = 30):
        self.url = url
        self.http = requests.Session()
        if username or password:
            self.http.auth = (username, password)
        self.http.headers.update({"User-Agent": "seedbox-sync/1.0"})
        self.timeout = timeout
        self.session_id: str | None = None
        self.mode: str | None = None
        self.request_id = 0

    @staticmethod
    def _to_snake(value: str) -> str:
        out = []
        for char in value:
            if char.isupper():
                out.append("_")
                out.append(char.lower())
            else:
                out.append(char)
        return "".join(out).replace("-", "_")

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {}
        if self.session_id:
            headers["X-Transmission-Session-Id"] = self.session_id
        response = self.http.post(
            self.url, json=payload, headers=headers, timeout=self.timeout
        )
        if response.status_code == 409:
            self.session_id = response.headers.get("X-Transmission-Session-Id")
            if not self.session_id:
                raise RuntimeError("Transmission respondeu 409 sem Session-Id.")
            headers["X-Transmission-Session-Id"] = self.session_id
            response = self.http.post(
                self.url, json=payload, headers=headers, timeout=self.timeout
            )
        response.raise_for_status()
        try:
            return response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"Resposta não JSON do Transmission ({response.status_code}): "
                f"{response.text[:300]}"
            ) from exc

    def call(self, method: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        arguments = arguments or {}

        modes = [self.mode] if self.mode else ["legacy", "jsonrpc"]
        last_error: Exception | None = None

        for mode in modes:
            try:
                if mode == "legacy":
                    payload = {"method": method, "arguments": arguments}
                    body = self._post(payload)
                    if body.get("result") == "success":
                        self.mode = "legacy"
                        return body.get("arguments", {})
                    if "error" not in body and isinstance(body.get("arguments"), dict):
                        self.mode = "legacy"
                        return body["arguments"]
                    raise RuntimeError(f"RPC legado recusado: {body}")

                self.request_id += 1
                params = {self._to_snake(k): v for k, v in arguments.items()}
                fields = params.get("fields")
                if isinstance(fields, list):
                    params["fields"] = [self._to_snake(x) for x in fields]
                payload = {
                    "jsonrpc": "2.0",
                    "method": self._to_snake(method),
                    "params": params,
                    "id": self.request_id,
                }
                body = self._post(payload)
                if body.get("error"):
                    raise RuntimeError(f"JSON-RPC recusado: {body['error']}")
                if "result" in body:
                    self.mode = "jsonrpc"
                    result = body["result"]
                    return result if isinstance(result, dict) else {"result": result}
                raise RuntimeError(f"Resposta JSON-RPC inesperada: {body}")
            except Exception as exc:
                last_error = exc
                if self.mode:
                    break

        raise RuntimeError(f"Falha no RPC {self.url}: {last_error}")

    def get_torrents(self) -> list[dict[str, Any]]:
        fields = [
            "id", "hashString", "name", "downloadDir", "files",
            "percentDone", "isFinished", "torrentFile", "trackers"
        ]
        result = self.call("torrent-get", {"fields": fields})
        return result.get("torrents", [])

    def add_metainfo(self, torrent_bytes: bytes, download_dir: str) -> dict[str, Any]:
        return self.call(
            "torrent-add",
            {
                "metainfo": base64.b64encode(torrent_bytes).decode("ascii"),
                "download-dir": download_dir,
                "paused": True,
            },
        )

    def verify(self, torrent_id: int) -> None:
        self.call("torrent-verify", {"ids": [torrent_id]})

    def start(self, torrent_id: int) -> None:
        self.call("torrent-start", {"ids": [torrent_id]})

    def remove(self, torrent_id: int, delete_local_data: bool = True) -> None:
        self.call("torrent-remove", {"ids": [torrent_id], "delete-local-data": delete_local_data})


def value(obj: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in obj:
            return obj[name]
    return default


def torrent_matches_tracker(torrent: dict[str, Any], tracker_filters: list[str]) -> bool:
    """Retorna True se algum tracker do torrent bate com qualquer filtro da lista.

    Lista vazia significa "aceitar todos os trackers".
    Cada filtro é uma substring case-insensitive do URL de announce
    (ex: "amigos-share.club", "nyaa.si").
    """
    if not tracker_filters:
        return True
    for tracker in value(torrent, "trackers", default=[]):
        announce = value(tracker, "announce", default="").lower()
        for f in tracker_filters:
            if f.lower() in announce:
                return True
    return False


def db_init(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS synced (
            hash TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            status TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            details TEXT
        )"""
    )
    conn.commit()
    return conn


def db_status(conn: sqlite3.Connection, torrent_hash: str) -> str | None:
    row = conn.execute("SELECT status FROM synced WHERE hash = ?", (torrent_hash,)).fetchone()
    return row[0] if row else None


def db_set(conn: sqlite3.Connection, torrent_hash: str, name: str, status: str, details: str = "") -> None:
    conn.execute(
        """INSERT INTO synced(hash, name, status, updated_at, details)
           VALUES(?, ?, ?, CURRENT_TIMESTAMP, ?)
           ON CONFLICT(hash) DO UPDATE SET
             name=excluded.name, status=excluded.status,
             updated_at=CURRENT_TIMESTAMP, details=excluded.details""",
        (torrent_hash, name, status, details),
    )
    conn.commit()


def connect_sftp(cfg: dict[str, Any]) -> tuple[paramiko.SSHClient, paramiko.SFTPClient, str]:
    ssh_cfg = cfg["seedbox"]
    client = paramiko.SSHClient()
    # Usa a chave conhecida do OpenSSH em %USERPROFILE%\\.ssh\\known_hosts.
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    client.connect(
        hostname=ssh_cfg["host"],
        port=int(ssh_cfg.get("ssh_port", 22)),
        username=ssh_cfg["username"],
        password=ssh_cfg["ssh_password"],
        timeout=25,
        banner_timeout=25,
        auth_timeout=25,
    )
    transport = client.get_transport()
    transport.set_keepalive(15)          # keepalive a cada 15s — detecta conexão morta em idle
    transport.sock.settimeout(120)       # qualquer operação SFTP bloqueada levanta exceção após 2min
    sftp = client.open_sftp()
    home = sftp.normalize(".")
    configured = ssh_cfg.get("remote_download_dir", "~/downloads/transmission")
    if configured.startswith("~/"):
        remote_dir = posixpath.join(home, configured[2:])
    elif configured == "~":
        remote_dir = home
    else:
        remote_dir = configured
    mkdir_remote(sftp, remote_dir)
    return client, sftp, remote_dir


def mkdir_remote(sftp: paramiko.SFTPClient, path: str) -> None:
    current = "/" if path.startswith("/") else ""
    for part in PurePosixPath(path).parts:
        if part in ("/", ".", ""):
            continue
        current = posixpath.join(current, part) if current else part
        try:
            sftp.stat(current)
        except OSError:
            sftp.mkdir(current)


_CHUNK_SIZE = 256 * 1024  # 256 KB


def upload_file(sftp: paramiko.SFTPClient, local_path: Path, remote_path: str) -> None:
    remote_parent = posixpath.dirname(remote_path)
    mkdir_remote(sftp, remote_parent)

    total_size = local_path.stat().st_size

    try:
        remote_stat = sftp.stat(remote_path)
        if remote_stat.st_size == total_size:
            logging.info("Já existe no destino (mesmo tamanho): %s", remote_path)
            return
    except OSError:
        pass

    temp_path = remote_path + ".seedbox-sync.part"

    # Verifica se há upload parcial para retomar.
    resume_offset = 0
    try:
        part_stat = sftp.stat(temp_path)
        if 0 < part_stat.st_size < total_size:
            resume_offset = part_stat.st_size
            logging.info("Retomando de %s / %s ...", _fmt_size(resume_offset), _fmt_size(total_size))
    except OSError:
        pass

    last_pct: list[int] = [-1]
    last_time: list[float] = [time.monotonic()]
    last_transferred: list[int] = [resume_offset]

    # Mantém o .part em caso de erro para permitir retomada futura.
    mode = "ab" if resume_offset > 0 else "wb"
    with local_path.open("rb") as local_f:
        if resume_offset:
            local_f.seek(resume_offset)
        with sftp.open(temp_path, mode) as remote_f:
            remote_f.set_pipelined(True)
            transferred = resume_offset
            while True:
                chunk = local_f.read(_CHUNK_SIZE)
                if not chunk:
                    break
                remote_f.write(chunk)
                transferred += len(chunk)
                try:
                    pct = int(transferred * 100 / total_size) if total_size else 0
                    if pct != last_pct[0]:
                        now = time.monotonic()
                        elapsed = now - last_time[0]
                        delta = transferred - last_transferred[0]
                        speed = delta / elapsed if elapsed > 0 else 0
                        last_pct[0] = pct
                        last_time[0] = now
                        last_transferred[0] = transferred
                        logging.info("  Upload %3d%%  (%s / %s)  @ %s/s",
                                     pct,
                                     _fmt_size(transferred),
                                     _fmt_size(total_size),
                                     _fmt_size(int(speed)))
                except Exception as exc:
                    logging.warning("Erro no callback de progresso: %s", exc)

    try:
        sftp.remove(remote_path)
    except OSError:
        pass
    sftp.rename(temp_path, remote_path)


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def process_torrent(
    torrent: dict[str, Any],
    local_rpc: TransmissionRPC,
    remote_rpc: TransmissionRPC,
    sftp: paramiko.SFTPClient,
    remote_download_dir: str,
    conn: sqlite3.Connection,
    remote_download_trackers: list[str],
) -> None:
    torrent_hash = value(torrent, "hashString", "hash_string")
    name = value(torrent, "name", default="(sem nome)")
    if not torrent_hash:
        return

    percent = value(torrent, "percentDone", "percent_done", default=0)
    finished = value(torrent, "isFinished", "is_finished", default=False)
    if float(percent or 0) < 0.999999 and not finished:
        return

    if db_status(conn, torrent_hash) == "seeded":
        return

    torrent_file = value(torrent, "torrentFile", "torrent_file")
    if not torrent_file:
        raise RuntimeError(
            f"{name}: Transmission não informou torrent_file. "
            "Não vou usar magnet para preservar metadados de trackers privados."
        )
    torrent_meta_path = Path(torrent_file)
    if not torrent_meta_path.is_file():
        raise FileNotFoundError(
            f"{name}: arquivo .torrent não encontrado: {torrent_meta_path}"
        )

    # Modo download direto: a seedbox baixa os arquivos diretamente do tracker,
    # sem upload SFTP. Adequado para torrents freeleech onde não há custo de ratio.
    is_remote_download = torrent_matches_tracker(torrent, remote_download_trackers)

    local_files: list[tuple[Path, str, int]] = []
    if not is_remote_download:
        local_dir = Path(value(torrent, "downloadDir", "download_dir", default=""))
        files = value(torrent, "files", default=[])
        if not files:
            raise RuntimeError(f"{name}: RPC não retornou a lista de arquivos.")
        for item in files:
            relative_name = value(item, "name")
            length = int(value(item, "length", default=0))
            if not relative_name:
                continue
            # Impede caminhos absolutos ou traversal vindos de nomes de arquivo.
            normalized = PurePosixPath(relative_name.replace("\\", "/"))
            if normalized.is_absolute() or any(part in ("..", "") for part in normalized.parts):
                raise RuntimeError(f"{name}: caminho de arquivo inválido no torrent: {relative_name}")
            # O nome retornado pelo Transmission é relativo à pasta de download.
            local_path = local_dir.joinpath(*normalized.parts)
            if not local_path.is_file():
                raise FileNotFoundError(
                    f"{name}: arquivo local não existe: {local_path}. "
                    "O Radarr/Sonarr pode tê-lo movido antes da sincronização."
                )
            if local_path.stat().st_size != length:
                raise RuntimeError(
                    f"{name}: tamanho divergente em {local_path} "
                    f"(local={local_path.stat().st_size}, torrent={length})."
                )
            local_files.append((local_path, relative_name.replace("\\", "/"), length))

    # Reutiliza o torrent remoto se o hash já estiver cadastrado.
    remote_torrents = remote_rpc.get_torrents()
    remote_match = next(
        (
            t for t in remote_torrents
            if str(value(t, "hashString", "hash_string", default="")).lower()
            == str(torrent_hash).lower()
        ),
        None,
    )

    if remote_match is None:
        meta = torrent_meta_path.read_bytes()
        add_result = remote_rpc.add_metainfo(meta, remote_download_dir)
        added = value(add_result, "torrent-added", "torrent_added")
        duplicate = value(add_result, "torrent-duplicate", "torrent_duplicate")
        remote_match = added or duplicate
        if not remote_match:
            raise RuntimeError(f"{name}: resposta inesperada ao adicionar torrent: {add_result}")
        logging.info("Torrent cadastrado na seedbox: %s", name)

    remote_id = value(remote_match, "id")

    if is_remote_download:
        # Inicia o torrent na seedbox — ela baixa diretamente dos peers do tracker.
        remote_rpc.start(int(remote_id))
        db_set(conn, torrent_hash, name, "seeded", f"remote_id={remote_id},mode=remote_download")
        logging.info("Download direto iniciado na seedbox: %s", name)
    else:
        # Sobe os arquivos via SFTP e solicita verificação antes de semear.
        remote_dir = value(remote_match, "downloadDir", "download_dir", default=remote_download_dir)
        db_set(conn, torrent_hash, name, "uploading")
        total = len(local_files)
        for index, (local_path, relative_name, _length) in enumerate(local_files, start=1):
            safe_remote_parts = PurePosixPath(relative_name).parts
            if PurePosixPath(relative_name).is_absolute() or any(part in ("..", "") for part in safe_remote_parts):
                raise RuntimeError(f"{name}: caminho remoto inválido: {relative_name}")
            remote_path = posixpath.join(remote_dir, *safe_remote_parts)
            logging.info("[%s/%s] Enviando %s", index, total, relative_name)
            upload_file(sftp, local_path, remote_path)
        remote_rpc.verify(int(remote_id))
        time.sleep(2)
        remote_rpc.start(int(remote_id))
        db_set(conn, torrent_hash, name, "seeded", f"remote_id={remote_id}")
        logging.info("Sincronização enviada; verificação/seeding iniciado: %s", name)

    # Remove o torrent local após envio bem-sucedido para liberar espaço em disco.
    local_id = value(torrent, "id")
    if local_id is not None:
        try:
            local_rpc.remove(int(local_id), delete_local_data=True)
            logging.info("Torrent removido do Transmission local: %s", name)
        except Exception as exc:
            logging.warning("Não foi possível remover torrent local %s: %s", name, exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="Sincroniza torrents concluídos com a seedbox Ultra.cc.")
    parser.add_argument("--once", action="store_true", help="Executa uma única verificação e encerra.")
    args = parser.parse_args()

    setup_logging()
    cfg = load_config()

    local_cfg = cfg["local_transmission"]
    seed_cfg = cfg["seedbox"]
    monitor_cfg = cfg.get("monitor", {})
    interval = int(monitor_cfg.get("interval_seconds", 60))
    db_path = ROOT / monitor_cfg.get("database", "state.db")

    tracker_filters: list[str] = monitor_cfg.get("tracker_filters", [])
    remote_dl_trackers: list[str] = monitor_cfg.get("remote_download_trackers", [])

    local_rpc = TransmissionRPC(
        local_cfg["url"],
        local_cfg.get("username", ""),
        local_cfg.get("password", ""),
    )
    remote_rpc = TransmissionRPC(
        seed_cfg["rpc_url"],
        seed_cfg["username"],
        seed_cfg["rpc_password"],
    )

    conn = db_init(db_path)
    if tracker_filters:
        logging.info("Seedbox Sync iniciado. Intervalo: %ss. Filtros de tracker: %s", interval, tracker_filters)
    else:
        logging.info("Seedbox Sync iniciado. Intervalo: %ss. Todos os trackers serão sincronizados.", interval)
    if remote_dl_trackers:
        logging.info("Modo download direto ativado para: %s", remote_dl_trackers)

    while True:
        ssh_client = None
        sftp = None
        try:
            local_torrents = local_rpc.get_torrents()
            ssh_client, sftp, remote_dir = connect_sftp(cfg)
            logging.info("Transmission local: %s torrents; destino remoto: %s", len(local_torrents), remote_dir)

            # Processa primeiro torrents de download direto (sem SFTP), depois os de upload.
            def _priority(t: dict[str, Any]) -> int:
                return 0 if torrent_matches_tracker(t, remote_dl_trackers) else 1

            for torrent in sorted(local_torrents, key=_priority):
                if not torrent_matches_tracker(torrent, tracker_filters):
                    continue
                try:
                    process_torrent(
                        torrent, local_rpc, remote_rpc, sftp, remote_dir, conn,
                        remote_dl_trackers,
                    )
                except Exception as exc:
                    name = value(torrent, "name", default="(sem nome)")
                    logging.exception("Falha ao sincronizar %s: %s", name, exc)
        except Exception:
            logging.exception("Falha no ciclo de sincronização.")
        finally:
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
            if ssh_client:
                try:
                    ssh_client.close()
                except Exception:
                    pass

        if args.once:
            break
        time.sleep(interval)

    conn.close()
    logging.info("Seedbox Sync encerrado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
