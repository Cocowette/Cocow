"""Ligne de commande.

    python -m cocow serve            # interface web sur http://localhost:8000
    python -m cocow run              # une recherche complète (pour un cron)
    python -m cocow prepare 12       # préparer la candidature de l'opportunité 12
"""
from __future__ import annotations

import argparse
import logging
import os

from . import db, pipeline


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(prog="cocow")
    sub = parser.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    sub.add_parser("run")
    p = sub.add_parser("prepare")
    p.add_argument("opportunity_id", type=int)
    args = parser.parse_args()

    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("cocow.web:app", host=args.host, port=args.port)
    elif args.cmd == "run":
        with db.session() as conn:
            run_id = pipeline.run(conn)
            print(conn.execute("SELECT log FROM runs WHERE id = ?", (run_id,)).fetchone()["log"])
    elif args.cmd == "prepare":
        with db.session() as conn:
            print(f"Candidature préparée : n° {pipeline.prepare(conn, args.opportunity_id)}")


if __name__ == "__main__":
    main()
