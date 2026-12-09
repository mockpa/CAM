# LinuxCNC-Konfiguration PrintNC-Fräse

Stand 06.12.2026, Erstinbetriebnahme. **(u)** = ungeprüft.

| Datei | Inhalt |
|---|---|
| `printnc.ini` | Achsen, Auflösung, Verfahrwege, Referenzfahrt |
| `printnc.hal` | Stepgens, Eingänge, Not-Aus-Kette, Antasten, Spindel, Werkzeugwechsel |
| `status.xml` + `postgui.hal` | Status-Panel in AXIS (rechts): LEDs für Endschalter, Not-Aus-Kette, Antasten; Knopf „Touch off Z“ |
| `macros/touchoff.ngc` | Werkstück-Z mit dem Längensensor antasten (`o<touchoff> call`), siehe unten |
| `axis_namen.py` | AXIS zeigt vor dem Referenzieren X/Y1/Y2/Z/A statt Joint 0–4 (Anzeige, Menü Referenzieren, Joint-Knöpfe) |
| `yl42_vfd.py` | Modbus-Spindelsteuerung YL42 (aus `hexrod-cnc-converter`, unverändert) |
| `hmid.txt` | Pinbelegung des geflashten Bitfiles `7c81_5abobx2d`, am 16.11. von der 7c81 gelesen |

Auf dem Pi unter `~/linuxcnc/configs/printnc-fraese/`. Start: `linuxcnc ~/linuxcnc/configs/printnc-fraese/printnc.ini`.

## Belegung

| Joint | Achse | stepgen | Board / Kanal | DB25 |
|---|---|---|---|---|
| 0 | X | 00 | HLTNC 1 X | 2/3 |
| 1 | Y1 | 01 | HLTNC 1 Y | 4/5 |
| 2 | Y2 | 02 | HLTNC 1 Z | 6/7 |
| 3 | Z | 03 | HLTNC 1 A | 8/9 |
| 4 | A | 04 | HLTNC 2 X | 2/3 |

| Board | Klemme | 7c81 | Signal |
|---|---|---|---|
| HLTNC 1 | P10 / P11 / P12 / P13 | gpio 013 / 014 / 015 / 016 | Home **Y1 (links) / Y2 (rechts) / X** / Z. Anders als geplant verdrahtet (Plan: X / Y1 / Y2), festgestellt 16.11. Endschalter: X rechts, Y hinten, Z oben |
| HLTNC 1 | P15 | gpio 003 | Kantentaster → Probe |
| HLTNC 2 | P10 | gpio 032 | Not-Aus-Meldung → Freigabe |
| HLTNC 2 | P11 | gpio 033 | Längensensor Messen → Probe (invertiert) |
| HLTNC 2 | P12 | gpio 034 | CL57Y-Alarmkette → Freigabe |
| HLTNC 2 | P13 | gpio 035 | Längensensor Überlauf → Freigabe |
| HLTNC 2 | P15 | gpio 022 | Reserve ATC-Lichtschranke (nur Signal `atc-sensor`) |

Freigabe (`iocontrol.0.emc-enable-in`) = Not-Aus ok **und** Treiber ok **und** kein Überlauf.

## Vor dem ersten Start klären

1. **Polarität aller Eingänge (u).** In AXIS: Maschine → HAL-Konfiguration anzeigen → Watch, jeden Schalter betätigen. Falsch herum → in `printnc.hal`, Abschnitt „Eingänge“, `.in` ↔ `.in_not` tauschen. Ohne verdrahtete Not-Aus-Kette kommt die Maschine nicht aus dem Not-Aus; für Tests steht dort eine auskommentierte Ersatzzeile.
2. **CL57Y:** Schalter für den Signalpegel auf **5 V** (HLTNC gibt 5 V aus; auf 24 V bewegt sich nichts, festgestellt 24.10.). DIP (u): 3200 Pulse/U (X/Y/Z) und 4000 (A). Die Treiber kamen mit 10000; DIP-Tabelle genau lesen. Andere Einstellung → `SCALE` ändern.
3. **Verfahrwege:** gemessen 16.11.: X 0 … 1020,8, Y 0 … 1020,4 (0 kurz vor dem linken/vorderen Anschlag). Z −188 … 0 (gemessen 06.12.: tiefster Punkt −190,2, Grenze 2 mm darüber).
4. **Enable-Pin (offen):** MF der CL57Y bleibt frei. Vorbereiteter Block in `printnc.hal`.
5. **Y2-Richtung:** Erst mit kleinen Wegen testen, ob Y1 und Y2 gleich laufen. Sonst `SCALE` von `JOINT_2` negieren.
6. **YL42:** `yl42_vfd.py` rechnet in 0,01 Hz. Nach dem Umstellen von P0-22 auf 1 einmal 100 Hz vorgeben und am FU ablesen.

