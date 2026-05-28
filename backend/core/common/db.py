import os
import re
import sqlite3
import pandas as pd
from contextlib import contextmanager

from config import DATABASE_DIR, NORMAL_MOLD_DIR, TAPER_MOLD_DIR, TP_MOLD_DIR, USER_DB


def _validate_table_name(name):
    """Validate table name to prevent SQL injection."""
    if not re.match(r'^[A-Za-z0-9_\u4e00-\u9fff-]+$', name):
        raise ValueError(f"Invalid table name: {name}")
    return name


@contextmanager
def get_connection(db_path):
    """Context manager for database connections."""
    conn = sqlite3.connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


class UserDB:
    """Unified user database operations."""

    def __init__(self):
        os.makedirs(os.path.dirname(USER_DB), exist_ok=True)
        db_exists = os.path.exists(USER_DB)
        with get_connection(USER_DB) as conn:
            if not db_exists:
                # Create new table with timestamps
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS user (
                        id INTEGER PRIMARY KEY,
                        name TEXT NOT NULL,
                        password TEXT NOT NULL,
                        license TEXT NOT NULL,
                        authority TEXT NOT NULL DEFAULT 'user',
                        workrole TEXT NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                # Create default admin user
                conn.execute("""
                    INSERT INTO user (id, name, password, license, authority, workrole)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (10000, 'admin', 'Admin@2027', 'Admin2027LicenseKey!', 'admin', 'ALL'))
                conn.commit()
                print('用户数据库创建成功，默认管理员: admin / Admin@2027')
            else:
                # Migrate existing DB: add columns if missing
                cursor = conn.cursor()
                cursor.execute("PRAGMA table_info(user)")
                columns = [row[1] for row in cursor.fetchall()]
                if 'created_at' not in columns:
                    conn.execute("ALTER TABLE user ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
                if 'updated_at' not in columns:
                    conn.execute("ALTER TABLE user ADD COLUMN updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
                conn.commit()

    def query_user(self, user_id, password):
        """Authenticate user by numeric id or name. Returns (success, data_or_message)."""
        with get_connection(USER_DB) as conn:
            cursor = conn.cursor()
            row = None
            try:
                uid = int(user_id)
                cursor.execute("SELECT * FROM user WHERE id = ?", (uid,))
                row = cursor.fetchone()
            except (TypeError, ValueError):
                row = None
            if not row:
                cursor.execute("SELECT * FROM user WHERE name = ?", (str(user_id),))
                row = cursor.fetchone()
            if not row:
                return False, '用户不存在'
            if password != row[2]:
                return False, '密码错误'
            return True, {
                'id': row[0],
                'name': row[1],
                'license': row[3],
                'authority': row[4],
                'workrole': row[5],
                'created_at': row[6] if len(row) > 6 else None,
                'updated_at': row[7] if len(row) > 7 else None
            }

    def register_user(self, data):
        """Register a new user. Returns (success, message)."""
        with get_connection(USER_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM user WHERE id = ?", (int(data['id']),))
            if cursor.fetchone():
                return False, '用户已存在'
            cursor.execute(
                "INSERT INTO user (id, name, password, license, authority, workrole) VALUES (?, ?, ?, ?, ?, ?)",
                (int(data['id']), data['name'], data['password'],
                 data['license'], data.get('authority', 'user'), data['workrole'])
            )
            conn.commit()
            return True, '用户注册成功'

    def query_all_users(self):
        """Get all users."""
        with get_connection(USER_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, name, password, license, authority, workrole, created_at, updated_at FROM user")
            rows = cursor.fetchall()
            if not rows:
                return False, '没有用户'
            return True, [
                {'id': r[0], 'name': r[1], 'password': r[2],
                 'license': r[3], 'authority': r[4], 'workrole': r[5],
                 'created_at': r[6], 'updated_at': r[7]}
                for r in rows
            ]

    def delete_user(self, user_id):
        """Delete a user by ID."""
        with get_connection(USER_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM user WHERE id = ?", (int(user_id),))
            if not cursor.fetchone():
                return False, '用户不存在'
            cursor.execute("DELETE FROM user WHERE id = ?", (int(user_id),))
            conn.commit()
            return True, '用户删除成功'

    def update_user(self, data):
        """Update user information."""
        user_id = int(data['id'])
        with get_connection(USER_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM user WHERE id = ?", (user_id,))
            if not cursor.fetchone():
                return False, '用户不存在'
            fields = []
            values = []
            for key, value in data.items():
                if key != 'id':
                    fields.append(f"{key} = ?")
                    values.append(value)
            values.append(user_id)
            cursor.execute(f"UPDATE user SET {', '.join(fields)} WHERE id = ?", values)
            conn.commit()
            return True, '用户信息更新成功'

    def get_user(self, user_id):
        """Get a single user by ID. Returns (success, data_or_message)."""
        with get_connection(USER_DB) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id, name, password, license, authority, workrole, created_at, updated_at FROM user WHERE id = ?", (int(user_id),))
            row = cursor.fetchone()
            if not row:
                return False, '用户不存在'
            return True, {
                'id': row[0],
                'name': row[1],
                'password': row[2],
                'license': row[3],
                'authority': row[4],
                'workrole': row[5],
                'created_at': row[6],
                'updated_at': row[7]
            }


class MoldDB:
    """Unified mold database operations for Normal/TP/Taper modules."""

    def __init__(self, mold_type):
        """
        mold_type: 'normal', 'tp', or 'taper'
        """
        if mold_type == 'normal':
            self.db_dir = NORMAL_MOLD_DIR
        elif mold_type == 'tp':
            self.db_dir = TP_MOLD_DIR
        elif mold_type == 'taper':
            self.db_dir = TAPER_MOLD_DIR
        else:
            raise ValueError(f"Unknown mold type: {mold_type}")

    def _get_db_path(self, machine_type):
        return os.path.join(self.db_dir, f"{machine_type}.db")

    def query(self, machine_type, big_graph_number):
        """Query mold data by machine type and graph number prefix."""
        db_path = self._get_db_path(machine_type)
        if not os.path.exists(db_path):
            return pd.DataFrame()
        table = _validate_table_name(big_graph_number)
        with get_connection(db_path) as conn:
            try:
                df = pd.read_sql_query(
                    f"SELECT * FROM [{table}]", conn
                )
                return df
            except Exception:
                return pd.DataFrame()

    def query_max_graph_number(self, machine_type, big_graph_number):
        """Get the maximum graph number for a given mold type."""
        db_path = self._get_db_path(machine_type)
        if not os.path.exists(db_path):
            return 0
        table = _validate_table_name(big_graph_number)
        with get_connection(db_path) as conn:
            cursor = conn.cursor()
            try:
                cursor.execute(
                    f"SELECT MAX(CAST(SUBSTR(图号, -4) AS INTEGER)) FROM [{table}]"
                )
                result = cursor.fetchone()[0]
                return result if result else 0
            except Exception:
                return 0

    def insert_data(self, machine_type, big_graph_number, data_dict):
        """Insert mold parameters into the database."""
        table = _validate_table_name(big_graph_number)
        db_path = self._get_db_path(machine_type)
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        with get_connection(db_path) as conn:
            df = pd.DataFrame([data_dict])
            df.to_sql(table, conn, if_exists='append', index=False)
            conn.commit()
        return True
