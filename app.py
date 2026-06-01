# app.py - Didis Premium Trading Academy mit Menüsystem
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, flash, send_from_directory, abort
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
import os
import re
import enum
import secrets
from datetime import datetime, timedelta
from dotenv import load_dotenv

# Environment Variables laden
load_dotenv()

# App-Konfiguration
app = Flask(__name__)

# === KRITISCHE SICHERHEITSKONFIGURATION ===

# 1. SECRET_KEY Validierung (PRODUCTION-KRITISCH!)
secret_key = os.environ.get('SECRET_KEY')
flask_env = os.environ.get('FLASK_ENV', 'development')

if flask_env == 'production' and not secret_key:
    raise ValueError(
        "KRITISCHER FEHLER: SECRET_KEY muss in Production gesetzt sein!\n"
        "Setzen Sie SECRET_KEY in der .env Datei oder als Umgebungsvariable.\n"
        "Generieren Sie einen sicheren Key mit: python -c 'import secrets; print(secrets.token_hex(32))'"
    )

# In Development: Fallback zu generiertem Key (mit Warnung)
if not secret_key:
    secret_key = secrets.token_hex(32)
    print("[WARNING] Kein SECRET_KEY gesetzt. Verwende temporaeren Key fuer Development.")
    print("[WARNING] Sessions werden bei jedem Neustart ungueltig!")
    print("[WARNING] Fuer Production: Setzen Sie SECRET_KEY in .env")

app.secret_key = secret_key

# 2. Session-Security basierend auf Umgebung
is_production = flask_env == 'production'

app.config.update(
    SESSION_COOKIE_SECURE=is_production,  # HTTPS-only in Production
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
    WTF_CSRF_ENABLED=True,
    WTF_CSRF_TIME_LIMIT=None  # CSRF-Token läuft nicht ab (Session-basiert)
)

# CSRF-Schutz aktivieren
csrf = CSRFProtect(app)

# Rate Limiting aktivieren (Schutz vor Brute-Force)
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

limiter = Limiter(
    app=app,
    key_func=get_remote_address,
    default_limits=["200 per day", "50 per hour"],
    storage_uri="memory://",  # In-Memory für Development, für Production: Redis
    strategy="fixed-window"
)

# Database-Pfad konfigurieren
basedir = os.path.abspath(os.path.dirname(__file__))

# Nutze PostgreSQL wenn DATABASE_URL gesetzt ist (Railway), sonst SQLite
database_url = os.environ.get('DATABASE_URL')
if database_url:
    # Fix: Railway nutzt postgres://, aber SQLAlchemy braucht postgresql://
    if database_url.startswith('postgres://'):
        database_url = database_url.replace('postgres://', 'postgresql://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = database_url
else:
    # Lokales SQLite
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(basedir, 'didis_academy.db')

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Database initialisieren
db = SQLAlchemy(app)

# === FLASK-MAIL KONFIGURATION ===

from flask_mail import Mail, Message

# Flask-Mail Konfiguration
app.config['MAIL_SERVER'] = os.environ.get('MAIL_SERVER', 'smtp.gmail.com')
app.config['MAIL_PORT'] = int(os.environ.get('MAIL_PORT', 587))
app.config['MAIL_USE_TLS'] = os.environ.get('MAIL_USE_TLS', 'True') == 'True'
app.config['MAIL_USERNAME'] = os.environ.get('MAIL_USERNAME')
app.config['MAIL_PASSWORD'] = os.environ.get('MAIL_PASSWORD')
app.config['MAIL_DEFAULT_SENDER'] = os.environ.get('MAIL_DEFAULT_SENDER', 'noreply@didis-academy.com')

mail = Mail(app)
print(f"📧 Flask-Mail konfiguriert (Server: {app.config['MAIL_SERVER']})")

# Analytics-Modell direkt definieren (für korrekte db-Instanz)
class VisitorAnalytics(db.Model):
    """Tracking für Besucher-Analytics mit IP-basierter Deduplizierung"""
    __tablename__ = 'visitor_analytics'
    
    id = db.Column(db.Integer, primary_key=True)
    
    # Visitor Information
    ip_address = db.Column(db.String(45), nullable=False)  # IPv6 support
    user_agent = db.Column(db.Text)
    
    # Page Information
    page_url = db.Column(db.String(500), nullable=False)
    page_title = db.Column(db.String(200))
    referrer = db.Column(db.String(500))
    
    # Session Information
    session_id = db.Column(db.String(100))
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)  # Null für anonyme Besucher
    
    # Timestamps
    visited_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    
    # Geographic Information (optional)
    country = db.Column(db.String(2))  # ISO country code
    city = db.Column(db.String(100))
    
    # Device Information
    device_type = db.Column(db.String(20))  # mobile, desktop, tablet
    browser = db.Column(db.String(50))
    os = db.Column(db.String(50))
    
    def to_dict(self):
        return {
            'id': self.id,
            'ip_address': self.ip_address,
            'page_url': self.page_url,
            'page_title': self.page_title,
            'visited_at': self.visited_at.isoformat() if self.visited_at else None,
            'user_id': self.user_id,
            'device_type': self.device_type,
            'browser': self.browser,
            'os': self.os
        }

print("VisitorAnalytics-Modell definiert")


# === PATH-TRAVERSAL SANITIZER (PR 1.3) ===

# Erlaubte Extensions fuer /Screenshots/<filename>.
# Stand 2025-12: templates/Screenshots enthaelt .jpg .png .pdf .txt .mp4 - alle
# legitim und durch direkte File-Reads servierbar. Erweitern nur, wenn ein
# neuer Asset-Typ bewusst hinzugefuegt wird.
_ALLOWED_SCREENSHOT_EXTS = frozenset({
    '.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg',
    '.pdf', '.txt', '.mp4',
})

# Whitelist-Pattern fuer module.template_file (Admin-controlled DB-Spalte).
# Bestehende Templates haben gemischte Casing (Position_Sizing_Kelly.html,
# Kelly_Simulator.html) und Hyphens (better-volume-lernseite.html), daher
# A-Z + a-z + 0-9 + _ + -.
_TEMPLATE_FILENAME_RE = re.compile(r'^[A-Za-z0-9_\-]+\.html$')


def safe_screenshot_filename(name):
    """Validiert /Screenshots/<filename>-Param gegen Path-Traversal.

    Returns sanitized name oder None (= 404 ausloesen).
    Blockiert: Pfad-Trennzeichen, NUL-Bytes, hidden files, falsche Extensions.
    """
    if not name:
        return None
    if any(c in name for c in ('/', '\\', '\x00')):
        return None
    if name.startswith('.'):
        return None  # blockt '.', '..', '.htaccess' etc.
    parts = name.rsplit('.', 1)
    if len(parts) != 2:
        return None
    ext = '.' + parts[1].lower()
    if ext not in _ALLOWED_SCREENSHOT_EXTS:
        return None
    return name


def safe_template_filename(name):
    """Validiert module.template_file vor render_template()/send_from_directory().

    Returns sanitized name oder None (= Fallback auf module_default.html).
    """
    if not name:
        return None
    return name if _TEMPLATE_FILENAME_RE.match(name) else None

# Analytics-Middleware direkt implementieren
def track_visitor():
    """Einfache Visitor-Tracking Funktion"""
    # Prüfe ob Request getrackt werden soll
    static_extensions = ['.css', '.js', '.ico', '.png', '.jpg', '.jpeg', '.gif', '.svg', '.woff', '.woff2', '.ttf']
    if any(request.path.endswith(ext) for ext in static_extensions):
        return
    
    if request.path.startswith('/api/'):
        return
    
    # Bot-Erkennung
    user_agent = request.headers.get('User-Agent', '').lower()
    bot_patterns = ['bot', 'crawler', 'spider', 'scraper', 'curl', 'wget']
    if any(pattern in user_agent for pattern in bot_patterns):
        return
    
    try:
        # Client-IP ermitteln
        if request.headers.get('X-Forwarded-For'):
            ip_address = request.headers.get('X-Forwarded-For').split(',')[0].strip()
        elif request.headers.get('X-Real-IP'):
            ip_address = request.headers.get('X-Real-IP')
        elif request.headers.get('CF-Connecting-IP'):
            ip_address = request.headers.get('CF-Connecting-IP')
        else:
            ip_address = request.remote_addr or '127.0.0.1'
        
        # Session-ID generieren
        if 'analytics_session_id' not in session:
            import uuid
            session['analytics_session_id'] = str(uuid.uuid4())
        
        # Device-Type bestimmen (einfache Version)
        user_agent_string = request.headers.get('User-Agent', '')
        if 'mobile' in user_agent_string.lower():
            device_type = 'mobile'
        elif 'tablet' in user_agent_string.lower():
            device_type = 'tablet'
        else:
            device_type = 'desktop'
        
        # Page-Title mapping
        page_titles = {
            '/': 'Home - Didis Premium Trading Academy',
            '/login': 'Login - Didis Premium Trading Academy',
            '/admin/analytics': 'Analytics Dashboard - Didis Premium Trading Academy',
            '/trading-tools': 'Trading-Tools - Didis Premium Trading Academy'
        }
        
        # Analytics-Eintrag erstellen
        analytics_entry = VisitorAnalytics(
            ip_address=ip_address,
            user_agent=user_agent_string[:500] if user_agent_string else None,  # Limit für DB
            page_url=request.url,
            page_title=page_titles.get(request.path, f"Seite {request.path} - Didis Premium Trading Academy"),
            referrer=request.headers.get('Referer'),
            session_id=session['analytics_session_id'],
            user_id=session.get('user_id'),
            device_type=device_type,
            browser='Unknown',
            os='Unknown'
        )
        
        db.session.add(analytics_entry)
        db.session.commit()
        
    except Exception as e:
        # Fehler beim Tracking sollen die App nicht crashen
        print(f"Analytics Tracking Error: {e}")
        db.session.rollback()

# Registriere die Tracking-Funktion
app.before_request(track_visitor)
print("Analytics-Tracking aktiviert")

# === EMAIL HELPER FUNCTIONS ===
import threading

def send_email(to, subject, template, **kwargs):
    """
    Sendet eine Email mit HTML-Template (SYNCHRON)
    
    Args:
        to: Empfänger-Email
        subject: Email-Betreff
        template: Name des Templates (ohne .html)
        **kwargs: Variablen für Template-Rendering
    
    Returns:
        bool: True wenn erfolgreich, False bei Fehler
    """
    try:
        msg = Message(
            subject=subject,
            recipients=[to],
            html=render_template(f'emails/{template}.html', **kwargs)
        )
        mail.send(msg)
        print(f"✅ Email gesendet: {subject} → {to}")
        return True
    except Exception as e:
        print(f"❌ Email-Fehler: {e}")
        import traceback
        traceback.print_exc()
        return False

def send_email_async(to, subject, template, **kwargs):
    """
    Sendet eine Email mit HTML-Template im Background-Thread (ASYNCHRON)
    Verhindert Timeouts bei langsamen SMTP-Servern (z.B. Gmail)
    
    Args:
        to: Empfänger-Email
        subject: Email-Betreff
        template: Name des Templates (ohne .html)
        **kwargs: Variablen für Template-Rendering
    """
    def send_async():
        with app.app_context():
            try:
                msg = Message(
                    subject=subject,
                    recipients=[to],
                    html=render_template(f'emails/{template}.html', **kwargs)
                )
                mail.send(msg)
                print(f"✅ [ASYNC] Email gesendet: {subject} → {to}")
            except Exception as e:
                print(f"❌ [ASYNC] Email-Fehler: {e}")
                import traceback
                traceback.print_exc()
    
    # Starte Email-Versand in separatem Thread
    thread = threading.Thread(target=send_async, name=f"email-{to}")
    thread.daemon = True  # Thread beendet sich mit Hauptprozess
    thread.start()
    print(f"📨 [ASYNC] Email-Versand gestartet: {subject} → {to}")

# === EMAIL DEBUG ROUTE ===
@app.route('/admin/test-email')
def test_email():
    """Debug-Route zum Anzeigen der E-Mail-Konfiguration (nur für Admin)"""
    import json
    
    # Session-Debug
    username = session.get('user', {}).get('username')
    logged_in = session.get('logged_in', False)
    
    # Nur für Admin
    if username not in ['admin', 'didi']:
        return f"""<h2>Nicht autorisiert</h2>
        <pre>
Logged in: {logged_in}
Username: {username}
Session user: {session.get('user')}
        </pre>
        <p><a href="/login">Zum Login</a></p>
        """, 403
    
    # E-Mail-Konfiguration anzeigen (kein E-Mail-Versand - verursacht Timeout!)
    result = {
        "status": "⚠️ Gmail SMTP verursacht Timeout auf Railway",
        "logged_in_as": username,
        "mail_server": app.config.get('MAIL_SERVER'),
        "mail_port": app.config.get('MAIL_PORT'),
        "mail_use_tls": app.config.get('MAIL_USE_TLS'),
        "mail_username": app.config.get('MAIL_USERNAME'),
        "mail_password_set": bool(app.config.get('MAIL_PASSWORD')),
        "mail_password_preview": "***" + (app.config.get('MAIL_PASSWORD', '')[-4:] if app.config.get('MAIL_PASSWORD') else ""),
        "mail_default_sender": app.config.get('MAIL_DEFAULT_SENDER'),
        "empfehlung": "Verwende SendGrid, Mailgun oder AWS SES statt Gmail SMTP"
    }
    
    return f"<pre>{json.dumps(result, indent=2, ensure_ascii=False)}</pre>"

# === AUTO-SYNC ON STARTUP ===
def init_modules_on_startup():
    """🚀 VEREINFACHTE Startup-Logik: Stelle nur "Neue Module" Kategorie sicher"""
    try:
        with app.app_context():
            print("\n" + "="*60)
            print("🚀 MODULE SETUP BEIM START")
            print("="*60)

            # Stelle sicher dass "Neue Module" Kategorie existiert
            neue_module_cat = ModuleCategory.query.filter_by(slug='neue-module').first()
            if not neue_module_cat:
                neue_module_cat = ModuleCategory(
                    name='🆕 Neue Module',
                    slug='neue-module',
                    icon='🆕',
                    description='Neu gefundene Module - Bitte in richtige Kategorie verschieben',
                    sort_order=999,
                    is_active=True
                )
                db.session.add(neue_module_cat)
                db.session.commit()
                print("✅ Kategorie '🆕 Neue Module' erstellt")
            else:
                print("✅ Kategorie '🆕 Neue Module' bereits vorhanden")

            print("ℹ️  Nutze Admin-Panel → '🔄 Neue Module scannen' um fehlende Module zu finden")
            print("="*60 + "\n")

        return True

    except Exception as e:
        print(f"⚠️ Fehler beim Module-Setup (nicht kritisch): {str(e)}")
        import traceback
        traceback.print_exc()
        return False

# ❌ ENTFERNT: @app.before_request Hook
# Grund: Läuft bei JEDEM Request (CSS, JS, Images) - zu oft!
# Lösung: Nur beim App-Start aufrufen (siehe unten bei __main__)

# === AUTHENTICATION DECORATORS ===

from functools import wraps
import re

def login_required(f):
    """Decorator: Route erfordert Login"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('logged_in'):
            flash('Bitte melden Sie sich an, um auf diese Seite zuzugreifen.', 'warning')
            return redirect(url_for('login', next=request.url))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    """Decorator: Route erfordert Admin-Rechte"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('logged_in'):
            flash('Bitte melden Sie sich an.', 'warning')
            return redirect(url_for('login', next=request.url))

        username = session.get('user', {}).get('username')
        if username not in ['admin', 'didi']:
            flash('Zugriff verweigert: Admin-Rechte erforderlich.', 'error')
            return redirect(url_for('home'))

        return f(*args, **kwargs)
    return decorated_function

# === PASSWORD VALIDATION ===

def validate_password_strength(password):
    """
    Validiert Passwort-Komplexität für erhöhte Sicherheit.

    Returns:
        (bool, str): (is_valid, error_message)
    """
    if len(password) < 8:
        return False, "Passwort muss mindestens 8 Zeichen lang sein."

    if len(password) > 128:
        return False, "Passwort darf maximal 128 Zeichen lang sein."

    # Mindestens ein Großbuchstabe
    if not re.search(r'[A-Z]', password):
        return False, "Passwort muss mindestens einen Großbuchstaben enthalten."

    # Mindestens ein Kleinbuchstabe
    if not re.search(r'[a-z]', password):
        return False, "Passwort muss mindestens einen Kleinbuchstaben enthalten."

    # Mindestens eine Ziffer
    if not re.search(r'\d', password):
        return False, "Passwort muss mindestens eine Ziffer enthalten."

    # Mindestens ein Sonderzeichen
    if not re.search(r'[!@#$%^&*(),.?":{}|<>_\-+=\[\]\\\/;\'`~]', password):
        return False, "Passwort muss mindestens ein Sonderzeichen enthalten (!@#$%^&* etc.)."

    # Check gegen häufige Passwörter
    common_passwords = [
        'password', '12345678', 'qwerty', 'abc123', 'password1',
        'Password1', 'password123', 'Qwerty123', '123456789',
        'welcome', 'admin123', 'letmein', 'monkey', 'dragon'
    ]

    if password.lower() in [p.lower() for p in common_passwords]:
        return False, "Dieses Passwort ist zu häufig verwendet. Bitte wählen Sie ein einzigartigeres Passwort."

    # Keine einfachen Wiederholungen (z.B. "aaaa", "1111")
    if re.search(r'(.)\1{3,}', password):
        return False, "Passwort darf keine sich wiederholenden Zeichen enthalten (z.B. 'aaaa')."

    return True, "Passwort OK"

# === USER MODELS ===

from werkzeug.security import generate_password_hash, check_password_hash

# Subscription Types - MUSS VOR User Model definiert werden
class SubscriptionType(enum.Enum):
    FREE = "free"
    BASIC = "basic"
    PREMIUM = "premium"  # 30-Minuten-Depot
    ELITE = "elite"      # 5-Minuten-Depot + VIP
    ELITE_PRO = "elite_pro"  # Elite Pro
    MASTERCLASS = "masterclass"

class User(db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    first_name = db.Column(db.String(50))
    last_name = db.Column(db.String(50))

    # Account Status
    is_active = db.Column(db.Boolean, default=True)
    email_verified = db.Column(db.Boolean, default=True)  # Für einfache Registrierung
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_login = db.Column(db.DateTime)

    # Subscription Management
    subscription_type = db.Column(db.Enum(SubscriptionType), default=SubscriptionType.FREE, nullable=False)
    subscription_updated_at = db.Column(db.DateTime)
    subscription_updated_by = db.Column(db.String(80))  # Admin username who changed it
    
    # Tägliche Modul-Freischaltung: Start-Datum pro Subscription-Level
    # Format: {"free": "2025-01-01T00:00:00", "premium": "2025-02-15T00:00:00"}
    subscription_started_at = db.Column(db.JSON, default=dict)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    def can_access_module(self, module):
        """Check if user can access a specific module based on subscription"""
        # Verwende die user_has_access() Methode des Moduls für konsistente Logik
        return module.user_has_access(self.subscription_type.value, self.id)
    
    def get_subscription_start_date(self, subscription_level):
        """Gibt das Start-Datum für ein bestimmtes Subscription-Level zurück"""
        if not self.subscription_started_at:
            # Fallback: Registrierungsdatum für FREE
            if subscription_level == 'free':
                return self.created_at
            return None
        
        date_str = self.subscription_started_at.get(subscription_level)
        if date_str:
            try:
                return datetime.fromisoformat(date_str)
            except (ValueError, TypeError):
                pass
        
        # Fallback für FREE: Registrierungsdatum
        if subscription_level == 'free':
            return self.created_at
        return None
    
    def set_subscription_start_date(self, subscription_level, start_date=None):
        """Setzt das Start-Datum für ein Subscription-Level"""
        if start_date is None:
            start_date = datetime.utcnow()
        
        if not self.subscription_started_at:
            self.subscription_started_at = {}
        
        # Kopie erstellen für SQLAlchemy Change Detection
        new_dates = dict(self.subscription_started_at)
        new_dates[subscription_level] = start_date.isoformat()
        self.subscription_started_at = new_dates
    
    def get_days_since_subscription_start(self, subscription_level):
        """Berechnet die Anzahl der Tage seit Subscription-Start"""
        start_date = self.get_subscription_start_date(subscription_level)
        if not start_date:
            return 0
        
        delta = datetime.utcnow() - start_date
        return max(1, delta.days + 1)  # Mindestens Tag 1

class EmailVerificationToken(db.Model):
    """Token für Email-Verifizierung und Passwort-Reset"""
    __tablename__ = 'email_verification_tokens'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    token = db.Column(db.String(100), unique=True, nullable=False)
    token_type = db.Column(db.String(20), nullable=False)  # 'verify_email' oder 'reset_password'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime)
    
    user = db.relationship('User', backref='verification_tokens')
    
    def is_valid(self):
        """Prüft ob Token noch gültig ist"""
        if self.used_at:
            return False
        return datetime.utcnow() < self.expires_at

class AdminAuditLog(db.Model):
    """Log für alle Admin-Aktionen zur Nachverfolgbarkeit"""
    __tablename__ = 'admin_audit_log'

    id = db.Column(db.Integer, primary_key=True)
    admin_username = db.Column(db.String(80), nullable=False)
    action_type = db.Column(db.String(50), nullable=False)  # 'subscription_change', 'user_activate', 'user_deactivate', 'user_delete'
    target_user_id = db.Column(db.Integer)
    target_username = db.Column(db.String(80))
    old_value = db.Column(db.String(200))
    new_value = db.Column(db.String(200))
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    ip_address = db.Column(db.String(50))

    def __repr__(self):
        return f'<AdminAuditLog {self.admin_username} {self.action_type} on {self.target_username}>'

class UserModuleUnlock(db.Model):
    """Tägliche Modul-Freischaltung: Speichert freigeschaltete Module pro User"""
    __tablename__ = 'user_module_unlocks'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    module_id = db.Column(db.Integer, db.ForeignKey('learning_modules.id'), nullable=False)
    
    # Freischaltungs-Details
    unlocked_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    unlock_day = db.Column(db.Integer, nullable=False)  # Tag seit Subscription-Start (1, 2, 3, ...)
    subscription_level = db.Column(db.String(20), nullable=False)  # "free", "premium", "elite"
    
    # Email-Benachrichtigung
    notification_sent = db.Column(db.Boolean, default=False)
    notification_sent_at = db.Column(db.DateTime, nullable=True)
    
    # Relationships
    user = db.relationship('User', backref=db.backref('module_unlocks', lazy=True))
    module = db.relationship('LearningModule', backref=db.backref('user_unlocks', lazy=True))
    
    # Unique Constraint: Ein Modul kann pro User nur einmal freigeschaltet werden
    __table_args__ = (
        db.UniqueConstraint('user_id', 'module_id', name='unique_user_module_unlock'),
    )
    
    def __repr__(self):
        return f'<UserModuleUnlock user={self.user_id} module={self.module_id} day={self.unlock_day}>'

# === TOKEN GENERATION ===

def generate_verification_token(user_id, token_type='verify_email', expiry_hours=24):
    """
    Generiert einen sicheren Token für Email-Verifizierung oder Passwort-Reset
    
    Args:
        user_id: ID des Users
        token_type: 'verify_email' oder 'reset_password'
        expiry_hours: Gültigkeit in Stunden (Standard: 24h)
    """
    token = secrets.token_urlsafe(32)
    expires_at = datetime.utcnow() + timedelta(hours=expiry_hours)
    
    verification_token = EmailVerificationToken(
        user_id=user_id,
        token=token,
        token_type=token_type,
        expires_at=expires_at
    )
    
    db.session.add(verification_token)
    db.session.commit()
    
    return token

# === MENÜSYSTEM MODELS ===

class ModuleCategory(db.Model):
    """Hauptkategorien wie 'Fundamentalanalyse', 'Technische Analyse'"""
    __tablename__ = 'module_categories'
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    slug = db.Column(db.String(100), unique=True, nullable=False)
    icon = db.Column(db.String(20), default="📊")
    description = db.Column(db.Text)
    sort_order = db.Column(db.Integer, default=100)
    is_active = db.Column(db.Boolean, default=True)
    
    # Relationships
    subcategories = db.relationship('ModuleSubcategory', backref='category', lazy=True)
    modules = db.relationship('LearningModule', backref='category', lazy=True)
    
    def to_dict(self):
        # Alle veröffentlichten Module in dieser Kategorie
        all_modules = [mod for mod in self.modules if mod.is_published]
        
        # Module ohne Unterkategorie (direkte Module)
        direct_modules = [mod for mod in all_modules if mod.subcategory_id is None]
        
        return {
            'id': self.id,
            'name': self.name,
            'slug': self.slug,
            'icon': self.icon,
            'description': self.description,
            'sort_order': self.sort_order,
            'subcategories': [sub.to_dict() for sub in self.subcategories if sub.is_active],
            'modules': [mod.to_dict() for mod in all_modules],
            'direct_modules': [mod.to_dict() for mod in direct_modules]
        }

class ModuleSubcategory(db.Model):
    """Unterkategorien wie '1.1 Bilanzanalyse', '1.2 Kennzahlen'"""
    __tablename__ = 'module_subcategories'
    
    id = db.Column(db.Integer, primary_key=True)
    category_id = db.Column(db.Integer, db.ForeignKey('module_categories.id'), nullable=False)
    name = db.Column(db.String(100), nullable=False)
    slug = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    icon = db.Column(db.String(20), default="📋")
    sort_order = db.Column(db.Integer, default=100)
    is_active = db.Column(db.Boolean, default=True)
    
    # Relationships
    modules = db.relationship('LearningModule', backref='subcategory', lazy=True)
    
    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'slug': self.slug,
            'description': self.description,
            'icon': self.icon,
            'sort_order': self.sort_order,
            'modules': [mod.to_dict() for mod in self.modules if mod.is_published]
        }

