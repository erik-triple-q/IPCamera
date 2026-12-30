# Changelog

Alle noemenswaardige wijzigingen aan dit project staan in dit bestand.

Het formaat is gebaseerd op [Keep a Changelog](https://keepachangelog.com/nl/1.1.0/) en dit project volgt [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Technische documentatie in `docs/` (configuratie, deployment, architectuur) en `CONTRIBUTING.md`, gescheiden van de functionele README.
- Instelling "Weergave → Gelijke tegels (16:9)" om alle live-tegels weer even groot te tonen; de keuze wordt per apparaat in de browser onthouden.
- Globale instelling **Opname-audio** onder Instellingen (`mode`, `sample_rate`, `bitrate`, ook via `IPCAM_RECORDING_AUDIO_*`) voor het vastleggen van geluid in MP4-opnames.
- Achtergrond-pre-codering en persistente H.264 compat-cache (`data/compat_cache/`, max. 30 clips) voor HEVC-opnames, plus een laadindicator in de opnamespeler.
- Optionele **Silero VAD v5.1.2 ONNX** spraakbevestiging per camera (`vad_enabled`, `vad_threshold`, `scripts/install_silero_vad.sh`, `make install-vad`) die in `volume`-modus niet-spraak blokkeert en in `ai`/`ai_or_volume`-modus spraak aanscherpt zonder overige AI-klassen te blokkeren.
- **Live Audio Calibration View** in `/settings` met een 30-seconden rolling dBFS-sparkline (RMS, pieken boven grens in rood, live drempellijn, ruisvloer en `Reset`-knop).
- **Camera-offline & herstelmeldingen** (passieve `/dev/shm`-check met `go2rtc`-fallback, 60s opstart-grace, instelbare offline-wachttijd `30–600s` in `/settings`, 2-check herstel-hysterese, live dashboard-alerts via `/ws/audio-levels`, statusbadges in `/info` en uitgebreide `/health` met `db_ok`/`online_cameras`/`offline_cameras`).
- `make logs-pi` target en uitgebreide Raspberry Pi 5 deployment-gids in `docs/deployment.md` (unattended SSH-key setup en `/etc/fstab` USB-SSD/NVMe bind-mounts).
- Zero-dependency frontend-testsuite (`make test-js` / `node --test tests/frontend/*.mjs`) voor browsercompatibiliteit (`playback-compat.js`) en audio-sparkline (`audio-sparkline.js`).
- Optionele **ONVIF Event Integration (PullPoint)** per camera via zero-dependency SOAP 1.2 client (`motion`, `person`, `pet`, `vehicle`), met WS-UsernameToken klokcompensatie, HTTP Digest fallback, SSRF same-host pinning en 512 KiB XML-limiet, onafhankelijke `holder="onvif"` opnamekoppeling met 1s opname-watcher, 4e **ONVIF**-tab in `/settings` (incl. merk-poortpresets en **Test ONVIF** topic-discovery), live badges op `/`, triggerlabels op `/recordings` en Nederlandse meldingslabels.

### Changed

- Header op alle pagina's gelijk: vaste tabs (Live · Opnames · Instellingen · Info) met onderstreping, één compact statusblok (verbinding, opslagbalk, camera's) en Uitloggen als icoonknop. "PiP alle" staat nu in de dashboardbalk van Live.
- Alle pagina's gebruiken dezelfde paginabreedte (max. 1680px); Instellingen toont secties met titel links en velden rechts, Info gebruikt twee kolommen op brede schermen.
- Camerakaarten tonen de naam altijd volledig (titel- en bedieningsrij onder elkaar op smalle tegels); de status luidt nu kort "REC · …".
- Nieuw lettertype IBM Plex Sans met IBM Plex Mono; labels staan nu in de gewone letter met tabulaire cijfers, mono alleen nog voor tijden, duur en meetwaarden. Labels hebben meer binnenruimte.
- Opnamelijst: cameranaam op een eigen regel, triggerlabels neutraal met een kleurmarkering, duur rechts uitgelijnd en de verwijderknop in een eigen kolom (zichtbaar bij hover/focus, altijd op touch).
- README herschreven voor een publiek open-sourceproject; `SECURITY.md` uitgebreid met threat model en deployment-checklist.
- Deploy-doel (`PI_HOST`, `PI_DIR`) wordt nu uit `.env` gelezen, zodat hostnamen buiten git blijven.
- Testdata gebruikt generieke cameranamen en documentatie-IP-adressen (`192.0.2.0/24`) in plaats van echte hardware.
- De geluidsschuif op de live-tegel werkt nu hetzelfde als in Instellingen en beweegt mee met de drempelmarkering in de meter: links "Ook zacht geluid", rechts "Alleen hard geluid". In plaats van een percentage tonen beide nu de drempel in dBFS en het geluidsniveau in woorden én dBFS.
- De beeldschuif in Instellingen gebruikt nu eigen omschrijvingen (bv. "Hoog (ook verder weg)") in plaats van de geluidsteksten, en loopt net als de geluidsschuif van gevoelig (links) naar streng (rechts). Het percentage is vervangen door de minimale herkenningszekerheid (bv. "≥ 55% zeker").
- De pre-roll buffer slaat nu ruwe keyframe-aligned Matroska-segmenten (`.mkv`, `-c copy`) op zonder idle hercodering; alle opnames (ook handmatig met chunking) lopen via hetzelfde bufferpad en worden bij samenvoegen één keer schoon naar AAC met `aresample=async=1:first_pts=0` gecodeerd.
- `shm_size` in `deploy/docker-compose.yml` verhoogd van `256m` naar `512m` voor extra ruimte in `/dev/shm`.
- `VisionMonitorService` gebruikt nu een persistente lage-FPS `ffmpeg`-stream (`FfmpegFrameSource`, 1 thread, `mpjpeg`, max `640px` breed) i.p.v. herhaalde cold-start `/api/frame.jpeg`-calls op `go2rtc`.
- Raspberry Pi 5 performance- en flash-optimalisaties: gedeelde `httpx`-pool op `go2rtc`, gethrottlede WebSocket-broadcast (5 Hz + timeout-bescherming), gedeelde `ai_inference_lock` op ONNX-sessies met `allow_spinning=0`, geoptimaliseerde Docker build-laagvolgorde, SQLite `WAL` + `file_size_bytes`-kolom + `PRAGMA synchronous=NORMAL`, en pre-roll `/dev/shm` spill-to-disk/orphan-cleanup.
- `src/ipcamera/delivery/app.py` opgesplitst in een getypeerde `AppContext` en 5 gerichte FastAPI-routers (`pages_auth`, `setup`, `cameras`, `clips`, `streams`); getrackte achtergrond-notificaties (`BackgroundTaskGroup`) en schone `lifespan` shutdown-volgorde met `stop_grace_period: 15s` / uvicorn `--timeout-graceful-shutdown 10`.
- Cross-browser & mobiele compatibiliteit: adaptieve live fallback (`HEVC MSE → H.264 MSE → Safari HLS / fMP4`), eenmalige `?compat=1`/HLS-retry op opnames, CSP-conforme statische `/static/pip-worker.js`, mobiele `toBlob`-snapshots met Share Sheet, 35 MiB deelgrens, iOS fullscreen-resume en achtergrondtab WS-pauze.

