"""
Migration: Registriere "SOS-REBL Rocket Man" Modul
Erstellt: 24. Februar 2026
Beschreibung: StockBee Pradeep Bondes Swing-Trading-Strategie mit Range Expansion, Back Look und Quality Filters
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import app, db, ModuleCategory, ModuleSubcategory, LearningModule

def register_module():
    """Registriert das SOS-REBL Rocket Man Modul in der Datenbank"""

    with app.app_context():
        # Prüfe ob Modul bereits existiert
        existing = LearningModule.query.filter_by(slug='sos-rebl-rocket-man').first()
        if existing:
            print(f"✅ Modul 'sos-rebl-rocket-man' existiert bereits (ID: {existing.id})")
            return

        # Finde oder erstelle die Kategorie "Trading Strategien"
        category = ModuleCategory.query.filter_by(slug='trading-strategien').first()
        if not category:
            category = ModuleCategory(
                name='Trading Strategien',
                slug='trading-strategien',
                description='Bewährte Trading-Strategien und Entry-Methoden',
                icon='🎯',
                sort_order=7
            )
            db.session.add(category)
            db.session.commit()
            print(f"✅ Kategorie 'Trading Strategien' erstellt (ID: {category.id})")

        # Finde oder erstelle die Unterkategorie "Swing Trading Setups"
        subcategory = ModuleSubcategory.query.filter_by(slug='swing-trading-setups').first()
        if not subcategory:
            subcategory = ModuleSubcategory(
                name='Swing Trading Setups',
                slug='swing-trading-setups',
                description='Swing-Trading-Einstiegsmethoden und Pattern-Recognition',
                category_id=category.id,
                sort_order=1
            )
            db.session.add(subcategory)
            db.session.commit()
            print(f"✅ Unterkategorie 'Swing Trading Setups' erstellt (ID: {subcategory.id})")

        # Erstelle das neue Modul
        new_module = LearningModule(
            title='SOS-REBL Rocket Man',
            slug='sos-rebl-rocket-man',
            description='Die visuelle Swing-Trading-Strategie von StockBee: Range Expansion erkennen, Fuel Leak vermeiden, Quality Filter anwenden. Mit interaktiver 8-Punkte-Checkliste.',
            content='SOS-REBL Rocket Man: Start of Swing, Range Expansion, Back Look 4 Days, Quality Filters (Tight Candles, Close on High, 4th Candle Line Test) und Weather Check.',
            template_file='sos-rebl-rocket-man.html',
            subcategory_id=subcategory.id,
            difficulty='Fortgeschritten',
            estimated_time=45,
            is_published=True,
            is_premium=True,
            required_subscription='premium',
            sort_order=1
        )

        db.session.add(new_module)
        db.session.commit()

        print(f"✅ Modul 'SOS-REBL Rocket Man' erfolgreich registriert!")
        print(f"   - ID: {new_module.id}")
        print(f"   - Slug: {new_module.slug}")
        print(f"   - Kategorie: {category.name}")
        print(f"   - Unterkategorie: {subcategory.name}")
        print(f"   - Template: {new_module.template_file}")
        print(f"   - Premium: Ja (ab Premium)")
        print(f"   - Route: /sos-rebl-rocket-man")
        print(f"")
        print(f"📚 Kernthemen:")
        print(f"   • SOS (Start of Swing) - Visuelle Pattern-Erkennung")
        print(f"   • RE (Range Expansion) - Kerzenkörper-Vergleich + Farbwechsel")
        print(f"   • BL (Back Look 4 Days) - Fuel Leak Check")
        print(f"   • Quality Filters - Tight Candles, Close on High, 4th Candle Line")
        print(f"   • Weather Check - Sektor, Earnings, FED-Events")
        print(f"   • Interaktive 8-Punkte-Checkliste mit Raketen-Animation")

if __name__ == '__main__':
    register_module()
