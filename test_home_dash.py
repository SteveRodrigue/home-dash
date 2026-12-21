import json
import os
import tempfile
import unittest

import home_dash as hd

WEBUI = "http://[IP]:[PORT:8080]/"


def container(name, webui=WEBUI, state="running", ports=None, mode="bridge", ip="", labels=None):
    lab = {hd.WEBUI_LABEL: webui} if webui else {}
    lab.update(labels or {})
    return {
        "Id": "abc123def456" + name,
        "Names": ["/" + name],
        "State": state,
        "Labels": lab,
        "Ports": ports or [],
        "HostConfig": {"NetworkMode": mode},
        "NetworkSettings": {"Networks": {mode: {"IPAddress": ip}}},
    }


class ResolveWebUI(unittest.TestCase):
    def test_bridge_published_port(self):
        c = container("deedoop", ports=[{"PrivatePort": 8080, "PublicPort": 8090, "Type": "tcp"}])
        self.assertEqual(hd.resolve_webui(WEBUI, c, "tower"), "http://tower:8090/")

    def test_same_port(self):
        c = container("jellyfin", "http://[IP]:[PORT:8096]/",
                      ports=[{"PrivatePort": 8096, "PublicPort": 8096}])
        self.assertEqual(hd.resolve_webui(c["Labels"][hd.WEBUI_LABEL], c, "tower"), "http://tower:8096/")

    def test_host_network_uses_container_port(self):
        c = container("plex", "http://[IP]:[PORT:32400]/web", mode="host")
        self.assertEqual(hd.resolve_webui(c["Labels"][hd.WEBUI_LABEL], c, "tower"), "http://tower:32400/web")

    def test_br0_uses_container_ip(self):
        c = container("pihole", "http://[IP]/admin", mode="br0", ip="192.168.1.50")
        self.assertEqual(hd.resolve_webui(c["Labels"][hd.WEBUI_LABEL], c, "tower"), "http://192.168.1.50/admin")

    def test_custom_bridge_with_published_port_uses_host(self):
        c = container("grafana", "http://[IP]:[PORT:3000]", mode="proxynet", ip="172.18.0.4",
                      ports=[{"PrivatePort": 3000, "PublicPort": 3000}])
        self.assertEqual(hd.resolve_webui(c["Labels"][hd.WEBUI_LABEL], c, "tower"), "http://tower:3000")

    def test_https_and_lowercase(self):
        c = container("x", "https://[ip]:[port:443]/", ports=[{"PrivatePort": 443, "PublicPort": 4443}])
        self.assertEqual(hd.resolve_webui(c["Labels"][hd.WEBUI_LABEL], c, "tower"), "https://tower:4443/")

    def test_fixed_url_untouched(self):
        c = container("x", "http://example.lan:9000/")
        self.assertEqual(hd.resolve_webui(c["Labels"][hd.WEBUI_LABEL], c, "tower"), "http://example.lan:9000/")


class RequestHost(unittest.TestCase):
    def test_strips_port(self):
        self.assertEqual(hd.request_host("tower:80"), "tower")
        self.assertEqual(hd.request_host("tower"), "tower")
        self.assertEqual(hd.request_host("192.168.1.10:8080"), "192.168.1.10")
        self.assertEqual(hd.request_host("[fe80::1]:80"), "[fe80::1]")
        self.assertEqual(hd.request_host(""), "localhost")


class BuildApps(unittest.TestCase):
    def test_filters_and_hides(self):
        cs = [
            container("deedoop", ports=[{"PrivatePort": 8080, "PublicPort": 8080}]),
            container("mariadb", webui=""),
            container("secret", labels={hd.HIDE_LABEL: "true"}),
            container("Hidden-By-Env"),
            container("jellyfin", state="exited", labels={hd.NAME_LABEL: "Movies"}),
            container("bad", webui="javascript:alert(1)"),
        ]
        apps = hd.build_apps(cs, "tower", {"hidden-by-env"})
        self.assertEqual([a["name"] for a in apps], ["deedoop", "Movies"])
        self.assertFalse(apps[1]["running"])

    def test_sort_running_first(self):
        apps = [{"name": "b", "running": False}, {"name": "C", "running": True}, {"name": "a", "running": True}]
        self.assertEqual([a["name"] for a in hd.sort_apps(apps)], ["a", "C", "b"])


class ExtraLinks(unittest.TestCase):
    def test_unraid_and_links_json(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "links.json"), "w") as f:
                json.dump([{"name": "Router", "url": "http://192.168.1.1"},
                           {"name": "Evil", "url": "javascript:x"},
                           {"name": "no url"}], f)
            links = hd.extra_links(d, "http://[IP]:81", "tower")
        self.assertEqual([(l["name"], l["url"]) for l in links],
                         [("Unraid", "http://tower:81"), ("Router", "http://192.168.1.1")])

    def test_no_links_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(hd.extra_links(d, "", "tower"), [])


