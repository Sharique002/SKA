"""
Main Flask application for SKA backend
"""
import os
import sys
import sqlite3
from flask import Flask, jsonify
from flask_cors import CORS

# Add backend directory to path for proper imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Import routes
from routes.upload import upload_bp
from routes.query import query_bp
from routes.admin import admin_bp

# Initialize Flask app
app = Flask(__name__)
CORS(app, resources={r"/api/*": {"origins": "*", "send_wildcard": True, "max_age": 3600}})

# Configuration
app.config['UPLOAD_FOLDER'] = os.getenv('UPLOAD_FOLDER', 'uploads')
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100MB max file size
app.config['DATABASE'] = os.getenv('DATABASE_PATH', 'db/metadata.db')
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 0
app.config['TIMEOUT'] = 300  # 5 minutes timeout
app.config['MAX_CONTENT_PATH'] = None  # Allow large uploads

# Ensure necessary directories exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
db_dir = os.path.dirname(app.config['DATABASE'])
if db_dir:
    os.makedirs(db_dir, exist_ok=True)

print("[INFO] Flask app initialized")
print(f"[INFO] Upload folder: {os.path.abspath(app.config['UPLOAD_FOLDER'])}")
print(f"[INFO] Database: {os.path.abspath(app.config['DATABASE'])}")


def init_database():
    """Initialize the SQLite database with required tables"""
    conn = sqlite3.connect(app.config['DATABASE'])
    cursor = conn.cursor()

    # Create documents table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS documents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            filename TEXT NOT NULL,
            file_type TEXT NOT NULL,
            upload_date TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            file_size INTEGER NOT NULL,
            num_chunks INTEGER DEFAULT 0,
            status TEXT DEFAULT 'processing',
            file_path TEXT
        )
    ''')

    # Create chunks table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS chunks (
            chunk_id TEXT PRIMARY KEY,
            document_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            metadata TEXT,
            embedding BLOB,
            embedding_backend TEXT,
            embedding_dim INTEGER,
            FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE
        )
    ''')

    # Add embedding columns to existing chunks table if they don't exist
    try:
        cursor.execute('PRAGMA table_info(chunks)')
        columns = [row[1] for row in cursor.fetchall()]

        def ensure_column(name, ddl):
            if name in columns:
                return
            try:
                cursor.execute(ddl)
                print(f"[INFO] Added {name} column to chunks table")
            except sqlite3.OperationalError as e:
                if 'duplicate column name' not in str(e).lower():
                    raise

        ensure_column('embedding', 'ALTER TABLE chunks ADD COLUMN embedding BLOB')
        ensure_column('embedding_backend', 'ALTER TABLE chunks ADD COLUMN embedding_backend TEXT')
        ensure_column('embedding_dim', 'ALTER TABLE chunks ADD COLUMN embedding_dim INTEGER')
    except Exception as e:
        print(f"[WARN] Could not update chunks table: {e}")

    conn.commit()
    conn.close()
    print("[INFO] Database initialized")


# Initialize database and vector index on startup
with app.app_context():
    init_database()
    try:
        from services.embeddings import get_embedding_dimension
        from services.vectordb import initialize_index
        initialize_index(app.config['DATABASE'], get_embedding_dimension())
    except Exception as e:
        print(f"[WARN] Could not initialize vector index on startup: {e}")


# Register blueprints
app.register_blueprint(upload_bp, url_prefix='/api/upload')
app.register_blueprint(query_bp, url_prefix='/api/query')
app.register_blueprint(admin_bp, url_prefix='/api/admin')

print("[INFO] Blueprints registered")


@app.errorhandler(413)
def handle_file_too_large(_error):
    """Return JSON when uploaded file exceeds MAX_CONTENT_LENGTH."""
    return jsonify({
        'success': False,
        'message': 'File too large. Maximum allowed file size is 100 MB.'
    }), 413


@app.route('/')
def home():
    """Health check endpoint"""
    return jsonify({
        'status': 'running',
        'service': 'SKA Backend',
        'version': '1.0.0'
    })


@app.route('/api/health')
def health():
    """Detailed health check"""
    db_status = 'disconnected'
    try:
        conn = sqlite3.connect(app.config['DATABASE'])
        conn.execute('SELECT 1')
        conn.close()
        db_status = 'connected'
    except Exception as e:
        db_status = f'error: {e}'

    vector_stats = {'total_vectors': 0, 'dimension': 0, 'index_type': 'Not initialized'}
    try:
        from services.vectordb import get_vector_db_stats
        vector_stats = get_vector_db_stats(app.config['DATABASE'])
    except Exception as e:
        print(f"[WARN] Health check vector stats error: {e}")

    from services.embeddings import get_embedding_backend
    status_code = 200 if db_status == 'connected' else 500
    return jsonify({
        'status': 'healthy' if db_status == 'connected' else 'unhealthy',
        'database': db_status,
        'upload_folder': os.path.exists(app.config['UPLOAD_FOLDER']),
        'embedding_backend': get_embedding_backend(),
        'vector_db': vector_stats
    }), status_code


if __name__ == '__main__':
    port = int(os.getenv('PORT', 5000))
    debug = os.getenv('FLASK_DEBUG', 'False') == 'True'
    print(f"[INFO] Starting SKA Backend server on port {port}...")
    app.run(debug=debug, host='0.0.0.0', port=port)