class LearningModule(db.Model):
    """Einzelne Lernmodule"""
    __tablename__ = 'learning_modules'
    
    id = db.Column(db.Integer, primary_key=True)
    category_id = db.Column(db.Integer, db.ForeignKey('module_categories.id'), nullable=False)
    subcategory_id = db.Column(db.Integer, db.ForeignKey('module_subcategories.id'), nullable=True)
    
    # Modul Info
    title = db.Column(db.String(200), nullable=False)
    slug = db.Column(db.String(200), unique=True, nullable=False)
    description = db.Column(db.Text)
    icon = db.Column(db.String(20), default="🎯")
    
    # Content
    template_file = db.Column(db.String(200))  # z.B. "magic_line.html"
    content_type = db.Column(db.String(50), default="html")  # html, video, pdf, streamlit
    external_url = db.Column(db.String(500))  # Für Streamlit-Integration
    
    # Access Control
    is_published = db.Column(db.Boolean, default=False)
    is_lead_magnet = db.Column(db.Boolean, default=False)
    required_subscription_levels = db.Column(db.JSON, default=list)  # ["premium", "elite"]
    
    # Lead-Magnet Settings
    lead_magnet_form_url = db.Column(db.String(500))
    lead_magnet_email_template = db.Column(db.Text)
    
    # Sorting & Meta
    sort_order = db.Column(db.Integer, default=100)
    estimated_duration = db.Column(db.Integer, default=30)  # Minuten
    difficulty_level = db.Column(db.String(20), default="beginner")  # beginner, intermediate, advanced
    
    # Tracking
    view_count = db.Column(db.Integer, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    user_progress = db.relationship('ModuleProgress', backref='module', lazy=True)
    
    def to_dict(self):
        return {
            'id': self.id,
            'title': self.title,
            'slug': self.slug,
            'description': self.description,
            'icon': self.icon,
            'content_type': self.content_type,
            'is_lead_magnet': self.is_lead_magnet,
            'required_subscription_levels': self.required_subscription_levels,
            'estimated_duration': self.estimated_duration,
            'difficulty_level': self.difficulty_level,
            'sort_order': self.sort_order
        }
    
    def user_has_access(self, user_subscription="free", user_id=None):
        """
        Prüft ob User Zugriff auf dieses Modul hat.
        
        Zugriff wird gewährt wenn:
        1. Das Modul ein Lead-Magnet ist (kostenlos für alle)
        2. Das User-Level ist mindestens so hoch wie das erforderliche Level
        
        Hierarchie (höher = mehr Zugriff):
        elite_pro > elite > premium > basic > free
        
        Spezialregel: Elite Pro hat Zugriff auf ALLE Module (auch free/premium/elite).
        Andere Subscription-Stufen haben KEINEN Zugriff auf Elite Pro Module.
        
        Args:
            user_subscription: Subscription-Level des Users ("free", "premium", etc.)
            user_id: Optional - User-ID für Prüfung der täglichen Freischaltung
        """
        # Lead-Magnete sind immer verfügbar
        if self.is_lead_magnet:
            return True
        
        # Keine Subscription-Anforderungen = für alle verfügbar
        required_levels = self.required_subscription_levels or []
        if not required_levels:
            return True
        
        # FIX: 'free' als Subscription-Level ist ein Datenbankfehler
        # 'free' sollte NICHT als required_level verwendet werden - stattdessen is_lead_magnet=True
        # Module mit nur ['free'] sollten als Premium behandelt werden (Datenmigration erforderlich)
        required_levels_lower = [level.lower() for level in required_levels if level]
        if 'free' in required_levels_lower:
            # Entferne 'free' aus den Levels - es ist semantisch falsch
            required_levels_lower = [l for l in required_levels_lower if l != 'free']
            if not required_levels_lower:
                # Wenn nur 'free' war, setze auf Premium (konservativ - erfordert Subscription)
                required_levels_lower = ['premium']
            required_levels = required_levels_lower
        
        # Hierarchie der Subscription-Levels (Index = Rang, höher = besser)
        level_hierarchy = ['free', 'basic', 'premium', 'elite', 'elite_pro', 'masterclass']
        
        # User-Level-Rang ermitteln
        user_level = user_subscription.lower() if user_subscription else 'free'
        user_rank = level_hierarchy.index(user_level) if user_level in level_hierarchy else 0
        
        # SPEZIALREGEL: Elite Pro hat Zugriff auf ALLE Module
        if user_level == 'elite_pro':
            return True
        
        # Prüfe ob Modul Elite Pro erfordert - dann haben andere Subscription-Stufen keinen Zugriff
        if 'elite_pro' in [level.lower() for level in required_levels]:
            return False
        
        # Minimales erforderliches Level ermitteln
        min_required_rank = 999
        for req_level in required_levels:
            req_level_lower = req_level.lower() if req_level else 'free'
            if req_level_lower in level_hierarchy:
                rank = level_hierarchy.index(req_level_lower)
                min_required_rank = min(min_required_rank, rank)
        
        # User hat Zugriff wenn sein Rang >= dem erforderlichen Rang ist
        if user_rank < min_required_rank:
            return False
        
        # Wenn keine User-ID übergeben wurde, nur Subscription-Level prüfen (Rückwärtskompatibilität)
        if user_id is None:
            return True
        
        # Prüfe ob Modul für diesen User freigeschaltet wurde
        unlock = UserModuleUnlock.query.filter_by(
            user_id=user_id,
            module_id=self.id
        ).first()
        
        return unlock is not None
    
    def is_unlocked_for_user(self, user_id):
        """
        Prüft ob dieses Modul für einen User freigeschaltet wurde.
        
        Args:
            user_id: User-ID
            
        Returns:
            True wenn freigeschaltet, False sonst
        """
        if self.is_lead_magnet:
            return True
        
        unlock = UserModuleUnlock.query.filter_by(
            user_id=user_id,
            module_id=self.id
        ).first()
        
        return unlock is not None

class ModuleProgress(db.Model):
    """User Progress Tracking"""
    __tablename__ = 'module_progress'
    
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.String(50), nullable=False)  # Session-ID oder User-ID
    module_id = db.Column(db.Integer, db.ForeignKey('learning_modules.id'), nullable=False)
    
    progress_percentage = db.Column(db.Integer, default=0)
    started_at = db.Column(db.DateTime, default=datetime.utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)
    last_accessed = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

# === MENÜ HELPER FUNCTIONS ===

def get_menu_structure():
    """Lädt die komplette Menüstruktur für die Navigation"""
    try:
        categories = ModuleCategory.query.filter_by(is_active=True).order_by(ModuleCategory.sort_order).all()
        return [cat.to_dict() for cat in categories]
    except:
        return []

def get_accessible_modules_count(user_subscription="free"):
    """Zählt verfügbare Module für User"""
    try:
        all_modules = LearningModule.query.filter_by(is_published=True).all()
        accessible = 0
        lead_magnets = 0
        
        for module in all_modules:
            if module.is_lead_magnet:
                lead_magnets += 1
                accessible += 1
            elif user_subscription in module.required_subscription_levels:
                accessible += 1
        
        return {
            'total': len(all_modules),
            'accessible': accessible,
            'lead_magnets': lead_magnets
        }
    except:
        return {'total': 0, 'accessible': 0, 'lead_magnets': 0}

@app.context_processor
def inject_menu():
    """Template-Kontext für alle Templates verfügbar machen"""
    from flask_wtf.csrf import generate_csrf

    menu_structure = get_menu_structure()

    # User Subscription ermitteln
    user_subscription = "free"
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')

    # Modul-Statistiken
    stats = get_accessible_modules_count(user_subscription)

    return {
        'menu_structure': menu_structure,
        'total_modules': stats['total'],
        'accessible_modules': stats['accessible'],
        'lead_magnets': stats['lead_magnets'],
        'csrf_token': generate_csrf  # CSRF-Token für alle Templates verfügbar machen
    }

# === ROUTES ===

# Health Check Endpoint für Railway
@app.route('/health')
def health_check():
    """Health check endpoint für Deployment-Monitoring"""
    try:
        # Prüfe Datenbank-Verbindung
        from sqlalchemy import text
        db.session.execute(text('SELECT 1'))
        return jsonify({
            'status': 'healthy',
            'timestamp': datetime.utcnow().isoformat(),
            'service': 'Didis Premium Trading Academy',
            'version': '1.0.0'
        }), 200
    except Exception as e:
        return jsonify({
            'status': 'unhealthy',
            'error': str(e),
            'timestamp': datetime.utcnow().isoformat()
        }), 500

@app.route('/init-database')
def init_database_route():
    """EINMALIG: Initialisiert Datenbank auf Railway"""
    try:
        # Tabellen erstellen
        db.create_all()
        
        # Admin-User erstellen (sichere Passwörter für Production)
        admin_users = [
            ('admin', 'Groovy.08', 'Admin', 'User'),
            ('didi', 'Groovy.08', 'Dietmar', 'Breihof')
        ]
        
        created = []
        for username, password, first_name, last_name in admin_users:
            existing = User.query.filter_by(username=username).first()
            if not existing:
                user = User(
                    username=username,
                    email=f'{username}@didis-academy.com',
                    first_name=first_name,
                    last_name=last_name,
                    is_active=True,
                    email_verified=True
                )
                user.set_password(password)
                db.session.add(user)
                created.append(username)
        
        db.session.commit()
        
        # Module erstellen falls leer
        if LearningModule.query.count() == 0:
            init_demo_modules()
        
        return jsonify({
            'success': True,
            'created_users': created,
            'message': 'Datenbank initialisiert'
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({
            'error': str(e)
        }), 500

@app.route('/')
def home():
    """Startseite mit verfügbaren Modulen"""
    try:
        # Ensure database is initialized
        db.create_all()
        
        # Initialize demo modules if database is empty
        if not LearningModule.query.first():
            init_demo_modules()
        
        # Auto-sync: Check if local modules need to be synced to Railway
        sync_modules_from_local()
        
        # Lead-Magnete für nicht-eingeloggte User
        if not session.get('logged_in'):
            try:
                lead_magnets = LearningModule.query.filter_by(
                    is_published=True,
                    is_lead_magnet=True
                ).order_by(LearningModule.sort_order).limit(6).all()
            except Exception as e:
                print(f"Database error for lead magnets: {e}")
                lead_magnets = []
            
            return render_template('home.html', 
                                 featured_modules=lead_magnets,
                                 show_signup_cta=True)
    
        # Für eingeloggte User: Persönliche Empfehlungen
        user_subscription = session.get('user', {}).get('membership', 'free')
        
        try:
            # Kürzlich hinzugefügte Module
            recent_modules = LearningModule.query.filter_by(is_published=True).order_by(
                LearningModule.created_at.desc()
            ).limit(3).all()
            
            # Empfohlene Module basierend auf Subscription
            recommended = LearningModule.query.filter(
                LearningModule.is_published == True
            ).order_by(LearningModule.view_count.desc()).limit(3).all()
            
            # Nur Module mit Zugriff
            accessible_recommended = [mod for mod in recommended if mod.user_has_access(user_subscription)]
            
        except Exception as e:
            print(f"Database error for logged in user: {e}")
            recent_modules = []
            accessible_recommended = []
        
        return render_template('home.html',
                             recent_modules=recent_modules,
                             recommended_modules=accessible_recommended,
                             user_subscription=user_subscription)
    
    except Exception as e:
        print(f"Critical error in home route: {e}")
        # Fallback: Simple welcome page
        return f"""
        <h1>🏆 Didis Premium Trading Academy</h1>
        <p>Willkommen! Die App wird gerade initialisiert...</p>
        <p><a href="/login">Zum Login</a></p>
        <p>Error: {e}</p>
        """

@app.route('/register', methods=['GET', 'POST'])
@limiter.limit("3 per minute", methods=["POST"])  # Max 3 Registrierungen pro Minute
@limiter.limit("10 per hour", methods=["POST"])   # Max 10 Registrierungen pro Stunde
def register():
    """Benutzer-Registrierung mit Email-Verifizierung"""
    if request.method == 'POST':
        try:
            # Formulardaten extrahieren
            email = request.form['email'].lower().strip()
            username = request.form['username'].strip()
            password = request.form['password']
            password_confirm = request.form.get('password_confirm', '')
            first_name = request.form.get('first_name', '').strip()
            last_name = request.form.get('last_name', '').strip()

            # Passwort-Bestätigung prüfen
            if password != password_confirm:
                flash('Die Passwörter stimmen nicht überein.', 'error')
                return render_template('auth/register.html')

            # Passwort-Stärke validieren
            is_valid, error_msg = validate_password_strength(password)
            if not is_valid:
                flash(error_msg, 'error')
                return render_template('auth/register.html')

            # Prüfen ob E-Mail bereits existiert
            existing_user = User.query.filter_by(email=email).first()
            if existing_user:
                flash('Diese E-Mail-Adresse ist bereits registriert.', 'error')
                return render_template('auth/register.html')
            
            # Prüfen ob Username bereits existiert
            existing_username = User.query.filter_by(username=username).first()
            if existing_username:
                flash('Dieser Benutzername ist bereits vergeben.', 'error')
                return render_template('auth/register.html')
            
            # Neuen User erstellen
            user = User(
                email=email,
                username=username,
                first_name=first_name,
                last_name=last_name,
                email_verified=True,  # Direkt aktiviert (Gmail SMTP funktioniert nicht auf Railway)
                subscription_type=SubscriptionType.FREE  # Standard: FREE
            )
            user.set_password(password)
            
            # Start-Datum für FREE-Subscription setzen (für tägliche Modul-Freischaltung)
            user.set_subscription_start_date('free', datetime.utcnow())
            
            # User in Database speichern
            db.session.add(user)
            db.session.commit()
            
            # ⚠️ Gmail SMTP funktioniert nicht auf Railway (Timeout/Blockiert)
            # User wird direkt aktiviert ohne E-Mail-Verifizierung
            # TODO: SendGrid, Mailgun oder AWS SES für E-Mail-Versand verwenden
            user.email_verified = True
            db.session.commit()
            
            print(f"✅ User {username} registriert (E-Mail-Verifizierung übersprungen - Gmail SMTP nicht verfügbar)")
            
            flash('Registrierung erfolgreich! Du kannst dich jetzt anmelden.', 'success')
            return redirect(url_for('login'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Fehler bei der Registrierung: {str(e)}', 'error')
            import traceback
            traceback.print_exc()
    
    return render_template('auth/register.html')

@app.route('/verify-email/<token>')
def verify_email(token):
    """Verifiziert Email-Adresse mit Token"""
    try:
        # Token aus DB laden
        verification_token = EmailVerificationToken.query.filter_by(
            token=token,
            token_type='verify_email'
        ).first()
        
        if not verification_token:
            flash('Ungültiger Verifizierungs-Link.', 'error')
            return redirect(url_for('login'))
        
        # Token-Gültigkeit prüfen
        if not verification_token.is_valid():
            flash('Dieser Verifizierungs-Link ist abgelaufen. Bitte registriere dich erneut.', 'error')
            return redirect(url_for('register'))
        
        # User aktivieren
        user = verification_token.user
        user.email_verified = True
        user.is_active = True
        
        # Token als verwendet markieren
        verification_token.used_at = datetime.utcnow()
        
        db.session.commit()
        
        # Welcome-Email senden
        send_email(
            to=user.email,
            subject='Willkommen bei Didis Trading Academy',
            template='welcome',
            username=user.username,
            first_name=user.first_name or user.username
        )
        
        flash('Email erfolgreich bestätigt! Du kannst dich jetzt anmelden.', 'success')
        return redirect(url_for('login'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler bei der Verifizierung: {str(e)}', 'error')
        import traceback
        traceback.print_exc()
        return redirect(url_for('login'))

@app.route('/login', methods=['GET', 'POST'])
@limiter.limit("5 per minute", methods=["POST"])  # Max 5 Login-Versuche pro Minute
@limiter.limit("20 per hour", methods=["POST"])   # Max 20 Login-Versuche pro Stunde
def login():
    """Benutzer-Login - erweitert für echte User"""
    if request.method == 'POST':
        email_or_username = request.form['email_or_username']
        password = request.form['password']
        
        # Zuerst echte User prüfen
        user = None
        if '@' in email_or_username:
            # E-Mail-Login
            user = User.query.filter_by(email=email_or_username.lower()).first()
        else:
            # Username-Login
            user = User.query.filter_by(username=email_or_username).first()
        
        if user and user.check_password(password):
            # HOTFIX: Email-Verifizierung temporär deaktiviert
            # TODO: Aktivieren sobald Email-Config in Railway steht
            # if not user.email_verified:
            #     flash('Bitte bestätige zuerst deine Email-Adresse. Prüfe dein Postfach.', 'warning')
            #     return render_template('auth/login.html')
            
            # Account-Status prüfen
            if not user.is_active:
                flash('Dein Account wurde deaktiviert. Kontaktiere den Support.', 'error')
                return render_template('auth/login.html')
            
            # Echter User Login
            session['logged_in'] = True
            session['user_id'] = str(user.id)
            session['user'] = {
                'id': user.id,
                'username': user.username,
                'email': user.email,
                'membership': user.subscription_type.value
            }
            
            # Last Login aktualisieren
            user.last_login = datetime.utcnow()
            db.session.commit()
            
            flash(f'Willkommen zurück, {user.first_name or user.username}!', 'success')
            
            next_page = request.args.get('next')
            return redirect(next_page) if next_page else redirect(url_for('home'))
        
        # Fallback: Admin-User nur für Notfälle (registrierte User nutzen DB-Login)
        # SECURITY: Passwort für Production geändert - nicht mehr "admin"/"didi"
        admin_users = {
            'admin': {'password': 'Groovy.08', 'membership': 'elite', 'first_name': 'Admin'},
            'didi': {'password': 'Groovy.08', 'membership': 'elite', 'first_name': 'Dietmar'}
        }
        
        if email_or_username in admin_users and admin_users[email_or_username]['password'] == password:
            user_data = admin_users[email_or_username]
            
            # Session setzen
            session['logged_in'] = True
            session['user_id'] = email_or_username
            session['user'] = {
                'id': email_or_username,
                'username': email_or_username,
                'email': f'{email_or_username}@didis-academy.com',
                'membership': user_data['membership']
            }
            
            flash(f'Willkommen zurück, {user_data["first_name"]}!', 'success')
            
            # Redirect zu gewünschter Seite oder Home
            next_page = request.args.get('next')
            return redirect(next_page) if next_page else redirect(url_for('home'))
        else:
            flash('Ungültige Anmeldedaten.', 'error')
    
    return render_template('auth/login.html')

@app.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit("3 per hour")  # Max 3 Reset-Anfragen pro Stunde
def forgot_password():
    """Passwort-Reset anfordern"""
    if request.method == 'POST':
        try:
            email = request.form['email'].lower().strip()
            
            # User suchen
            user = User.query.filter_by(email=email).first()
            
            # Aus Sicherheitsgründen IMMER Erfolgs-Meldung zeigen
            # (verhindert User-Enumeration)
            flash('Falls ein Account mit dieser Email existiert, wurde ein Reset-Link gesendet.', 'success')
            
            if user and user.email_verified:
                # Token generieren (6 Stunden gültig)
                token = generate_verification_token(user.id, 'reset_password', expiry_hours=6)
                
                # Reset-Email senden
                base_url = os.environ.get('BASE_URL', request.url_root.rstrip('/'))
                reset_link = f"{base_url}/reset-password/{token}"
                
                send_email(
                    to=user.email,
                    subject='Passwort zurücksetzen',
                    template='password_reset',
                    username=user.username,
                    reset_link=reset_link
                )
            
            return redirect(url_for('login'))
            
        except Exception as e:
            flash('Ein Fehler ist aufgetreten. Bitte versuche es später erneut.', 'error')
            import traceback
            traceback.print_exc()
    
    return render_template('auth/forgot_password.html')

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    """Neues Passwort setzen mit Token"""
    # Token validieren
    verification_token = EmailVerificationToken.query.filter_by(
        token=token,
        token_type='reset_password'
    ).first()
    
    if not verification_token or not verification_token.is_valid():
        flash('Dieser Reset-Link ist ungültig oder abgelaufen.', 'error')
        return redirect(url_for('forgot_password'))
    
    if request.method == 'POST':
        try:
            password = request.form['password']
            password_confirm = request.form['password_confirm']
            
            # Passwort-Bestätigung prüfen
            if password != password_confirm:
                flash('Die Passwörter stimmen nicht überein.', 'error')
                return render_template('auth/reset_password.html', token=token)
            
            # Passwort-Stärke validieren
            is_valid, error_msg = validate_password_strength(password)
            if not is_valid:
                flash(error_msg, 'error')
                return render_template('auth/reset_password.html', token=token)
            
            # Passwort ändern
            user = verification_token.user
            user.set_password(password)
            
            # Token als verwendet markieren
            verification_token.used_at = datetime.utcnow()
            
            db.session.commit()
            
            flash('Passwort erfolgreich geändert! Du kannst dich jetzt anmelden.', 'success')
            return redirect(url_for('login'))
            
        except Exception as e:
            db.session.rollback()
            flash(f'Fehler beim Zurücksetzen: {str(e)}', 'error')
            import traceback
            traceback.print_exc()
    
    return render_template('auth/reset_password.html', token=token)

@app.route('/logout')
def logout():
    """Benutzer-Logout"""
    session.clear()
    flash('Du wurdest erfolgreich abgemeldet.', 'success')
    return redirect(url_for('home'))

# === SHOP INTEGRATION (VORBEREITET) ===

@app.route('/webhook/stripe', methods=['POST'])
@csrf.exempt  # Webhooks brauchen kein CSRF-Token
def stripe_webhook():
    """
    Webhook für Stripe Payment Success
    
    Diese Route ist vorbereitet für die spätere Shop-Integration.
    Sie wird automatisch aufgerufen wenn ein User ein Subscription-Upgrade kauft.
    """
    try:
        payload = request.get_data(as_text=True)
        sig_header = request.headers.get('Stripe-Signature')
        
        # TODO: Später mit echtem Stripe Secret validieren
        # import stripe
        # webhook_secret = os.environ.get('STRIPE_WEBHOOK_SECRET')
        # event = stripe.Webhook.construct_event(payload, sig_header, webhook_secret)
        
        # Für jetzt: Dummy-Implementierung
        data = request.json
        
        if data.get('type') == 'checkout.session.completed':
            # User-Email aus Payment-Data extrahieren
            customer_email = data['data']['object'].get('customer_email')
            product_id = data['data']['object'].get('metadata', {}).get('product_id')
            
            if customer_email and product_id:
                # User suchen und Subscription upgraden
                user = User.query.filter_by(email=customer_email.lower()).first()
                if user:
                    # Subscription basierend auf Product-ID setzen
                    subscription_map = {
                        'prod_premium': SubscriptionType.PREMIUM,
                        'prod_elite': SubscriptionType.ELITE,
                        'prod_elite_pro': SubscriptionType.ELITE_PRO
                    }
                    
                    new_subscription = subscription_map.get(product_id, SubscriptionType.FREE)
                    
                    user.subscription_type = new_subscription
                    user.subscription_updated_at = datetime.utcnow()
                    user.subscription_updated_by = 'stripe_webhook'
                    
                    # Start-Datum für neue Subscription setzen (für tägliche Modul-Freischaltung)
                    user.set_subscription_start_date(new_subscription.value, datetime.utcnow())
                    
                    db.session.commit()
                    
                    # Upgrade-Email senden
                    send_email(
                        to=user.email,
                        subject='Subscription erfolgreich aktiviert',
                        template='welcome',  # TODO: Eigenes Template für Subscription Upgrade
                        username=user.username,
                        first_name=user.first_name or user.username
                    )
                    
                    print(f"✅ Subscription upgraded: {user.username} → {new_subscription.value}")
        
        return jsonify({'status': 'success'}), 200
        
    except Exception as e:
        print(f"❌ Webhook-Fehler: {e}")
        import traceback
        traceback.print_exc()
        return jsonify({'error': str(e)}), 400

@app.route('/account/change-password', methods=['GET', 'POST'])
@login_required
@limiter.limit("3 per minute", methods=["POST"])  # Max 3 Passwort-Änderungen pro Minute
def change_password():
    """Passwort ändern für eingeloggte User"""
    if request.method == 'POST':
        try:
            old_password = request.form.get('old_password')
            new_password = request.form.get('new_password')
            confirm_password = request.form.get('confirm_password')

            # User aus Session laden
            user_id = session.get('user_id')
            if not user_id:
                flash('Session abgelaufen. Bitte melden Sie sich erneut an.', 'error')
                return redirect(url_for('login'))

            # Prüfe ob Demo-User (user_id ist nicht numerisch)
            try:
                user_id_int = int(user_id)
            except ValueError:
                # Demo-User (z.B. 'admin', 'didi')
                flash('Demo-Benutzer können ihr Passwort nicht ändern. Bitte registrieren Sie einen echten Account.', 'warning')
                return render_template('account/change_password.html')

            user = User.query.get(user_id_int)
            if not user:
                flash('Benutzer nicht gefunden.', 'error')
                return redirect(url_for('login'))

            # Altes Passwort prüfen
            if not user.check_password(old_password):
                flash('Altes Passwort ist falsch.', 'error')
                return render_template('account/change_password.html')

            # Neues Passwort validieren
            if new_password != confirm_password:
                flash('Passwörter stimmen nicht überein.', 'error')
                return render_template('account/change_password.html')

            # Passwort-Stärke validieren
            is_valid, error_msg = validate_password_strength(new_password)
            if not is_valid:
                flash(error_msg, 'error')
                return render_template('account/change_password.html')

            # Neues Passwort setzen
            user.set_password(new_password)
            db.session.commit()

            flash('Passwort erfolgreich geändert!', 'success')
            return redirect(url_for('home'))

        except Exception as e:
            db.session.rollback()
            flash(f'Fehler beim Ändern des Passworts: {str(e)}', 'error')
            return render_template('account/change_password.html')

    return render_template('account/change_password.html')

@app.route('/admin/init-demo-data')
@admin_required
def admin_init_demo_data():
    """Admin-Only: Initialize demo modules and data"""
    try:
        # Force database initialization
        db.create_all()
        
        # Force re-initialization by clearing existing demo modules
        print("[INFO] Clearing existing demo modules for fresh initialization...")
        
        # Initialize demo modules (always runs, even if modules exist)
        result = init_demo_modules()
        
        flash('✅ Demo-Module erfolgreich erstellt/aktualisiert!', 'success')
        return redirect(url_for('modules_overview'))
        
    except Exception as e:
        flash(f'❌ Fehler bei Demo-Daten-Initialisierung: {str(e)}', 'error')
        print(f"[ERROR] Admin init error: {str(e)}")
        return redirect(url_for('home'))

@app.route('/admin/force-reload-modules')
@admin_required
def admin_force_reload_modules():
    """Admin-Only: Force reload all demo modules"""
    try:
        # Clear all existing modules and categories
        print("[INFO] Clearing existing modules and categories...")
        LearningModule.query.delete()
        ModuleSubcategory.query.delete() 
        ModuleCategory.query.delete()
        db.session.commit()
        
        # Reinitialize everything
        print("[INFO] Reinitializing all demo modules...")
        init_demo_modules()
        
        flash('✅ Alle Module wurden neu geladen!', 'success')
        return redirect(url_for('modules_overview'))
        
    except Exception as e:
        flash(f'❌ Fehler beim Neu-Laden: {str(e)}', 'error')
        print(f"[ERROR] Force reload error: {str(e)}")
        return redirect(url_for('home'))

@app.route('/demo-login')
def demo_login():
    """Demo-Login für verschiedene Subscription-Typen"""
    subscription_type = request.args.get('type', 'free')
    
    demo_users = {
        'free': {'username': 'Demo Free', 'membership': 'free'},
        'basic': {'username': 'Demo Basic', 'membership': 'basic'},
        'premium': {'username': 'Demo Premium', 'membership': 'premium'},
        'elite': {'username': 'Demo Elite', 'membership': 'elite'}
    }
    
    if subscription_type in demo_users:
        session['logged_in'] = True
        session['user_id'] = f'demo-{subscription_type}'
        session['user'] = demo_users[subscription_type]
        session['is_demo'] = True
        
        flash(f'Demo-Login als {subscription_type.title()} User', 'success')
    
    return redirect(url_for('home'))

@app.route('/modules')
def modules():
    """Übersicht aller Module"""
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Progress-Daten für eingeloggten User laden
    user_progress = {}
    if session.get('logged_in'):
        user_id = str(session.get('user_id', ''))
        if user_id:
            try:
                progress_entries = ModuleProgress.query.filter_by(user_id=user_id).all()
                for p in progress_entries:
                    user_progress[p.module_id] = {
                        'completed': p.completed_at is not None,
                        'progress_percentage': p.progress_percentage
                    }
            except Exception as e:
                print(f"Fehler beim Laden der Progress-Daten: {e}")
    
    # Erweiterte Menüstruktur mit direkten Modulen
    try:
        categories = ModuleCategory.query.filter_by(is_active=True).order_by(ModuleCategory.sort_order).all()
        menu_structure = []
        
        for category in categories:
            cat_data = category.to_dict()
            
            # Direkte Module (ohne Unterkategorie) hinzufügen
            direct_modules = LearningModule.query.filter_by(
                category_id=category.id, 
                subcategory_id=None,
                is_published=True
            ).order_by(LearningModule.sort_order).all()
            
            cat_data['direct_modules'] = []
            for module in direct_modules:
                module_data = module.to_dict()
                # Admin und Didi haben immer Zugriff
                module_data['user_has_access'] = is_admin or module.user_has_access(user_subscription)
                # Progress-Status hinzufügen
                module_data['is_completed'] = user_progress.get(module.id, {}).get('completed', False)
                # FIX: Korrigiere 'free' in required_subscription_levels für Frontend-Anzeige
                if module_data.get('required_subscription_levels'):
                    fixed_levels = [l for l in module_data['required_subscription_levels'] if l.lower() != 'free']
                    if not fixed_levels and not module_data.get('is_lead_magnet'):
                        fixed_levels = ['premium']  # Fallback für ungültige ['free'] Einträge
                    module_data['required_subscription_levels'] = fixed_levels
                cat_data['direct_modules'].append(module_data)
            
            # Auch für Module in Unterkategorien den Zugriff prüfen
            for subcat in cat_data['subcategories']:
                for module_data in subcat['modules']:
                    module_obj = LearningModule.query.get(module_data['id'])
                    if module_obj:
                        # Admin und Didi haben immer Zugriff
                        module_data['user_has_access'] = is_admin or module_obj.user_has_access(user_subscription)
                        # Progress-Status hinzufügen
                        module_data['is_completed'] = user_progress.get(module_data['id'], {}).get('completed', False)
                        # FIX: Korrigiere 'free' in required_subscription_levels für Frontend-Anzeige
                        if module_data.get('required_subscription_levels'):
                            fixed_levels = [l for l in module_data['required_subscription_levels'] if l.lower() != 'free']
                            if not fixed_levels and not module_data.get('is_lead_magnet'):
                                fixed_levels = ['premium']  # Fallback für ungültige ['free'] Einträge
                            module_data['required_subscription_levels'] = fixed_levels
            
            menu_structure.append(cat_data)
            
    except Exception as e:
        print(f"Fehler beim Laden der Menüstruktur: {e}")
        menu_structure = get_menu_structure()
    
    # Statistiken berechnen
    stats = get_accessible_modules_count(user_subscription)
    
    return render_template('modules_overview.html', 
                         menu_structure=menu_structure,
                         user_subscription=user_subscription,
                         accessible_modules=stats['accessible'],
                         total_modules=stats['total'],
                         lead_magnets=stats['lead_magnets'])

@app.route('/module/<slug>')
def module_view(slug):
    """Erweiterte Modul-Ansicht"""
    # Zugriff prüfen (muss VOR Modul-Abfrage passieren, damit Admins auch nicht-veröffentlichte Module sehen)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module (auch nicht-veröffentlichte)
    is_admin = username in ['admin', 'didi']
    
    # Debug: Log für Admins
    if is_admin:
        print(f"[DEBUG] Admin-Zugriff auf Modul: slug={slug}, username={username}")
    
    # Modul laden: Admins sehen auch nicht-veröffentlichte Module
    try:
        if is_admin:
            # Admin: Lade Modul unabhängig vom Veröffentlichungsstatus
            module = LearningModule.query.filter_by(slug=slug).first()
            if not module:
                # Fallback: Versuche auch ohne Slug-Filter (falls Slug leer ist)
                print(f"[DEBUG] Modul mit slug='{slug}' nicht gefunden, suche alle Module...")
                all_modules = LearningModule.query.all()
                print(f"[DEBUG] Gefundene Module: {[(m.id, m.slug, m.title) for m in all_modules[:5]]}")
        else:
            # Normaler User: Nur veröffentlichte Module
            module = LearningModule.query.filter_by(slug=slug, is_published=True).first()
    except Exception as e:
        print(f"[ERROR] Fehler beim Laden des Moduls: {e}")
        module = None
        
    if not module:
        error_msg = f'Modul nicht gefunden (slug: {slug}).'
        if is_admin:
            error_msg += ' Als Admin solltest du alle Module sehen können. Prüfe ob das Modul einen Slug hat.'
        flash(error_msg, 'error')
        print(f"[ERROR] Modul nicht gefunden: slug={slug}, is_admin={is_admin}")
        return redirect(url_for('home'))
    
    if not is_admin and not module.user_has_access(user_subscription):
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug=slug))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    try:
        module.view_count += 1
        db.session.commit()
    except:
        pass
    

    # Content-Type bestimmen
    if module.content_type == "streamlit" and module.external_url:
        # Streamlit-Module: Weiterleitung zur Streamlit-App
        return redirect(module.external_url)
    elif module.template_file:
        # Path-Traversal-Schutz: template_file kommt aus DB (Admin-controlled)
        # und wird hier vor render_template()/send_from_directory() validiert.
        safe_tmpl = safe_template_filename(module.template_file)
        if not safe_tmpl:
            flash(f'⚠️ Template-Datei "{module.template_file}" ungueltig. Zeige Standard-Vorschau.', 'warning')
            prev_module, next_module = get_module_navigation(module)
            return render_template('module_default.html',
                                 module=module,
                                 prev_module=prev_module,
                                 next_module=next_module,
                                 is_admin=is_admin)

        # Prüfe ob es eine standalone HTML-Seite ist (z.B. better-volume-lernseite.html)
        # Diese Seiten haben DOCTYPE und sind komplett eigenständig
        if safe_tmpl in ['better-volume-lernseite.html', 'trading_archetypen.html']:
            # Standalone HTML direkt ausliefern ohne Template-Engine
            try:
                return send_from_directory('templates', safe_tmpl)
            except Exception as e:
                # Fallback: Versuche als reguläres Template
                print(f"Fehler beim Laden von standalone HTML: {e}")
                pass

        # Bestehende HTML-Templates nutzen (wie magic_line.html)
        # Navigation-Daten ermitteln
        prev_module, next_module = get_module_navigation(module)
        return render_template(safe_tmpl,
                             module=module,
                             prev_module=prev_module,
                             next_module=next_module,
                             is_admin=is_admin)
    else:
        # Standard-Template für neue Module
        # Navigation-Daten ermitteln
        prev_module, next_module = get_module_navigation(module)
        return render_template('module_default.html', 
                             module=module, 
                             prev_module=prev_module, 
                             next_module=next_module,
                             is_admin=is_admin)

@app.route('/admin/module-preview/<int:module_id>')
@admin_required
def admin_module_preview(module_id):
    """Admin-Vorschau für Module direkt über ID (auch ohne Slug und auch unveröffentlichte Module)"""
    import os
    
    try:
        # Lade Modul unabhängig vom Veröffentlichungsstatus (Admin-Vorschau!)
        module = LearningModule.query.get_or_404(module_id)
    except:
        flash('Modul nicht gefunden.', 'error')
        return redirect(url_for('admin_modules'))
    
    # Admin-Navigation (auch unveröffentlichte Module einbeziehen)
    prev_module, next_module = get_admin_module_navigation(module)
    
    # Content-Type bestimmen
    if module.content_type == "streamlit" and module.external_url:
        return redirect(module.external_url)
    elif module.template_file:
        # Path-Traversal-Schutz vor jedem File-System-Zugriff (PR 1.3).
        safe_tmpl = safe_template_filename(module.template_file)
        if not safe_tmpl:
            flash(f'⚠️ Template-Datei "{module.template_file}" ungueltig. Zeige Standard-Vorschau.', 'warning')
            return render_template('module_default.html',
                                 module=module,
                                 prev_module=prev_module,
                                 next_module=next_module,
                                 is_admin=True)

        # Prüfe ob Template-Datei existiert
        template_path = os.path.join(app.root_path, 'templates', safe_tmpl)
        if not os.path.exists(template_path):
            # Template existiert nicht - zeige Fallback mit Hinweis
            flash(f'⚠️ Template-Datei "{safe_tmpl}" nicht gefunden. Zeige Standard-Vorschau.', 'warning')
            return render_template('module_default.html',
                                 module=module,
                                 prev_module=prev_module,
                                 next_module=next_module,
                                 is_admin=True)

        # Prüfe ob es eine standalone HTML-Seite ist
        if safe_tmpl in ['better-volume-lernseite.html', 'trading_archetypen.html']:
            try:
                return send_from_directory('templates', safe_tmpl)
            except Exception as e:
                print(f"Fehler beim Laden von standalone HTML: {e}")
                pass

        try:
            return render_template(safe_tmpl,
                                 module=module,
                                 prev_module=prev_module,
                                 next_module=next_module,
                                 is_admin=True)
        except Exception as e:
            # Template-Fehler - zeige Fallback mit Fehlermeldung
            flash(f'⚠️ Fehler beim Laden des Templates "{safe_tmpl}": {str(e)}', 'error')
            return render_template('module_default.html',
                                 module=module,
                                 prev_module=prev_module,
                                 next_module=next_module,
                                 is_admin=True)
    else:
        return render_template('module_default.html', 
                             module=module, 
                             prev_module=prev_module, 
                             next_module=next_module,
                             is_admin=True)

@app.route('/module/better-volume-indicator')
def better_volume_indicator():
    """Better Volume Indicator - Standalone HTML Page (Lead Magnet)"""
    # Kein Login erforderlich - Lead Magnet
    import os
    try:
        # Lese die HTML-Datei direkt
        template_path = os.path.join(app.root_path, 'templates', 'better-volume-lernseite.html')
        with open(template_path, 'r', encoding='utf-8') as f:
            html_content = f.read()
        
        from flask import Response
        return Response(html_content, mimetype='text/html')
    except Exception as e:
        print(f"Error loading Better Volume page: {e}")
        flash('Modul konnte nicht geladen werden.', 'error')
        return redirect(url_for('home'))

@app.route('/upgrade-required/<module_slug>')
def upgrade_required(module_slug):
    """Upgrade-Seite für gesperrte Module"""
    try:
        module = LearningModule.query.filter_by(slug=module_slug).first()
    except:
        module = None
    return render_template('upgrade_required.html', module=module)

@app.route('/avwap-pinch')
def avwap_pinch():
    """AVWAP Pinch - Interactive Learning Module"""
    # Zugriff prüfen
    if not session.get('logged_in'):
        flash('Bitte melde dich an, um auf dieses Modul zuzugreifen.', 'warning')
        return redirect(url_for('login'))
    
    # Session State für Fortschritt initialisieren
    if 'pinch_step' not in session:
        session['pinch_step'] = 0
    if 'pinch_quiz_scores' not in session:
        session['pinch_quiz_scores'] = {}
    
    return render_template('avwap_pinch.html')

@app.route('/avwap-pinch/update-progress', methods=['POST'])
def avwap_pinch_update_progress():
    """Update progress for AVWAP Pinch module"""
    if not session.get('logged_in'):
        return jsonify({'error': 'Not logged in'}), 401
    
    data = request.get_json()
    step = data.get('step', 0)
    quiz_scores = data.get('quiz_scores', {})
    
    # Session State aktualisieren
    session['pinch_step'] = step
    session['pinch_quiz_scores'] = quiz_scores
    session.permanent = True
    
    return jsonify({'success': True, 'step': step})

@app.route('/volume-analyse-grundlagen')
def volume_analyse_grundlagen():
    """Interaktive Lernseite für Volumen-Analyse Grundlagen"""
    track_visitor()  # Analytics
    
    # Zugriff prüfen (optional - kann auch öffentlich sein)
    # if not session.get('logged_in'):
    #     flash('Bitte melde dich an, um auf dieses Modul zuzugreifen.', 'warning')
    #     return redirect(url_for('login'))
    
    return render_template('volume-analyse-grundlagen.html')

@app.route('/eine-rally-fuer-jede-jahreszeit')
def eine_rally_fuer_jede_jahreszeit():
    """Eine Rally für jede Jahreszeit - Saisonale Börsenperformance"""
    track_visitor()  # Analytics
    
    # Öffentlich zugänglich (Lead-Magnet)
    return render_template('eine-rally-fuer-jede-jahreszeit.html')

@app.route('/symmetrie-trading')
def symmetrie_trading():
    """Interaktive Lernseite für Symmetrie im Trading"""
    track_visitor()  # Analytics
    
    # Zugriff prüfen (optional - kann auch öffentlich sein)
    # if not session.get('logged_in'):
    #     flash('Bitte melde dich an, um auf dieses Modul zuzugreifen.', 'warning')
    #     return redirect(url_for('login'))
    
    return render_template('symmetrie-trading.html')

@app.route('/trading-mit-risiko')
def trading_mit_risiko():
    """Der Schlüssel zum Reichtum: Warum du mehr Risiko eingehen musst"""
    track_visitor()  # Analytics
    
    # Öffentlich zugänglich (Lead-Magnet)
    # Premium-Seite die erklärt, warum kalkuliertes Risiko für höhere Renditen notwendig ist
    
    return render_template('trading-mit-risiko.html')

@app.route('/position-vergroessern')
def position_vergroessern():
    """Position vergrößern - Didis-Charts Expected-Value-Methode"""
    track_visitor()  # Analytics
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='position-vergroessern'))
    
    return render_template('position-vergroessern.html')

# Legacy Routes (kompatibel mit bestehender App)

@app.route('/marktampel-allokation')
def marktampel_allokation():
    """Marktampel & Allokation Modul"""
    # Prüfen ob als eigenständige Route oder über Modul-System aufgerufen
    module_slug = 'marktampel-allokation'
    
    try:
        module = LearningModule.query.filter_by(slug=module_slug, is_published=True).first()
    except:
        module = None
    
    # Zugriff prüfen (falls über Modul-System)
    if module:
        user_subscription = "free"
        username = None
        if session.get('logged_in'):
            user_subscription = session.get('user', {}).get('membership', 'free')
            username = session.get('user', {}).get('username')
        
        # Admin und Didi haben immer Zugriff auf alle Module
        is_admin = username in ['admin', 'didi']
        
        if not is_admin and not module.user_has_access(user_subscription):
            flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
            return redirect(url_for('upgrade_required', module_slug=module_slug))
        
        # Progress tracking (optional)
        if session.get('logged_in'):
            user_id = session.get('user_id', 'anonymous')
            try:
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
            except:
                pass
        
        # View count erhöhen
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('marktampel_allokation_standalone.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/expected-value')
def expected_value():
    """Expected Value (EV) - Trading Konzepte Modul"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='expected-value').first()
    except:
        pass
    
    # Zugriff prüfen (Expected Value ist Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='expected-value'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('expected_value.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/breakout-trading')
def breakout_trading():
    """Breakout Trading Meistern - Didis Masterclass"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='breakout-trading').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='breakout-trading'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('breakout-trading.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/stop-loss-strategien')
def stop_loss_strategien():
    """Stop-Loss wie die Profis - Lance Breitstein Masterclass"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='stop-loss-strategien').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='stop-loss-strategien'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('stop-loss-strategien.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/traders-journey')
def traders_journey():
    """Deine Trader-Reise - Die 4 Stufen zum profitablen Trading"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='traders-journey').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='traders-journey'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('traders-journey.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/einfluss-geld-beziehung')
def einfluss_geld_beziehung():
    """Einfluss der persönlichen Beziehung zum Geld - Trading Psychologie"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='einfluss-geld-beziehung').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='einfluss-geld-beziehung'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('einfluss-geld-beziehung.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/wichtigste-variable-trading')
def wichtigste_variable_trading():
    """Die wichtigste Variable im Trading - Breaking News (Lance Breitstein)"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='wichtigste-variable-trading').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='wichtigste-variable-trading'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('wichtigste-variable-trading.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/breaking-news-trading')
def breaking_news_trading():
    """Breaking News Trading - Die Kunst der News-Analyse (Lance Breitstein)"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='breaking-news-trading').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='breaking-news-trading'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('breaking-news-trading.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

# Route /how-to-find-dep entfernt - verwende /dep-trading stattdessen
# Das Modul wurde durch dep-trading.html ersetzt

@app.route('/trading-strategie-typen')
def trading_strategie_typen():
    """Trading Strategie Typen - Price Expansion vs Price Reversion (Lance Breitstein)"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='trading-strategie-typen').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='trading-strategie-typen'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('trading-strategie-typen.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/trading-psychologie-hormone')
def trading_psychologie_hormone():
    """Trading Psychologie: Hormone & Performance - Wie Hormone deine Trading-Entscheidungen beeinflussen"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='trading-psychologie-hormone').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='trading-psychologie-hormone'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('trading-psychologie-hormone.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/makrobasierte-marktampel')
def makrobasierte_marktampel():
    """Makrobasierte Marktampel - Portfolio-Allokation basierend auf Marktregimen"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='makrobasierte-marktampel').first()
    except:
        pass
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='makrobasierte-marktampel'))
    
    # Progress tracking (optional)
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('marktampel_allokation_v2.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/sugar-babies')
def sugar_babies():
    """Sugar Babies - Die 50%+ Move Strategie"""
    track_visitor()
    
    # Zugriff prüfen (Sugar Babies ist Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='sugar-babies'))
    
    return render_template('sugar-babies.html')

