"""home-dash: one landing page for every app on an Unraid server.

It reads the Docker socket (read-only) and shows a tile for every container
that has an Unraid WebUI link (the net.unraid.docker.webui label that Unraid
writes from each template). New containers show up on their own.

Standard library only. Run: python home_dash.py
"""

from __future__ import annotations

import hashlib
import html
import http.client
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WEBUI_LABEL = "net.unraid.docker.webui"
ICON_LABEL = "net.unraid.docker.icon"
HIDE_LABEL = "home-dash.hide"
NAME_LABEL = "home-dash.name"
DESC_LABEL = "home-dash.description"

ICON_LABEL_OVERRIDE = "home-dash.icon"
ICON_SET = "https://raw.githubusercontent.com/selfhst/icons/main/png/{}.png"
ICON_MISS_SECONDS = 6 * 3600

# Published ports that are never a web page, and images that never have one.
NON_WEB_PORTS = {21, 22, 23, 25, 53, 110, 143, 389, 445, 465, 587, 993, 995, 1883, 1900,
                 3306, 5432, 5672, 6379, 8883, 9092, 11211, 27017}
NON_WEB_IMAGES = {"mariadb", "mysql", "postgres", "postgresql", "redis", "valkey", "mongo", "mongodb",
                  "memcached", "mosquitto", "eclipse-mosquitto", "rabbitmq", "elasticsearch", "clickhouse-server"}

ICON_MAX_BYTES = 1_000_000
LIST_CACHE_SECONDS = 5
HA_CACHE_SECONDS = 20


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


# --------------------------------------------------------------------------
# Docker


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float = 5):
        super().__init__("localhost", timeout=timeout)
        self.unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.unix_path)
        self.sock = sock


def list_containers(sock_path: str) -> list[dict]:
    """GET /containers/json?all=1, the only Docker call home-dash makes."""
    conn = UnixHTTPConnection(sock_path)
    try:
        conn.request("GET", "/containers/json?all=1")
        resp = conn.getresponse()
        body = resp.read()
        if resp.status != 200:
            raise RuntimeError(f"Docker answered {resp.status}: {body[:200]!r}")
        return json.loads(body)
    finally:
        conn.close()


# --------------------------------------------------------------------------
# WebUI link resolution

_PORT_RE = re.compile(r"\[PORT:(\d+)\]", re.IGNORECASE)
_IP_RE = re.compile(r"\[IP\]", re.IGNORECASE)