## Z antasten (Touch off)

Längensensor auf das Werkstück legen, Werkzeug 5–10 mm darüber, Spindel aus, Knopf **„Touch off Z (sensor on stock)“** im Status-Panel (oder MDI `o<touchoff> call`). Das Makro tastet zweimal an (F100, dann F20), setzt Z0 des aktiven Koordinatensystems (meist G54) auf die Werkstückoberfläche und fährt 5 mm frei.

- Werte in `printnc.ini`, Abschnitt `[TOUCHOFF]`: `SENSOR_HEIGHT = 45.0`, Suchweg 15 mm, F100 / F20. Knopf über `[HALUI] MDI_COMMAND` → `halui.mdi-command-00`.
- **`SENSOR_HEIGHT` ist der Schaltpunkt, nicht die Sensorhöhe.** Der Sensor ist 47 mm hoch (Hub 5 mm), schaltet aber erst nach ca. 2 mm. Eingemessen 06.12. mit Backpapier: Schaltpunkt → Oberfläche 45,04 mm. Mit dem Nennmaß 47 lag Z0 2 mm zu tief, das Werkzeug fuhr beim `G0 Z0` ins Material.
- Prüfen nach dem Antasten: `G0 Z1`, in 0,1-mm-Schritten mit Papier herunter; bei Z ≈ 0 muss es kratzen.
- Das Makro bricht ab, wenn die Spindel läuft oder `SENSOR_HEIGHT` 0 ist. Ohne Kontakt innerhalb von 15 mm meldet G38.2 einen Fehler.
- Antasten geht auch ohne Referenzfahrt (`NO_FORCE_HOMING = 1`), Z0 gilt dann aber nicht mehr nach dem Referenzieren → neu antasten.
- **Schutz beim Verfahren:** Löst der Probe-Eingang (Längensensor oder Kantentaster) außerhalb von G38 aus, bricht LinuxCNC Jog, Referenzfahrt und MDI-Befehle ab („Probe tripped during …“, Standard, `NO_PROBE_JOG_ERROR`/`NO_PROBE_HOME_ERROR` nicht gesetzt). Ein laufendes Programm wird nicht abgebrochen (u, Lufttest steht aus). Zweite Stufe: Überlaufkontakt nimmt die Freigabe weg.

## Polarität der Eingänge (gemessen 16.11.)

**Die HLTNC brauchen 24 V an ihrer Versorgungsklemme.** Ohne diese Versorgung laufen die Motoren trotzdem, aber alle Eingänge lesen dauernd TRUE.

Mit Versorgung gilt: **Klemme gegen 0 V geschaltet = FALSE, offen = TRUE.** Danach ist `printnc.hal` eingestellt:

| Signal | Kontakt | HAL | Test 16.11. |
|---|---|---|---|
| `x/y1/y2/z-home` | LJ8A3 NC, öffnet bei Betätigung | `.in` | ✅ |
| `estop-ok` | gedrückt = 0 V | `.in` | ✅ Not-Aus → LinuxCNC im Not-Aus |
| `tlo-messen` | NC, öffnet beim Antippen | `.in` | ✅ löst Probe aus |
| `tlo-ok` | NC, öffnet bei Überlauf | `.in_not` | ✅ Überlauf → Not-Aus |
| `kantentaster` | schließt bei Berührung gegen 0 V (u) | `.in_not` | noch nicht angeschlossen |
| `drives-ok` | ALM-Kette in Reihe | `.in` | ⚠️ siehe unten |

