"""Despachador multicanal: Discord Webhook, Telegram Bot, ntfy.sh, Webhook genérico y Email SMTP."""

from __future__ import annotations

import asyncio
import json
import logging
import smtplib
from email.message import EmailMessage
from typing import Any

import httpx

from pricehunter.db.database import Database, utcnow_iso

logger = logging.getLogger(__name__)

SEVERITY_RANK = {"info": 0, "deal": 1, "hot": 2}
ALL_ALERT_TYPES = (
    "local_all_time_low",
    "local_beats_import",
    "local_arbitrage",
    "all_time_low",
    "msrp_drop",
    "jp_arbitrage",
    "deal_vs_ar",
)
ALERT_COLORS = {
    "local_all_time_low": 0x0EA5E9,  # Celeste brillante mínimo AR
    "local_beats_import": 0x38BDF8,  # Celeste AR
    "local_arbitrage": 0x10B981,     # Verde esmeralda oferta local AR
    "msrp_drop": 0xF97316,           # Naranja liquidación
    "jp_arbitrage": 0xA855F7,        # Violeta arbitraje
    "deal_vs_ar": 0x22C55E,          # Verde oportunidad
    "all_time_low": 0xEF4444,        # Rojo mínimo histórico JP
}


ALERT_LABELS = {
    "local_all_time_low": ("🇦🇷 MÍNIMO HISTÓRICO EN ARGENTINA", "Mínimo histórico AR"),
    "local_beats_import": ("🇦🇷 CONVIENE COMPRAR LOCAL", "Conviene Local AR"),
    "local_arbitrage": ("🏷️ OFERTA DESTACADA EN ARGENTINA", "Oferta Local AR"),
    "msrp_drop": ("🔥 LIQUIDACIÓN VS MSRP BANDAI", "Liquidación MSRP (JP)"),
    "jp_arbitrage": ("⚡ ARBITRAJE EN JAPÓN", "Arbitraje JP"),
    "deal_vs_ar": ("💎 OPORTUNIDAD DE IMPORTACIÓN", "Oportunidad JP vs AR"),
    "all_time_low": ("✈️ MÍNIMO HISTÓRICO EN JAPÓN", "Mínimo histórico JP"),
    "test": ("✅ PRUEBA DE NOTIFICACIÓN", "Prueba de conexión"),
}


def _fmt_ars(val: float) -> str:
    return f"${val:,.0f}".replace(",", ".") + " ARS"


def _fmt_origin(val: float, currency: str) -> str:
    cur = (currency or "ARS").upper()
    if cur == "JPY":
        return f"¥{val:,.0f}".replace(",", ".")
    if cur == "USD":
        return f"US${val:,.2f}"
    return _fmt_ars(val)


def _format_store_seller(store_name: str, seller_name: str, seller_type: str = "") -> str:
    store = (store_name or "Tienda").strip()
    seller = (seller_name or "").strip()
    badge = " · Oficial" if seller_type == "official_shop" else ""
    if not seller or seller.lower() == store.lower() or seller.lower() in store.lower():
        return f"{store}{badge}"
    return f"{store} ({seller}){badge}"


