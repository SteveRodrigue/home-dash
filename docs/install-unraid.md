# Install home-dash on Unraid

home-dash is not in Community Applications. You install it from the template in this repo. The repo and its image `ghcr.io/steverodrigue/home-dash` are public, so unlike deedoop the server needs no GitHub sign-in.

You need: Unraid 6.10 or later and a terminal on the server (the `>_` icon in the web UI, or SSH).

Step 1 is in the Unraid web UI, step 2 in the Unraid terminal, steps 3 to 5 in the Unraid web UI.

## 1. Move the Unraid web UI off port 80

home-dash takes port 80 so everyone can type `tower/`. Move Unraid's own web UI first:

1. **Settings** > **Management Access**.
2. **HTTP port**: `81`. (If you use another port, put the same one in **Unraid web UI** in step 4.)
3. Click **Apply**. The page reloads on `http://tower:81`.

## 2. Add the template (Unraid terminal)

Click the `>_` icon at the top right of the Unraid web UI and run:

```sh
wget -O /boot/config/plugins/dockerMan/templates-user/my-home-dash.xml \
  https://raw.githubusercontent.com/SteveRodrigue/home-dash/main/unraid/home-dash.xml
```

This is the only terminal command; you can close the terminal.

## 3. Create a Home Assistant token (optional)

For the outdoor temperature and electricity readings at the top of the page. Skip this step to leave them out.

1. In Home Assistant, click your name at the bottom left > **Security** tab.
2. **Long-lived access tokens** > **Create token**, name it `home-dash`.
3. Copy the token. Home Assistant shows it once.

## 4. Create the container

1. **Docker** tab > **Add Container**, then pick **home-dash** in the **Template** list.
2. Paste the token from step 3 in **Home Assistant token**.
3. Check the other settings in the table below; the defaults are set for this house.
4. Click **Apply**.

| Setting | Default | What it is |
|---|---|---|
| Web page port | `80` | Port of the page on the server. 80 means `tower/` works |
| Docker socket | `/var/run/docker.sock`, **Read Only** | How home-dash finds the apps. It only lists containers |
| Appdata | `/mnt/user/appdata/home-dash` → `/config` | Icon cache and the optional `links.json` |
| Unraid web UI | `http://[IP]:81` | Adds the Unraid tile. Match the port from step 1 |
| Page title | `Home` | Title at the top of the page |
| Extra links | Home Weather and Home History | Links that aren't containers, `Name=URL` separated by `;` |
| Home Assistant URL | `http://10.69.69.69:8123` | Where the readings come from |
| Home Assistant token | empty | From step 3. Stays on the server |
| Readings | Outside, Electricity now | `Label=entity_id` separated by `,` |
| Hide containers (advanced) | empty | Container names to leave off the page, like `mariadb,redis` |

## 5. Open http://tower/

Every container with a WebUI link shows up. New ones appear on their own at the next page load.

## Updating

Every change pushed to `main` builds a new image. In the **Docker** tab, home-dash shows **apply update** when one is ready (or click **Check for Updates**). Each image is also tagged `sha-<commit>`: to roll back, set **Repository** to `ghcr.io/steverodrigue/home-dash:sha-xxxxxxx` in the container settings.

## If something is wrong

| What you see | Fix |
|---|---|
| Apply fails with "port is already allocated" | The Unraid web UI is still on port 80: redo step 1 |
| `tower/` opens Unraid, not home-dash | Same: Unraid still has port 80 |
| "Can't read Docker" on the page | The Docker socket path is missing in the container settings: add it back, Read Only |
| An app is missing | Its container has no WebUI link. Edit it and fill **WebUI** (advanced view), or add it to **Extra links** |
| A tile you don't want | Add its container name to **Hide containers** |
| Readings show a dash | Wrong or expired token, or a wrong entity id. The container **Logs** say which |
