# Oracle Cloud Always Free deployment walkthrough

Step-by-step for moving the staging stack (currently running on the
dev PC, see `docs/PROGRESS.md` Phase 39-41) to the Oracle Cloud Always
Free tier. The compose file does not change - the same
`infra/docker-compose.prod.yml` runs, just on a VM.

## 1. Sign up (~15 min, card verification only)

1. https://oracle.com/cloud/free -> "Start for free".
2. Choose a **home region** that is NOT the most popular ones (US East
   Ashburn / any large metro tends to be out of ARM capacity). Less
   crowded options that usually have A1 capacity: us-phoenix-1,
   us-sanjose-1, eu-frankfurt-1, ap-osaka-1. **The home region cannot
   be changed later** - pick one and tell the operator which.
3. Verify with a credit/debit card (identity check; no charge on the
   free tier).

## 2. Create the VM (~10 min)

1. Console -> Compute -> Instances -> **Create instance**.
2. Image: **Ubuntu 24.04** (canonical image).
3. Shape: **Ampere A1 Flex** -> 2 OCPU (upgrade to 4 later if needed),
   **12 GB** RAM minimum (24 GB comfortable).
4. Boot volume: default 47 GB is fine (or up to 200 GB free).
5. SSH keys: add your public key (or let Oracle generate one and
   download the private key - keep it safe; you will need it).

## 3. Open the firewall (both layers, or nothing is reachable)

Oracle has TWO firewalls - both must open 80/443:

1. **Security List**: Networking -> Virtual Cloud Networks -> your VCN
   -> Security Lists -> Default -> Add Ingress Rule:
   - Source CIDR `0.0.0.0/0`, protocol TCP, destination port `80`
   - same for `443`
2. **Host firewall** (Ubuntu runs iptables by default on Oracle images):

   ```sh
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 80 -j ACCEPT
   sudo iptables -I INPUT 6 -m state --state NEW -p tcp --dport 443 -j ACCEPT
   sudo netfilter-persistent save        # or: apt install iptables-persistent
   ```

## 4. Boot the stack (~5 commands on the VM)

```sh
# Docker (official convenience script; pin a repo copy for real runs)
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER    # then log out/in once

# Code
git clone https://github.com/mancity142/Brightloop.git && cd Brightloop/infra

# Secrets: transfer infra/.env from the PC (scp) or re-create values on
# the VM. NEVER commit it. Then the same bring-up as docs/DEPLOYMENT.md:
docker compose -f docker-compose.prod.yml up -d --build

# First admin (idempotent):
docker compose -f docker-compose.prod.yml exec backend \
  env ADMIN_EMAIL=ops@example.com ADMIN_PASSWORD='Str0ng!Pr0d-Pass' \
  python -m app.scripts.create_admin
```

Then run the same smoke checklist as DEPLOYMENT.md (health via :443,
direct ports refused, Secure cookies, IP-keyed rate limits).

## 5. TLS: self-signed first, Let's Encrypt with the domain

- Without a domain: generate a self-signed pair on the VM (the
  `Local browser trust` section of DEPLOYMENT.md works there too).
- With a domain: point an A-record at the VM's public IP, then issue a
  real cert (certbot standalone or DNS-01) and drop it into
  `infra/certs/` -> `docker compose restart edge`. HSTS is already
  sent by the edge.

## 6. Data migration from the PC staging DB (optional)

The PC staging DB holds: the admin account, 7 throwaway limiter-check
users, nothing real. Two options:

- **Fresh start** (recommended): the new deployment starts empty;
  create the admin and go. Nothing of value is lost.
- **Migrate**: run the backup profile on the PC, scp the dump, restore
  with `infra/backup/restore.sh` into the VM's DB before starting the
  backend. See docs/BACKUPS.md.

## 7. After cutover

- Keep the PC stack running until the VM is verified, then
  `docker compose -f docker-compose.prod.yml down` on the PC.
- Move monitoring + backups on too: the same
  `--profile monitoring` / `--profile backups` / `--profile email`
  commands work on the VM (UIs stay loopback-only; reach them with
  `ssh -L 3000:localhost:3000 ...`).
- Alertmanager webhook + gateway keys are separate open items, not
  affected by the host move.