@app.route('/ev-calculator')
def ev_calculator():
    """Expected Value Rechner - Trading Tool"""
    # Zugriff prüfen (EV-Rechner ist für alle verfügbar)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Progress tracking für eingeloggte User
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        # Optional: Track tool usage
        pass

@app.route('/vcp-pattern')
def vcp_pattern():
    """VCP-Pattern - Mark Minervinis Signatur-Strategie (Premium Elite Content)"""
    track_visitor()
    
    module_slug = 'vcp-pattern'
    
    # Modul aus Datenbank laden
    try:
        module = LearningModule.query.filter_by(slug=module_slug, is_published=True).first()
    except:
        module = None
    
    # Zugriff prüfen (Elite Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Elite-Zugriff (nur Elite & Elite Pro haben Zugriff)
    if not is_admin and user_subscription not in ['elite', 'elite_pro']:
        flash('Für dieses Modul benötigst du ein Elite-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug=module_slug))
    
    # Progress tracking
    if session.get('logged_in') and module:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('vcp-pattern.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)
    
    return render_template('ev_calculator.html')

@app.route('/bouncy-ball-setup')
def bouncy_ball_setup():
    """Bouncy Ball Setup - Didis-Charts Intraday Strategie (Premium)"""
    track_visitor()
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='bouncy-ball-setup'))
    
    # Versuche Modul aus Datenbank zu laden
    try:
        module = LearningModule.query.filter_by(slug='bouncy-ball-setup', is_published=True).first()
    except:
        module = None
    
    # Progress tracking für eingeloggte User
    if session.get('logged_in') and module:
        try:
            user_id = session.get('user_id')
            progress = ModuleProgress.query.filter_by(user_id=user_id, module_id=module.id).first()
            if not progress:
                progress = ModuleProgress(user_id=user_id, module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if module:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('bouncy-ball-setup.html',
                         module=module,
                         prev_module=prev_module,
                         next_module=next_module)

@app.route('/Screenshots/<filename>')
def serve_screenshots(filename):
    """Serve screenshot files from templates/Screenshots directory.

    Path-Traversal-Schutz: nur Filenames aus Whitelist (Extensions + ohne
    Pfad-Trennzeichen). Siehe safe_screenshot_filename().
    """
    safe = safe_screenshot_filename(filename)
    if not safe:
        abort(404)
    return send_from_directory('templates/Screenshots', safe)

@app.route('/boersencrash-maerz-2025')
def boersencrash_maerz_2025():
    """Börsencrash März 2025 - Crash-Beispiel Modul aus Grundlagen"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='boersencrash-maerz-2025').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Börsencrash März 2025',
            description='Die Vorboten eines historischen Crashs - Eine Fallstudie der dramatischen Ereignisse',
            slug='boersencrash-maerz-2025',
            icon='📉',
            estimated_duration=25,
            difficulty='Grundlagen',
            subscription_requirement='free',  # Für alle verfügbar als Grundlagen-Beispiel
            view_count=1,
            id=999  # Temporäre ID
        )
    
    # Zugriff prüfen (Crash-Beispiel ist für alle verfügbar als Grundlagen-Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Progress tracking (optional)
    if session.get('logged_in') and hasattr(module, 'id') and module.id != 999:
        user_id = session.get('user_id', 'anonymous')
        try:
            progress = ModuleProgress.query.filter_by(
                user_id=str(user_id), 
                module_id=module.id
            ).first()
            
            if not progress:
                progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                db.session.add(progress)
                db.session.commit()
            else:
                progress.last_accessed = datetime.utcnow()
                db.session.commit()
        except:
            pass
    
    # View count erhöhen (nur für echte DB-Module)
    if hasattr(module, 'id') and module.id != 999:
        try:
            real_module = LearningModule.query.get(module.id)
            if real_module:
                real_module.view_count += 1
                db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') and module.id != 999 else (None, None)
    
    return render_template('boersencrash_maerz_2025.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/playbook')
def playbook():
    """Trading Mindset Masterclass - Playbook Modul"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='playbook').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Trading Mindset Masterclass',
            description='Warum mehr Informationen nicht die Antwort sind',
            slug='playbook',
            icon='🧠',
            estimated_duration=45,
            difficulty_level='intermediate',
            view_count=0
        )
    
    # Zugriff prüfen (Playbook ist Premium Content)
    user_subscription = "free"
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
    
    # Für Demo-Zwecke erstmal für alle verfügbar
    # if user_subscription == "free":
    #     flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
    #     return redirect(url_for('upgrade_required', module_slug='playbook'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id'):
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id'):
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('Playbook.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/trading-tools')
def trading_tools():
    """Trading-Tools Übersichtsseite"""
    user_subscription = "free"
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
    
    # Tool-Definitionen mit Status und Zugriffsberechtigung
    tools = [
        {
            'title': 'Trading-Playbook Grundlagen',
            'description': 'Die ultimative Masterclass über Metalearning und den Trading-Prozess. Verstehe wie professionelle Trader wirklich denken und arbeiten.',
            'icon': '👑',
            'url': '/trading-playbook-masterclass',
            'status': 'available',
            'required_subscription': ['elite'],
            'estimated_time': '120 min',
            'difficulty': 'Expert',
            'category': 'Elite - System III'
        },
        {
            'title': 'Trading-Playbook System III',
            'description': 'Professionelle Trade-Vorbereitung nach dem "Mice au Place" System. Von der Marktanalyse bis zur perfekten Trade-Execution.',
            'icon': '📋',
            'url': '/trading-playbook-system-iii',
            'status': 'available',
            'required_subscription': ['premium', 'elite'],
            'estimated_time': '45-60 min',
            'difficulty': 'Fortgeschritten',
            'category': 'Trade-Vorbereitung'
        },
        {
            'title': 'Das Informations-Paradox',
            'description': 'Warum mehr Informationen nicht die Antwort sind. Entwickle das richtige Trading-Mindset.',
            'icon': '🧠',
            'url': '/playbook',
            'status': 'available',
            'required_subscription': ['premium', 'elite'],
            'estimated_time': '45 min',
            'difficulty': 'Fortgeschritten',
            'category': 'Mindset & Psychologie'
        },
        {
            'title': 'Kelly-Simulator',
            'description': 'Berechne die optimale Positionsgröße mit dem Kelly-Kriterium. Interaktiver Rechner und Simulator.',
            'icon': '🧮',
            'url': '/position-sizing-kelly',
            'status': 'available',
            'required_subscription': ['premium', 'elite'],
            'estimated_time': '30 min',
            'difficulty': 'Fortgeschritten',
            'category': 'Risikomanagement'
        },
        {
            'title': 'ABCD Trade-Grades Position Sizing Calculator',
            'description': 'Exponentielles Bet-Sizing für Elite-Trader. Interaktive Lernseite mit Poker-Analogie, 5 Tabs und progressiver Freischaltung. Lerne wie Du A-Trades von D-Trades unterscheidest und Deine Performance exponentiell steigerst.',
            'icon': '🎯',
            'url': '/position-sizing-abcd-calculator',
            'status': 'available',
            'required_subscription': ['premium', 'elite'],
            'estimated_time': '45 min',
            'difficulty': 'Fortgeschritten',
            'category': 'Risikomanagement'
        },
        {
            'title': 'Allokation Asset-Klassen',
            'description': 'Professionelle Portfolio-Analyse mit Marktampel-System und optimaler Asset-Allokation.',
            'icon': '📊',
            'url': '/marktampel-allokation',
            'status': 'available',
            'required_subscription': ['basic', 'premium', 'elite'],
            'estimated_time': '25 min',
            'difficulty': 'Mittel',
            'category': 'Portfolio-Management'
        },
        {
            'title': 'Expected Value Rechner',
            'description': 'Berechne den Erwartungswert deiner Trades. Interaktiver Rechner mit Praxisbeispielen für rationale Trading-Entscheidungen.',
            'icon': '📊',
            'url': '/ev-calculator',
            'status': 'available',
            'required_subscription': [],  # Kostenlos verfügbar
            'estimated_time': '15 min',
            'difficulty': 'Einfach',
            'category': 'Trading Konzepte'
        }
    ]
    
    # Zugriffsberechtigung für jedes Tool prüfen
    for tool in tools:
        # Wenn keine Subscription erforderlich (leere Liste), ist Tool für alle verfügbar
        if not tool['required_subscription']:
            tool['user_has_access'] = True
        else:
            tool['user_has_access'] = user_subscription in tool['required_subscription']
    
    return render_template('trading_tools.html', 
                         tools=tools, 
                         user_subscription=user_subscription)

@app.route('/position-sizing-kelly')
def position_sizing_kelly():
    """Kelly-Kriterium Position Sizing Rechner"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='kelly-kriterium').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Kelly-Kriterium: Optimales Position Sizing',
            description='Berechne die optimale Positionsgröße mit dem Kelly-Kriterium',
            slug='kelly-kriterium',
            icon='🧮',
            estimated_duration=30,
            difficulty_level='advanced',
            required_subscription_levels=['premium', 'elite']
        )
    
    # Zugriff prüfen (Kelly-Simulator ist Premium Content)
    user_subscription = session.get('user', {}).get('membership', 'free') if session.get('logged_in') else 'free'
    
    # Für Demo-Zwecke: Alle können zugreifen
    # if user_subscription not in ['premium', 'elite']:
    #     return redirect(url_for('upgrade_required', module_slug='kelly-kriterium'))
    
    # View Count erhöhen
    try:
        if hasattr(module, 'view_count'):
            module.view_count += 1
            db.session.commit()
    except:
        pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('Position_Sizing_Kelly.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/trading-playbook-system-iii')
def trading_playbook_system_iii():
    """Trading-Playbook System III - Professionelle Trade-Vorbereitung"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='trading-playbook-system-iii').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Trading-Playbook System III',
            description='Professionelle Trade-Vorbereitung nach dem "Mice au Place" System. Von der Marktanalyse bis zur perfekten Trade-Execution.',
            slug='trading-playbook-system-iii',
            icon='📋',
            estimated_duration=60,
            difficulty_level='advanced',
            required_subscription_levels=['premium', 'elite']
        )
    
    # Zugriff prüfen (Premium Content)
    user_subscription = session.get('user', {}).get('membership', 'free') if session.get('logged_in') else 'free'
    username = session.get('user', {}).get('username') if session.get('logged_in') else None
    
    # Admin und Didi haben immer Zugriff
    is_admin = username in ['admin', 'didi']
    
    # Temporär für Tests deaktiviert - alle Benutzer haben Zugriff
    # if not is_admin and user_subscription not in ['premium', 'elite']:
    #     flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
    #     return redirect(url_for('upgrade_required', module_slug='trading-playbook-system-iii'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id'):
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id'):
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') else (None, None)
    
    return render_template('trading_playbook_system_iii.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/trading-playbook-masterclass')
