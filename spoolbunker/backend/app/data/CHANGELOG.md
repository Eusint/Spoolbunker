# Wijzigingen

## 3.16.0

**Barcodescanner (Bluetooth of USB)**
- Een losse barcodescanner, zoals een Datalogic, werkt nu overal in de app: bij Doos scannen, het ontvangen van bestellingen, inventariseren, uitlenen en op elke pagina.
- Je hoeft geen veld aan te klikken: scan gewoon. Staat er geen scanvenster open, dan opent SpoolBunker wat je scant (rol, artikel of doos). Op *Rol toevoegen* werkt een scan als *Doos scannen*.
- Het scanvenster onthoudt per apparaat dat je een scanner gebruikt en opent dan de camera niet meer. Wisselen kan met één tik.
- Dezelfde doos twee keer snel achter elkaar scannen telt nu ook twee keer.

**Bambu Lab-kleurcodes**
- Vul bij een rol of filament de kleurcode in (bijv. 10100) en de juiste kleur, kleurnaam en het materiaal worden meteen ingevuld, ook bij tweekleurige en verloopkleuren. De kleuren komen uit de officiële lijst van Bambu Lab (342 codes).
- Het veld staat nu direct bij Kleur, niet meer verstopt onder *Meer details*.
- Alleen een kleurcode ingevuld bij een Bambu Lab-rol? Dan vult SpoolBunker de rest ook zelf aan.

## 3.15.0

**Monitor aanpassen vanuit SpoolBunker**
- Is er een monitor gekoppeld, dan staat **Monitoren** in het menu (net als Printers). Daar pas je per monitor de printers, pagina's, kleuren, sensoren, naam, tijdzone en draaiing aan, met hetzelfde voorbeeld als op de monitor zelf. Herstarten kan ook.
- De monitor haalt de wijzigingen zelf op, ook vanuit een ander netwerk. Je ziet of hij ze al heeft overgenomen.
- Veilig: de monitor neemt alleen instellingen over van het SpoolBunker-adres waarmee hij gekoppeld is, met zijn eigen sleutel, met dezelfde licentie als bij het koppelen, en ondertekend met een geheime sleutel die alleen deze monitor en SpoolBunker kennen. Wifi, het wachtwoord van de monitor en Home Assistant zijn nooit op afstand te wijzigen.
- Nodig: monitorfirmware 2.1 of nieuwer, en de monitor één keer opnieuw koppelen. Op de monitor zelf kun je het uitzetten (Bronnen > SpoolBunker).
- Koppelen staat nu bij **Instellingen > Monitoren**.

**Alles gelijk**
- De Proxmox/Docker-versie en de Home Assistant-versie hebben weer precies dezelfde functies: monitoren (uit 3.14) en projecten, restjes, snelknop, startgids, maandoverzicht en het rustiger menu (uit 3.13).

## 3.14.0

**SpoolBunker Monitor**
- Koppel een rond printerschermpje (ESP32-C3 met GC9A01-display). Het toont status, voortgang, eindtijd, temperaturen, lagen, het gebruikte filament en hoeveel er nog op de rol zit.
- De monitor hoeft **niet in hetzelfde netwerk** te staan: hij maakt zelf verbinding met het internetadres van je SpoolBunker. Er hoeft thuis niets open bij de monitor.
- Koppelen gaat met een eenmalige code (15 minuten geldig). Elke monitor krijgt een eigen sleutel waarmee hij alleen de printerstatus kan lezen, niet je voorraad of instellingen. Ontkoppelen trekt die sleutel direct in.
- Een monitor kan alle printers om de beurt tonen, of een vaste printer.
- De monitor kan de spoelvoorraad voorbij laten komen. Dat zet je per monitor aan (*Mag ook de spoelvoorraad tonen*).

## 3.13.0

**Rustiger menu**
- Het menu toont nu alleen de belangrijkste onderdelen. Zelf vastpinnen (☆) wat je vaak gebruikt; de rest staat onder *Meer*.
- Nieuwe snelknop (⚡ / *Snel* onderin): scannen, verbruik afboeken, rol wegen, rol of artikel toevoegen en *Past dit nog?* in één tik.

**Instellingen**
- Zoekveld bovenaan Instellingen: typ bijvoorbeeld "stroom" of "push" en spring direct naar de juiste instelling.
- *Functies*: zet onderdelen die je niet gebruikt uit (bijv. uitlenen, inkoop, labels, droogboxen). Ze verdwijnen dan uit menu en overzicht.

**Startgids**
- Nieuwe gebruikers zien op het overzicht een korte checklist: locaties, printer, eerste rol, meldingen en vrienden. Vinkt zichzelf af.

**Projecten**
- Groepeer prints in een project (bijv. "Cosplay helm") en zie totaal gram, printtijd en kosten, en welke rollen gebruikt zijn.
- Kies bij een printer een actief project: nieuwe prints komen er automatisch bij. Losse prints kun je in de printgeschiedenis aan een project koppelen.

**Restjes en "Past dit nog?"**
- Overzicht van bijna lege rollen. Vul in hoeveel gram een print nodig heeft en zie welke rollen genoeg hebben, de kleinste eerst, zodat restjes opgaan.

**Maandoverzicht**
- Op de 1e van de maand een melding met je verbruik, aantal prints, kosten, wat binnenkort op is en wat uitgeleend is. Uit te zetten bij Instellingen → Algemeen.

**Wat is er nieuw**
- Na een update zie je één keer wat er veranderd is. Later teruglezen: Instellingen → Systeem → *Wat is er nieuw*.

## 3.12.0

