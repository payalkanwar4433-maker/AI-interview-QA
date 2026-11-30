import os
from sqlalchemy import create_engine, text

# Path to SQLite DB
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
DB_PATH = os.path.join(BASE_DIR, 'users.db')
engine = create_engine(f'sqlite:///{DB_PATH}', connect_args={"check_same_thread": False})

def run_migration():
    with engine.begin() as conn:
        # Drop the unique index that enforces a single session per user
        conn.execute(text('DROP INDEX IF EXISTS ix_interview_sessions_user_id'))
        print('Unique index ix_interview_sessions_user_id dropped (if it existed).')

if __name__ == '__main__':
    run_migration()
