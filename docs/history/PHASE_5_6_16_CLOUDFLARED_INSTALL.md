# Phase 5.6.16 — cloudflared Installation

## Result

`cloudflared` installed and verified. No authentication, tunnel, DNS, or config created.

## Installation method

- Documented URL `https://pkg.cloudflare.com/cloudflared-linux-amd64.deb` returned **404**
  in this environment, so the equivalent official package was fetched from the
  official Cloudflare GitHub release:
  `https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64.deb`
  (HTTPS from `github.com/cloudflare/cloudflared`; Debian package metadata:
  `Package: cloudflared`, `Maintainer: Cloudflare <support@cloudflare.com>`, `Architecture: amd64`).
- System-wide `dpkg -i` was **not** performed: `sudo` requires a password and no TTY is
  available in this session (verified: `sudo: a terminal is required`).
  Instead the official `.deb` was extracted (`dpkg-deb -x`, no execution of package scripts)
  and the contained binary installed user-locally at `~/.local/bin/cloudflared`
  (already in PATH). Temporary download/extraction files were removed afterwards.
- For a future system-wide install, an operator with sudo can run:
  `sudo dpkg -i cloudflared-linux-amd64.deb` from the same official release.
  No unofficial binaries or third-party repositories used. Compose stack untouched
  (cloudflared NOT added to Docker Compose).

## Verification results

- Binary in PATH: `/home/alex/.local/bin/cloudflared` ✅
- Version: `cloudflared version 2026.12.0 (built 2026-12-03-14:52 UTC)` ✅
- Architecture: `ELF 64-bit LSB executable, x86-64, statically linked` — matches host `uname -m = x86_64` ✅
- Docker containers healthy and unchanged: db (healthy, internal 5432),
  gateway `127.0.0.1:8080`, web `127.0.0.1:8000` ✅
- Gateway probe after install: `GET /api/v1/leads/1/qualify/` via 8080 → **405** (unchanged) ✅
- `~/.cloudflared/` does **not** exist — no config/credentials created ✅

## Warnings / issues

- `pkg.cloudflare.com` .deb URL from Phase 5.6.15 audit returned 404; GitHub official
  release URL used instead (same package/version lineage). Update audit docs if referenced again.
- User-local install (vs system .deb): other users on the host won't have it in PATH;
  fine for single-operator host. System install remains available to operator with sudo.

## Confirmation

No `cloudflared tunnel login`, no tunnel/DNS created, no tunnel process started,
`.env`/Django/Compose/Nginx/ports/firewall unchanged, no DB/user/token changes,
no Gemini/SerpApi calls, no commit/push.

Changed files (repo): only this document. Host change: binary at `~/.local/bin/cloudflared`.