**Voorraad bij vrienden**
- In het menu onder Voorraad staat nu **Bij vrienden**: alles wat je gekoppelde vrienden met je delen, in dezelfde indeling (Filament per materiaal, Platen, Nozzles & hotends, Onderdelen …), met per regel van wie het is en een knop om het te vragen.

**Rolgeschiedenis**
- Bij een rol zie je onder *Verloop* een grafiek van het gewicht door de tijd, en in welke prints de rol is gebruikt (met gram en kosten).

**Voorspelling**
- SpoolBunker rekent uit wanneer een filament op is, op basis van je verbruik van de afgelopen 60 dagen. Nieuw overzichtsblok *Binnenkort op* (aanzetten via Overzicht aanpassen).
- Optioneel: filament dat binnen X dagen op is automatisch op de bestellijst (Instellingen → Algemeen → Voorspelling en kosten).

**Kosten per print**
- Elke print krijgt kosten: filament (gebruikte gram × kostprijs van de rol) + stroom (printtijd × vermogen × stroomprijs). Zichtbaar bij de printgeschiedenis van een printer en bij de rol.
- Stroomprijs instellen bij Instellingen → Algemeen; vermogen per printer bij de printer (standaard per model).

**Droogbox-sensoren**
- Koppel een luchtvochtigheids- en temperatuursensor uit Home Assistant aan een droogbox (Locaties → druppel-knop). Je ziet de waarden bij de locatie en in het nieuwe overzichtsblok *Droogboxen*, en krijgt een melding als de luchtvochtigheid boven je grens komt.
- In de Home Assistant-add-on werkt dit vanzelf; bij Proxmox/Docker vul je bij Instellingen → Home Assistant het adres en een token in.

**Offline**
- Geen verbinding? De app toont de laatst bekende voorraad, met een balk onderin. Verbruik afboeken, wegen, verplaatsen en artikelen bijwerken wordt bewaard en verstuurd zodra er weer verbinding is.

**Aankondigingen**
- Berichten van de ontwikkelaars (bijvoorbeeld een nieuwe versie) verschijnen als melding en als balk bovenaan het overzicht. Wegklikken kan.

## 3.11.1

**Pushmeldingen**
- Opgelost: op de iPhone (en soms andere toestellen) kwam de testmelding niet aan. Apple weigerde de afzender `admin@spoolbunker.local`; SpoolBunker gebruikt nu automatisch een geldig adres (je eigen https-adres als dat bij Instellingen → Algemeen is ingevuld) en een kortere geldigheid van de ondertekening.
- Na een verhuizing, een teruggezette back-up of een nieuwe installatie hoort het abonnement van een toestel soms nog bij een oude sleutel. De app herkent dat nu en meldt het toestel vanzelf opnieuw aan.
- **Testmelding** laat per toestel zien of het gelukt is, en zo niet, waarom (pushdienst niet bereikbaar, toestel afgemeld, afzender geweigerd …).

## 3.11.0

- **Foutrapporten**: gaat er iets mis (op de server of in de app), dan krijgen de ontwikkelaars automatisch en anoniem de soort fout en de plek in de code. Geen namen, voorraad of instellingen; e-mailadressen, getallen en teksten tussen aanhalingstekens worden eruit gehaald. Uit te zetten bij Instellingen → Licentie.
- **Gebruik per functie**: de dagelijkse anonieme statistieken tellen nu ook welke schermen gebruikt worden en welke functies aan staan (printers, weegschalen, back-up enz.), alleen als aantallen.
- Bij een onverwachte fout krijg je nu een nette melding in plaats van een lege pagina.

## 3.10.0

- **Licentie aangepast op de hub?** Verandert de naam of de looptijd van je licentie (bijvoorbeeld een verlenging), dan neemt SpoolBunker de nieuwe code binnen een uur vanzelf over, ook als de oude code al verlopen is. Je krijgt daar een melding van.

## 3.9.0

**Ontwikkelaarshub**
- Ontwikkelaars krijgen naast *Meldingen bekijken* een knop **Ontwikkelaarshub**. Die opent de hub in een nieuw tabblad en logt je automatisch in met je naam en licentie. Het adres van de centrale server blijft verborgen: alles loopt via je eigen SpoolBunker.
- Wat je in de hub mag (meldingen, statistieken, licenties, systeem) stelt de beheerder per ontwikkelaar in.

**Meldingen**
- Past een ontwikkelaar de status aan of zet hij *opgelost in versie*, dan krijg je daar een bericht over. In het gesprek bij *Mijn meldingen* staat het als aparte notitie.
- Wordt een melding aan jou toegewezen, dan krijg je een melding.

**Statistieken**
- Eén keer per dag stuurt SpoolBunker anonieme aantallen naar de centrale server: gebruikers, talen, rollen, platen, hotends, onderdelen, vriendkoppelingen, locaties en de soort installatie. Er gaan geen namen of andere gegevens mee.
- Je gekozen taal wordt nu in je profiel bewaard en is daardoor op al je apparaten gelijk.

## 3.8.1

- De centrale server (hub) staat nu op een eigen adres, los van de app.
- **Verhuisbaar**: verhuist de centrale server later naar een ander adres, dan nemen alle installaties het nieuwe adres automatisch (versleuteld) over; daar is geen nieuwe app-versie voor nodig.

## 3.8.0

