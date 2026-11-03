# Übergabe: Preiskalkulation dj-redoo

Stand: 2026-11-03 · Letzter Commit lokal: `a579cb0` · produktiv: `52fb249`

Dieses Dokument beschreibt den geprüften Zustand der Preisberechnung, die
vorgenommenen Änderungen und die offenen Entscheidungen. Es richtet sich an
die Person, die hier weiterarbeitet.

---

## 1. Umgebung

| Was | Wo |
|---|---|
| Haupt-Repo | `C:\Users\renen\Dev\dj-manage`, Branch `master` |
| Produktion | `ssh djredoo`, Verzeichnis `/opt/dj-redoo` |
| Settings-Modul | `dj_wishlist.settings` |
| Öffentlich | https://app.dj-redoo.de |

**Skript auf Produktion ausführen** (nur so, `manage.py shell` scheitert bei mehrzeiligen Blöcken):

```bash
ssh djredoo 'cd /opt/dj-redoo && docker compose exec -T web python -' < /pfad/skript.py
```

**Tests lokal:**

```bash
cd /c/Users/renen/Dev/dj-manage
docker compose exec -T web python -m pytest wishlist/tests
```

Sollwert: **904 bestanden, 1 übersprungen, 0 Fehler** (897 vor Commit `a579cb0`).

> Fallstrick beim Messen: `transaction.savepoint()` ist **außerhalb** eines
> `atomic`-Blocks ein No-Op — es gibt `None` zurück, und `savepoint_rollback(None)`
> tut nichts. Ein Skript, das damit „read-only" sein soll, schreibt tatsächlich.
> Immer `with transaction.atomic():` benutzen und am Ende eine eigene Ausnahme
> werfen; dann ist der Rollback nachweisbar.

> `manage.py test wishlist` findet nur 6 Tests. 593 der 599 Testfunktionen sind
> pytest-Funktionen auf Modulebene, die unittest nicht einsammelt. Immer pytest benutzen.

**Deployment:**

```bash
ssh djredoo 'cd /opt/dj-redoo && git pull --ff-only origin master && docker compose up -d --build'
```

**Fallstricke beim Messen auf Produktion**

- Der Django-Test-Client braucht `HTTP_HOST="app.dj-redoo.de"` und `secure=True`,
  sonst liefert `SECURE_SSL_REDIRECT` ein HTTP 301.
- Messungen immer in `transaction.savepoint()` / `savepoint_rollback()` kapseln.
- Das Modell heißt `PriceCalculationRevision`, nicht `PricingRevision`.

---

## 2. Architektur in zwei Sätzen

Es gibt **zwei Preis-Engines auf einer gemeinsamen Konfiguration**:

- **V1** `app/wishlist/price_engine.py` (604 Zeilen) — liest `PricingWorkflow`,
  `PricingFormula`, `PricingRule`, `PriceItem`, `PricingPackage`.
- **V2** `app/wishlist/pricing_v2/` (13 Module, 2839 Zeilen) — liest ein flaches
  `PricingProfile.config_json` mit 17 Feldern.

Umgeschaltet wird zur Laufzeit über `AppConfig.pricing_engine_mode`
(`legacy` / `shadow` / `v2`, Vorgabe `legacy`). Zentraler Verteiler ist
`pricing_v2/services.py:calculate_with_mode` (Zeile ~162, liest den Modus bei ~169).

**Produktion läuft auf `legacy`.** V1 interpretiert dieselbe Kalkulator-Konfiguration,
die Preise sind korrekt.

### Wichtige Einstiegspunkte

| Ebene | Aufrufer | Endpunkt |
|---|---|---|
| L1 Öffentliche Buchung | `views.py:826` | `POST /api/price-estimate/` |
| L1 Absenden + Revision | `views.py:552/559/561` | — |
| L2 Event-Bearbeitung | `admin_views.py:995` | `POST /dj-admin/api/price/calculate/` |
| L3 Kalkulator-Vergleich | `pricing_admin_views.py:881` | `POST /dj-admin/api/pricing-v2/workflows/test/` |
| L4 Angebote | `offers.py:196` | — (gesperrt, siehe Abschnitt 5) |

