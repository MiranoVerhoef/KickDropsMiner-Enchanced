# Kick Drop Miner for Docker

The same miner as the Windows app, for a server or NAS: it watches drops and
reward cases with your Kick accounts and is controlled from a web page.

It runs a real Google Chrome on a virtual screen inside the container. Kick
blocks headless Chrome, so this is the only way to watch on a machine without a
desktop; nobody can see that screen, so the window is hidden by nature.

## Quick start

```yaml
# docker-compose.yml
services:
  kickdropsminer:
    image: ghcr.io/miranoverhoef/kickdropsminer-enchanced:latest
    container_name: kickdropsminer
    restart: unless-stopped
    shm_size: 1gb
    ports:
      - "8080:8080"   # web interface
      - "6080:6080"   # browser viewer, only needed to sign in to Kick
    environment:
      KDM_WEB_USER: admin
      KDM_WEB_PASSWORD: change-me
      TZ: Europe/Amsterdam
    volumes:
      - ./data:/data
```

```sh
docker compose up -d
```

Open `http://<server>:8080`, sign in with user name `admin` (or the one in `KDM_WEB_USER`)
and the password from `KDM_WEB_PASSWORD`.

## Adding a Kick account

1. Accounts → **Add account**.
2. **Open the container's browser**: a new tab shows the container's screen
   (noVNC, port 6080). Enter the first 8 characters of `KDM_WEB_PASSWORD` if it
   asks (VNC passwords are limited to 8 characters).
3. Sign in to Kick in that browser, go back to the web interface and press **Done**.

The login is saved in `/data`, like the Windows app saves it in
`%LOCALAPPDATA%\KickDropsMiner`. After that, port 6080 is only needed to sign
in again; you can remove it from `ports` or set `KDM_VNC=0`.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `KDM_WEB_USER` | `admin` | User name for the web interface. |
| `KDM_WEB_PASSWORD` | empty | Password for the web interface and the browser viewer. **Set it**: without it anyone on your network can use your Kick accounts. |
| `KDM_NOTIFY_URL` | empty | Send notifications (case claimed, drop claimed, login needed) to an [ntfy](https://ntfy.sh) topic URL or a Discord webhook URL. |
| `KDM_LOW_BANDWIDTH` | `1` | Streams play at 160p, the lowest resolution Kick offers, to use the least bandwidth. `0` lets you choose the resolution in Settings. |
| `KDM_VNC` | `1` | `0` turns the browser viewer (port 6080) off. |
| `KDM_VNC_PORT` | `6080` | The port on your server that you mapped to the browser viewer (container port 6080), so the sign-in link points to it. Set it when you change the host port, for example `9092`. |
| `KDM_VNC_URL` | empty | Address of the browser viewer when it is behind a reverse proxy, for example `https://kdm.example.com/vnc/vnc.html?autoconnect=1&resize=scale`. Empty: same host, port 6080. |
| `KDM_WEB_PORT` | `8080` | Port of the web interface inside the container. |
| `KDM_SCREEN` | `1600x900x24` | Size of the virtual screen. |
| `TZ` | UTC | Time zone for log times. |

Everything else (auto-start, parallel accounts, reward cases, stream
resolution) is under Settings in the web interface and is saved in
`/data/config.json`.

## Resources

Each stream is one Chrome: count on 300–500 MB of memory per stream. One
account with drops and reward cases needs about 1 GB; parallel accounts need
that per account. Keep `shm_size: 1gb`, or Chrome pages crash.

## Notes

- **amd64 only.** Google publishes no Chrome for arm64 Linux (Raspberry Pi,
  Apple Silicon servers).
- **Use a home connection.** Kick's "please wait" check is stricter for data
  centre addresses; a server at home uses the same connection as your PC.
- **Updating:** `docker compose pull && docker compose up -d`. Progress is
  saved before the container stops.
- **Images:** `latest` follows releases, `edge` follows the main branch.

## Building it yourself

From the repository root:

```sh
docker build -f docker/Dockerfile -t kickdropsminer .
docker run -d --shm-size=1g -p 8080:8080 -p 6080:6080 -e KDM_WEB_PASSWORD=change-me -v ./data:/data kickdropsminer
```
