# Run Igris continuously on Linux

Run the Igris backend on an always-on Linux host under systemd. A spare PC can run Ollama locally. A VPS can keep watches and reminders active and use a separate inference host when it needs a model. The server runs jobs on the server itself. Laptop apps, Windows notifications, and speaker playback require a running desktop session on the laptop.

## No-cost cloud option

Oracle Cloud Always Free lists Ampere A1 instances with a combined allowance of 2 OCPUs and 12 GB of RAM. Capacity can be limited in your home region, and Oracle can reclaim idle free instances. Keep a backup of Igris data. Verify package support for Linux ARM64 before choosing A1, and use a model small enough for the available memory and CPU. See the [Always Free compute limits](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm#compute).

## Install the backend

Install Git, uv, Node.js 22.22 or later with npm 11.19 or later (below 13), a Rust toolchain for the native Python extension, and an inference engine. For a fresh Ubuntu or Debian host, install from the public `Master` branch.

```bash
sudo useradd --system --create-home --home-dir /opt/igris igris
sudo -u igris git clone --branch Master --origin igris \
  https://github.com/myself-dominator/Igris-The-Personal-Assistant.git /opt/igris/Igris
cd /opt/igris/Igris
sudo -u igris uv sync --locked --python 3.12 --extra server --extra voice --group desktop-native
sudo -u igris npm --prefix frontend ci
cd frontend
sudo -u igris npm run build -- --outDir ../src/igris/server/static
cd ..
```

Make sure the service user can run the installed uv and npm commands. For the Ollama example below, start Ollama and pull `qwen3.5:4b` on the inference host.

## Configure the service

The supplied unit requires `/etc/igris/env`. The following first-time setup command creates a root-only file and sets a fresh API key.

```bash
sudo install -d -m 0750 /etc/igris
sudo sh -c 'umask 077; test ! -e /etc/igris/env && printf "IGRIS_API_KEY=%s\n" "$(openssl rand -hex 32)" > /etc/igris/env'
sudo install -m 0644 deploy/systemd/igris.service /etc/systemd/system/igris.service
sudo systemctl edit igris
```

Use this override to match the checkout path and bind the backend to loopback.

```ini
[Service]
WorkingDirectory=/opt/igris/Igris
ExecStart=
ExecStart=/opt/igris/Igris/.venv/bin/igris serve --host 127.0.0.1 --port 8000 --engine ollama --model qwen3.5:4b
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now igris
systemctl status igris
curl --fail http://127.0.0.1:8000/health
journalctl -u igris --since today
```

If Ollama runs as a local systemd service, add an optional ordering dependency in the override. Use the actual Ollama unit name on this host.

```ini
[Unit]
After=ollama.service
Wants=ollama.service
```

## Access and operations

- Use an SSH tunnel for the first check from another computer, such as `ssh -L 8000:127.0.0.1:8000 your-server`. Open `http://127.0.0.1:8000/` on that computer and enter the API key if requested.
- For mobile access, use a private VPN and an HTTPS proxy that exposes the paired companion routes described in the [system guide](../../Igris.md#youtube-uploads-and-phone-pairing). Keep pairing administration and desktop control routes local. Configure any Google OAuth callback for this deployment and authorize connectors on the intended profile.
- Keep the API key and provider tokens out of Git. Back up the service profile at `/opt/igris/.igris` and the restricted environment file to encrypted storage. Stop the service briefly or use a SQLite-aware backup for consistent database copies. Test a restore.
- After each release, update to a verified Master commit, rebuild, and run `sudo systemctl restart igris`. Check `/health`, one tracked source, one scheduled reminder, and `journalctl -u igris -b`. Record the last working commit so you can roll back.
- Phone pairing shares supported activity and notifications. Chat history and profile renaming in build 1.27.33.3 require a trusted local client. A desktop app on another computer keeps its own local device capabilities.
