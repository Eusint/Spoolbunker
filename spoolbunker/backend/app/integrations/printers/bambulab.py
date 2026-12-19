"""Bambu Lab-koppeling via lokale MQTT (LAN-modus).

Werkt met X1/X1C/X1E, P1P/P1S, A1/A1 mini en H2D (en nieuwere modellen met hetzelfde protocol).
Verbinding: MQTT over TLS op <ip>:8883, gebruiker 'bblp', wachtwoord = access code.
Bij recente firmware: printer in 'LAN Only' + 'Developer Mode' zetten (zie handleiding).

- device/<serial>/report    statusberichten (P1/A1 sturen alleen wijzigingen -> we mergen)
- device/<serial>/request   'pushall' vraagt de volledige status op
"""
import json
import logging
import secrets
import ssl
import threading
from dataclasses import asdict, dataclass

log = logging.getLogger("bambulab")

STATES_NL = {
    "IDLE": "Klaar", "RUNNING": "Printen", "PAUSE": "Gepauzeerd", "FINISH": "Print klaar",
    "FAILED": "Print mislukt", "PREPARE": "Voorbereiden", "SLICING": "Slicen", "UNKNOWN": "Onbekend",
}


@dataclass
class TrayInfo:
    slot: str               # AMS1-2, HT1-1, EXT, EXT-2
    unit: str               # AMS1, HT1, EXT
    unit_type: str          # ams | ams_ht | ext
    position: int           # 1..4
    empty: bool = True
    material: str | None = None      # tray_type: PLA, PETG ...
    sub_brand: str | None = None     # bv. "PLA Basic"
    color_hex: str | None = None
    tray_uuid: str | None = None     # RFID van Bambu-rollen
    tray_info_idx: str | None = None
    remain: float | None = None      # % (alleen betrouwbaar bij RFID)
    tray_weight: float | None = None
    humidity: str | None = None
    colors: list | None = None       # multicolor (Bambu 'cols')

    def signature(self) -> tuple:
        """Wat bepaalt of er een andere rol in zit (restpercentage telt niet mee)."""
        if self.empty:
            return ("leeg",)
        return ((self.material or "").upper(), (self.color_hex or "").lower()[:7], self.tray_uuid or "")

    @property
    def descr(self) -> str:
        from ...colors import name_for
        if self.empty:
            return "leeg"
        return f"{self.sub_brand or self.material or '?'} {name_for(self.color_hex)}"

    def as_dict(self) -> dict:
        return asdict(self)


def deep_merge(dst: dict, src: dict) -> dict:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            deep_merge(dst[k], v)
        else:
            dst[k] = v
    return dst


def _valid_uuid(u) -> str | None:
    u = str(u or "").strip()
    return u if u and u.strip("0") else None


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _tray(t: dict, slot: str, unit: str, unit_type: str, position: int, humidity) -> TrayInfo:
    ttype = (t.get("tray_type") or "").strip()
    color = (t.get("tray_color") or "").strip()
    remain = _num(t.get("remain"))
    return TrayInfo(
        slot=slot, unit=unit, unit_type=unit_type, position=position, empty=not ttype,
        material=ttype or None, sub_brand=(t.get("tray_sub_brands") or "").strip() or None,
        color_hex=f"#{color[:6].lower()}" if len(color) >= 6 else None,
        tray_uuid=_valid_uuid(t.get("tray_uuid")), tray_info_idx=(t.get("tray_info_idx") or None),
        remain=remain if remain is not None and remain >= 0 else None,
        tray_weight=_num(t.get("tray_weight")) or None,
        humidity=str(humidity) if humidity not in (None, "") else None,
        colors=[f"#{c[:6].lower()}" for c in (t.get("cols") or []) if isinstance(c, str) and len(c) >= 6] or None,
    )


def parse_trays(state: dict) -> list[TrayInfo]:
    """Zet de (gemergde) 'print'-status om naar een lijst slots."""
    trays: list[TrayInfo] = []
    ams = state.get("ams") or {}
    for u in ams.get("ams") or []:
        try:
            aid = int(u.get("id", 0))
        except (TypeError, ValueError):
            continue
        if aid >= 128:   # AMS HT (H2D/H2S): id 128..135, één slot
            unit, utype = f"HT{aid - 127}", "ams_ht"
        else:
            unit, utype = f"AMS{aid + 1}", "ams"
        hum = u.get("humidity_raw") or u.get("humidity")
        for t in u.get("tray") or []:
            try:
                tid = int(t.get("id", 0))
            except (TypeError, ValueError):
                continue
            trays.append(_tray(t, f"{unit}-{tid + 1}", unit, utype, tid + 1, hum))
    vir = state.get("vir_slot")   # H2D: twee externe spoelhouders
    if isinstance(vir, list) and vir:
        for i, t in enumerate(vir, start=1):
            trays.append(_tray(t, f"EXT-{i}", "EXT", "ext", i, None))
    elif isinstance(state.get("vt_tray"), dict):
        trays.append(_tray(state["vt_tray"], "EXT", "EXT", "ext", 1, None))
    return trays


