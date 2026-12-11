"""MQTT-koppeling met Home Assistant en de ESP-weegschaal.

Alles wat er gebeurt gaat als gebeurtenis naar Home Assistant (event-entiteit
'event.filamentvoorraad_gebeurtenis' + topic {base}/event), zodat je zelf automatiseringen maakt.

Uitgaand (retained):
  {base}/status                          online / offline
  {base}/summary                         totaaloverzicht
  {base}/spool/<id>                      per rol
  {base}/scale/<key>/state               per weegschaal
  {base}/printer/<id>                    live printerstatus
  {base}/printer/<id>/tray/<slot>        inhoud per AMS-slot
Niet retained:
  {base}/event                           elke gebeurtenis (event_type + gegevens)
Inkomend:
  {base}/scale/<key>/weight              bruto gewicht (getal of {"weight":..,"stable":..})
  {base}/cmd/add_spool | use | weigh | arm_scale | move | link_tray | action | refresh_printer
  Resultaat: {base}/cmd/result
"""
import json
import logging
import queue
import threading
import time

from sqlalchemy import select

from . import appsettings, events, services
from .db import SessionLocal
from .integrations.printers.hub import hub, slot_label
from .models import Filament, Location, Printer, PrinterTray, Scale, Spool
from .version import __version__

log = logging.getLogger("mqtt")

try:
    import paho.mqtt.client as mqtt
except ImportError:  # pragma: no cover
    mqtt = None

ACTOR = "homeassistant"


