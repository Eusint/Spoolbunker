"""Basisinstellingen via omgevingsvariabelen.

De meeste instellingen (MQTT, BTW, meldingen ...) staan sinds v2 in de database en zijn
via de app te wijzigen. De waarden hier zijn alleen startwaarden of systeempaden.
"""
import os
import secrets
from pathlib import Path


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "ja", "on")


class Settings:
    def __init__(self) -> None:
        self.data_dir = Path(os.getenv("DATA_DIR", "./data"))
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.frontend_dir = Path(os.getenv("FRONTEND_DIR", Path(__file__).resolve().parents[2] / "frontend"))
        self.db_path = self.data_dir / "filament.db"
        self.database_url = os.getenv("DATABASE_URL") or f"sqlite:///{self.db_path}"

        self.secret_key = os.getenv("SECRET_KEY") or self._persisted_secret()
        self.token_hours = int(os.getenv("TOKEN_HOURS", "720"))
        self.admin_user = os.getenv("ADMIN_USER", "admin")
        self.admin_password = os.getenv("ADMIN_PASSWORD", "")

        # Installatie / updates
        self.install_mode = os.getenv("INSTALL_MODE", "dev")          # lxc | docker | homeassistant | dev
        self.updater_enabled = _bool("UPDATER_ENABLED", False)          # gezet door install.sh
        self.update_dir = Path(os.getenv("UPDATE_DIR", self.data_dir / "updates"))
        self.backup_dir = Path(os.getenv("BACKUP_DIR", self.data_dir / "backups"))
        self.max_upload_mb = int(os.getenv("MAX_UPLOAD_MB", "200"))

        # Home Assistant-app (ingress): gebruikers komen uit Home Assistant
        self.ha_mode = self.install_mode == "homeassistant"
        self.ha_ingress_peer = os.getenv("FV_HA_INGRESS_PEER", "172.30.32.2")
        self.ha_default_role = os.getenv("FV_HA_DEFAULT_ROLE", "editor")
        self.ha_admins = [x.strip().lower() for x in os.getenv("FV_HA_ADMINS", "").split(",") if x.strip()]

        # Startwaarden MQTT (daarna beheerd via Instellingen in de app)
        self.env_mqtt = {
            "mqtt_enabled": _bool("MQTT_ENABLED", False),
            "mqtt_host": os.getenv("MQTT_HOST", ""),
            "mqtt_port": int(os.getenv("MQTT_PORT", "1883")),
            "mqtt_user": os.getenv("MQTT_USER", ""),
            "mqtt_password": os.getenv("MQTT_PASSWORD", ""),
            "mqtt_base": os.getenv("MQTT_BASE_TOPIC", "filamentvoorraad").rstrip("/"),
            "ha_discovery": _bool("HA_DISCOVERY", True),
            "ha_prefix": os.getenv("HA_DISCOVERY_PREFIX", "homeassistant"),
            "ha_per_spool": _bool("HA_PER_SPOOL_ENTITIES", True),
        }

        # Weegschaal
        self.scale_tolerance_g = float(os.getenv("SCALE_STABLE_TOLERANCE_G", "2"))
        self.scale_stable_seconds = float(os.getenv("SCALE_STABLE_SECONDS", "2"))
        self.scale_min_weight_g = float(os.getenv("SCALE_MIN_WEIGHT_G", "30"))

    def _persisted_secret(self) -> str:
        f = self.data_dir / "secret.key"
        if f.exists():
            return f.read_text().strip()
        key = secrets.token_urlsafe(48)
        f.write_text(key)
        return key


settings = Settings()
