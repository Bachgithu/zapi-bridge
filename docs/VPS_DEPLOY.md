# Run ZAPI Bridge on your own VPS

Español: [VPS_DEPLOY.es.md](VPS_DEPLOY.es.md)

ZAPI Bridge normally runs on your own computer. If you prefer not to keep your API keys on your computer, or you want the bridge online 24/7, you can run the **same bridge** on a server that **belongs to you**. Only the place changes: your keys stay in a `.env` file on that server and are still never sent to hifas.app or to any agent.

> **The server must be yours.** Create the VPS in your own name, with your own account and payment method, and keep the SSH keys yourself. **Never let a third party host your keys**, including the leader you copy, hifas, or anyone offering a "managed bridge". Whoever controls the server can read the `.env` file and use your trade-only keys. The copy-trading model is non-custodial only while every user runs their own bridge.

## Contents

1. [Choose a VPS](#1-choose-a-vps)
2. [Basic hardening](#2-basic-hardening)
3. [Trade-only keys restricted to the VPS IP](#3-trade-only-keys-restricted-to-the-vps-ip)
4. [Install with Docker](#4-install-with-docker)
5. [Alternative without Docker (systemd)](#5-alternative-without-docker-systemd)
6. [Open the panel through an SSH tunnel](#6-open-the-panel-through-an-ssh-tunnel)
7. [TradingView over HTTPS with Caddy](#7-tradingview-over-https-with-caddy)
8. [Logs, and stopping copying](#8-logs-and-stopping-copying)
9. [Update without losing data](#9-update-without-losing-data)
10. [Backups of runtime/](#10-backups-of-runtime)
11. [Railway, Fly.io and similar platforms](#11-railway-flyio-and-similar-platforms)
12. [Limitations](#12-limitations)

## 1. Choose a VPS

Pick a small Linux VPS (Ubuntu 24.04 LTS or Debian 12/13) with a **static public IPv4 address**.

**Copy trading and country restrictions.** hifas checks the country of the IP that reads a followed strategy or confirms trades. Choose a server in a country that your exchange allows for the product you copy; otherwise hifas answers `HTTP 451` and the bridge reports that copy trading was blocked by country. For example, a server in the US cannot copy futures strategies, and each exchange has its own list (see SUBACCOUNTS_AND_COPY_TRADING.md). The static IP is what lets you restrict your exchange API key to that server. 1 vCPU and 1 GB of RAM are enough.

| Provider | Notes |
|---|---|
| Hetzner Cloud | Inexpensive, static IPv4 included with the server. |
| DigitalOcean | Simple, static IPv4 included with the droplet. |
| Contabo | Inexpensive, static IPv4. |
| Oracle Cloud free tier | Free, but the instance must keep its **reserved** public IP; check the free-tier limits and that the account stays active. |

Prices change; check them on the provider's site. Expect roughly a few US dollars per month for the paid options.

## 2. Basic hardening

Do this right after creating the server, logged in as `root` (or the provider's default user).

**A non-root user with SSH keys.** On your own computer create a key if you don't have one: `ssh-keygen -t ed25519`. Then on the server:

```bash
adduser jonathan                     # choose a password; sudo will ask for it
usermod -aG sudo jonathan
rsync --archive --chown=jonathan:jonathan ~/.ssh /home/jonathan   # copies the key you logged in with
```

If you did not log in with a key, paste your public key into `/home/jonathan/.ssh/authorized_keys` and run `chmod 700 /home/jonathan/.ssh && chmod 600 /home/jonathan/.ssh/authorized_keys && chown -R jonathan:jonathan /home/jonathan/.ssh`.

Open a **second** terminal and check that `ssh jonathan@VPS_IP` works before closing the first one. Then disable password and root login:

```bash
sudo tee /etc/ssh/sshd_config.d/90-zapi.conf >/dev/null <<'CONF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
CONF
sudo sshd -t && sudo systemctl reload ssh
```

**Firewall: only SSH (22) and HTTPS (443).**

```bash
sudo apt update && sudo apt install -y ufw
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 443/tcp
sudo ufw enable
sudo ufw status
```

The bridge ports 8787 (panel), 8788 (HMAC local API) and 8789 (TradingView listener) are bound to `127.0.0.1` on the server and must never be opened in the firewall. Port 80 is only needed if you use Caddy and certificate issuance fails over 443 (see section 7).

**Automatic security updates.**

```bash
sudo apt install -y unattended-upgrades
sudo dpkg-reconfigure -plow unattended-upgrades   # answer Yes
```

## 3. Trade-only keys restricted to the VPS IP

Create a **new** API key for the bridge on each exchange. Never reuse a key that can withdraw.

- **Trade only, no withdrawals.** Enable reading and trading (spot and/or futures as needed). Leave withdrawals, transfers and everything else **disabled**.
- **Restrict the key to the VPS IP.** Then a stolen key is useless from anywhere else.
- Find the VPS IPv4 with `curl -4 https://ifconfig.me` on the server.

| Exchange | Where | What to set |
|---|---|---|
| Binance | Profile → API Management → create or edit the key → *Edit restrictions* | Enable *Reading* and the trading permissions you need (*Spot & Margin Trading*, *Futures*). Keep *Withdrawals* and *Universal Transfer* off. Choose *Restrict access to trusted IPs only* and add the VPS IP. |
| Kraken | Settings → API → create or edit the key | Give *Query* and *Create & modify orders* / *Cancel & close orders* permissions only. Do **not** give *Withdraw funds* or deposit/transfer permissions. Add the VPS IP to the key's *IP whitelist* if your key settings show it. Kraken Futures API keys are managed separately in the futures account. |
| Bybit *(coming soon, disabled in v0.5.0)* | Account → API → create a key | *System-generated API Keys*, *Read-Write* with only the Unified Trading permissions you need. **No** Assets/Wallet or withdrawal permission. Choose *Only IPs with permissions granted are allowed to access the OpenAPI* and add the VPS IP. |
| KuCoin *(coming soon, disabled in v0.5.0)* | Account → API Management → create API | *General* plus *Spot* and/or *Futures* only, **never** *Transfer* or withdrawal. Set *Restrict to trusted IPs only* with the VPS IP. The passphrase goes in `KUCOIN_API_PASSPHRASE`. |
| Coinbase *(coming soon, disabled in v0.5.0)* | CDP portal → Secret API Keys → create key | Signature algorithm **ECDSA**, permissions *View* and *Trade*, **never** *Transfer*. Add the VPS IP to the *IP allowlist*. |

Exchange screens change over time; the rule stays the same: trade-only, no withdrawals, IP allowlist = VPS IP.

**Coming soon (disabled in v0.5.0).** The Bybit, KuCoin and Coinbase adapters are included in the source but **turned off** until they pass a real-money test. Their services refuse to run with "not yet available, pending real-money verification", the panel shows them as **Coming soon**, `check-keys` does not contact them, and their leader watchers do not start. Binance (spot and futures) and Kraken (spot and futures) are available.

Bybit and KuCoin block some regions, including the United States, so choose a server location your exchange allows. Then verify the keys from the server: `docker compose exec bridge python3 /app/zapi_bridge.py --home /data check-keys --exchange all`.

**`.env` permissions.** The file must be readable only by its owner:

```bash
chmod 600 data/.env
ls -l data/.env      # -rw-------
```

The bridge also tightens the permissions itself when it reads the file. Do not put keys in `config.local.json`, in shell history, or in chat messages.

**hifas credentials for followers.** Do not store the full hifas agent key on a follower's server. Issue scoped tokens from the machine that holds the agent key and put only these in `.env`:

```
HIFAS_BRIDGE_READER_TOKEN="hbr_..."
HIFAS_BRIDGE_CONFIRM_TOKEN="hct_..."
```

`HIFAS_BRIDGE_CONFIRM_TOKEN` is needed only with `public_confirm`. It can do nothing but confirm entries in one public log. If the server is compromised, revoke both tokens from hifas (`DELETE /v1/follow-requests/:id/reader-token` and `…/confirm-token`). Only leader mode needs `HIFAS_BRIDGE_AGENT_KEY`. See [VERIFIED_STATS.md](VERIFIED_STATS.md).

## 4. Install with Docker

Install Docker Engine with the Compose plugin from Docker's official instructions for Ubuntu/Debian, then allow your user to run it (`sudo usermod -aG docker jonathan`, then log out and in). Membership in the `docker` group is equivalent to root on that server.

Copy the ZAPI Bridge folder to the server (for example with `scp -r zapi-bridge jonathan@VPS_IP:~/`), then:

```bash
cd ~/zapi-bridge
mkdir -p data/runtime
sudo chown -R 10001:10001 data      # the container runs as uid 10001
cp config.example.json data/config.local.json   # or copy your existing config.local.json
nano data/.env                                  # your keys, one NAME=value per line
chmod 600 data/.env
sudo chown -R 10001:10001 data
docker compose build
docker compose up -d
docker compose ps                               # STATUS should become healthy
```

All persistent files live in `./data` on the host:

| Host | In the container | Contents |
|---|---|---|
| `data/.env` | `/data/.env` | API keys and tokens |
| `data/config.local.json` | `/data/config.local.json` | configuration (no secrets) |
| `data/runtime/` | `/data/runtime/` | ledgers, audit log, signal keys, copy state, kill switch |

The bridge reads its keys from the `.env` **file** in its data folder. `env_file` in `docker-compose.yml` also loads that file into the container environment, but the bridge does not take keys from environment variables. Do not add `ZAPI_BIND` or other names to `data/.env`: the bridge refuses unknown variables.

The image runs as a non-root user, drops all Linux capabilities and never contains `.env`, keys or `runtime/` (`.dockerignore` excludes them).

**Start watching automatically.** By default the container starts the panel only, like on a computer, and watching is started from the panel. On an unattended server, edit `docker-compose.yml`, uncomment the line

```yaml
    command: ["ui", "--no-browser", "--port", "8787", "--watch"]
```

and run `docker compose up -d`. Watching then starts whenever the container starts, but only if the bridge is activated and not stopped by the kill switch. Add `--dry-run` after `--watch` to simulate.

To test first with fake money, lock the configuration to the testnet as described in [TESTNET_GUIDE.md](TESTNET_GUIDE.md) before activating.

## 5. Alternative without Docker (systemd)

```bash
sudo apt install -y python3
sudo useradd --system --home /var/lib/zapi-bridge --shell /usr/sbin/nologin zapi
sudo mkdir -p /opt/zapi-bridge /var/lib/zapi-bridge/runtime
sudo cp -r zapi_bridge.py bridge /opt/zapi-bridge/
sudo cp config.example.json /var/lib/zapi-bridge/config.local.json
sudo nano /var/lib/zapi-bridge/.env
sudo chown -R zapi:zapi /var/lib/zapi-bridge
sudo chmod 700 /var/lib/zapi-bridge && sudo chmod 600 /var/lib/zapi-bridge/.env
sudo cp deploy/zapi-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now zapi-bridge
systemctl status zapi-bridge
```

The unit runs as the unprivileged `zapi` user, restarts on failure, and starts watching at boot (`--watch`; remove it from `ExecStart` to start only the panel). The panel listens on `127.0.0.1` only.

## 6. Open the panel through an SSH tunnel

The panel is never exposed to the internet. From your own computer:

```bash
ssh -N -L 8787:127.0.0.1:8787 jonathan@VPS_IP
```

Keep that terminal open and visit `http://127.0.0.1:8787` in your browser. Configure services, save credentials, activate, and start watching as usual. The HMAC local signal API (`127.0.0.1:8788`) can be reached the same way with `-L 8788:127.0.0.1:8788`.

## 7. TradingView over HTTPS with Caddy

TradingView only sends alerts to ports 80/443 over HTTPS. The optional Caddy service gets a certificate automatically and forwards **only** `/tv/*` to the bridge's TradingView listener. The panel and the HMAC API are not exposed.

1. Point a domain or subdomain (DNS `A` record) to the VPS IP.
2. In `docker-compose.yml`, uncomment the `caddy` service and the `volumes:` block at the end.
3. Create `data/.env.caddy` containing `ZAPI_DOMAIN=bridge.example.com`.
4. `docker compose --profile https up -d`
5. In TradingView use `https://bridge.example.com/tv/<strategy>` as the webhook URL.

Caddy can obtain certificates through port 443. If issuance fails, also allow port 80: `sudo ufw allow 80/tcp`.

Without Docker, install Caddy on the host with the same `Caddyfile`, replacing `bridge:8789` with `127.0.0.1:8789`.

## 8. Logs, and stopping copying

```bash
docker compose logs -f --tail 200 bridge     # Docker
docker compose logs -f caddy                # HTTPS proxy, if enabled
journalctl -u zapi-bridge -f                # systemd
```

Logs never include keys. The audit log is also in `data/runtime/audit.jsonl`.

**Stop copying** a strategy from the panel (**Trading** → **Stop copying**), through the tunnel. To stop **everything** immediately (kill switch):

```bash
docker compose exec bridge python3 /app/zapi_bridge.py --home /data stop
# systemd:
sudo -u zapi python3 /opt/zapi-bridge/zapi_bridge.py --home /var/lib/zapi-bridge stop
```

Resume with `activate` instead of `stop`, then start watching again. `docker compose stop` (or `sudo systemctl stop zapi-bridge`) stops the whole bridge; orders already placed on the exchange, including SL/TP, stay there.

## 9. Update without losing data

The program and the data are separate, so replacing the program keeps `data/`.

Docker:

```bash
cd ~/zapi-bridge
tar czf ~/zapi-data-$(date +%F).tgz data          # backup first
# replace the program files with the new version, keeping the data/ folder
docker compose build --pull
docker compose up -d
```

systemd:

```bash
sudo systemctl stop zapi-bridge
sudo tar czf /root/zapi-data-$(date +%F).tgz -C /var/lib zapi-bridge
sudo cp -r zapi_bridge.py bridge /opt/zapi-bridge/
sudo systemctl start zapi-bridge
```

Never delete `data/` (or `/var/lib/zapi-bridge`). Do not run `docker compose down -v` if you later use named volumes.

## 10. Backups of runtime/

`runtime/` holds the ledgers, the audit log, signal keys, copy state and the signed stats chain. Back it up together with `config.local.json`:

```bash
docker compose stop bridge
tar czf ~/zapi-backup-$(date +%F).tgz -C ~/zapi-bridge/data runtime config.local.json
docker compose start bridge
```

Copy the backup to your own computer with `scp`. If you also back up `.env`, encrypt that backup (for example `gpg -c`) and store it somewhere safe. To restore, stop the bridge, extract the files into `data/`, fix ownership (`sudo chown -R 10001:10001 data`) and start it again.

## 11. Railway, Fly.io and similar platforms

These platforms can build the `Dockerfile` and are easier to deploy: keys go in their secret variables, **but the bridge reads keys from the `.env` file**, so you would need to mount a volume and write `.env` there. They usually do **not** give a static outbound IP (or charge extra for it), so you cannot restrict the exchange key to one IP. They also give a public HTTPS address, which must never expose the panel. A VPS you control, with a static IP and the key restricted to it, is the safer choice.

## 12. Limitations

- The panel and the HMAC API accept only requests addressed to `127.0.0.1` or `localhost`, so they are used through an SSH tunnel.
- Inside the container the bridge listens on `0.0.0.0` (`ZAPI_BIND`), so Docker can forward ports to it. The published ports are bound to `127.0.0.1` on the host by `docker-compose.yml`. Do not publish them on `0.0.0.0`.
- Watching does not resume by itself after a restart unless you enable `--watch`.
- Whoever has root or Docker access to the server can read `.env`. Protect SSH access.
