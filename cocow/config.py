"""Configuration : variables d'environnement + profil TOML du candidat."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _load_dotenv(path: Path) -> None:
    """Charge un fichier .env simple (CLE=valeur), sans écraser l'environnement."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")


@dataclass
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("COCOW_DATA_DIR", str(ROOT / "data"))))
    model: str = field(default_factory=lambda: _env("COCOW_MODEL", "claude-opus-5-5"))
    gmail_address: str = field(default_factory=lambda: _env("GMAIL_ADDRESS"))
    gmail_app_password: str = field(default_factory=lambda: _env("GMAIL_APP_PASSWORD").replace(" ", ""))
    app_password: str = field(default_factory=lambda: _env("APP_PASSWORD"))
    sheet_id: str = field(default_factory=lambda: _env("GOOGLE_SHEET_ID"))
    google_service_account_file: str = field(default_factory=lambda: _env("GOOGLE_SERVICE_ACCOUNT_FILE"))
    timezone: str = field(default_factory=lambda: _env("COCOW_TZ", "Europe/Brussels"))

    @property
    def db_path(self) -> Path:
        return self.data_dir / "cocow.db"

    @property
    def output_dir(self) -> Path:
        d = self.data_dir / "candidatures"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def profile_path(self) -> Path:
        p = self.data_dir / "profil.toml"
        return p if p.exists() else ROOT / "data" / "profil.example.toml"


settings = Settings()


def load_profile(path: Path | None = None) -> dict:
    path = path or settings.profile_path
    with open(path, "rb") as f:
        prof = tomllib.load(f)
    cv = prof.get("candidat", {}).get("cv_base", "data/CV_base.docx")
    cv_path = Path(cv)
    if not cv_path.is_absolute():
        # Relatif au dossier de données s'il y existe, sinon à la racine du projet.
        cand = settings.data_dir / cv_path.name
        cv_path = cand if cand.exists() else ROOT / cv_path
    prof.setdefault("candidat", {})["cv_base_path"] = str(cv_path)
    return prof
