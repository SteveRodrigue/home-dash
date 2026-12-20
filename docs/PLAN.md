# home-dash: plan

2026-12-20 · Decided: a small custom Docker app on the Unraid server.

## Goal

Everyone in the house types `tower/` in any browser and gets one page with a tile for every app on the server: Unraid, deedoop, Jellyfin, Grafana, CineSeats, and whatever gets installed next, with no editing.

## Decisions

- **Custom app**, not Homepage or Homarr, because only a custom app can pick up new containers with zero setup (see "Options considered" at the end).
- **Port 80 on the server**, so `http://tower/` opens it. The Unraid web UI moves to another port and becomes a tile.
- **No Pi-hole, no custom DNS, no reverse proxy.**
- **Everyone sees everything.** No admin section, no login on home-dash: the admin apps already have their own passwords.
- **As simple as possible:** one container, no database, no config needed to start.

## How it finds apps

Every container installed from an Unraid template carries labels Unraid writes itself:

- `net.unraid.docker.webui`, for example `http://[IP]:[PORT:8080]/` (deedoop)
- `net.unraid.docker.icon`, the icon URL

home-dash reads the Docker socket (mounted read-only), lists all containers and shows a tile for each one with a WebUI label:

- **Name:** the container name, as Unraid shows it.
- **Link:** `[IP]` becomes the host name the browser used (so `tower` stays `tower`); `[PORT:8080]` becomes the host port mapped to container port 8080 (or 8080 itself for host or custom networks).
- **Icon:** the Unraid icon, cached in appdata so the page works even if the internet is down.
- **State:** running apps are normal tiles; stopped ones stay visible but greyed out with "stopped", so the family knows it's down rather than missing.

A new container shows up on the next page load (the page also refreshes itself every minute). Nothing to restart.

## Small extras (all optional)

- **Hide a container** that has a WebUI nobody opens: add the label `home-dash.hide=true` in its template, or list it in the `HIDE` variable.
- **Rename or describe a tile:** labels `home-dash.name` and `home-dash.description`.
- **Unraid itself:** the `UNRAID_URL` variable (for example `http://tower:81`) adds the Unraid tile.
- **Links that aren't containers** (router, Home Assistant, printer): an optional `links.json` in appdata. No file, no extra tiles.

## Added after the first build

- Extra links from the `LINKS` variable (Home Weather and Home History Grafana dashboards), with the icon of the app on the same port.
- Readings from Home Assistant at the top: outdoor temperature (`sensor.outdoor_blainville_temp`) and electricity now (`sensor.meter00_power`), through a dedicated long-lived token that never reaches the browser.

## The page

- Grid of big tiles with icon and name, sorted A to Z, works on phones, tablets, TVs.
- Search box focused on load: type a few letters, Enter opens the first match.
- Follows the device's light or dark mode.
- Opens apps in a new tab.

## How it's built

Home use only, so kept hobby-sized:

- **One Python file, standard library only** (same language as deedoop, zero third-party packages). It serves the page and a small JSON endpoint and only ever calls Docker's read-only "list containers" API, never starts, stops or changes anything.
- **No image to build, no CI, no registry.** The container runs the official `python:3-alpine` image with the app folder mounted read-only. Updating means copying the new file and restarting the container.
- A couple of tests for the WebUI link handling, the only tricky part, runnable with plain `python -m unittest`.

Repo layout in `repos/home-dash`:

```
home_dash.py    the whole app (server, docker reader, link resolver, page)
test_home_dash.py
unraid/         home-dash.xml template, icon
docs/PLAN.md
README.md       install steps
```

## Install on the server (once)

1. Unraid: Settings, Management Access, set **HTTP port** to `81` (or any free port) and apply. The Unraid UI is now at `http://tower:81`.
2. Copy `home_dash.py` to `/mnt/user/appdata/home-dash/` (it's a normal share, so from Windows it's a drag and drop).
3. Copy `unraid/home-dash.xml` to the flash drive's `config/plugins/dockerMan/templates-user/`, then Docker, Add Container, pick "home-dash", Apply. It maps port `80`, the appdata folder, and the Docker socket read-only, with `UNRAID_URL=http://tower:81`.
4. Open `http://tower/`.

## Name resolution

Confirmed 2026-12-20: phones already open `tower/` directly, so no DNS work is needed.

## Security

- Docker socket mounted `:ro` and the app only reads the container list. It's a LAN-only page with no login.
- If you ever expose the server outside the house, home-dash should stay LAN-only.

## Steps

1. Write `home_dash.py`: Docker reader, link resolution, page (tiles, search, stopped state, dark mode).
2. Tests for link resolution from real Unraid label examples.
3. Unraid template and README with the install steps.
4. Run it locally against sample data and send screenshots for review.
5. You install it on the server; I adjust from what you see.

## Options considered

| | Homepage | Homarr | Custom (chosen) |
|---|---|---|---|
| New Docker appears on its own | No, needs `homepage.*` labels | No, manual add | Yes |
| Setup per app | 3 to 5 labels | A few clicks | None |
| Widgets and stats | Many | Many | None at first |
| Weight | Light | Heavy | Tiny |
| Who maintains the code | Upstream | Upstream | You (with me) |

Sources: [Homepage Docker docs](https://gethomepage.dev/configs/docker/), [Homarr Docker docs](https://homarr.dev/docs/integrations/docker/), deedoop's `unraid/deedoop.xml`.