def active_slot(state: dict) -> str | None:
    ams = state.get("ams") or {}
    now = str(ams.get("tray_now", "255"))
    if now in ("255", ""):
        return None
    if now == "254":
        return "EXT"
    try:
        n = int(now)
    except ValueError:
        return None
    if n >= 128:
        return f"HT{n - 127}-1"
    return f"AMS{n // 4 + 1}-{n % 4 + 1}"


def summarize(state: dict) -> dict:
    gs = state.get("gcode_state") or "UNKNOWN"
    return {
        "gcode_state": gs, "state_nl": STATES_NL.get(gs, gs.title()),
        "progress": state.get("mc_percent"), "remaining_min": state.get("mc_remaining_time"),
        "file": state.get("subtask_name") or state.get("gcode_file"),
        "layer": state.get("layer_num"), "total_layers": state.get("total_layer_num"),
        "nozzle_temp": state.get("nozzle_temper"), "nozzle_target": state.get("nozzle_target_temper"),
        "bed_temp": state.get("bed_temper"), "bed_target": state.get("bed_target_temper"),
        "chamber_temp": state.get("chamber_temper"), "active_slot": active_slot(state),
        "print_error": state.get("print_error") or 0, "stage": state.get("stg_cur"), "wifi_signal": state.get("wifi_signal"),
    }


def _client(serial: str, code: str):
    import paho.mqtt.client as mqtt
    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"fv-{serial[-6:]}-{secrets.token_hex(3)}",
                    protocol=mqtt.MQTTv311)
    c.username_pw_set("bblp", code)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE        # printer gebruikt een eigen (self-signed) certificaat
    c.tls_set_context(ctx)
    return c


PUSHALL = json.dumps({"pushing": {"sequence_id": "0", "command": "pushall", "version": 1, "push_target": 1}})


class BambuLabAdapter:
    def __init__(self, printer_id: int, host: str, serial: str, access_code: str, hub) -> None:
        self.printer_id, self.host, self.serial, self.code, self.hub = printer_id, host, serial, access_code, hub
        self.state: dict = {}
        self.client = None
        self._stop = threading.Event()
        self._timer: threading.Thread | None = None

    def start(self) -> None:
        c = _client(self.serial, self.code)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(2, 60)
        c.connect_async(self.host, 8883, keepalive=60)
        c.loop_start()
        self.client = c
        self._timer = threading.Thread(target=self._periodic, daemon=True, name=f"bambu-{self.printer_id}")
        self._timer.start()

    def stop(self) -> None:
        self._stop.set()
        if self.client:
            try:
                self.client.loop_stop()
                self.client.disconnect()
            except Exception:
                pass

    def pushall(self) -> None:
        if self.client and self.client.is_connected():
            self.client.publish(f"device/{self.serial}/request", PUSHALL)

    def _periodic(self) -> None:
        while not self._stop.wait(600):   # elke 10 min volledige status (P1/A1 sturen alleen delta's)
            self.pushall()

    def _on_connect(self, client, userdata, flags, rc, props=None):
        if rc.is_failure:
            self.hub.on_connection(self.printer_id, False, f"Verbinding geweigerd: {rc}")
            return
        client.subscribe(f"device/{self.serial}/report")
        self.pushall()
        self.hub.on_connection(self.printer_id, True)

    def _on_disconnect(self, client, userdata, flags, rc, props=None):
        if not self._stop.is_set():
            self.hub.on_connection(self.printer_id, False, f"Verbinding verbroken ({rc})")

    def _on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload)
        except ValueError:
            return
        p = payload.get("print")
        if isinstance(p, dict):
            deep_merge(self.state, p)
            try:
                self.hub.on_report(self.printer_id, self.state)
            except Exception:
                log.exception("Verwerken report printer %s mislukt", self.printer_id)


def test_connection(host: str, serial: str, code: str, timeout: float = 12) -> dict:
    """Probeer te verbinden en één statusbericht te ontvangen."""
    done = threading.Event()
    result = {"ok": False, "message": "Geen antwoord van printer (controleer IP, LAN-modus en Developer Mode)"}
    c = _client(serial, code)

    def on_connect(client, userdata, flags, rc, props=None):
        if rc.is_failure:
            result["message"] = f"Verbinding geweigerd: {rc} (controleer access code / Developer Mode)"
            done.set()
            return
        client.subscribe(f"device/{serial}/report")
        client.publish(f"device/{serial}/request", PUSHALL)

    def on_message(client, userdata, msg):
        try:
            p = json.loads(msg.payload).get("print") or {}
        except ValueError:
            return
        if p:
            trays = [t for t in parse_trays(p) if not t.empty]
            result.update(ok=True, message=f"Verbonden. {len(trays)} gevulde slots gevonden.",
                          state=summarize(p))
            done.set()

    c.on_connect, c.on_message = on_connect, on_message
    try:
        c.connect(host, 8883, keepalive=30)
    except Exception as e:
        return {"ok": False, "message": f"Kan {host}:8883 niet bereiken: {e}"}
    c.loop_start()
    done.wait(timeout)
    c.loop_stop()
    try:
        c.disconnect()
    except Exception:
        pass
    return result
