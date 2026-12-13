"""Discovery — spec §1.1: every method runs, results merge.

Methods: ONVIF WS-Discovery, HiP2P-family VSCP broadcast, Reolink
identification, plain LAN sweep with banner fingerprinting.
Unknown hosts are reported, never interrogated beyond banners.
"""
import concurrent.futures
import http.client
import ipaddress
import re
import socket
import urllib.request

from . import identity, onvif
from .templates import identify_family
from .util import LOG

SCAN_PORTS = [554, 80, 8080, 8000, 8899, 9000]
# VSCP search string recovered from the vendor SearchLib.dll
# (hip2p-analysis/DISSECTION.md). The DLL's port set is undocumented;
# these are the candidate ports the family's tools are known to use.
VSCP_PROBE = b"SEARCH * HDS/1.0\r\n\r\n"
VSCP_PORTS = [8000, 8899, 34567]


def _interface_ipv4s():
    """This machine's own IPv4 addresses, from the OS's interface
    tables only. Pack K F19: discovery used to aim a UDP socket at
    an external address (8.8.8.8) to learn the local IP — external
    contact in a LAN-only-by-design app. Nothing here leaves the
    machine: Linux reads its interfaces by ioctl, everything else
    resolves its own hostname."""
    ips = []
    try:
        import fcntl
        import os
        import struct
        for name in sorted(os.listdir("/sys/class/net")):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                packed = fcntl.ioctl(
                    s.fileno(), 0x8915,  # SIOCGIFADDR
                    struct.pack("256s", name.encode()[:15]))
                ips.append(socket.inet_ntoa(packed[20:24]))
            except OSError:
                continue
            finally:
                s.close()
    except Exception:
        pass
    if not ips:
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None,
                                           socket.AF_INET):
                ips.append(info[4][0])
        except OSError:
            pass
    out = []
    for ip in ips:
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if addr.is_private and not addr.is_loopback and ip not in out:
            out.append(ip)
    return out


def local_subnet():
    """Every host on the /24s this machine sits on (all of its
    interfaces), as a list of host strings."""
    hosts, seen = [], set()
    for ip in _interface_ipv4s():
        net = ipaddress.ip_network(ip + "/24", strict=False)
        for h in net.hosts():
            if str(h) not in seen:
                seen.add(str(h))
                hosts.append(str(h))
    return hosts


