import os, sqlite3

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
DB_PATH = os.path.join(BASE_DIR, 'users.db')

def run_migration():
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        # Drop unique index if it exists
        cur.execute('DROP INDEX IF EXISTS ix_interview_sessions_user_id;')
        conn.commit()
        print('Unique index ix_interview_sessions_user_id dropped (if existed).')
    finally:
        conn.close()

if __name__ == '__main__':
    run_migration()