def build_discord_payload(alert: dict[str, Any], username: str | None = None) -> dict[str, Any]:
    atype = str(alert.get("alert_type") or "deal_vs_ar")
    color = ALERT_COLORS.get(atype, 0x38BDF8)
    header_badge, footer_label = ALERT_LABELS.get(atype, ("🎯 ALERTA PRICEHUNTER", atype))

    store_display = _format_store_seller(
        str(alert.get("store_name") or ""),
        str(alert.get("seller_name") or ""),
        str(alert.get("seller_type") or ""),
    )
    base_ars = float(alert.get("price_ars_base") or 0)
    landed_ars = float(alert.get("price_ars_landed") or base_ars)
    ref_ars = float(alert.get("reference_ars") or 0)
    savings_pct = float(alert.get("savings_pct") or 0)
    cur = str(alert.get("currency") or "ARS").upper()
    orig = float(alert.get("price_original") or 0)
    is_local_ar = cur == "ARS" and abs(landed_ars - base_ars) < 1.0

    fields: list[dict[str, Any]] = [
        {"name": "Tienda", "value": store_display, "inline": True},
    ]
    if is_local_ar:
        fields.append({"name": "Precio Local AR", "value": f"**{_fmt_ars(base_ars)}**", "inline": True})
        if ref_ars > 0:
            if atype in ("local_all_time_low", "all_time_low"):
                ref_lbl = "Mínimo anterior AR"
            elif atype == "local_arbitrage":
                ref_lbl = "Mediana otras tiendas AR"
            else:
                ref_lbl = "Mejor Importado"
            fields.append({"name": ref_lbl, "value": _fmt_ars(ref_ars), "inline": True})
    else:
        orig_txt = f"{_fmt_origin(orig, cur)} · Base {_fmt_ars(base_ars)}" if orig > 0 else _fmt_ars(base_ars)
        fields.append({"name": "Precio Origen", "value": orig_txt, "inline": True})
        fields.append({"name": "Puesto en AR (Landed)", "value": f"**{_fmt_ars(landed_ars)}**", "inline": True})
        if ref_ars > 0:
            ref_lbl = "Mínimo anterior JP" if atype == "all_time_low" else "Referencia AR / MSRP"
            fields.append({"name": ref_lbl, "value": _fmt_ars(ref_ars), "inline": True})

    if savings_pct > 0:
        sav_lbl = "Baja vs récord" if atype in ("local_all_time_low", "all_time_low") else "Ahorro estimado"
        fields.append({"name": sav_lbl, "value": f"**-{savings_pct:.1f}%**", "inline": True})

    links = []
    if alert.get("url"):
        links.append(f"[🛒 Ver publicación]({alert['url']})")
    if alert.get("proxy_url") and alert["proxy_url"] != alert.get("url"):
        links.append(f"[📦 Abrir en Proxy]({alert['proxy_url']})")
    if links:
        fields.append({"name": "Accesos", "value": "  ·  ".join(links), "inline": False})

    embed: dict[str, Any] = {
        "author": {"name": header_badge},
        "title": alert.get("title", "Alerta PriceHunter"),
        "description": alert.get("summary", ""),
        "color": color,
        "fields": fields,
        "footer": {"text": f"PriceHunter · {footer_label}"},
        "timestamp": alert.get("created_at") or utcnow_iso(),
    }
    if alert.get("url"):
        embed["url"] = alert["url"]
    img = str(alert.get("image_url") or "").strip()
    if img.startswith("http"):
        embed["image"] = {"url": img}

    payload: dict[str, Any] = {"embeds": [embed]}
    if username:
        payload["username"] = username
    return payload


def build_telegram_text(alert: dict[str, Any]) -> str:
    lines = [
        f"<b>{alert.get('title', 'Alerta PriceHunter')}</b>",
        "",
        alert.get("summary", ""),
        f"• <b>Base:</b> {_fmt_ars(float(alert.get('price_ars_base') or 0))}",
        f"• <b>Landed AR:</b> {_fmt_ars(float(alert.get('price_ars_landed') or 0))}",
    ]
    if alert.get("url"):
        lines.append(f"🔗 <a href=\"{alert['url']}\">Ver publicación</a>")
    if alert.get("proxy_url") and alert["proxy_url"] != alert.get("url"):
        lines.append(f"📦 <a href=\"{alert['proxy_url']}\">Abrir en Proxy</a>")
    return "\n".join(lines)


