# Tutor textbook visuals on Contabo (D105)

The `.webp` files are served by a small `nginx:alpine` container behind Dokploy's Traefik, on the backend's own
domain: `https://bilim-backend.duckdns.org/visuals/<subject>/<book>/<id>.webp`. The backend only builds URLs from
`VISUAL_ASSETS_BASE_URL=https://bilim-backend.duckdns.org/visuals`. The Tutor model never sees the pixels.

| On the server | What it is |
|---|---|
| `/srv/bilim-visuals/{kz_history,world_history}/<book>/*.webp` | 1271 files, ~59 MB (from `books/kazakh_images`, `books/Dynia_images`) |
| `/etc/bilim-visuals/default.conf` | [nginx.conf](nginx.conf): only `*.webp`, `Cache-Control: public, max-age=604800` on 200 |
| container `bilim-visuals` | `nginx:alpine`, `dokploy-network`, read-only, 64 MB |
| `/etc/dokploy/traefik/dynamic/bilim-visuals.yml` | [traefik-bilim-visuals.yml](traefik-bilim-visuals.yml): `Host && PathPrefix(/visuals/)`, prefix stripped |

The Traefik file is separate from Dokploy's generated `bilim-backend-r9orby.yml`; do not merge them.

## Re-upload images (from the repo root, Windows)

```powershell
ssh root@<server> "mkdir -p /srv/bilim-visuals/kz_history /srv/bilim-visuals/world_history"
$kz = Get-ChildItem books\kazakh_images -Directory | Where-Object Name -notlike '_*' | ForEach-Object FullName
$world = Get-ChildItem books\Dynia_images -Directory | Where-Object Name -notlike '_*' | ForEach-Object FullName
scp -q -r @kz root@<server>:/srv/bilim-visuals/kz_history/
scp -q -r @world root@<server>:/srv/bilim-visuals/world_history/
# Windows scp creates folders as 700: nginx (uid 101) needs to read them.
ssh root@<server> "find /srv/bilim-visuals -type d -exec chmod 755 {} + ; find /srv/bilim-visuals -type f -exec chmod 644 {} +"
```

## (Re)create the container

```sh
docker run -d --name bilim-visuals --restart unless-stopped --network dokploy-network \
  --memory 64m --read-only --tmpfs /var/cache/nginx --tmpfs /var/run \
  -v /srv/bilim-visuals:/usr/share/nginx/html:ro \
  -v /etc/bilim-visuals/default.conf:/etc/nginx/conf.d/default.conf:ro \
  nginx:alpine
```

## Backend (Dokploy → bilim-backend → Environment)

`VISUAL_ASSETS_BASE_URL=https://bilim-backend.duckdns.org/visuals`, then Deploy. Without it (or `VISUAL_ASSETS_DIR`)
the Tutor offers no visuals at all; `TUTOR_VISUALS=0` turns them off.
