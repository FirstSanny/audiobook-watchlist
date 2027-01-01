"""Small, dependency-free UI translations keyed by the English source string.

English is the default and the source language: every key in ``TRANSLATIONS`` is
the exact English text shown in the UI, and the value is its German rendering.
To add another language, create another ``dict[str, str]`` with the same English
keys and register it in ``TRANSLATIONS_BY_LANGUAGE``.
"""

from __future__ import annotations

from typing import Any

SUPPORTED_LANGUAGES = ("en", "de")

TRANSLATIONS: dict[str, str] = {
    "Audiobook Watchlist – home": "Audiobook Watchlist – Startseite",
    "Search titles": "Titel suchen",
    "Search": "Suche",
    "Settings": "Einstellungen",
    "Admin settings": "Admin-Einstellungen",
    "Settings tabs": "Einstellungsbereiche",
    "Language settings": "Spracheinstellungen",
    "Save settings": "Einstellungen speichern",
    "Preferences": "Einstellungen",
    "Log out": "Abmelden",
    "Menu": "Menü",
    "Main navigation": "Hauptnavigation",
    "New": "Neu",
    "Discover": "Entdecken",
    "Watched": "Überwacht",
    "Listening": "Hörverlauf",
    "Lists": "Listen",
    "Last scan: {value}": "Letzter Scan: {value}",
    "No completed scan yet.": "Noch kein Scan abgeschlossen.",
    "Last digest: {value}": "Letzte Sammelmail: {value}",
    "Last push: {value}": "Letzter Push: {value}",
    "Scan error: {error}": "Scan-Fehler: {error}",
    "Mail error: {error}": "Mail-Fehler: {error}",
    "Push error: {error}": "Push-Fehler: {error}",
    # Home / New
    "Newly found releases and preorders.": "Neu gefundene Erscheinungen und Vorbestellungen.",
    "No new titles right now. Add an author, narrator or series watch on the": (
        "Gerade keine neuen Titel. Lege auf der Seite"
    ),
    "page.": "eine Autor-, Sprecher- oder Serien-Überwachung an.",
    "New on Audible": "Neu bei Audible",
    "Discover more": "Mehr entdecken",
    "The Audible catalogue is unavailable right now. Try again later.": (
        "Der Audible-Katalog ist gerade nicht erreichbar. Versuche es später erneut."
    ),
    "No new releases found in the Audible catalogue.": (
        "Keine Neuerscheinungen im Audible-Katalog gefunden."
    ),
    # Follow controls
    "Following": "Gefolgt",
    "Paused": "Pausiert",
    "Pause": "Pausieren",
    "Resume": "Fortsetzen",
    "Unfollow": "Nicht mehr folgen",
    "Follow": "Folgen",
    # Title detail
    "By": "Von",
    "Narrated by": "Gelesen von",
    "Release date": "Erscheinungsdatum",
    "Preorder": "Vorbestellung",
    "Length": "Länge",
    "Language": "Sprache",
    "All languages": "Alle Sprachen",
    "Audible rating": "Audible-Bewertung",
    "1 rating": "1 Bewertung",
    "{count} ratings": "{count} Bewertungen",
    "1 review": "1 Rezension",
    "{count} reviews": "{count} Rezensionen",
    "Publisher": "Verlag",
    "About this title": "Über diesen Titel",
    "View on Audible": "Bei Audible ansehen",
    "Open in Audiobookshelf": "In Audiobookshelf öffnen",
    "From the Audible catalogue — not tracked by a watch.": (
        "Aus dem Audible-Katalog – nicht durch eine Überwachung erfasst."
    ),
    "This title is not on your watchlist yet.": "Dieser Titel ist noch nicht auf deiner Watchlist.",
    "Find more in Discover": "Mehr in Entdecken finden",
    "Add to watchlist": "Zur Watchlist hinzufügen",
    "Title added to your watchlist.": "Titel zur Watchlist hinzugefügt.",
    "Title is already on your watchlist.": "Titel ist bereits auf deiner Watchlist.",
    "Could not load the title from the Audible catalogue.": (
        "Titel konnte nicht aus dem Audible-Katalog geladen werden."
    ),
    "Status": "Status",
    "reserved by {user}": "reserviert von {user}",
    "bought by {user}": "gekauft von {user}",
    "ignored by {user}": "ignoriert von {user}",
    "Available in Audiobookshelf": "Verfügbar in Audiobookshelf",
    "In Audiobookshelf": "In Audiobookshelf",
    "Reserve (I'll buy it)": "Reservieren (ich kaufe es)",
    "Release reservation": "Reservierung freigeben",
    "Mark as bought": "Als gekauft markieren",
    "Ignore": "Ignorieren",
    # States and kinds
    "Reserved": "Reserviert",
    "Bought": "Gekauft",
    "Present": "Vorhanden",
    "Ignored": "Ignoriert",
    "Author": "Autor",
    "Narrator": "Sprecher",
    "Series": "Serie",
    "Authors": "Autoren",
    "Narrators": "Sprecher",
    # Watched
    "Authors, narrators and series that are checked on every scan.": (
        "Autoren, Sprecher und Serien, die bei jedem Scan geprüft werden."
    ),
    "No watches yet. Add an author, narrator or series watch below.": (
        "Noch keine Überwachungen. Füge unten eine Autor-, Sprecher- oder Serien-Überwachung hinzu."
    ),
    "Active": "Aktiv",
    "Kind": "Art",
    "ASIN": "ASIN",
    "Region": "Region",
    "Languages": "Sprachen",
    "Last scan": "Letzter Scan",
    "name match": "Namenssuche",
    "never": "nie",
    "Last error: {error}": "Letzter Fehler: {error}",
    "Edit": "Bearbeiten",
    "Delete": "Löschen",
    "Add a watch": "Überwachung hinzufügen",
    "Type": "Typ",
    "Name": "Name",
    "Audible ASIN": "Audible-ASIN",
    "optional for authors and narrators": "optional für Autoren und Sprecher",
    "Add watch": "Überwachung anlegen",
    (
        "A series watch needs the ASIN of the series. Author and narrator watches match by "
        "name; an optional ASIN narrows author matching. New watches start with the current "
        "catalogue as baseline, so only later releases and preorders are reported. Deleting "
        "a watch also removes its titles."
    ): (
        "Eine Serien-Überwachung benötigt die ASIN der Serie. Autor- und "
        "Sprecher-Überwachungen gleichen über den Namen ab; eine optionale ASIN "
        "schränkt die Autor-Zuordnung ein. Neue Überwachungen nutzen den aktuellen "
        "Katalog als Ausgangsbasis, damit nur spätere Erscheinungen und "
        "Vorbestellungen gemeldet werden. Das Löschen einer Überwachung entfernt "
        "auch ihre Titel."
    ),
    "Following {authors}, {narrators}, {series}": ("Verfolgt: {authors}, {narrators}, {series}"),
    "1 author": "1 Autor",
    "{count} authors": "{count} Autoren",
    "1 narrator": "1 Sprecher",
    "{count} narrators": "{count} Sprecher",
    "1 series": "1 Serie",
    "{count} series": "{count} Serien",
    # Watch edit
    "Edit watch": "Überwachung bearbeiten",
    "Change what this watch looks for. Pause state and scan history stay as they are.": (
        "Ändere, wonach diese Überwachung sucht. Pausenzustand und Scan-Verlauf bleiben erhalten."
    ),
    "Save changes": "Änderungen speichern",
    "Cancel": "Abbrechen",
    (
        "A series watch needs the ASIN of the series. Author and narrator watches match by "
        "name; an optional ASIN narrows author matching."
    ): (
        "Eine Serien-Überwachung benötigt die ASIN der Serie. Autor- und "
        "Sprecher-Überwachungen gleichen über den Namen ab; eine optionale ASIN "
        "schränkt die Autor-Zuordnung ein."
    ),
    # Author / narrator / series pages
    "Live catalogue results are unavailable right now.": (
        "Live-Ergebnisse aus dem Katalog sind gerade nicht verfügbar."
    ),
    "No titles by this author yet.": "Noch keine Titel von diesem Autor.",
    "No titles by this narrator yet.": "Noch keine Titel von diesem Sprecher.",
    "No titles in this series yet.": "Noch keine Titel in dieser Serie.",
    # Lists
    "Titles grouped by where they are in the buying and library flow.": (
        "Titel, gruppiert nach ihrer Position im Kauf- und Bibliotheksablauf."
    ),
    "No titles here.": "Keine Titel vorhanden.",
    # Search
    "Title, author, series, ASIN, publisher": "Titel, Autor, Serie, ASIN, Verlag",
    "Sort": "Sortieren",
    "Browse categories, bestsellers and new releases, or search the Audible catalogue.": (
        "Kategorien, Bestseller und Neuerscheinungen entdecken oder den "
        "Audible-Katalog durchsuchen."
    ),
    "Browse by category": "Nach Kategorie stöbern",
    "subcategories": "Unterkategorien",
    "Bestsellers": "Bestseller",
    "New releases": "Neuerscheinungen",
    "Top rated": "Top-Bewertet",
    "Category not found": "Kategorie nicht gefunden",
    "This category is not available.": "Diese Kategorie ist nicht verfügbar.",
    "Browse Discover": "Zurück zu Discover",
    "Previous page": "Vorherige Seite",
    "More titles": "Weitere Titel",
    "More pages": "Weitere Seiten",
    "No titles found in this category.": "In dieser Kategorie wurden keine Titel gefunden.",
    "No catalogue titles available right now.": ("Derzeit sind keine Katalogtitel verfügbar."),
    "Search titles by name, author, series, ASIN or publisher.": (
        "Suche Titel nach Name, Autor, Serie, ASIN oder Verlag."
    ),
    "No titles matched your search.": "Keine Titel entsprechen deiner Suche.",
    "In your lists": "In deinen Listen",
    "From the Audible catalogue": "Aus dem Audible-Katalog",
    "The Audible catalogue is unavailable right now — results only include your own lists.": (
        "Der Audible-Katalog ist gerade nicht erreichbar – Ergebnisse stammen nur "
        "aus deinen Listen."
    ),
    "Newest": "Neueste",
    "Oldest": "Älteste",
    "Title (A-Z)": "Titel (A–Z)",
    "Author (A-Z)": "Autor (A–Z)",
    # Discover
    "Search the Audible catalogue for titles, authors, narrators and series.": (
        "Durchsuche den Audible-Katalog nach Titeln, Autoren, Sprechern und Serien."
    ),
    "Search the Audible catalogue": "Audible-Katalog durchsuchen",
    "Title, author, narrator or series": "Titel, Autor, Sprecher oder Serie",
    "What do you want to listen to next?": "Was möchtest du als Nächstes hören?",
    "Enter a title, author, narrator or series name to search the Audible catalogue.": (
        "Gib einen Titel-, Autor-, Sprecher- oder Seriennamen ein, um den "
        "Audible-Katalog zu durchsuchen."
    ),
    "Try one of these:": "Probiere eines davon:",
    "The catalogue is taking a break": "Der Katalog macht gerade Pause",
    "Best matches for “{query}”": "Beste Treffer für „{query}“",
    "Audiobook": "Hörbuch",
    "No catalogue titles matched your search.": "Keine Katalogtitel entsprechen deiner Suche.",
    # Listening history
    "Your Audiobookshelf listening history, matched to this login by email or username.": (
        "Dein Hörverlauf aus Audiobookshelf, per E-Mail oder Benutzername diesem Login zugeordnet."
    ),
    "Loading listening history…": "Hörverlauf wird geladen…",
    "JavaScript is off.": "JavaScript ist deaktiviert.",
    "Load the list": "Liste laden",
    "Audiobookshelf is not configured.": "Audiobookshelf ist nicht konfiguriert.",
    "Configure Audiobookshelf in Settings": ("Audiobookshelf in den Einstellungen konfigurieren"),
    "Ask an admin to configure Audiobookshelf in Settings.": (
        "Bitte einen Admin, Audiobookshelf in den Einstellungen zu konfigurieren."
    ),
    (
        "Listening history is unavailable right now. Audiobookshelf could not be reached. "
        "Try again later."
    ): (
        "Der Hörverlauf ist gerade nicht verfügbar. Audiobookshelf war nicht "
        "erreichbar. Versuche es später erneut."
    ),
    "No matching Audiobookshelf user": "Kein passender Audiobookshelf-Benutzer",
    "This login could not be matched to an Audiobookshelf user.": (
        "Diesem Login konnte kein Audiobookshelf-Benutzer zugeordnet werden."
    ),
    "Looked for email": "Gesucht wurde nach E-Mail",
    "and username": "und Benutzername",
    "Title, author, narrator, ASIN": "Titel, Autor, Sprecher, ASIN",
    "Time range": "Zeitraum",
    "Device": "Gerät",
    "All devices": "Alle Geräte",
    "Apply": "Anwenden",
    "Reset": "Zurücksetzen",
    "All time": "Gesamt",
    "Last 7 days": "Letzte 7 Tage",
    "Last 30 days": "Letzte 30 Tage",
    "Last 90 days": "Letzte 90 Tage",
    "Last 365 days": "Letzte 365 Tage",
    "All types": "Alle Typen",
    "Books": "Hörbücher",
    "Podcasts": "Podcasts",
    "Newest first": "Neueste zuerst",
    "Oldest first": "Älteste zuerst",
    "No listening sessions match these filters.": ("Keine Hörsitzungen passen zu diesen Filtern."),
    "by {author}": "von {author}",
    "Last session: {date}": "Letzte Sitzung: {date}",
    "{count} sessions · {time} in total": "{count} Sitzungen · {time} insgesamt",
    "Listening history pages": "Seiten des Hörverlaufs",
    "Previous": "Zurück",
    "Next": "Weiter",
    "Page {page} of {total_pages}": "Seite {page} von {total_pages}",
    "starts at {time}": "beginnt bei {time}",
    "from the start": "von Anfang an",
    "0 min": "0 Min.",
    "<1 min": "<1 Min.",
    "{hours} h {minutes:02d} min": "{hours} Std. {minutes:02d} Min.",
    "{hours} h": "{hours} Std.",
    "{minutes} min": "{minutes} Min.",
    "1 session": "1 Sitzung",
    "{count} sessions": "{count} Sitzungen",
    "1 different title": "1 verschiedener Titel",
    "{count} different titles": "{count} verschiedene Titel",
    "{time} listened": "{time} gehört",
    # Settings
    (
        "Saved values are stored in the database and take precedence over environment "
        "variables. They apply to the pages, scheduled scans, mail and push notifications."
    ): (
        "Gespeicherte Werte liegen in der Datenbank und haben Vorrang vor "
        "Umgebungsvariablen. Sie gelten für die Seiten, geplante Scans, E-Mail und "
        "Push-Benachrichtigungen."
    ),
    "Users & roles": "Benutzer & Rollen",
    "No users have signed in yet.": "Noch keine Benutzer angemeldet.",
    "Username": "Benutzername",
    "Role": "Rolle",
    "Created": "Erstellt",
    "Last login": "Letzter Login",
    "Change role": "Rolle ändern",
    "Role for {username}": "Rolle für {username}",
    "Save": "Speichern",
    "Base URL": "Basis-URL",
    "Public URL (for browser links)": "Öffentliche URL (für Browser-Links)",
    "API key": "API-Schlüssel",
    "configured": "konfiguriert",
    "not set": "nicht gesetzt",
    "Leave blank to keep the current key": ("Leer lassen, um den aktuellen Schlüssel zu behalten"),
    "Clear stored key": "Gespeicherten Schlüssel löschen",
    "Library": "Bibliothek",
    "Library name or id (empty selects the first)": (
        "Name oder ID der Bibliothek (leer wählt die erste)"
    ),
    "Save Audiobookshelf": "Audiobookshelf speichern",
    "Mail": "E-Mail",
    "SMTP host": "SMTP-Host",
    "SMTP port": "SMTP-Port",
    "SMTP user": "SMTP-Benutzer",
    "SMTP password": "SMTP-Passwort",
    "Leave blank to keep the current password": (
        "Leer lassen, um das aktuelle Passwort zu behalten"
    ),
    "Clear stored password": "Gespeichertes Passwort löschen",
    "Sender address": "Absenderadresse",
    "Recipients": "Empfänger",
    "Save mail": "E-Mail speichern",
    "Push (ntfy)": "Push (ntfy)",
    "Last push error: {error}": "Letzter Push-Fehler: {error}",
    "Enable push notifications": "Push-Benachrichtigungen aktivieren",
    "ntfy server URL": "ntfy-Server-URL",
    "Topic": "Thema",
    "Access token": "Zugriffstoken",
    "Leave blank to keep the current token": ("Leer lassen, um das aktuelle Token zu behalten"),
    "Clear stored token": "Gespeichertes Token löschen",
    "Save push settings": "Push-Einstellungen speichern",
    "Send test push": "Test-Push senden",
    "Send test mail": "Test-Mail senden",
    "Audible & scanning": "Audible & Scannen",
    "Scan scheduler:": "Scan-Zeitplan:",
    "enabled": "aktiviert",
    "disabled": "deaktiviert",
    "(set by SCAN_ENABLED).": "(festgelegt durch SCAN_ENABLED).",
    "Current schedule:": "Aktueller Zeitplan:",
    "Maximum catalogue pages": "Maximale Katalogseiten",
    "Scan time (HH:MM)": "Scan-Zeit (HH:MM)",
    "Scan timezone": "Zeitzone des Scans",
    "Save Audible settings": "Audible-Einstellungen speichern",
    # Preferences
    "Choose the app language and the audiobook languages you prefer.": (
        "Wähle die App-Sprache und die Hörbuchsprachen, die du bevorzugst."
    ),
    "App language": "App-Sprache",
    "Audiobook languages": "Hörbuchsprachen",
    "Used as the default language filter for new watches and follows.": (
        "Wird als Standard-Sprachfilter für neue Überwachungen und Follows verwendet."
    ),
    "German": "Deutsch",
    "English": "Englisch",
    "French": "Französisch",
    "Spanish": "Spanisch",
    "Italian": "Italienisch",
    "Dutch": "Niederländisch",
    "Polish": "Polnisch",
    "Swedish": "Schwedisch",
    "Japanese": "Japanisch",
    "Save preferences": "Einstellungen speichern",
    # Flash messages
    "Watch added.": "Überwachung hinzugefügt.",
    "Watch updated.": "Überwachung aktualisiert.",
    "Watch deleted, including its titles.": "Überwachung inklusive ihrer Titel gelöscht.",
    "Watch not found.": "Überwachung nicht gefunden.",
    "Watch paused.": "Überwachung pausiert.",
    "Watch resumed.": "Überwachung fortgesetzt.",
    "Already following.": "Wird bereits verfolgt.",
    "Title reserved for you.": "Titel für dich reserviert.",
    "Reservation released.": "Reservierung freigegeben.",
    "Marked as bought. Waiting for import into Audiobookshelf.": (
        "Als gekauft markiert. Warte auf den Import in Audiobookshelf."
    ),
    "Title ignored.": "Titel ignoriert.",
    "Only the user who reserved this title can release it.": (
        "Nur wer diesen Titel reserviert hat, kann die Reservierung freigeben."
    ),
    "Only the user who reserved this title can mark it as bought.": (
        "Nur wer diesen Titel reserviert hat, kann ihn als gekauft markieren."
    ),
    "Only new titles can be ignored.": "Nur neue Titel können ignoriert werden.",
    "Settings saved.": "Einstellungen gespeichert.",
    "Role updated.": "Rolle aktualisiert.",
    "At least one admin is required.": "Mindestens ein Admin ist erforderlich.",
    "User not found.": "Benutzer nicht gefunden.",
    "Choose admin or user.": "Wähle Admin oder Benutzer.",
    "Preferences saved.": "Einstellungen gespeichert.",
    "Already reserved by {user}.": "Bereits von {user} reserviert.",
    "Title cannot be reserved (state: {state}).": (
        "Titel kann nicht reserviert werden (Status: {state})."
    ),
    "Push test failed: {error}": "Push-Test fehlgeschlagen: {error}",
    "Test push sent.": "Test-Push gesendet.",
    "Mail test failed: {error}": "Mail-Test fehlgeschlagen: {error}",
    "Test mail sent.": "Test-Mail gesendet.",
    # Validation
    "Choose author, narrator or series.": "Wähle Autor, Sprecher oder Serie.",
    "Enter a name (at most 200 characters).": ("Gib einen Namen ein (höchstens 200 Zeichen)."),
    "ASIN must be 10 letters or digits.": (
        "Die ASIN muss aus 10 Buchstaben oder Ziffern bestehen."
    ),
    "A series watch needs the series ASIN.": (
        "Eine Serien-Überwachung benötigt die ASIN der Serie."
    ),
    "Region must be a short code such as de, uk or us.": (
        "Die Region muss ein kurzer Code wie de, uk oder us sein."
    ),
    "Languages must be comma-separated words such as german,english.": (
        "Sprachen müssen durch Kommas getrennte Wörter sein, z. B. german,english."
    ),
    "Enter at least one language.": "Gib mindestens eine Sprache ein.",
    "Choose English or Deutsch.": "Wähle Englisch oder Deutsch.",
    # Runtime and release prefixes
    "hr": "Std.",
    "hrs": "Std.",
    "min": "Min.",
    "mins": "Min.",
    "Preorder · ": "Vorbestellung · ",
    "Releases ": "Erscheint ",
    "Released ": "Erschienen ",
    # Recommendations
    "Recommendations": "Empfehlungen",
    "Recommendations (LLM)": "Empfehlungen (LLM)",
    "Loading recommendations…": "Empfehlungen werden geladen…",
    "What do you feel like listening to?": "Worauf hast du Lust zu hören?",
    "e.g. fantasy with fights, but not too combat-heavy": (
        "z. B. Fantasy mit Kampf, aber nicht zu kampflastig"
    ),
    "Get recommendations": "Empfehlungen holen",
    "Describe what you feel like listening to. The model sees your listening history, the "
    "Audible categories and real catalogue titles, and picks from those.": (
        "Beschreibe, worauf du Lust hast. Das Modell sieht deinen Hörverlauf, die "
        "Audible-Kategorien und echte Katalogtitel und wählt daraus aus."
    ),
    "Wish-based recommendations need an LLM connection.": (
        "Wunsch-Empfehlungen brauchen eine LLM-Verbindung."
    ),
    "Connect one in Settings": "Verbinde eine in den Einstellungen",
    "The LLM request failed: {error}": "Die LLM-Anfrage ist fehlgeschlagen: {error}",
    "No catalogue titles matched your wish. Try a broader description.": (
        "Keine Katalogtitel passen zu deinem Wunsch. Beschreibe es etwas allgemeiner."
    ),
    "The model did not pick any of the candidates. Try again or change the wish.": (
        "Das Modell hat keinen der Kandidaten ausgewählt. Versuche es erneut oder ändere den "
        "Wunsch."
    ),
    "Picked for you": "Für dich ausgewählt",
    "For: {wish}": "Für: {wish}",
    "Because you listened to {name}": "Weil du {name} gehört hast",
    "More {genre}": "Mehr {genre}",
    "Connect Audiobookshelf to personalise recommendations with your listening history.": (
        "Verbinde Audiobookshelf, um Empfehlungen mit deinem Hörverlauf zu personalisieren."
    ),
    "In Audiobookshelf, not listened yet": "In Audiobookshelf, noch nicht gehört",
    "Search mode": "Suchmodus",
    "Catalogue": "Katalog",
    "AI recommendation": "KI-Empfehlung",
    "Instant catalogue search for titles, authors, narrators and series.": (
        "Sofortige Katalogsuche nach Titeln, Autoren, Sprechern und Serien."
    ),
    "The model sees your listening history and real catalogue titles. Takes about 15–25 seconds.": (
        "Das Modell sieht deinen Hörverlauf und echte Katalogtitel. Dauert etwa 15–25 Sekunden."
    ),
    "{count} unlistened titles in your library": "{count} ungehörte Titel in deiner Bibliothek",
    "An OpenAI-compatible chat endpoint suggests titles for a free-text wish. It receives the "
    "listening history, the Audible category tree and real catalogue titles as candidates.": (
        "Ein OpenAI-kompatibler Chat-Endpunkt schlägt Titel zu einem Freitext-Wunsch vor. Er "
        "bekommt den Hörverlauf, den Audible-Kategoriebaum und echte Katalogtitel als "
        "Kandidaten."
    ),
    "Enable wish-based recommendations": "Wunsch-Empfehlungen aktivieren",
    "Model": "Modell",
    "Timeout (seconds)": "Timeout (Sekunden)",
    "OpenAI-compatible endpoint: the Hermes API server (http://<host>:8642/v1, model "
    "hermes-agent) or a LiteLLM proxy both work.": (
        "OpenAI-kompatibler Endpunkt: der Hermes-API-Server (http://<host>:8642/v1, Modell "
        "hermes-agent) oder ein LiteLLM-Proxy funktionieren beide."
    ),
    "Save LLM settings": "LLM-Einstellungen speichern",
    "Test connection": "Verbindung testen",
    "Configure an LLM base URL and model first.": (
        "Konfiguriere zuerst eine LLM-Basis-URL und ein Modell."
    ),
    "LLM test failed: {error}": "LLM-Test fehlgeschlagen: {error}",
    "LLM connection works: {reply}": "LLM-Verbindung funktioniert: {reply}",
    # Ignore list
    "Ignore list": "Ignorierliste",
    "Hide from recommendations": "Aus Empfehlungen ausblenden",
    "Edit ignore list": "Ignorierliste bearbeiten",
    "Titles here are hidden from your recommendations.": (
        "Titel hier werden in deinen Empfehlungen ausgeblendet."
    ),
    "Already read/listened hides only that title; didn't like it also ignores its series.": (
        "„Schon gelesen/gehört“ blendet nur diesen Titel aus; „Gefällt mir nicht“ ignoriert auch "
        "die Serie."
    ),
    "Already read/listened": "Schon gelesen/gehört",
    "Didn't like it": "Gefällt mir nicht",
    "Didn't like it also ignores the series.": "„Gefällt mir nicht“ ignoriert auch die Serie.",
    "Add titles": "Titel hinzufügen",
    "Search titles or authors": "Titel oder Autor suchen",
    "Title, author or series": "Titel, Autor oder Serie",
    "Reason": "Begründung",
    "Add selected to ignore list": "Ausgewählte zur Ignorierliste hinzufügen",
    "On the ignore list": "Auf der Ignorierliste",
    (
        "Search the Audible catalogue or your watchlist, then pick the titles you never want "
        "to see again."
    ): (
        "Durchsuche den Audible-Katalog oder deine Watchlist und wähle die Titel aus, die du nicht "
        "mehr sehen möchtest."
    ),
    "Ignored titles": "Ignorierte Titel",
    "No ignored titles yet.": "Noch keine ignorierten Titel.",
    "Ignored series": "Ignorierte Serien",
    "Series ignored": "Serie ignoriert",
    "Titles from these series are hidden from your recommendations.": (
        "Titel aus diesen Serien werden in deinen Empfehlungen ausgeblendet."
    ),
    "Remove": "Entfernen",
    "Choose a reason.": "Bitte eine Begründung wählen.",
    "Select at least one title.": "Wähle mindestens einen Titel aus.",
    "Added 1 title to the ignore list.": "1 Titel zur Ignorierliste hinzugefügt.",
    "Added {count} titles to the ignore list.": "{count} Titel zur Ignorierliste hinzugefügt.",
    "Could not load the selected title from the Audible catalogue.": (
        "Der ausgewählte Titel konnte nicht aus dem Audible-Katalog geladen werden."
    ),
    "Removed from the ignore list.": "Von der Ignorierliste entfernt.",
    "Title was not on the ignore list.": "Titel stand nicht auf der Ignorierliste.",
    "Removed series from the ignore list.": "Serie von der Ignorierliste entfernt.",
    "Series was not on the ignore list.": "Serie stand nicht auf der Ignorierliste.",
    # Recommendation loading state
    "Reading your listening history…": "Hörverlauf wird gelesen…",
    "Searching the Audible catalogue…": "Audible-Katalog wird durchsucht…",
    "Asking the AI for its picks…": "Die KI wählt Titel aus…",
    "Recommendations could not be loaded right now. Reload the page to retry.": (
        "Empfehlungen konnten gerade nicht geladen werden. Seite neu laden zum Wiederholen."
    ),
    # Ignore list in Preferences: authors and series
    "Titles, authors and series here are hidden from your recommendations.": (
        "Titel, Autoren und Serien hier werden in deinen Empfehlungen ausgeblendet."
    ),
    "Ignored authors": "Ignorierte Autoren",
    "No ignored authors yet.": "Noch keine ignorierten Autoren.",
    "No ignored series yet.": "Noch keine ignorierten Serien.",
    "Ignore author": "Autor ignorieren",
    "Ignore series": "Serie ignorieren",
    "Stop ignoring": "Nicht mehr ignorieren",
    "Hidden from recommendations": "In Empfehlungen ausgeblendet",
    "Author name is missing.": "Autorenname fehlt.",
    "Series name is missing.": "Serienname fehlt.",
    "Added author to the ignore list.": "Autor zur Ignorierliste hinzugefügt.",
    "Removed author from the ignore list.": "Autor von der Ignorierliste entfernt.",
    "Author was not on the ignore list.": "Autor stand nicht auf der Ignorierliste.",
    "Added series to the ignore list.": "Serie zur Ignorierliste hinzugefügt.",
}

