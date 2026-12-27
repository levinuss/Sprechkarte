# Sprechkarte · Pocket TTS German Standard

Lokale Sprachausgabe für Anki Desktop auf Macs mit Apple Silicon und experimentell auf Intel-Macs. Jürgen liest mit Pocket TTS 4.0.1. Die Sprachausgabe läuft offline.

**Public Beta · Getestet mit Anki 25.09.4 auf macOS mit Apple Silicon.** Auf Intel-Macs wurde die Wiedergabe noch nicht getestet. Windows und Linux werden derzeit nicht unterstützt.

[Kurze Demo mit Ton](https://levinuss.github.io/Sprechkarte/) · [Einstellungen ansehen](docs/settings.png)

![Sprechkarte liest eine Beispielfrage mit Lückenhinweis vor](docs/review.png)

## Installation

Über AnkiWeb installierst du die Erweiterung mit dem Code aus dem Eintrag unter **Extras → Erweiterungen → Erweiterungen herunterladen**. Anki deaktiviert eine bereits aktive GitHub-Version. Nach dem Neustart geht es bei Schritt 2 weiter. Die Einstellungen der beiden Installationen sind getrennt.

Alternativ über GitHub:

1. [Sprechkarte.ankiaddon herunterladen](https://github.com/levinuss/Sprechkarte/releases/latest/download/Sprechkarte.ankiaddon). In Anki unter Extras → Erweiterungen → Aus Datei installieren das Paket Sprechkarte.ankiaddon auswählen und Anki neu starten.
2. Im Assistenten auf „Sprachmodell installieren“ klicken. Nach „Später“ ist der Assistent unter Extras → Sprechkarte einrichten erreichbar.
3. Sobald „Bereit“ erscheint, auf „Fertig“ klicken und einen Stapel öffnen. Contanki ist nur für Controller nötig.

Sprechkarte verwendet auf Apple Silicon und Intel ausschließlich ONNX Runtime mit Pocket TTS 4.0.1, Jürgen und INT8-Backbone. Der Assistent lädt das [Modell von Kyutai](MODEL.md) einmalig von GitHub (ca. 100 MB) und prüft die SHA-256-Prüfsummen. Die Einrichtung benötigt macOS 13 oder neuer, Internet und 1 GB freien Speicher für Python, FFmpeg und die Laufzeit. Danach funktioniert die Sprachausgabe offline. Auf Intel steht ein Praxistest noch aus.

Die Laufzeit liegt in `~/Library/Application Support/Sprechkarte/runtime-onnx-v1`. Für ältere Entwicklungsstände die Einrichtung einmal neu starten. Persönliche Ausspracheregeln liegen unter `~/Library/Application Support/Sprechkarte/local`. Aufnahmen nach der Neueinrichtung erneut vorbereiten und synchronisieren.

### Updates

Für AnkiWeb-Installationen übernimmt Anki die Updates unter **Extras → Erweiterungen → Nach Aktualisierungen suchen**. Verwende nur einen Installationsweg.

Bei der GitHub-Version gilt Folgendes. Unter **Extras → Sprechkarte – Nach Updates suchen …** fragt das Add-on GitHub nach der aktuellen Version. Öffne bei Bedarf die verlinkte Release-Seite und installiere das neue Paket wie oben beschrieben. Vorhandene Modelldateien bleiben erhalten.

### One-by-One

Für das automatische Vorlesen der Frage einschließlich der Lückenhinweise aktiviere die Fragenautomatik. Die Antworten kannst du unabhängig davon ausschalten. Das gilt auch, wenn Ankizin sofort zur verdeckten Rückseite wechselt. Einzelne Zahlen und medizinische Begriffe können falsch ausgesprochen werden.

## Audio vorbereiten

**Extras → Sprechkarte – Originalkarten vertonen …** bereitet Aufnahmen für Ankizin vor. Dein Lernstand bleibt erhalten. Vor jedem Durchlauf mit passenden Karten fordert Sprechkarte eine Anki-Sicherung der Sammlung ohne Medien an. Die Wiedergabe über die angepasste Vorlage ist derzeit auf AnkiMobile beschränkt.

Unter **Extras → Sprechkarte – Hörstapel exportieren …** kannst du eine separate Übungskopie mit MP3s erstellen. Das Tempo ist im Audio festgelegt. Alle Lücken einer Antwort werden gemeinsam aufgedeckt. Bewertungen dieser Kopie ändern den Lernstand der Originalkarten nicht. Beim Synchronisieren kann der neue Stapel auch auf anderen Geräten erscheinen. Details zur [mobilen Hörprobe](MOBILE.md).

## Einstellungen und Status

Unter **Extras → Sprechkarte – Einstellungen** lassen sich Automatik, Fragen und Antworten, Tempo, Lautstärke, Lückentexte, Vorladen, Statusknopf und Tastenkürzel anpassen. Neue Kürzel gelten ab dem nächsten Öffnen des Lernmodus. Das Add-on speichert die Einstellungen für diese Anki-Installation. Über **Erweiterungen → Sprechkarte → Konfiguration → Erweitert** bleibt die JSON-Konfiguration zugänglich. Nach JSON-Änderungen Anki neu starten.

Oben rechts zeigt das farbige Wellensymbol den Status von Sprechkarte. In schmalen Fenstern entfällt die Beschriftung. Halte den Mauszeiger kurz auf das Symbol, um Tempo, Wiederholung, Pause, Stopp und Automatik zu steuern. Ein Klick hält das Menü offen. Ein weiterer Klick, ein Klick außerhalb oder Esc schließt es. „Lädt“ bedeutet, dass die Stimme noch vorbereitet wird. „Vertonung“ zeigt die laufende Audioerzeugung an. Der Fortschritt gewichtet alle Abschnitte gleich. „Auto“ gilt nur für die Sitzung. „Wiederholen“ liest auch im manuellen Modus. Nach fünf Minuten in der Stapelübersicht wird das Modell entladen.

## Im Reviewer

| Umschalt + Taste | Aktion |
|---|---|
| ↑ / ↓ | Tempo um 0,1 ändern und gemeinsam für Fragen und Antworten speichern |
| R | Seite wiederholen |
| P | Pause oder Fortsetzen |
| S | Aktuelle Seite stoppen |
| T | Automatik für diese Sitzung umschalten |
| ← / → | Voriger oder nächster Abschnitt |

In Contanki als eigene Aktionen eintragen. Das Tempo gilt über alle Stapel und Profile derselben Anki-Installation. Standard für beide Seiten ist 1,0. Beim Wechsel verarbeitet FFmpeg den ursprünglichen Abschnitt erneut und setzt die Wiedergabe ungefähr an der bisherigen Stelle fort. Dabei kann eine kurze Pause entstehen. Ein Testton belegt die stabile Grundfrequenz, extreme Einstellungen können die Sprachqualität beeinträchtigen.

Bei ProjektAnki liest das Add-on den Haupttext. Auf der Vorderseite hörst du „Lücke“ und den sichtbaren Hinweis. Unter **Extras → Sprechkarte – Einstellungen → Beim Aufdecken** wählst du für Desktop und neu vorbereitete Aufnahmen zwischen **Nur aufgedeckte Lücken** (Standard) und **Gesamten Text vorlesen**. Bei One-by-One liest Sprechkarte zunächst nur die jeweils neu aufgedeckten Lücken. Erst mit der letzten Lücke liest der zweite Modus die gesamte Antwort. Noch verdeckte Lösungen bleiben geheim. Eine separate Frage mit Fragezeichen vor der ersten Lücke wird beim Aufdecken übersprungen. Für Originalkarten nach einer Änderung erneut vorbereiten und synchronisieren. Für separate Hörstapel den Export und Import wiederholen. Bilder, farblich versteckte Inhalte und per Skript nachgeladene Elemente können die Erkennung beeinträchtigen. Eingebettete Kartentöne können gleichzeitig laufen.

## Entwicklung

Mit Python 3.12 und `python3 build.py` entstehen zwei Pakete ohne Gewichte. `Sprechkarte.ankiaddon` ist für die manuelle Installation vorgesehen. `Sprechkarte-AnkiWeb.ankiaddon` ist ausschließlich für den Upload auf AnkiWeb bestimmt. Anki vergibt beim Download eine numerische Paket-ID. Mit Ankis Python prüft `python tests/ankiweb_install.py` beide Installationsreihenfolgen in temporären Ordnern. Der Modell-Download ist auf das geprüfte Release `model-v1` festgelegt. Für einen separaten Modell-Build erwartet `build_model.py` die entpackten, geprüften Dateien unter `sprechkarte/onnx_models/`.

`python3 -m unittest tests/model_test.py tests/installer_onnx_test.py tests/updates_test.py` führt die Tests für Installer und Updates aus. Für die Reviewer-Tests benötigst du die Anki-Python-Umgebung mit Qt WebEngine. Der Installationscheck `python3 tests/installed_onnx.py` lädt Abhängigkeiten und das Modell in ein temporäres Verzeichnis.

## Lizenz

Der Quellcode von Sprechkarte steht unter der [GNU AGPL v3](LICENSE) (AGPL-3.0-only). Für das separat heruntergeladene [Sprachmodell von Kyutai](MODEL.md) gilt CC BY 4.0.
