"""Minimal ONVIF support, stdlib only.

Two jobs:
1. WS-Discovery — multicast SOAP Probe; cameras answer with their
   device-service URL and scopes (which often name the maker/model).
2. Stream lookup — GetCapabilities -> Media service -> GetProfiles ->
   GetStreamUri, with WS-UsernameToken digest auth when credentials
   are set. Returns an RTSP (host, port, path) the engine can open.

This is deliberately small: it covers the profile/stream surface the
ingest ladder needs and nothing more.
"""
import base64
import hashlib
import re
import socket
import uuid
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

DISCOVERY_ADDR = ("239.255.255.250", 3702)

_PROBE = """<?xml version="1.0" encoding="utf-8"?>
<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"
 xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"
 xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"
 xmlns:dn="http://www.onvif.org/ver10/network/wsdl">
<e:Header><w:MessageID>uuid:{mid}</w:MessageID>
<w:To e:mustUnderstand="true">urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>
<w:Action e:mustUnderstand="true">http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action></e:Header>
<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>
</e:Envelope>"""


def parse_probe_matches(xml_text):
    """Extract [{xaddr, scopes}] from a WS-Discovery response."""
    out = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for match in root.iter():
        if not match.tag.endswith("ProbeMatch"):
            continue
        entry = {"xaddr": "", "scopes": ""}
        for child in match.iter():
            if child.tag.endswith("XAddrs") and child.text:
                entry["xaddr"] = child.text.strip().split()[0]
            elif child.tag.endswith("Scopes") and child.text:
                entry["scopes"] = child.text.strip()
        if entry["xaddr"]:
            out.append(entry)
    return out


def ws_discover(timeout=3.0):
    """Broadcast an ONVIF probe; return a list of match dicts."""
    results = []
    seen = set()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.settimeout(timeout)
        sock.sendto(_PROBE.format(mid=uuid.uuid4()).encode("utf-8"), DISCOVERY_ADDR)
        while True:
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                break
            for entry in parse_probe_matches(data.decode("utf-8", "replace")):
                if entry["xaddr"] not in seen:
                    seen.add(entry["xaddr"])
                    results.append(entry)
    except OSError:
        pass
    finally:
        sock.close()
    return results


# --- SOAP client ----------------------------------------------------------

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _find_text(root, name):
    for el in root.iter():
        if _local(el.tag) == name and el.text:
            return el.text.strip()
    return ""


def _username_token(username, password):
    if not username:
        return ""
    nonce = uuid.uuid4().bytes
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(
        hashlib.sha1(nonce + created.encode() + password.encode()).digest()
    ).decode()
    return (
        '<s:Header><Security s:mustUnderstand="1" '
        'xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
        '<UsernameToken><Username>%s</Username>'
        '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">%s</Password>'
        '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">%s</Nonce>'
        '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">%s</Created>'
        '</UsernameToken></Security></s:Header>'
        % (username, digest, base64.b64encode(nonce).decode(), created))


def _soap(url, body_inner, username="", password="", timeout=4.0):
    envelope = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
        'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
        'xmlns:tt="http://www.onvif.org/ver10/schema">'
        + _username_token(username, password)
        + "<s:Body>" + body_inner + "</s:Body></s:Envelope>")
    req = urllib.request.Request(url, data=envelope.encode("utf-8"), method="POST")
    req.add_header("Content-Type",
                   "application/soap+xml; charset=utf-8")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return ET.fromstring(resp.read())