def _tcp_open(host, port, timeout=0.45):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def rtsp_options(host, port=554, timeout=2.0):
    """One RTSP OPTIONS request; returns the response text or ''.
    No credentials are sent — this only reads the banner."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(b"OPTIONS rtsp://%s:%d/ RTSP/1.0\r\nCSeq: 1\r\n\r\n"
                      % (host.encode(), port))
            data = s.recv(2048)
            return data.decode("utf-8", "replace")
    except OSError:
        return ""


def http_banner(host, port=80, timeout=2.0):
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("HEAD", "/")
        resp = conn.getresponse()
        parts = ["%s %s" % (resp.status, resp.reason or "")]
        for k, v in resp.getheaders():
            parts.append("%s: %s" % (k, v))
        conn.close()
        return "\n".join(parts)
    except OSError:
        return ""


def reolink_probe(host, timeout=2.0):
    """True when the host answers like a Reolink (HTTP API shape)."""
    for path in ("/cgi-bin/api.cgi?cmd=GetDevInfo", "/api.cgi?cmd=GetDevInfo"):
        try:
            req = urllib.request.Request("http://%s%s" % (host, path))
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(2048).decode("utf-8", "replace")
                if "GetDevInfo" in body or '"cmd"' in body:
                    return True
        except Exception:
            continue
    return False


def vscp_search(timeout=2.0, log=LOG):
    """HiP2P-family VSCP LAN search: broadcast the vendor probe and
    collect anything that answers. Best-effort by design (see
    DESIGN.md) — replies become HiP2P-family candidates."""
    found = []
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        for port in VSCP_PORTS:
            try:
                sock.sendto(VSCP_PROBE, ("255.255.255.255", port))
            except OSError:
                pass
        while True:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                break
            found.append({"host": addr[0], "via": "vscp",
                          "family": "hip2p",
                          "detail": data[:120].decode("utf-8", "replace")})
    except OSError as exc:
        log("VSCP search could not run (%s)." % exc)
    finally:
        sock.close()
    return found


def sweep(hosts=None, log=LOG, max_workers=48):
    """TCP sweep + banner fingerprinting. Returns candidate dicts:
    {host, open_ports, family (or None), via, detail}."""
    hosts = hosts if hosts is not None else local_subnet()
    live = []

    def check(host):
        open_ports = [p for p in SCAN_PORTS if _tcp_open(host, p)]
        if not open_ports:
            return None
        detail = ""
        family = None
        if 554 in open_ports:
            banner = rtsp_options(host)
            detail += banner.split("\r\n")[0] if banner else ""
            family = identify_family(banner)
        if 80 in open_ports:
            banner = http_banner(host)
            if not family:
                family = identify_family(banner)
            detail += (" " + banner.split("\n")[0]) if banner else ""
        if not family and (9000 in open_ports or 80 in open_ports):
            if reolink_probe(host):
                family = "reolink"
                detail += " Reolink API answered"
        result = {"host": host, "open_ports": open_ports, "family": family,
                  "via": "sweep", "detail": detail.strip()[:200]}
        if 8080 in open_ports:
            # The fleet's ONVIF device service lives on 8080; the
            # resolver interrogates it unicast for the serial anchor
            # (multicast WS-Discovery does not cross the extender).
            result["onvif_port"] = 8080
        return result

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        for result in pool.map(check, hosts):
            if result:
                live.append(result)
    live.sort(key=lambda r: r["host"])
    return live


def _serial_from_scopes(scopes):
    """A serial named in ONVIF scopes, or ''. Scopes are URIs; the
    fleet's serial is the colonless MAC, so a labelled 12-hex value
    is the shape worth trusting — an unlabelled hex string is not
    identity evidence."""
    m = re.search(r"(?i)serial[^0-9A-Fa-f]*([0-9A-Fa-f]{12})", scopes or "")
    return m.group(1).upper() if m else ""


def discover(log=LOG):
    """Run every discovery method and merge by host."""
    merged = {}

    def add(entry):
        key = entry["host"]
        if key in merged:
            cur = merged[key]
            cur.setdefault("via_all", [cur.get("via", "")]).append(entry.get("via", ""))
            if not cur.get("family") and entry.get("family"):
                cur["family"] = entry["family"]
            if entry.get("open_ports"):
                cur["open_ports"] = sorted(set(cur.get("open_ports", []))
                                           | set(entry["open_ports"]))
            for field in ("mac", "onvif_serial", "onvif_port", "onvif_xaddr"):
                if not cur.get(field) and entry.get(field):
                    cur[field] = entry[field]
        else:
            merged[key] = dict(entry)

    for entry in onvif.ws_discover():
        host = entry["xaddr"].split("://", 1)[-1].split(":")[0].split("/")[0]
        macs = sorted(identity.find_macs(entry["scopes"]))
        add({"host": host, "via": "onvif", "family": identify_family(entry["scopes"]),
             "detail": entry["scopes"][:200], "onvif_xaddr": entry["xaddr"],
             "mac": macs[0] if macs else "",
             "onvif_serial": _serial_from_scopes(entry["scopes"])})
    for entry in vscp_search(log=log):
        add(entry)
    for entry in sweep(log=log):
        add(entry)
    results = sorted(merged.values(), key=lambda r: r["host"])
    log("Discovery finished: %d device(s) answered." % len(results))
    return results


def to_evidence(candidate):
    """A merged discovery candidate as resolver Evidence. The MAC
    face comes from the candidate when a reply carried it, else from
    the neighbor table; the serial comes from scopes when labelled,
    else is left for the resolver's unicast ONVIF interrogation.
    ``frame_ok`` stays False here — only a real pulled frame sets it,
    in the probing caller."""
    mac = candidate.get("mac") or identity.neighbor_mac(candidate["host"])
    tokens = set()
    if candidate.get("family"):
        tokens.add(candidate["family"].lower())
    tokens |= {w.lower() for w in
               re.split(r"[^A-Za-z0-9]+", candidate.get("detail", "")) if w}
    return identity.Evidence(
        host=candidate["host"], mac=mac,
        onvif_serial=candidate.get("onvif_serial", ""),
        family=candidate.get("family") or "",
        tokens=tokens, detail=candidate.get("detail", ""))
