
import os
import sqlite3
import shutil

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "users.db")
BACKUP_PATH = os.path.join(BASE_DIR, "users_backup.db")


def migrate():
    if not os.path.exists(DB_PATH):
        print("Database not found!")
        return

    # Create database backup
    shutil.copy2(DB_PATH, BACKUP_PATH)
    print("Database backup created.")

    conn = sqlite3.connect(DB_PATH)

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN TRANSACTION")

        conn.execute("""
            CREATE TABLE interview_sessions_new (
                id INTEGER NOT NULL PRIMARY KEY,
                user_id INTEGER NOT NULL,
                difficulty VARCHAR NOT NULL,
                interview_type VARCHAR NOT NULL,
                questions_json JSON NOT NULL,
                options_json JSON NOT NULL,
                answers_json JSON NOT NULL,
                user_answers_json JSON NOT NULL,
                created_at DATETIME NOT NULL,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)

        conn.execute("""
            INSERT INTO interview_sessions_new (
                id, user_id, difficulty, interview_type,
                questions_json, options_json, answers_json,
                user_answers_json, created_at
            )
            SELECT
                id, user_id, difficulty, interview_type,
                questions_json, options_json, answers_json,
                user_answers_json, created_at
            FROM interview_sessions
        """)

        conn.execute("DROP TABLE interview_sessions")

        conn.execute("""
            ALTER TABLE interview_sessions_new
            RENAME TO interview_sessions
        """)

        conn.execute("""
            CREATE INDEX ix_interview_sessions_user_id
            ON interview_sessions(user_id)
        """)

        conn.commit()

        conn.execute("PRAGMA foreign_keys = ON")

        # Verify foreign keys
        errors = conn.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if errors:
            raise Exception(f"Foreign key errors: {errors}")

        print("Migration completed successfully!")
        print("Multiple interviews per user are now allowed.")

    except Exception as e:
        conn.rollback()
        print("Migration failed:", e)

    finally:
        conn.close()


if __name__ == "__main__":
    migrate()
