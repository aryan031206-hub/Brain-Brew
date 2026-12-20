"""
BrainBrew Main Application
--------------------------
Production-deployed Full-Stack Quiz & Multiplayer Battle Platform.
"""

import os
import secrets
from flask import Flask, render_template, request, session, abort, url_for
from werkzeug.security import generate_password_hash

from database import get_db_connection
from services import sync_all_user_xp
from state import active_battles

from blueprints.admin import admin_bp
from blueprints.auth import auth_bp
from blueprints.battle import battle_bp
from blueprints.quiz import quiz_bp
from blueprints.repair import repair_bp
from blueprints.user import user_bp

# Initialize Flask application
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'brainbrew_edu_key')
app.config['UPLOAD_FOLDER'] = 'static/uploads'


def init_db():
    """
    Checks if database tables and indexes exist; creates or upgrades them.
    Ensures default admin account and schema consistency.
    """
    conn = get_db_connection()

    # 1. Users Table
    conn.execute('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, 
        email TEXT UNIQUE NOT NULL, 
        password TEXT NOT NULL,
        role TEXT DEFAULT 'student',
        profile_pic TEXT DEFAULT 'default.png',
        streak INTEGER DEFAULT 0,
        last_login TEXT,
        xp_total INTEGER DEFAULT 0
    )''')

    # Migration: Ensure xp_total column exists if table was previously created without it
    user_cols = [r['name'] for r in conn.execute('PRAGMA table_info(users)').fetchall()]
    if 'xp_total' not in user_cols:
        conn.execute('ALTER TABLE users ADD COLUMN xp_total INTEGER DEFAULT 0')

    # 2. Questions Table
    conn.execute('''CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_text TEXT NOT NULL, 
        option_a TEXT NOT NULL, 
        option_b TEXT NOT NULL, 
        option_c TEXT NOT NULL, 
        option_d TEXT NOT NULL, 
        correct_option TEXT NOT NULL,
        category TEXT DEFAULT 'General', 
        difficulty TEXT DEFAULT 'Medium',
        image_file TEXT, 
        explanation TEXT
    )''')

    # 3. Results Table
    conn.execute('''CREATE TABLE IF NOT EXISTS results (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER, 
        score INTEGER, 
        total_questions INTEGER,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        details TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id)
    )''')

    # 4. Challenges Table
    conn.execute('''CREATE TABLE IF NOT EXISTS challenges (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL, 
        creator_id INTEGER, 
        question_ids TEXT NOT NULL
    )''')

    # 5. Flashcard Progress
    conn.execute('''CREATE TABLE IF NOT EXISTS flashcard_progress (
        user_id INTEGER, 
        question_id INTEGER, 
        status TEXT,
        PRIMARY KEY(user_id, question_id)
    )''')

    # 6. Reports Table
    conn.execute('''CREATE TABLE IF NOT EXISTS reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        question_id INTEGER, 
        user_id INTEGER, 
        reason TEXT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(question_id) REFERENCES questions(id)
    )''')

    # 7. Bookmarks Table
    conn.execute('''CREATE TABLE IF NOT EXISTS bookmarks (
        user_id INTEGER, 
        question_id INTEGER,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(user_id, question_id),
        FOREIGN KEY(user_id) REFERENCES users(id),
        FOREIGN KEY(question_id) REFERENCES questions(id)
    )''')

    # 8. Mistakes Table
    conn.execute('''CREATE TABLE IF NOT EXISTS mistakes (
        user_id INTEGER NOT NULL,
        question_id INTEGER NOT NULL,
        first_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
        last_seen DATETIME DEFAULT CURRENT_TIMESTAMP,
        fixed_at DATETIME,
        fixed_date TEXT,
        updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(user_id, question_id),
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY(question_id) REFERENCES questions(id) ON DELETE CASCADE
    )''')

    # 9. Audit Log Table
    conn.execute('''CREATE TABLE IF NOT EXISTS audit_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_user_id INTEGER,
        action TEXT NOT NULL,
        details TEXT,
        timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(actor_user_id) REFERENCES users(id) ON DELETE SET NULL
    )''')

    # Performance & Lookup Indexes
    conn.execute('CREATE INDEX IF NOT EXISTS idx_results_user_id ON results(user_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_results_timestamp ON results(timestamp)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_flashcard_progress_user ON flashcard_progress(user_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_bookmarks_user ON bookmarks(user_id)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_mistakes_user_fixed ON mistakes(user_id, fixed_at)')
    conn.execute('CREATE INDEX IF NOT EXISTS idx_questions_category ON questions(category)')

    # Default Admin Account
    admin = conn.execute('SELECT * FROM users WHERE role = "admin"').fetchone()
    if not admin:
        pw = generate_password_hash('admin123', method='pbkdf2:sha256')
        conn.execute('INSERT INTO users (name, email, password, role, xp_total) VALUES (?, ?, ?, ?, 0)',
                     ('System Admin', 'admin@brainbrew.com', pw, 'admin'))
        print("[OK] Admin Account Created (Email: admin@brainbrew.com, Pass: admin123)")

    sync_all_user_xp(conn)
    conn.commit()
    conn.close()
    print("[OK] Database Ready!")


@app.before_request
def csrf_protect():
    """Ensures session has a CSRF token and validates state-changing requests for logged-in users."""
    if '_csrf_token' not in session:
        session['_csrf_token'] = secrets.token_hex(16)

    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
        if 'user_id' in session:
            token = request.form.get('_csrf_token') or request.headers.get('X-CSRFToken')
            if not token and request.is_json and isinstance(request.json, dict):
                token = request.json.get('_csrf_token')
            if not token or token != session.get('_csrf_token'):
                abort(400)


@app.context_processor
def inject_context():
    """Provides CSRF token to all templates."""
    return dict(csrf_token=session.get('_csrf_token', ''))


@app.template_filter('avatar')
def avatar_filter(filename, name='User'):
    """Template filter to render custom avatar or UI Avatars fallback."""
    fallback = f"https://ui-avatars.com/api/?name={name}&background=6366f1&color=fff&size=128&bold=true"
    if not filename or filename == 'None' or filename == 'default.png':
        return fallback
    try:
        file_path = os.path.join(app.root_path, 'static', 'uploads', filename)
        if not os.path.exists(file_path):
            return fallback
    except Exception:
        return fallback
    return url_for('static', filename='uploads/' + filename)


@app.errorhandler(400)
def bad_request(e):
    return render_template('400.html'), 400


@app.errorhandler(404)
def page_not_found(e):
    return render_template('404.html'), 404


@app.errorhandler(500)
def internal_error(e):
    return render_template('500.html'), 500


# Register Modular Blueprints
app.register_blueprint(auth_bp)
app.register_blueprint(user_bp)
app.register_blueprint(quiz_bp)
app.register_blueprint(battle_bp)
app.register_blueprint(repair_bp)
app.register_blueprint(admin_bp)

# Alias blueprint endpoints so url_for('dashboard') and url_for('user.dashboard') both resolve cleanly
for rule in list(app.url_map.iter_rules()):
    if '.' in rule.endpoint:
        short = rule.endpoint.split('.', 1)[1]
        if short not in app.view_functions:
            app.view_functions[short] = app.view_functions[rule.endpoint]
            new_rule = rule.empty()
            new_rule.endpoint = short
            app.url_map.add(new_rule)


if __name__ == '__main__':
    db_file = os.environ.get('QUIZ_DB_PATH', 'quiz.db')
    init_db()

    upload_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static', 'uploads')
    os.makedirs(upload_dir, exist_ok=True)

    print("[*] Starting BrainBrew on http://127.0.0.1:5000")
    app.run(host='127.0.0.1', port=5000, debug=True)
