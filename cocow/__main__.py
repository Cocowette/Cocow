"""Ligne de commande.

    python -m cocow serve            # interface web sur http://localhost:8000
    python -m cocow run              # une recherche complète (pour un cron)
    python -m cocow prepare 12       # préparer la candidature de l'opportunité 12
    python -m cocow render cv.json CV_base.docx sortie/ CV_Loic_Legrand_Entreprise
                                     # CV adapté (Word + PDF) à partir d'un JSON, sans clé API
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
    r = sub.add_parser("render")
    r.add_argument("json_file")
    r.add_argument("base_cv")
    r.add_argument("out_dir")
    r.add_argument("filename")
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
    elif args.cmd == "render":
        render(args.json_file, args.base_cv, args.out_dir, args.filename)


def render(json_file: str, base_cv: str, out_dir: str, filename: str) -> None:
    """Applique un CV adapté (JSON : titre, accroche, puces, competences) au CV de base."""
    import json
    from pathlib import Path

    from . import compose

    base = compose.BaseCV(base_cv)
    cv = compose.TailoredCV.model_validate(json.loads(Path(json_file).read_text(encoding="utf-8")))
    norm = {compose._norm(s): s for s in base.skills}
    unknown = [c for c in cv.competences if compose._norm(c) not in norm]
    cv.competences = [norm[compose._norm(c)] for c in cv.competences if compose._norm(c) in norm] or base.skills
    if cv.puces and len(cv.puces) != 3:
        raise SystemExit("Il faut 0 puce (par défaut) ou exactement 3.")
    bad = compose.unknown_numbers(" ".join([cv.titre, cv.accroche, *cv.puces]), base.full_text)
    docx_path = compose.render_cv(base_cv, cv, Path(out_dir), filename)
    pdf = compose.to_pdf(docx_path)
    print(f"Word : {docx_path}")
    print(f"PDF : {pdf or 'conversion impossible (LibreOffice absent)'}")
    if unknown:
        print("Compétences ignorées (absentes du CV de base) : " + " | ".join(unknown))
    if bad:
        print("ATTENTION, chiffres absents du CV de base : " + ", ".join(bad))


if __name__ == "__main__":
    main()