**Hulp & feedback**
- Nieuwe knop **Hulp & feedback** onderaan in de zijbalk (telefoon: onder *Meer*). Meld een bug, idee, spelfout of vraag, met ernst, omschrijving en een **schermafbeelding van het scherm waar je was**.
- **Aantekeningen** op de schermafbeelding: pen, cirkel, pijl, kader, tekst en vervagen (om iets onleesbaar te maken), in vijf kleuren, met ongedaan maken.
- Elke melding krijgt een **doorlopend volgnummer** (SB-0100, SB-0101 …) van de centrale SpoolBunker-server, voor alle installaties samen.
- Bij *Mijn meldingen* zie je de status en kun je berichten uitwisselen met de ontwikkelaars; antwoorden komen ook binnen als melding.
- Geen verbinding? De melding wordt bewaard en automatisch verstuurd zodra het weer kan.
- Werkt overal: zelf gehost, Docker, Home Assistant en als telefoon-app (PWA). De browser praat nooit rechtstreeks met de centrale server; dat doet je eigen SpoolBunker-server.

**Meldingen bekijken (ontwikkelaars)**
- Alleen zichtbaar als je licentie op de centrale server als ontwikkelaar is toegewezen (en je beheerder bent). Anderen zien deze knop en de meldingen van anderen niet.
- Filteren (open, mij toegewezen, in behandeling, opgelost), zoeken, status, ernst, soort, toewijzen aan een ontwikkelaar, *opgelost in versie*, accorderen/afwijzen en een gesprek met de melder. Nieuwe meldingen en reacties komen binnen als melding.

**Gedeelde barcodedatabase**
- Scan je een doos die SpoolBunker nog niet kent, dan wordt ook in de centrale barcodedatabase gezocht. Barcodes die je zelf koppelt, worden (alleen productgegevens, geen voorraad) gedeeld, zodat nieuwe gebruikers minder hoeven in te vullen.
- Per licentie in of uit te schakelen op de centrale server: meldingen, barcodes opzoeken en barcodes bijdragen.

## 3.7.0

**Verzoeken van vrienden afhandelen**
- Een spoedverzoek van een vriend kun je nu **uitlenen**, **verkopen** of **afwijzen** (melding → *Accepteren of afwijzen*, of Uitlenen → *Verzoeken van vrienden*). Je kiest welke rol(len) je meegeeft; aangebroken en oudste rollen staan bovenaan.
- **Uitlenen**: de rol staat bij jou als *uitgeleend aan* en bij je vriend automatisch als *geleend van*, met de terugbrengdatum. Meldt een van beiden *Terug*, dan wordt het aan beide kanten bijgewerkt.
- **Verkopen**: de rol komt automatisch in de voorraad van je vriend (met prijs en jou als leverancier). Bij jou staat hij onder *Verkocht, wacht op betaling* tot je op *Betaald* tikt; daarna gaat de rol naar het archief en ziet je vriend dat de betaling is verwerkt.
- **Afwijzen**: je vriend krijgt een melding met je bericht.
- Bij *Mijn verzoeken* zie je de status van je eigen verzoeken.
- Leen je handmatig iets uit aan een gekoppelde vriend, dan staat het nu ook bij hem als geleend. Lukt dat niet (vriend offline), dan probeert de app het elk uur opnieuw. Ook bestaande uitleningen aan gekoppelde vrienden worden zo alsnog doorgegeven.

**Huisstijl**
- Alle groentinten zijn nu **#18800C** en alle grijstinten zijn afgeleid van **#B2B2B2** (neutraal grijs in plaats van groengrijs), ook in het logo, het app-icoon en de favicon.

**Talen**
- Taalkeuze: **Nederlands, English, Deutsch, Polski** (Instellingen → Account → Taal, en op het inlogscherm). De keuze geldt per gebruiker op al je apparaten.
- Vertaald: menu, knoppen, inloggen, licentie en de meeste vaste teksten. De overige schermen en de meldingen volgen in volgende versies; tot dan blijven die Nederlands.

## 3.6.0

- **Camerabeeld van de printer** in SpoolBunker: bij Printers zie je het live beeld van de printercamera in de kaart, en met een tik groot. Werkt rechtstreeks via je netwerk (geen cloud) voor Bambu Lab P1P, P1S, A1 en A1 mini, met ongeveer één beeld per seconde (zoveel levert de printer).
- Per printer *Camera verbergen* / *Camera tonen*. De verbinding met de camera staat alleen open zolang iemand kijkt.
- Vereist op de printer: LAN-modus of *LAN Only Liveview* aan. Bij een probleem toont de app wat er mis is (toegangscode, printer uit, LAN Liveview uit).
- X1-serie (X1C, X1E) gebruikt een andere videostroom; die volgt later.

## 3.5.0

- **Doos scannen slimmer**: een barcode die je één keer hebt gebruikt, herkent SpoolBunker daarna altijd. Bij de volgende doos zijn filament, soort (refill/spoel), gewicht, prijs, leverancier en locatie al ingevuld; alleen nog het aantal controleren.
- **Herkennen via vrienden**: kent jouw SpoolBunker een barcode nog niet, dan vraagt hij het aan je gekoppelde vrienden. Heeft een vriend die doos al eens gescand, dan worden merk, materiaal, kleur, kleurcode, gewicht en soort voor je ingevuld (alleen productgegevens, geen voorraad).
- **Ingebouwde barcodelijst**: begint met Bambu Lab PLA Basic Zwart refill (10101) en wordt per versie aangevuld.
- Heb je het filament al, maar nog niet met deze barcode, dan wordt hij meteen gekoppeld.

## 3.4.0