class NoUnraidLabels(unittest.TestCase):
    def test_compose_grafana_found_by_port(self):
        c = container("grafana", webui="", ports=[{"PrivatePort": 3000, "PublicPort": 3000, "Type": "tcp"}])
        c["Image"] = "grafana/grafana-oss:12.1"
        apps = hd.build_apps([c], "tower", set())
        self.assertEqual(apps[0]["url"], "http://tower:3000/")
        self.assertEqual(apps[0]["icon"], "/icon/grafana")

    def test_databases_and_non_web_ports_skipped(self):
        db = container("mariadb", webui="", ports=[{"PrivatePort": 3306, "PublicPort": 3306, "Type": "tcp"}])
        db["Image"] = "lscr.io/linuxserver/mariadb:latest"
        mqtt = container("broker", webui="", ports=[{"PrivatePort": 1883, "PublicPort": 1883, "Type": "tcp"}])
        mqtt["Image"] = "someone/broker"
        udp = container("dns", webui="", ports=[{"PrivatePort": 5353, "PublicPort": 5353, "Type": "udp"}])
        self.assertEqual(hd.build_apps([db, mqtt, udp], "tower", set()), [])

    def test_icon_candidates(self):
        c = container("Grafana", labels={hd.ICON_LABEL: "https://x/icon.png"})
        c["Image"] = "grafana/grafana-oss:12.1"
        self.assertEqual(hd.icon_candidates(c, "tower")[:3], [
            "https://x/icon.png",
            hd.ICON_SET.format("grafana-oss"),
            hd.ICON_SET.format("grafana"),
        ])

    def test_localhost_icon_fetched_from_the_app(self):
        c = container("cineseats", webui="http://[IP]:[PORT:8000]/", ip="172.17.0.9",
                      ports=[{"PrivatePort": 8000, "PublicPort": 8765, "Type": "tcp"}],
                      labels={hd.ICON_LABEL: "http://127.0.0.1:8765/apple-touch-icon.png"})
        c["NetworkSettings"]["Networks"] = {"bridge": {"IPAddress": "172.17.0.9"}}
        urls = hd.icon_candidates(c, "tower", "172.17.0.1")
        self.assertEqual(urls[:2], ["http://172.17.0.9:8000/apple-touch-icon.png", "http://172.17.0.1:8765/apple-touch-icon.png"])
        # tower:8765 is rewritten the same way
        c["Labels"][hd.ICON_LABEL] = "http://tower:8765/apple-touch-icon.png"
        self.assertEqual(hd.icon_candidates(c, "tower", "172.17.0.1")[0], "http://172.17.0.9:8000/apple-touch-icon.png")

    def test_apple_touch_icon_fallback(self):
        c = container("myapp", webui="http://[IP]:[PORT:5000]/",
                      ports=[{"PrivatePort": 5000, "PublicPort": 5050, "Type": "tcp"}])
        c["NetworkSettings"]["Networks"] = {"bridge": {"IPAddress": "172.17.0.5"}}
        self.assertEqual(hd.icon_candidates(c, "tower", "172.17.0.1")[-2:],
                         ["http://172.17.0.5:5000/apple-touch-icon.png", "http://172.17.0.1:5050/apple-touch-icon.png"])

    def test_host_network_uses_gateway(self):
        c = container("hostapp", webui="http://[IP]:[PORT:8123]/", mode="host",
                      labels={hd.ICON_LABEL: "http://localhost:8123/icon.png"})
        c["NetworkSettings"]["Networks"] = {"host": {"IPAddress": ""}}
        self.assertEqual(hd.icon_candidates(c, "tower", "172.17.0.1")[0], "http://172.17.0.1:8123/icon.png")


class Links(unittest.TestCase):
    def test_parse_links(self):
        got = hd.parse_links("Home Weather=http://10.69.69.69:3000/d/home-weather/; Home History=http://x/?a=b ;bad; =http://y")
        self.assertEqual([(l["name"], l["url"]) for l in got],
                         [("Home Weather", "http://10.69.69.69:3000/d/home-weather/"), ("Home History", "http://x/?a=b")])

    def test_borrow_icon_by_port(self):
        apps = [{"name": "grafana", "url": "http://tower:3000/", "icon": "/icon/grafana"}]
        links = hd.parse_links("Home Weather=http://10.69.69.69:3000/d/home-weather/;Router=http://192.168.1.1")
        hd.borrow_icons(links, apps)
        self.assertEqual(links[0]["icon"], "/icon/grafana")
        self.assertEqual(links[0]["description"], "grafana")
        self.assertEqual(links[1]["icon"], "")


class Readings(unittest.TestCase):
    def test_parse_sensors(self):
        self.assertEqual(hd.parse_sensors("Outside=sensor.outdoor_blainville_temp, sensor.meter00_power,bad thing"),
                         [("Outside", "sensor.outdoor_blainville_temp"), ("", "sensor.meter00_power")])

    def test_format(self):
        self.assertEqual(hd.format_reading("-12.34", "°C"), ("\u221212", "°C"))
        self.assertEqual(hd.format_reading("-3.46", "°C"), ("\u22123.5", "°C"))
        self.assertEqual(hd.format_reading("4321", "W"), ("4.3", "kW"))
        self.assertEqual(hd.format_reading("850", "W"), ("850", "W"))
        self.assertEqual(hd.format_reading("-0.04", "°C"), ("0.0", "°C"))
        self.assertEqual(hd.format_reading("on", ""), ("on", ""))


if __name__ == "__main__":
    unittest.main()
