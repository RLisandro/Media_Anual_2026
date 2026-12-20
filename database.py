"""
database.py
Camada de acesso ao banco de dados SQLite do app Média Escolar.
"""

import sqlite3
import os
import re
import uuid
from datetime import datetime
from pathlib import Path

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "media_escolar.db")
BACKUP_DIR = os.path.join(os.path.dirname(DB_PATH), "backups")
BACKUP_ID_PATTERN = re.compile(r"media_escolar_[0-9]{8}_[0-9]{6}_[0-9a-f]{8}\.db")
SCHEMA_VERSION = 3


def get_connection():
    """Abre uma conexão com o banco, com row_factory para retornar dicts."""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_backup_path(backup_id):
    if not isinstance(backup_id, str) or not BACKUP_ID_PATTERN.fullmatch(backup_id):
        return None
    backup_dir = os.path.realpath(BACKUP_DIR)
    path = os.path.realpath(os.path.join(backup_dir, backup_id))
    try:
        if os.path.commonpath((backup_dir, path)) != backup_dir:
            return None
    except ValueError:
        return None
    return path


def create_backup():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    backup_id = "media_escolar_{}_{}.db".format(
        datetime.now().strftime("%Y%m%d_%H%M%S"),
        uuid.uuid4().hex[:8],
    )
    final_path = os.path.join(BACKUP_DIR, backup_id)
    temporary_path = final_path + ".tmp"
    source = get_connection()
    destination = None
    try:
        destination = sqlite3.connect(temporary_path)
        source.backup(destination)
        destination.close()
        destination = None
        os.replace(temporary_path, final_path)
    except (OSError, sqlite3.Error):
        if destination is not None:
            destination.close()
        if os.path.exists(temporary_path):
            os.remove(temporary_path)
        raise
    finally:
        source.close()

    return {
        "id": backup_id,
        "created_at": datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        "size_bytes": os.path.getsize(final_path),
    }


def list_backups():
    if not os.path.isdir(BACKUP_DIR):
        return []

    backups = []
    for backup_id in os.listdir(BACKUP_DIR):
        if not BACKUP_ID_PATTERN.fullmatch(backup_id):
            continue
        path = get_backup_path(backup_id)
        if not path or not os.path.isfile(path):
            continue
        parts = backup_id.split("_")
        timestamp = parts[2] + parts[3]
        try:
            created_at = datetime.strptime(timestamp, "%Y%m%d%H%M%S")
        except ValueError:
            continue
        backups.append({
            "id": backup_id,
            "created_at": created_at.strftime("%d/%m/%Y %H:%M:%S"),
            "size_bytes": os.path.getsize(path),
        })
    return sorted(backups, key=lambda backup: backup["id"], reverse=True)


def validate_backup(path):
    if not os.path.isfile(path):
        raise ValueError("Cópia de segurança não encontrada.")

    try:
        uri = "{}?mode=ro".format(Path(path).as_uri())
        conn = sqlite3.connect(uri, uri=True)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise ValueError("A cópia de segurança está corrompida.")

            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version not in (2, SCHEMA_VERSION):
                raise ValueError("A versão da cópia de segurança não é compatível.")

            required_columns = {
                "alunos": {"id", "nome"},
                "turmas_alunos": {"id", "aluno_id", "turma", "numero_chamada"},
                "registros_academicos": {
                    "id", "turma_aluno_id", "materia", "media_minima", "nota1",
                    "nota2", "nota3", "participou_eac", "nota_eac", "parecer",
                    "data_situacao",
                },
            }
            if version >= 3:
                required_columns["eac_lista_salva"] = {"registro_id", "salvo_em"}
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if not set(required_columns).issubset(tables):
                raise ValueError("A cópia não contém as tabelas necessárias.")

            for table, expected in required_columns.items():
                columns = {
                    row[1] for row in conn.execute("PRAGMA table_info({})".format(table))
                }
                if not expected.issubset(columns):
                    raise ValueError("A estrutura da cópia não é compatível.")

            required_indexes = {
                "idx_turmas_numero_chamada",
                "idx_turmas_aluno_turma",
                "idx_registros_turma_materia",
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                )
            }
            if not required_indexes.issubset(indexes):
                raise ValueError("A cópia não contém as restrições de integridade necessárias.")

            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("A cópia contém vínculos inválidos.")

            placeholders = ",".join("?" for _ in TURMAS_VALIDAS)
            unsupported_class = conn.execute(
                "SELECT 1 FROM turmas_alunos WHERE turma NOT IN ({}) LIMIT 1".format(placeholders),
                TURMAS_VALIDAS,
            ).fetchone()
            if unsupported_class:
                raise ValueError("A cópia contém turmas não permitidas.")
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise ValueError("O arquivo não é uma cópia SQLite válida.") from exc


