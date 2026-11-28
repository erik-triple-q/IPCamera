# Changelog

Alle noemenswaardige wijzigingen aan dit project staan in dit bestand.

Het formaat is gebaseerd op [Keep a Changelog](https://keepachangelog.com/nl/1.1.0/) en dit project volgt [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Technische documentatie in `docs/` (configuratie, deployment, architectuur) en `CONTRIBUTING.md`, gescheiden van de functionele README.
- Instelling "Weergave → Gelijke tegels (16:9)" om alle live-tegels weer even groot te tonen; de keuze wordt per apparaat in de browser onthouden.

### Changed

- README herschreven voor een publiek open-sourceproject; `SECURITY.md` uitgebreid met threat model en deployment-checklist.
- Deploy-doel (`PI_HOST`, `PI_DIR`) wordt nu uit `.env` gelezen, zodat hostnamen buiten git blijven.
- Testdata gebruikt generieke cameranamen en documentatie-IP-adressen (`192.0.2.0/24`) in plaats van echte hardware.

### Fixed

- Live-tegels nemen standaard de beeldverhouding van de camerastream over, zodat 4:3-camera's (zoals de RLC-520A en MPS5020) niet langer zwarte balken links en rechts tonen.

### Security

- De go2rtc-API (`1984`) en RTSP-relay (`8554`) luisteren nu alleen op `127.0.0.1`; voorheen kon iedereen op het netwerk de app-login omzeilen en camerawachtwoorden uitlezen.

[Unreleased]: ../../commits/main
