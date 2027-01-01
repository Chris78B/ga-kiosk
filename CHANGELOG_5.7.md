# GroupAlarm Monitor 5.7 — Änderungen

## LightDM als Standard-Anzeigemanager einrichten

Bei einer frischen Ubuntu-Desktop-Installation blieb in Version 5.6 GDM als
Anzeigemanager ausgewählt. Trotz vorhandener LightDM-Autologin-Konfiguration
startete dadurch nach dem Neustart der Ubuntu-Desktop statt des Kiosks.

Der Installer setzt jetzt die Debconf-Auswahl auf `lightdm`, schreibt den
LightDM-Pfad nach `/etc/X11/default-display-manager` und richtet den systemd-Alias
`display-manager.service` auf die installierte LightDM-Unit ein. Anschließend
prüft er den ausgewählten Pfad und den aufgelösten Unit-Verweis.

Eine maskierte oder als eigene reguläre Datei hinterlegte Display-Manager-Unit
wird nicht überschrieben; der Installer bricht mit einer klaren Meldung ab.
Die laufende grafische Sitzung wird nicht beendet oder neu gestartet. Die
Umstellung greift nach dem nächsten Neustart. Wiederholte Installation ist
möglich, die vorhandene `config.json` bleibt erhalten.

Regressionstests: `python3 -m unittest discover -s tests -v` unter Linux.

## Diagnose über Neustarts hinweg

- Persistentes systemd-Journal: maximal 200 MB, 14 Tage Aufbewahrung,
  Synchronisierung alle 30 Sekunden, mindestens 500 MB freier Platz für Journalwachstum.
  Bei abruptem Stromverlust können die neuesten Einträge dennoch fehlen.
- Dashboard-Logauswahl für System, Kernel, LightDM, Kiosk-Dienste, Updates,
  Selbstheilung, Chromium, Openbox, Netzwerk und Heartbeat. Systemquellen lassen
  sich für aktuellen oder vorherigen Boot abrufen. Eine Boot-Zusammenfassung
  wird zusätzlich beim Start gesichert.
- Vor einer Wiederherstellung werden Fehlergrund, Speicher-/Plattenzustand,
  Systemlast, letzte Gesundheits-/Updatewerte und Journal-Auszüge gesichert.
  Die letzten zehn Vorfälle bleiben unter `/var/log/ga-kiosk/incident-*.json` erhalten.
- Begrenzte Rotation der Wartungslogs sowie logrotate für die Benutzerlogs.
  Geheimnisse aus der Konfiguration und URL-Abfrageparameter werden bei der
  Ausgabe verdeckt. Das Leeren im Dashboard betrifft nur das Webinterface-Log.
- Auf breiten Bildschirmen stehen System, Wartung und Passwort nebeneinander;
  die Logansicht nutzt darunter die gesamte Breite. Warnungen sind gelb,
  Fehler rot mit zusätzlichem Seitenstreifen markiert. Logtext wird mit
  `textContent` eingebunden, nicht als HTML ausgeführt.
- Gemeinsame Logansicht mit Quellenkennzeichnung und Sortierung anhand der
  vorhandenen Zeitstempel (Zeilen ohne Zeitstempel folgen dem letzten erkannten
  Zeitstempel ihrer Quelle; ohne erkannten Zeitstempel stehen sie am Anfang).
  Maximal 250 Zeilen je Quelle und 1.000 Zeilen in der gemeinsamen Ansicht.
  Filter: alles, Warnungen und Fehler, nur Fehler. Die Stufe wird aus vorhandenen
  Levelangaben bzw. typischen Fehlermeldungen erkannt; dies ist eine Textheuristik.
  Die Startauswahl betrifft Journalquellen, Dateiprotokolle können mehrere Boots enthalten.

## Verlässliche Paketupdates

- Gemeinsamer root-eigener Python-Helfer für manuellen und automatischen Job.
  Damit entfällt der fehlerhafte Abgleich zwischen `apt-get -qq` und sudo-Regeln.
- Striktes `apt-get update --error-on=any`; nur bei Erfolg folgt
  `apt-get upgrade --with-new-pkgs -y`. Neue Abhängigkeiten sind erlaubt,
  Paketentfernungen und Ubuntu-Versionswechsel werden nicht automatisiert.
- Kein explizites Snap-Update, kein Download eines ga-kiosk-GitHub-Releases.
- Prozesssperre statt anfälliger Lock-Datei; keine überlappenden Updates.
  APT wartet auf Paketverwaltungssperren, nutzt nichtinteraktive Konfiguration
  und wird nicht mitten in einer dpkg-Transaktion durch ein hartes Timeout beendet.
- Fehler führen zu einem fehlgeschlagenen Job, niemals zur Erfolgsmeldung oder
  einem Update-Neustart. Ein zuvor laufender Kiosk wird auch im Fehlerfall wieder
  gestartet; ein absichtlich gestoppter bleibt gestoppt.
- Dashboard zeigt laufend/erfolgreich/fehlgeschlagen/unterbrochen, Arbeitsschritt,
  Abschlusszeit, Neustartbedarf und eventuell verbleibende/phasenweise oder
  zurückgehaltene Pakete. Manuelle Updates laufen asynchron, nicht im Flask-Request.
- Zeitplanänderungen starten den Timer neu; Fehler bei der Übernahme werden gemeldet.

## Abgestufte Selbstheilung

