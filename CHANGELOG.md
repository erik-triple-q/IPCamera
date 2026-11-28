# Changelog

Alle noemenswaardige wijzigingen aan dit project staan in dit bestand.

Het formaat is gebaseerd op [Keep a Changelog](https://keepachangelog.com/nl/1.1.0/) en dit project volgt [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Technische documentatie in `docs/` (configuratie, deployment, architectuur) en `CONTRIBUTING.md`, gescheiden van de functionele README.
- Instelling "Weergave → Gelijke tegels (16:9)" om alle live-tegels weer even groot te tonen; de keuze wordt per apparaat in de browser onthouden.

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

### Fixed

- Live-tegels nemen standaard de beeldverhouding van de camerastream over, zodat 4:3-camera's (zoals de RLC-520A en MPS5020) niet langer zwarte balken links en rechts tonen.
- Een onbereikbare camera wordt niet meer eindeloos snel opnieuw geprobeerd: na 3 pogingen toont de tegel "Niet bereikbaar" en volgt elke minuut één stille controle (direct bij netwerkherstel, tabfocus of "Opnieuw proberen"), zodat de stream vanzelf terugkomt.
- De drempelmarkering in de geluidsmeter volgt de schuif nu direct, ook in Auto-modus, in plaats van terug te springen naar de oude waarde tot er is opgeslagen. Op de live-tegel past de schuif in Auto-modus nu de gevoeligheid aan in plaats van een vaste drempel die daar niet gebruikt werd.
- Auto-drempel: "Alleen hard geluid" betekent nu echt hard geluid (−15 dBFS). Voorheen lag de strengste stand maximaal 22 dB boven het achtergrondgeluid, waardoor in een stille kamer zingen of praten al een opname startte. De standaardstand blijft vrijwel gelijk.

### Security

- De go2rtc-API (`1984`) en RTSP-relay (`8554`) luisteren nu alleen op `127.0.0.1`; voorheen kon iedereen op het netwerk de app-login omzeilen en camerawachtwoorden uitlezen.

[Unreleased]: ../../commits/main
