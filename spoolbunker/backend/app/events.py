"""Interne event-bus.

- emit(kind, ref): interne signalen (rol gewijzigd, printer gewijzigd ...) voor o.a. MQTT-publicatie.
- publish_event(type, **data): 'gebeurtenis' die ALTIJD naar Home Assistant gaat (MQTT event-entiteit),
  zodat je daar zelf automatiseringen op kunt maken.
Luisteraars moeten snel zijn (alleen in een eigen queue zetten).
"""
import logging
from datetime import datetime, timezone

log = logging.getLogger("events")

EVENT_TYPES = [
    "spool_added", "spool_used", "spool_weighed", "spool_moved", "spool_updated", "spool_emptied", "spool_deleted",
    "low_stock", "low_stock_resolved", "almost_empty",
    "tray_changed", "tray_inserted", "tray_removed", "tray_linked", "tray_unknown", "spool_auto_created",
    "print_started", "print_finished", "print_failed", "printer_online", "printer_offline",
    "scale_weighed", "scale_armed", "update_installed", "notification_action", "system",
    "scale_pairing_requested", "scale_paired", "scale_tag_read", "spool_tag_linked",
    "item_added", "item_adjusted", "item_updated", "item_deleted",
    "friend_request", "friend_message", "friend_linked", "friend_unlinked",
]

_listeners: list = []


def subscribe(fn) -> None:
    if fn not in _listeners:
        _listeners.append(fn)


def unsubscribe(fn) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def emit(kind: str, ref: object = None) -> None:
    for fn in list(_listeners):
        try:
            fn(kind, ref)
        except Exception:  # pragma: no cover
            log.exception("Event-listener faalde")


def publish_event(event_type: str, **data) -> None:
    payload = {"event_type": event_type, "time": datetime.now(timezone.utc).isoformat(), **data}
    emit("event", payload)


def spool_changed(spool_id: int) -> None:
    emit("spool", spool_id)
    emit("summary")


def spool_deleted(spool_id: int) -> None:
    emit("spool_deleted", spool_id)
    emit("summary")


def catalog_changed() -> None:
    emit("summary")


def scale_changed(key: str) -> None:
    emit("scale", key)


def printer_changed(printer_id: int) -> None:
    emit("printer", printer_id)