def restore_database(path):
    validate_backup(path)
    source = sqlite3.connect("{}?mode=ro".format(Path(path).as_uri()), uri=True)
    destination = None
    try:
        destination = get_connection()
        source.backup(destination)
        destination.commit()
        if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("A restauração não passou na verificação de integridade.")
        if destination.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.DatabaseError("A restauração contém vínculos inválidos.")
    finally:
        if destination is not None:
            destination.close()
        source.close()
    init_db()


# Opções fixas de classificação (parecer). O professor só escolhe uma opção
# na lista — não precisa escrever nenhum texto.
PARECER_OPCOES = [
    "Satisfatório",
    "Parcialmente satisfatório",
    "Insatisfatório",
    "Parecer",
    "Aluno(a) transferido(a)",
    "Não optante",
    "Matriculado(a)",
]

TURMAS_VALIDAS = ("60", "70", "80", "90 A", "90 B")


def init_db():
    """Cria o cadastro de alunos e migra os esquemas acadêmicos anteriores."""
    conn = get_connection()
    cur = conn.cursor()
    try:
        cur.execute("BEGIN IMMEDIATE")
        tabelas = {
            row["name"]
            for row in cur.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }

        if "alunos" in tabelas and "registros_academicos" in tabelas:
            colunas_registros = {
                row["name"]
                for row in cur.execute("PRAGMA table_info(registros_academicos)").fetchall()
            }
            if "turma_aluno_id" not in colunas_registros and "aluno_id" in colunas_registros:
                _migrar_esquema_intermediario(cur)
        elif "alunos" in tabelas:
            colunas_alunos = {
                row["name"] for row in cur.execute("PRAGMA table_info(alunos)").fetchall()
            }
            if "materia" in colunas_alunos:
                _migrar_alunos_legados(cur, colunas_alunos)

        _criar_tabelas_normalizadas(cur)
        cur.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_turmas_numero_chamada
                ON turmas_alunos(turma, numero_chamada)
                WHERE numero_chamada IS NOT NULL
            """
        )
        cur.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_turmas_aluno_turma
                ON turmas_alunos(aluno_id, turma)
            """
        )
        cur.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_registros_turma_materia
                ON registros_academicos(turma_aluno_id, materia)
            """
        )
        cur.execute("PRAGMA user_version = {}".format(SCHEMA_VERSION))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _criar_tabelas_normalizadas(cur):
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS alunos (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            nome            TEXT    NOT NULL,
            criado_em       TEXT    DEFAULT (datetime('now', 'localtime')),
            atualizado_em   TEXT    DEFAULT (datetime('now', 'localtime'))
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS turmas_alunos (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            aluno_id        INTEGER NOT NULL REFERENCES alunos(id) ON DELETE CASCADE,
            turma           TEXT    NOT NULL,
            numero_chamada  INTEGER,
            criado_em       TEXT    DEFAULT (datetime('now', 'localtime')),
            atualizado_em   TEXT    DEFAULT (datetime('now', 'localtime'))
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS registros_academicos (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            turma_aluno_id  INTEGER NOT NULL REFERENCES turmas_alunos(id) ON DELETE CASCADE,
            materia         TEXT    NOT NULL,
            media_minima    REAL    NOT NULL DEFAULT 6.0,
            nota1           REAL    NOT NULL DEFAULT 0,
            nota2           REAL    NOT NULL DEFAULT 0,
            nota3           REAL    NOT NULL DEFAULT 0,
            participou_eac  INTEGER NOT NULL DEFAULT 0,
            nota_eac        REAL,
            parecer         TEXT,
            data_situacao   TEXT,
            criado_em       TEXT    DEFAULT (datetime('now', 'localtime')),
            atualizado_em   TEXT    DEFAULT (datetime('now', 'localtime'))
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS eac_lista_salva (
            registro_id INTEGER PRIMARY KEY
                REFERENCES registros_academicos(id) ON DELETE CASCADE,
            salvo_em TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
        )
        """
    )