def get_stream_uri(device_xaddr, username="", password="", timeout=4.0):
    """Return an RTSP URL for the first profile, or None.

    The returned URL may carry credentials from the camera's own
    response — treat it as sensitive (never log it).
    """
    try:
        root = _soap(device_xaddr,
                     "<tds:GetCapabilities><tds:Category>Media</tds:Category>"
                     "</tds:GetCapabilities>", username, password, timeout)
        media_xaddr = ""
        for el in root.iter():
            if _local(el.tag) == "Media":
                media_xaddr = _find_text(el, "XAddr")
                break
        if not media_xaddr:
            return None
        root = _soap(media_xaddr, "<trt:GetProfiles/>",
                     username, password, timeout)
        token = ""
        for el in root.iter():
            if _local(el.tag) == "Profiles":
                token = el.get("token", "")
                break
        if not token:
            return None
        root = _soap(media_xaddr,
                     "<trt:GetStreamUri><tt:StreamSetup>"
                     "<tt:Stream>RTP-Unicast</tt:Stream>"
                     "<tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport>"
                     "</tt:StreamSetup>"
                     "<trt:ProfileToken>%s</trt:ProfileToken>"
                     "</trt:GetStreamUri>" % token,
                     username, password, timeout)
        uri = _find_text(root, "Uri")
        return uri or None
    except Exception:
        return None


def get_device_information(device_xaddr, username="", password="",
                           timeout=4.0):
    """GetDeviceInformation -> dict(manufacturer, model, firmware,
    serial, hardware_id), or None when the device does not answer.

    The serial is this fleet's LAN identity anchor (Leg 1): on every
    house camera it equals the MAC without colons, proven 2026-11-20.
    Reading it at a candidate address is how the resolver proves the
    device there IS the camera — before any frame is trusted."""
    try:
        root = _soap(device_xaddr, "<tds:GetDeviceInformation/>",
                     username, password, timeout)
    except Exception:
        return None
    info = {
        "manufacturer": _find_text(root, "Manufacturer"),
        "model": _find_text(root, "Model"),
        "firmware": _find_text(root, "FirmwareVersion"),
        "serial": _find_text(root, "SerialNumber"),
        "hardware_id": _find_text(root, "HardwareId"),
    }
    return info if any(info.values()) else None


def get_services(device_xaddr, username="", password="", timeout=4.0):
    """GetServices -> {short_name: xaddr} for every service the
    device LISTS (media, ptz, events, imaging, device, analytics…).

    Listing is ADVERTISEMENT, not proof (future-proofing amendment,
    rule 1): today's fleet lists a PTZ service it has no motor for.
    Callers record these as advertised and prove the ones they mean
    to use with a read-only call (see ptz_status). Returns {} when
    the device does not answer."""
    try:
        root = _soap(device_xaddr,
                     "<tds:GetServices><tds:IncludeCapability>false"
                     "</tds:IncludeCapability></tds:GetServices>",
                     username, password, timeout)
    except Exception:
        return {}
    services = {}
    for el in root.iter():
        if _local(el.tag) != "Service":
            continue
        ns = ""
        xaddr = ""
        for sub in el.iter():
            name = _local(sub.tag)
            if name == "Namespace" and sub.text:
                ns = sub.text.strip()
            elif name == "XAddr" and sub.text:
                xaddr = sub.text.strip()
        if ns and xaddr:
            # http://www.onvif.org/ver20/ptz/wsdl -> "ptz"
            parts = ns.rstrip("/").split("/")
            short = parts[-2] if parts[-1] == "wsdl" else ns
            services[short] = xaddr
    return services


def get_ptz_presets(ptz_xaddr, profile_token, username="",
                    password="", timeout=4.0):
    """GetPresets -> [preset names] for a profile (D2 seat: the
    record carries the preset list a real PTZ camera reports, so
    the control area renders from data). Read-only; [] when the
    service does not answer or holds no presets."""
    if not ptz_xaddr or not profile_token:
        return []
    body = ('<tptz:GetPresets xmlns:tptz='
            '"http://www.onvif.org/ver20/ptz/wsdl">'
            "<tptz:ProfileToken>%s</tptz:ProfileToken>"
            "</tptz:GetPresets>" % profile_token)
    try:
        root = _soap(ptz_xaddr, body, username, password, timeout)
    except Exception:
        return []
    names = []
    for el in root.iter():
        if _local(el.tag) == "Preset":
            name = _find_text(el, "Name") or el.get("token", "")
            if name:
                names.append(name)
    return names


