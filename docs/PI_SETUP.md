# Pi setup — step by step (Windows 11 laptop)

About 2 hours the first time (less if you do Phase 0 first). Do the phases in order. 🔐 means it involves a secret: do it yourself and never paste the values into a Claude chat.

Placeholders used below:

- `<you>`: the Linux username you pick in Raspberry Pi Imager (not `pi`).
- `commandcenter`: the Pi's hostname. Pick a different one if you like, and use it everywhere.
- `<pi-lan-ip>`: the Pi's home-network address, shown in your router's client list.

---

## Phase 0 — Do now, away from home (~1.5 h, laptop only)

None of this needs the Pi. Doing it now means tonight is mostly copy-paste.

1. **Phase A below** (WSL, Tailscale on laptop and phone, SSH key, clone, tests). Installing WSL needs one reboot.
2. **Teller account** at teller.io. Create an application, then:
   - Note the **Application ID**.
   - Download the **certificate + private key** and keep them in Downloads for tonight.
   - Note the **Token Signing Key**.
3. **Sandbox smoke test.** This uses Teller's fake bank, so it involves no real data and it's safe to share screenshots with Claude. It answers tonight's open questions early.
   1. In Ubuntu, in the repo folder:
      ```bash
      . .venv/bin/activate && cp .env.example .env && python3 -m app.keygen
      ```
   2. Edit `.env` with `nano .env`. Paste the two keys and set:
      - `CC_DB_PATH=./dev.db`
      - `CC_BACKUP_DIR=./backups`
      - `TELLER_APP_ID=<your app id>`
      - `TELLER_ENV=sandbox`
      - `TELLER_SIGNING_KEY=<token signing key>`
   3. Set up the dev database and a throwaway login (use a dev-only password, not your real one):
      ```bash
      flask --app wsgi init-db && flask --app wsgi set-password && flask --app wsgi setup-totp
      ```
   4. Start the app:
      ```bash
      flask --app wsgi run --host 127.0.0.1 --port 8000
      ```
   5. In the Windows browser, open `http://127.0.0.1:8000`, log in, then go to **Money → Connect a bank**. Pick any bank and use username `username`, password `password`.
   6. Tell Claude:
      - (a) Did the Connect window open, or stay blank? If blank, press F12 → Console and copy the red CSP error.
      - (b) Did saving work, or did it say `bad_signature`?
      - (c) On Transactions, is a sandbox **card purchase** negative or positive? Is a sandbox **checking purchase** negative or positive?
   7. Afterwards, delete the dev data:
      ```bash
      rm -f dev.db* && rm -rf backups
      ```
4. **Google Cloud**: do Phase G steps 1–3 now (project, Gmail API, consent screen **In production**, Desktop client JSON). Leave the JSON in Downloads for tonight.
5. **Notion**: export Tasks as CSV (Phase H step 6) and leave it in Downloads.
6. **Raspberry Pi Imager**: install it on Windows. If you have the SD card and a reader with you, do Phase B now too.

## Phase A — Laptop prep (WSL), ~20 min

Everything laptop-side runs in **WSL (Ubuntu)**. Windows has no rsync and the deploy scripts are bash.

1. In **PowerShell (Admin)**, install WSL, then reboot and create your Ubuntu user when it asks:
   ```powershell
   wsl --install -d Ubuntu-24.04
   ```
2. Let WSL reach your tailnet and the OAuth tunnel. In **PowerShell**, run:
   ```powershell
   notepad $env:USERPROFILE\.wslconfig
   ```
   Put this in the file and save:
   ```ini
   [wsl2]
   networkingMode=mirrored
   ```
   Then restart WSL:
   ```powershell
   wsl --shutdown
   ```