def _migrar_alunos_legados(cur, colunas_legadas):
    cur.execute("ALTER TABLE alunos RENAME TO alunos_legados")
    _criar_tabelas_normalizadas(cur)

    alunos_por_nome = {}
    turmas_por_aluno = {}
    registros_legados = cur.execute("SELECT * FROM alunos_legados ORDER BY id").fetchall()
    for registro in registros_legados:
        nome = registro["nome"]
        chave = nome if nome.strip() else (nome, registro["id"])
        if chave not in alunos_por_nome:
            cur.execute("INSERT INTO alunos (nome) VALUES (?)", (nome,))
            alunos_por_nome[chave] = cur.lastrowid

        aluno_id = alunos_por_nome[chave]
        turma = registro["turma"]
        chave_turma = (aluno_id, turma)
        if chave_turma not in turmas_por_aluno:
            cur.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma) VALUES (?, ?)",
                (aluno_id, turma),
            )
            turmas_por_aluno[chave_turma] = cur.lastrowid

        def valor(coluna, padrao=None):
            return registro[coluna] if coluna in colunas_legadas else padrao

        cur.execute(
            """
            INSERT INTO registros_academicos
                (id, turma_aluno_id, materia, media_minima, nota1, nota2, nota3,
                 participou_eac, nota_eac, parecer, data_situacao, criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                registro["id"],
                turmas_por_aluno[chave_turma],
                registro["materia"],
                valor("media_minima", 6.0),
                valor("nota1", 0),
                valor("nota2", 0),
                valor("nota3", 0),
                valor("participou_eac", 0),
                valor("nota_eac"),
                valor("parecer"),
                valor("data_situacao"),
                valor("criado_em"),
                valor("atualizado_em"),
            ),
        )

    cur.execute("DROP TABLE alunos_legados")


def _migrar_esquema_intermediario(cur):
    registros = cur.execute(
        "SELECT * FROM registros_academicos ORDER BY id"
    ).fetchall()
    alunos = cur.execute("SELECT * FROM alunos ORDER BY id").fetchall()
    colunas_alunos = {row["name"] for row in cur.execute("PRAGMA table_info(alunos)").fetchall()}
    colunas_registros = {
        row["name"]
        for row in cur.execute("PRAGMA table_info(registros_academicos)").fetchall()
    }

    cur.execute("ALTER TABLE registros_academicos RENAME TO registros_intermediarios")
    cur.execute("ALTER TABLE alunos RENAME TO alunos_intermediarios")
    _criar_tabelas_normalizadas(cur)

    for aluno in alunos:
        cur.execute(
            "INSERT INTO alunos (id, nome, criado_em, atualizado_em) VALUES (?, ?, ?, ?)",
            (
                aluno["id"],
                aluno["nome"],
                aluno["criado_em"] if "criado_em" in colunas_alunos else None,
                aluno["atualizado_em"] if "atualizado_em" in colunas_alunos else None,
            ),
        )

    turmas_por_aluno = {}
    for registro in registros:
        chave_turma = (registro["aluno_id"], registro["turma"])
        if chave_turma not in turmas_por_aluno:
            cur.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma) VALUES (?, ?)",
                chave_turma,
            )
            turmas_por_aluno[chave_turma] = cur.lastrowid

        def valor(coluna, padrao=None):
            return registro[coluna] if coluna in colunas_registros else padrao

        cur.execute(
            """
            INSERT INTO registros_academicos
                (id, turma_aluno_id, materia, media_minima, nota1, nota2, nota3,
                 participou_eac, nota_eac, parecer, data_situacao, criado_em, atualizado_em)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                registro["id"],
                turmas_por_aluno[chave_turma],
                registro["materia"],
                valor("media_minima", 6.0),
                valor("nota1", 0),
                valor("nota2", 0),
                valor("nota3", 0),
                valor("participou_eac", 0),
                valor("nota_eac"),
                valor("parecer"),
                valor("data_situacao"),
                valor("criado_em"),
                valor("atualizado_em"),
            ),
        )

    cur.execute("DROP TABLE registros_intermediarios")
    cur.execute("DROP TABLE alunos_intermediarios")


