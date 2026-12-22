"""CLI oficial de PriceHunter: serve, scan, init-db."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

import uvicorn

from pricehunter import __version__
from pricehunter.config import RuntimeConfig
from pricehunter.db.database import Database
from pricehunter.db.seed import seed_initial_data
from pricehunter.services.scanner import ScanService
from pricehunter.web.app import create_app


def _setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pricehunter",
        description="PriceHunter — Servicio y plataforma web de arbitraje Gunpla (JP ↔ AR)",
    )
    parser.add_argument("--version", action="version", version=f"pricehunter {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Inicia el servicio web y el scheduler diario")
    p_serve.add_argument("--host", default=None, help="IP de escucha (default: 0.0.0.0)")
    p_serve.add_argument("--port", type=int, default=None, help="Puerto HTTP (default: 8765)")

    p_scan = sub.add_parser("scan", help="Ejecuta un escaneo inmediato y muestra el resumen JSON")
    p_scan.add_argument("--kit-id", type=int, default=None, help="ID de un kit puntual")
    p_scan.add_argument("--store-id", type=int, default=None, help="ID de una tienda puntual")

    sub.add_parser("init-db", help="Inicializa la base SQLite y carga tiendas/kits testigo")

    args = parser.parse_args(argv)
    cfg = RuntimeConfig.from_env()
    _setup_logging(cfg.log_level)

    if args.command == "init-db":
        db = Database(cfg.db_path)
        res = seed_initial_data(db)
        print(json.dumps({"db_path": str(cfg.db_path), **res}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "scan":
        db = Database(cfg.db_path)
        seed_initial_data(db)
        scanner = ScanService(db, env_gemini_api_key=cfg.env_gemini_api_key)
        res = asyncio.run(scanner.run_scan(trigger="manual", kit_id=args.kit_id, store_id=args.store_id))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "serve":
        host = args.host or cfg.host
        port = args.port or cfg.port
        app = create_app(cfg)
        uvicorn.run(app, host=host, port=port, log_level=cfg.log_level.lower())
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
