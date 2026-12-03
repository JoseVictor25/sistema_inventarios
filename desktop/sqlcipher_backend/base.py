"""SQLite backend using the SQLCipher 4 native extension.

The key is supplied only for the lifetime of the process through the Django
database OPTIONS mapping. It is never placed in the environment or .env file.
"""
import sqlcipher3
from itertools import tee
from collections.abc import Mapping

from django.db.backends.sqlite3.base import (
    DatabaseWrapper as SQLiteDatabaseWrapper,
    FORMAT_QMARK_REGEX,
    register_functions,
)


Database = sqlcipher3


class SQLCipherCursorWrapper(sqlcipher3.Cursor):
    """Django placeholder conversion for sqlcipher3's distinct Cursor type."""

    def execute(self, query, params=None):
        if params is None:
            return super().execute(query)
        names = list(params) if isinstance(params, Mapping) else None
        query = self.convert_query(query, names)
        return super().execute(query, params)

    def executemany(self, query, param_list):
        peekable, values = tee(iter(param_list))
        params = next(peekable, None)
        names = list(params) if params and isinstance(params, Mapping) else None
        return super().executemany(self.convert_query(query, names), values)

    @staticmethod
    def convert_query(query, names=None):
        if names is None:
            return FORMAT_QMARK_REGEX.sub("?", query).replace("%%", "%")
        return query % {name: f":{name}" for name in names}


class DatabaseWrapper(SQLiteDatabaseWrapper):
    Database = sqlcipher3

    def get_connection_params(self):
        params = super().get_connection_params()
        # Django forwards OPTIONS to connect(); it is our key channel, not a
        # sqlcipher3.connect() argument.
        params.pop("cipher_key", None)
        return params

    def get_new_connection(self, conn_params):
        options = self.settings_dict.get("OPTIONS", {})
        cipher_key = options.get("cipher_key")
        if not isinstance(cipher_key, bytes) or len(cipher_key) != 32:
            raise RuntimeError("SQLCipher requiere una llave de 256 bits en memoria.")
        conn = Database.connect(**conn_params)
        try:
            # Hex encoding avoids SQL quoting and PRAGMA parameter limitations.
            conn.execute("PRAGMA key = \"x'%s'\"" % cipher_key.hex())
            conn.execute("PRAGMA cipher_compatibility = 4")
            # Force key validation before Django runs any setup query.
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
            register_functions(conn)
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA legacy_alter_table = OFF")
            for command in self.init_commands:
                if command := command.strip():
                    conn.execute(command)
            return conn
        except Exception:
            conn.close()
            raise

    def create_cursor(self, name=None):
        return self.connection.cursor(factory=SQLCipherCursorWrapper)