class MqttBridge:
    def __init__(self) -> None:
        s = appsettings.all_settings(mask_secrets=False)
        self.cfg = s
        self.base = s["mqtt_base"] or "filamentvoorraad"
        self.prefix = s["ha_prefix"] or "homeassistant"
        self.client = None
        self._q: "queue.Queue" = queue.Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._ha_sel = {"filament": None, "location": None}
        self._option_maps: dict[str, dict[str, int]] = {"filament": {}, "location": {}, "spool": {}}
        self.last_error: str | None = None

    # ------------------------------------------------------------ levenscyclus
    def start(self) -> None:
        if mqtt is None:
            self.last_error = "paho-mqtt niet geïnstalleerd"
            return
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.base}-server")
        if self.cfg.get("mqtt_user"):
            c.username_pw_set(self.cfg["mqtt_user"], self.cfg.get("mqtt_password") or None)
        c.will_set(f"{self.base}/status", "offline", retain=True)
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(1, 30)
        c.connect_async(self.cfg["mqtt_host"], int(self.cfg.get("mqtt_port") or 1883), keepalive=60)
        c.loop_start()
        self.client = c
        events.subscribe(self._listener)
        self._worker = threading.Thread(target=self._publish_loop, name="mqtt-publisher", daemon=True)
        self._worker.start()
        log.info("MQTT gestart naar %s:%s", self.cfg["mqtt_host"], self.cfg.get("mqtt_port"))

    def stop(self) -> None:
        events.unsubscribe(self._listener)
        self._stop.set()
        if self.client:
            try:
                self.client.publish(f"{self.base}/status", "offline", retain=True)
                self.client.loop_stop()
                self.client.disconnect()
            except Exception:
                pass

    def connected(self) -> bool:
        return bool(self.client and self.client.is_connected())

    def _listener(self, kind, ref) -> None:
        self._q.put((kind, ref))

    # ------------------------------------------------------------ helpers
    def _pub(self, topic: str, payload, retain: bool = True) -> None:
        if not self.client:
            return
        if not isinstance(payload, (str, bytes)):
            payload = json.dumps(payload, ensure_ascii=False, default=str)
        self.client.publish(topic, payload, qos=1, retain=retain)

    @property
    def _device(self) -> dict:
        return {"identifiers": [self.base], "name": "SpoolBunker", "manufacturer": "SpoolBunker",
                "model": "Inventaris-server", "sw_version": __version__}

    def _printer_device(self, p: Printer) -> dict:
        return {"identifiers": [f"{self.base}_printer_{p.id}"], "name": p.name, "manufacturer": "Bambu Lab",
                "model": p.model or "", "via_device": self.base}

    def _avail(self) -> dict:
        return {"availability_topic": f"{self.base}/status", "payload_available": "online",
                "payload_not_available": "offline"}

    def _disc(self, component: str, object_id: str, cfg: dict, device: dict | None = None) -> None:
        if not self.cfg.get("ha_discovery"):
            return
        cfg = {"unique_id": f"{self.base}_{object_id}", "device": device or self._device, **self._avail(), **cfg}
        self._pub(f"{self.prefix}/{component}/{self.base}/{object_id}/config", cfg)

    def _undisc(self, component: str, object_id: str) -> None:
        self._pub(f"{self.prefix}/{component}/{self.base}/{object_id}/config", "")

    # ------------------------------------------------------------ verbinding
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            self.last_error = f"Verbinding geweigerd: {reason_code}"
            log.error(self.last_error)
            return
        self.last_error = None
        log.info("MQTT verbonden")
        client.subscribe(f"{self.base}/scale/+/weight", qos=1)
        client.subscribe(f"{self.base}/cmd/#", qos=1)
        client.subscribe(f"{self.base}/ha/#", qos=1)
        client.subscribe(f"{self.prefix}/status", qos=1)
        self._pub(f"{self.base}/status", "online")
        threading.Thread(target=self.publish_all, daemon=True).start()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        if not self._stop.is_set():
            self.last_error = f"Verbinding verbroken ({reason_code})"

    def publish_all(self) -> None:
        try:
            with SessionLocal() as db:
                self._publish_static_discovery()
                self._publish_summary(db)
                for s in db.scalars(select(Spool)).unique():
                    self._publish_spool(s)
                for sc in db.scalars(select(Scale)):
                    self._publish_scale(sc)
                for p in db.scalars(select(Printer)):
                    self._publish_printer(db, p)
                self._publish_ha_options(db)
        except Exception:
            log.exception("publish_all mislukt")

    # ------------------------------------------------------------ discovery
    def _publish_static_discovery(self) -> None:
        st = f"{self.base}/summary"
        sensors = [
            ("spools_total", "Rollen op voorraad", "{{ value_json.spools_total }}", "rollen", "mdi:printer-3d-nozzle", None),
            ("spools_new", "Nieuwe rollen", "{{ value_json.spools_new }}", "rollen", "mdi:package-variant-closed", None),
            ("spools_open", "Aangebroken rollen", "{{ value_json.spools_open }}", "rollen", "mdi:package-variant", None),
            ("remaining_kg", "Filament totaal", "{{ value_json.remaining_kg }}", "kg", "mdi:weight-kilogram",
             "{{ {'per_materiaal': value_json.per_material} | tojson }}"),
            ("low_stock_count", "Onder minimumvoorraad", "{{ value_json.low_stock_count }}", None, "mdi:alert",
             "{{ {'filamenten': value_json.low_stock} | tojson }}"),
            ("almost_empty_count", "Bijna lege rollen", "{{ value_json.almost_empty_count }}", None, "mdi:battery-10",
             "{{ {'rollen': value_json.almost_empty} | tojson }}"),
            ("value_incl", "Voorraadwaarde incl. BTW", "{{ value_json.value_incl }}", "EUR", "mdi:cash", None),
            ("value_excl", "Voorraadwaarde excl. BTW", "{{ value_json.value_excl }}", "EUR", "mdi:cash", None),
            ("avg_per_kg_incl", "Gemiddelde prijs per kg", "{{ value_json.avg_per_kg_incl }}", "EUR/kg", "mdi:scale-balance", None),
        ]
        for oid, name, tpl, unit, icon, attrs in sensors:
            cfg = {"name": name, "state_topic": st, "value_template": tpl, "icon": icon}
            if attrs:
                cfg.update(json_attributes_topic=st, json_attributes_template=attrs)
            if unit:
                cfg["unit_of_measurement"] = unit
            if unit == "EUR":
                cfg["device_class"] = "monetary"
            elif oid != "avg_per_kg_incl":
                cfg["state_class"] = "measurement"
            self._disc("sensor", oid, cfg)
        self._undisc("sensor", "value_eur")  # v1-sensor opruimen

        # gebeurtenissen: hierop maak je in HA je eigen automatiseringen
        self._disc("event", "gebeurtenis", {"name": "Gebeurtenis", "icon": "mdi:bell-ring",
                   "state_topic": f"{self.base}/event", "event_types": events.EVENT_TYPES})
        self._disc("sensor", "last_result", {"name": "Laatste actie", "icon": "mdi:message-text",
                   "state_topic": f"{self.base}/cmd/result", "value_template": "{{ value_json.message[:250] }}"})
        self._disc("button", "ha_add", {"name": "Rol toevoegen", "icon": "mdi:plus-circle",
                   "command_topic": f"{self.base}/ha/add/press"})

    def _publish_ha_options(self, db) -> None:
        if not self.cfg.get("ha_discovery"):
            return
        fil = {}
        for f in db.scalars(select(Filament).where(Filament.archived.is_(False))).unique():
            fil[f"{f.manufacturer.name} {f.material} {f.name} (#{f.id})"[:250]] = f.id
        loc = {"Geen locatie": 0}
        for l in db.scalars(select(Location).order_by(Location.sort, Location.name)):
            loc[f"{l.name} (#{l.id})"] = l.id
        spl = {}
        for s in db.scalars(select(Spool).where(Spool.status.in_(services.ACTIVE_STATUSES)).order_by(Spool.id)).unique():
            spl[f"#{s.id} {s.filament.manufacturer.name} {s.filament.material} {s.filament.name}"[:250]] = s.id
        self._option_maps = {"filament": fil, "location": loc, "spool": spl}
        for oid, name, icon, opts, topic in (
            ("ha_filament", "Filament kiezen", "mdi:palette", fil, "filament"),
            ("ha_location", "Locatie kiezen", "mdi:map-marker", loc, "location"),
            ("ha_weigh_spool", "Rol wegen", "mdi:scale", spl, "weigh"),
        ):
            self._disc("select", oid, {"name": name, "icon": icon, "options": ["-", *opts.keys()],
                       "command_topic": f"{self.base}/ha/{topic}/set", "state_topic": f"{self.base}/ha/{topic}/state"})
        self._pub(f"{self.base}/ha/filament/state", self._ha_sel["filament"] if self._ha_sel["filament"] in fil else "-")
        self._pub(f"{self.base}/ha/location/state", self._ha_sel["location"] if self._ha_sel["location"] in loc else "-")
        self._pub(f"{self.base}/ha/weigh/state", "-")

    # ------------------------------------------------------------ publiceren
    def _publish_summary(self, db) -> None:
        self._pub(f"{self.base}/summary", services.summary(db))

    def _publish_spool(self, s: Spool) -> None:
        d = services.spool_out(s)
        flat = {
            "id": d["id"], "status": d["status"], "remaining_weight": d["remaining_weight"],
            "remaining_pct": d["remaining_pct"], "initial_weight": d["initial_weight"],
            "manufacturer": d["filament"]["manufacturer"], "material": d["filament"]["material"],
            "color_name": d["filament"]["name"], "color_hex": d["filament"]["color_hex"],
            "location": d["location"]["name"] if d["location"] else None, "almost_empty": d["almost_empty"],
            "last_used_at": d["last_used_at"], "label": d["filament"]["label"],
            "price_incl": d["price_incl"], "price_excl": d["price_excl"], "value_incl": d["value_incl"],
        }
        self._pub(f"{self.base}/spool/{s.id}", flat)
        if not self.cfg.get("ha_per_spool"):
            return
        oid = f"spool_{s.id}"
        if s.status in services.ACTIVE_STATUSES:
            self._disc("sensor", oid, {
                "name": f"Rol #{s.id} {flat['label']}", "state_topic": f"{self.base}/spool/{s.id}",
                "value_template": "{{ value_json.remaining_weight }}", "unit_of_measurement": "g",
                "device_class": "weight", "state_class": "measurement", "icon": "mdi:printer-3d-nozzle",
                "json_attributes_topic": f"{self.base}/spool/{s.id}"})
        else:
            self._undisc("sensor", oid)

    def _publish_scale(self, sc: Scale) -> None:
        d = services.scale_out(sc)
        self._pub(f"{self.base}/scale/{sc.key}/state", d)
        self._disc("sensor", f"scale_{sc.key}", {
            "name": f"Weegschaal {d['name']}", "state_topic": f"{self.base}/scale/{sc.key}/state",
            "value_template": "{{ value_json.last_weight }}", "unit_of_measurement": "g",
            "device_class": "weight", "state_class": "measurement",
            "json_attributes_topic": f"{self.base}/scale/{sc.key}/state"})

    def _publish_printer(self, db, p: Printer) -> None:
        live = hub.live.get(p.id, {})
        state = {"id": p.id, "name": p.name, "model": p.model, "online": bool(live.get("online")),
                 "status": p.status, **{k: v for k, v in live.items() if k not in ("updated",)}}
        topic = f"{self.base}/printer/{p.id}"
        self._pub(topic, state)
        dev = self._printer_device(p)
        self._disc("sensor", f"printer_{p.id}_state", {"name": "Status", "state_topic": topic,
                   "value_template": "{{ value_json.state_nl if value_json.online else 'Offline' }}",
                   "json_attributes_topic": topic, "icon": "mdi:printer-3d"}, dev)
        self._disc("sensor", f"printer_{p.id}_progress", {"name": "Voortgang", "state_topic": topic,
                   "value_template": "{{ value_json.progress | default(0) }}", "unit_of_measurement": "%",
                   "icon": "mdi:progress-clock"}, dev)
        self._disc("sensor", f"printer_{p.id}_active", {"name": "Actieve rol", "state_topic": topic,
                   "value_template": "{{ value_json.active_slot | default('-', true) }}", "icon": "mdi:printer-3d-nozzle"}, dev)
        for row in db.scalars(select(PrinterTray).where(PrinterTray.printer_id == p.id)):
            spool = db.get(Spool, row.spool_id) if row.spool_id else None
            tray = {"slot": row.slot, "slot_label": slot_label(row.slot), "empty": row.empty,
                    "material": row.sub_brand or row.material, "color_hex": row.color_hex, "remain": row.remain,
                    "rfid": bool(row.tray_uuid), "humidity": row.humidity,
                    "spool_id": spool.id if spool else None,
                    "spool_label": services.spool_label(spool) if spool else None,
                    "remaining_weight": round(spool.remaining_weight) if spool else None,
                    "state": "Leeg" if row.empty else (services.spool_label(spool) if spool else
                                                       f"{row.sub_brand or row.material} (niet gekoppeld)")}
            ttopic = f"{topic}/tray/{row.slot}"
            self._pub(ttopic, tray)
            self._disc("sensor", f"printer_{p.id}_tray_{row.slot.replace('-', '_').lower()}", {
                "name": slot_label(row.slot).capitalize(), "state_topic": ttopic,
                "value_template": "{{ value_json.state[:250] }}", "json_attributes_topic": ttopic,
                "icon": "mdi:printer-3d-nozzle-outline"}, dev)

    def _publish_loop(self) -> None:
        while not self._stop.is_set():
            try:
                first = self._q.get(timeout=1.0)
            except queue.Empty:
                continue
            batch = [first]
            time.sleep(0.3)
            while True:
                try:
                    batch.append(self._q.get_nowait())
                except queue.Empty:
                    break
            try:
                self._handle_batch(batch)
            except Exception:
                log.exception("Fout bij publiceren")

    def _handle_batch(self, batch) -> None:
        for kind, ref in batch:                      # gebeurtenissen direct en in volgorde
            if kind == "event":
                self._pub(f"{self.base}/event", ref, retain=False)
        spool_ids = {ref for kind, ref in batch if kind == "spool"}
        deleted = {ref for kind, ref in batch if kind == "spool_deleted"}
        scales = {ref for kind, ref in batch if kind == "scale"}
        printers = {ref for kind, ref in batch if kind == "printer"}
        with SessionLocal() as db:
            for sid in spool_ids - deleted:
                s = db.get(Spool, sid)
                if s:
                    self._publish_spool(s)
            for sid in deleted:
                self._pub(f"{self.base}/spool/{sid}", "")
                self._undisc("sensor", f"spool_{sid}")
            for key in scales:
                sc = db.scalar(select(Scale).where(Scale.key == key))
                if sc:
                    self._publish_scale(sc)
            for pid in printers:
                p = db.get(Printer, pid)
                if p:
                    self._publish_printer(db, p)
            if any(kind == "summary" for kind, _ in batch):
                self._publish_summary(db)
                self._publish_ha_options(db)

    # ------------------------------------------------------------ inkomend
    def _result(self, ok: bool, message: str, **extra) -> None:
        self._pub(f"{self.base}/cmd/result", {"ok": ok, "message": message, "ts": int(time.time()), **extra}, retain=False)

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        raw = msg.payload.decode("utf-8", "replace").strip()
        try:
            if topic == f"{self.prefix}/status":
                if raw == "online":
                    threading.Timer(3.0, self.publish_all).start()
                return
            parts = topic[len(self.base) + 1:].split("/")
            if parts[0] == "scale" and len(parts) == 3 and parts[2] == "weight":
                self._handle_weight(parts[1], raw)
            elif parts[0] == "cmd" and len(parts) == 2 and parts[1] != "result":
                self._handle_cmd(parts[1], json.loads(raw) if raw else {})
            elif parts[0] == "ha" and len(parts) == 3:
                self._handle_ha(parts[1], parts[2], raw)
        except Exception as e:
            log.exception("Fout bij verwerken %s", topic)
            self._result(False, f"Fout: {e}")

    def _handle_weight(self, key: str, raw: str) -> None:
        stable = None
        try:
            data = json.loads(raw)
            if isinstance(data, dict):
                weight = float(data.get("weight"))
                stable = data.get("stable")
            else:
                weight = float(data)
        except (ValueError, TypeError):
            return
        with SessionLocal() as db:
            res = services.scale_reading(db, key, weight, stable)
        if res["applied"]:
            s = res["applied"]
            self._result(True, f"Rol #{s['id']} {s['filament']['label']}: {s['remaining_weight']:.0f} g over",
                         spool_id=s["id"])

    def _handle_cmd(self, cmd: str, data: dict) -> None:
        from . import actions
        from .integrations.printers.manager import manager
        with SessionLocal() as db:
            if cmd == "add_spool":
                if data.get("location") and not data.get("location_id"):
                    loc = db.scalar(select(Location).where(Location.name == data["location"]))
                    data["location_id"] = loc.id if loc else None
                spools = services.quick_add(db, data, ACTOR)
                s = services.spool_out(spools[0])
                self._result(True, f"{len(spools)}x {s['filament']['label']} toegevoegd", spool_ids=[x.id for x in spools])
                return
            if cmd == "action":
                msg = actions.run_notification_action(db, int(data["notification_id"]), data["action"], ACTOR)
                self._result(True, msg or "Uitgevoerd")
                return
            if cmd == "link_tray":
                self._result(True, actions.execute(db, "link_tray", data, ACTOR))
                return
            if cmd == "refresh_printer":
                manager.refresh(int(data.get("printer_id", 0)))
                self._result(True, "Status opgevraagd")
                return
            spool = db.get(Spool, int(data.get("spool_id", 0) or 0))
            if cmd == "arm_scale":
                key = data.get("scale") or services.default_scale_key(db)
                services.arm_scale(db, key, spool.id if spool else None)
                self._result(True, f"Weegschaal {key}: leg rol #{spool.id} erop" if spool else f"Weegschaal {key} vrijgegeven")
                return
            if not spool:
                self._result(False, "Rol niet gevonden")
                return
            if cmd == "use":
                services.use_grams(db, spool, float(data["grams"]), "homeassistant", ACTOR, data.get("note"))
            elif cmd == "weigh":
                if data.get("scale"):
                    sc = db.scalar(select(Scale).where(Scale.key == data["scale"]))
                    if not sc or sc.last_weight is None:
                        self._result(False, "Geen meting van weegschaal")
                        return
                    services.apply_gross_weight(db, spool, sc.last_weight, "weegschaal", ACTOR)
                elif data.get("gross_weight") is not None:
                    services.apply_gross_weight(db, spool, float(data["gross_weight"]), "homeassistant", ACTOR)
                else:
                    services.set_remaining(db, spool, float(data["remaining_weight"]), "homeassistant", ACTOR)
            elif cmd == "move":
                services.move_spool(db, spool, data.get("location_id") or None, ACTOR)
            else:
                self._result(False, f"Onbekend commando {cmd}")
                return
            self._result(True, f"Rol #{spool.id}: {spool.remaining_weight:.0f} g over", spool_id=spool.id)

    def _handle_ha(self, what: str, action: str, raw: str) -> None:
        if what in ("filament", "location") and action == "set":
            self._ha_sel[what] = raw
            self._pub(f"{self.base}/ha/{what}/state", raw)
        elif what == "add" and action == "press":
            fid = self._option_maps["filament"].get(self._ha_sel["filament"] or "")
            if not fid:
                self._result(False, "Kies eerst een filament")
                return
            lid = self._option_maps["location"].get(self._ha_sel["location"] or "") or None
            self._handle_cmd("add_spool", {"filament_id": fid, "location_id": lid})
        elif what == "weigh" and action == "set":
            sid = self._option_maps["spool"].get(raw)
            self._pub(f"{self.base}/ha/weigh/state", raw)
            if sid:
                self._handle_cmd("arm_scale", {"spool_id": sid})


bridge: MqttBridge | None = None
_lock = threading.Lock()


def start() -> None:
    global bridge
    with _lock:
        if appsettings.get("mqtt_enabled") and appsettings.get("mqtt_host"):
            bridge = MqttBridge()
            bridge.start()


def stop() -> None:
    global bridge
    with _lock:
        if bridge:
            bridge.stop()
            bridge = None


def restart() -> None:
    stop()
    start()


def status() -> dict:
    return {"enabled": bool(appsettings.get("mqtt_enabled")), "connected": bool(bridge and bridge.connected()),
            "error": bridge.last_error if bridge else None}
