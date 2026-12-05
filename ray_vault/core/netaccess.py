"""Which client addresses may change settings (control.allow_from)."""

from __future__ import annotations

import ipaddress

Network = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_networks(items: list[str]) -> list[Network]:
    """'192.168.1.0/24', '100.64.0.0/10', a single address, or '*' for anywhere. Raises ValueError."""
    nets: list[Network] = []
    for item in items:
        if item.strip() == "*":
            nets += [ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0")]
            continue
        try:
            nets.append(ipaddress.ip_network(item.strip(), strict=False))
        except ValueError:
            raise ValueError(f"{item!r} is not an address or network like 192.168.1.0/24") from None
    return nets


def address_allowed(host: str, nets: list[Network]) -> bool:
    try:
        ip = ipaddress.ip_address(host.split("%")[0])  # drop an IPv6 zone id (fe80::1%wlan0)
    except ValueError:
        return False  # not an IP address (e.g. a unix socket): refuse
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in nets)
