"""Controle 'zelfde netwerk': koppelen van een weegschaal mag alleen vanaf het lokale netwerk.

Automatisch: de netwerken van de server zelf (bv. 192.168.20.0/24 in de LXC) plus localhost.
Handmatig: Instellingen -> Algemeen -> 'Netwerken voor weegschalen' (CIDR, komma-gescheiden).
Loopt het verzoek via een proxy (Nginx Proxy Manager), dan moet ook elk adres in
X-Forwarded-For lokaal zijn: via internet koppelen kan dus nooit.
"""
import ipaddress
import json
import subprocess
import time

from . import appsettings

_cache: tuple[float, list] = (0.0, [])


def _server_networks() -> list:
    global _cache
    if time.time() - _cache[0] < 300 and _cache[1]:
        return _cache[1]
    nets = []
    try:
        out = subprocess.run(["ip", "-j", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        for iface in json.loads(out or "[]"):
            for a in iface.get("addr_info", []):
                if a.get("scope") == "host":
                    continue
                try:
                    nets.append(ipaddress.ip_network(f"{a['local']}/{a['prefixlen']}", strict=False))
                except (KeyError, ValueError):
                    pass
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if not nets:   # geen 'ip' beschikbaar: privé-adresbereiken als terugval
        nets = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fd00::/8")]
    _cache = (time.time(), nets)
    return nets


def allowed_networks() -> list:
    raw = (appsettings.get("scale_pairing_networks") or "").strip()
    if raw:
        nets = []
        for part in raw.replace(";", ",").split(","):
            part = part.strip()
            if part:
                try:
                    nets.append(ipaddress.ip_network(part, strict=False))
                except ValueError:
                    pass
        if nets:
            return nets
    return _server_networks()


def is_local_ip(ip: str | None, nets: list | None = None) -> bool:
    if not ip:
        return False
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    nets = nets if nets is not None else allowed_networks()
    return any(addr.version == n.version and addr in n for n in nets)


def request_ips(client_host: str | None, headers) -> list[str]:
    ips = [client_host or ""]
    for h in ("x-forwarded-for", "x-real-ip"):
        v = headers.get(h)
        if v:
            ips += [x.strip() for x in v.split(",") if x.strip()]
    return ips


def is_local_request(client_host: str | None, headers) -> bool:
    nets = allowed_networks()
    return all(is_local_ip(ip, nets) for ip in request_ips(client_host, headers))


def describe() -> str:
    return ", ".join(str(n) for n in allowed_networks())