- **Licentie**: SpoolBunker werkt alleen met een geldige licentiecode, voor alle installatievormen (Proxmox, Docker, Home Assistant en gehost). Zonder code kun je alleen inloggen en de code invoeren (alleen een beheerder).
- De code wordt in de app zelf gecontroleerd (ondertekend, werkt zonder internet). Met looptijd per maand, jaar, meerdere jaren of levenslang; 14 dagen van tevoren een waarschuwing op het overzicht en na de vervaldatum nog 7 dagen bruikbaar.
- Instellingen → **Licentie**: pakket, op naam van, geldig tot, licentienummer en installatie-ID; code vervangen (verlengen) of verwijderen. Klaar voor een licentieserver: eens per maand online controleren of een code is ingetrokken (zonder verbinding blijft hij werken).
- Gehoste installaties kunnen de code meegeven via de omgevingsvariabele `SB_LICENSE`.
- Licentievoorwaarden toegevoegd (`LICENSE`).

## 3.3.0

- **Installeren via GitHub**: SpoolBunker kan nu als repository aan Home Assistant worden toegevoegd (App-winkel → ⋮ → Repositories). Nieuwe versies verschijnen dan vanzelf als update in Home Assistant.
- **Back-up terugzetten** in Instellingen → Systeem: een `.db` of back-up-zip (ook die van de NAS). De huidige gegevens worden eerst apart bewaard; de app herstart daarna vanzelf. Handig om te verhuizen, bijvoorbeeld van de lokale app naar de GitHub-versie.
- **Back-up met foto's** downloaden als zip, naast de losse database.

## 3.2.0

- **Soort rol** bij het toevoegen: *Refill* (zonder spoel), *Herbruikbare spoel* (spoel die je bewaart voor een refill) of *Vaste spoel* (gaat weg als hij leeg is). Optioneel. De laatst gekozen soort wordt per filament onthouden en de volgende keer voorgeselecteerd.
- Zichtbaar bij de rol, in de lijst met rollen en op het label; achteraf te wijzigen via *Wijzigen*.
- Bij een geüploade bestelling herkent de app "Refill" en "with spool" automatisch; bij het controleren kun je de soort per regel aanpassen. Rollen die je inscant krijgen die soort mee.
- **Zelfde kleurcode, andere soort**: refill en rol met spoel blijven hetzelfde filament (één voorraad en één minimum), maar elke rol heeft zijn eigen soort. In de voorraad zie je per kleur bijv. "2 refill · 1 herbruikbare spoel".
- **Barcodes onthouden de soort**: de doos van een refill heeft een andere barcode dan die van een rol met spoel. Scan je een barcode die de app nog niet kent, en staat dezelfde kleur als refill én met spoel in de bestelling, dan vraagt de app één keer welke het is en onthoudt dat. Bij *Toevoegen → Doos scannen* wordt de soort dan ook meteen goed gezet.

## 3.1.1

- **Nieuwe naam: SpoolBunker** (was Spoolcrew). Overal aangepast: app, inlogscherm, koppelpagina, telefoon-app (PWA), browsertabblad, Home Assistant-app en de handleidingen. Het icoon blijft hetzelfde; het logo heeft de tekst "Spool" + "Bunker" en de slogan "One bunker full of filament, for you and your friends". De bestanden in `docs/logo/` heten nu `spoolbunker-…`.
- Back-ups heten nu `spoolbunker-backup-…`. Oude `spoolcrew-backup-…`-bestanden op de NAS tellen gewoon mee bij het opruimen.
- Technische namen (map `filamentvoorraad`, MQTT-topics, het pakketbestand) blijven gelijk, zodat updates en automatiseringen blijven werken.

## 3.1.0

**Statistieken**
- Periode kiezen: week, 2 weken, maand, 3 maanden, 6 maanden, jaar of 2 jaar. Korte periodes per dag, 3 maanden per week, langer per maand.
- Veel meer informatie: verbruik t.o.v. de vorige periode, gemiddeld per dag, kosten per dag, gemiddelde inkoopprijs per kg, rollen erbij en leeg, hoe lang een rol gemiddeld meegaat, verbruik per merk, per kleur, per weekdag en per manier van registreren, voorraad per locatie, en printuren, prints en slagingspercentage per printer.

**Minimum- en streefvoorraad per filament (type + kleur)**
- Naast het minimum stel je nu een *streefvoorraad* in. Voorbeeld: zwart minimum 10 en streef 15, rood minimum 3, blauw minimum 2.
- Zakt de voorraad onder het minimum, dan krijg je een melding en komt het op de bestellijst: minimaal aanvullen tot het minimum, met het advies hoeveel je nodig hebt voor je streefvoorraad (één tik om dat aantal over te nemen).
- Nieuw tabblad **Inkoop → Voorraadniveaus**: alle filamenten per materiaal onder elkaar, minimum en streef direct invullen, of in één keer voor alle zichtbare (bijv. alle PLA Basic).

**Overzicht naar wens**
- Onder het overzicht staat *Overzicht aanpassen*. Iedere gebruiker kiest zelf welke tegels en blokken hij ziet en in welke volgorde. Dit wordt per gebruiker bewaard, op al je apparaten.
- Nieuwe blokken: verbruik en printuren deze week, statistieken van de afgelopen week, bestellingen onderweg en uitgeleend.

**Printers**
- Het menu-item *Printers* verschijnt pas als er een printer is toegevoegd. Printers toevoegen kan via Instellingen → Printers. Zonder printers staat Inkoop in de onderbalk op de telefoon.
- Tijdens het printen: grotere voortgangsbalk, starttijd, resterende tijd en geschatte eindtijd ("klaar om 16:45" of "morgen 07:10").
- **Printerstatistieken**: printuren, uren aan, percentage van de tijd aan het printen, aantal prints, gelukt/mislukt/gestopt, gemiddelde printduur, printuren per dag en een lijst met de laatste prints. De app telt vanaf nu zelf; je kunt de stand van de printer zelf als beginstand invullen, zodat het totaal klopt.