### Eine Besonderheit, die leicht in die Irre führt

`Event` hat **kein** Paket-Feld. Die Verknüpfung liegt ausschließlich in
`EventPriceCalculation` (`models.py:647`).

In `services.py:_legacy_calculate` (ab Zeile 60) gilt deshalb:

- `payload is None` → Paket kommt aus `EventPriceCalculation` (Zeilen 82-89). Korrekt.
- `payload` vorhanden → Paket kommt **nur** aus `payload["package_id"]`.

Wer zum Testen `{"event_id": 7}` ohne `package_id` schickt, bekommt einen anderen
Preis und hält das fälschlich für einen Rechenfehler. Die Edit-Seite sendet
`package_id` korrekt aus dem angehakten Radio (`templates/dj_admin/event_form.html:707`).

---

## 3. Was geprüft und in Ordnung ist

Alle Messungen auf Produktion, read-only mit Rollback.

- **L1 und L2 sind konsistent**: identische Eingaben ergeben beidseitig **730,00 €**.
- **Event 7**: gespeichert 756,96 € = payload-frei 756,96 € = Edit-Seite 756,96 €.
- **Testsuite grün**: 896 bestanden, 1 übersprungen (SQLite-Zeilensperren), 0 Fehler.
- **`offers.py:196`** nutzt den payload-freien Pfad, zieht das Paket also korrekt
  aus `EventPriceCalculation`. Die Verdrahtung stimmt, sobald V2 läuft.

### Datenlage, die auffällt, aber kein Fehler ist

| Event | Beobachtung | Einordnung |
|---|---|---|
| 2 | `total_price=0.00`, keine `EventPriceCalculation`, `distance_km=None` | Fällt korrekt auf „Individuelle Prüfung". Der gespeicherte Wert ist veraltet. |
| 6 | `total_price=None`, rechnet 660,00 € | Veralteter Speicherwert, Rechnung korrekt. |

`PriceCalculationRevision.objects.count() == 0`. Im `legacy`-Modus werden die
DRAFT-Revisionen (`admin_views.py:393-422`) bewusst nicht geschrieben. Erwartet.

---

## 4. Was geändert wurde (Commit `5bb1cdf`)

Beide Änderungen entstanden testgetrieben: erst ein fehlschlagender Test,
Fehlschlag beobachtet, dann die minimale Umsetzung.

### 4.1 JSON-Floats an der Systemgrenze normalisieren

**Problem.** `json.loads` kennt kein `Decimal` und liefert `distance_km: 19.6`
als Float. Der Preiskern lehnt Floats ab, damit keine Binär-Ungenauigkeit in
Geldbeträge gerät. Jeder JSON-Aufruf scheiterte dadurch mit `invalid_input`.

**Warum nicht `_decimal` ändern.** Die Float-Ablehnung ist eine bewusste
Vertragsentscheidung und durch vier Testdateien abgesichert:

- `tests/test_pricing_v2_contracts.py:173` `test_float_decimal_inputs_are_rejected`
- `tests/test_pricing_v2_config.py:73`
- `tests/test_pricing_v2_blocks.py:309`
- `tests/test_pricing_v2_submission.py:123` (prüft `no_float` rekursiv in den Revisionen)

**Lösung.** Einmalige Normalisierung in `services.py:335` `_normalize_json_decimals`,
aufgerufen als erste Zeile von `_calculate` (Zeile 350). Das deckt beide
`PricingInput.from_mapping`-Aufrufe ab (Zeile 359 und 422).

`Decimal(str(40.5))` ist exakt, es geht also nichts verloren. `type(x) is float`
lässt `bool` und `int` auf ihren strengen Pfaden; `nan`/`inf` überleben als
Zeichenkette und werden von `_decimal` weiterhin als nichtfinit abgelehnt.