def request_host(host_header: str) -> str:
    """The host name the browser used, without its port ("tower:80" -> "tower")."""
    host = (host_header or "").strip()
    if not host:
        return "localhost"
    if host.startswith("["):  # IPv6 literal, keep the brackets
        return host.split("]")[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def container_ip(container: dict) -> str:
    """The container's own address on a custom network such as br0 (macvlan)."""
    mode = (container.get("HostConfig") or {}).get("NetworkMode", "")
    if mode in ("", "bridge", "host", "default", "none") or mode.startswith("container:"):
        return ""
    networks = (container.get("NetworkSettings") or {}).get("Networks") or {}
    net = networks.get(mode) or {}
    return net.get("IPAddress") or ""


def published_port(container: dict, private: int) -> int | None:
    for p in container.get("Ports") or []:
        if p.get("PrivatePort") == private and p.get("PublicPort"):
            return int(p["PublicPort"])
    return None


def resolve_webui(template: str, container: dict, host: str) -> str:
    """Turn Unraid's http://[IP]:[PORT:8080]/ into a real link.

    [PORT:n] becomes the host port published for container port n. If the
    port isn't published (host network, or a custom network such as br0
    where the container has its own address), n is used as is.
    [IP] becomes the host name the browser used, or the container's own
    address when it sits on a custom network without published ports.
    """
    ports_published = False

    def port_sub(m: re.Match) -> str:
        nonlocal ports_published
        private = int(m.group(1))
        public = published_port(container, private)
        if public is not None:
            ports_published = True
            return str(public)
        return str(private)

    url = _PORT_RE.sub(port_sub, template.strip())
    ip = host
    own_ip = container_ip(container)
    if own_ip and not ports_published:
        ip = own_ip
    return _IP_RE.sub(ip, url)


# --------------------------------------------------------------------------
# Apps


def container_name(container: dict) -> str:
    names = container.get("Names") or []
    return names[0].lstrip("/") if names else container.get("Id", "")[:12]


def is_self(container: dict) -> bool:
    """Docker sets the hostname to the short container id by default."""
    hostname = socket.gethostname()
    return bool(hostname) and container.get("Id", "").startswith(hostname)


def image_names(container: dict) -> list[str]:
    """Short names from the image, "lscr.io/linuxserver/grafana:12" -> ["grafana"]."""
    image = (container.get("Image") or "").lower()
    image = image.split("@", 1)[0]
    last = image.rsplit("/", 1)[-1]
    base = last.split(":", 1)[0]
    names = [base]
    for suffix in ("-oss", "-enterprise", "-server", "-docker"):
        if base.endswith(suffix):
            names.append(base[: -len(suffix)])
    return [n for n in names if n]


def guess_webui(container: dict) -> str:
    """For containers without an Unraid WebUI label (docker compose, docker run):
    the lowest published TCP port that isn't a known non-web port, unless the
    image is a database or broker."""
    if any(n in NON_WEB_IMAGES for n in image_names(container)):
        return ""
    ports = sorted(
        {int(p["PublicPort"]) for p in container.get("Ports") or []
         if p.get("PublicPort") and p.get("Type", "tcp") == "tcp" and int(p["PublicPort"]) not in NON_WEB_PORTS}
    )
    if not ports:
        return ""
    scheme = "https" if ports[0] in (443, 8443) else "http"
    return f"{scheme}://[IP]:{ports[0]}/"


def build_apps(containers: list[dict], host: str, hidden: set[str]) -> list[dict]:
    apps = []
    for c in containers:
        labels = c.get("Labels") or {}
        template = labels.get(WEBUI_LABEL, "").strip() or guess_webui(c)
        if not template:
            continue
        name = container_name(c)
        if name.lower() in hidden or labels.get(HIDE_LABEL, "").lower() in ("true", "1", "yes"):
            continue
        if is_self(c):
            continue
        url = resolve_webui(template, c, host)
        if not url.lower().startswith(("http://", "https://")):
            continue
        apps.append(
            {
                "name": labels.get(NAME_LABEL) or name,
                "description": labels.get(DESC_LABEL, ""),
                "url": url,
                "icon": f"/icon/{urllib.parse.quote(name)}",
                "running": c.get("State") == "running",
            }
        )
    return apps


def parse_links(text: str) -> list[dict]:
    """LINKS variable: "Name=URL; Name=URL". Split on the first = only."""
    out = []
    for part in text.split(";"):
        name, sep, url = part.partition("=")
        if sep and name.strip() and url.strip():
            out.append({"name": name.strip(), "url": url.strip(), "icon": "", "description": ""})
    return out


def extra_links(data_dir: str, unraid_url: str, host: str, links_env: str = "") -> list[dict]:
    """The Unraid tile, the LINKS variable and the optional links.json in appdata."""
    links = []
    if unraid_url:
        links.append({"name": "Unraid", "url": unraid_url, "icon": "/unraid.svg", "description": ""})
    links.extend(parse_links(links_env))
    path = os.path.join(data_dir, "links.json")
    if os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as f:
                for item in json.load(f):
                    if isinstance(item, dict) and item.get("name") and item.get("url"):
                        links.append(
                            {
                                "name": str(item["name"]),
                                "url": str(item["url"]),
                                "icon": str(item.get("icon", "")),
                                "description": str(item.get("description", "")),
                            }
                        )
        except (OSError, ValueError) as e:
            print(f"links.json ignored: {e}", file=sys.stderr)
    out = []
    for link in links:
        url = _IP_RE.sub(host, link["url"])
        if not url.lower().startswith(("http://", "https://")):
            continue
        icon = link["icon"]
        if icon and not icon.startswith(("/", "https://", "http://")):
            icon = ""
        out.append({**link, "url": url, "icon": icon, "running": True})
    return out


def url_port(url: str) -> int | None:
    try:
        return urllib.parse.urlsplit(url).port
    except ValueError:
        return None


def borrow_icons(links: list[dict], apps: list[dict]) -> None:
    """A link with no icon takes the icon of the app on the same port.

    So http://10.69.69.69:3000/d/home-weather/ gets Grafana's icon.
    """
    by_port = {}
    for a in apps:
        port = url_port(a["url"])
        if port and a.get("icon"):
            by_port.setdefault(port, a)
    for link in links:
        port = url_port(link["url"])
        if not link["icon"] and port in by_port:
            link["icon"] = by_port[port]["icon"]
            if not link["description"]:
                link["description"] = by_port[port]["name"]


def sort_apps(apps: list[dict]) -> list[dict]:
    return sorted(apps, key=lambda a: (not a["running"], a["name"].lower()))


# --------------------------------------------------------------------------
# Home Assistant readings (optional)


def parse_sensors(text: str) -> list[tuple[str, str]]:
    """HA_SENSORS: "sensor.a, Outside=sensor.b". Returns (label or "", entity_id)."""
    out = []
    for part in text.split(","):
        label, sep, entity = part.partition("=")
        if not sep:
            label, entity = "", label
        entity = entity.strip()
        if re.fullmatch(r"[a-z_]+\.[a-z0-9_]+", entity):
            out.append((label.strip(), entity))
    return out


def format_reading(state: str, unit: str) -> tuple[str, str]:
    """Value and unit to show: numbers rounded, watts over 1000 shown in kW."""
    try:
        v = float(state)
    except (TypeError, ValueError):
        return state, unit
    if unit == "W" and abs(v) >= 1000:
        v, unit = v / 1000, "kW"
    if unit in ("kW", "kWh") or abs(v) < 10:
        text = f"{v:.1f}"
    else:
        text = f"{v:.0f}"
    if text in ("-0", "-0.0"):
        text = text[1:]
    return text.replace("-", "\u2212"), unit  # a real minus sign reads better than a hyphen


class HomeAssistant:
    def __init__(self, url: str, token: str, sensors: list[tuple[str, str]]):
        self.url = url.rstrip("/")
        self.token = token
        self.sensors = sensors
        self._cache: tuple[float, list[dict]] = (0.0, [])
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token and self.sensors)

    def fetch(self, entity: str) -> dict:
        req = urllib.request.Request(
            f"{self.url}/api/states/{entity}",
            headers={"Authorization": f"Bearer {self.token}", "User-Agent": "home-dash"},
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            return json.loads(resp.read(100_000))

    def readings(self) -> list[dict]:
        if not self.enabled:
            return []
        with self._lock:
            ts, data = self._cache
            if time.monotonic() - ts < HA_CACHE_SECONDS:
                return data
            out = []
            for label, entity in self.sensors:
                try:
                    st = self.fetch(entity)
                    attrs = st.get("attributes") or {}
                    ok = st.get("state") not in (None, "unknown", "unavailable")
                    value, unit = format_reading(st.get("state"), attrs.get("unit_of_measurement", ""))
                    out.append({"label": label or attrs.get("friendly_name") or entity,
                                "value": value if ok else "–", "unit": unit if ok else ""})
                except Exception as e:  # noqa: BLE001 - one bad sensor shouldn't break the page
                    print(f"Home Assistant {entity}: {e}", file=sys.stderr)
                    out.append({"label": label or entity, "value": "–", "unit": ""})
            self._cache = (time.monotonic(), out)
            return out


# --------------------------------------------------------------------------
# Icons, fetched once from the label's URL and cached in appdata


class IconCache:
    def __init__(self, directory: str):
        self.directory = directory
        self.lock = threading.Lock()
        self.misses: dict[str, float] = {}
        self.memory: dict[str, tuple[bytes, str]] = {}
        self.disk_ok = True

    def first(self, urls: list[str]) -> tuple[bytes, str] | None:
        for url in urls:
            got = self.get(url)
            if got:
                return got
        return None

    def explain(self, urls: list[str]) -> str:
        """What /icon/<name>?debug shows: each place tried and what happened."""
        lines = []
        for url in urls:
            self.misses.pop(url, None)
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "home-dash"})
                with urllib.request.urlopen(req, timeout=3) as resp:
                    data = resp.read(ICON_MAX_BYTES + 1)
                kind = sniff_image_type(data) or "not an image"
                lines.append(f"OK    {url}  ({len(data)} bytes, {kind})")
            except Exception as e:  # noqa: BLE001
                lines.append(f"FAIL  {url}  ({e})")
        return "\n".join(lines) or "No icon sources: is the name exactly the container's name?"

    def get(self, url: str) -> tuple[bytes, str] | None:
        if not url.lower().startswith(("http://", "https://")):
            return None
        if url in self.memory:
            return self.memory[url]
        if time.monotonic() - self.misses.get(url, -1e9) < ICON_MISS_SECONDS:
            return None
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        path = os.path.join(self.directory, key)
        if os.path.isfile(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
                return data, sniff_image_type(data)
            except OSError:
                pass
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "home-dash"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                data = resp.read(ICON_MAX_BYTES + 1)
        except Exception as e:  # noqa: BLE001 - any failure means no icon
            if not url.startswith(ICON_SET.split("{", 1)[0]):  # misses in the icon set are normal
                print(f"icon fetch failed for {url}: {e}", file=sys.stderr)
            self.misses[url] = time.monotonic()
            return None
        kind = sniff_image_type(data)
        if len(data) > ICON_MAX_BYTES or not kind:
            print(f"icon at {url} is not a PNG, JPEG, GIF, WebP, ICO or SVG under 1 MB", file=sys.stderr)
            self.misses[url] = time.monotonic()
            return None
        with self.lock:
            self.memory[url] = (data, kind)
            if self.disk_ok:
                try:
                    os.makedirs(self.directory, exist_ok=True)
                    tmp = path + ".tmp"
                    with open(tmp, "wb") as f:
                        f.write(data)
                    os.replace(tmp, path)
                except OSError as e:
                    # Icons still work, kept in memory; they are fetched again after a restart.
                    self.disk_ok = False
                    print(f"icon cache folder not writable ({e}); keeping icons in memory", file=sys.stderr)
        return data, kind


def default_gateway() -> str:
    """The Docker host as seen from inside this container (172.17.0.1 on the default bridge)."""
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                fields = line.split()
                if len(fields) > 2 and fields[1] == "00000000":
                    return socket.inet_ntoa(bytes.fromhex(fields[2])[::-1])
    except (OSError, ValueError):
        pass
    return ""


def container_ips(container: dict) -> list[str]:
    networks = (container.get("NetworkSettings") or {}).get("Networks") or {}
    return [n["IPAddress"] for n in networks.values() if n and n.get("IPAddress")]


LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[ip]", "0.0.0.0", "::1"}


def internal_urls(url: str, container: dict, gateway: str) -> list[str]:
    """Ways for home-dash to reach a link to a container's own server from inside
    its own container, where 127.0.0.1 and localhost are home-dash itself.

    In order: the container's own address and private port (same Docker
    network), then the published port through the Docker host (the gateway),
    which works across networks and for host networking."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        return [url]
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return [url]
    port = port or (443 if parts.scheme == "https" else 80)
    published = {p.get("PublicPort"): p.get("PrivatePort") for p in container.get("Ports") or [] if p.get("PublicPort")}
    ips = container_ips(container)
    netlocs = []
    if port in published:
        netlocs += [f"{ip}:{published[port]}" for ip in ips]
        if gateway:
            netlocs.append(f"{gateway}:{port}")
    elif not published:
        netlocs += [f"{ip}:{port}" for ip in ips]  # br0 and networks where the app has its own address
        if gateway:
            netlocs.append(f"{gateway}:{port}")  # host networking
    if not netlocs:
        return [url]
    return [urllib.parse.urlunsplit((parts.scheme, n, parts.path, parts.query, parts.fragment)) for n in netlocs]


def icon_candidates(container: dict, host: str = "", gateway: str = "") -> list[str]:
    """Where to look for a container's icon, in order: the home-dash.icon label,
    Unraid's icon label, the selfh.st icon set by image name and container name,
    then the app's own apple-touch-icon.png.

    Icon URLs that point at the server itself (127.0.0.1, localhost, [IP], or
    the name the browser used, like tower) are fetched from the app directly."""
    labels = container.get("Labels") or {}
    local_hosts = LOOPBACK_HOSTS | ({host.lower()} if host else set())
    urls = []
    for raw in (labels.get(ICON_LABEL_OVERRIDE, ""), labels.get(ICON_LABEL, "")):
        raw = _PORT_RE.sub(lambda m: m.group(1), raw.strip())
        if not raw:
            continue
        try:
            h = (urllib.parse.urlsplit(_IP_RE.sub("[ip]", raw)).hostname or "").lower()
        except ValueError:
            continue
        if h in local_hosts or "[ip]" in raw.lower():
            urls.extend(internal_urls(_IP_RE.sub(host or "localhost", raw), container, gateway))
        else:
            urls.append(raw)
    for n in image_names(container) + [container_name(container).lower()]:
        slug = re.sub(r"[^a-z0-9]+", "-", n.lower()).strip("-")
        if slug:
            urls.append(ICON_SET.format(slug))
    template = labels.get(WEBUI_LABEL, "").strip() or guess_webui(container)
    if template:
        app_url = resolve_webui(template, container, host or "localhost")
        parts = urllib.parse.urlsplit(app_url)
        root = urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/apple-touch-icon.png", "", ""))
        urls.extend(internal_urls(root, container, gateway))
    out = []
    for u in urls:
        if u and u not in out:
            out.append(u)
    return out


def sniff_image_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    head = data[:1000].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "image/svg+xml"  # served with a CSP sandbox so any script in it can't run
    return ""


# --------------------------------------------------------------------------
# Web server


class App:
    def __init__(self):
        self.sock_path = env("DOCKER_SOCK", "/var/run/docker.sock")
        self.data_dir = env("DATA_DIR", "/config")
        self.title = env("TITLE", "Home")
        self.unraid_url = env("UNRAID_URL")
        self.hidden = {h.strip().lower() for h in env("HIDE").split(",") if h.strip()}
        self.links_env = env("LINKS")
        self.gateway = default_gateway()
        self.ha = HomeAssistant(env("HA_URL"), env("HA_TOKEN"), parse_sensors(env("HA_SENSORS")))
        self.icons = IconCache(os.path.join(self.data_dir, "icons"))
        self._cache: tuple[float, list[dict]] = (0.0, [])
        self._lock = threading.Lock()

    def containers(self) -> list[dict]:
        with self._lock:
            ts, data = self._cache
            if time.monotonic() - ts < LIST_CACHE_SECONDS:
                return data
            data = list_containers(self.sock_path)
            self._cache = (time.monotonic(), data)
            return data

    def apps(self, host: str) -> dict:
        error = ""
        try:
            apps = build_apps(self.containers(), host, self.hidden)
        except Exception as e:  # noqa: BLE001 - show the page with the error
            apps = []
            error = f"Can't read Docker: {e}"
            print(error, file=sys.stderr)
        links = extra_links(self.data_dir, self.unraid_url, host, self.links_env)
        borrow_icons(links, apps)
        return {
            "title": self.title,
            "apps": sort_apps(apps + links),
            "readings": self.ha.readings(),
            "error": error,
        }

    def icon_urls_for(self, name: str, host: str) -> list[str]:
        for c in self.containers():
            if container_name(c) == name:
                return icon_candidates(c, host, self.gateway)
        return []


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "home-dash"

        def log_message(self, fmt, *args):  # quiet: one line per error only
            pass

        def send(self, status: int, body: bytes, ctype: str, cache: str = "no-store"):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            if ctype == "image/svg+xml":
                self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            host = request_host(self.headers.get("Host", ""))
            if path == "/":
                body = PAGE.replace("{{TITLE}}", html.escape(app.title)).encode()
                self.send(200, body, "text/html; charset=utf-8")
            elif path == "/api/apps":
                self.send(200, json.dumps(app.apps(host)).encode(), "application/json")
            elif path == "/unraid.svg":
                self.send(200, UNRAID_SVG.encode(), "image/svg+xml", "public, max-age=86400")
            elif path.startswith("/icon/"):
                name = urllib.parse.unquote(path[len("/icon/") :])
                try:
                    urls = app.icon_urls_for(name, host)
                except Exception:  # noqa: BLE001
                    urls = []
                if "debug" in urllib.parse.urlparse(self.path).query:
                    gw = app.gateway or "none"
                    text = f"home-dash icon sources for {name!r} (Docker host seen as {gw}):\n\n" + app.icons.explain(urls)
                    self.send(200, text.encode(), "text/plain; charset=utf-8")
                    return
                got = app.icons.first(urls)
                if got:
                    self.send(200, got[0], got[1], "public, max-age=86400")
                else:
                    self.send(404, b"no icon", "text/plain")
            elif path == "/healthz":
                self.send(200, b"ok", "text/plain")
            else:
                self.send(404, b"not found", "text/plain")

    return Handler


UNRAID_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<rect width="64" height="64" rx="14" fill="#f15a2c"/>
<g fill="#fff"><rect x="14" y="22" width="6" height="20" rx="2"/><rect x="24" y="16" width="6" height="32" rx="2"/>
<rect x="34" y="16" width="6" height="32" rx="2"/><rect x="44" y="22" width="6" height="20" rx="2"/></g></svg>"""


PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
  :root {
    color-scheme: light dark;
    --bg: #f4f5f7; --fg: #1c1e21; --muted: #6b7280; --tile: #ffffff;
    --tile-hover: #eef2ff; --border: #e5e7eb; --accent: #4f46e5;
  }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #111318; --fg: #e8eaed; --muted: #9aa0a6; --tile: #1c1f26;
            --tile-hover: #262a35; --border: #2c303a; --accent: #8b8cf6; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; font: 16px/1.4 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
         background: var(--bg); color: var(--fg); }
  main { max-width: 1100px; margin: 0 auto; padding: 32px 20px 48px; }
  header { display: flex; flex-wrap: wrap; gap: 16px; align-items: center;
           justify-content: space-between; margin-bottom: 28px; }
  h1 { margin: 0; font-size: 28px; font-weight: 650; }
  #search { flex: 1 1 260px; max-width: 420px; padding: 12px 16px; font-size: 17px;
            border-radius: 12px; border: 1px solid var(--border); background: var(--tile);
            color: var(--fg); outline: none; }
  #search:focus { border-color: var(--accent); }
  #grid { display: grid; gap: 16px; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); }
  a.tile { display: flex; flex-direction: column; align-items: center; gap: 12px;
           padding: 22px 12px 18px; border-radius: 16px; background: var(--tile);
           border: 1px solid var(--border); color: inherit; text-decoration: none;
           text-align: center; transition: background .12s, transform .12s; position: relative; }
  a.tile:hover, a.tile:focus-visible { background: var(--tile-hover); transform: translateY(-2px);
           outline: none; border-color: var(--accent); }
  .icon { width: 64px; height: 64px; border-radius: 14px; object-fit: contain; }
  .letter { display: grid; place-items: center; font-size: 30px; font-weight: 700; color: #fff; }
  .name { font-weight: 600; font-size: 16px; word-break: break-word; }
  .desc { color: var(--muted); font-size: 13px; margin-top: -6px; }
  a.tile.stopped { opacity: .45; filter: grayscale(1); }
  .badge { position: absolute; top: 8px; right: 8px; font-size: 11px; padding: 2px 7px;
           border-radius: 999px; background: var(--border); color: var(--muted); }
  #readings { display: flex; flex-wrap: wrap; gap: 16px; margin-bottom: 24px; }
  #readings:empty { display: none; }
  .reading { flex: 1 1 140px; max-width: 240px; padding: 14px 20px; border-radius: 16px; background: var(--tile);
             border: 1px solid var(--border); }
  .reading .label { color: var(--muted); font-size: 14px; }
  .reading .value { font-size: 32px; font-weight: 650; line-height: 1.2; font-variant-numeric: tabular-nums; }
  .reading .unit { font-size: 18px; font-weight: 500; color: var(--muted); margin-left: 4px; }
  #msg { color: var(--muted); margin-top: 24px; }
  #msg.error { color: #dc2626; }
</style>
</head>
<body>
<main>
  <header>
    <h1>{{TITLE}}</h1>
    <input id="search" type="search" placeholder="Search apps, then Enter" autocomplete="off" autofocus>
  </header>
  <div id="readings"></div>
  <div id="grid"></div>
  <p id="msg"></p>
</main>
<script>
const grid = document.getElementById("grid");
const search = document.getElementById("search");
const msg = document.getElementById("msg");
const readingsEl = document.getElementById("readings");
const COLORS = ["#4f46e5", "#0891b2", "#059669", "#d97706", "#dc2626", "#7c3aed", "#db2777", "#2563eb"];
let apps = [];

function letterIcon(name) {
  const div = document.createElement("div");
  div.className = "icon letter";
  let h = 0;
  for (const ch of name) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  div.style.background = COLORS[h % COLORS.length];
  div.textContent = (name.trim()[0] || "?").toUpperCase();
  return div;
}

function tile(app) {
  const a = document.createElement("a");
  a.className = "tile" + (app.running ? "" : " stopped");
  a.href = app.url;
  a.target = "_blank";
  a.rel = "noopener";
  if (app.icon) {
    const img = document.createElement("img");
    img.className = "icon";
    img.alt = "";
    img.src = app.icon;
    img.addEventListener("error", () => img.replaceWith(letterIcon(app.name)));
    a.append(img);
  } else {
    a.append(letterIcon(app.name));
  }
  const name = document.createElement("div");
  name.className = "name";
  name.textContent = app.name;
  a.append(name);
  if (app.description) {
    const d = document.createElement("div");
    d.className = "desc";
    d.textContent = app.description;
    a.append(d);
  }
  if (!app.running) {
    const b = document.createElement("span");
    b.className = "badge";
    b.textContent = "stopped";
    a.append(b);
  }
  return a;
}

function renderReadings(list) {
  readingsEl.replaceChildren(...(list || []).map(r => {
    const div = document.createElement("div");
    div.className = "reading";
    const label = document.createElement("div");
    label.className = "label";
    label.textContent = r.label;
    const value = document.createElement("div");
    value.className = "value";
    value.textContent = r.value;
    if (r.unit) {
      const unit = document.createElement("span");
      unit.className = "unit";
      unit.textContent = r.unit;
      value.append(unit);
    }
    div.append(label, value);
    return div;
  }));
}

function visible() {
  const q = search.value.trim().toLowerCase();
  if (!q) return apps;
  return apps.filter(a => (a.name + " " + (a.description || "")).toLowerCase().includes(q));
}

function render() {
  const list = visible();
  grid.replaceChildren(...list.map(tile));
  if (!msg.classList.contains("error")) {
    msg.textContent = apps.length && !list.length ? "No app matches." : "";
  }
}

async function load() {
  try {
    const r = await fetch("/api/apps", { cache: "no-store" });
    const data = await r.json();
    apps = data.apps;
    renderReadings(data.readings);
    msg.className = data.error ? "error" : "";
    msg.textContent = data.error || (apps.length ? "" : "No apps found yet.");
  } catch (e) {
    msg.className = "error";
    msg.textContent = "Can't reach home-dash.";
  }
  render();
}

search.addEventListener("input", render);
search.addEventListener("keydown", e => {
  if (e.key === "Enter") {
    const first = visible()[0];
    if (first) window.open(first.url, "_blank", "noopener");
  } else if (e.key === "Escape") {
    search.value = "";
    render();
  }
});
load();
setInterval(load, 30000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
</script>
</body>
</html>
"""


def main():
    port = int(env("PORT", "8080"))
    app = App()
    server = ThreadingHTTPServer(("", port), make_handler(app))
    print(f"home-dash listening on port {port}, Docker socket {app.sock_path}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