## 3.0.0

Grote update. Alles hieronder komt automatisch mee; bestaande gegevens blijven staan.

**Inkoop** (nieuw menu-item)
- **Bestellijst**: automatisch alles onder de minimumvoorraad, min wat al besteld is. Met aantallen, prijzen, link naar de juiste kleur in de webshop en eigen regels. *Geselecteerde besteld* maakt er een bestelling "onderweg" van.
- **Bestelling uploaden**: bevestigingsmail (.eml), PDF-factuur, webpagina of geplakte tekst. De app leest ordernummer, regels, kleurcodes, aantallen, prijzen, verzendkosten en korting uit. Jij controleert en past aan. Nieuwe filamenten worden direct aangemaakt.
- **Dozen scannen bij ontvangst**: scan elke doos en de rol staat meteen op voorraad, met stuksprijs inclusief een deel van de verzendkosten, de winkel en het ordernummer. Onbekende barcodes koppel je één keer aan een regel; daarna herkent de app ze. Je ziet wat er nog ontbreekt.
- **Prijsalarm**: dagelijkse prijscontrole in de webshop (Bambu Lab automatisch) en een melding bij een aanbieding op filament dat je gebruikt. Met prijsgeschiedenis per filament.
- **Groepsbestellingen** met vrienden: zij doen mee vanuit hun eigen Spoolcrew. Verzendkosten en korting worden naar verhouding verdeeld, je vinkt per persoon *betaald* aan, en je deelt het overzicht via WhatsApp.

**Scannen en labels**
- **Barcode/QR scannen** met de camera (knop bovenin): opent direct de rol, het filament of het artikel. Ook bij *Toevoegen* (doos scannen) en bij telrondes.
- **Labelprinters op het netwerk**: ZPL (Zebra e.d.), TSPL (TSC, Xprinter e.d.) en Brother QL rechtstreeks via poort 9100, plus het printvenster voor elke andere printer. Meerdere printers, labelformaat zelf in te stellen, testlabel en voorbeeld. Een label bevat filament, kleur, datum, ordernummer en een QR-code van de rol. Automatisch printen bij het inscannen van dozen kan per printer aan.

**Voorraad**
- **Telronde**: loop langs je kasten en scan alles; aan het eind zie je wat ontbreekt of extra is, en kun je kwijtgeraakte rollen archiveren en gewichten bijwerken.
- **Uitlenen en lenen**: wie heeft wat, tot wanneer, met een herinnering als het te laat is. Ook *geleend van*.
- **Reserveren**: zet een rol apart voor een project of persoon.
- **Oudste eerst**: bij meerdere dezelfde rollen staat de oudste bovenaan met het label *eerst gebruiken*, en je ziet hoe lang een rol al open is (waarschuwing na een in te stellen aantal dagen).
- **Kleur zoeken**: kies een kleur of maak een foto en tik erop; de app vindt de rollen die er het meest op lijken, ook bij vrienden.
- **Notities en beoordeling** per filament: sterren, printsnelheid en printnotities.
- **Statistieken**: verbruik en uitgaven per maand, meest gebruikt, per materiaal, en een voorspelling wanneer iets op is.

**Veiligheid**
- **Inloggen in twee stappen (2FA)** met een authenticator-app, plus 10 herstelcodes. Een beheerder kan 2FA van een gebruiker resetten. Mislukte inlogpogingen worden afgeremd.
- **Prullenbak en ongedaan maken**: na verwijderen verschijnt *Ongedaan maken*; verwijderde rollen, filamenten, artikelen en locaties blijven 30 dagen in de prullenbak.
- **Logboek**: wie heeft wat gewijzigd (voor beheerders).
- **Automatische back-up** naar je NAS via SMB (getest met de Synology-instellingen): dagelijks, met een in te stellen aantal back-ups, inclusief foto's. Met *Test verbinding* en *Nu back-up maken*.

**Meldingen**
- **Pushmeldingen op je telefoon**, ook als de app dicht is (Instellingen → Account). Vereist HTTPS; op de iPhone moet Spoolcrew op het beginscherm staan.
- Nieuwe meldingsoorten: aanbieding, uitlening te laat, bestelling binnen, groepsbestelling en back-up mislukt.

**Let op bij updaten**: deze versie heeft vier extra Python-pakketten nodig (segno, smbprotocol, pypdf, cryptography). De update installeert ze automatisch; de server heeft daarvoor even internet nodig. Lukt dat niet, dan blijft de oude versie gewoon draaien.

## 2.12.0

- **Nieuwe naam: Spoolcrew** (was Spoolbuddies). Hij staat overal: app, inlogscherm, koppelpagina, telefoon-app (PWA), browsertabblad, MQTT-apparaat, de Home Assistant-app (naam, zijbalk, logo) en de handleidingen.
- Het logo heeft nu de tekst "Spool" + "crew" en de slogan "3D-printvoorraad, samen met je crew". Het icoon blijft hetzelfde. De bestanden in `docs/logo/` heten nu `spoolcrew-…`.
- Technische namen blijven gelijk. Updates, automatiseringen, weegschalen en koppelingen met vrienden blijven dus werken.

## 2.11.0

