# Deploy with Cloudflare Tunnel

This runs the Flask app in Docker on the VPS and exposes it through a
Cloudflare Tunnel. The VPS opens **no inbound web ports**; `cloudflared`
connects outbound to Cloudflare.

```text
Team browser
   │ HTTPS to waam.example.com
   ▼
Cloudflare edge (TLS + Access login)
   │ outbound tunnel
   ▼
cloudflared container ──► app:5050 (Gunicorn/Flask)
                              │
                              ▼
                       /srv/futurelab/data
```

Cloudflare Tunnel hides the origin. **Cloudflare Access is what makes the site
private**; without an Access policy, anyone with the hostname can reach it.

## 1. Prepare the VPS

Use a normal Hostinger KVM VPS with root SSH. Confirm capacity first:

```bash
df -h /
free -h
nproc
```

The data tree is about 35 GB. Leave room for images, logs and a local backup.

Install Docker Engine and the Compose plugin from Docker's official repository,
then check:

```bash
docker --version
docker compose version
```

## 2. Create the deployment directory

```bash
sudo mkdir -p /srv/futurelab
sudo chown "$USER":"$USER" /srv/futurelab
cd /srv/futurelab
git clone https://github.com/WilliamAlexanderCraig/FutureLab_WAAM_Research_Tools.git .
```

Create the data directory owned by the container user:

```bash
mkdir -p data
sudo chown -R 10001:10001 data
```

Do **not** copy data into the image. The Compose file mounts `./data` at
`/app/data`; the image contains only code.

## 3. Create `.env`

```bash
cp .env.example .env
chmod 600 .env
```

Fill in the real values. At minimum:

- `ANTHROPIC_API_KEY`
- `ELSEVIER_API_KEY`, `WILEY_TDM_TOKEN`, `CORE_API_KEY` if used
- `BRAVE_API_KEY` if used
- `TUNNEL_TOKEN` from Cloudflare (step 5)

Never commit `.env`. It is already in `.gitignore` and `.dockerignore`.

## 4. Copy the data

On the Mac, stop the local explorer first. Use the tool's Backup page or a
consistent SQLite backup, then copy the tree:

```bash
rsync -avz --progress \
  "/Users/williamcraig/Desktop/Claude Papers Defect Tool/data/" \
  user@VPS_IP:/srv/futurelab/data/
```

Then on the VPS:

```bash
sudo chown -R 10001:10001 /srv/futurelab/data
```

Do not `cp` a live `defects.db`; use SQLite `.backup` or the app's backup
endpoint.

## 5. Create the Cloudflare Tunnel

In the Cloudflare dashboard:

1. Add your domain to Cloudflare if it is not already there.
2. Open **Zero Trust → Networks → Tunnels**.
3. **Create a tunnel** → choose **Cloudflared** → give it a name.
4. Choose the **Docker** connector. Cloudflare shows a command containing a
   token.
5. Copy the token into `.env`:

```dotenv
TUNNEL_TOKEN=eyJ...
```

6. Add a **public hostname**:
   - Subdomain: `waam`
   - Domain: your domain
   - Path: leave empty
   - Service: `http://app:5050`
7. Save. Cloudflare creates the DNS record automatically.

The hostname in `docker-compose.yml` is `app`, so `http://app:5050` resolves
inside the Compose network.

## 6. Start the stack

```bash
cd /srv/futurelab
docker compose config
docker compose up -d --build
docker compose ps
```

Check the app health from inside the container:

```bash
docker compose exec app python -c \
  "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:5050/healthz').read())"
```

Check the tunnel:

```bash
docker compose logs -f cloudflared
```

You should see the tunnel registered. No ports 80/443 need to be open on the
VPS. Keep SSH restricted.

## 7. Put Cloudflare Access in front

In **Zero Trust → Access → Applications**:

1. **Add an application → Self-hosted**.
2. Application domain: `waam.yourdomain.com`.
3. Add a policy:
   - Action: **Allow**
   - Include: emails or email domain of your team.
4. Choose an identity provider (one-time PIN, Google, Microsoft, GitHub).
5. Save.

Test in a private browser window:

- You should see the Cloudflare login, **not** the Flask app.
- After login, the app loads.
- `curl http://VPS_IP:5050` from outside should fail.
- `curl https://waam.yourdomain.com` without a session should return the
  Cloudflare login page.

If the app loads without a login, Access is not covering the hostname yet.

## 8. Backups

Keep at least one copy off the VPS:

```bash
# Example: restic to Backblaze B2 / Cloudflare R2 / S3
restic init --repo s3:...
restic backup /srv/futurelab/data /srv/futurelab/.env
```

Test a restore into a scratch directory. A backup that has never been restored
is not a backup.

## 9. Updating

```bash
cd /srv/futurelab
git pull
docker compose up -d --build
docker compose ps
```

Cloudflare Tunnel reconnects automatically. If you rotate the tunnel token,
update `.env` and run:

```bash
docker compose up -d cloudflared
```

## Notes

- **No Caddy is required.** Cloudflare terminates public TLS and Access; the
  tunnel reaches the app over the private Docker network. Add Caddy later only
  if you want multiple origin services, local auth, or origin-side headers.
- **SQLite is single-writer.** The image runs one Gunicorn worker with threads.
  Do not raise `workers` without moving to Postgres.
- **The image includes the fastembed worker** for Similar passages and the Cause
  web. The first use downloads the `bge-small-en-v1.5` model into
  `data/causes/model`; the data volume must be writable by UID 10001.
- **The image contains no PDFs or keys.** Data is a bind mount; `.env` is read
  by Compose at runtime.
- **Cloudflare is in the trust path.** TLS terminates at Cloudflare and is
  re-encrypted to the origin. If that is unacceptable, use a private network
  such as Tailscale instead.
- **Cloudflare's edge timeout is about 100 seconds** on standard plans. The
  app's extraction runs as background jobs and the UI polls, so normal use is
  fine; do not add new synchronous endpoints that run longer than that.
- **Check licensing.** Most publisher PDFs are not licensed for public
  redistribution. Access-controlled team use still needs to fit your
  institutional licence.
