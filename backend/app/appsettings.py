"""Instellingen die via de app te wijzigen zijn (opgeslagen in de database)."""
import json
import threading

from sqlalchemy import select

from .config import settings as env
from .db import SessionLocal
from .models import AppSetting

NOTIFY_TYPES = {
    "low_stock": "Filament onder minimumvoorraad",
    "almost_empty": "Rol bijna leeg",
    "tray_changed": "Rol in printer/AMS gewisseld",
    "tray_unknown": "Onbekende rol in AMS (koppelen)",
    "scale_weighed": "Rol gewogen op weegschaal",
    "print_finished": "Print klaar of mislukt",
    "printer_offline": "Printer offline/online",
    "system": "Systeem en updates",
    "drybox": "Droogbox te vochtig",
    "announcement": "Aankondigingen van SpoolBunker",
    "report": "Maandoverzicht",
    "friend_request": "Spoedverzoek of bericht van een vriend",
    "feedback": "Hulp & feedback (antwoorden van ontwikkelaars)",
    "price_alert": "Prijsalarm (aanbieding in de webshop)",
    "loan_due": "Uitgeleende rol moet terug",
    "order_received": "Bestelling ontvangen of compleet",
    "group_order": "Groepsbestelling (vrienden doen mee)",
    "backup": "Automatische back-up (mislukt)",
}

DEFAULTS = {
    # licentie (alleen via /api/license te wijzigen, niet via de algemene instellingen)
    "license_code": "", "license_state": {}, "license_server_url": "", "license_hub_state": {},
    # algemeen
    "currency": "EUR",
    "vat_rate": 21.0,
    "prices_include_vat": True,       # standaard bij invoeren
    "almost_empty_g": 150,
    "filament_display": "color",      # color | image (productafbeelding als die er is)
    "bambu_store_url": "https://eu.store.bambulab.com",   # bron voor automatische productfoto's
    # vrienden (andere Filamentvoorraad-installaties)
    "instance_name": "",              # naam die vrienden zien, bv. "Eugene"
    "public_url": "",                 # adres waarop vrienden deze app bereiken, bv. https://filament.example.nl
    # printers
    "auto_create_rfid_spools": True,  # onbekende Bambu RFID-rol automatisch aanmaken
    "auto_link_single_match": True,   # zonder RFID: koppelen als er precies één passende rol is
    "rfid_usage_sync": True,          # restpercentage van Bambu RFID-rollen overnemen
    "swap_ask_weigh": True,           # bij wissel vragen om de oude rol te wegen
    "removed_spool_location_id": None,  # waar gaat een uitgehaalde rol heen (None = vorige locatie)
    "default_scale": "",
    # weegschalen koppelen: toegestane netwerken (CIDR, komma-gescheiden). Leeg = automatisch
    # het netwerk van de server (bv. 192.168.20.0/24).
    "scale_pairing_networks": "",
    "scale_pairing_minutes": 10,
    # meldingen: welke types standaard in de app (per gebruiker aan te passen)
    "notify_default_muted": ["scale_weighed", "print_finished"],
    "notification_retention_days": 90,
    # automatische back-up (SMB, bv. Synology)
    "backup_enabled": False,
    "error_reports": True,            # fouten anoniem naar de ontwikkelaars sturen
    "features_off": [],               # functies die uit staan (menu en schermen rustiger)
    "leftover_g": 250,                # rollen met minder dan zoveel gram tellen als restje
    "monthly_report": True,           # op de 1e van de maand een overzicht als melding
    "energy_price_kwh": 0.30,         # stroomprijs voor kosten per print (incl. BTW)
    "forecast_days": 14,              # waarschuwen als een filament binnen zoveel dagen op is
    "forecast_auto_order": False,     # dan ook automatisch op de bestellijst
    "hass_api_url": "",               # Home Assistant voor sensoren (leeg in de add-on: gaat automatisch)
    "hass_api_token": "",
    "backup_time": "03:30",
    "backup_keep": 14,
    "backup_smb_host": "",            # bv. 192.168.20.5 of nas.local
    "backup_smb_share": "",           # bv. backup
    "backup_smb_path": "SpoolBunker",   # map binnen de share
    "backup_smb_user": "",
    "backup_smb_password": "",
    "backup_include_media": True,
    "backup_last": {},                # {time, ok, file, error, size}
    # prijsalarm
    "price_alert_enabled": True,
    "price_alert_min_pct": 5,         # melding vanaf zoveel % goedkoper of bij aanbieding
    "price_check_hour": 7,
    # oudste eerst / uitlenen
    "open_warn_days": 90,             # waarschuwen als een rol langer open is
    "loan_default_days": 14,
    # pushmeldingen (Web Push, VAPID-sleutels worden automatisch gemaakt)
    "push_vapid_private": "",
    "push_vapid_public": "",
    "push_contact": "",               # leeg = automatisch (Apple weigert .local-adressen)
    # labels
    "label_template": "standaard",    # standaard | compact
    "jobs_state": {},                 # laatste uitvoering van geplande taken
    # MQTT / Home Assistant
    **env.env_mqtt,
}
SECRET_KEYS = {"mqtt_password", "backup_smb_password", "push_vapid_private", "hass_api_token"}
MQTT_KEYS = {k for k in DEFAULTS if k.startswith("mqtt_") or k.startswith("ha_")}

_cache: dict | None = None
_lock = threading.Lock()


def _load() -> dict:
    global _cache
    with _lock:
        if _cache is None:
            data = dict(DEFAULTS)
            with SessionLocal() as db:
                for row in db.scalars(select(AppSetting)):
                    if row.key in DEFAULTS:
                        try:
                            data[row.key] = json.loads(row.value)
                        except ValueError:
                            pass
            _cache = data
        return _cache


def get(key: str):
    return _load().get(key, DEFAULTS.get(key))


def all_settings(mask_secrets: bool = True) -> dict:
    d = {k: v for k, v in _load().items() if not k.startswith(PROTECTED_PREFIX)}
    if mask_secrets:
        for k in SECRET_KEYS:
            d[k] = "********" if d.get(k) else ""
    return d


PROTECTED_PREFIX = "license_"


def update(values: dict, internal: bool = False) -> set:
    """Sla gewijzigde waarden op. Geeft de set gewijzigde sleutels terug."""
    global _cache
    current = _load()
    changed = set()
    with SessionLocal() as db:
        for k, v in values.items():
            if k not in DEFAULTS or (k.startswith(PROTECTED_PREFIX) and not internal):
                continue
            if k in SECRET_KEYS and v == "********":
                continue  # niet gewijzigd
            if current.get(k) == v:
                continue
            row = db.get(AppSetting, k) or AppSetting(key=k, value="null")
            row.value = json.dumps(v)
            db.merge(row)
            changed.add(k)
        db.commit()
    with _lock:
        _cache = None
    return changed
