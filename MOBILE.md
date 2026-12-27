# Sprechkarte · Audio für Anki-Karten

Opt-in-Export auf dem Mac für das Offline-Hören von Anki-Karten in **AnkiMobile** (iPad / iPhone). Sprechkarte erzeugt lokal mit **Pocket TTS (Deutsch, Stimme Jürgen)** und **FFmpeg** komprimierte MP3-Dateien und bündelt sie zusammen mit einer eigenständigen Übungskopie als `.apkg`-Paket.

Der Export liest die ausgewählten Karten und erstellt eine separate Datei. Er löst keine Synchronisation aus. Nach einem Import in ein synchronisiertes Profil kann Anki den neuen Stapel, seine Lernhistorie und die Audiodateien über AnkiWeb auf andere Geräte übertragen.

---

## Ablauf in Anki Desktop

1. In Anki Desktop unter **Extras → Sprechkarte – Hörstapel exportieren …** öffnen (Einstiegspunkt `sprechkarte.mobile.open_mobile(mw, cfg, personal, terms)`).
2. **Stapel** auswählen (standardmäßig der aktuell geöffnete Stapel inklusive Unterstapel).
3. **Kartenlimit** und **Zeitraum** festlegen:
   - *Fällig*: Lernkarten sowie heute oder innerhalb des gewählten Zeitraums (z. B. *Heute & morgen*) fällige Wiederholungen. Ausgesetzte (`suspended`) und zurückgestellte (`buried`) Karten werden übersprungen.
   - *Neu*: begrenzte Anzahl neuer Karten in Stapelreihenfolge.
4. **Tempo** (0,5× – 2,0×, tonhöhenstabil über FFmpeg `atempo`), **MP3-Bitrate** (Standard `48 kbit/s` mono, ca. 6 KB/s Sprache), **Beim Aufdecken** (aus den Sprechkarte-Einstellungen übernommen) und **Audio-Zwischenspeicher** prüfen.
5. In der **Vorschau** werden Kartenanzahl (ausgewählt vs. verfügbar), MP3-Clip-Anzahl (inkl. Zwischenspeicher-Treffer), geschätzte Paketgröße, Zielstapel (`Sprechkarte Mobil::<Stapel>`) sowie Hinweise auf schrittweises Aufdecken angezeigt.
6. **Hörstapel exportieren** startet die Vertonung im Hintergrund, ohne die Anki-Oberfläche zu blockieren. **Abbrechen** beendet laufende Synthese/Konvertierung sauber, ohne eine unvollständige `.apkg`-Datei zu hinterlassen.
7. Die erzeugte `.apkg`-Datei per AirDrop, iCloud Drive oder Dateien-App auf das iPad übertragen und in **AnkiMobile** öffnen/importieren.

---

## Wie Text, Lücken und Aussprache verarbeitet werden

- **Bestehende Ausspracheregeln**: Der Export verwendet dieselbe Pipeline wie Sprechkarte im Reviewer: `lexicon.json` + `config.json` (`pronunciation`) + persönliche Entscheidungen aus `local/aussprachen.json` (`Decisions.apply`) → `speech.sentences()` → `pocket_worker.py` (`spelling.for_voice()`).
- **Frageseite & Cloze**: Aktive Lücken (`.cloze:not(.cloze-inactive)`) werden wie in `read.js` als „Lücke“ bzw. „Lücke: <Hinweis>“ (inkl. Ankizin-Kürzel wie `Di.`, `PPh.`, `Th.`, `+/-`) vorgelesen; nummerierte reine Lückenlisten werden zusammengefasst (z. B. „zwei Lücken“). Verborgene Antworten in `data-cloze` werden niemals vorgelesen oder in die Vorderseite übernommen.
- **Aufgedeckte Antwortseite**:
  - Die Desktop-Einstellung **Beim Aufdecken** bestimmt auch die Antwortaufnahme. „Nur aufgedeckte Lücken“ spricht nur die Lösungen. „Gesamten Text vorlesen“ spricht den Haupttext samt Lösungen. Beispiel für „Die Hauptstadt von Frankreich ist […]“ mit der Lösung „Paris“ – im ersten Modus hörst du „Paris“, im zweiten „Die Hauptstadt von Frankreich ist Paris“. Nach einer Änderung den Stapel erneut exportieren und auf dem iPad importieren. Die Einstellung ändert keine bestehenden MP3s auf dem Gerät.
  - Eingebettete Original-Sound-Tags (`[sound:...]`, `[anki:play:...]`) und Skripte werden entfernt, damit auf dem iPad ausschließlich die neu erzeugten Jürgen-MP3s abgespielt werden. Lokale Bilder (`<img src="...">`) werden schreibgeschützt mit in das `.apkg` kopiert.
