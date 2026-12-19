# SpoolBunker

Voorraadbeheer voor 3D-printfilament: rollen, locaties, prijzen, minimumvoorraad,
Bambu Lab-printers met AMS en de FV Scale-weegschaal.

## Openen
Via **SpoolBunker** in de zijbalk. Je bent automatisch ingelogd met je Home Assistant-account.
- **Beheerders** (optie): HA-gebruikersnamen die beheerder zijn. Leeg laten = de eerste die de app opent wordt beheerder.
- **Standaardrol**: rol voor alle andere HA-gebruikers. Aanpassen kan later in de app onder Instellingen > Gebruikers.

## Telefoon-app en weegschaal
Poort **8000** staat open: `http://<ip-van-home-assistant>:8000`.
Daar log je in met gebruikersnaam en wachtwoord. Een wachtwoord stel je in via Instellingen > Account
(in de app via de zijbalk). De weegschaal koppel je met `http://<ip-van-home-assistant>:8000`.

## Monitor (rond printerschermpje)
Bij **Instellingen > Monitoren** koppel je een SpoolBunker Monitor met een eenmalige code. De monitor mag in een ander
netwerk staan: hij belt zelf naar het https-adres van je SpoolBunker (poort 8000 achter bijvoorbeeld Nginx
Proxy Manager). Hij kan alleen de printerstatus lezen, en de spoelvoorraad als je dat per
monitor toestaat. Met firmware 2.1 of nieuwer pas je de monitor daarna aan onder **Monitoren** in het menu,
zonder naar de monitor zelf te gaan.

## MQTT
Is de Mosquitto-app geïnstalleerd, dan wordt MQTT automatisch ingesteld. De sensoren en het
gebeurtenis-entiteit verschijnen vanzelf in Home Assistant.

## Updaten
Instellingen > Systeem > **Update installeren** en kies `filamentvoorraad-<versie>.tar.gz`
(hetzelfde bestand als voor Proxmox en Docker). Er wordt eerst een back-up gemaakt; bij een fout
gaat de app automatisch terug naar de vorige versie.

## Verhuizen van de lokale app naar de GitHub-versie
De versie uit GitHub is voor Home Assistant een andere app dan de lokale (andere map voor de gegevens).
1. Lokale app: Instellingen > Systeem > **Met foto's (zip)** downloaden.
2. GitHub-versie installeren en starten, inloggen.
3. Instellingen > Systeem > **Back-up terugzetten** en kies de zip.
4. Werkt alles, dan kun je de lokale app verwijderen.

## Gegevens en back-up
Alles staat in de app-map `/data` en gaat mee in de back-ups van Home Assistant.