def ptz_status(ptz_xaddr, profile_token, username="", password="",
               timeout=4.0):
    """Prove a PTZ service is REAL, read-only: GetStatus must answer
    with an actual status for the profile. An advertised-but-unfitted
    PTZ (today's fleet) fails this — the service lists itself but
    has nothing to report. Returns True only on a real answer."""
    if not ptz_xaddr or not profile_token:
        return False
    body = ('<tptz:GetStatus xmlns:tptz='
            '"http://www.onvif.org/ver20/ptz/wsdl">'
            "<tptz:ProfileToken>%s</tptz:ProfileToken>"
            "</tptz:GetStatus>" % profile_token)
    try:
        root = _soap(ptz_xaddr, body, username, password, timeout)
    except Exception:
        return False
    return any(_local(el.tag) == "PTZStatus" for el in root.iter())


def get_profiles(device_xaddr, username="", password="", timeout=4.0):
    """GetProfiles -> [{token, width, height, encoding}] in device
    order, or [] when the media service does not answer. The tokens
    are what a camera record stores (Leg 1: stream profile tokens)."""
    try:
        root = _soap(device_xaddr,
                     "<tds:GetCapabilities><tds:Category>Media</tds:Category>"
                     "</tds:GetCapabilities>", username, password, timeout)
        media_xaddr = ""
        for el in root.iter():
            if _local(el.tag) == "Media":
                media_xaddr = _find_text(el, "XAddr")
                break
        if not media_xaddr:
            return []
        root = _soap(media_xaddr, "<trt:GetProfiles/>",
                     username, password, timeout)
    except Exception:
        return []
    profiles = []
    for el in root.iter():
        if _local(el.tag) != "Profiles":
            continue
        entry = {"token": el.get("token", ""), "width": 0, "height": 0,
                 "encoding": "", "audio": False}
        for sub in el.iter():
            name = _local(sub.tag)
            if name == "Width" and sub.text:
                entry["width"] = int(sub.text) if sub.text.isdigit() else 0
            elif name == "Height" and sub.text:
                entry["height"] = int(sub.text) if sub.text.isdigit() else 0
            elif name == "Encoding" and sub.text and not entry["encoding"]:
                entry["encoding"] = sub.text.strip()
            elif name in ("AudioEncoderConfiguration",
                          "AudioSourceConfiguration"):
                # D8 seat: the profile carries audio — two-way talk
                # starts from a camera that offers a channel at all.
                entry["audio"] = True
        if entry["token"]:
            profiles.append(entry)
    return profiles


def main_sub_tokens(profiles):
    """(main_token, sub_token) from a get_profiles() list: the largest
    picture is the main stream, the smallest the sub — the fleet's
    shape. Either may be '' when the list is short."""
    if not profiles:
        return "", ""
    ordered = sorted(profiles,
                     key=lambda p: p["width"] * p["height"], reverse=True)
    main = ordered[0]["token"]
    sub = ordered[-1]["token"] if len(ordered) > 1 else ""
    return main, sub


_RTSP_SPLIT = re.compile(r"(?i)^rtsp://([^/]+)(/.*)?$")


def split_rtsp_url(url):
    """'rtsp://[user:pass@]host[:port]/path' -> (host, port, path).
    Credentials in the URL are dropped on purpose: the app attaches
    its own credentials object when it connects."""
    if not url:
        return None
    m = _RTSP_SPLIT.match(url.strip())
    if not m:
        return None
    authority = m.group(1).rsplit("@", 1)[-1]
    path = m.group(2) or "/"
    if ":" in authority:
        host, port = authority.rsplit(":", 1)
        try:
            return host, int(port), path
        except ValueError:
            return authority, 554, path
    return authority, 554, path