- **Nieuwe naam: Spoolbuddies** (was Spoolmates). Hij staat overal: app, inlogscherm, koppelpagina, telefoon-app (PWA), browsertabblad, MQTT-apparaat in Home Assistant, de Home Assistant-app (naam en zijbalk) en de handleidingen. Het logo blijft hetzelfde, met in de tekst "Spool" + "buddies".
- De logobestanden in `docs/logo/` heten nu `spoolbuddies-…`.
- Technische namen blijven gelijk: map, pakketbestand, MQTT-topics, HA-app-slug en de data-map. Updates, automatiseringen, weegschalen en koppelingen met vrienden blijven dus werken.

## 2.10.1

- **Terugknop**: open je *Categorieën aanpassen* vanuit Voorraad, dan staat er bovenin een knop *‹ Voorraad*. Die blijft staan als je wisselt tussen tabbladen in Instellingen.
- **Home Assistant**: minder ruimte boven de paginatitel, vooral in de Home Assistant-app op de telefoon. Het icoon in de zijbalk is nu een zeshoek (`mdi:hexagon-outline`), passend bij het logo.

## 2.10.0

- **Vrienden uitnodigen met een link** via WhatsApp, e-mail, de deelknop van je telefoon of kopiëren. Het bericht is al ingevuld, met de link erin.
  - De vriend klikt op de link en komt op een pagina van jouw server. Daar vult hij het adres van zijn eigen Spoolmates in. Daarna opent zijn eigen app met de koppeling al ingevuld. Hij kiest wat jij mag zien en klikt op *Koppelen*.
  - **Een uitnodiging is maximaal 1 uur geldig** en werkt maar één keer. Een verlopen of al gebruikte link geeft een duidelijke melding.
  - Het adres plus de code invullen werkt nog steeds als terugvaloptie. De code staat ook in het bericht.

## 2.9.3

- Onder *Instellingen → Systeem* staan nu de naam van de app (Spoolmates) en de ontwikkelaar: Eugene Strijdonck.

## 2.9.2

- **Favicon in het Spoolmates-logo**: er is een apart icoon voor het browsertabblad (`favicon.ico`, SVG en PNG) en een nieuw Apple-icoon. Het tabblad-icoon is vereenvoudigd, zodat het ook op 16 pixels scherp blijft. Met een versienummer in het adres van het icoon haalt de browser het nieuwe icoon op en gebruikt hij niet het oude uit de cache.

## 2.9.1

- **Definitief Spoolmates-logo**: een spoel in een zeshoek (moer of nozzle), met de filamentdraad die door een opening naar buiten loopt. Het logo staat in de app, het app-icoon, de Home Assistant-app en in `docs/logo/`.
- **Groene huisstijl**: de knoppen, accenten en het kleurverloop zijn nu mint- en smaragdgroen. De grijstinten hebben geen blauwe ondertoon meer. Dat geldt voor zowel de donkere als de lichte weergave.

## 2.9.0

- **Nieuwe naam: Spoolmates**, met een eigen logo. Het logo zit in de app, het app-icoon op de telefoon (PWA), de Home Assistant-app (zijbalk *Spoolmates*) en het MQTT-apparaat in Home Assistant. Je vindt het ook in `docs/logo/`, als SVG en PNG, in een lichte en een donkere versie.
- Technische namen blijven gelijk: de map `filamentvoorraad`, het pakketbestand, de MQTT-topics, `event.filamentvoorraad_gebeurtenis`, de HA-app-slug en de data-map. Updates, automatiseringen, weegschalen en vriendkoppelingen blijven dus gewoon werken.
- Op de telefoon: verwijder de oude snelkoppeling en voeg de app opnieuw toe aan je beginscherm. Dan krijg je het nieuwe icoon.

## 2.8.0

- **Vrienden**: koppel je Filamentvoorraad met die van vrienden. Het maakt niet uit of zij Home Assistant, Proxmox of Docker gebruiken.
  - **Koppelen**: de een maakt een uitnodiging en krijgt een adres plus een koppelcode, bijvoorbeeld `K7QM-3XPA`. De code werkt één keer en is 48 uur geldig. De ander vult adres en code in onder *Vrienden → Vriend koppelen*. Beide servers wisselen daarna een eigen sleutel uit.
  - **Per vriend instellen wat hij mag zien**: alles, of alleen bepaalde categorieën, bijvoorbeeld alleen Filament. Prijzen worden nooit gedeeld.
  - **Zoeken bij alle vrienden tegelijk**, of de voorraad van één vriend bekijken, met locaties en eigenaar.
  - **Spoedverzoek**: met de knop *Vraag* stuur je een verzoek met aantal, bericht en contactgegevens. De eigenaar krijgt een melding in de app en in Home Assistant (`friend_request`) en kan direct antwoorden.
  - Ontkoppelen gebeurt aan beide kanten.
- **Hoofd- en sublocaties**: een hoofdlocatie, zoals "Thuis Eugene", heeft een eigenaar. Daaronder maak je sublocaties zoals Kast X of een droogbox. Overal zie je het pad, bijvoorbeeld "Thuis Eugene › Kast X".
  - Voorraad in een hoofdlocatie met eigenaar kan alleen door die eigenaar of een beheerder worden gewijzigd.
  - Filteren op een hoofdlocatie laat ook alles in de sublocaties zien. Je kunt ook zoeken op locatienaam.
- **Witte outline-iconen**: categorieën hebben nu lijn-iconen in plaats van emoji, ook in de menubalk. Per categorie kies je een icoon uit 18 iconen (spoel, plaat, nozzle, onderdeel, gereedschap en meer). Bestaande categorieën worden automatisch omgezet.

## 2.7.1

