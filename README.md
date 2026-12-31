# T3 Code on your server

Requires a Linux amd64 server with Docker Engine, Docker Compose v2, and curl.

1. Download the configuration and prepare the workspace:

   ```sh
   mkdir -p t3-code-container
   cd t3-code-container
   curl -fsSLO https://raw.githubusercontent.com/ricardoboss/t3-code-container/v1.0.10/compose.yaml
   curl -fsSL https://raw.githubusercontent.com/ricardoboss/t3-code-container/v1.0.10/.env.example -o .env
   printf '\nT3_HOSTNAME=%s\n' "$(hostname)" >> .env
   sudo install -d -m 0750 -o 1000 -g 1000 \
     /srv/t3-workspace /srv/t3-workspace/repos /srv/t3-workspace/worktrees
   ```

2. Pull the image and sign in. Open the printed authorization links on another device. First setup can take several minutes.

   ```sh
   docker compose pull t3
   docker compose run --rm t3 connect link --headless
   docker compose run --rm --entrypoint setup-tools t3
   ```

3. Start T3:

   ```sh
   docker compose up -d
   docker compose ps
   ```

4. Sign into the same T3 Connect account in T3, select your server, and enable your providers in Settings. Put projects in `/workspace/repos`.

5. Set `T3_HEALTH_REMOTE_URL` in `.env` to the server's HTTPS address from T3
   under **Settings → Sharing & access**, or use your Tailscale HTTPS address.
   Use the server address without a path. Apply it with `docker compose up -d`.

### If T3 is unhealthy

```sh
docker compose ps -a
docker compose exec -T t3 check-health
docker compose logs --tail=100 t3
```

Docker marks T3 unhealthy after three consecutive failures. Once both routes
respond with the same environment ID, the next successful check restores
`healthy`. Docker restarts on process exit. A failing probe leaves the service running.

- If local T3 fails, check the logs for provisioning or startup errors. Fix the
  reported issue and run `docker compose up -d`. If T3 is running but remains
  unresponsive, run `docker compose restart t3`.
- If the remote route fails, check that the URL is correct and reachable from the
  container. Check tunnel logs and DNS. For Tailscale, check tailnet access from
  the container. A mismatched environment ID means the URL points to another server.
- If T3 Connect shows the link was removed, rerun
  `docker compose run --rm t3 connect link --headless`, complete authorization,
  and restart with `docker compose restart t3`. Update the URL if it changed.

To enable Docker containers for agents:

```sh
curl -fsSLO https://raw.githubusercontent.com/ricardoboss/t3-code-container/v1.0.10/compose.docker.yaml
docker compose -f compose.yaml -f compose.docker.yaml up -d
```

[Operations and updates](docs/operations.md) · [Publishing releases](docs/releases.md)
