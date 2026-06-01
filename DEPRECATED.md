# Deprecated Code & Artefakte

Diese Datei dokumentiert toten Code, alte Backups und ungenutzte Felder, die
**bewusst noch nicht entfernt** wurden. Begründung: erst nach Audit-Phase 4
re-evaluieren, ob Cleanup safe ist (Backup-Audit-Trail, mögliche externe
Referenzen).

Aktualisiert bei jeder Phase.

## Backup-Kopien von `app.py`

Pfad | Status | Anmerkung
--- | --- | ---
`app-Chief2025.py` | git-tracked | Snapshot 2025-12, **nicht** mehr ausführen.
`app-DB_Surface7.py` | git-tracked | Snapshot 2025-12 (DB-Surface), abweichendes Schema.
`app-DESKTOP-EHGJHEG.py` | nicht getrackt | Lokale Windows-Hostname-Kollision.
`app.py Original` | nicht getrackt | Initial-Version vor Refactor.
`app_backup_20250913_171953.py` | nicht getrackt | Auto-Backup.
`app - Kopie.bak`, `app - Kopie (2).bak` | nicht getrackt | OneDrive-Konflikte.

→ Entfernen geplant in Phase 6 (Architektur-Refactor), wenn Blueprints stehen
und die alten Routen nirgends mehr referenziert sind.

## Dead-Code in `database.py`

Die gesamte Datei ist effektiv tot — `db = SQLAlchemy()` instanziert eine
zweite Engine, die nirgends `init_app` erhält. Alle Models darin
(`User`, `Subscription`, `Module`, `ModuleAccess`, `VisitorAnalytics`) werden
in `app.py` neu definiert. Phase 1 (PR 1.2) wird die Models konsolidieren —
bis dahin bleibt `database.py` als Read-Reference.

## Ungenutzte DB-Spalten

Spalte | Tabelle | Anmerkung
--- | --- | ---
`woocommerce_id` | users | Geplante Integration nie umgesetzt; nullable, kostet nichts.
`woocommerce_order_id` | subscriptions (in database.py — nie aktiv) | Wie oben.

→ Bleiben, bis WooCommerce-Decision endgültig (Phase 6).

## Legacy-Test-Scripts (Root)

Datei | Status | Anmerkung
--- | --- | ---
`test_implementation.py` | git-tracked, **nicht** in pytest-Suite | Manuelles Smoke-Script aus Pre-Phase-0-Zeit. Prüft u.a. eine `.secret_key`-Datei, die im aktuellen Code (`app.py:19-37`) nicht mehr gelesen wird — `SECRET_KEY` kommt jetzt ausschliesslich aus ENV (PR 1.1). Bleibt für Historie, wird in Phase 6 (Architektur-Refactor) zusammen mit anderen Root-Scripts entsorgt. Aktuelle Tests dafür: `tests/test_config.py`.
`IMPLEMENTATION_SUMMARY.md` | git-tracked | Dokumentiert die alte `.secret_key`-File-Strategie. Historisches Dokument, **nicht aktuell**. Verschiebung nach `docs/legacy/` in Phase 2 (zusammen mit den 43 anderen Root-`*.md`).

## Auskommentierter Code in `app.py`

- Email-Verifizierung (`app.py:1259-1263`) — temporär deaktiviert wegen
  Gmail-SMTP-Issues auf Railway. Phase 2 ersetzt SMTP durch SendGrid/Mailgun.
- Stripe-Webhook — **nicht** vorhanden im Code, vorheriger Audit-Report war
  hier falsch. Kein Cleanup nötig.

## Andere Artefakte

- `app.zip` (~6 MB im Root, nicht getrackt) — alter Komplett-Export.
- `Backup/`-Ordner (nicht getrackt) — manuelle DB/Modul-Backups.
- `flask-env/`, `flask-env-new/` (nicht getrackt) — Virtualenvs.
- 43 `*.md`-Files im Root — sollen in Phase 2 nach `docs/` umziehen.

## Custom-Migration-Skripte

37 Stück (`register_*.py`, `add_*.py`, `migrate_*.py`, `delete_*.py`).
Werden in Phase 2 nach `legacy_migrations/` verschoben, sobald Alembic
übernimmt. Vorher: einzeln dokumentieren, welche bereits gegen die Prod-DB
gelaufen sind.
