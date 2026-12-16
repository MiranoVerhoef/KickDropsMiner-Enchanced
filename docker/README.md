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
    image: ghcr.io/miranoverhoef/kickdropsminer-enchanced:latest   # or pin a version, e.g. :2.5.0
    container_name: kickdropsminer
    restart: unless-stopped
    shm_size: 1gb            # Chrome needs more shared memory than Docker's 64 MB default
    ports:
      - "8080:8080"          # web interface
    environment:
      KDM_WEB_USER: admin             # user name for the web interface
      KDM_WEB_PASSWORD: change-me     # protects the web interface and the browser viewer
      TZ: Europe/Amsterdam            # your time zone, for drop start and end times
      # KDM_NOTIFY_URL: https://ntfy.sh/your-topic   # or a Discord webhook URL
      # KDM_LOW_BANDWIDTH: "0"        # let Settings choose the stream resolution (default 160p)
    volumes:
      - ./data:/data                  # your Kick login and settings; keep this folder private
```

The same file is in [`docker/docker-compose.yml`](docker-compose.yml).

```sh
docker compose up -d
```

Open `http://<server>:8080`, sign in with user name `admin` (or the one in `KDM_WEB_USER`)
and the password from `KDM_WEB_PASSWORD`.

## Adding a Kick account

1. Accounts → **Add account**.
2. Enter your Kick email or user name and password, and press **Sign in**.
3. If Kick asks for a code (authenticator app or email), enter it on the next screen.

Only if Kick shows a captcha does the page send you to the container's browser
(noVNC), with steps. It opens on the same address and port as the web interface,
at `/vnc/`, behind the same password; no extra port is needed.

The login is saved in `/data`, like the Windows app saves it in
`%LOCALAPPDATA%\KickDropsMiner`. Set `KDM_VNC=0` to turn the container's browser
viewer off.

## What is saved, and what isn't

- **Your Kick email, password and 2FA code are never saved.** The sign-in form types them straight into Kick's own sign-in page in the container's browser. They are not written to disk or to the log, and that browser is closed and its profile deleted after signing in.
- **Only Kick's login cookie is saved** (the session token), in `/data/cookies`, so the miner can watch as you. Your own browser keeps the same thing when you stay signed in; the Windows app does the same.
- **Treat `/data` like a password.** Anyone with that token can use your Kick account until it expires. Keep the folder private, set `KDM_WEB_PASSWORD`, and don't expose port 8080 to the internet without a proxy that requires a login.
- **To revoke it:** remove the account on the Accounts page (deletes the file), or sign out of all devices in Kick's settings (makes the token invalid).
- The miner itself sends your data only to Kick, and notifications to your `KDM_NOTIFY_URL` if you set one. Chrome loads kick.com like any browser does, including the services Kick's site uses, and the matching chromedriver is downloaded from Google.

## Settings

| Variable | Default | What it does |
|---|---|---|
| `KDM_WEB_USER` | `admin` | User name for the web interface. |
| `KDM_WEB_PASSWORD` | empty | Password for the web interface and the browser viewer. **Set it**: without it anyone on your network can use your Kick accounts. |
| `KDM_NOTIFY_URL` | empty | Send notifications (case claimed, drop claimed, login needed) to an [ntfy](https://ntfy.sh) topic URL or a Discord webhook URL. |
| `KDM_LOW_BANDWIDTH` | `1` | Streams play at 160p, the lowest resolution Kick offers, to use the least bandwidth. `0` lets you choose the resolution in Settings. |
| `KDM_VNC` | `1` | `0` turns the browser viewer (at `/vnc/`) off. |
| `KDM_VNC_URL` | empty | Only for an unusual reverse proxy: a different address for the browser viewer link. Empty: `/vnc/` on the web interface's own address and port, which also works behind a normal reverse proxy. |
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
docker run -d --shm-size=1g -p 8080:8080 -e KDM_WEB_PASSWORD=change-me -v ./data:/data kickdropsminer
```