- **Standard-`[sound:]`-Felder**: Jede exportierte Karte erhält ein eigenes Notizmodell `Sprechkarte Mobil` mit den Feldern `CardKey`, `Front`, `Back`, `FrontAudio` (`[sound:skm_….mp3]`), `BackAudio` (`[sound:skm_….mp3]`) und `Meta`. Die Rückseitenvorlage bindet `{{FrontSide}}` bewusst nicht ein, sodass beim Aufdecken auf dem iPad nur `{{BackAudio}}` und nicht erneut das Frage-Audio abgespielt wird.

---

## Stabile Kennungen bei wiederholtem Export

Wiederholte Exporte desselben Stapels sind auf saubere Aktualisierung statt Duplikate ausgelegt:

- **Notiztyp**: feste Modell-ID (`1735800001001`), feste Feld- und Vorlagen-IDs sowie fester Schema-Zeitstempel verhindern, dass Anki/AnkiMobile beim erneuten Import Kopien wie `Sprechkarte Mobil+` anlegt.
- **Stapel**: deterministische Stapel-ID aus dem Zielstapelnamen (`Sprechkarte Mobil::<Quellstapel>`).
- **Notizen**: stabile GUID `skm_<sha256(source_note_guid:card_ord)[:16]>`, eindeutig pro Ausgangskarte (auch bei mehreren Cloze-Geschwisterkarten einer Notiz). Beim erneuten Import mit Standard-Anki-Einstellungen werden geänderte Karten in-place aktualisiert statt verdoppelt.
- **MP3-Dateinamen & Cache**: inhaltsadressiert `skm_<sha256(version, lang, voice, speed, bitrate, lines)[:16]>.mp3`. Unveränderte Texte behalten exakt denselben Dateinamen und können aus dem optionalen lokalen Zwischenspeicher (`local/mobile_cache`) ohne neue Synthese wiederverwendet werden; Änderungen an Text, Ausspracheregeln oder Tempo erzeugen automatisch neue Dateinamen.

---

## Bekannte Einschränkungen (Prototyp)

1. **Getrennter Lernstand (Separate Progress)**: Der Hörstapel ist eine eigenständige Übungskopie (`Sprechkarte Mobil::…`). Bewertungen in AnkiMobile wirken sich **nicht** auf Fälligkeiten, Intervalle oder Statistiken der Originalkarten in Anki Desktop / AnkiWeb aus.
2. **Kein schrittweises Aufdecken (One-by-One)**: Die statische Exportvorlage enthält keine Logik für einzelne Aufdeckungen. Karten mit Ankizin One-by-One (`.cloze-hidden` / `.cloze-replacer`) werden für den Mobil-Export vollständig aufgedeckt auf die Rückseite übernommen und als ein gemeinsamer Antwort-Audioclip vertont.
3. **Festes Tempo pro Export**: Die gewählte Geschwindigkeit wird beim Export per FFmpeg `atempo` fest in die MP3-Datei eingerechnet. Für ein anderes Tempo ist ein neuer Export erforderlich.
4. **Statischer HTML-Snapshot**: Karten, deren sichtbarer Text erst zur Laufzeit durch benutzerdefiniertes JavaScript oder externe Online-Quellen erzeugt wird, können beim statischen Offline-Export nicht dynamisch ausgewertet werden.
5. **Begrenzte Stapelgröße**: Der Export ist bewusst über Fällig-/Neu-Limits begrenzt, damit lokale CPU-Synthese auf dem Mac und `.apkg`-Dateigröße im Alltag handhabbar bleiben.
6. **Alte MP3-Dateien nach Updates in AnkiMobile**: Wenn sich Aussprache oder Tempo einer Karte ändert, verweist die aktualisierte Karte auf eine neue `skm_….mp3`-Datei. Nicht mehr referenzierte frühere MP3-Dateien bleiben in AnkiMobile erhalten, bis dort *Medien überprüfen* ausgeführt wird.
7. **Mac-Voraussetzung**: Die Audioerzeugung erfolgt offline auf dem Mac mit ONNX Runtime und FFmpeg. Auf dem iPad läuft kein Sprachmodell.

