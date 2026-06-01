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

## Dead-Code in `database.py` + `analytics_middleware.py`

`database.py` instanziert ein zweites `SQLAlchemy()`, das nirgends `init_app`
erhaelt — die echte Instanz lebt in `app.py:83`. Die Models in `database.py`
beschreiben zusaetzlich ein **veraltetes Schema** (z.B. `ModuleCategory` als
Enum statt Tabelle, fehlendes `ELITE_PRO`, fehlendes
`User.subscription_started_at`-JSON-Feld). Eine 1:1-Konsolidierung wuerde
Schema brechen.

`analytics_middleware.py` importiert aus `database.py`, wird aber in `app.py`
nirgends registriert. Die aktive Tracking-Logik ist `app.py:track_visitor()`.

**Status nach PR 1.2** (`fix/dedupe-models`):
- Beide Files loesen beim Import `DeprecationWarning` aus.
- Modul-Docstrings dokumentieren Schema-Abweichungen und korrekte Quelle.
- Regression-Test `tests/test_legacy_db_module.py`:
  - `database.db is not app.db` (Instanz-Trennung garantiert).
  - Source-Scan blockt neue `from database import ...`-Imports ausserhalb
    der Allowlist.

**Phase 6** entfernt beide Files, sobald `app.py` in Blueprints aufgeteilt ist.

Bestehende Importer (in Allowlist):
- `analytics_middleware.py` (selbst Legacy)
- `migrate_analytics.py` (einmaliges Migrationsscript)
- `migrations/register_trading_mit_risiko.py` (alte Modul-Registrierung)

## Ungenutzte DB-Spalten

Spalte | Tabelle | Anmerkung
--- | --- | ---
`woocommerce_id` | users | Geplante Integration nie umgesetzt; nullable, kostet nichts.
`woocommerce_order_id` | subscriptions (in database.py — nie aktiv) | Wie oben.

→ Bleiben, bis WooCommerce-Decision endgültig (Phase 6).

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