**ALM-Kette (offen):** liest in Ruhe TRUE (offen) und bleibt TRUE, auch wenn die Treiber über den Not-Aus stromlos sind. Damit meldet sie zurzeit nie einen Alarm. Eine Reihenschaltung funktioniert nur, wenn jeder ALM-Ausgang bei „ok“ durchschaltet; dann müsste die Kette in Ruhe FALSE lesen. Klären: Schaltlogik des CL57Y-ALM-Ausgangs (Handbuch), Verdrahtung der Kette. Je nach Ergebnis Parallelschaltung oder `.in_not`.

## Inbetriebnahme-Protokoll

- 24.10.: X mit der alten Test-Config `~/printnc` geprüft: 10 mm befohlen = 10 mm gefahren (3200 Pulse/U, SCALE 320).
- 16.11.: Der rechte Y-Motor läuft auf stepgen 02 (HLTNC 1 Kanal Z), wie in der Belegung oben. `~/printnc` hatte Y2/Z noch vertauscht und wurde angepasst. Die Fräse startet jetzt über das Desktop-Symbol „PrintNC“ mit dieser Konfiguration.
- Gantry-Y lässt sich erst nach „Alles referenzieren“ als Achse verfahren (Weltmodus). Vorher nur einzelne Joints.
- 16.11.: Mit dieser Konfiguration laufen X, Y (Y1 + Y2 gemeinsam) und Z. Richtungen: +X nach rechts und +Z nach oben stimmten, +Y fuhr nach vorne → `SCALE` von `JOINT_1` und `JOINT_2` auf −320 (Neustart nötig, danach prüfen: +Y nach hinten).
- 16.11.: Nach dem Neustart fährt +Y nach hinten. Y: 1 mm befohlen = 1 mm gefahren, Z passt ebenfalls.
- 16.11.: HLTNC an 24 V angeschlossen, Eingänge getestet (Tabelle oben). Kantentaster, Längensensor-Überlauf und -Messen in `printnc.hal` korrigiert.
- 16.11.: Referenzfahrt X/Y/Z auf die Schalter eingerichtet. Y2-Schalter löst 1,044 mm später aus als Y1 (langsam angefahren gemessen) → `HOME_OFFSET` Y2 = Y1 + 1,044, damit das Portal beim Referenzieren nicht verdreht wird. Wege vom Schalter bis kurz vor den Anschlag: X 1023,8, Y 1023,4 mm.
- 06.12.: Z-Hub gemessen: tiefster Punkt Z −190,2 → `MIN_LIMIT` Z = −188 (vorher −150 aus der Planung).
- 06.12.: Referenzfahrt schneller suchen: X/Y 10 → 30 mm/s, Z 5 → 20 mm/s, Latch unverändert. Hinter den Schaltern nur ca. 2 mm frei, Überlauf beim Bremsen v²/(2·a): X/Y 0,9 mm, Z 0,7 mm. Mehr geht erst mit mehr Platz (75 mm/s braucht ca. 6 mm).
- 06.12.: Z antasten mit dem Längensensor eingerichtet (Abschnitt oben), Schaltpunkt 45,0 eingemessen, funktioniert.
- Offen: erste Referenzfahrt mit 30/20 mm/s beobachten; Lufttest Probe während Programmlauf; Rechtwinkligkeit Portal mit Granitwinkel (Korrektur über `HOME_OFFSET` von `JOINT_2`), ALM-Kette, längere Strecke nachmessen (≥ 100 mm), A, Spindel.

## Danach

- ~~Endschalter-Referenzfahrt aktivieren~~ erledigt 16.11. (X rechts, Y hinten, Z oben). Noch `NO_FORCE_HOMING` entfernen, sobald nicht mehr ohne Referenz gefahren werden muss.
- Endschalter zusätzlich als Endlagen verbinden: X, Y1/Y2 und Z `pos-lim-sw-in` (X rechts, Y hinten, Z oben), `HOME_IGNORE_LIMITS = YES`.
- Platz hinter den Referenzschaltern vergrößern (Paul, geplant), dann `HOME_SEARCH_VEL` erhöhen. Danach `HOME_OFFSET` (X, Y1, Y2 inkl. Y2-Versatz 1,044), `HOME` und `MAX_LIMIT` neu messen.
- Geschwindigkeiten erhöhen: aktuell konservativ 75 mm/s (X/Y) und 25 mm/s (Z).
- ATC: M6-Remap aus `fraese/atc/` statt `hal_manualtoolchange`.