- `groupalarm-health.timer` prüft ungefähr alle 30 Sekunden X11, Chromium und
  die Antwort des Seitenprozesses per lokalem DevTools-Kanal auf Port 9222.
  Chromium nutzt dafür ein eigenes Profil im Snap-kompatiblen Benutzerpfad.
  Die Prüfung bewertet Erreichbarkeit, nicht die fachliche Richtigkeit des Bildinhalts.
- Drei fehlgeschlagene Prüfungen vor einem Eingriff: zunächst Browser-Neustart,
  dann Neustart von LightDM, zuletzt optional Rechner-Neustart.
- Startschutzzeit 180 Sekunden, Erholungspause 120 Sekunden; das Eskalationsbudget
  setzt sich erst nach zehn stabilen Minuten zurück. Höchstens ein automatisch
  durch Selbstheilung geplanter Rechner-Neustart innerhalb von 24 Stunden,
  persistent über Boots hinweg.
- Absichtlicher Stopp (`groupalarm-kiosk.sh stop`) und laufende Paketupdates
  pausieren die Grafiküberwachung. Nach drei fehlenden Antworten wird das
  Webinterface unabhängig von der Grafik neu gestartet.
- `self_heal_enabled` ist standardmäßig aktiv. `self_heal_reboot` ist aus und
  wird im Dashboard ausdrücklich aktiviert. Der Update-Neustartschalter bleibt separat.
- Nur für den Benutzer `groupalarm` wird der Desktop-Update-Notifier-Autostart
  unterdrückt. Wartung als `kioskadmin` bleibt möglich.
- Kein Hardware-Watchdog wird eingerichtet. Wenn Kernel/CPU komplett hängen,
  kann Software keinen Neustart garantieren. Prüfung am ThinkCentre M800 Tiny steht aus.

## Verifikation auf der Test-VM

Am 01.01.2027 auf `ga-kiosk-test` (Ubuntu Desktop 24.04, Hyper-V) getestet:

- Bash-Syntaxprüfung und alle fünf Regressionstests erfolgreich.
- GDM als Boot-Auswahl bei laufendem LightDM nachgestellt; vollständigen
  5.7-Installer zweimal ausgeführt. Beide Durchläufe prüfen LightDM-Auswahl,
  unveränderte LightDM-Prozess-ID, unveränderte `config.json` und HTTP-Zugriff.
- Der Test erreichte den anschließenden geplanten Neustart
  (`ga-kiosk 5.7: LightDM-Boot-Test`, im Journal bestätigt).
- Nach Neustart: LightDM aktiv, GDM inaktiv, automatische Sitzung von
  `groupalarm` auf `seat0`, Openbox und Chromium aktiv, Webinterface HTTP 200.

Sicherung und vollständiges Installationsprotokoll liegen auf der VM unter
`/var/backups/ga-kiosk-5.7-test.jLPgZ4/` (nur root zugänglich).
Der Test stellt die GDM-Auswahl auf einer bestehenden 5.6-Installation nach;
eine weitere vollständige Ubuntu-Neuinstallation und echte Hardware/WLAN
wurden für diese Änderung nicht getestet.

## Verifikation der Wartungserweiterungen

Zusätzlich am 01.01.2027 auf derselben VM geprüft:

- 31 automatisierte Tests: APT-Fehler, Wiederanlauf, Sperren, Eskalation,
  Neustartbegrenzung, Wartungspausen, Stabilitätszeit, Logfreigaben, gemeinsame
  Zeitreihen und Web-APIs.
- Echter automatischer APT-Job erfolgreich; Ubuntu blieb bei 24.04,
  Chromium wurde anschließend wieder gestartet.
- Chromium-Hauptprozess mit SIGSTOP eingefroren: drei Fehler erkannt,
  Vorfalldiagnose gespeichert und Browser automatisch ersetzt.
- Anhaltenden Grafikfehler nachgestellt und echte LightDM-Sitzung neu gestartet;
  Openbox und Chromium kamen wieder hoch.
- Letzte Eskalationsstufe mit ausdrücklicher temporärer Testfreigabe ausgelöst:
  echter VM-Neustart, danach LightDM, Kiosk und Webinterface wieder erreichbar.
- Flask-Prozess mit SIGSTOP eingefroren: Webinterface automatisch als Dienst
  neu gestartet, Grafik blieb aktiv. Ressourcenwerte und vorheriger Boot verfügbar.
- Ursprüngliche Einstellungen nach den Tests wiederhergestellt. Insbesondere
  wurden geplante Auto-Updates und automatische Rechner-Neustarts nicht
  dauerhaft eingeschaltet. Das Tageslimit des Testneustarts bleibt gespeichert.
- Windows-Paket gebaut, Prüfsumme auf Ubuntu geprüft; alle neuen Laufzeitdateien
  enthalten Linux-Zeilenenden.

VM-Berichte: `/var/tmp/ga-kiosk-57-zhtej3jk/result.json` (Eskalationslauf, Zustand
`awaiting_reboot`; der folgende Boot wurde separat per SSH bestätigt) und
`/var/tmp/ga-kiosk-57-final-umk1epoe/result.json` (Webinterface-Hänger, `pass`).
Hardware-Watchdog und ein tatsächlicher Kernel-/GPU-Komplettstillstand wurden
nicht simuliert. Die Software kann solche Stillstände nicht zuverlässig beheben.
