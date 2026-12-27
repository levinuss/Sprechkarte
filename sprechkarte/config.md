### Sprechkarte · Pocket TTS Deutsch

## Erster Start

Über **Extras → Sprechkarte einrichten** installierst du die ONNX-Laufzeit für Jürgen. Das Modell wird einmalig von GitHub heruntergeladen. Die Einrichtung benötigt macOS 13 oder neuer, Internetzugang und 1 GB freien Speicher. Auf Intel-Macs steht der Praxistest noch aus.

## Einstellungen und Status

Unter **Extras → Sprechkarte – Einstellungen** lassen sich Automatik, Fragen und Antworten, Tempo, Lautstärke, Lückentexte, Vorladen, Statusknopf und Tastenkürzel anpassen. Neue Kürzel gelten ab dem nächsten Öffnen des Lernmodus. Das Add-on speichert die Einstellungen für diese Anki-Installation. Über **Erweiterungen → Sprechkarte → Konfiguration → Erweitert** bleibt die JSON-Konfiguration zugänglich. Nach JSON-Änderungen Anki neu starten.

Oben rechts zeigt das farbige Wellensymbol den Status von Sprechkarte. In schmalen Fenstern entfällt die Beschriftung. Halte den Mauszeiger kurz auf das Symbol, um Tempo, Wiederholung, Pause, Stopp und Automatik zu steuern. Ein Klick hält das Menü offen. Ein weiterer Klick, ein Klick außerhalb oder Esc schließt es. „Lädt“ bedeutet, dass die Stimme noch vorbereitet wird. „Vertonung“ zeigt die laufende Audioerzeugung an. Der Fortschritt gewichtet alle Abschnitte gleich. „Auto“ gilt nur für die Sitzung. „Wiederholen“ liest auch im manuellen Modus. Nach fünf Minuten in der Stapelübersicht wird das Modell entladen.

**Tempo**

Mit Umschalt + ↑ oder ↓ änderst du das gemeinsame Tempo für Fragen und Antworten in 0,1er-Schritten. Sprechkarte speichert den Wert `speed` sofort. Zulässig sind 0.5 bis 2.0. FFmpeg erhält die Tonhöhe. Der erste Start kann einige Sekunden dauern.

**Steuerung**

Umschalt + R liest die aktuelle Seite erneut, P pausiert, S stoppt, T schaltet die Automatik für die Sitzung um. Kombiniere auch diese Tasten mit Umschalt. Umschalt + ← oder → springt zwischen Abschnitten. Dieselben Kürzel kannst du in Contanki als eigene Aktionen hinterlegen. Ein leeres Kürzel deaktiviert die Aktion.

**Aussprache**

`pronunciation` überschreibt das mitgelieferte Lexikon. Verwende normalen deutschen Text. Die Großschreibung zählt, längere Einträge haben Vorrang. Prüf Zahlen und mehrdeutige Kürzel bei Bedarf am Original. Die Regeln gelten für alle Stapel.

**Kartentext**

`question_selector` und `answer_selector` wählen den Inhalt innerhalb von #qa. `ignore` blendet Elemente aus. **Beim Aufdecken** gilt für Desktop und neu erstellte Aufnahmen. „Nur aufgedeckte Lücken“ (`cloze_only` aktiviert) liest die Lösungen. „Gesamten Text vorlesen“ liest den Haupttext mit den aufgedeckten Lösungen erneut. Eine separate Frage mit Fragezeichen vor der ersten Lücke entfällt. Für Originalkarten erneut vorbereiten und synchronisieren, für Hörstapel erneut exportieren und importieren.

Nach manueller Änderung Anki neu starten. `python` und `ffmpeg` verweisen auf lokale Programme.

**Kürzel**

Für „M S“, „Em Er Te“ und viele kurze Großbuchstabenfolgen verwendet Pocket TTS im Satz deutsche Buchstabennamen mit derselben Stimme und demselben Tempo.
