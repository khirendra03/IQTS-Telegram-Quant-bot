"""Launch the optional read-only IQTS local web dashboard on http://127.0.0.1:8765."""

from __future__ import annotations

from pathlib import Path

from iqts.core.config import load_config
from iqts.database.migrations import run_migrations
from iqts.web.dashboard import create_dashboard_server


def main() -> None:
    cfg = load_config(config_dir=Path("config"), env_file=Path(".env"), require_token=False)
    run_migrations(cfg.db_path)
    server = create_dashboard_server(cfg, host="127.0.0.1", port=8765)
    print("IQTS Read-Only Dashboard running at http://127.0.0.1:8765 (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