TRANSLATIONS_BY_LANGUAGE: dict[str, dict[str, str]] = {"de": TRANSLATIONS}

# English words whose German plural differs from the singular (used with
# ``translate_plural``). Other keys fall back to their normal translation.
PLURALS_BY_LANGUAGE: dict[str, dict[str, str]] = {"de": {"Series": "Serien"}}


def _language_code(lang: str | None) -> str:
    code = (lang or "en").strip().lower().replace("_", "-")
    if code in TRANSLATIONS_BY_LANGUAGE:
        return code
    return code.split("-", 1)[0]


def _format(text: str, kwargs: dict[str, Any]) -> str:
    if not kwargs:
        return text
    try:
        return text.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        return text


def translate(text: str, lang: str | None = None, **kwargs: Any) -> str:
    """Translate ``text`` into ``lang``; unknown texts and ``en`` stay unchanged."""
    table = TRANSLATIONS_BY_LANGUAGE.get(_language_code(lang))
    translated = table.get(text, text) if table is not None else text
    return _format(translated, kwargs)


def translate_plural(text: str, lang: str | None, count: int, **kwargs: Any) -> str:
    """Translate ``text`` for ``count``; the plural table is optional."""
    code = _language_code(lang)
    if count != 1:
        table = PLURALS_BY_LANGUAGE.get(code, {})
        if text in table:
            return _format(table[text], kwargs)
    return translate(text, lang, **kwargs)