def trading_playbook_masterclass():
    """Trading-Playbook Grundlagen - Metalearning & The Process"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='trading-playbook-masterclass').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Trading-Playbook Grundlagen - Metalearning & The Process',
            description='Die ultimative Masterclass über Metalearning und den Trading-Prozess. Verstehe wie professionelle Trader wirklich denken und arbeiten.',
            slug='trading-playbook-masterclass',
            icon='👑',
            estimated_duration=120,
            difficulty_level='advanced',
            view_count=0
        )
    
    # Zugriff prüfen (Masterclass ist Elite Content)
    user_subscription = session.get('user', {}).get('membership', 'free') if session.get('logged_in') else 'free'
    username = session.get('user', {}).get('username') if session.get('logged_in') else None
    
    # Admin und Didi haben immer Zugriff
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['elite']:
        flash('Für diese Elite-Masterclass benötigst du ein Elite-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='trading-playbook-masterclass'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id'):
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id'):
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') else (None, None)
    
    return render_template('trading_playbook_masterclass.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/bridgewater-quadranten')
def bridgewater_quadranten():
    """Bridgewater Quadranten Masterclass Modul"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='bridgewater-quadranten').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Bridgewater Quadranten Masterclass',
            description='Ray Dalios vollständiges Wirtschafts-Framework: Die vier "Jahreszeiten" der Wirtschaft verstehen',
            slug='bridgewater-quadranten',
            icon='📊',
            estimated_duration=90,
            difficulty_level='intermediate',
            view_count=0
        )
    
    # Zugriff prüfen (Bridgewater Quadranten ist Premium Content)
    user_subscription = session.get('user', {}).get('membership', 'free') if session.get('logged_in') else 'free'
    
    # Für Demo-Zwecke: Premium und Elite können zugreifen
    if user_subscription not in ['premium', 'elite'] and hasattr(module, 'required_subscription_levels'):
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='bridgewater-quadranten'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id'):
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id'):
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    return render_template('bridgewater_quadranten_complete.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/tirone-quadrant-lines')
def tirone_quadrant_lines():
    """Tirone Levels & Quadrant Lines Modul"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='tirone-quadrant-lines').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='Tirone Levels & Quadrant Lines',
            description='Meistere die wichtigsten TC2000-Indikatoren für präzise Unterstützungs- und Widerstandsanalysen',
            slug='tirone-quadrant-lines',
            icon='📊',
            estimated_duration=75,
            difficulty_level='intermediate',
            view_count=0
        )
    
    # Zugriff prüfen (Premium Content)
    user_subscription = session.get('user', {}).get('membership', 'free') if session.get('logged_in') else 'free'
    
    # Für Demo-Zwecke: Premium und Elite können zugreifen
    if user_subscription not in ['premium', 'elite'] and hasattr(module, 'required_subscription_levels'):
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='tirone-quadrant-lines'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id'):
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id'):
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') else (None, None)
    
    return render_template('tirone_quadrant_lines.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/s-kurven-lifecycle')
def s_kurven_lifecycle():
    """S-Kurven & Unternehmenslebenszyklus - Investment-Timing Masterclass"""
    track_visitor()
    
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='s-kurven-lifecycle').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='S-Kurven & Unternehmenslebenszyklus',
            description='Die Konvergenz von Wachstumstheorie und fundamentaler Bewertung meistern - Alex Sacerdote & Aswath Damodaran',
            slug='s-kurven-lifecycle',
            icon='📈',
            estimated_duration=60,
            difficulty_level='advanced',
            view_count=0
        )
    
    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']
    
    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='s-kurven-lifecycle'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id') and module.id:
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id') and module.id:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') else (None, None)
    
    return render_template('s-kurven-lifecycle.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

@app.route('/sos-rebl-rocket-man')
def sos_rebl_rocket_man():
    """SOS-REBL Rocket Man - Swing Trading Strategie"""
    track_visitor()

    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='sos-rebl-rocket-man').first()
    except:
        pass

    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='SOS-REBL Rocket Man',
            description='Die visuelle Swing-Trading-Strategie: Range Expansion erkennen, Fuel Leak vermeiden, Quality Filter anwenden.',
            slug='sos-rebl-rocket-man',
            icon='🚀',
            estimated_duration=45,
            difficulty_level='intermediate',
            view_count=0
        )

    # Zugriff prüfen (Premium Content)
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')

    # Admin und Didi haben immer Zugriff auf alle Module
    is_admin = username in ['admin', 'didi']

    # Prüfe Premium/Elite-Zugriff
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='sos-rebl-rocket-man'))

    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id') and module.id:
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id),
                    module_id=module.id
                ).first()

                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass

    # View count erhöhen
    if hasattr(module, 'id') and module.id:
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass

    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') else (None, None)

    return render_template('sos-rebl-rocket-man.html',
                         module=module,
                         prev_module=prev_module,
                         next_module=next_module)

@app.route('/position-sizing-abcd-calculator')
def position_sizing_abcd_calculator():
    """ABCD Trade-Grades Position Sizing Calculator"""
    # Prüfe ob es ein entsprechendes Modul in der DB gibt
    module = None
    try:
        module = LearningModule.query.filter_by(slug='position-sizing-abcd-calculator').first()
    except:
        pass
    
    # Falls kein Modul in DB, erstelle ein temporäres für Template-Kompatibilität
    if not module:
        from types import SimpleNamespace
        module = SimpleNamespace(
            title='ABCD Trade-Grades Position Sizing Calculator',
            description='Exponentielles Bet-Sizing für Elite-Trader - Wie Du durch intelligentes Bet-Sizing Deine Trading-Performance exponentiell steigerst',
            slug='position-sizing-abcd-calculator',
            icon='🎯',
            estimated_duration=45,
            difficulty_level='advanced',
            view_count=0
        )
    
    # Zugriff prüfen (Premium Content)
    user_subscription = session.get('user', {}).get('membership', 'free') if session.get('logged_in') else 'free'
    
    # Für Demo-Zwecke: Premium und Elite können zugreifen
    if user_subscription not in ['premium', 'elite'] and hasattr(module, 'required_subscription_levels'):
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='position-sizing-abcd-calculator'))
    
    # Progress tracking (optional)
    if session.get('logged_in'):
        user_id = session.get('user_id', 'anonymous')
        try:
            if hasattr(module, 'id'):
                progress = ModuleProgress.query.filter_by(
                    user_id=str(user_id), 
                    module_id=module.id
                ).first()
                
                if not progress:
                    progress = ModuleProgress(user_id=str(user_id), module_id=module.id)
                    db.session.add(progress)
                    db.session.commit()
                else:
                    progress.last_accessed = datetime.utcnow()
                    db.session.commit()
        except:
            pass
    
    # View count erhöhen
    if hasattr(module, 'id'):
        try:
            module.view_count += 1
            db.session.commit()
        except:
            pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if hasattr(module, 'id') else (None, None)
    
    return render_template('position_sizing_abcd_calculator.html', 
                         module=module, 
                         prev_module=prev_module, 
                         next_module=next_module)

# === HELPER FUNCTIONS ===

def get_module_navigation(current_module):
    """Ermittelt vorheriges und nächstes Modul für Navigation"""
    if not current_module:
        return None, None
    
    # Prüfe ob es ein echtes Datenbank-Modul ist
    if not hasattr(current_module, 'category_id') or not hasattr(current_module, 'id'):
        # Temporäres Modul (SimpleNamespace) - keine Navigation verfügbar
        return None, None
    
    try:
        # Alle veröffentlichten Module in derselben Kategorie, sortiert nach sort_order
        modules_in_category = LearningModule.query.filter_by(
            category_id=current_module.category_id,
            is_published=True
        ).order_by(LearningModule.sort_order, LearningModule.id).all()
        
        current_index = None
        for i, module in enumerate(modules_in_category):
            if module.id == current_module.id:
                current_index = i
                break
        
        if current_index is None:
            return None, None
    except Exception as e:
        # Bei Fehlern keine Navigation anzeigen
        print(f"Fehler bei Navigation-Ermittlung: {e}")
        return None, None
    
    # Vorheriges Modul
    prev_module = modules_in_category[current_index - 1] if current_index > 0 else None
    
    # Nächstes Modul
    next_module = modules_in_category[current_index + 1] if current_index < len(modules_in_category) - 1 else None
    
    return prev_module, next_module


def get_admin_module_navigation(current_module):
    """
    Ermittelt vorheriges und nächstes Modul für Admin-Navigation.
    Unterschied zu get_module_navigation: Bezieht ALLE Module ein (auch unveröffentlichte)!
    """
    if not current_module:
        return None, None
    
    # Prüfe ob es ein echtes Datenbank-Modul ist
    if not hasattr(current_module, 'category_id') or not hasattr(current_module, 'id'):
        # Temporäres Modul (SimpleNamespace) - keine Navigation verfügbar
        return None, None
    
    try:
        # ADMIN: Alle Module in derselben Kategorie (auch unveröffentlichte!), sortiert nach sort_order
        modules_in_category = LearningModule.query.filter_by(
            category_id=current_module.category_id
            # KEIN is_published Filter für Admin!
        ).order_by(LearningModule.sort_order, LearningModule.id).all()
        
        current_index = None
        for i, module in enumerate(modules_in_category):
            if module.id == current_module.id:
                current_index = i
                break
        
        if current_index is None:
            return None, None
    except Exception as e:
        # Bei Fehlern keine Navigation anzeigen
        print(f"Fehler bei Admin-Navigation-Ermittlung: {e}")
        return None, None
    
    # Vorheriges Modul
    prev_module = modules_in_category[current_index - 1] if current_index > 0 else None
    
    # Nächstes Modul
    next_module = modules_in_category[current_index + 1] if current_index < len(modules_in_category) - 1 else None
    
    return prev_module, next_module


# === NEUE LERNMODULE (CURSOR) - Premium Content ===

@app.route('/noise-vs-edge')
def noise_vs_edge():
    """99% Noise vs. 0,1% Edge - Setup-Selektion"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='noise-vs-edge'))
    
    return render_template('noise-vs-edge.html')

@app.route('/defining-trend')
def defining_trend():
    """Defining Trend - Die Kunst der Trend-Erkennung"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='defining-trend'))
    
    return render_template('defining-trend.html')

@app.route('/risikomanagement')
def risikomanagement():
    """Risikomanagement: Dein Überlebensguide"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='risikomanagement'))
    
    return render_template('risikomanagement.html')

@app.route('/daily-report-card')
def daily_report_card():
    """Daily Report Card - Trading-Performance-Tracking"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='daily-report-card'))
    
    return render_template('daily_report_card_lernseite.html')

@app.route('/darwin-investing')
def darwin_investing():
    """Darwin Investing - Evolution-basierte Investmentstrategien"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='darwin-investing'))
    
    return render_template('darwin_investing.html')

@app.route('/trading-archetypen')
def trading_archetypen():
    """Trading-Archetypen - Finde deinen Trading-Stil"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='trading-archetypen'))
    
    return render_template('trading_archetypen.html')

@app.route('/finde-deinen-trading-weg')
def finde_deinen_trading_weg():
    """Finde deinen Trading-Weg - Persönliche Strategie-Entwicklung"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='finde-deinen-trading-weg'))
    
    return render_template('finde_deinen_trading_weg.html')

@app.route('/die-wahrheit-lernkurve')
def die_wahrheit_lernkurve():
    """Die Wahrheit über die Lernkurve im Trading"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='die-wahrheit-lernkurve'))
    
    return render_template('die_wahrheit_lernkurve.html')

@app.route('/positioning-risikomanagement')
def positioning_risikomanagement():
    """Positioning & Risikomanagement - Fortgeschrittene Konzepte"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='positioning-risikomanagement'))
    
    return render_template('positioning_risikomanagement.html')

@app.route('/meta-learning-quiz')
def meta_learning_quiz():
    """Meta-Learning Quiz - Teste dein Trading-Wissen"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='meta-learning-quiz'))
    
    return render_template('meta_learning_quiz.html')

@app.route('/kgv-peg-trading')
def kgv_peg_trading():
    """KGV & PEG Trading - Fundamentalanalyse für Trader"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='kgv-peg-trading'))
    
    return render_template('kgv-peg-trading-lernseite-debugged.html')

@app.route('/poker-cards-comparison')
def poker_cards_comparison():
    """Poker vs. Trading - Vergleich der Denkweisen"""
    track_visitor()
    
    # Modul aus Datenbank laden (auch wenn nicht published, da Lead-Magnet)
    module = None
    try:
        module = LearningModule.query.filter_by(slug='poker-cards-comparison').first()
    except:
        pass
    
    # Navigation-Daten ermitteln
    prev_module, next_module = get_module_navigation(module) if module else (None, None)
    
    # Lead-Magnet - kein Login erforderlich
    return render_template('poker-cards-comparison.html', 
                         module=module,
                         prev_module=prev_module,
                         next_module=next_module)

@app.route('/wie-man-trader-wird')
def wie_man_trader_wird():
    """Wie man Trader wird - Die fundamentalen Fragen (StockBee)"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    # Premium-Modul - Zugriff für Premium, Elite, Elite Pro, Masterclass
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='wie-man-trader-wird'))
    
    return render_template('wie-man-trader-wird.html')

@app.route('/wie-man-trader-wird-3')
def wie_man_trader_wird_3():
    """Wie man Trader wird Teil 3 - Setups & Expertise aufbauen (StockBee)"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    # Premium-Modul - Zugriff für Premium, Elite, Elite Pro, Masterclass
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='wie-man-trader-wird-3'))
    
    return render_template('wie-man-trader-wird-3.html')


@app.route('/moving-averages-qullamaggie')
def moving_averages_qullamaggie():
    """Moving Averages - Qullamaggie's Strategie (Market Wizards Edition)"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    # Premium-Modul - Zugriff für Premium, Elite, Elite Pro, Masterclass
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='moving-averages-qullamaggie'))
    
    return render_template('moving-averages-qullamaggie.html')

@app.route('/wie-trader-exponentiell-besser-werden')
def wie_trader_exponentiell_besser_werden():
    """Wie Trader exponentiell besser werden - Die Mathematik der Kreativität"""
    track_visitor()
    
    user_subscription = "free"
    username = None
    if session.get('logged_in'):
        user_subscription = session.get('user', {}).get('membership', 'free')
        username = session.get('user', {}).get('username')
    
    is_admin = username in ['admin', 'didi']
    
    # Premium-Modul - Zugriff für Premium, Elite, Elite Pro, Masterclass
    if not is_admin and user_subscription not in ['premium', 'elite', 'elite_pro', 'masterclass']:
        flash('Für dieses Modul benötigst du ein Premium-Abonnement.', 'warning')
        return redirect(url_for('upgrade_required', module_slug='wie-trader-exponentiell-besser-werden'))
    
    return render_template('wie-trader-exponentiell-besser-werden.html')


# === API ROUTES ===

@app.route('/api/check-admin')
def check_admin():
    """API-Route zur Überprüfung des Admin-Status für JavaScript"""
    is_admin = (session.get('logged_in') and 
                session.get('user', {}).get('username') in ['admin', 'didi'])
    return jsonify({'isAdmin': is_admin})

@app.route('/api/debug-session')
def debug_session():
    """Debug-Route zur Überprüfung der Session-Daten (nur für admin/didi)"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'error': 'Unauthorized'}), 403
    
    return jsonify({
        'logged_in': session.get('logged_in'),
        'user_id': session.get('user_id'),
        'user': session.get('user', {}),
        'membership': session.get('user', {}).get('membership'),
        'username': session.get('user', {}).get('username')
    })

# === ADMIN ROUTES ===

@app.route('/admin/modules')
@admin_required
def admin_modules():
    """Admin-Interface für Modul-Management"""
    try:
        modules = LearningModule.query.order_by(
            LearningModule.category_id, 
            LearningModule.sort_order
        ).all()
        
        # Alle Kategorien mit Unterkategorien laden
        categories = ModuleCategory.query.order_by(ModuleCategory.sort_order).all()
        
    except:
        modules = []
        categories = []
    
    return render_template('admin/modules.html', modules=modules, categories=categories)

@app.route('/admin/toggle-lead-magnet/<int:module_id>')
@admin_required
def toggle_lead_magnet(module_id):
    """Toggle Lead-Magnet Status eines Moduls"""
    
    try:
        module = LearningModule.query.get_or_404(module_id)
        module.is_lead_magnet = not module.is_lead_magnet
        if module.is_lead_magnet:
            module.required_subscription_levels = []  # Lead-Magnete sind kostenlos
        db.session.commit()
        return jsonify({'success': True, 'is_lead_magnet': module.is_lead_magnet})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/toggle-published/<int:module_id>')
def toggle_published(module_id):
    """Toggle Published Status eines Moduls"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        module = LearningModule.query.get_or_404(module_id)
        module.is_published = not module.is_published
        db.session.commit()
        return jsonify({'success': True, 'is_published': module.is_published})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/update-sort-order', methods=['POST'])
def update_sort_order():
    """Aktualisiere Sortierreihenfolge von Modulen/Kategorien"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        data = request.get_json()
        item_type = data.get('type')  # 'category', 'subcategory', 'module'
        items = data.get('items', [])
        
        for item in items:
            if item_type == 'category':
                category = ModuleCategory.query.get(item['id'])
                if category:
                    category.sort_order = item['order']
            elif item_type == 'subcategory':
                subcategory = ModuleSubcategory.query.get(item['id'])
                if subcategory:
                    subcategory.sort_order = item['order']
            elif item_type == 'module':
                module = LearningModule.query.get(item['id'])
                if module:
                    module.sort_order = item['order']
        
        db.session.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/toggle-category/<int:category_id>')
def toggle_category(category_id):
    """Toggle Active Status einer Kategorie"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        category = ModuleCategory.query.get_or_404(category_id)
        category.is_active = not category.is_active
        db.session.commit()
        return jsonify({'success': True, 'is_active': category.is_active})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/toggle-subcategory/<int:subcategory_id>')
def toggle_subcategory(subcategory_id):
    """Toggle Active Status einer Unterkategorie"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        subcategory = ModuleSubcategory.query.get_or_404(subcategory_id)
        subcategory.is_active = not subcategory.is_active
        db.session.commit()
        return jsonify({'success': True, 'is_active': subcategory.is_active})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/delete-item', methods=['POST'])
