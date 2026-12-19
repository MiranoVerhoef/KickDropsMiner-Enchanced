> [!NOTE]
> **Twitch support is coming soon.** That's why Kick Drop Miner is now called StreamDrop Miner: one app for drops on Kick and Twitch.

<div align="center">

<img src="docs/images/logo.svg" alt="" width="72" height="72" />

# StreamDrop Miner

**Collects Kick drops and reward cases for you, on your PC or on your server.**

<sub>Formerly Kick Drop Miner.</sub>

[![Latest release](https://img.shields.io/github/v/release/BlameTheDNS/StreamDropMiner?style=flat-square&label=release&color=ffb020&labelColor=1b1b1b)](https://github.com/BlameTheDNS/StreamDropMiner/releases/latest) [![Downloads](https://img.shields.io/github/downloads/BlameTheDNS/StreamDropMiner/total?style=flat-square&color=ffb020&labelColor=1b1b1b)](https://github.com/BlameTheDNS/StreamDropMiner/releases) [![Docker image](https://img.shields.io/badge/docker-ghcr.io-ffb020?style=flat-square&labelColor=1b1b1b)](https://github.com/BlameTheDNS/StreamDropMiner/pkgs/container/streamdropminer) ![Platforms](https://img.shields.io/badge/runs%20on-Windows%20%7C%20Docker-ffb020?style=flat-square&labelColor=1b1b1b)

[**Download for Windows**](https://github.com/BlameTheDNS/StreamDropMiner/releases/latest) &nbsp;·&nbsp; [**Run with Docker**](#docker) &nbsp;·&nbsp; [How it works](#how-it-works) &nbsp;·&nbsp; [FAQ](#faq)

</div>

<br />

<table>
<tr>
<td width="58%"><img src="docs/images/docker-main.png" alt="Main menu with two streams being watched" /></td>
<td>

### Watches for you

Add a drop and start the queue. StreamDrop Miner picks a live creator, switches when they go offline and moves on when the drop is done.

Every stream it watches shows up as a live card with its progress and time left. Several accounts can each watch their own stream at the same time.

</td>
</tr>
<tr>
<td>

### Every drop in one place

Browse all of Kick's drop campaigns: active, starting soon and ended. Add one with a click. A drop that hasn't started yet waits in the queue and begins on its own.

Drops for a whole game watch the most-viewed stream in that category.

</td>
<td width="58%"><img src="docs/images/docker-drops.png" alt="Browse drops page with campaign cards" /></td>
</tr>
<tr>
<td width="58%"><img src="docs/images/docker-rewards.png" alt="Rewards page with open cases and opened items" /></td>
<td>

### Reward cases, claimed

When there are no drops to watch, it fills Kick's daily, weekly and event reward cases and opens them as soon as they're ready.

The Rewards page shows what every case gave you, with rarity and picture, and how far each open case is.

</td>
</tr>
<tr>
<td>

### Sign in your way

On Windows, sign in to Kick in a normal Chrome window. In Docker, enter your email and password on the Accounts page; the container fills in Kick's form and asks for the code Kick emails you.

Your email, password and 2FA code are never saved. Only Kick's login cookie is kept, so the miner can watch as you; [what is saved, and what isn't](docker/README.md#what-is-saved-and-what-isnt).

</td>
<td width="58%"><img src="docs/images/docker-login.png" alt="Sign in to Kick form" /></td>
</tr>
</table>

### And also

- **Hidden player.**
- **Low bandwidth.** Streams play at 160p by default.
- **Notifications.** A Windows notification, or ntfy and Discord from Docker, when a drop or case is claimed or a login expires.
- **Runs in the background.** On Windows it lives in the system tray, can start with Windows and updates itself from GitHub.

## Install

<table>
<tr>
<th width="50%">Windows</th>
<th width="50%"><a id="docker"></a>Docker</th>
</tr>
<tr>
<td valign="top">

1. Download `StreamDropMiner_vX.Y.Z_Setup.exe` from the [latest release](https://github.com/BlameTheDNS/StreamDropMiner/releases/latest).
2. Run it. Google Chrome must be installed; Python is not needed.
3. Add your Kick account under **Accounts**, add drops under **Browse drops** and press **Start queue**.

Your data lives in `%LOCALAPPDATA%\KickDropsMiner`.

</td>
<td valign="top">

Download the example [`docker-compose.yml`](docker/docker-compose.yml) (every setting is explained in it), set `KDM_WEB_PASSWORD`, and start it:

```sh
docker compose up -d
```

Or with `docker run`:

```sh
docker run -d --name streamdropminer \
  --shm-size=1g \
  -p 8080:8080 \
  -e KDM_WEB_PASSWORD=change-me \
  -v ./data:/data \
  ghcr.io/blamethedns/streamdropminer:latest
```

Open `http://<server>:8080` and sign in as `admin`. Works on any x86-64 server or NAS, including Unraid. All options: [docker/README.md](docker/README.md).

</td>
</tr>
</table>

## How it works

StreamDrop Miner drives a real Google Chrome with your Kick login. Kick only counts watch time in a real browser, so the player is a normal Chrome window kept out of sight. In Docker it runs on a virtual screen inside the container.

The Windows app is a WinUI 3 front end; the engine behind both versions is the same Python backend, which uses Selenium and undetected-chromedriver.

<details>
<summary><b>Docker settings</b></summary>

<br />

| Variable | Default | What it does |
|---|---|---|
| `KDM_WEB_USER` | `admin` | User name for the web interface. |
| `KDM_WEB_PASSWORD` | empty | Password for the web interface and the browser viewer. Set it. |
| `KDM_NOTIFY_URL` | empty | ntfy topic URL or Discord webhook for notifications. |
| `KDM_LOW_BANDWIDTH` | `1` | `0` lets you choose the stream resolution. |
| `TZ` | UTC | Time zone for log times. |

More in [docker/README.md](docker/README.md).

</details>

<details>
<summary><b>Building from source</b></summary>

<br />

Requirements: Windows 10/11, Python 3.12, the .NET 8 SDK, Google Chrome, and Inno Setup 6 for the installer.

```powershell
pip install -r requirements.txt
python -B -m unittest discover -s tests
dotnet build winui/KickDropsMiner.WinUI/KickDropsMiner.WinUI.csproj -c Release -p:Platform=x64
./scripts/build-release.ps1 -Version X.Y.Z
```

The Docker image builds from the repository root with `docker build -f docker/Dockerfile .`. Tagging `vX.Y.Z` builds the installer and the image in CI and publishes the release.

</details>

## FAQ

<details>
<summary><b>The timer doesn't move</b></summary>

<br />

Check that the account shows **Signed in** and that the creator is really live; the timer pauses while Kick reports the channel offline.

</details>

<details>
<summary><b>Chrome doesn't start</b></summary>

<br />

Make sure Chrome is installed and up to date. On Windows you can pick a specific chromedriver under Settings. In Docker, keep `--shm-size=1g`.

</details>

<details>
<summary><b>Kick says "too many requests" when signing in</b></summary>

<br />

Wait 10–20 minutes between sign-ins. Each account keeps its own Chrome profile, so Kick sees the same browser every time.

</details>

<details>
<summary><b>The app is still running after I close it</b></summary>

<br />

That's the tray option. Exit from the tray icon, or turn off "Keep running in tray" in Settings.

</details>

<details>
<summary><b>Can I run it on a Raspberry Pi or Apple Silicon server?</b></summary>

<br />

Not yet: Google publishes no Chrome for ARM Linux, so the Docker image is x86-64 only.

</details>

<br />

<div align="center">

Based on the original Kick Drop Miner by [HyperBeats](https://github.com/HyperBeats). The Twitch part builds on [Twitch Channel Points Miner](https://github.com/mpforce1/Twitch-Channel-Points-Miner) (GPL-3.0). Not affiliated with Kick or Twitch.

Licensed under the [GNU GPL v3.0](LICENSE).

</div>
