# home-dash

One landing page for every app on the Unraid server. Everyone types `tower/` in a browser and gets the outdoor temperature, the house's electricity use right now, and a tile for each app: Unraid, deedoop, Jellyfin, Grafana, CineSeats, and anything installed later.

It finds apps on its own. Every container installed from an Unraid template carries the WebUI link Unraid shows in its Docker tab (`net.unraid.docker.webui`) and an icon. home-dash reads those from the Docker socket, read-only, and shows a tile for each one. Install a new app and it's on the page at the next load. Stopped apps stay on the page, greyed out.

One Python file, standard library only, no database.

## Install (once)

1. **Move the Unraid web UI off port 80.** Settings, Management Access, **HTTP port**: `81` (or any free port), Apply. Unraid is now at `http://tower:81`.
2. **Add the template.** Copy [`unraid/home-dash.xml`](unraid/home-dash.xml) to the flash drive as `config/plugins/dockerMan/templates-user/my-home-dash.xml` (from Windows: `\\tower\flash\config\plugins\dockerMan\templates-user\`).
3. **Create the container.** Docker, Add Container, Template: **home-dash**. Check that the Unraid web UI variable matches the port from step 1, then Apply.
4. Open **http://tower/**.

## Updating

Every push to `main` builds a new image (`ghcr.io/steverodrigue/home-dash:latest`). In Unraid's Docker tab, click **apply update** on home-dash when it shows one, or Check for Updates. Each image is also tagged `sha-<commit>` to roll back.

## Options

| Setting | What it does |
|---|---|
| `UNRAID_URL` | Adds the Unraid tile. `[IP]` becomes the name typed in the browser. Default `http://[IP]:81`. |
| `TITLE` | Page title. Default `Home`. |
| `LINKS` | Links that aren't containers: `Home Weather=http://10.69.69.69:3000/d/home-weather/; Home History=http://10.69.69.69:3000/d/home-history/`. A link on the same port as an app borrows that app's icon. |
| `HA_URL`, `HA_TOKEN`, `HA_SENSORS` | Readings from Home Assistant at the top of the page, for example `Outside=sensor.outdoor_blainville_temp, Electricity now=sensor.meter00_power`. Make a long-lived token just for home-dash (your profile, Security). The token stays on the server; browsers only get the values. Refreshed every 30 seconds. |
| `HIDE` | Comma-separated container names to leave off, for example `mariadb,redis`. |
| label `home-dash.hide=true` | Same, set on the container itself (Unraid template, Add another Path/Port/Variable/Label). |
| label `home-dash.name` | Show a different name on the tile, for example `Movies` for Jellyfin. |
| label `home-dash.description` | A short line under the name. |
| `/config/links.json` | Same as `LINKS`, as a file, with optional icon and description. See [`links.example.json`](links.example.json). `[IP]` works here too. |

Containers without a WebUI link (databases and the like) never show up.

## How links are worked out

Unraid's WebUI looks like `http://[IP]:[PORT:8080]/`.

- `[PORT:8080]` becomes the server port mapped to the container's port 8080. On host networking, or a custom network such as `br0` where the container has its own address, 8080 is used as is.
- `[IP]` becomes the name the browser used (`tower`), or the container's own address on `br0`.

## Security

The Docker socket is mounted read-only and home-dash only calls Docker's "list containers". It never starts, stops or changes anything. The page has no login and is meant for the home network only; don't forward it to the internet. Icons are fetched once from each app's icon URL and cached in appdata. SVG icons are served with a sandbox policy so any script inside them can't run. An app with no icon, or one that can't be fetched, gets a coloured letter tile.

## Development

```
python -m unittest -v                                   # tests
DOCKER_SOCK=/var/run/docker.sock DATA_DIR=./data PORT=8080 python home_dash.py
```

See [docs/PLAN.md](docs/PLAN.md) for why it's built this way.