@csrf.exempt  # CSRF-Exemption für AJAX-Requests
def delete_item():
    """Lösche ein Item (Kategorie, Unterkategorie oder Modul)"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        data = request.get_json()
        if not data:
            return jsonify({'success': False, 'error': 'Keine Daten erhalten'}), 400
            
        item_type = data.get('type')
        item_id = data.get('id')
        
        if not item_type or not item_id:
            return jsonify({'success': False, 'error': 'Type und ID sind erforderlich'}), 400
        
        if item_type == 'category':
            category = ModuleCategory.query.get(item_id)
            if not category:
                return jsonify({'success': False, 'error': 'Kategorie nicht gefunden'}), 404
                
            category_name = category.name
            # Lösche auch alle Unterkategorien und Module
            for subcategory in category.subcategories:
                for module in subcategory.modules:
                    # Module Progress löschen
                    ModuleProgress.query.filter_by(module_id=module.id).delete()
                    db.session.delete(module)
                db.session.delete(subcategory)
            
            # Direkte Module der Kategorie löschen
            for module in category.modules:
                if module.subcategory_id is None:
                    ModuleProgress.query.filter_by(module_id=module.id).delete()
                    db.session.delete(module)
                    
            db.session.delete(category)
            db.session.commit()
            
            print(f"[DELETE] ✅ Kategorie gelöscht: {category_name}")
            return jsonify({'success': True, 'message': f'Kategorie "{category_name}" gelöscht'})
            
        elif item_type == 'subcategory':
            subcategory = ModuleSubcategory.query.get(item_id)
            if not subcategory:
                return jsonify({'success': False, 'error': 'Unterkategorie nicht gefunden'}), 404
                
            subcategory_name = subcategory.name
            # Lösche auch alle Module in dieser Unterkategorie
            for module in subcategory.modules:
                ModuleProgress.query.filter_by(module_id=module.id).delete()
                db.session.delete(module)
            db.session.delete(subcategory)
            db.session.commit()
            
            print(f"[DELETE] ✅ Unterkategorie gelöscht: {subcategory_name}")
            return jsonify({'success': True, 'message': f'Unterkategorie "{subcategory_name}" gelöscht'})
            
        elif item_type == 'module':
            module = LearningModule.query.get(item_id)
            if not module:
                return jsonify({'success': False, 'error': 'Modul nicht gefunden'}), 404
                
            module_title = module.title
            # Module Progress löschen
            ModuleProgress.query.filter_by(module_id=module.id).delete()
            db.session.delete(module)
            db.session.commit()
            
            print(f"[DELETE] ✅ Modul gelöscht: {module_title}")
            return jsonify({'success': True, 'message': f'Modul "{module_title}" gelöscht'})
        else:
            return jsonify({'success': False, 'error': f'Unbekannter Item-Type: {item_type}'}), 400
            
    except Exception as e:
        db.session.rollback()
        print(f"[DELETE] ❌ Fehler: {str(e)}")
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/admin/bulk-action', methods=['POST'])
def bulk_action():
    """Führe Bulk-Aktionen auf ausgewählten Items aus"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        data = request.get_json()
        action = data.get('action')
        item_type = data.get('type')
        item_ids = data.get('ids', [])
        
        if item_type == 'module':
            modules = LearningModule.query.filter(LearningModule.id.in_(item_ids)).all()
            
            if action == 'publish':
                for module in modules:
                    module.is_published = True
            elif action == 'unpublish':
                for module in modules:
                    module.is_published = False
            elif action == 'lead_magnet':
                for module in modules:
                    module.is_lead_magnet = True
                    module.required_subscription_levels = []
            elif action == 'not_lead_magnet':
                for module in modules:
                    module.is_lead_magnet = False
            elif action == 'delete':
                for module in modules:
                    db.session.delete(module)
        
        db.session.commit()
        return jsonify({'success': True, 'message': f'{len(item_ids)} Items aktualisiert'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/menu-structure')
def admin_menu_structure():
    """Legacy Route - leitet zur neuen einheitlichen Admin-Seite weiter"""
    return redirect(url_for('admin_modules'))

# === ADMIN MENÜ FUNKTIONEN ===

@app.route('/admin/add-category', methods=['POST'])
def add_category():
    """Neue Hauptkategorie hinzufügen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('admin_modules'))
    
    try:
        name = request.form.get('name')
        icon = request.form.get('icon', '📊')
        description = request.form.get('description', '')
        
        if not name:
            flash('Name ist erforderlich.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Slug generieren
        slug = name.lower().replace(' ', '-').replace('.', '').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
        
        # Sort-Order bestimmen
        max_order = db.session.query(db.func.max(ModuleCategory.sort_order)).scalar() or 0
        
        category = ModuleCategory(
            name=name,
            slug=slug,
            icon=icon,
            description=description,
            sort_order=max_order + 1,
            is_active=True
        )
        
        db.session.add(category)
        db.session.commit()
        flash(f'Kategorie "{name}" erfolgreich erstellt!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Erstellen der Kategorie: {str(e)}', 'error')
    
    return redirect(url_for('admin_modules'))

@app.route('/admin/add-subcategory', methods=['POST'])
def add_subcategory():
    """Neue Unterkategorie hinzufügen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('admin_modules'))
    
    try:
        category_id = request.form.get('category_id')
        name = request.form.get('name')
        icon = request.form.get('icon', '📁')
        
        if not category_id or not name:
            flash('Kategorie und Name sind erforderlich.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Slug generieren
        slug = name.lower().replace(' ', '-').replace('.', '').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
        
        # Sort-Order bestimmen
        max_order = db.session.query(db.func.max(ModuleSubcategory.sort_order)).filter_by(category_id=category_id).scalar() or 0
        
        subcategory = ModuleSubcategory(
            category_id=int(category_id),
            name=name,
            slug=slug,
            icon=icon,
            sort_order=max_order + 1,
            is_active=True
        )
        
        db.session.add(subcategory)
        db.session.commit()
        flash(f'Unterkategorie "{name}" erfolgreich erstellt!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Erstellen der Unterkategorie: {str(e)}', 'error')
    
    return redirect(url_for('admin_modules'))

@app.route('/admin/add-module', methods=['POST'])
def add_module():
    """Neues Modul hinzufügen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('admin_modules'))
    
    try:
        # Formulardaten extrahieren
        category_id = request.form.get('category_id')
        subcategory_id = request.form.get('subcategory_id') or None
        title = request.form.get('title')
        description = request.form.get('description')
        icon = request.form.get('icon', '🎯')
        template_file_input = request.form.get('template_file', '').strip()
        external_url = request.form.get('external_url', '')
        estimated_duration = int(request.form.get('estimated_duration', 30))
        difficulty_level = request.form.get('difficulty_level', 'beginner')
        
        # Zugriffssteuerung
        is_lead_magnet = 'is_lead_magnet' in request.form
        is_published = 'is_published' in request.form
        
        # Subscription Levels
        required_levels = []
        if not is_lead_magnet:
            if 'req_basic' in request.form:
                required_levels.append('basic')
            if 'req_premium' in request.form:
                required_levels.append('premium')
            if 'req_elite' in request.form:
                required_levels.append('elite')
            if 'req_elite_pro' in request.form:
                required_levels.append('elite_pro')
        
        if not category_id or not title or not description:
            flash('Kategorie, Titel und Beschreibung sind erforderlich.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Slug generieren
        slug = title.lower().replace(' ', '-').replace('.', '').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
        
        # Template-Datei validieren und ggf. automatisch generieren
        if template_file_input and template_file_input.lower().endswith('.html'):
            # Gültiger Dateiname wurde angegeben
            template_file = template_file_input
        elif template_file_input:
            # Ungültiger Dateiname (z.B. Titel wurde eingegeben) - aus Slug generieren
            template_file = f"{slug}.html"
            flash(f'⚠️ Template-Datei wurde automatisch generiert: {template_file}', 'info')
        else:
            # Kein Dateiname angegeben - aus Slug generieren
            template_file = f"{slug}.html"
        
        # Sort-Order bestimmen
        if subcategory_id:
            max_order = db.session.query(db.func.max(LearningModule.sort_order)).filter_by(subcategory_id=subcategory_id).scalar() or 0
        else:
            max_order = db.session.query(db.func.max(LearningModule.sort_order)).filter_by(category_id=category_id, subcategory_id=None).scalar() or 0
        
        # Content-Type bestimmen
        content_type = 'external' if external_url else 'html'
        
        module = LearningModule(
            category_id=int(category_id),
            subcategory_id=int(subcategory_id) if subcategory_id else None,
            title=title,
            slug=slug,
            description=description,
            icon=icon,
            template_file=template_file,
            external_url=external_url,
            content_type=content_type,
            is_published=is_published,
            is_lead_magnet=is_lead_magnet,
            required_subscription_levels=required_levels,
            estimated_duration=estimated_duration,
            difficulty_level=difficulty_level,
            sort_order=max_order + 1
        )
        
        db.session.add(module)
        db.session.commit()
        
        # JSON-Backup erstellen
        try:
            backup_module_to_json(module)
        except Exception as backup_error:
            print(f"⚠️ JSON-Backup fehlgeschlagen: {str(backup_error)}")
        
        flash(f'Modul "{title}" erfolgreich erstellt!', 'success')
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Erstellen des Moduls: {str(e)}', 'error')
    
    return redirect(url_for('admin_modules'))

@app.route('/admin/get-all-categories')
def get_all_categories():
    """📋 Gibt alle Kategorien für Dropdown zurück"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        categories = ModuleCategory.query.order_by(ModuleCategory.sort_order).all()
        return jsonify({
            'success': True,
            'categories': [
                {
                    'id': cat.id,
                    'name': cat.name,
                    'slug': cat.slug,
                    'icon': cat.icon
                }
                for cat in categories
            ]
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/move-module/<int:module_id>', methods=['POST'])
def move_module(module_id):
    """📦 Verschiebt ein Modul in eine andere Kategorie (Ein-Klick-Verschieben)"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        module = LearningModule.query.get_or_404(module_id)
        data = request.get_json()
        new_category_id = data.get('category_id')
        new_subcategory_id = data.get('subcategory_id')
        
        if not new_category_id:
            return jsonify({'success': False, 'error': 'Kategorie-ID fehlt'})
        
        # Kategorie validieren
        new_category = ModuleCategory.query.get(new_category_id)
        if not new_category:
            return jsonify({'success': False, 'error': 'Kategorie nicht gefunden'})
        
        # Alten Kategorie-Namen für Log speichern
        old_category_name = module.category.name if module.category else 'Keine'
        
        # Modul verschieben
        module.category_id = new_category_id
        module.subcategory_id = new_subcategory_id if new_subcategory_id else None
        
        # Entferne den [Vorschlag: ...] Teil aus der Description
        if '[Vorschlag:' in module.description:
            module.description = module.description.split('[Vorschlag:')[0].strip()
        
        # Sort-Order neu berechnen
        if new_subcategory_id:
            max_order = db.session.query(db.func.max(LearningModule.sort_order)).filter_by(subcategory_id=new_subcategory_id).scalar() or 0
        else:
            max_order = db.session.query(db.func.max(LearningModule.sort_order)).filter_by(category_id=new_category_id, subcategory_id=None).scalar() or 0
        module.sort_order = max_order + 1
        
        db.session.commit()
        
        flash(f'✅ Modul "{module.title}" von "{old_category_name}" nach "{new_category.name}" verschoben!', 'success')
        
        return jsonify({
            'success': True,
            'message': f'Modul erfolgreich nach {new_category.name} verschoben',
            'new_category': new_category.name
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/update-marktampel')
def update_marktampel_module():
    """Aktualisiert das Marktampel-Modul auf die neue HTML-Version"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('home'))
    
    try:
        # Finde das existierende Marktampel-Modul
        module = LearningModule.query.filter_by(slug='marktampel-allokation').first()
        
        if not module:
            flash('Marktampel-Modul nicht gefunden. Führe Migration aus.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Update auf HTML-Version
        module.content_type = 'html'
        module.template_file = 'marktampel_allokation_standalone.html'
        module.external_url = ''
        module.description = 'Professionelle Portfolio-Analyse mit Marktampel-System und optimaler Asset-Allokation'
        module.estimated_duration = 45
        module.difficulty_level = 'intermediate'
        
        db.session.commit()
        
        flash('✅ Marktampel-Modul erfolgreich auf HTML-Version aktualisiert!', 'success')
        return redirect(url_for('admin_modules'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'❌ Fehler beim Update: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/add-position-sizing-calculator')
def add_position_sizing_calculator():
    """🎯 Fügt den ABCD Position-Sizing-Calculator zur Datenbank hinzu"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('home'))
    
    try:
        # Prüfen ob bereits existiert
        existing_module = LearningModule.query.filter_by(slug='position-sizing-abcd-calculator').first()
        if existing_module:
            flash('⚠️ Position-Sizing-Calculator existiert bereits!', 'warning')
            return redirect(url_for('admin_modules'))
        
        # Risikomanagement-Kategorie finden
        risk_category = ModuleCategory.query.filter_by(slug='risikomanagement').first()
        if not risk_category:
            flash('❌ Risikomanagement-Kategorie nicht gefunden. Führe erst die Demo-Module-Initialisierung aus.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Position Sizing Unterkategorie finden
        position_sizing_subcategory = ModuleSubcategory.query.filter_by(
            category_id=risk_category.id,
            slug='position-sizing'
        ).first()
        
        if not position_sizing_subcategory:
            # Unterkategorie erstellen falls sie nicht existiert
            position_sizing_subcategory = ModuleSubcategory(
                category_id=risk_category.id,
                name='3.1 Position Sizing',
                slug='position-sizing',
                icon='🎯',
                description='Optimale Positionsgrößenbestimmung für verschiedene Trade-Qualitäten',
                sort_order=1,
                is_active=True
            )
            db.session.add(position_sizing_subcategory)
            db.session.flush()
        
        # Sort-Order bestimmen
        max_order = db.session.query(db.func.max(LearningModule.sort_order)).filter_by(
            subcategory_id=position_sizing_subcategory.id
        ).scalar() or 0
        
        # Neues Modul erstellen
        calculator_module = LearningModule(
            category_id=risk_category.id,
            subcategory_id=position_sizing_subcategory.id,
            title='ABCD Trade-Grades Position Sizing Calculator',
            slug='position-sizing-abcd-calculator',
            description='Exponentielles Bet-Sizing für Elite-Trader: Wie Du durch intelligentes Bet-Sizing Deine Trading-Performance exponentiell steigerst. Interaktiver Calculator mit 5 Tabs: Warnung für Anfänger, Live-Calculator, Trade-Grades-Übersicht, Performance-Vergleich und Poker-Analogie.',
            icon='🎯',
            template_file='position_sizing_abcd_calculator.html',
            content_type='html',
            is_published=True,
            is_lead_magnet=False,
            required_subscription_levels=['premium', 'elite'],
            estimated_duration=45,
            difficulty_level='advanced',
            sort_order=max_order + 1
        )
        
        db.session.add(calculator_module)
        db.session.commit()
        
        flash('✅ ABCD Position-Sizing-Calculator erfolgreich zur Datenbank hinzugefügt!', 'success')
        flash('🎯 Modul ist verfügbar unter: /position-sizing-abcd-calculator', 'info')
        flash('📊 Kategorie: 3. Risikomanagement → 3.1 Position Sizing', 'info')
        
    except Exception as e:
        db.session.rollback()
        flash(f'❌ Fehler beim Hinzufügen des Moduls: {str(e)}', 'error')
    
    return redirect(url_for('admin_modules'))

@app.route('/admin/init-database')
def admin_init_database():
    """Admin-Route zum manuellen Initialisieren der Database"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('home'))
    
    try:
        with app.app_context():
            # Database neu initialisieren
            db.create_all()
            
            # ✅ NEUE SPALTEN MIGRIEREN (für bestehende Tabellen)
            migrate_user_table()
            
            # User-Tabelle Status
            try:
                user_count = User.query.count()
                flash(f'✅ Database initialisiert! User-Anzahl: {user_count}', 'success')
            except Exception as e:
                flash(f'⚠️ User-Tabelle Problem: {str(e)}', 'warning')
            
            # Module Status prüfen und ggf. initialisieren
            try:
                module_count = LearningModule.query.count()
                category_count = ModuleCategory.query.count()
                
                flash(f'📚 Aktuelle Database: {module_count} Module, {category_count} Kategorien', 'info')
                
                # Wenn keine Module da sind, Demo-Module erstellen
                if module_count == 0 or category_count == 0:
                    print("[EMERGENCY] Erstelle Demo-Module...")
                    init_demo_modules()
                    
                    # Neu zählen nach Initialisierung
                    new_module_count = LearningModule.query.count()
                    new_category_count = ModuleCategory.query.count()
                    
                    flash(f'🎉 WIEDERHERGESTELLT: {new_module_count} Module, {new_category_count} Kategorien erstellt!', 'success')
                else:
                    flash('✅ Database bereits mit Modulen gefüllt - keine Aktion nötig', 'success')
                    
            except Exception as e:
                flash(f'⚠️ Module-Wiederherstellung Problem: {str(e)}', 'warning')
                # Trotzdem versuchen Demo-Module zu erstellen
                try:
                    init_demo_modules()
                    flash('🔄 Demo-Module als Fallback erstellt', 'info')
                except Exception as inner_e:
                    flash(f'❌ Demo-Module Fallback fehlgeschlagen: {str(inner_e)}', 'error')
                
    except Exception as e:
        flash(f'❌ Database-Fehler: {str(e)}', 'error')
    
    return redirect(url_for('admin_modules'))

@app.route('/admin/scan-new-modules')
def scan_new_modules():
    """🔄 NEUE EINFACHE LÖSUNG: Scannt Templates und fügt fehlende Module in 'Neue Module' ein"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('home'))

    try:
        import os
        from pathlib import Path

        # 1. Stelle sicher dass "Neue Module" Kategorie existiert
        neue_module_cat = ModuleCategory.query.filter_by(slug='neue-module').first()
        if not neue_module_cat:
            neue_module_cat = ModuleCategory(
                name='🆕 Neue Module',
                slug='neue-module',
                icon='🆕',
                description='Neu gefundene Module - Bitte in richtige Kategorie verschieben',
                sort_order=999,
                is_active=True
            )
            db.session.add(neue_module_cat)
            db.session.commit()
            flash('✅ Kategorie "🆕 Neue Module" erstellt', 'success')

        # 2. System-Templates die wir ignorieren
        excluded_files = {
            'base.html', 'home.html', 'login.html', 'register.html',
            'modules_overview.html', 'upgrade_required.html', 'module_default.html',
            '_navigation.html', 'Banner5.html'
        }

        # 3. Scanne templates/*.html
        templates_dir = Path('templates')
        all_html_files = list(templates_dir.glob('*.html'))

        # 4. Filtere System-Dateien
        module_templates = [f for f in all_html_files if f.name not in excluded_files]

        # 5. Finde fehlende Module UND Module die aktualisiert werden müssen
        new_modules = []
        modules_to_update = []
        
        for template_file in module_templates:
            # Generiere Slug aus Dateiname
            slug = template_file.name.replace('.html', '')
            
            # Prüfe ob bereits in DB (nach template_file ODER slug)
            existing_by_file = LearningModule.query.filter_by(template_file=template_file.name).first()
            existing_by_slug = LearningModule.query.filter_by(slug=slug).first()
            
            if existing_by_slug and not existing_by_slug.template_file:
                # Modul existiert aber template_file fehlt → UPDATE
                modules_to_update.append((existing_by_slug, template_file.name))
            elif existing_by_slug and existing_by_slug.template_file != template_file.name:
                # Modul existiert aber falsches template_file → UPDATE
                modules_to_update.append((existing_by_slug, template_file.name))
            elif not existing_by_file and not existing_by_slug:
                # Komplett neues Modul → CREATE
                new_modules.append(template_file.name)

        # 6. Aktualisiere bestehende Module mit fehlendem template_file
        updated_count = 0
        if modules_to_update:
            for module, template_name in modules_to_update:
                old_file = module.template_file or '(leer)'
                module.template_file = template_name
                updated_count += 1
                flash(f'  🔄 Aktualisiert: {module.title} → template_file={template_name}', 'info')
            
            db.session.commit()
            flash(f'🔄 {updated_count} Module aktualisiert (template_file ergänzt)', 'success')

        # 7. Füge komplett neue Module ein
        if new_modules:
            for idx, template_name in enumerate(new_modules):
                # Erstelle einfachen Titel aus Dateiname
                title = template_name.replace('.html', '').replace('_', ' ').replace('-', ' ').title()
                slug = template_name.replace('.html', '')

                new_module = LearningModule(
                    category_id=neue_module_cat.id,
                    title=title,
                    slug=slug,
                    description=f'Automatisch gefunden: {template_name} - Bitte Details ergänzen',
                    icon='📄',
                    template_file=template_name,
                    content_type='html',
                    is_published=False,  # Nicht veröffentlicht bis Admin prüft
                    is_lead_magnet=False,
                    required_subscription_levels=['premium', 'elite'],
                    estimated_duration=30,
                    difficulty_level='intermediate',
                    sort_order=100 + idx
                )
                db.session.add(new_module)

            db.session.commit()
            flash(f'✅ {len(new_modules)} neue Module gefunden und in "🆕 Neue Module" eingefügt!', 'success')
            for module_name in new_modules:
                flash(f'  ➕ {module_name}', 'info')
        
        if not new_modules and not modules_to_update:
            flash('ℹ️ Keine neuen Module gefunden - alle Templates sind bereits registriert', 'info')

        flash(f'📊 Gescannt: {len(module_templates)} Templates (ohne System-Dateien)', 'info')

    except Exception as e:
        db.session.rollback()
        flash(f'❌ Fehler beim Scannen: {str(e)}', 'error')
        import traceback
        print(f"Fehler beim Module-Scan:\n{traceback.format_exc()}")

    return redirect(url_for('admin_modules'))

# ❌ ALTE ROUTEN ENTFERNT - Ersetzt durch /admin/scan-new-modules
# Die folgenden komplexen Routen wurden entfernt und durch eine einfache Lösung ersetzt:
# - auto_register_modules() - zu komplex
# - register_missing_modules() - zu spezifisch
# Nutze stattdessen: /admin/scan-new-modules (Zeile 2634)

# Alte Routen jetzt durch /admin/scan-new-modules ersetzt - siehe Kommentar oben

def extract_module_metadata(html_file):
    """Extrahiert Meta-Informationen aus HTML-Template"""
    import re
    try:
        with open(html_file, 'r', encoding='utf-8') as f:
            content = f.read()
        
        # Standard-Defaults
        info = {
            'title': generate_title_from_filename(html_file.stem),
            'description': f'Interaktives Lernmodul: {generate_title_from_filename(html_file.stem)}',
            'icon': '📊',
            'category': 'technische-analyse',
            'difficulty': 'intermediate',
            'duration': 60,
            'is_premium': True
        }
        
        # Title aus HTML <title> Tag extrahieren
        title_match = re.search(r'<title[^>]*>(.*?)</title>', content, re.IGNORECASE | re.DOTALL)
        if title_match:
            title_text = title_match.group(1).strip()
            if " - " in title_text:
                info['title'] = title_text.split(" - ")[0].strip()
            else:
                info['title'] = title_text
        
        # Description aus Meta-Tags extrahieren
        desc_match = re.search(r'<meta[^>]*name=["\']description["\'][^>]*content=["\']([^"\']+)["\']', content, re.IGNORECASE)
        if desc_match:
            info['description'] = desc_match.group(1).strip()
        
        # Hero-Subtitle als Fallback für Description
        hero_match = re.search(r'class=["\']hero-subtitle["\'][^>]*>(.*?)</[^>]+>', content, re.IGNORECASE | re.DOTALL)
        if hero_match and not desc_match:
            hero_text = re.sub(r'<[^>]+>', '', hero_match.group(1)).strip()
            if hero_text and len(hero_text) > 10:
                info['description'] = hero_text
        
        # Kategorie aus Dateiname ableiten
        filename_lower = html_file.stem.lower()
        category_mapping = {
            'expected_value': {'category': 'trading-konzepte', 'icon': '📊'},
            'tirone': {'category': 'technische-analyse', 'icon': '📈'},
            'quadrant': {'category': 'technische-analyse', 'icon': '📈'},
            'risk': {'category': 'risikomanagement', 'icon': '⚠️'},
            'risiko': {'category': 'risikomanagement', 'icon': '⚠️'},
            'psychology': {'category': 'trading-psychologie', 'icon': '🧠'},
            'psychologie': {'category': 'trading-psychologie', 'icon': '🧠'},
            'fundamental': {'category': 'fundamentalanalyse', 'icon': '📋'},
            'bridgewater': {'category': 'grundlagen', 'icon': '🏛️'},
            'quadranten': {'category': 'grundlagen', 'icon': '🏛️'},
            'kelly': {'category': 'risikomanagement', 'icon': '⚖️'},
            'position': {'category': 'risikomanagement', 'icon': '⚖️'},
            'sizing': {'category': 'risikomanagement', 'icon': '⚖️'},
            'magic_line': {'category': 'technische-analyse', 'icon': '🎯'},
            'playbook': {'category': 'trading-strategien', 'icon': '📚'},
            'darwin': {'category': 'trading-philosophie', 'icon': '🧬'},
            'marktampel': {'category': 'risikomanagement', 'icon': '🚦'}
        }
        
        for keyword, mapping in category_mapping.items():
            if keyword in filename_lower:
                info['category'] = mapping['category']
                info['icon'] = mapping['icon']
                break
        
        # Duration aus HTML-Kommentaren extrahieren
        duration_match = re.search(r'<!-- duration: (\d+) -->', content, re.IGNORECASE)
        if duration_match:
            info['duration'] = int(duration_match.group(1))
        elif 'complete' in filename_lower or 'masterclass' in filename_lower:
            info['duration'] = 120
        elif 'basic' in filename_lower or 'intro' in filename_lower:
            info['duration'] = 45
        
        # Lead-Magnet Detection
        if any(keyword in filename_lower for keyword in ['lead', 'magnet', 'free', 'basic', 'intro']):
            info['is_premium'] = False
        
        # Difficulty aus Dateiname
        if 'basic' in filename_lower or 'intro' in filename_lower:
            info['difficulty'] = 'beginner'
        elif 'advanced' in filename_lower or 'masterclass' in filename_lower or 'complete' in filename_lower:
            info['difficulty'] = 'advanced'
        
        return info
        
    except Exception as e:
        print(f"[WARNING] Fehler beim Extrahieren der Meta-Daten von {html_file.name}: {str(e)}")
        return {
            'title': generate_title_from_filename(html_file.stem),
            'description': f'Automatisch erkanntes Modul: {html_file.stem}',
            'icon': '📄',
            'category': 'technische-analyse',
            'difficulty': 'intermediate',
            'duration': 60,
            'is_premium': True
        }

def generate_title_from_filename(filename):
    """Generiert schönen Titel aus Dateiname"""
    title = filename.replace('_', ' ').replace('-', ' ')
    
    # Spezielle Ersetzungen
    replacements = {
        'expected value': 'Expected Value (EV)',
        'tirone quadrant lines': 'Tirone Levels & Quadrant Lines',
        'magic line': 'Magic Line Strategie',
        'bridgewater quadranten': 'Bridgewater Quadranten',
        'kelly simulator': 'Kelly-Kriterium Simulator',
        'position sizing kelly': 'Position Sizing mit Kelly',
        'trading playbook': 'Trading Playbook',
        'darwin investing': 'Darwin Investing Philosophie',
        'marktampel allokation': 'Marktampel & Asset Allokation',
        'daily report card': 'Daily Trading Report Card',
        'meta learning': 'Meta-Learning für Trader'
    }
    
    title_lower = title.lower()
    for key, value in replacements.items():
        if key in title_lower:
            return value
    
    # Standard Title Case
    return title.title()

def backup_module_to_json(module):
    """💾 Sichert Modul-Definition in JSON-Backup-Datei"""
    import json
    import os
    from datetime import datetime
    
    backup_file = 'modules_backup.json'
    
    try:
        # Lade existierende Backups
        if os.path.exists(backup_file):
            with open(backup_file, 'r', encoding='utf-8') as f:
                backups = json.load(f)
        else:
            backups = {'modules': [], 'last_updated': None}
        
        # Modul-Definition erstellen
        module_def = {
            'id': module.id,
            'title': module.title,
            'slug': module.slug,
            'description': module.description,
            'icon': module.icon,
            'template_file': module.template_file,
            'external_url': module.external_url,
            'content_type': module.content_type,
            'category_slug': module.category.slug if module.category else None,
            'subcategory_id': module.subcategory_id,
            'is_published': module.is_published,
            'is_lead_magnet': module.is_lead_magnet,
            'required_subscription_levels': module.required_subscription_levels,
            'estimated_duration': module.estimated_duration,
            'difficulty_level': module.difficulty_level,
            'sort_order': module.sort_order,
            'created_at': module.created_at.isoformat() if module.created_at else None,
            'backed_up_at': datetime.utcnow().isoformat()
        }
        
        # Prüfe ob Modul bereits existiert (Update statt Duplicate)
        existing_idx = None
        for idx, existing_module in enumerate(backups['modules']):
            if existing_module.get('slug') == module.slug:
                existing_idx = idx
                break
        
        if existing_idx is not None:
            # Update existing
            backups['modules'][existing_idx] = module_def
            print(f"💾 JSON-Backup aktualisiert: {module.title}")
        else:
            # Add new
            backups['modules'].append(module_def)
            print(f"💾 JSON-Backup erstellt: {module.title}")
        
        backups['last_updated'] = datetime.utcnow().isoformat()
        
        # Speichere Backup
        with open(backup_file, 'w', encoding='utf-8') as f:
            json.dump(backups, f, indent=2, ensure_ascii=False)
        
        return True
        
    except Exception as e:
        print(f"❌ JSON-Backup Fehler: {str(e)}")
        return False

def restore_modules_from_json():
    """📥 Stellt Module aus JSON-Backup wieder her"""
    import json
    import os
    
    backup_file = 'modules_backup.json'
    
    if not os.path.exists(backup_file):
        print("ℹ️ Keine JSON-Backup-Datei gefunden")
        return 0
    
    try:
        with open(backup_file, 'r', encoding='utf-8') as f:
            backups = json.load(f)
        
        restored_count = 0
        
        for module_def in backups.get('modules', []):
            # Prüfe ob Modul bereits existiert
            existing = LearningModule.query.filter_by(slug=module_def['slug']).first()
            if existing:
                continue
            
            # Kategorie finden
            category = ModuleCategory.query.filter_by(slug=module_def['category_slug']).first()
            if not category:
                print(f"⚠️ Kategorie nicht gefunden für {module_def['title']}: {module_def['category_slug']}")
                continue
            
            # Modul wiederherstellen
            new_module = LearningModule(
                title=module_def['title'],
                slug=module_def['slug'],
                description=module_def['description'],
                icon=module_def['icon'],
                template_file=module_def.get('template_file'),
                external_url=module_def.get('external_url'),
                content_type=module_def.get('content_type', 'html'),
                category_id=category.id,
                subcategory_id=module_def.get('subcategory_id'),
                is_published=module_def.get('is_published', False),
                is_lead_magnet=module_def.get('is_lead_magnet', False),
                required_subscription_levels=module_def.get('required_subscription_levels', []),
                estimated_duration=module_def.get('estimated_duration', 60),
                difficulty_level=module_def.get('difficulty_level', 'intermediate'),
                sort_order=module_def.get('sort_order', 100)
            )
            
            db.session.add(new_module)
            restored_count += 1
            print(f"📥 Wiederhergestellt: {module_def['title']}")
        
        db.session.commit()
        print(f"✅ {restored_count} Module aus JSON-Backup wiederhergestellt")
        return restored_count
        
    except Exception as e:
        print(f"❌ JSON-Restore Fehler: {str(e)}")
        db.session.rollback()
        return 0

def find_or_create_category_for_module(category_slug):
    """Findet oder erstellt Kategorie für Modul"""
    category = ModuleCategory.query.filter_by(slug=category_slug).first()
    
    if category:
        return category
    
    # Neue Kategorie erstellen
    category_definitions = {
        'technische-analyse': {'name': '2. Technische Analyse', 'icon': '📈', 'order': 2},
        'fundamentalanalyse': {'name': '1. Fundamentalanalyse', 'icon': '📋', 'order': 1},
        'trading-psychologie': {'name': '4. Trading Psychologie', 'icon': '🧠', 'order': 4},
        'risikomanagement': {'name': '3. Risikomanagement', 'icon': '⚠️', 'order': 3},
        'trading-konzepte': {'name': '5. Trading Konzepte', 'icon': '🎯', 'order': 5},
        'grundlagen': {'name': '0. Grundlagen', 'icon': '🏛️', 'order': 0},
        'trading-strategien': {'name': '6. Trading Strategien', 'icon': '📚', 'order': 6},
        'trading-philosophie': {'name': '7. Trading Philosophie', 'icon': '🧬', 'order': 7}
        # 'elite-system-iii' wurde entfernt - Kategorie existiert nicht mehr
    }
    
    cat_def = category_definitions.get(category_slug, {
        'name': category_slug.replace('-', ' ').title(),
        'icon': '📊',
        'order': 99
    })
    
    category = ModuleCategory(
        name=cat_def['name'],
        slug=category_slug,
        icon=cat_def['icon'],
        description=f'Module der Kategorie {cat_def["name"]}',
        sort_order=cat_def['order']
    )
    
    db.session.add(category)
    db.session.flush()
    
    print(f"[OK] Neue Kategorie erstellt: {cat_def['name']}")
    return category

def create_auto_module(html_file, module_info, category):
    """Erstellt automatisch registriertes Modul"""
    # Slug generieren
    slug = html_file.stem.lower().replace('_', '-')
    
    # Slug-Eindeutigkeit prüfen
    counter = 1
    original_slug = slug
    while LearningModule.query.filter_by(slug=slug).first():
        slug = f"{original_slug}-{counter}"
        counter += 1
    
    # Sort-Order bestimmen
    max_order = db.session.query(db.func.max(LearningModule.sort_order)).filter_by(
        category_id=category.id,
        subcategory_id=None
    ).scalar() or 0
    
    # Subscription Levels
    required_levels = [] if not module_info['is_premium'] else ['premium', 'elite']
    
    module = LearningModule(
        category_id=category.id,
        subcategory_id=None,
        title=module_info['title'],
        slug=slug,
        description=module_info['description'],
        icon=module_info['icon'],
        template_file=html_file.name,
        content_type='html',
        is_published=False,  # Standardmäßig unveröffentlicht für Review
        is_lead_magnet=not module_info['is_premium'],
        required_subscription_levels=required_levels,
        estimated_duration=module_info['duration'],
        difficulty_level=module_info['difficulty'],
        sort_order=max_order + 1
    )
    
    db.session.add(module)
    return module

@app.route('/admin/export-structure')
def export_structure():
    """Exportiere die komplette Menüstruktur als JSON"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'})
    
    try:
        categories = ModuleCategory.query.filter_by(is_active=True).order_by(ModuleCategory.sort_order).all()
        structure = []
        
        for category in categories:
            cat_data = {
                'name': category.name,
                'slug': category.slug,
                'icon': category.icon,
                'description': category.description,
                'sort_order': category.sort_order,
                'subcategories': [],
                'modules': []
            }
            
            # Subkategorien
            for subcat in category.subcategories:
                if subcat.is_active:
                    subcat_data = {
                        'name': subcat.name,
                        'slug': subcat.slug,
                        'icon': subcat.icon,
                        'sort_order': subcat.sort_order,
                        'modules': []
                    }
                    
                    # Module in Subkategorie
                    for module in subcat.modules:
                        if module.is_published:
                            subcat_data['modules'].append({
                                'title': module.title,
                                'slug': module.slug,
                                'description': module.description,
                                'icon': module.icon,
                                'template_file': module.template_file,
                                'external_url': module.external_url,
                                'is_published': module.is_published,
                                'is_lead_magnet': module.is_lead_magnet,
                                'required_subscription_levels': module.required_subscription_levels,
                                'estimated_duration': module.estimated_duration,
                                'difficulty_level': module.difficulty_level,
                                'sort_order': module.sort_order
                            })
                    
                    cat_data['subcategories'].append(subcat_data)
            
            # Module direkt in Kategorie
            for module in category.modules:
                if not module.subcategory_id and module.is_published:
                    cat_data['modules'].append({
                        'title': module.title,
                        'slug': module.slug,
                        'description': module.description,
                        'icon': module.icon,
                        'template_file': module.template_file,
                        'external_url': module.external_url,
                        'is_published': module.is_published,
                        'is_lead_magnet': module.is_lead_magnet,
                        'required_subscription_levels': module.required_subscription_levels,
                        'estimated_duration': module.estimated_duration,
                        'difficulty_level': module.difficulty_level,
                        'sort_order': module.sort_order
                    })
            
            structure.append(cat_data)
        
        return jsonify({'success': True, 'structure': structure})
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)})

# === API ENDPOINTS ===

@app.route('/api/modules/search')
def api_modules_search():
    """API für Modul-Suche"""
    query = request.args.get('q', '')
    user_subscription = session.get('user', {}).get('membership', 'free')
    
    if not query:
        return jsonify({'modules': []})
    
    try:
        modules = LearningModule.query.filter(
            LearningModule.title.contains(query),
            LearningModule.is_published == True
        ).limit(10).all()
        
        results = []
        for module in modules:
            if module.user_has_access(user_subscription):
                results.append({
                    'title': module.title,
                    'slug': module.slug,
                    'description': module.description,
                    'icon': module.icon,
                    'category': module.category.name if module.category else '',
                    'url': url_for('module_view', slug=module.slug)
                })
    except:
        results = []
    
    return jsonify({'modules': results})

# === STATIC FILE ROUTES ===


# === MIGRATION FUNCTIONS ===

def migrate_didis_streamlit_modules():
    """Migriert alle Didis Streamlit-Module aus dem anderen Projekt"""
    print("[INFO] Migriere Didis Streamlit-Module...")
    
    # Module-Daten
    modules_data = [
        {
            "title": "Trading mit Risiko",
            "slug": "trading-mit-risiko",
            "description": "Grundlagen des Risikomanagements im Trading",
            "category": "risikomanagement",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(0.0)_💰_Trading_mit_Risiko",
            "required_subscription_levels": [],
            "is_lead_magnet": True,
            "estimated_duration": 45,
            "difficulty_level": "beginner",
            "icon": "💰",
            "sort_order": 1
        },
        {
            "title": "Marktampel & Allokation",
            "slug": "marktampel-allokation",
            "description": "Professionelle Portfolio-Analyse mit Marktampel-System und optimaler Asset-Allokation",
            "category": "risikomanagement",
            "content_type": "html",
            "template_file": "marktampel_allokation_standalone.html",
            "external_url": "",
            "required_subscription_levels": [],
            "is_lead_magnet": True,
            "estimated_duration": 45,
            "difficulty_level": "intermediate",
            "icon": "🚦",
            "sort_order": 2
        },
        {
            "title": "Die 3 Trader-Archetypen",
            "slug": "drei-trader-archetypen",
            "description": "Verstehe die verschiedenen Trader-Typen und finde deinen Stil",
            "category": "trading-psychologie",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(0.2)_Die_3_Trader_Archetypen",
            "required_subscription_levels": [],
            "is_lead_magnet": True,
            "estimated_duration": 40,
            "difficulty_level": "beginner",
            "icon": "👥",
            "sort_order": 3
        },
        {
            "title": "Winner identifizieren",
            "slug": "winner-identifizieren",
            "description": "Lerne wie du die besten Aktien für dein Portfolio findest",
            "category": "fundamentalanalyse",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(1.0)_📘_Winner_identifizieren",
            "required_subscription_levels": [],
            "is_lead_magnet": True,
            "estimated_duration": 60,
            "difficulty_level": "intermediate",
            "icon": "📘",
            "sort_order": 4
        },
        {
            "title": "AVWAP Grundlagen",
            "slug": "avwap-grundlagen",
            "description": "Teil I: Die Grundlagen von AVWAP (Advanced Volume Weighted Average Price)",
            "category": "technische-analyse",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(2.2)_Teil_I_AVWAP_Grundlagen",
            "required_subscription_levels": ["premium", "elite"],
            "is_lead_magnet": False,
            "estimated_duration": 75,
            "difficulty_level": "intermediate",
            "icon": "📊",
            "sort_order": 14
        },
        {
            "title": "AVWAP Anwenden",
            "slug": "avwap-anwenden",
            "description": "Teil II: AVWAP in der Praxis anwenden",
            "category": "technische-analyse",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(2.2.1)_Teil_II_AVWAP_Anwenden",
            "required_subscription_levels": ["premium", "elite"],
            "is_lead_magnet": False,
            "estimated_duration": 90,
            "difficulty_level": "intermediate",
            "icon": "📊",
            "sort_order": 15
        },
        {
            "title": "AVWAP Entry & Exit Techniken",
            "slug": "avwap-entry-exit-techniken",
            "description": "Professionelle Entry- und Exit-Strategien mit AVWAP",
            "category": "technische-analyse",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(2.2.2)_AVWAP_Entry_Exit_Techniken",
            "required_subscription_levels": ["premium", "elite"],
            "is_lead_magnet": False,
            "estimated_duration": 105,
            "difficulty_level": "advanced",
            "icon": "🎯",
            "sort_order": 16
        },
        {
            "title": "The AVWAP Pinch",
            "slug": "avwap-pinch",
            "description": "Kapitel 5: Lerne den AVWAP Pinch zu erkennen und zu handeln - Energy and persistence conquer all things",
            "category": "technische-analyse",
            "content_type": "html",
            "template_name": "avwap_pinch.html",
            "required_subscription_levels": ["premium", "elite"],
            "is_lead_magnet": False,
            "estimated_duration": 120,
            "difficulty_level": "advanced",
            "icon": "🎯",
            "sort_order": 17
        },
        {
            "title": "Trading Psychologie",
            "slug": "trading-psychologie-streamlit",
            "description": "Die psychologischen Aspekte des Tradings (Streamlit Version)",
            "category": "trading-psychologie",
            "content_type": "streamlit",
            "external_url": "http://localhost:8501/(7.0)_🧠_Psychologie",
            "required_subscription_levels": ["premium", "elite"],
            "is_lead_magnet": False,
            "estimated_duration": 75,
            "difficulty_level": "intermediate",
            "icon": "🧠",
            "sort_order": 24
        }
    ]
    
    migrated_count = 0
    errors = []
    
    for module_data in modules_data:
        try:
            # Prüfen ob bereits vorhanden
            existing = LearningModule.query.filter_by(slug=module_data['slug']).first()
            if existing:
                # Spezielle Behandlung für Marktampel-Modul: Update auf HTML-Version
                if module_data['slug'] == 'marktampel-allokation' and existing.content_type == 'streamlit':
                    print(f"[INFO] Aktualisiere Marktampel-Modul auf HTML-Version...")
                    existing.content_type = module_data['content_type']
                    existing.template_file = module_data.get('template_file')
                    existing.external_url = module_data.get('external_url', '')
                    existing.description = module_data['description']
                    existing.estimated_duration = module_data.get('estimated_duration', existing.estimated_duration)
                    existing.difficulty_level = module_data.get('difficulty_level', existing.difficulty_level)
                    db.session.commit()
                    migrated_count += 1
                    print(f"[OK] Marktampel-Modul aktualisiert: {module_data['title']}")
                    continue
                else:
                    print(f"[INFO] Modul bereits vorhanden: {module_data['title']}")
                    continue
            
            # Kategorie finden
            category = ModuleCategory.query.filter_by(slug=module_data['category']).first()
            if not category:
                print(f"[ERROR] Kategorie nicht gefunden: {module_data['category']}")
                continue
            
            # Neues Modul erstellen
            module = LearningModule(
                category_id=category.id,
                title=module_data['title'],
                slug=module_data['slug'],
                description=module_data['description'],
                icon=module_data['icon'],
                content_type=module_data['content_type'],
                template_file=module_data.get('template_file'),
                external_url=module_data.get('external_url', ''),
                is_published=module_data.get('is_published', True),
                is_lead_magnet=module_data.get('is_lead_magnet', False),
                required_subscription_levels=module_data.get('required_subscription_levels', ['premium', 'elite']),
                estimated_duration=module_data.get('estimated_duration', 60),
                difficulty_level=module_data.get('difficulty_level', 'intermediate'),
                sort_order=module_data.get('sort_order', 100 + migrated_count)
            )
            
            db.session.add(module)
            db.session.commit()
            
            migrated_count += 1
            print(f"[OK] Migriert: {module_data['title']}")
            
        except Exception as e:
            error_msg = f"Fehler bei {module_data['title']}: {str(e)}"
            errors.append(error_msg)
            print(f"[ERROR] {error_msg}")
    
    print(f"\n🎉 Migration abgeschlossen: {migrated_count} Module migriert, {len(errors)} Fehler")
    return migrated_count, errors

# === DEMO-DATEN INITIALISIERUNG ===

def init_demo_modules():
    """Erstellt Demo-Module für die Menüstruktur"""
    print("📦 Erstelle Demo-Module...")
    
    # 0. Grundlagen (neue Kategorie für grundlegende Konzepte)
    cat0 = ModuleCategory(
        name='0. Grundlagen',
        slug='grundlagen',
        icon='🎓',
        description='Fundamentale Konzepte und Frameworks für erfolgreiches Trading und Investieren',
        sort_order=0
    )
    db.session.add(cat0)
    db.session.flush()
    
    # 1. Fundamentalanalyse
    cat1 = ModuleCategory(
        name='1. Fundamentalanalyse',
        slug='fundamentalanalyse',
        icon='📊',
        description='Bewertung von Unternehmen anhand ihrer Geschäftszahlen',
        sort_order=1
    )
    db.session.add(cat1)
    db.session.flush()
    
    sub1_1 = ModuleSubcategory(
        category_id=cat1.id,
        name='1.1 Bilanzanalyse',
        slug='bilanzanalyse',
        icon='📋',
        sort_order=1
    )
    db.session.add(sub1_1)
    db.session.flush()
    
    sub1_2 = ModuleSubcategory(
        category_id=cat1.id,
        name='1.2 Kennzahlen',
        slug='kennzahlen',
        icon='🔢',
        sort_order=2
    )
    db.session.add(sub1_2)
    db.session.flush()
    
    # 2. Technische Analyse
    cat2 = ModuleCategory(
        name='2. Technische Analyse',
        slug='technische-analyse',
        icon='📈',
        description='Chartanalyse und Trading-Strategien',
        sort_order=2
    )
    db.session.add(cat2)
    db.session.flush()
    
    sub2_1 = ModuleSubcategory(
        category_id=cat2.id,
        name='2.1 Chart-Patterns',
        slug='chart-patterns',
        icon='📊',
        sort_order=1
    )
    db.session.add(sub2_1)
    db.session.flush()
    
    sub2_2 = ModuleSubcategory(
        category_id=cat2.id,
        name='2.2 Indikatoren',
        slug='indikatoren',
        icon='📉',
        sort_order=2
    )
    db.session.add(sub2_2)
    db.session.flush()
    
    # 3. Risikomanagement
    cat3 = ModuleCategory(
        name='3. Risikomanagement',
        slug='risikomanagement',
        icon='🛡️',
        description='Kapitalschutz und Money Management',
        sort_order=3
    )
    db.session.add(cat3)
    db.session.flush()
    
    sub3_1 = ModuleSubcategory(
        category_id=cat3.id,
        name='3.1 Position Sizing',
        slug='position-sizing',
        icon='⚖️',
        sort_order=1
    )
    db.session.add(sub3_1)
    db.session.flush()
    
    # 4. Trading Psychologie
    cat4 = ModuleCategory(
        name='4. Trading Psychologie',
        slug='trading-psychologie',
        icon='🧠',
        description='Mentale Aspekte des erfolgreichen Tradings',
        sort_order=4
    )
    db.session.add(cat4)
    db.session.flush()
    
    sub4_1 = ModuleSubcategory(
        category_id=cat4.id,
        name='4.1 Emotionen kontrollieren',
        slug='emotionen',
        icon='😌',
        sort_order=1
    )
    db.session.add(sub4_1)
    db.session.flush()
    
    # === MODULE ERSTELLEN ===
    
    # Bridgewater Quadranten Modul (Grundlagen)
    bridgewater_module = LearningModule(
        category_id=cat0.id,  # Grundlagen-Kategorie
        subcategory_id=None,  # Direkt in der Hauptkategorie
        title='Bridgewater Quadranten Masterclass',
        slug='bridgewater-quadranten',
        description='Ray Dalios vollständiges Wirtschafts-Framework: Die vier "Jahreszeiten" der Wirtschaft verstehen und ein wetterbeständiges Portfolio aufbauen',
        icon='📊',
        template_file='bridgewater_quadranten_complete.html',
        content_type='html',
        is_published=True,
        is_lead_magnet=False,  # Premium Content
        required_subscription_levels=['premium', 'elite'],
        estimated_duration=90,
        difficulty_level='intermediate',
        sort_order=1
    )
    db.session.add(bridgewater_module)
    
    # Positioning & Risikomanagement Modul (Grundlagen)
    positioning_module = LearningModule(
        category_id=cat0.id,  # Grundlagen-Kategorie
        subcategory_id=None,  # Direkt in der Hauptkategorie
        title='Vermögensaufbau Masterclass: Depots nahe Höchstständen halten',
        slug='positioning-risikomanagement',
        description='Der Schlüssel zum langfristigen Vermögensaufbau: Wie Sie Ihre Depots nahe an ihren Höchstständen halten und den Compounding-Effekt maximieren',
        icon='💼',
        template_file='positioning_risikomanagement.html',
        content_type='html',
        is_published=True,
        is_lead_magnet=False,  # Premium Content
        required_subscription_levels=['premium', 'elite'],
        estimated_duration=60,
        difficulty_level='intermediate',
        sort_order=2
    )
    db.session.add(positioning_module)
    
    # Lead-Magnet: Balance Sheet Basics
    lead_magnet1 = LearningModule(
        category_id=cat1.id,
        subcategory_id=sub1_1.id,
        title='Balance Sheet Basics',
        slug='balance-sheet-basics',
        description='Grundlagen der Bilanzanalyse für Aktieninvestoren (KOSTENLOS)',
        icon='📋',
        is_published=True,
        is_lead_magnet=True,
        estimated_duration=45,
        difficulty_level='beginner',
        sort_order=1
    )
    db.session.add(lead_magnet1)
    
    # Kelly-Kriterium Modul (Premium)
    kelly_module = LearningModule(
        category_id=cat3.id,  # Risikomanagement
        subcategory_id=sub3_1.id,  # Position Sizing
        title='Kelly-Kriterium: Optimales Position Sizing',
        slug='kelly-kriterium',
        description='Lerne das Kelly-Kriterium für mathematisch optimales Risikomanagement. Mit interaktivem Rechner und Simulator.',
        icon='🎯',
        template_file='Position_Sizing_Kelly.html',
        is_published=True,
        required_subscription_levels=['premium', 'elite'],
        estimated_duration=90,
        difficulty_level='intermediate',
        sort_order=2
    )
    db.session.add(kelly_module)
    
    # Premium-Module
    premium_module1 = LearningModule(
        category_id=cat1.id,
        subcategory_id=sub1_2.id,
        title='KGV, KBV & Co.',
        slug='kgv-kbv-kennzahlen',
        description='Die wichtigsten Bewertungskennzahlen verstehen und anwenden',
        icon='🔢',
        is_published=True,
        required_subscription_levels=['premium', 'elite'],
        estimated_duration=90,
        difficulty_level='intermediate',
        sort_order=1
    )
    db.session.add(premium_module1)
    
    premium_module2 = LearningModule(
        category_id=cat2.id,
        subcategory_id=sub2_2.id,
        title='Moving Averages Masterclass',
        slug='moving-averages',
        description='Gleitende Durchschnitte richtig nutzen - Von EMA bis Magic Line',
        icon='📉',
        is_published=True,
        required_subscription_levels=['premium', 'elite'],
        estimated_duration=75,
        difficulty_level='intermediate',
        sort_order=1
    )
    db.session.add(premium_module2)
    
    elite_module = LearningModule(
        category_id=cat4.id,
        subcategory_id=sub4_1.id,
        title='Fear & Greed Mastery',
        slug='fear-greed-mastery',
        description='Marktpsychologie verstehen und für profitable Trades nutzen',
        icon='🧠',
        is_published=True,
        required_subscription_levels=['elite'],
        estimated_duration=60,
        difficulty_level='advanced',
        sort_order=1
    )
    db.session.add(elite_module)
    
    # === 5. ELITE - SYSTEM III KATEGORIE === (ENTFERNT - existiert nicht mehr)
    # Die Kategorie wurde permanent gelöscht. Module wurden nach "🆕 Neue Module" verschoben.
    
    # Trading Mindset Masterclass - Playbook (Premium)
    playbook_module = LearningModule(
        category_id=cat4.id,  # Trading Psychologie
        subcategory_id=sub4_1.id,  # Emotionen kontrollieren
        title='Trading Mindset Masterclass',
        slug='playbook',
        description='Warum mehr Informationen nicht die Antwort sind - Eine interaktive Lernreise durch die Trading-Psychologie',
        icon='🧠',
        template_file='Playbook.html',  # Das HTML-Template
        is_published=True,
        required_subscription_levels=['premium', 'elite'],
        estimated_duration=45,
        difficulty_level='intermediate',
        sort_order=2
    )
    db.session.add(playbook_module)
    
    db.session.commit()
    print("[OK] Demo-Module erfolgreich erstellt!")

def sync_modules_from_local():
    """🔄 Auto-Sync: Synchronisiert lokale Module-Strukturen mit Railway-Datenbank
    
    WICHTIG: Füge hier neue Kategorien/Module hinzu, damit sie automatisch online übertragen werden!
    """
    try:
        # 🔧 HIER LOKALE KATEGORIEN DEFINIEREN - Werden automatisch zu Railway synced!
        local_categories = [
            {
                'name': '0. Grundlagen',
                'slug': 'grundlagen', 
                'icon': '🎓',
                'description': 'Fundamentale Konzepte und Frameworks für erfolgreiches Trading und Investieren',
                'sort_order': 0
            },
            {
                'name': '1. Trading-Grundlagen',
                'slug': 'trading-grundlagen',
                'icon': '📊', 
                'description': 'Grundlegende Trading-Konzepte und -Strategien',
                'sort_order': 1
            },
            {
                'name': '2. Technische Analyse',
                'slug': 'technische-analyse',
                'icon': '📈',
                'description': 'Chartanalyse und technische Indikatoren', 
                'sort_order': 2
            },
            {
                'name': '3. Fundamentalanalyse',
                'slug': 'fundamentalanalyse',
                'icon': '💼',
                'description': 'Unternehmensbewertung und fundamentale Analyse',
                'sort_order': 3
            },
            {
                'name': '4. Trading-Psychologie', 
                'slug': 'trading-psychologie',
                'icon': '🧠',
                'description': 'Mentale Aspekte des Tradings und Emotionskontrolle',
                'sort_order': 4
            },
            # 5. Elite - System III wurde ENTFERNT - Kategorie existiert nicht mehr
            {
                'name': '🆕 Neue Module',
                'slug': 'neue-module',
                'icon': '🆕',
                'description': 'Automatisch erkannte Module - Bitte in die richtige Kategorie verschieben',
                'sort_order': 999
            }
            # 🆕 NEUE KATEGORIEN HIER HINZUFÜGEN → Automatisch online!
        ]
        
        # 🔧 HIER LOKALE MODULE DEFINIEREN - Werden automatisch zu Railway synced!
        local_modules = [
            # Elite System III Module wurden ENTFERNT - Kategorie existiert nicht mehr
            # Module befinden sich jetzt in "🆕 Neue Module" und können manuell zugewiesen werden
            
            # Technische Analyse
            {
                'title': 'Magic Line Strategie',
                'slug': 'magic-line',
                'category_slug': 'technische-analyse',
                'subcategory_name': '2.1 Chart-Patterns', 
                'description': 'Meistere die Kunst des perfekten Ein- und Ausstiegs - Didis bewährte Verkaufssignale',
                'icon': '🎯',
                'template_file': 'magic_line.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 120,
                'difficulty_level': 'advanced',
                'sort_order': 1
            },
            {
                'title': 'AVWAP Pinch Strategie',
                'slug': 'avwap-pinch',
                'category_slug': 'technische-analyse',
                'description': 'Die Pinch-Strategie mit AVWAP für präzise Entry- und Exit-Points',
                'icon': '📌',
                'template_file': 'avwap_pinch.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 80,
                'difficulty_level': 'advanced',
                'sort_order': 2
            },
            {
                'title': 'Tirone Levels & Quadrant Lines',
                'slug': 'tirone-quadrant-lines',
                'category_slug': 'technische-analyse',
                'description': 'Meistere die wichtigsten TC2000-Indikatoren für präzise Unterstützungs- und Widerstandsanalysen',
                'icon': '📊',
                'template_file': 'tirone_quadrant_lines.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 75,
                'difficulty_level': 'intermediate',
                'sort_order': 3
            },
            {
                'title': 'Symmetrie im Trading',
                'slug': 'symmetrie-trading',
                'category_slug': 'technische-analyse',
                'description': 'Eine der einfachsten und mächtigsten Heuristiken zur Vorhersage von Kursbewegungen',
                'icon': '🔄',
                'template_file': 'symmetrie-trading.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 45,
                'difficulty_level': 'intermediate',
                'sort_order': 4
            },
            {
                'title': 'Volume-Analyse Grundlagen',
                'slug': 'volume-analyse-grundlagen',
                'category_slug': 'technische-analyse',
                'description': 'Verstehe Volumen-Patterns und nutze sie für bessere Trading-Entscheidungen',
                'icon': '📊',
                'template_file': 'volume-analyse-grundlagen.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 90,
                'difficulty_level': 'intermediate',
                'sort_order': 5
            },
            # Risikomanagement & Position Sizing
            {
                'title': 'Position Sizing Kelly',
                'slug': 'position-sizing-kelly',
                'category_slug': 'grundlagen',
                'description': 'Kelly-Kriterium für optimales Position Sizing mit interaktivem Rechner',
                'icon': '🎯',
                'template_file': 'Position_Sizing_Kelly.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 90,
                'difficulty_level': 'intermediate',
                'sort_order': 1
            },
            {
                'title': 'Position Sizing ABCD Calculator',
                'slug': 'position-sizing-abcd-calculator',
                'category_slug': 'grundlagen',
                'description': 'Der ultimative ABCD Position Sizing Rechner mit Didis-Charts Grading-System',
                'icon': '🎯',
                'template_file': 'position_sizing_abcd_calculator.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 120,
                'difficulty_level': 'advanced',
                'sort_order': 2
            },
            {
                'title': 'Kelly Simulator',
                'slug': 'kelly-simulator',
                'category_slug': 'grundlagen',
                'description': 'Interaktiver Kelly-Kriterium Simulator zum Experimentieren',
                'icon': '⚖️',
                'template_file': 'Kelly_Simulator.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 45,
                'difficulty_level': 'intermediate',
                'sort_order': 3
            },
            {
                'title': 'Positioning & Risikomanagement',
                'slug': 'positioning-risikomanagement',
                'category_slug': 'grundlagen',
                'description': 'Professionelles Risikomanagement und Position Sizing für Trading-Erfolg',
                'icon': '⚠️',
                'template_file': 'positioning_risikomanagement.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 90,
                'difficulty_level': 'intermediate',
                'sort_order': 4
            },
            {
                'title': 'Expected Value (EV)',
                'slug': 'expected-value',
                'category_slug': 'grundlagen',
                'description': 'Das fundamentale Konzept für rationale Trading-Entscheidungen',
                'icon': '📊',
                'template_file': 'expected_value.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 90,
                'difficulty_level': 'intermediate',
                'sort_order': 5
            },
            {
                'title': 'EV Calculator',
                'slug': 'ev-calculator',
                'category_slug': 'grundlagen',
                'description': 'Interaktiver Expected Value Rechner für Trading-Entscheidungen',
                'icon': '🧮',
                'template_file': 'ev_calculator.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 45,
                'difficulty_level': 'beginner',
                'sort_order': 6
            },
            {
                'title': 'Marktampel & Asset Allokation',
                'slug': 'marktampel-allokation',
                'category_slug': 'grundlagen',
                'description': 'Systematisches Marktampel-System für optimale Asset-Allokation',
                'icon': '🚦',
                'template_file': 'marktampel_allokation.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 45,
                'difficulty_level': 'beginner',
                'sort_order': 7
            },
            {
                'title': 'Marktampel Standalone',
                'slug': 'marktampel-standalone',
                'category_slug': 'grundlagen',
                'description': 'Standalone Version des Marktampel-Systems',
                'icon': '🚦',
                'template_file': 'marktampel_allokation_standalone.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 30,
                'difficulty_level': 'beginner',
                'sort_order': 8
            },
            {
                'title': 'Bridgewater Quadranten',
                'slug': 'bridgewater-quadranten',
                'category_slug': 'grundlagen',
                'description': 'Ray Dalios All-Weather-Portfolio und die vier Wirtschaftsquadranten',
                'icon': '🏛️',
                'template_file': 'bridgewater_quadranten_complete.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 120,
                'difficulty_level': 'advanced',
                'sort_order': 9
            },
            # Trading-Psychologie
            {
                'title': 'Meta-Learning Quiz',
                'slug': 'meta-learning-quiz',
                'category_slug': 'trading-psychologie',
                'description': 'Interaktives Quiz zum Meta-Learning für Trader',
                'icon': '🧠',
                'template_file': 'meta_learning_quiz.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 30,
                'difficulty_level': 'beginner',
                'sort_order': 1
            },
            {
                'title': 'Die Wahrheit über die Lernkurve',
                'slug': 'die-wahrheit-lernkurve',
                'category_slug': 'trading-psychologie',
                'description': 'Wie du wirklich besser wirst im Trading - Die Realität der Lernkurve',
                'icon': '📈',
                'template_file': 'die_wahrheit_lernkurve.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 45,
                'difficulty_level': 'beginner',
                'sort_order': 2
            },
            {
                'title': 'Finde deinen Trading-Weg',
                'slug': 'finde-deinen-trading-weg',
                'category_slug': 'trading-psychologie',
                'description': 'Entdecke deinen persönlichen Trading-Stil und -Ansatz',
                'icon': '🧭',
                'template_file': 'finde_deinen_trading_weg.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 60,
                'difficulty_level': 'beginner',
                'sort_order': 3
            },
            {
                'title': 'Darwin Investing',
                'slug': 'darwin-investing',
                'category_slug': 'trading-psychologie',
                'description': 'Evolution und Adaption im Trading - Survival of the Fittest',
                'icon': '🧬',
                'template_file': 'darwin_investing.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 75,
                'difficulty_level': 'intermediate',
                'sort_order': 4
            },
            {
                'title': 'Daily Trading Report Card',
                'slug': 'daily-report-card',
                'category_slug': 'trading-psychologie',
                'description': 'Systematische Selbstreflexion für kontinuierliche Verbesserung',
                'icon': '📋',
                'template_file': 'daily_report_card_lernseite.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 45,
                'difficulty_level': 'beginner',
                'sort_order': 5
            },
            # Trading-Grundlagen
            {
                'title': 'Börsencrash März 2025 Analyse',
                'slug': 'boersencrash-maerz-2025',
                'category_slug': 'trading-grundlagen',
                'description': 'Detaillierte Analyse des Börsencrashs vom März 2025 und was wir daraus lernen',
                'icon': '💥',
                'template_file': 'boersencrash_maerz_2025.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 60,
                'difficulty_level': 'intermediate',
                'sort_order': 1
            },
            {
                'title': 'Trading Tools Übersicht',
                'slug': 'trading-tools',
                'category_slug': 'trading-grundlagen',
                'description': 'Sammlung professioneller Trading-Werkzeuge und Kalkulatoren',
                'icon': '🛠️',
                'template_file': 'trading_tools.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 30,
                'difficulty_level': 'beginner',
                'sort_order': 2
            },
            {
                'title': 'Poker vs Trading - Der Vergleich',
                'slug': 'poker-cards-comparison',
                'category_slug': 'trading-grundlagen',
                'description': 'Was Poker und Trading gemeinsam haben und wie du davon profitieren kannst',
                'icon': '🃏',
                'template_file': 'poker-cards-comparison.html',
                'content_type': 'html',
                'required_subscription_levels': ['free'],
                'estimated_duration': 40,
                'difficulty_level': 'beginner',
                'sort_order': 3
            },
            # 🆕 Neu gefundene Module - automatisch in "Neue Module" einsortiert
            {
                'title': 'Better Volume Indicator',
                'slug': 'better-volume-lernseite',
                'category_slug': 'neue-module',
                'description': 'Interaktive Präsentation zum Better Volume Indicator - Verstehe Volumen-Patterns im Detail',
                'icon': '📊',
                'template_file': 'better-volume-lernseite.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 60,
                'difficulty_level': 'intermediate',
                'sort_order': 1
            },
            {
                'title': 'Defining Trend',
                'slug': 'defining-trend',
                'category_slug': 'neue-module',
                'description': 'Die Kunst, Trends richtig zu identifizieren und zu definieren',
                'icon': '📈',
                'template_file': 'defining-trend.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 75,
                'difficulty_level': 'intermediate',
                'sort_order': 2
            },
            {
                'title': 'Risikomanagement',
                'slug': 'risikomanagement',
                'category_slug': 'neue-module',
                'description': 'Umfassender Guide zum professionellen Risikomanagement im Trading',
                'icon': '⚠️',
                'template_file': 'risikomanagement.html',
                'content_type': 'html',
                'required_subscription_levels': ['premium', 'elite'],
                'estimated_duration': 90,
                'difficulty_level': 'intermediate',
                'sort_order': 3
            },
            {
                'title': '99% Noise vs. 0,1% Edge',
                'slug': 'noise-vs-edge',
                'category_slug': 'neue-module',
                'description': 'Die Kunst der Setup-Selektion - Erkenne den Unterschied zwischen Noise und echtem Edge',
                'icon': '🔍',
                'template_file': 'noise-vs-edge.html',
                'content_type': 'html',
                'required_subscription_levels': ['elite'],
                'estimated_duration': 80,
                'difficulty_level': 'advanced',
                'sort_order': 4
            }
            # 🆕 NEUE MODULE HIER HINZUFÜGEN → Automatisch online!
        ]
        
        synced_categories = 0
        synced_modules = 0
        
        # Kategorien synchronisieren
        for cat_data in local_categories:
            existing_cat = ModuleCategory.query.filter_by(slug=cat_data['slug']).first()
            if not existing_cat:
                new_category = ModuleCategory(
                    name=cat_data['name'],
                    slug=cat_data['slug'],
                    icon=cat_data['icon'],
                    description=cat_data['description'],
                    sort_order=cat_data['sort_order']
                )
                db.session.add(new_category)
                synced_categories += 1
                print(f"🆕 Auto-synced new category: {cat_data['name']}")
        
        if synced_categories > 0:
            db.session.commit()
        
        # Module synchronisieren
        for mod_data in local_modules:
            existing_mod = LearningModule.query.filter_by(slug=mod_data['slug']).first()
            if not existing_mod:
                # Kategorie finden
                category = ModuleCategory.query.filter_by(slug=mod_data['category_slug']).first()
                if category:
                    # Subcategory finden oder erstellen
                    subcategory = None
                    if mod_data.get('subcategory_name'):
                        subcategory_slug = mod_data['subcategory_name'].lower().replace(' ', '-').replace('.', '')
                        subcategory = ModuleSubcategory.query.filter_by(
                            category_id=category.id,
                            slug=subcategory_slug
                        ).first()
                        
                        if not subcategory:
                            subcategory = ModuleSubcategory(
                                category_id=category.id,
                                name=mod_data['subcategory_name'],
                                slug=subcategory_slug,
                                icon=mod_data.get('icon', '📄'),
                                sort_order=1
                            )
                            db.session.add(subcategory)
                            db.session.flush()
                    
                    new_module = LearningModule(
                        category_id=category.id,
                        subcategory_id=subcategory.id if subcategory else None,
                        title=mod_data['title'],
                        slug=mod_data['slug'],
                        description=mod_data['description'],
                        icon=mod_data['icon'],
                        template_file=mod_data.get('template_file'),
                        content_type=mod_data.get('content_type', 'html'),
                        is_published=True,
                        required_subscription_levels=mod_data.get('required_subscription_levels', ['premium', 'elite']),
                        estimated_duration=mod_data.get('estimated_duration', 60),
                        difficulty_level=mod_data.get('difficulty_level', 'intermediate'),
                        sort_order=mod_data.get('sort_order', 1)
                    )
                    db.session.add(new_module)
                    synced_modules += 1
                    print(f"🆕 Auto-synced new module: {mod_data['title']}")
        
        if synced_modules > 0:
            db.session.commit()
        
        if synced_categories > 0 or synced_modules > 0:
            print(f"[INFO] Auto-Sync completed: {synced_categories} categories, {synced_modules} modules synced to Railway")
            
    except Exception as e:
        print(f"[ERROR] Auto-sync error: {str(e)}")
        db.session.rollback()

# === ERROR HANDLERS ===

@app.errorhandler(404)
def not_found_error(error):
    return render_template('errors/404.html'), 404

@app.errorhandler(500)
def internal_error(error):
    try:
        db.session.rollback()
    except:
        pass
    return render_template('errors/500.html'), 500

@app.errorhandler(400)
def csrf_error(error):
    """Handler für CSRF-Fehler"""
    flash('Sicherheitsfehler: CSRF-Token ungültig. Bitte versuchen Sie es erneut.', 'error')
    return redirect(request.referrer or url_for('home'))

# === APP STARTEN ===

def migrate_user_table():
    """Fügt fehlende Spalten zur User-Tabelle hinzu (PostgreSQL-kompatibel)"""
    try:
        # Prüfe ob subscription_started_at existiert
        from sqlalchemy import text, inspect
        
        inspector = inspect(db.engine)
        columns = [col['name'] for col in inspector.get_columns('users')]
        
        if 'subscription_started_at' not in columns:
            print("[MIGRATION] Füge subscription_started_at Spalte hinzu...")
            
            # PostgreSQL: JSON-Typ für die Spalte
            db.session.execute(text(
                "ALTER TABLE users ADD COLUMN subscription_started_at JSON DEFAULT '{}'::json"
            ))
            db.session.commit()
            print("[OK] subscription_started_at Spalte hinzugefügt!")
        else:
            print("[INFO] subscription_started_at Spalte existiert bereits")
            
        return True
    except Exception as e:
        print(f"[WARN] Migration übersprungen (evtl. bereits vorhanden): {e}")
        db.session.rollback()
        return True  # Nicht-kritisch, weitermachen

def secure_admin_passwords():
    """SECURITY: Aktualisiert Admin-Passwörter auf sichere Werte"""
    try:
        secure_password = 'Groovy.08'
        admin_usernames = ['admin', 'didi', 'premium', 'test']  # Alle alten Demo-User
        
        for username in admin_usernames:
            user = User.query.filter_by(username=username).first()
            if user:
                # Prüfe ob Passwort noch unsicher ist (gleich wie Username)
                if user.check_password(username):
                    if username in ['admin', 'didi']:
                        # Admin/Didi: Sicheres Passwort setzen
                        user.set_password(secure_password)
                        print(f"[SECURITY] Passwort fuer {username} aktualisiert")
                    else:
                        # Andere Demo-User: Deaktivieren
                        user.is_active = False
                        print(f"[SECURITY] Demo-User {username} deaktiviert")
        
        db.session.commit()
    except Exception as e:
        print(f"[WARN] Admin-Passwort-Update fehlgeschlagen: {e}")
        db.session.rollback()

def init_database():
    """Initialisiert die Database mit allen Tabellen"""
    try:
        # Alle Tabellen erstellen
        db.create_all()
        print("[OK] Database-Tabellen erstellt!")
        
        # ✅ NEUE SPALTEN MIGRIEREN (für bestehende Tabellen)
        migrate_user_table()
        
        # 🔒 SECURITY: Admin-Passwörter auf sichere Werte aktualisieren
        secure_admin_passwords()
        
        # User-Tabelle prüfen
        try:
            user_count = User.query.count()
            print(f"[INFO] Anzahl User in Database: {user_count}")
        except Exception as e:
            print(f"[INFO] User-Tabelle wird erstellt: {e}")
        
        # Demo-Module erstellen (nur beim ersten Mal)
        if not ModuleCategory.query.first():
            init_demo_modules()
            print("[OK] Demo-Module erstellt!")
        
        # Didis Streamlit-Module migrieren (einmalig)
        if not LearningModule.query.filter_by(content_type="streamlit").first():
            migrate_didis_streamlit_modules()
            print("[OK] Streamlit-Module migriert!")
            
        return True
        
    except Exception as e:
        print(f"[ERROR] Database-Initialisierung fehlgeschlagen: {e}")
        return False

# === NEUE KATEGORIE-MANAGEMENT ROUTEN ===

@app.route('/admin/add-category', methods=['POST'])
def admin_add_category():
    """Neue Hauptkategorie hinzufügen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('login'))
    
    try:
        name = request.form.get('name')
        icon = request.form.get('icon', '📊')
        description = request.form.get('description', '')
        sort_order = int(request.form.get('sort_order', 100))
        
        if not name:
            flash('Kategorie-Name ist erforderlich.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Slug generieren
        slug = name.lower().replace(' ', '-').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
        slug = ''.join(c for c in slug if c.isalnum() or c == '-')
        
        # Prüfen ob Slug bereits existiert
        counter = 1
        original_slug = slug
        while ModuleCategory.query.filter_by(slug=slug).first():
            slug = f"{original_slug}-{counter}"
            counter += 1
        
        # Neue Kategorie erstellen
        category = ModuleCategory(
            name=name,
            slug=slug,
            icon=icon,
            description=description,
            sort_order=sort_order,
            is_active=True
        )
        
        db.session.add(category)
        db.session.commit()
        
        flash(f'Kategorie "{name}" wurde erfolgreich erstellt.', 'success')
        return redirect(url_for('admin_modules'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Erstellen der Kategorie: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/add-subcategory', methods=['POST'])
def admin_add_subcategory():
    """Neue Unterkategorie hinzufügen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('login'))
    
    try:
        category_id = int(request.form.get('category_id'))
        name = request.form.get('name')
        icon = request.form.get('icon', '📋')
        sort_order = int(request.form.get('sort_order', 100))
        
        if not name or not category_id:
            flash('Name und Kategorie sind erforderlich.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Prüfen ob Kategorie existiert
        category = ModuleCategory.query.get(category_id)
        if not category:
            flash('Kategorie nicht gefunden.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Slug generieren
        slug = name.lower().replace(' ', '-').replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
        slug = ''.join(c for c in slug if c.isalnum() or c == '-')
        
        # Prüfen ob Slug bereits existiert
        counter = 1
        original_slug = slug
        while ModuleSubcategory.query.filter_by(slug=slug, category_id=category_id).first():
            slug = f"{original_slug}-{counter}"
            counter += 1
        
        # Neue Unterkategorie erstellen
        subcategory = ModuleSubcategory(
            category_id=category_id,
            name=name,
            slug=slug,
            icon=icon,
            sort_order=sort_order,
            is_active=True
        )
        
        db.session.add(subcategory)
        db.session.commit()
        
        flash(f'Unterkategorie "{name}" wurde erfolgreich erstellt.', 'success')
        return redirect(url_for('admin_modules'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Erstellen der Unterkategorie: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/edit-category', methods=['POST'])
def admin_edit_category():
    """Kategorie bearbeiten"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('login'))
    
    try:
        category_id = int(request.form.get('category_id'))
        name = request.form.get('name')
        icon = request.form.get('icon')
        description = request.form.get('description', '')
        sort_order = int(request.form.get('sort_order', 100))
        
        category = ModuleCategory.query.get(category_id)
        if not category:
            flash('Kategorie nicht gefunden.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Update category
        category.name = name
        category.icon = icon
        category.description = description
        category.sort_order = sort_order
        
        db.session.commit()
        
        flash(f'Kategorie "{name}" wurde erfolgreich aktualisiert.', 'success')
        return redirect(url_for('admin_modules'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Aktualisieren der Kategorie: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/edit-subcategory', methods=['POST'])
def admin_edit_subcategory():
    """Unterkategorie bearbeiten"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('login'))
    
    try:
        subcategory_id = int(request.form.get('subcategory_id'))
        category_id = int(request.form.get('category_id'))
        name = request.form.get('name')
        icon = request.form.get('icon')
        sort_order = int(request.form.get('sort_order', 100))
        
        subcategory = ModuleSubcategory.query.get(subcategory_id)
        if not subcategory:
            flash('Unterkategorie nicht gefunden.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Update subcategory
        subcategory.category_id = category_id
        subcategory.name = name
        subcategory.icon = icon
        subcategory.sort_order = sort_order
        
        db.session.commit()
        
        flash(f'Unterkategorie "{name}" wurde erfolgreich aktualisiert.', 'success')
        return redirect(url_for('admin_modules'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Aktualisieren der Unterkategorie: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/get-subcategory/<int:subcategory_id>')
def admin_get_subcategory(subcategory_id):
    """Unterkategorie-Details für Bearbeitung abrufen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    subcategory = ModuleSubcategory.query.get(subcategory_id)
    if not subcategory:
        return jsonify({'success': False, 'error': 'Unterkategorie nicht gefunden'})
    
    return jsonify({
        'success': True,
        'subcategory': {
            'id': subcategory.id,
            'category_id': subcategory.category_id,
            'name': subcategory.name,
            'slug': subcategory.slug,
            'icon': subcategory.icon,
            'sort_order': subcategory.sort_order,
            'is_active': subcategory.is_active
        }
    })

@app.route('/admin/toggle-category-status/<int:category_id>', methods=['POST'])
def admin_toggle_category_status(category_id):
    """Kategorie-Status umschalten"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        category = ModuleCategory.query.get(category_id)
        if not category:
            return jsonify({'success': False, 'error': 'Kategorie nicht gefunden'})
        
        category.is_active = not category.is_active
        db.session.commit()
        
        return jsonify({'success': True, 'is_active': category.is_active})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/toggle-subcategory-status/<int:subcategory_id>', methods=['POST'])
def admin_toggle_subcategory_status(subcategory_id):
    """Unterkategorie-Status umschalten"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        subcategory = ModuleSubcategory.query.get(subcategory_id)
        if not subcategory:
            return jsonify({'success': False, 'error': 'Unterkategorie nicht gefunden'})
        
        subcategory.is_active = not subcategory.is_active
        db.session.commit()
        
        return jsonify({'success': True, 'is_active': subcategory.is_active})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/delete-category/<int:category_id>', methods=['POST', 'DELETE'])
@csrf.exempt  # CSRF-Exemption für AJAX-Requests
def admin_delete_category(category_id):
    """Kategorie löschen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        category = ModuleCategory.query.get(category_id)
        if not category:
            return jsonify({'success': False, 'error': 'Kategorie nicht gefunden'})
        
        # Alle Module in dieser Kategorie auf "nicht zugeordnet" setzen
        modules = LearningModule.query.filter_by(category_id=category_id).all()
        for module in modules:
            module.category_id = None
            module.subcategory_id = None
        
        # Alle Unterkategorien löschen
        subcategories = ModuleSubcategory.query.filter_by(category_id=category_id).all()
        for subcategory in subcategories:
            db.session.delete(subcategory)
        
        # Kategorie löschen
        db.session.delete(category)
        db.session.commit()
        
        return jsonify({'success': True})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/delete-subcategory/<int:subcategory_id>', methods=['POST', 'DELETE'])
@csrf.exempt  # CSRF-Exemption für AJAX-Requests
def admin_delete_subcategory(subcategory_id):
    """Unterkategorie löschen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        subcategory = ModuleSubcategory.query.get(subcategory_id)
        if not subcategory:
            return jsonify({'success': False, 'error': 'Unterkategorie nicht gefunden'})
        
        # Alle Module in dieser Unterkategorie in die Hauptkategorie verschieben
        modules = LearningModule.query.filter_by(subcategory_id=subcategory_id).all()
        for module in modules:
            module.subcategory_id = None
        
        # Unterkategorie löschen
        db.session.delete(subcategory)
        db.session.commit()
        
        return jsonify({'success': True})
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/get-category/<int:category_id>')
def admin_get_category(category_id):
    """Kategorie-Details für Bearbeitung abrufen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    category = ModuleCategory.query.get(category_id)
    if not category:
        return jsonify({'success': False, 'error': 'Kategorie nicht gefunden'})
    
    return jsonify({
        'success': True,
        'category': {
            'id': category.id,
            'name': category.name,
            'slug': category.slug,
            'icon': category.icon,
            'description': category.description,
            'sort_order': category.sort_order,
            'is_active': category.is_active
        }
    })

@app.route('/admin/get-subcategories/<int:category_id>')
def admin_get_subcategories(category_id):
    """Unterkategorien für eine Kategorie abrufen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    subcategories = ModuleSubcategory.query.filter_by(category_id=category_id).order_by(ModuleSubcategory.sort_order).all()
    
    return jsonify({
        'success': True,
        'subcategories': [{
            'id': sub.id,
            'name': sub.name,
            'icon': sub.icon,
            'sort_order': sub.sort_order
        } for sub in subcategories]
    })

@app.route('/admin/change-module-subscription', methods=['POST'])
@csrf.exempt  # CSRF-Exemption für AJAX-Requests
def admin_change_module_subscription():
    """Modul-Subscription-Level ändern"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        data = request.json
        module_id = data.get('module_id')
        subscription_level = data.get('subscription_level')
        
        module = LearningModule.query.get(module_id)
        if not module:
            return jsonify({'success': False, 'error': 'Modul nicht gefunden'})
        
        # Subscription-Level setzen
        # Hierarchie: elite_pro > elite > premium > free
        if subscription_level == 'free':
            module.is_lead_magnet = True
            module.required_subscription_levels = []
        elif subscription_level == 'premium':
            module.is_lead_magnet = False
            module.required_subscription_levels = ['premium']
        elif subscription_level == 'elite':
            module.is_lead_magnet = False
            module.required_subscription_levels = ['elite']
        elif subscription_level == 'elite_pro':
            module.is_lead_magnet = False
            module.required_subscription_levels = ['elite_pro']
        else:
            # Fallback: Premium als Standard
            module.is_lead_magnet = False
            module.required_subscription_levels = ['premium']
        
        db.session.commit()
        
        app.logger.info(f"Module {module.title} subscription changed to {subscription_level} by admin")
        
        return jsonify({'success': True, 'message': f'Subscription auf {subscription_level} geändert'})
        
    except Exception as e:
        db.session.rollback()
        app.logger.error(f"Error changing module subscription: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/update-module-title', methods=['POST'])
@csrf.exempt  # CSRF-Exemption für AJAX-Requests
def admin_update_module_title():
    """Modultitel aktualisieren"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        data = request.json
        module_id = data.get('module_id')
        new_title = data.get('title', '').strip()
        
        if not new_title:
            return jsonify({'success': False, 'error': 'Titel darf nicht leer sein'})
        
        module = LearningModule.query.get(module_id)
        if not module:
            return jsonify({'success': False, 'error': 'Modul nicht gefunden'})
        
        old_title = module.title
        module.title = new_title
        
        db.session.commit()
        
        app.logger.info(f"Module title changed from '{old_title}' to '{new_title}' by admin")
        
        return jsonify({'success': True, 'message': f'Titel auf "{new_title}" geändert', 'new_title': new_title})
        
    except Exception as e:
        db.session.rollback()
        app.logger.error(f"Error updating module title: {e}")
        return jsonify({'success': False, 'error': str(e)})

@app.route('/admin/get-module/<int:module_id>')
def admin_get_module(module_id):
    """Modul-Details für Bearbeitung abrufen"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    module = LearningModule.query.get(module_id)
    if not module:
        return jsonify({'success': False, 'error': 'Modul nicht gefunden'})
    
    return jsonify({
        'success': True,
        'module': {
            'id': module.id,
            'title': module.title,
            'slug': module.slug,
            'icon': module.icon,
            'description': module.description,
            'category_id': module.category_id,
            'subcategory_id': module.subcategory_id,
            'sort_order': module.sort_order,
            'is_published': module.is_published,
            'is_lead_magnet': module.is_lead_magnet
        }
    })

@app.route('/admin/move-module', methods=['POST'])
def admin_move_module():
    """Modul in andere Kategorie/Unterkategorie verschieben"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('login'))
    
    try:
        module_id = int(request.form.get('module_id'))
        category_id = int(request.form.get('category_id'))
        subcategory_id = request.form.get('subcategory_id')
        
        module = LearningModule.query.get(module_id)
        if not module:
            flash('Modul nicht gefunden.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Kategorie prüfen
        category = ModuleCategory.query.get(category_id)
        if not category:
            flash('Kategorie nicht gefunden.', 'error')
            return redirect(url_for('admin_modules'))
        
        # Unterkategorie prüfen (optional)
        if subcategory_id:
            subcategory_id = int(subcategory_id)
            subcategory = ModuleSubcategory.query.get(subcategory_id)
            if not subcategory or subcategory.category_id != category_id:
                flash('Unterkategorie nicht gefunden oder gehört nicht zur ausgewählten Kategorie.', 'error')
                return redirect(url_for('admin_modules'))
        else:
            subcategory_id = None
        
        # Modul verschieben
        module.category_id = category_id
        module.subcategory_id = subcategory_id
        
        db.session.commit()
        
        category_name = category.name
        subcategory_name = f" > {ModuleSubcategory.query.get(subcategory_id).name}" if subcategory_id else ""
        flash(f'Modul "{module.title}" wurde erfolgreich nach "{category_name}{subcategory_name}" verschoben.', 'success')
        return redirect(url_for('admin_modules'))
        
    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Verschieben des Moduls: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/delete-module/<int:module_id>', methods=['POST', 'DELETE'])
@csrf.exempt  # CSRF-Exemption für AJAX-Requests
def admin_delete_module(module_id):
    """Modul permanent löschen"""
    # Admin-Zugriff prüfen
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        module = LearningModule.query.get(module_id)
        if not module:
            return jsonify({'success': False, 'error': 'Modul nicht gefunden'}), 404
        
        module_title = module.title
        module_slug = module.slug
        
        # Template-Datei speichern für spätere Referenz
        template_file = module.template_file
        
        # Erst alle Abhängigkeiten löschen
        try:
            # Module Progress löschen (falls vorhanden)
            progress_count = ModuleProgress.query.filter_by(module_id=module_id).delete()
            print(f"[DELETE] Gelöscht: {progress_count} Progress-Einträge für Modul {module_id}")
            
            # Modul löschen
            db.session.delete(module)
            db.session.commit()
            
            print(f"[DELETE] ✅ Modul erfolgreich gelöscht: {module_title} (ID: {module_id}, Slug: {module_slug})")
            
            return jsonify({
                'success': True, 
                'message': f'Modul "{module_title}" wurde erfolgreich gelöscht.',
                'deleted_module': {
                    'id': module_id,
                    'title': module_title,
                    'slug': module_slug,
                    'template_file': template_file
                }
            })
            
        except Exception as e:
            db.session.rollback()
            print(f"[DELETE] ❌ Fehler beim Löschen: {str(e)}")
            return jsonify({'success': False, 'error': f'Fehler beim Löschen: {str(e)}'}), 500
        
    except Exception as e:
        print(f"[DELETE] ❌ Unbekannter Fehler: {str(e)}")
        return jsonify({'success': False, 'error': f'Unbekannter Fehler: {str(e)}'}), 500

@app.route('/admin/update-module-sort-order', methods=['POST'])
def admin_update_module_sort_order():
    """Einzelnes Modul Sortierungs-Reihenfolge ändern"""
    if not session.get('logged_in') or session.get('user', {}).get('username') not in ['admin', 'didi']:
        return jsonify({'success': False, 'error': 'Admin-Zugriff erforderlich'}), 401
    
    try:
        data = request.json
        module_id = data.get('module_id')
        new_sort_order = data.get('sort_order')
        
        if not module_id or new_sort_order is None:
            return jsonify({'success': False, 'error': 'Modul-ID und Sortierungs-Reihenfolge sind erforderlich'})
        
        module = LearningModule.query.get(module_id)
        if not module:
            return jsonify({'success': False, 'error': 'Modul nicht gefunden'})
        
        # Sortierungs-Reihenfolge aktualisieren
        module.sort_order = int(new_sort_order)
        db.session.commit()
        
        return jsonify({
            'success': True, 
            'message': f'Sortierungs-Reihenfolge für "{module.title}" wurde auf {new_sort_order} geändert.'
        })
        
    except Exception as e:
        db.session.rollback()
        return jsonify({'success': False, 'error': f'Fehler beim Aktualisieren der Sortierung: {str(e)}'})

# === ANALYTICS DASHBOARD ===

@app.route('/admin/analytics-test')
def admin_analytics_test():
    """Einfacher Analytics Test"""
    print("Analytics Test Route aufgerufen!")
    return f"<h1>Analytics Test</h1><p>Session: {session}</p><p>User: {session.get('user', {})}</p>"

@app.route('/admin/analytics')
def admin_analytics():
    """Admin Analytics Dashboard"""
    print(f"Analytics Route aufgerufen - Session: {session}")
    print(f"Logged in: {session.get('logged_in')}")
    print(f"User: {session.get('user', {})}")
    
    # Prüfe ob User eingeloggt und Admin/Didi ist
    user = session.get('user', {})
    if not user or user.get('username') not in ['admin', 'didi']:
        print(f"Analytics Zugriff verweigert - User: {user}")
        flash('Admin-Zugriff erforderlich.', 'error')
        return redirect(url_for('login'))
    
    try:
        # Verwende das lokale VisitorAnalytics-Modell
        from sqlalchemy import func, distinct, cast, Date
        from datetime import datetime, timedelta
        
        # Zeiträume für verschiedene Statistiken
        periods = {
            'today': 1,
            'week': 7,
            'month': 30,
            'quarter': 90
        }
        
        # Grundstatistiken sammeln
        stats = {}
        for period_name, days in periods.items():
            cutoff_date = datetime.utcnow() - timedelta(days=days)
            
            # Unique Visitors
            unique_visitors = db.session.query(
                func.count(distinct(VisitorAnalytics.ip_address))
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).scalar() or 0
            
            # Page Views
            page_views = VisitorAnalytics.query.filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).count()
            
            # Top Pages
            top_pages = db.session.query(
                VisitorAnalytics.page_url,
                VisitorAnalytics.page_title,
                func.count(VisitorAnalytics.id).label('views'),
                func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors')
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).group_by(
                VisitorAnalytics.page_url,
                VisitorAnalytics.page_title
            ).order_by(
                func.count(VisitorAnalytics.id).desc()
            ).limit(5).all()
            
            # Device Stats
            device_stats = db.session.query(
                VisitorAnalytics.device_type,
                func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors'),
                func.count(VisitorAnalytics.id).label('total_views')
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).group_by(
                VisitorAnalytics.device_type
            ).all()
            
            # Referrer Stats
            referrer_stats = db.session.query(
                VisitorAnalytics.referrer,
                func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors'),
                func.count(VisitorAnalytics.id).label('total_visits')
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date,
                VisitorAnalytics.referrer.isnot(None),
                VisitorAnalytics.referrer != ''
            ).group_by(
                VisitorAnalytics.referrer
            ).order_by(
                func.count(VisitorAnalytics.id).desc()
            ).limit(5).all()
            
            stats[period_name] = {
                'unique_visitors': unique_visitors,
                'page_views': page_views,
                'top_pages': top_pages,
                'device_stats': device_stats,
                'referrer_stats': referrer_stats
            }
        
        # Tägliche Statistiken für Charts (letzte 30 Tage)
        cutoff_date = datetime.utcnow() - timedelta(days=30)
        daily_stats = db.session.query(
            cast(VisitorAnalytics.visited_at, Date).label('date'),
            func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors'),
            func.count(VisitorAnalytics.id).label('page_views')
        ).filter(
            VisitorAnalytics.visited_at >= cutoff_date
        ).group_by(
            cast(VisitorAnalytics.visited_at, Date)
        ).order_by(
            cast(VisitorAnalytics.visited_at, Date)
        ).all()
        
        # Chart-Daten für JavaScript vorbereiten
        chart_data = {
            'dates': [stat.date.strftime('%Y-%m-%d') for stat in daily_stats],
            'unique_visitors': [stat.unique_visitors for stat in daily_stats],
            'page_views': [stat.page_views for stat in daily_stats]
        }
        
        return render_template('admin/analytics.html', 
                             stats=stats, 
                             chart_data=chart_data,
                             periods=periods)
        
    except Exception as e:
        flash(f'Fehler beim Laden der Analytics: {str(e)}', 'error')
        return redirect(url_for('admin_modules'))

@app.route('/admin/analytics/api/data')
def admin_analytics_api():
    """API-Endpoint für Analytics-Daten (AJAX)"""
    # Prüfe ob User eingeloggt und Admin/Didi ist  
    user = session.get('user', {})
    if not user or user.get('username') not in ['admin', 'didi']:
        return jsonify({'error': 'Unauthorized'}), 401
    
    try:
        # Verwende das lokale VisitorAnalytics-Modell
        from sqlalchemy import func, distinct, cast, Date
        from datetime import datetime, timedelta
        
        # Parameter aus Request
        days = int(request.args.get('days', 30))
        metric = request.args.get('metric', 'overview')
        cutoff_date = datetime.utcnow() - timedelta(days=days)
        
        if metric == 'overview':
            # Unique Visitors
            unique_visitors = db.session.query(
                func.count(distinct(VisitorAnalytics.ip_address))
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).scalar() or 0
            
            # Page Views
            page_views = VisitorAnalytics.query.filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).count()
            
            # Top Pages
            top_pages_query = db.session.query(
                VisitorAnalytics.page_url,
                VisitorAnalytics.page_title,
                func.count(VisitorAnalytics.id).label('views'),
                func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors')
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).group_by(
                VisitorAnalytics.page_url,
                VisitorAnalytics.page_title
            ).order_by(
                func.count(VisitorAnalytics.id).desc()
            ).limit(10).all()
            
            data = {
                'unique_visitors': unique_visitors,
                'page_views': page_views,
                'top_pages': [
                    {
                        'url': page.page_url,
                        'title': page.page_title,
                        'views': page.views,
                        'unique_visitors': page.unique_visitors
                    } for page in top_pages_query
                ]
            }
        elif metric == 'devices':
            device_stats = db.session.query(
                VisitorAnalytics.device_type,
                func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors'),
                func.count(VisitorAnalytics.id).label('total_views')
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).group_by(
                VisitorAnalytics.device_type
            ).all()
            
            data = {
                'devices': [
                    {
                        'type': stat.device_type,
                        'unique_visitors': stat.unique_visitors,
                        'total_views': stat.total_views
                    } for stat in device_stats
                ]
            }
        elif metric == 'daily':
            daily_stats = db.session.query(
                cast(VisitorAnalytics.visited_at, Date).label('date'),
                func.count(func.distinct(VisitorAnalytics.ip_address)).label('unique_visitors'),
                func.count(VisitorAnalytics.id).label('page_views')
            ).filter(
                VisitorAnalytics.visited_at >= cutoff_date
            ).group_by(
                cast(VisitorAnalytics.visited_at, Date)
            ).order_by(
                cast(VisitorAnalytics.visited_at, Date)
            ).all()
            
            data = {
                'daily_stats': [
                    {
                        'date': stat.date.strftime('%Y-%m-%d'),
                        'unique_visitors': stat.unique_visitors,
                        'page_views': stat.page_views
                    } for stat in daily_stats
                ]
            }
        else:
            return jsonify({'error': 'Invalid metric'}), 400
        
        return jsonify(data)
        
    except Exception as e:
        return jsonify({'error': str(e)}), 500

# === ADMIN: MODUL-FREISCHALTUNG ===

@app.route('/admin/module-unlocks')
@admin_required
def admin_module_unlocks():
    """Admin-Übersicht für Modul-Freischaltungen"""
    try:
        # Stelle sicher dass die Tabelle existiert
        db.create_all()
        
        # Query-Parameter
        user_filter = request.args.get('user_id', '')
        
        # Basis-Query mit Eager Loading
        query = UserModuleUnlock.query.order_by(UserModuleUnlock.unlocked_at.desc())
        
        if user_filter:
            query = query.filter_by(user_id=int(user_filter))
        
        # Letzte 100 Freischaltungen
        recent_unlocks = query.limit(100).all()
        
        # Statistiken
        total_unlocks = UserModuleUnlock.query.count()
        notifications_sent = UserModuleUnlock.query.filter_by(notification_sent=True).count()
        notifications_pending = total_unlocks - notifications_sent
        
        # User mit Freischaltungen
        users_with_unlocks = db.session.query(
            User.id, User.username, User.email, User.subscription_type,
            db.func.count(UserModuleUnlock.id).label('unlock_count')
        ).outerjoin(UserModuleUnlock).group_by(User.id).having(
            db.func.count(UserModuleUnlock.id) > 0
        ).order_by(db.desc('unlock_count')).limit(50).all()
        
        return render_template('admin/module_unlocks.html',
                             recent_unlocks=recent_unlocks,
                             total_unlocks=total_unlocks,
                             notifications_sent=notifications_sent,
                             notifications_pending=notifications_pending,
                             users_with_unlocks=users_with_unlocks,
                             user_filter=user_filter)
                             
    except Exception as e:
        flash(f'Fehler beim Laden der Freischaltungen: {str(e)}', 'error')
        import traceback
        traceback.print_exc()
        return redirect(url_for('home'))


@app.route('/admin/trigger-module-unlock', methods=['POST'])
@admin_required  
def admin_trigger_module_unlock():
    """Löst die Modul-Freischaltung manuell aus"""
    try:
        # Stelle sicher dass die Tabelle existiert
        db.create_all()
        
        from scheduler import trigger_manual_unlock
        trigger_manual_unlock(app)
        flash('✅ Modul-Freischaltung wurde manuell ausgelöst!', 'success')
    except Exception as e:
        flash(f'❌ Fehler bei der Freischaltung: {str(e)}', 'error')
        import traceback
        traceback.print_exc()
    
    return redirect(url_for('admin_module_unlocks'))


@app.route('/admin/user/<int:user_id>/unlocks')
@admin_required
def admin_user_unlocks(user_id):
    """Zeigt alle freigeschalteten Module für einen User"""
    try:
        # Stelle sicher dass die Tabelle existiert
        db.create_all()
        
        user = User.query.get_or_404(user_id)
        
        unlocks = UserModuleUnlock.query.filter_by(user_id=user_id).order_by(
            UserModuleUnlock.unlock_day
        ).all()
        
        # Nächstes Modul berechnen
        subscription_level = user.subscription_type.value
        days_since_start = user.get_days_since_subscription_start(subscription_level)
        
        # Alle Module für dieses Level
        from scheduler import get_modules_for_subscription_level
        all_modules = get_modules_for_subscription_level(subscription_level, db, LearningModule)
        next_module = all_modules[len(unlocks)] if len(unlocks) < len(all_modules) else None
        
        return render_template('admin/user_unlocks.html',
                             user=user,
                             unlocks=unlocks,
                             days_since_start=days_since_start,
                             total_modules=len(all_modules),
                             next_module=next_module)
    except Exception as e:
        flash(f'Fehler: {str(e)}', 'error')
        return redirect(url_for('admin_module_unlocks'))


@app.route('/admin/users')
@admin_required
def admin_users():
    """Admin-Interface für User-Verwaltung"""
    try:
        # Query-Parameter für Suche und Filter
        search = request.args.get('search', '').strip()
        filter_subscription = request.args.get('subscription', '')
        filter_status = request.args.get('status', '')

        # Basis-Query
        query = User.query

        # Suche nach Username oder Email
        if search:
            query = query.filter(
                db.or_(
                    User.username.ilike(f'%{search}%'),
                    User.email.ilike(f'%{search}%'),
                    User.first_name.ilike(f'%{search}%'),
                    User.last_name.ilike(f'%{search}%')
                )
            )

        # Filter nach Subscription
        if filter_subscription:
            try:
                sub_type = SubscriptionType(filter_subscription)
                query = query.filter(User.subscription_type == sub_type)
            except ValueError:
                pass

        # Filter nach Status
        if filter_status == 'active':
            query = query.filter(User.is_active == True)
        elif filter_status == 'inactive':
            query = query.filter(User.is_active == False)

        # Sortierung
        users = query.order_by(User.created_at.desc()).all()

        # Statistiken
        total_users = User.query.count()
        active_users = User.query.filter_by(is_active=True).count()
        subscription_stats = {
            'free': User.query.filter_by(subscription_type=SubscriptionType.FREE).count(),
            'premium': User.query.filter_by(subscription_type=SubscriptionType.PREMIUM).count(),
            'elite': User.query.filter_by(subscription_type=SubscriptionType.ELITE).count(),
            'elite_pro': User.query.filter_by(subscription_type=SubscriptionType.ELITE_PRO).count(),
        }

        # Letzte Audit-Logs
        recent_logs = AdminAuditLog.query.order_by(AdminAuditLog.timestamp.desc()).limit(10).all()

    except Exception as e:
        flash(f'Fehler beim Laden der User: {str(e)}', 'error')
        users = []
        total_users = 0
        active_users = 0
        subscription_stats = {}
        recent_logs = []

    return render_template('admin/users.html',
                         users=users,
                         total_users=total_users,
                         active_users=active_users,
                         subscription_stats=subscription_stats,
                         recent_logs=recent_logs,
                         SubscriptionType=SubscriptionType)

@app.route('/admin/users/add', methods=['POST'])
@admin_required
def admin_add_user():
    """
    Erstellt einen neuen User mit vollständiger Validierung.
    
    Features:
    - Username/Email Validierung
    - Passwort-Stärke-Prüfung
    - Subscription-Start-Datum für tägliche Modul-Freischaltung
    - Audit-Logging
    - Email-Verifizierungs-Option
    """
    try:
        # === FORMULARDATEN EINLESEN ===
        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '').strip()
        first_name = request.form.get('first_name', '').strip()
        last_name = request.form.get('last_name', '').strip()
        subscription_type = request.form.get('subscription_type', 'free')
        send_welcome_email = request.form.get('send_welcome_email') == 'on'
        
        print(f"\n{'='*60}")
        print(f"[ADD USER] Erstelle neuen User: {username}")
        print(f"{'='*60}")

        # === VALIDIERUNG ===
        errors = []
        
        # Pflichtfelder
        if not username:
            errors.append('Username ist erforderlich')
        if not email:
            errors.append('Email ist erforderlich')
        if not password:
            errors.append('Passwort ist erforderlich')
        
        # Username-Format
        if username:
            if len(username) < 3:
                errors.append('Username muss mindestens 3 Zeichen lang sein')
            if len(username) > 50:
                errors.append('Username darf maximal 50 Zeichen lang sein')
            if not username.replace('_', '').replace('-', '').isalnum():
                errors.append('Username darf nur Buchstaben, Zahlen, _ und - enthalten')
        
        # Email-Format
        if email:
            import re
            email_pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
            if not re.match(email_pattern, email):
                errors.append('Ungültiges Email-Format')
        
        # Passwort-Stärke
        if password:
            if len(password) < 8:
                errors.append('Passwort muss mindestens 8 Zeichen lang sein')
            if not any(c.isupper() for c in password):
                errors.append('Passwort muss mindestens einen Großbuchstaben enthalten')
            if not any(c.islower() for c in password):
                errors.append('Passwort muss mindestens einen Kleinbuchstaben enthalten')
            if not any(c.isdigit() for c in password):
                errors.append('Passwort muss mindestens eine Zahl enthalten')
        
        # Duplikat-Prüfung
        if username and User.query.filter_by(username=username).first():
            errors.append(f'Username "{username}" existiert bereits')
        
        if email and User.query.filter_by(email=email).first():
            errors.append(f'Email "{email}" ist bereits registriert')
        
        # Bei Fehlern abbrechen
        if errors:
            for error in errors:
                flash(f'❌ {error}', 'error')
            print(f"[ADD USER] ❌ Validierungsfehler: {errors}")
            return redirect(url_for('admin_users'))

        # === SUBSCRIPTION TYPE VALIDIEREN ===
        try:
            sub_type = SubscriptionType(subscription_type)
        except ValueError:
            sub_type = SubscriptionType.FREE
            print(f"[ADD USER] ⚠️ Ungültiger Subscription-Typ '{subscription_type}', verwende FREE")

        # === USER ERSTELLEN ===
        new_user = User(
            username=username,
            email=email,
            first_name=first_name if first_name else None,
            last_name=last_name if last_name else None,
            subscription_type=sub_type,
            is_active=True,
            email_verified=False,  # Standard: nicht verifiziert
            created_at=datetime.utcnow()
        )
        new_user.set_password(password)
        
        # Subscription-Start-Datum setzen (wichtig für tägliche Modul-Freischaltung!)
        if sub_type != SubscriptionType.FREE:
            new_user.set_subscription_start_date(sub_type.value, datetime.utcnow())
            print(f"[ADD USER] ✓ Subscription-Start-Datum gesetzt für {sub_type.value}")

        db.session.add(new_user)
        db.session.flush()  # ID generieren für Audit-Log

        # === AUDIT-LOG ERSTELLEN ===
        admin_username = session.get('user', {}).get('username', 'unknown')
        audit_log = AdminAuditLog(
            admin_username=admin_username,
            action_type='user_create',
            target_user_id=new_user.id,
            target_username=new_user.username,
            old_value='—',
            new_value=f'{email} | {sub_type.value} | {"Welcome-Email: Ja" if send_welcome_email else "Welcome-Email: Nein"}',
            ip_address=request.remote_addr
        )
        db.session.add(audit_log)
        db.session.commit()

        print(f"[ADD USER] ✅ User {username} erfolgreich erstellt (ID: {new_user.id})")
        print(f"[ADD USER] 📧 Email: {email}")
        print(f"[ADD USER] ⭐ Subscription: {sub_type.value}")
        print(f"{'='*60}\n")
        
        # === WELCOME EMAIL (Optional) ===
        if send_welcome_email:
            try:
                # TODO: Welcome-Email senden
                print(f"[ADD USER] 📨 Welcome-Email würde gesendet werden an: {email}")
                flash(f'✅ User "{username}" erstellt! Welcome-Email wird gesendet...', 'success')
            except Exception as mail_error:
                print(f"[ADD USER] ⚠️ Email-Fehler: {mail_error}")
                flash(f'✅ User "{username}" erstellt! (Email konnte nicht gesendet werden)', 'warning')
        else:
            flash(f'✅ User "{username}" erfolgreich erstellt! (Subscription: {sub_type.value.upper()})', 'success')

    except Exception as e:
        db.session.rollback()
        import traceback
        error_details = traceback.format_exc()
        print(f"\n{'='*60}")
        print(f"[ADD USER] ❌ FEHLER beim Erstellen")
        print(f"[ADD USER] Fehlermeldung: {str(e)}")
        print(f"[ADD USER] Details:\n{error_details}")
        print(f"{'='*60}\n")
        flash(f'❌ Fehler beim Erstellen des Users: {str(e)}', 'error')

    return redirect(url_for('admin_users'))

@app.route('/admin/users/<int:user_id>/subscription', methods=['POST'])
@admin_required
def admin_change_subscription(user_id):
    """Ändert die Subscription eines Users"""
    try:
        user = User.query.get_or_404(user_id)
        new_subscription = request.form.get('subscription')

        if not new_subscription:
            flash('Keine Subscription ausgewählt.', 'error')
            return redirect(url_for('admin_users'))

        try:
            new_sub_type = SubscriptionType(new_subscription)
        except ValueError:
            flash(f'Ungültige Subscription: {new_subscription}', 'error')
            return redirect(url_for('admin_users'))

        # Alte Subscription speichern für Audit-Log
        old_subscription = user.subscription_type.value

        # Subscription ändern
        user.subscription_type = new_sub_type
        user.subscription_updated_at = datetime.utcnow()
        user.subscription_updated_by = session.get('user', {}).get('username')
        
        # Start-Datum für neue Subscription setzen (für tägliche Modul-Freischaltung)
        # Nur setzen wenn noch kein Start-Datum für dieses Level existiert
        if not user.get_subscription_start_date(new_subscription):
            user.set_subscription_start_date(new_subscription, datetime.utcnow())

        # Audit-Log erstellen
        admin_username = session.get('user', {}).get('username', 'unknown')
        audit_log = AdminAuditLog(
            admin_username=admin_username,
            action_type='subscription_change',
            target_user_id=user.id,
            target_username=user.username,
            old_value=old_subscription,
            new_value=new_subscription,
            ip_address=request.remote_addr
        )

        db.session.add(audit_log)
        db.session.commit()

        flash(f'Subscription von {user.username} erfolgreich geändert: {old_subscription} → {new_subscription}', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Ändern der Subscription: {str(e)}', 'error')

    return redirect(url_for('admin_users'))

@app.route('/admin/users/<int:user_id>/toggle-status', methods=['POST'])
@admin_required
def admin_toggle_user_status(user_id):
    """Aktiviert oder deaktiviert einen User"""
    try:
        user = User.query.get_or_404(user_id)

        # Status umkehren
        user.is_active = not user.is_active
        action_type = 'user_activate' if user.is_active else 'user_deactivate'

        # Audit-Log erstellen
        admin_username = session.get('user', {}).get('username', 'unknown')
        audit_log = AdminAuditLog(
            admin_username=admin_username,
            action_type=action_type,
            target_user_id=user.id,
            target_username=user.username,
            old_value='inactive' if user.is_active else 'active',
            new_value='active' if user.is_active else 'inactive',
            ip_address=request.remote_addr
        )

        db.session.add(audit_log)
        db.session.commit()

        status_text = 'aktiviert' if user.is_active else 'deaktiviert'
        flash(f'User {user.username} erfolgreich {status_text}!', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Fehler beim Ändern des Status: {str(e)}', 'error')

    return redirect(url_for('admin_users'))

@app.route('/admin/users/<int:user_id>/delete', methods=['POST'])
@admin_required
def admin_delete_user(user_id):
    """
    Löscht einen User VOLLSTÄNDIG - inklusive ALLER abhängigen Daten.
    
    WICHTIG: Diese Route löscht:
    - UserModuleUnlock (tägliche Modul-Freischaltungen)
    - EmailVerificationToken (Verifizierungs-Tokens)
    - VisitorAnalytics (Besuchs-Analytics)
    - ModuleProgress (Fortschritts-Tracking)
    """
    try:
        # User laden
        user = User.query.get(user_id)
        
        if not user:
            flash(f'User mit ID {user_id} nicht gefunden!', 'error')
            return redirect(url_for('admin_users'))
        
        username = user.username
        user_email = user.email
        user_subscription = user.subscription_type.value
        
        print(f"\n{'='*60}")
        print(f"[DELETE] Starte Löschvorgang für User: {username} (ID: {user_id})")
        print(f"{'='*60}")

        # === SICHERHEITSPRÜFUNGEN ===
        
        # Verhindere, dass Admins sich selbst löschen
        current_username = session.get('user', {}).get('username')
        if user.username == current_username:
            flash('❌ Du kannst dich nicht selbst löschen!', 'error')
            return redirect(url_for('admin_users'))

        # Verhindere, dass Admin-Accounts gelöscht werden
        if user.username in ['admin', 'didi']:
            flash('❌ Admin-Accounts können nicht gelöscht werden!', 'error')
            return redirect(url_for('admin_users'))

        # === ABHÄNGIGE DATEN LÖSCHEN (WICHTIG: In korrekter Reihenfolge!) ===
        deleted_stats = {
            'unlocks': 0,
            'tokens': 0,
            'analytics': 0,
            'progress': 0
        }
        
        # 1. UserModuleUnlock löschen (KRITISCH - hat ForeignKey!)
        try:
            deleted_stats['unlocks'] = UserModuleUnlock.query.filter_by(user_id=user.id).delete()
            print(f"[DELETE] ✓ UserModuleUnlock gelöscht: {deleted_stats['unlocks']}")
        except Exception as e:
            print(f"[DELETE] ⚠️ UserModuleUnlock Fehler (ignoriert): {str(e)}")
        
        # 2. Email-Verification-Tokens löschen (hat ForeignKey!)
        try:
            deleted_stats['tokens'] = EmailVerificationToken.query.filter_by(user_id=user.id).delete()
            print(f"[DELETE] ✓ EmailVerificationToken gelöscht: {deleted_stats['tokens']}")
        except Exception as e:
            print(f"[DELETE] ⚠️ EmailVerificationToken Fehler (ignoriert): {str(e)}")
        
        # 3. VisitorAnalytics löschen (hat ForeignKey - optional für User)
        try:
            deleted_stats['analytics'] = VisitorAnalytics.query.filter_by(user_id=user.id).delete()
            print(f"[DELETE] ✓ VisitorAnalytics gelöscht: {deleted_stats['analytics']}")
        except Exception as e:
            print(f"[DELETE] ⚠️ VisitorAnalytics Fehler (ignoriert): {str(e)}")
        
        # 4. ModuleProgress löschen (verwendet String-ID!)
        try:
            deleted_stats['progress'] = ModuleProgress.query.filter_by(user_id=str(user.id)).delete()
            print(f"[DELETE] ✓ ModuleProgress gelöscht: {deleted_stats['progress']}")
        except Exception as e:
            print(f"[DELETE] ⚠️ ModuleProgress Fehler (ignoriert): {str(e)}")

        # === AUDIT-LOG ERSTELLEN (BEVOR User gelöscht wird!) ===
        admin_username = session.get('user', {}).get('username', 'unknown')
        audit_log = AdminAuditLog(
            admin_username=admin_username,
            action_type='user_delete',
            target_user_id=user.id,
            target_username=username,
            old_value=f'{user_email} | {user_subscription}',
            new_value=f'DELETED (unlocks:{deleted_stats["unlocks"]}, tokens:{deleted_stats["tokens"]}, analytics:{deleted_stats["analytics"]}, progress:{deleted_stats["progress"]})',
            ip_address=request.remote_addr
        )
        db.session.add(audit_log)

        # === USER LÖSCHEN ===
        db.session.delete(user)
        db.session.commit()

        # Erfolgsmeldung mit Details
        print(f"[DELETE] ✅ User {username} erfolgreich gelöscht!")
        print(f"[DELETE] 📊 Statistik:")
        print(f"         - Modul-Freischaltungen: {deleted_stats['unlocks']}")
        print(f"         - Verification-Tokens: {deleted_stats['tokens']}")
        print(f"         - Analytics-Einträge: {deleted_stats['analytics']}")
        print(f"         - Fortschritts-Einträge: {deleted_stats['progress']}")
        print(f"{'='*60}\n")
        
        flash(f'✅ User "{username}" erfolgreich gelöscht! '
              f'(inkl. {deleted_stats["unlocks"]} Freischaltungen, '
              f'{deleted_stats["tokens"]} Tokens, '
              f'{deleted_stats["progress"]} Fortschritt-Einträge)', 'success')

    except Exception as e:
        db.session.rollback()
        import traceback
        error_details = traceback.format_exc()
        print(f"\n{'='*60}")
        print(f"[DELETE] ❌ FEHLER beim Löschen von User {user_id}")
        print(f"[DELETE] Fehlermeldung: {str(e)}")
        print(f"[DELETE] Details:\n{error_details}")
        print(f"{'='*60}\n")
        flash(f'❌ Fehler beim Löschen des Users: {str(e)}', 'error')

    return redirect(url_for('admin_users'))


# === USER ACTIVITY STATISTICS ===

@app.route('/admin/user-activity')
@admin_required
def admin_user_activity():
    """
    User-Aktivitäts-Statistik Dashboard
    
    Zeigt an:
    - Welcher User welches Modul angeschaut hat
    - Wie oft Module angeschaut wurden
    - Letzte Anmeldung der User
    - Zeitliche Übersicht der Aktivität
    """
    from sqlalchemy import func, distinct, desc
    from datetime import datetime, timedelta
    
    try:
        # Zeitraum-Filter
        days = int(request.args.get('days', 30))
        cutoff_date = datetime.utcnow() - timedelta(days=days)
        
        # === USER-ÜBERSICHT MIT AKTIVITÄTS-STATISTIKEN ===
        users = User.query.filter(User.username.notin_(['admin', 'didi'])).order_by(User.last_login.desc().nullslast()).all()
        
        user_stats = []
        for user in users:
            # Seitenaufrufe des Users
            page_views = VisitorAnalytics.query.filter(
                VisitorAnalytics.user_id == user.id,
                VisitorAnalytics.visited_at >= cutoff_date
            ).count()
            
            # Module angeschaut (unique)
            module_pages = VisitorAnalytics.query.filter(
                VisitorAnalytics.user_id == user.id,
                VisitorAnalytics.visited_at >= cutoff_date,
                VisitorAnalytics.page_url.like('%/module/%')
            ).count()
            
            # Letzter Besuch
            last_visit = VisitorAnalytics.query.filter(
                VisitorAnalytics.user_id == user.id
            ).order_by(VisitorAnalytics.visited_at.desc()).first()
            
            # Fortschritt-Einträge
            progress_count = ModuleProgress.query.filter(
                ModuleProgress.user_id == str(user.id)
            ).count()
            
            user_stats.append({
                'user': user,
                'page_views': page_views,
                'module_views': module_pages,
                'last_visit': last_visit.visited_at if last_visit else None,
                'progress_count': progress_count
            })
        
        # Sortieren nach Aktivität (absteigend)
        user_stats.sort(key=lambda x: x['page_views'], reverse=True)
        
        # === TOP MODULE (am häufigsten angeschaut) ===
        top_modules = db.session.query(
            VisitorAnalytics.page_url,
            func.count(VisitorAnalytics.id).label('views'),
            func.count(distinct(VisitorAnalytics.user_id)).label('unique_users')
        ).filter(
            VisitorAnalytics.visited_at >= cutoff_date,
            VisitorAnalytics.page_url.like('%/module/%'),
            VisitorAnalytics.user_id.isnot(None)
        ).group_by(
            VisitorAnalytics.page_url
        ).order_by(
            func.count(VisitorAnalytics.id).desc()
        ).limit(15).all()
        
        # Modul-Namen extrahieren
        top_modules_with_names = []
        for module_url, views, unique_users in top_modules:
            # Versuche Modul-Slug aus URL zu extrahieren
            slug = module_url.split('/module/')[-1].split('?')[0].strip('/')
            module = LearningModule.query.filter_by(slug=slug).first()
            module_name = module.title if module else slug
            
            top_modules_with_names.append({
                'url': module_url,
                'name': module_name,
                'views': views,
                'unique_users': unique_users
            })
        
        # === GESAMT-STATISTIKEN ===
        total_page_views = VisitorAnalytics.query.filter(
            VisitorAnalytics.visited_at >= cutoff_date,
            VisitorAnalytics.user_id.isnot(None)
        ).count()
        
        active_users_count = db.session.query(
            func.count(distinct(VisitorAnalytics.user_id))
        ).filter(
            VisitorAnalytics.visited_at >= cutoff_date,
            VisitorAnalytics.user_id.isnot(None)
        ).scalar() or 0
        
        # Tägliche Aktivität für Chart
        daily_activity = db.session.query(
            func.date(VisitorAnalytics.visited_at).label('date'),
            func.count(VisitorAnalytics.id).label('views'),
            func.count(distinct(VisitorAnalytics.user_id)).label('users')
        ).filter(
            VisitorAnalytics.visited_at >= cutoff_date,
            VisitorAnalytics.user_id.isnot(None)
        ).group_by(
            func.date(VisitorAnalytics.visited_at)
        ).order_by(
            func.date(VisitorAnalytics.visited_at)
        ).all()
        
        return render_template('admin/user_activity.html',
                             user_stats=user_stats,
                             top_modules=top_modules_with_names,
                             total_page_views=total_page_views,
                             active_users_count=active_users_count,
                             daily_activity=daily_activity,
                             days=days,
                             cutoff_date=cutoff_date)
        
    except Exception as e:
        import traceback
        traceback.print_exc()
        flash(f'Fehler beim Laden der Statistiken: {str(e)}', 'error')
        return redirect(url_for('admin_users'))


@app.route('/admin/user-activity/<int:user_id>')
@admin_required
def admin_user_activity_detail(user_id):
    """
    Detaillierte Aktivitäts-Ansicht für einen einzelnen User
    
    Zeigt:
    - Alle besuchten Seiten
    - Modul-Fortschritte
    - Zeitliche Aktivitäts-Übersicht
    """
    from sqlalchemy import func, desc
    from datetime import datetime, timedelta
    
    try:
        user = User.query.get_or_404(user_id)
        days = int(request.args.get('days', 90))
        cutoff_date = datetime.utcnow() - timedelta(days=days)
        
        # Alle Seitenbesuche des Users
        all_visits = VisitorAnalytics.query.filter(
            VisitorAnalytics.user_id == user.id,
            VisitorAnalytics.visited_at >= cutoff_date
        ).order_by(VisitorAnalytics.visited_at.desc()).limit(200).all()
        
        # Module-Besuche gruppiert
        module_visits = db.session.query(
            VisitorAnalytics.page_url,
            func.count(VisitorAnalytics.id).label('views'),
            func.max(VisitorAnalytics.visited_at).label('last_visit'),
            func.min(VisitorAnalytics.visited_at).label('first_visit')
        ).filter(
            VisitorAnalytics.user_id == user.id,
            VisitorAnalytics.visited_at >= cutoff_date,
            VisitorAnalytics.page_url.like('%/module/%')
        ).group_by(
            VisitorAnalytics.page_url
        ).order_by(
            func.count(VisitorAnalytics.id).desc()
        ).all()
        
        # Modul-Namen hinzufügen
        module_visits_with_names = []
        for url, views, last_visit, first_visit in module_visits:
            slug = url.split('/module/')[-1].split('?')[0].strip('/')
            module = LearningModule.query.filter_by(slug=slug).first()
            module_visits_with_names.append({
                'url': url,
                'name': module.title if module else slug,
                'views': views,
                'last_visit': last_visit,
                'first_visit': first_visit
            })
        
        # Modul-Fortschritte
        progress_entries = ModuleProgress.query.filter(
            ModuleProgress.user_id == str(user.id)
        ).order_by(ModuleProgress.last_accessed.desc()).all()
        
        # Fortschritte mit Modul-Namen
        progress_with_names = []
        for progress in progress_entries:
            module = LearningModule.query.get(progress.module_id)
            progress_with_names.append({
                'progress': progress,
                'module_name': module.title if module else f'Modul #{progress.module_id}'
            })
        
        # Aktivität pro Tag
        daily_activity = db.session.query(
            func.date(VisitorAnalytics.visited_at).label('date'),
            func.count(VisitorAnalytics.id).label('views')
        ).filter(
            VisitorAnalytics.user_id == user.id,
            VisitorAnalytics.visited_at >= cutoff_date
        ).group_by(
            func.date(VisitorAnalytics.visited_at)
        ).order_by(
            func.date(VisitorAnalytics.visited_at).desc()
        ).limit(30).all()
        
        # Gesamt-Statistiken
        total_visits = VisitorAnalytics.query.filter(
            VisitorAnalytics.user_id == user.id
        ).count()
        
        total_module_visits = VisitorAnalytics.query.filter(
            VisitorAnalytics.user_id == user.id,
            VisitorAnalytics.page_url.like('%/module/%')
        ).count()
        
        return render_template('admin/user_activity_detail.html',
                             user=user,
                             all_visits=all_visits,
                             module_visits=module_visits_with_names,
                             progress_entries=progress_with_names,
                             daily_activity=daily_activity,
                             total_visits=total_visits,
                             total_module_visits=total_module_visits,
                             days=days)
        
    except Exception as e:
        import traceback
        traceback.print_exc()
        flash(f'Fehler beim Laden der User-Details: {str(e)}', 'error')
        return redirect(url_for('admin_user_activity'))


if __name__ == '__main__':
    with app.app_context():
        # Module-Sync beim Start (verhindert dass bei jedem Request läuft!)
        print("[STARTUP] Führe einmaligen Module-Sync aus...")
        init_modules_on_startup()
        
        # Database initialisieren
        db_success = init_database()
        
        if not db_success:
            print("[WARNING] App startet trotz Database-Problemen...")
        
        # Volumen-Analyse Modul initialisieren
        try:
            from init_volume_module import init_volume_module
            init_volume_module()
            print("[INFO] Volumen-Analyse Modul initialisiert")
        except Exception as e:
            print(f"[WARNING] Volumen-Modul-Init fehlgeschlagen: {e}")
    
    # === SCHEDULER FÜR TÄGLICHE MODUL-FREISCHALTUNG ===
    try:
        from scheduler import init_scheduler
        init_scheduler(app)
        print("[INFO] 🕐 APScheduler initialisiert - Tägliche Modul-Freischaltung aktiv")
    except Exception as e:
        print(f"[WARNING] Scheduler-Init fehlgeschlagen: {e}")
        import traceback
        traceback.print_exc()
    
    print("[START] Didis Premium Trading Academy mit Menüsystem startet...")
    print("[INFO] Öffne Browser: http://localhost:5000")
    print("[INFO] Features: Menüsystem, Lead-Magnete, Admin-Panel, Tägliche Modul-Freischaltung")
    print("[INFO] Login-Accounts:")
    print("   - admin/Groovy.08 (Elite Access + Admin)")
    print("   - didi/Groovy.08 (Elite Access + Admin)")
    print("   - Registrierte User: Login ueber Datenbank")
    print("[INFO] Admin-Panel: http://localhost:5000/admin/modules")
    print("[INFO] Zum Beenden: Ctrl+C")

    # 3. DEBUG-Mode absichern (NIEMALS debug=True in Production!)
    flask_debug = os.environ.get('FLASK_DEBUG', 'False').lower() in ['true', '1', 'yes']

    if flask_env == 'production' and flask_debug:
        print("❌ FEHLER: DEBUG-Mode ist in Production aktiviert!")
        print("❌ Dies ist ein kritisches Sicherheitsrisiko!")
        print("❌ Setzen Sie FLASK_DEBUG=False in Production")
        flask_debug = False  # Force disable in production

    if flask_debug:
        print("⚠️  DEBUG-Mode aktiviert (nur für Development!)")

    app.run(debug=flask_debug, host='0.0.0.0', port=5000)