class NotificationDispatcher:
    """Envía alertas a todos los canales habilitados y registra trazabilidad en SQLite."""

    def __init__(self, db: Database) -> None:
        self.db = db

    async def send_to_channel(
        self,
        channel: dict[str, Any],
        alert: dict[str, Any],
        client: httpx.AsyncClient | None = None,
    ) -> tuple[bool, str]:
        cfg = json.loads(channel["config_json"]) if isinstance(channel["config_json"], str) else dict(channel["config_json"])
        ctype = channel["channel_type"]
        owns = client is None
        http = client or httpx.AsyncClient(timeout=15.0)
        try:
            if ctype == "discord":
                webhook_url = str(cfg.get("webhook_url") or "").strip()
                if not webhook_url:
                    return False, "Falta webhook_url de Discord"
                custom_user = str(cfg.get("username") or channel.get("name") or "").strip() or None
                resp = await http.post(webhook_url, json=build_discord_payload(alert, username=custom_user))
                resp.raise_for_status()
                return True, "ok"

            if ctype == "telegram":
                token = str(cfg.get("bot_token") or "").strip()
                chat_id = str(cfg.get("chat_id") or "").strip()
                if not token or not chat_id:
                    return False, "Falta bot_token o chat_id de Telegram"
                api_url = f"https://api.telegram.org/bot{token}/sendMessage"
                resp = await http.post(
                    api_url,
                    json={
                        "chat_id": chat_id,
                        "text": build_telegram_text(alert),
                        "parse_mode": "HTML",
                        "disable_web_page_preview": False,
                    },
                )
                resp.raise_for_status()
                return True, "ok"

            if ctype == "ntfy":
                server = str(cfg.get("server_url") or "https://ntfy.sh").rstrip("/")
                topic = str(cfg.get("topic") or "").strip()
                if not topic:
                    return False, "Falta topic de ntfy"
                headers = {
                    "Title": alert.get("title", "PriceHunter").encode("ascii", "ignore").decode("ascii") or "PriceHunter",
                    "Priority": "high" if alert.get("severity") == "hot" else "default",
                    "Tags": "robot,money_with_wings",
                }
                if alert.get("url"):
                    headers["Click"] = alert["url"]
                if cfg.get("token"):
                    headers["Authorization"] = f"Bearer {cfg['token']}"
                resp = await http.post(f"{server}/{topic}", content=alert.get("summary", "").encode("utf-8"), headers=headers)
                resp.raise_for_status()
                return True, "ok"

            if ctype == "webhook":
                url = str(cfg.get("url") or "").strip()
                if not url:
                    return False, "Falta URL del webhook"
                headers = {"Content-Type": "application/json"}
                if cfg.get("secret_header") and cfg.get("secret_value"):
                    headers[str(cfg["secret_header"])] = str(cfg["secret_value"])
                resp = await http.post(url, json=alert, headers=headers)
                resp.raise_for_status()
                return True, "ok"

            if ctype == "email":
                await asyncio.to_thread(self._send_email_sync, cfg, alert)
                return True, "ok"

            return False, f"Canal no soportado: {ctype}"
        except Exception as exc:
            logger.warning("Error enviando notificación por %s (%s): %s", ctype, channel.get("name"), exc)
            return False, str(exc)
        finally:
            if owns:
                await http.aclose()

    @staticmethod
    def _send_email_sync(cfg: dict[str, Any], alert: dict[str, Any]) -> None:
        host = str(cfg.get("smtp_host") or "").strip()
        port = int(cfg.get("smtp_port") or 587)
        user = str(cfg.get("smtp_user") or "").strip()
        password = str(cfg.get("smtp_password") or "").strip()
        to_addr = str(cfg.get("to_email") or "").strip()
        from_addr = str(cfg.get("from_email") or user or "pricehunter@localhost").strip()
        if not host or not to_addr:
            raise ValueError("Falta smtp_host o to_email")

        msg = EmailMessage()
        msg["Subject"] = alert.get("title", "Alerta PriceHunter")
        msg["From"] = from_addr
        msg["To"] = to_addr
        body = f"{alert.get('summary', '')}\n\nLink: {alert.get('url', '')}\nProxy: {alert.get('proxy_url', '')}\n"
        msg.set_content(body)

        with smtplib.SMTP(host, port, timeout=15) as server:
            if cfg.get("use_tls", True):
                server.starttls()
            if user and password:
                server.login(user, password)
            server.send_message(msg)

    @staticmethod
    def channel_accepts_alert(channel: dict[str, Any], alert: dict[str, Any]) -> bool:
        """Evalúa si un canal debe recibir esta alerta según severidad mínima y tipos de aviso elegidos."""
        alert_rank = SEVERITY_RANK.get(str(alert.get("severity") or "deal"), 1)
        min_rank = SEVERITY_RANK.get(str(channel.get("min_severity") or "deal"), 1)
        if alert_rank < min_rank:
            return False

        raw_cfg = channel.get("config_json")
        cfg = json.loads(raw_cfg) if isinstance(raw_cfg, str) else dict(raw_cfg or {})
        allowed_types = cfg.get("alert_types")
        if isinstance(allowed_types, list):
            atype = str(alert.get("alert_type") or "")
            if atype != "test" and atype not in allowed_types:
                return False
        return True

    async def dispatch_alerts(self, alerts: list[dict[str, Any]]) -> None:
        if not alerts:
            return
        with self.db.connect() as conn:
            channels = [dict(r) for r in conn.execute("SELECT * FROM notification_channels WHERE enabled = 1").fetchall()]
        if not channels:
            return

        async with httpx.AsyncClient(timeout=15.0) as client:
            for alert in alerts:
                dispatched: list[str] = []
                for ch in channels:
                    if not self.channel_accepts_alert(ch, alert):
                        continue
                    ok, err = await self.send_to_channel(ch, alert, client=client)
                    now = utcnow_iso()
                    with self.db.connect() as conn:
                        if ok:
                            dispatched.append(ch["name"])
                            conn.execute(
                                "UPDATE notification_channels SET last_sent_at = ?, last_error = '' WHERE id = ?",
                                (now, ch["id"]),
                            )
                        else:
                            conn.execute(
                                "UPDATE notification_channels SET last_error = ? WHERE id = ?",
                                (err[:240], ch["id"]),
                            )
                if alert.get("id") and dispatched:
                    with self.db.connect() as conn:
                        conn.execute(
                            "UPDATE alerts SET dispatched_channels = ? WHERE id = ?",
                            (json.dumps(dispatched, ensure_ascii=False), alert["id"]),
                        )

    async def send_test(self, channel_id: int) -> tuple[bool, str]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM notification_channels WHERE id = ?", (channel_id,)).fetchone()
            sample_row = conn.execute(
                """
                SELECT l.*, k.name AS kit_name, s.name AS store_name
                FROM listings l
                JOIN kits k ON k.id = l.kit_id
                JOIN stores s ON s.id = l.store_id
                WHERE l.is_valid_match = 1 AND l.image_url LIKE 'http%'
                ORDER BY l.id DESC LIMIT 1
                """
            ).fetchone()
        if not row:
            return False, "Canal no encontrado"

        if sample_row:
            sr = dict(sample_row)
            sample_alert = {
                "title": sr["kit_name"],
                "summary": f"Publicado como *{sr['title']}*. Tu canal de Discord está conectado y listo para avisarte cuando aparezca una oportunidad real.",
                "alert_type": "test",
                "severity": "hot",
                "store_name": sr["store_name"],
                "seller_name": sr["seller_name"] or sr["store_name"],
                "seller_type": sr.get("seller_type") or "",
                "price_original": float(sr["price_original"]),
                "currency": sr["currency"],
                "price_ars_base": float(sr["price_ars_base"]),
                "price_ars_landed": float(sr["price_ars_landed"]),
                "reference_ars": 0.0,
                "savings_pct": 0.0,
                "url": sr["url"],
                "proxy_url": sr.get("proxy_url") or "",
                "image_url": sr["image_url"],
                "created_at": utcnow_iso(),
            }
        else:
            sample_alert = {
                "title": "Conexión verificada con PriceHunter",
                "summary": "Tu canal de alertas está activo y listo para avisarte cuando caiga un buen precio.",
                "alert_type": "test",
                "severity": "hot",
                "store_name": "PriceHunter",
                "seller_name": "",
                "price_original": 50000.0,
                "currency": "ARS",
                "price_ars_base": 50000.0,
                "price_ars_landed": 50000.0,
                "reference_ars": 0.0,
                "savings_pct": 0.0,
                "url": "http://localhost:8765/",
                "proxy_url": "",
                "image_url": "",
                "created_at": utcnow_iso(),
            }
        ok, err = await self.send_to_channel(dict(row), sample_alert)
        with self.db.connect() as conn:
            if ok:
                conn.execute("UPDATE notification_channels SET last_sent_at = ?, last_error = '' WHERE id = ?", (utcnow_iso(), channel_id))
            else:
                conn.execute("UPDATE notification_channels SET last_error = ? WHERE id = ?", (err[:240], channel_id))
        return ok, err
