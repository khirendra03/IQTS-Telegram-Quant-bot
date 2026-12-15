"""Optional Read-Only Local Web Dashboard (pure Python http.server, 127.0.0.1 only)."""

from __future__ import annotations

import html
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from iqts.core.config import IQTSConfig
from iqts.database.connection import get_connection
from iqts.portfolio.ledger import get_portfolio_summary, get_recent_journal
from iqts.telegram.formatters import format_status_dashboard


def build_dashboard_snapshot(cfg: IQTSConfig) -> dict[str, Any]:
    """Assemble a strictly read-only JSON snapshot of IQTS state."""
    p = get_portfolio_summary(cfg.db_path, cfg.risk_policy)
    journal = get_recent_journal(cfg.db_path, limit=15)
    signals: list[dict[str, Any]] = []
    if cfg.db_path.exists():
        conn = get_connection(cfg.db_path)
        try:
            rows = conn.execute(
                "SELECT signal_id, symbol, exchange, strategy_id, entry_price, stop_loss, target_price, score, status, created_at_utc "
                "FROM signals ORDER BY created_at_utc DESC LIMIT 20;"
            ).fetchall()
            signals = [dict(r) for r in rows]
        finally:
            conn.close()
    return {
        "app_name": cfg.app_name,
        "version": cfg.version,
        "live_execution_enabled": False,
        "read_only": True,
        "status_text": format_status_dashboard(cfg),
        "portfolio": {
            "total_equity": p.total_equity,
            "cash_balance": p.cash_balance,
            "reserved_capital": p.reserved_capital,
            "deployed_capital": p.deployed_capital,
            "unrealized_pnl": p.unrealized_pnl,
            "realized_pnl": p.realized_pnl,
            "total_charges": p.total_charges,
            "open_stop_risk": p.open_stop_risk,
            "positions": [
                {
                    "symbol": pos.symbol,
                    "quantity": pos.quantity,
                    "entry_price": pos.entry_price,
                    "last_price": pos.last_price,
                    "stop_loss": pos.stop_loss,
                    "target_price": pos.target_price,
                    "unrealized_pnl": pos.unrealized_pnl,
                }
                for pos in p.positions
            ],
        },
        "signals": signals,
        "journal": journal,
    }


def render_dashboard_html(snapshot: dict[str, Any]) -> str:
    """Render a self-contained dark-mode read-only HTML dashboard."""
    port = snapshot["portfolio"]
    pos_rows = "".join(
        f"<tr><td>{html.escape(str(x['symbol']))}</td><td>{x['quantity']}</td>"
        f"<td>INR {x['entry_price']:.2f}</td><td>INR {x['last_price']:.2f}</td>"
        f"<td>INR {x['stop_loss']:.2f}</td><td>INR {x['target_price']:.2f}</td>"
        f"<td>INR {x['unrealized_pnl']:+.2f}</td></tr>"
        for x in port["positions"]
    ) or '<tr><td colspan="7">No open paper positions.</td></tr>'

    sig_rows = "".join(
        f"<tr><td>{html.escape(str(s['signal_id']))}</td><td>{html.escape(str(s['symbol']))}</td>"
        f"<td>{s['score']}/100</td><td>{html.escape(str(s['status']))}</td>"
        f"<td>INR {s['entry_price']:.2f}</td><td>INR {s['stop_loss']:.2f}</td><td>INR {s['target_price']:.2f}</td></tr>"
        for s in snapshot["signals"]
    ) or '<tr><td colspan="7">No signals recorded yet.</td></tr>'

    j_rows = "".join(
        f"<tr><td>{html.escape(str(t['symbol']))}</td><td>{t['quantity']}</td>"
        f"<td>INR {t['entry_price_paise']/100:.2f}</td><td>INR {t['exit_price_paise']/100:.2f}</td>"
        f"<td>INR {t['net_pnl_paise']/100:+.2f}</td><td>{t['r_multiple']:+.2f}R</td></tr>"
        for t in snapshot["journal"]
    ) or '<tr><td colspan="6">No closed paper trades yet.</td></tr>'

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>IQTS v{html.escape(str(snapshot['version']))} Read-Only Dashboard</title>
<style>
body{{font-family:system-ui,-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:16px}}
.wrap{{max-width:980px;margin:0 auto}}
.card{{background:#1e293b;border:1px solid #334155;border-radius:10px;padding:14px;margin-bottom:14px}}
h1,h2{{margin:0 0 10px 0;font-weight:600}}
.badge{{display:inline-block;background:#065f46;color:#a7f3d0;padding:2px 8px;border-radius:999px;font-size:12px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px}}
.kpi{{background:#0f172a;padding:10px;border-radius:8px;border:1px solid #334155}}
.kpi small{{color:#94a3b8;display:block}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:6px 8px;border-bottom:1px solid #334155}}
th{{color:#94a3b8}}
pre{{background:#0f172a;padding:10px;border-radius:8px;overflow:auto;font-size:12px}}
</style></head><body><div class="wrap">
<div class="card"><h1>{html.escape(str(snapshot['app_name']))} v{html.escape(str(snapshot['version']))}</h1>
<span class="badge">READ-ONLY LOCALHOST | LIVE EXECUTION DISABLED</span>
<pre>{html.escape(str(snapshot['status_text']))}</pre></div>
<div class="card"><h2>Paper Portfolio (CASH_SWING)</h2><div class="grid">
<div class="kpi"><small>Total Equity</small><strong>INR {port['total_equity']:.2f}</strong></div>
<div class="kpi"><small>Cash Balance</small><strong>INR {port['cash_balance']:.2f}</strong></div>
<div class="kpi"><small>Deployed</small><strong>INR {port['deployed_capital']:.2f}</strong></div>
<div class="kpi"><small>Unrealized P&amp;L</small><strong>INR {port['unrealized_pnl']:+.2f}</strong></div>
<div class="kpi"><small>Realized P&amp;L</small><strong>INR {port['realized_pnl']:+.2f}</strong></div>
<div class="kpi"><small>Open Stop Risk</small><strong>INR {port['open_stop_risk']:.2f}</strong></div>
</div></div>
<div class="card"><h2>Open Positions</h2><table><thead><tr><th>Symbol</th><th>Qty</th><th>Entry</th><th>LTP</th><th>SL</th><th>Target</th><th>Unrl P&amp;L</th></tr></thead><tbody>{pos_rows}</tbody></table></div>
<div class="card"><h2>Recent Signals</h2><table><thead><tr><th>ID</th><th>Symbol</th><th>Score</th><th>Status</th><th>Entry</th><th>SL</th><th>Target</th></tr></thead><tbody>{sig_rows}</tbody></table></div>
<div class="card"><h2>Closed Trade Journal</h2><table><thead><tr><th>Symbol</th><th>Qty</th><th>Entry</th><th>Exit</th><th>Net P&amp;L</th><th>R</th></tr></thead><tbody>{j_rows}</tbody></table></div>
</div></body></html>"""


def create_dashboard_server(cfg: IQTSConfig, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Create a strictly localhost-bound read-only HTTP server."""
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("Read-only dashboard must bind strictly to 127.0.0.1/localhost.")

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            snap = build_dashboard_snapshot(cfg)
            if self.path.startswith("/api/summary"):
                body = json.dumps(snap, indent=2).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            body = render_dashboard_html(snap).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ThreadingHTTPServer((host, port), _Handler)