Betroffene Felder: `distance_km`, `discount_percent`, `discount_amount`.
`custom_items` bewusst nicht — die sind Admin-only (`services.py:337-338`
lehnt sie öffentlich ab) und die Oberfläche sendet dort Zeichenketten.

Neue Tests: `app/wishlist/tests/test_pricing_v2_json_float_boundary.py`.
Die drei Bool-Tests sind Regressionswächter, keine neuen Anforderungen.

### 4.2 Echte Diagnose im Kalkulator

**Problem.** `pricing_admin_views.py:893-902` (in `test_workflow`, ab Zeile 854)
gab jede Ursache als denselben Fixtext aus und verbarg damit, welche Referenz
fehlt. Deshalb blieb Abschnitt 5 so lange unentdeckt.

**Lösung.** Kuratierte `PricingValidationError`-Meldungen werden samt `field`
durchgereicht. Für `ValueError`/`TypeError`/`KeyError` bleibt die generische
Meldung, weil deren Text Interna enthalten kann — der bestehende Vertrag
`test_test_lab_does_not_leak_exception_text` gilt unverändert.

Vorher und nachher am selben Aufruf:

```json
{"diagnostic": "Berechnung nicht möglich: Eingabe oder Referenz ungültig.", "code": "invalid_input"}
{"diagnostic": "missing or inactive active profile", "code": "reference_error", "field": "profile"}
```

Keine Template-Änderung nötig: das Lab gibt das komplette JSON aus
(`templates/dj_admin/pricing_v2/workflow.html`, `JSON.stringify(result, null, 2)`).

Neuer Test: `test_test_lab_names_the_failing_reference_instead_of_a_generic_message`
in `tests/test_pricing_v2_workflow_admin.py`.

---

## 5. V2-Profil — gelöst in `a579cb0`

Auf Produktion galt `PricingProfile.objects.count() == 0`. `services.py:360-362`
verlangt genau ein Profil mit Status `ACTIVE`, sonst `reference_error`.
Ein DB-Constraint `unique_active_pricing_profile` erlaubt höchstens eines,
der Check kann also nur bei null zuschlagen.

### Die Fehlannahme, die das lange blockiert hat

Ich hatte angenommen, V1 und V2 seien strukturell unvereinbare Preismodelle und
V2 rechne ausschließlich aus den 17 flachen `config_json`-Feldern. **Das ist
falsch.** V2 führt dieselben `workflow_json`-Blöcke aus wie V1 und benutzt für
`rules` und `formula` **dieselben** `PricingRule`- und `PricingFormula`-Objekte —
`pricing_v2/advanced.py` ruft sogar `SafeFormulaEvaluator` aus der V1-Engine auf.

Workflow 2 „Basis-Paket #1: Buchung" besteht aus
`[package, items, rules{2,3}, formula{1}]`. Die Blöcke `duration`, `travel`,
`guest_tiers` und `rounding` kommen darin **nicht** vor und laufen dort also nie —
ihre Konfigurationswerte sind für die Buchung wirkungslos.
`validate_profile_config` verlangt die 17 Schlüssel dennoch vollständig.

Damit war die Aufgabe keine Modellübersetzung, sondern das Befüllen von Feldern,
die überwiegend gar nicht zum Einsatz kommen.

### Die V1-Konfiguration, dekodiert

`PricingFormula` 1, Modus `add`:

```
max(0, ceil((duration_minutes - 360) / 60)) * 60 + max(0, 2 * distance - 100) * 0.30
```