3. Install **Tailscale for Windows** from tailscale.com/download and sign in. Install it on your **phone** too, with the same account.
4. In the **Ubuntu** terminal, install the tools you need:
   ```bash
   sudo apt update && sudo apt install -y python3-venv rsync git gh nmap
   ```
   Create an SSH key (just press Enter at the passphrase prompts, or set one):
   ```bash
   ssh-keygen -t ed25519
   ```
   Print the **public** key and copy it for Phase B. It's safe to share; it starts with `ssh-ed25519`.
   ```bash
   cat ~/.ssh/id_ed25519.pub
   ```
5. Get the code:
   ```bash
   gh auth login
   ```
   ```bash
   git clone https://github.com/sleepystatic/command-center && cd command-center
   ```
   ```bash
   python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
   ```
   ```bash
   pytest -q
   ```
   All tests should pass. (WSL's Python may be newer than the Pi's 3.11; that's fine for tests.)

## Phase B — Flash the SD card, ~15 min

In **Raspberry Pi Imager** (Windows):

1. **Device:** Raspberry Pi 3. **OS:** Raspberry Pi OS (other) → **Raspberry Pi OS Lite (64-bit)**. **Storage:** your high-endurance SD card.
2. **Edit settings**, General tab:
   - hostname `commandcenter`
   - username `<you>`, with a strong password (you'll use it for `sudo`)
   - time zone `America/Los_Angeles`
   - Wi-Fi only if you can't use Ethernet (Ethernet is more reliable)
3. **Services** tab: **Enable SSH**, choose **Allow public-key authentication only**, and paste the key from A4.
4. Write the card, put it in the Pi, and power on. Wait about 2 minutes.

## Phase C — First boot and Tailscale, ~15 min

1. Find `<pi-lan-ip>` in your router's client list. From Ubuntu:
   ```bash
   ssh <you>@<pi-lan-ip>
   ```
2. On the Pi, update and reboot, then SSH back in:
   ```bash
   sudo apt update && sudo apt full-upgrade -y && sudo reboot
   ```
3. On the Pi, install Tailscale:
   ```bash
   curl -fsSL https://tailscale.com/install.sh | sh
   ```
   ```bash
   sudo tailscale up
   ```
   Open the login URL it prints on your laptop and approve the device.
4. In the **Tailscale admin console** (login.tailscale.com):
   - **Machines** → the Pi → **⋯** → **Disable key expiry** (for the Pi only).
   - **DNS**: make sure **MagicDNS** is on, and click **Enable HTTPS** (Serve needs it).
5. From now on, connect **over Tailscale only**. From Ubuntu:
   ```bash
   ssh <you>@commandcenter
   ```
   If that name doesn't resolve, use the Pi's `100.x.y.z` address from the Tailscale app.

## Phase D — Install and harden, ~15 min

1. From **Ubuntu**, in the repo folder, run the first deploy. It runs the tests, copies the code, and runs `install.sh` on the Pi. It asks for your Pi `sudo` password.
   ```bash
   PI=<you>@commandcenter deploy/deploy.sh
   ```
2. On the Pi (over Tailscale SSH), harden it. It refuses to run if your SSH session isn't on Tailscale, so you can't lock yourself out.
   ```bash
   sudo bash ~/cc-stage/deploy/harden.sh
   ```
   ```bash
   sudo reboot
   ```

## Phase E — First run 🔐, ~10 min

On the Pi:

```bash
cd /opt/commandcenter && sudo venv/bin/python -m app.keygen && cd ~
```

Copy both lines it prints. Save `CC_ENCRYPTION_KEY` in your **password manager**: without it, backups can't be restored.

```bash
sudoedit /etc/commandcenter/env
```

Paste both keys. Leave the Teller and Google lines empty for now.

```bash
sudo cc-flask init-db
```

```bash
sudo cc-flask set-password
```

```bash
sudo cc-flask setup-totp
```

Scan the QR code with your authenticator app and enter one code. Then close that terminal window, because its scroll-back holds the QR.

```bash
sudo systemctl start commandcenter cc-sync.timer cc-brief.timer cc-backup.timer
```

```bash
sudo tailscale serve --bg 8000
```

```bash
tailscale serve status
```

```bash
tailscale funnel status
```

`serve status` should show `https://commandcenter.<tailnet>.ts.net` → `http://127.0.0.1:8000`. **`funnel status` must show nothing.**

On your phone, with Tailscale on, open `https://commandcenter.<tailnet>.ts.net` and log in.

**Checkpoint:** run the line below. Its output contains no secrets, so you can paste it to Claude if anything says FAIL. At this stage, Teller and Gmail lines will say WARN.
```bash
sudo cc-flask doctor
```

## Phase F — Teller 🔐, ~15 min

1. At teller.io → your application, note the **Application ID** and the **Token Signing Key**, and download the **certificate + private key**. They land in your Windows Downloads folder.
2. From Ubuntu, copy them to the Pi. Windows files are under `/mnt/c/Users/<windows-user>/Downloads/`.
   ```bash
   scp /mnt/c/Users/<windows-user>/Downloads/certificate.pem /mnt/c/Users/<windows-user>/Downloads/private_key.pem <you>@commandcenter:~
   ```
3. On the Pi, install them with strict permissions and remove the copies:
   ```bash
   sudo install -d -m 750 -o root -g commandcenter /etc/commandcenter/teller
   ```
   ```bash
   sudo install -m 600 -o commandcenter -g commandcenter ~/certificate.pem /etc/commandcenter/teller/cert.pem
   ```
   ```bash
   sudo install -m 600 -o commandcenter -g commandcenter ~/private_key.pem /etc/commandcenter/teller/key.pem
   ```
   ```bash
   rm ~/certificate.pem ~/private_key.pem
   ```
   Then delete the downloaded copies on Windows too.
4. Edit the env file:
   ```bash
   sudoedit /etc/commandcenter/env
   ```
   Set:
   - `TELLER_APP_ID`
   - `TELLER_ENV=development`
   - `TELLER_CERT_PATH=/etc/commandcenter/teller/cert.pem`
   - `TELLER_KEY_PATH=/etc/commandcenter/teller/key.pem`
   - `TELLER_SIGNING_KEY` (the Token Signing Key)
5. Restart the app:
   ```bash
   sudo systemctl restart commandcenter
   ```
6. **Checkpoint:** run the line below. `teller mTLS reachability` should say `HTTP 401`, which means Teller accepted your certificate and is only missing a bank token, as expected.
   ```bash
   sudo cc-flask doctor --online
   ```
7. Optional: check which of your banks Teller supports.
   ```bash
   curl -s https://api.teller.io/institutions | python3 -c "import sys,json;[print(i['id'],i['name']) for i in json.load(sys.stdin) if any(k in i['name'].lower() for k in ('bmo','farmers','capital one','wells','chase'))]"
   ```

## Phase G — Gmail 🔐, ~15 min

1. In Google Cloud console, create a project and enable **Gmail API**.
2. **OAuth consent screen**: choose External, add yourself as a test user, then **Publish app → In production**. In Testing mode the refresh token dies after 7 days.
3. Under **Credentials**, create an OAuth client ID of type **Desktop app** and download the JSON.
4. Copy it to the Pi from Ubuntu:
   ```bash
   scp /mnt/c/Users/<windows-user>/Downloads/client_secret_*.json <you>@commandcenter:~/google_client.json
   ```
   On the Pi:
   ```bash
   sudo install -m 600 -o commandcenter -g commandcenter ~/google_client.json /etc/commandcenter/google_client.json && rm ~/google_client.json
   ```
   Set `GOOGLE_CLIENT_SECRETS_PATH=/etc/commandcenter/google_client.json` in the env file.
5. From Ubuntu, open an SSH session with the OAuth tunnel:
   ```bash
   ssh -L 8765:localhost:8765 <you>@commandcenter
   ```
   In that session, run:
   ```bash
   sudo cc-flask gmail-auth
   ```
   Open the printed URL in your Windows browser and approve **read-only** access. You'll see an "unverified app" warning; that's expected for your own app.
6. Restart the app:
   ```bash
   sudo systemctl restart commandcenter
   ```
7. **Checkpoint:** run `sudo cc-flask doctor --online`. `gmail token refresh` should be OK. Then run `sudo systemctl start cc-job@brief.service` and open the Brief page.

## Phase H — Go-live on your phone, ~20 min

1. **Money → Connect a bank.** Connect BMO and Chase, plus any card banks.
   - If the Connect window stays blank, the CSP blocked one of Teller's frame origins. Send me the console error, which contains no personal data, and I'll add the origin.
   - If you get `bad_signature`, tell me (the signing key format may differ). Meanwhile, clear `TELLER_SIGNING_KEY` and restart to connect.
2. **Accounts:** BMO and Chase checking get role **checking**. Your savings account gets **emergency_fund** (or savings). Cards get **card**, with payoff order, APR, minimum payment and due day.
3. **Sign check** on Transactions:
   - A **card purchase** you know about must be **negative**. If not, flip `TELLER_INVERT_CREDIT_SIGN`, restart, and tap **Sync now**.
   - A **debit purchase** at BMO or Chase must be **negative**. If not, flip `TELLER_INVERT_DEPOSITORY_SIGN`, restart, and tap **Sync now**.
4. **Paychecks:** when a mobile check deposit shows up, open it on Transactions and set it to **Income**. Your period starts from that date. In Settings, set **Minimum paycheck amount** a bit below your usual check. If you ever deposit a non-paycheck check, mark it **Side Income**.
5. **Settings:** set-asides, emergency-fund goal, and Business-bucket domains/keywords. Then enter **Bills** and **Upcoming costs**.
6. **Notion tasks:** in Notion, open Tasks → ⋯ → Export → CSV. From Ubuntu:
   ```bash
   scp /mnt/c/Users/<windows-user>/Downloads/Tasks*.csv <you>@commandcenter:~/tasks.csv
   ```
   On the Pi:
   ```bash
   sudo install -m 600 -o commandcenter ~/tasks.csv /var/lib/commandcenter/tasks.csv && rm ~/tasks.csv
   ```
   ```bash
   sudo cc-flask import-notion /var/lib/commandcenter/tasks.csv --area-map "Car=Vehicles,Bike=Vehicles,Finances=Money,Credit=Money,Violet=Personal"
   ```
   ```bash
   sudo rm /var/lib/commandcenter/tasks.csv
   ```
   Notion's "Backlog" status imports as Inbox, and Tier T1–T4 becomes priority 1–4.

## Phase I — Acceptance checks, then send me the output (~15 min)

The output of all of these contains no amounts or email content.

From **Ubuntu on the laptop**, over the home Wi-Fi/LAN. Expected: no open ports, and `curl` fails.

```bash
nmap -Pn -p- <pi-lan-ip>
```

```bash
curl -m 5 http://<pi-lan-ip>:8000
```

Over Tailscale, expect only 22 and 443:

```bash
nmap -Pn -p 1-65535 commandcenter
```

On the **Pi**, one script runs every other check: listeners, Funnel, Serve, firewall, SSH, permissions, services, timers, memory, clock, the backup → restore drill, `doctor --online` and recent logs.

```bash
sudo bash /opt/commandcenter/deploy/acceptance.sh
```

Then reboot and confirm everything comes back:

```bash
sudo reboot
```

```bash
systemctl is-active commandcenter && systemctl list-timers 'cc-*' --no-pager
```

Paste Claude the laptop nmap/curl output, the acceptance report and the post-reboot lines.

## Later: Tailnet Lock

In the admin console, open **Settings → Tailnet lock** and follow its guided steps. They have you run a `tailscale lock init …` command on a trusted device, such as your laptop. Back up the disablement secrets it prints in your password manager.

## Shipping updates later

From Ubuntu, in the repo folder:

```bash
git pull && PI=<you>@commandcenter deploy/deploy.sh
```
