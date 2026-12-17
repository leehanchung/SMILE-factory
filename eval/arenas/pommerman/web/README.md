# Pommerman Phaser 3 Web Frontend (WIP)

Scaffolded Vite + TypeScript + Phaser 3 (`phaser@^3.88.2`) frontend to replace the hand-rolled Canvas renderer in `pommerman_bench.web_game` while keeping the verified Python engine (`pommerman_bench.core` / `WebGameSession` REST API) as the authoritative backend.

## Completed so far
- [x] `package.json`, `tsconfig.json`, `vite.config.ts` (proxies `/api` to `http://127.0.0.1:8787`)
- [x] `npm install` verified (`phaser`, `vite`, `typescript`, 0 vulnerabilities)
- [x] Backend REST API already ready in `src/pommerman_bench/web_game.py`:
  - `GET /api/state`, `GET /api/frame?k=N`, `POST /api/new`, `POST /api/step`
  - `GET /api/replays`, `GET /api/replay?id=N|path=...`, `GET /api/scoreboards`
  - `GET /api/export/html`, `POST /api/export/save`

## Remaining next steps
- [ ] `src/textures.ts` — procedural 16-bit Super Bomberman pixel-art sprite sheets (White/Red/Green/Gold Bombers with directional walk/idle/KO frames, 2.5D steel & brick tiles, animated bombs, cross-beam flames, power-up tiles)
- [ ] `src/sfx.ts` — optional WebAudio retro SNES synth SFX (bomb drop, explosion boom, brick crumble, power-up jingle, victory fanfare)
- [ ] `src/ArenaScene.ts` — Phaser 3 `Scene` with smooth grid-to-grid tweens, bomb fuse spark emitters, brick-shatter debris particles, camera shake, fog-of-war mask, danger ETA overlay, and hover cell inspector
- [ ] `index.html`, `src/main.ts`, `src/styles.css` — Play vs Bots, Watch Live Bots, Saved Replays, and Tournament Scoreboard tabs
- [ ] Wire `web_game.py` to serve `web/dist/` static assets when built
- [ ] Add Super Bomberman "Hurry Up!" collapsing ring + longer `--max-steps 200+` tournament option