`PricingRule` 2: `flat_add +90` wenn `guest_count >= 51` und `workflow_id in [2]`
`PricingRule` 3: `flat_add -80` wenn `with_sound == False` und `workflow_id in [2]`
`PricingRule` 1 („wochend zuschlag", `percent_add 15`) ist aktiv, aber in
Workflow 2 **nicht eingebunden** — nachgemessen liefern Samstag, Sonntag und
Dienstag denselben Preis.

Daraus ergibt sich die Preismatrix bei sechs Stunden und bis 50 km:

| | mit Tontechnik | ohne Tontechnik |
|---|---|---|
| bis 50 Gäste | 660 € | 580 € |
| ab 51 Gästen | 750 € | 670 € |

Dazu 60 € je angefangene Stunde über sechs und 0,30 €/km über 100 km Hin- und
Rückfahrt.

### Der Befehl

```bash
docker compose exec -T web python manage.py setup_pricing_profile
```

Idempotent: ist bereits ein Profil aktiv, bleibt es unverändert.
Validiert die Konfiguration vor dem Schreiben, bricht sonst mit `CommandError` ab.
Jedes der 17 Felder ist in
`app/wishlist/management/commands/setup_pricing_profile.py` begründet.

Zwei Umrechnungen waren nicht offensichtlich:

- **Anfahrt.** V1 rechnet auf der Hin- und Rückfahrt, V2s `travel_block`
  (`blocks.py:197`, Label „one-way distance beyond included km") auf der
  einfachen Strecke. Deshalb halbierte Freigrenze und doppelter Satz:
  `(d − 50) × 0,60 ≡ (2d − 100) × 0,30`. Auch die Schwelle stimmt — V1 berechnet
  ab `2d > 100`, V2 ab `d > 50`.
- **Gästezuschlag.** V2s `guest_tiers_block` rechnet **prozentual**
  (`base × tier_value / 100`) und kann einen festen Betrag von 90 € nicht
  abbilden. Der Zuschlag bleibt deshalb Regel 2, die V2 selbst ausführt. Die
  Staffel ist neutral (`value: '0'`), muss aber alle Gästezahlen abdecken, weil
  `select_tier` sonst einen Fehler wirft.
- **Rundung.** V1 rundet nicht (756,96 bleibt 756,96). `rounding_step` darf nicht
  `0` sein, deshalb `0.01` — wirkungslos auf Centbeträge.

### Nachweis

Gegen die **echte Produktionskonfiguration**, Profil in einem `atomic`-Block
angelegt und zurückgerollt: **11 von 11 Fällen identisch**, keine Abweichung,
kein Fehler. Abgedeckt waren Samstag/Sonntag/Dienstag, mit und ohne Tontechnik,
1 bis 200 Gäste, 0 bis 120 km, 5 bis 10 Stunden und ein Rabattfall.

Lokal über alle drei Modi gemessen — `legacy`, `shadow`, `v2` liefern alle
730,00 € bzw. 810,00 €.

Die Sollwerte in `tests/test_setup_pricing_profile.py` sind an der Produktion
**nachgemessen**, nicht aus dem Code abgeleitet. Ein Test, der nur „V1 == V2"
prüft, würde eine gemeinsame Abweichung beider Engines nicht bemerken.

### Was noch zu entscheiden ist

Der Modus steht weiterhin auf `legacy`, und das Profil ist **nur lokal** angelegt.
Für Produktion:

1. `git pull` und `manage.py setup_pricing_profile` auf dem Server ausführen.
2. `pricing_engine_mode` auf `shadow` setzen und über
   `manage.py pricing_v2_compare` mitlaufen lassen.
3. Erst bei dauerhafter Deckungsgleichheit auf `v2`.

Schritt 3 hat eine Nebenwirkung, die bewusst zu entscheiden ist: im `v2`-Modus
entfernt die Event-Bearbeitung das manuelle Feld `total_price` und ersetzt es
durch `admin-current-estimate` (siehe
`tests/test_event_edit_price_save.py:107`). Im `legacy`-Modus bleibt es editierbar.

---

## 6. Angebots-Ebene ist gesperrt

`offers.py:192-199` sperrt die gesamte Angebots-Funktion hinter
`pricing_engine_mode == 'v2'`. Auf Produktion empirisch bestätigt:

```
build_draft       PricingValidationError: offers require V2 pricing mode | field=pricing_engine_mode
release_offer     PricingValidationError: offers require V2 pricing mode
add_adjustment    PricingValidationError: offers require V2 pricing mode
```

Passend dazu sind `ManualPriceAdjustment` und `PriceCalculationRevision` leer.

Die Angebote rechnen also **nicht falsch, sondern gar nicht**.

### Nach Abschnitt 5 lokal nachgemessen: die Kette funktioniert

Mit aktivem Profil und `pricing_engine_mode = 'v2'`, an einem vollständigen
Ereignis (70 Gäste, 18:00–23:00, 19,6 km, ohne Tontechnik), in einem
`atomic`-Block angelegt und zurückgerollt:

```
add_adjustment  OK   ManualPriceAdjustment "Treuerabatt" -25,00
build_draft     OK   PriceCalculationRevision kind=draft
release_offer   OK   PriceCalculationRevision kind=offer  brutto=645,00
                     Event.total_price danach 645,00
```

Gegenrechnung: 660 + 90 (ab 51 Gästen) − 80 (ohne Tontechnik) = 670, fünf Stunden
liegen unter der Freigrenze, 19,6 km ebenfalls, Anpassung −25 → **645,00 €**.

Die Angebots-Ebene ist damit vollständig funktionsfähig, sobald der Modus auf `v2`
steht. `offers.py:196` nutzt den payload-freien Pfad und zieht das Paket korrekt
aus `EventPriceCalculation`.

**Noch nicht gemessen:** die Preis-Platzhalter in E-Mail und PDF.

---

## 7. Zwei Oberflächenfehler — behoben in `52fb249`

In `app/templates/dj_admin/pricing_v2/workflow.html`, beide testgetrieben behoben.

**Die Einschätzung im ersten Punkt war zu harmlos.** `'X-CSRFToken:token'` war kein
falsch gesetzter Header, sondern ein **`SyntaxError`**: ein nackter String als
Objekt-Eintrag ohne Wert. Damit war das **gesamte `<script>` der Aktivierungsseite
nicht parsebar** — nicht nur das Speichern von Referenzfällen scheiterte, sondern
jede Interaktion dort: „V2 aktivieren", „Auf Legacy zurückstellen",
„Block hinzufügen", das Testlabor. Die Seite rendert normal und sieht funktionsfähig
aus, kein Knopf reagiert. Genau deshalb fiel es nie auf.

Betroffen war ausschließlich der Zweig `{% if activation_report %}`, also
`activation_page` (`pricing_admin_views.py:910`, URL `dj_admin:pricing_v2_activation`).
`workflows_page` rendert diesen Block nicht und war nie betroffen — gemessen mit
`node --check` gegen beide Render-Varianten.

Beim zweiten Punkt war zusätzlich die **Logik** falsch, nicht nur die Argumentzahl:
`canvas.insertBefore(li.nextElementSibling, li)` ist korrekt. Die ursprüngliche Form
hätte auch mit zwei Argumenten beim zweitletzten Element auf `null` gelaufen.

Wichtig für die Reihenfolge der Arbeit: Solange dieser `SyntaxError` bestand, wäre
Weg 1 aus Abschnitt 5 (Profil anlegen, dann `shadow` aktivieren) über die
Oberfläche **gar nicht durchführbar** gewesen — der Aktivierungsknopf war tot.

### Test

`app/wishlist/tests/test_pricing_v2_workflow_builder_ui.py` führt das gerenderte
Skript in `node:vm` aus, nach dem Muster von `test_pricing_v2_admin_ui.py`
(dort Zeile 11-67). Das `Element`-Double erzwingt den DOM-Vertrag von
`insertBefore` (zwei Argumente, Referenzknoten muss Kind sein) und prüft
Header-Namen auf eingebettete Doppelpunkte.

Belege:

```
Gegenprobe insertBefore zurückgedreht → TypeError: 2 arguments required, but only 1 present
Gegenprobe CSRF-Header zurückgedreht  → SyntaxError: Unexpected string
wiederhergestellt                      → 1 passed
pytest wishlist/tests                  → 897 bestanden, 1 übersprungen, 0 Fehler
node --check (beide Varianten)         → syntaktisch gültig
```

Der neue Sollwert der Suite ist damit **897 bestanden, 1 übersprungen**.

**Deployt am 2026-11-02.** Am ausgelieferten Artefakt nachgemessen: beide
Seiten rendern HTTP 200, der alte nackte String ist verschwunden, und das von
Produktion gelieferte Skript ist durch einen echten Parser bestätigt.

```
activation  4921 B  node --check -> gültig
workflows   3604 B  node --check -> gültig
```

Der Weg über die Oberfläche aus Abschnitt 5 ist damit wieder begehbar.

---

## 8. Frühere Änderung im selben Zusammenhang

Commit `f880c45` behob das ursprünglich gemeldete Problem „kalkulierter Preis
wird in der Buchung nicht angezeigt". Es war **kein** Fehler im Backend: das
öffentliche Formular verlangte die Felder nicht, die der Rechner braucht.

Geändert in `app/templates/wishlist/event_form.html`: `f-street`, `f-zip`,
`f-city`, `f-guest-count`, `f-time-start`, `f-time-end` sind jetzt Pflicht,
und `stepValidate(3)` prüft sie.

Wichtig für das Verständnis: Das mehrstufige Formular hat **kein** `<form>`-Element,
es sendet per `fetch`. `required` wirkt dort nur semantisch — die eigentliche
Sperre ist `stepValidate(3)`.

Commit `01e8775` ergänzte `.dockerignore`, weil Symlinks in
`app/theme/static_src/node_modules` den Docker-Build brechen
(`invalid file request .../cross-env`).

---

## 9. Empfohlene nächste Schritte

1. ~~Mit Renen die 17 Profilwerte klären.~~ Erledigt in `a579cb0`: die Werte sind
   aus der V1-Konfiguration abgeleitet und gegen Produktion nachgemessen
   (11 von 11 Fällen identisch). **Noch nicht deployt**, Profil besteht nur lokal.
2. Auf Produktion `manage.py setup_pricing_profile` ausführen, dann
   `pricing_engine_mode` auf `shadow` setzen und über
   `manage.py pricing_v2_compare` beobachten. Erst bei dauerhafter
   Deckungsgleichheit auf `v2`. Vor Schritt `v2` die Nebenwirkung am
   `total_price`-Feld aus Abschnitt 5 entscheiden.
3. Die veralteten Speicherwerte bei Event 2 und 6 bereinigen oder bewusst stehen lassen.
4. ~~Die zwei Oberflächenfehler aus Abschnitt 7 beheben.~~ Erledigt in `52fb249`
   und deployt.
5. Nach Umstellung auf `v2` die Preis-Platzhalter in E-Mail und PDF prüfen —
   der einzige Teil der Angebots-Ebene, der noch nicht gemessen ist.
6. Prüfen, ob der stillschweigend ignorierte Rabatt gewollt ist: Workflow 2 hat
   keinen `discount`-Block, deshalb verwerfen **beide** Engines ein übergebenes
   `discount_percent` ohne Hinweis. Nachgemessen: 10 % Rabatt ändern den Preis
   nicht. Konsistent, aber womöglich nicht beabsichtigt.

---

## 10. Nicht versionierte Dateien im Arbeitsverzeichnis

```
.env.bak-20261030          Sicherung vor Eintrag des Geoapify-Schlüssels
app/db.sqlite3.bak-20261030 Sicherung der lokalen Datenbank
.serena/ .playwright-mcp/   Werkzeug-Verzeichnisse
```

Auf Produktion liegt zusätzlich `/opt/dj-redoo/app/db.sqlite3.bak-20261030`
als Sicherung vor dem Deployment.

Lokal ist Paket 1 auf `is_active=False` gesetzt, weil `setup_basis_package`
ein neues Paket 2 anlegte statt das alte zu aktualisieren. Lokal rechnet
das System damit dieselben 730,00 € wie die Produktion.