- **Voorraadcategorieën in de menubalk**: onder *Voorraad* staan de categorieën met hun aantallen. De open categorie laat ook de subcategorieën zien, zoals PLA en PETG. Op de computer opent *Voorraad* meteen Filament. Op de telefoon blijft het tegeloverzicht.
- **Gelijke rollen samen**: rollen van hetzelfde filament staan op één kaart, bijvoorbeeld "Wit · PLA Basic · 12 rollen · 12 kg · 12 nieuw". Klik erop voor de lijst met alle rollen: nummer, gewicht, status, locatie, lot en RFID. Klik op een rol voor de details.
  - Met de knop *Samen / Per rol* wissel je tussen samen en los. De app onthoudt je keuze. Zoek je op #nummer, dan zie je altijd de losse rol.

## 2.7.0

- **Voorraad met categorieën**: *Voorraad* opent nu een overzicht met tegels per categorie, zoals Filament, Platen, Nozzles & hotends en Onderdelen. Per tegel zie je het aantal en hoeveel je moet bijbestellen.
  - Er zijn twee niveaus: hoofdcategorie en subcategorie. Je beheert ze onder *Instellingen → Categorieën*: aanmaken, hernoemen, icoon kiezen, sorteren, verbergen, verwijderen en samenvoegen.
  - **Filament wordt automatisch ingedeeld op materiaal.** PLA Basic, PLA Matte en PLA-CF komen bijvoorbeeld onder PLA. Per subcategorie pas je de lijst met materialen aan; zo verplaats je een materiaal of voeg je subcategorieën samen. Per filament kun je de categorie ook zelf kiezen.
  - **Artikelen**: platen, nozzles, onderdelen en dergelijke. Per artikel leg je vast:
    - aantal, eenheid en minimumvoorraad, met een melding als je moet bijbestellen;
    - locatie, prijs, leverancier, artikelcode en foto;
    - op welke printers het past;
    - eigen extra velden per categorie, bijvoorbeeld diameter bij nozzles of formaat bij platen. Velden kunnen tekst, een getal, een keuzelijst of ja/nee zijn.
  - Met de knoppen −/+ boek je snel af en bij. Alle wijzigingen komen in de geschiedenis en gaan als gebeurtenis naar Home Assistant: `item_added`, `item_adjusted`, `item_updated` en `item_deleted`.
  - Zoeken door de hele voorraad: rollen en artikelen tegelijk.
  - Bijbestellen op het Overzicht laat nu ook artikelen zien.
- **Bambu-kleurcode automatisch**: de code tussen haakjes in de webshop, zoals Citroengeel (11400), wordt automatisch de artikel-/kleurcode van het filament. Dat werkt ook als je de kleuren laat zien en niet de foto's. Staat de code er al, dan kiest de app daarmee direct de juiste productfoto.

## 2.6.1

- **Artikelcode** per filament, bijvoorbeeld de Bambu-SKU 10101, en optioneel een eigen code per rol. Een rol zonder eigen code neemt de code van het filament over.
- Zoeken op artikelcode in **Voorraad** en **Filamenten**. Daarbij wordt ook gezocht op de codes van de rollen.
- De artikelcode staat bij de rol en in de filamentlijst.
- De Home Assistant-app vindt ook de map `/local_apps`, de nieuwe naam van `/addons`.

## 2.6.0

- **Drie manieren van installeren, één bestand**: hetzelfde `filamentvoorraad-x.y.z.tar.gz` werkt voor Proxmox LXC, als losse Docker-container en als Home Assistant-app. In alle drie werkt installeren én updaten via *Instellingen → Systeem*.
  - Docker en Home Assistant: een nieuw opstartprogramma (`run.py`) controleert het pakket, maakt een database-back-up, start de nieuwe versie en gaat bij een fout automatisch terug. Na een nieuwe image-versie wordt altijd de nieuwste versie gebruikt.
- **Home Assistant-app** (map `homeassistant-app/filamentvoorraad`):
  - De app staat in de zijbalk (ingress) en je bent automatisch ingelogd met je HA-account. HA-gebruikers worden automatisch app-gebruikers, met instelbare beheerders en standaardrol.
  - MQTT wordt automatisch ingesteld als de Mosquitto-app draait.
  - Poort 8000 blijft open voor de telefoon-app en de weegschaal. Een wachtwoord daarvoor stel je in via *Instellingen → Account*.
  - Back-ups gaan mee in de back-ups van Home Assistant.
- De app werkt nu ook onder een subpad, met relatieve adressen. Dat is nodig voor ingress en achter een reverse proxy.

## 2.5.0

- **Automatische productfoto's**: kies je *Instellingen → Algemeen → Weergave → Productafbeelding*, dan haalt de server voor alle Bambu Lab-filamenten automatisch de productfoto van de juiste kleur op uit de Bambu Lab-webshop. Dat geldt ook voor nieuwe rollen en voor rollen die de AMS automatisch aanmaakt.
  - De juiste kleur wordt eerst op naam gekozen, waarbij Nederlandse kleurnamen vertaald worden (Zwart wordt Black, Wit wordt Jade White, Groen wordt Bambu Green). Lukt dat niet, dan op de kleur in de productfoto.
  - Zelf ingestelde foto's worden nooit overschreven. Per filament kun je op "Automatisch zoeken" klikken.
  - De status staat bij de instellingen, met de knoppen "Ontbrekende foto's ophalen" en "Alles opnieuw zoeken". Je kunt de webshopregio kiezen: EU, US of UK.
  - De foto's worden lokaal op de server bewaard, dus ze werken ook als de webshop niet bereikbaar is.

## 2.4.0