### Fixed

- Live-tegels nemen standaard de beeldverhouding van de camerastream over, zodat 4:3-camera's (zoals de RLC-520A en MPS5020) niet langer zwarte balken links en rechts tonen.
- Een onbereikbare camera wordt niet meer eindeloos snel opnieuw geprobeerd: na 3 pogingen toont de tegel "Niet bereikbaar" en volgt elke minuut één stille controle (direct bij netwerkherstel, tabfocus of "Opnieuw proberen"), zodat de stream vanzelf terugkomt.
- De drempelmarkering in de geluidsmeter volgt de schuif nu direct, ook in Auto-modus, in plaats van terug te springen naar de oude waarde tot er is opgeslagen. Op de live-tegel past de schuif in Auto-modus nu de gevoeligheid aan in plaats van een vaste drempel die daar niet gebruikt werd.
- Auto-drempel: "Alleen hard geluid" betekent nu echt hard geluid (−15 dBFS). Voorheen lag de strengste stand maximaal 22 dB boven het achtergrondgeluid, waardoor in een stille kamer zingen of praten al een opname startte. De standaardstand blijft vrijwel gelijk.
- Handmatige opnames stoppen niet langer na ~5 seconden en produceren geen ruis meer op G.711-camera's doordat `.mkv` pre-roll en `.mp4` niet langer worden gemengd; bij `copy`-modus op niet-AAC bronnen wordt automatisch teruggeschakeld naar AAC.
- Zwart beeld en trage start bij het afspelen van HEVC-opnames op iOS Safari opgelost door getranscodeerde H.264 `+faststart` MP4's via `FileResponse` (met `HTTP 206 Partial Content` / `Range`-ondersteuning) en videocodec-caching uit te serveren.
- LAN HTTP-login (`403 Forbidden` op aangepaste poort) opgelost via `Referrer-Policy: same-origin` en expliciete `Sec-Fetch-Site: same-origin`-ondersteuning bij `Origin: null`.
- `go2rtc` `write: broken pipe` op trage substreams opgelost door `SNAPSHOT_TIMEOUT_SECONDS = 10.0` in te stellen; verlopen browser-/PWA-sessies worden bij `401` direct doorgestuurd naar `/login` met exponentiële WS-backoff.
- Stilzwijgend wegvallen van AAC-audio op RTSP-camera's zonder keyframe-vlag op audio-packets (zoals Reolink RLC-520A) opgelost door `-copyinkf:a` mee te geven bij audio stream-copy in de pre-roll buffer, opnames, segment-concat en H.264 compat-transcoder.

### Security

- De go2rtc-API (`1984`) en RTSP-relay (`8554`) luisteren nu alleen op `127.0.0.1`; voorheen kon iedereen op het netwerk de app-login omzeilen en camerawachtwoorden uitlezen.
- Sessietokens cryptografisch gebonden aan wachtwoord en `session_epoch` (echte intrekking bij uitloggen of wachtwoordwijziging), in-memory login rate-limiter, body-size caps, strikte CSP (`script-src 'self'`, `worker-src 'self'`, lokaal gehoste IBM Plex-fonts) en CSRF/Origin-checks op muterende routes en WebSockets.
- SSRF-bescherming (`network_guard`) voor uitgaande notificatie-/camera-targets, atomaire `0600`-rechten op `go2rtc.yaml` en SQLite-bestanden, en Docker-hardening (`read_only: true`, `cap_drop: [ALL]`, `no-new-privileges:true`, `pids_limit: 256`, `mem_limit: 2g`, `init: true`).

[Unreleased]: ../../commits/main
