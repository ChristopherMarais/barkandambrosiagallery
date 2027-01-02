# The site without an open port (Cloudflare Tunnel)

Visitors always come through Cloudflare. With a tunnel, the server calls Cloudflare and keeps that line open, and the visitors
come in through it:

- No port of the server has to be open for the website, so nobody can call it past Cloudflare.
- The line is always there. No tap of a player waits for a new connection between Cloudflare and the server.

Nothing else changes, for visitors or for updates of the site. `cloudflared`, a small program of Cloudflare's, runs beside
the site (`docker-compose.tunnel.yml`), and `scripts/tunnel.sh` sets it up. Staging and the live site each have a tunnel of
their own, so everything can be tried on staging first.

## 1. Staging

On the server, when staging runs a version with `scripts/tunnel.sh`:

```
cd /opt/barkandambrosia_staging/app
sudo bash scripts/tunnel.sh staging setup
```

It shows a link. Open it in your browser, sign in to Cloudflare, choose the site's domain and click **Authorize**. Half a
minute later it says that the tunnel is connected. Nothing has changed for visitors yet. Then:

```
sudo bash scripts/tunnel.sh staging switch
```

It says what the way back is, asks once, and moves the address. Then it waits until the site answers through the tunnel. While
it waits, turn off the rule for staging at Cloudflare (*Rules → Origin Rules*): it sends visitors to port 8080, and the tunnel
needs no port.

Try staging for a few days: sign in, look around, play, upload an image.

## 2. The live site

After a release with `scripts/tunnel.sh`, at a quiet hour, with *Cloudflare → DNS → Records* open in your browser for the way back:

```
cd /opt/barkandambrosiagallery
sudo bash scripts/tunnel.sh live setup
sudo bash scripts/tunnel.sh live switch
```

It moves both addresses, with and without `www.`, within seconds. Nobody is signed out.

## 3. Close the ports

After a week without trouble:

```
sudo bash /opt/barkandambrosiagallery/scripts/prod_firewall.sh --closed
sudo bash /opt/barkandambrosia_staging/app/scripts/staging_firewall.sh --closed
```

Nobody gets through to ports 80 and 8080 then, not even Cloudflare, also after a reboot. Now `sudo bash scripts/tunnel.sh live status`
must say that both addresses answer. `--open` instead of `--closed` lets Cloudflare in again.

## The way back

1. If the ports are closed, open them: the same two commands with `--open`.
2. At Cloudflare, *DNS → Records*, edit the line of the address (the live site has two, one is `www`): type `A`, content: the
   server's IP address, proxy on (orange cloud). If the type cannot be changed, delete the line and add a new one. For staging, turn
   its Origin Rule on again.
3. `sudo bash scripts/tunnel.sh live stop` (or `staging`).

## When something is wrong

`sudo bash scripts/tunnel.sh live status` says whether the tunnel is connected, how many requests came through it, and whether
the site answers.

| What you see | What it is |
|---|---|
| Cloudflare's error 530 or 1033 | The tunnel is not connected. `docker logs --tail 30 barkandambrosia-tunnel-live-cloudflared-1` says why, `setup` starts it again. It calls out on port 7844, which a firewall must let through |
| Error 502 | The tunnel is there, but not the site behind it: look at the site's own containers. For a few seconds during an update this is normal |
| Staging does not answer after the switch | Its Origin Rule at Cloudflare is still on |
| `switch` says that there is a record already | The address has two lines at *DNS → Records*, such as `A` and `AAAA`. Delete the `AAAA` one and run `switch` again |

## Good to know

- An update of the site does not touch the tunnel, and a reboot starts both.
- Cloudflare keeps a version of `cloudflared` working for a year. `status` says so when ours is ten months old: put the newest
  one into `docker-compose.tunnel.yml`, and after the update run `setup` again. Visitors get an error for a few seconds then.
- `/opt/barkandambrosia_tunnel/<site>/credentials.json` is a secret: who has it can answer in the site's name. Only root can read it,
  and it is not in the backups. For a new one: delete the tunnel at Cloudflare (*Networking → Tunnels*) and the folder, then `setup` and
  `switch`.
- All settings of the tunnel stand in `docker-compose.tunnel.yml`. There is nothing to set at Cloudflare.
- Cloudflare's limits stay the same: 100 MB for one request, and about two minutes for an answer.