- **Multicolor-filament**: per filament kies je één kleur, dual (twee kleuren tegelijk, zoals Silk Dual), gradient (kleurverloop) of multi (afwisselende kleuren), met tot 8 kleuren. De spoel, de bolletjes en de balken tonen alle kleuren. Multicolor-rollen uit de AMS (Bambu `cols`) worden overgenomen.
- **Productafbeelding per filament**: upload een foto of plak een afbeeldingslink, bijvoorbeeld uit de Bambu Lab-webshop. De server slaat de afbeelding zelf op. Onder *Instellingen → Algemeen → Weergave* kies je "getekende spoel" of "productafbeelding".
- Zwarte en donkere rollen zijn beter zichtbaar in de donkere modus, door een lichte rand om de spoel.
- De weegschaal-API en de Spoolman-koppeling geven de kleurenlijst en de afbeelding mee.

## 2.3.0

- **Eigen weegschaalkoppeling** (`/api/scale/v1`) voor de FV Scale:
  - **Koppelen met een unieke code, alleen vanaf het lokale netwerk.** De weegschaal toont een code, die je in de app invoert. Elke weegschaal krijgt een eigen sleutel, en ontkoppelen trekt die direct in.
  - **Werkt in twee richtingen via WebSocket**, met long-poll als terugval. De app kan opdrachten sturen: rol laten wegen, bericht tonen, tarra, identificeren. De weegschaal stuurt live gewicht, gelezen tags en bevestigingen terug.
  - **Na een AMS-wissel** stuurt "Ja, wegen" direct een wegen-verzoek naar de gekoppelde weegschaal. Wegen rondt het verzoek automatisch af.
  - Meldingen (AMS-wissel, bijna op) verschijnen ook op het scherm van de weegschaal; per weegschaal aan of uit te zetten.
  - De server kondigt zich aan op het netwerk via mDNS (`_filamentvoorraad._tcp`), zodat de weegschaal hem zelf vindt.
- Nieuwe pagina **Weegschalen**: koppelverzoeken, live status, opdrachten met hun status, instellingen per weegschaal.
- `tools/fvscale_simulator.py`: test het koppelen en de opdrachten zonder echte weegschaal.
- `docs/WEEGSCHAAL-PROTOCOL.md`: de afspraak tussen firmware en server.
- Opgelost: na het verplaatsen van een rol toonde het antwoord soms nog de oude locatie.

## 2.2.0

- **FV Scale**: eigen firmware op basis van SpoolmanScale die alleen rechtstreeks met Filamentvoorraad praat. Het pakket bevat geen Spoolman meer, en de weegschaal kent geen andere servers.
- De weegschaal-API op `/api/v1` herkent de FV Scale. Die verschijnt automatisch onder Weegschalen.
- Teksten in de app aangepast: FV Scale in plaats van SpoolmanScale.

## 2.1.0

- **SpoolmanScale-ondersteuning**: een Spoolman-compatibele API op `/api/v1`. De SpoolmanScale (ESP32-S3, NFC, touchscreen) gebruikt Filamentvoorraad nu als zijn "Spoolman"-server.
  - De weegschaal kan rollen opzoeken, wegen, een kopie maken, de locatie zetten, de droogdatum vastleggen en archiveren.
  - Een NFC-tag of Bambu RFID wordt gekoppeld aan dezelfde rol die de AMS herkent.
  - Wegen via de weegschaal komt in de geschiedenis, telt mee voor meldingen en gaat naar Home Assistant.
  - De weegschaal verschijnt automatisch op de pagina Weegschalen.
  - Inloggen gaat met een API-token van de app (X-API-Key of Bearer).

## 2.0.0

- **Prijzen**: invoer incl. of excl. BTW, BTW-percentage, verzendkosten en korting (in % of €) worden over de rollen van een bestelling verdeeld. De app toont de kostprijs per rol en per kg, incl. en excl. BTW, plus de restwaarde van de voorraad. Leverancier en ordernummer worden ook opgeslagen.
- **Minimumvoorraad per filament** met één melding zodra je eronder komt, bijvoorbeeld "Bambu Lab PLA Basic Zwart onder 5 rollen". Per filament kies je of alleen nieuwe of alle rollen meetellen.
- **Meldingen** in de app met een bel en een overzicht. Elke gebruiker zet ze aan of uit en kiest per soort.
- **Home Assistant** ontvangt altijd álle gebeurtenissen via `event.filamentvoorraad_gebeurtenis`. Er zijn voorbeeldautomatiseringen met knoppen in pushmeldingen.
- **Bambu Lab-printers** (X1, P1, A1, H2D): live status, alle AMS-units (AMS, AMS lite, AMS 2 Pro, AMS HT) en de externe spoel.
  - Rollen worden herkend via RFID of via materiaal en kleur.
  - Bij een wissel krijg je een melding met de vraag of de oude rol gewogen moet worden.
  - Verbruik van Bambu RFID-rollen wordt automatisch afgeboekt.
- **Instellingen** worden in de app beheerd: MQTT, BTW, gedrag bij AMS-wissels en meldingen.
- **Installatie en upgrade met één pakket** (`install.sh`) voor een Proxmox LXC of Debian:
  - updaten door het pakket te uploaden in de app
  - automatische back-up vooraf, en bij een mislukte update wordt de vorige versie teruggezet
  - beheer via `fvctl`
- Automatische databasemigratie bij updates.
- Nieuw ontwerp: getekende spoelen die tonen hoeveel er nog op zit, een printeroverzicht, en een donkere en lichte modus.

## 1.0.0

- Eerste versie: voorraad, rollen in één stap toevoegen, locaties, ESP-weegschaal, MQTT/Home Assistant en de PWA.