---

## Tests (Wegwerf-Sammlung, ohne reale Daten)

Die automatisierten Tests nutzen ausschließlich temporäre Wegwerf-Sammlungen und synthetische Karten:

```bash
QT_QPA_PLATFORM=offscreen "$HOME/Library/Application Support/AnkiProgramFiles/.venv/bin/python" -m unittest tests/mobile_test.py -v
```

## Experimentell · Originalkarten vertonen

Dieser Modus ist zunächst ausgeschaltet. Er ist für **ProjektAnkiCloze** vorgesehen. Anders als beim separaten Hörstapel bewertest du die Originalkarten. Die Synchronisation übernimmt Anki.

1. Unter **Extras → Sprechkarte – Originalkarten vertonen …** den Stapel wählen. Für einen ersten Versuch die Kartenlimits niedrig setzen.
2. **Speichern und vorbereiten** startet die lokale Vertonung. Beim Aktivieren werden die gemeinsame Kartenvorlage und der Medienordner ergänzt. Aufnahmen können auch persönliche Karteninhalte enthalten. Sie werden bei aktivierter Mediensynchronisation mit AnkiWeb geteilt.
3. Erst nach Abschluss auf dem Mac synchronisieren, anschließend auf dem Mobilgerät die Mediensynchronisation abschließen. Unterwegs funktionieren bereits geladene Aufnahmen offline.
4. Über **Deaktivieren** lassen sich die Vorlagenergänzung und die automatische Vorbereitung abschalten. Bereits gespeicherte Aufnahmen verbleiben im Medienordner.

### Automatische Sicherung

Bei manueller und automatischer Vorbereitung sichert Anki die Sammlung vor der ersten Änderung. Wenn die Sammlung unverändert ist, kann Anki die letzte Sicherung wiederverwenden. Sprechkarte prüft die Sicherungsdatei im Ordner `backups` des Profils. Bei einem Fehler bricht die Vorbereitung ab. Die Sicherung enthält Notizen, Karten, Lernstände und Vorlagen. Medien wie die erzeugten MP3s sind ausgenommen. Sie lassen sich erneut erzeugen. Vor einer Vorlagenänderung speichert Sprechkarte zusätzlich die bisherige Vorlage unter `sprechkarte_backups` im Profil.

Der separate Hörstapel-Export verändert die Originalkarten nicht und löst keine Sammlungssicherung aus.

### Optionen je Profil

- Der Zeitraum umfasst überfällige und heutige Wiederholungen plus die gewählten Tage im Voraus. Fällige und neue Karten haben getrennte Obergrenzen. Null deaktiviert die jeweilige Gruppe.
- Speichergrenze und Aufbewahrungszeit steuern den Zwischenspeicher. Sie beziehen sich auf die vorbereiteten Mobilaufnahmen, nicht auf den separaten APKG-Export.
- Die Vorbereitung beim Profilstart und nach dem Lernen ist optional. Sie startet mit Verzögerung außerhalb des Lernmodus. Beim Wechsel in den Lernmodus wird eine automatische Vorbereitung abgebrochen.
- **Automatisch abspielen** steuert die Wiedergabe auf dem Mobilgerät. Tempo und **Beim Aufdecken** stammen aus den Desktop-Einstellungen. Nach Änderungen erneut vorbereiten und synchronisieren.

Auf dem iPhone und iPad zeigt eine kleine Wellenanimation die Wiedergabe an. **Nochmal** startet die aktuelle Aufnahme von vorn, **Stopp** beendet sie. Die Gesten zum Aufdecken steuert weiterhin Ankizin. Bei One-by-One hörst du in beliebiger Reihenfolge nur die neu aufgedeckten Lücken. Erst beim letzten Schritt liest „Gesamten Text vorlesen“ die vollständige Antwort. Nach einem Update alte Mobilaufnahmen erneut vorbereiten und synchronisieren. Bei „Gesamten Text vorlesen“ entfällt eine vorangestellte Frage mit Fragezeichen vor der ersten Lücke. Der Satz um eine eingebettete Lücke bleibt erhalten.

Falls ein Update die Kartenvorlage ersetzt, erneut vorbereiten und nach Abschluss synchronisieren. Das Add-on startet selbst keine Synchronisation. Die automatische Vorbereitung auf dem Mac kann nur laufen, solange Anki geöffnet ist.
