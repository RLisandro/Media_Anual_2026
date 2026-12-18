import csv
import io
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from openpyxl import Workbook

import app as app_module
import database
import planilha_importacao


CABECALHO = [
    "turma", "numero_chamada", "nome", "materia", "media_minima",
    "nota1", "nota2", "nota3", "participou_eac", "nota_eac",
    "parecer", "data_situacao",
]


def csv_upload(rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(CABECALHO)
    writer.writerows(rows)
    return output.getvalue().encode("utf-8-sig")


class SpreadsheetImportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = database.DB_PATH
        self.original_backup_dir = database.BACKUP_DIR
        database.DB_PATH = os.path.join(self.temp_dir.name, "test.db")
        database.BACKUP_DIR = os.path.join(self.temp_dir.name, "backups")
        database.init_db()
        app_module.app.config.update(TESTING=True)
        self.client = app_module.app.test_client()

    def tearDown(self):
        database.DB_PATH = self.original_db_path
        database.BACKUP_DIR = self.original_backup_dir
        self.temp_dir.cleanup()

    def seed_existing_student(self):
        conn = database.get_connection()
        cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", ("Ana Silva",))
        student_id = cursor.lastrowid
        cursor = conn.execute(
            "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
            (student_id, "60", 1),
        )
        conn.execute(
            """
            INSERT INTO registros_academicos
                (turma_aluno_id, materia, nota1, nota2, nota3)
            VALUES (?, ?, ?, ?, ?)
            """,
            (cursor.lastrowid, "História", 5, 6, 7),
        )
        conn.commit()
        conn.close()

    def post_preview(self, content):
        return self.client.post(
            "/api/importacao/previsualizar",
            data={"arquivo": (io.BytesIO(content), "notas.csv")},
            content_type="multipart/form-data",
        )

    def test_csv_preview_and_apply_create_backup_and_preserve_blank_grades(self):
        self.seed_existing_student()
        content = csv_upload([
            ["60", "1", "Ana Silva", "História", "", "8,5", "", "", "", "", "", ""],
            ["60", "2", "Bruno Lima", "História", "6", "7", "8", "9", "Não", "", "", ""],
        ])

        preview = self.post_preview(content)
        self.assertEqual(preview.status_code, 200)
        preview_data = preview.get_json()
        self.assertTrue(preview_data["pode_aplicar"])
        self.assertEqual(preview_data["novos"], 1)
        self.assertEqual(preview_data["atualizacoes"], 1)

        conn = database.get_connection()
        before_preview = conn.execute(
            "SELECT COUNT(*) FROM registros_academicos"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(before_preview, 1)

        applied = self.client.post(
            "/api/importacao/aplicar",
            data={
                "arquivo": (io.BytesIO(content), "notas.csv"),
                "sha256": preview_data["sha256"],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(applied.status_code, 200)
        result = applied.get_json()
        self.assertEqual(result["criados"], 1)
        self.assertEqual(result["atualizados"], 1)
        self.assertTrue(os.path.isfile(database.get_backup_path(result["backup"]["id"])))

        conn = database.get_connection()
        ana = conn.execute(
            """
            SELECT r.nota1, r.nota2, r.nota3
              FROM registros_academicos AS r
              JOIN turmas_alunos AS t ON t.id = r.turma_aluno_id
              JOIN alunos AS a ON a.id = t.aluno_id
             WHERE a.nome = ? AND r.materia = ?
            """,
            ("Ana Silva", "História"),
        ).fetchone()
        total = conn.execute("SELECT COUNT(*) FROM registros_academicos").fetchone()[0]
        conn.close()
        self.assertEqual(tuple(ana), (8.5, 6.0, 7.0))
        self.assertEqual(total, 2)

        backup = sqlite3.connect(database.get_backup_path(result["backup"]["id"]))
        backup_total = backup.execute(
            "SELECT COUNT(*) FROM registros_academicos"
        ).fetchone()[0]
        backup.close()
        self.assertEqual(backup_total, 1)

    def test_xlsx_is_read_and_invalid_rows_block_import(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(CABECALHO)
        sheet.append(["60", 1, "Ana Silva", "História", 6, 11, 7, 8])
        content = io.BytesIO()
        workbook.save(content)

        preview = self.post_preview_xlsx(content.getvalue())
        self.assertEqual(preview.status_code, 200)
        result = preview.get_json()
        self.assertFalse(result["pode_aplicar"])
        self.assertEqual(result["erros"][0]["linha"], 2)
        self.assertIn("nota1 deve estar entre 0 e 10", result["erros"][0]["mensagem"])

    def test_valid_xlsx_can_be_imported(self):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(CABECALHO)
        sheet.append(["70", 2, "Caio Lima", "Português", 6, 7, 8, 9])
        content = io.BytesIO()
        workbook.save(content)
        content = content.getvalue()

        preview = self.post_preview_xlsx(content).get_json()
        self.assertTrue(preview["pode_aplicar"])
        applied = self.client.post(
            "/api/importacao/aplicar",
            data={
                "arquivo": (io.BytesIO(content), "notas.xlsx"),
                "sha256": preview["sha256"],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(applied.status_code, 200)
        self.assertEqual(applied.get_json()["criados"], 1)

    def test_portuguese_column_aliases_and_decimal_comma_are_accepted(self):
        content = (
            "Turma;Número de chamada;Nome do aluno;Matéria;1º Trimestre\n"
            "80;3;João Lima;Geografia;8,5\n"
        ).encode("utf-8-sig")
        raw_rows = planilha_importacao.ler_planilha(content, "notas.csv")
        rows, errors = planilha_importacao.normalizar_linhas(raw_rows)
        self.assertEqual(errors, [])
        self.assertEqual(rows[0]["campos"]["nota1"], 8.5)

    def post_preview_xlsx(self, content):
        return self.client.post(
            "/api/importacao/previsualizar",
            data={"arquivo": (io.BytesIO(content), "notas.xlsx")},
            content_type="multipart/form-data",
        )

    def test_mismatched_file_hash_is_rejected_without_backup(self):
        content = csv_upload([
            ["60", "1", "Ana Silva", "História", "", "8", "", "", "", "", "", ""],
        ])
        response = self.client.post(
            "/api/importacao/aplicar",
            data={
                "arquivo": (io.BytesIO(content), "notas.csv"),
                "sha256": "0" * 64,
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(database.list_backups(), [])

    def test_backup_failure_prevents_import(self):
        content = csv_upload([
            ["60", "1", "Ana Silva", "História", "", "8", "", "", "", "", "", ""],
        ])
        preview = self.post_preview(content).get_json()
        with patch.object(database, "create_backup", side_effect=OSError("backup indisponível")):
            response = self.client.post(
                "/api/importacao/aplicar",
                data={
                    "arquivo": (io.BytesIO(content), "notas.csv"),
                    "sha256": preview["sha256"],
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(response.status_code, 500)
        conn = database.get_connection()
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM alunos").fetchone()[0], 0)
        conn.close()
        self.assertEqual(database.list_backups(), [])

    def test_template_download_contains_supported_headers(self):
        response = self.client.get("/api/importacao/modelo.csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"turma;numero_chamada;nome;materia", response.data)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="import-modal"', page.data)
        self.assertIn(b'id="btn-aplicar-importacao"', page.data)

    def test_invalid_call_conflict_is_reported_in_preview(self):
        self.seed_existing_student()
        content = csv_upload([
            ["60", "1", "Outro Aluno", "História", "", "8", "", "", "", "", "", ""],
        ])
        preview = self.post_preview(content)
        self.assertEqual(preview.status_code, 200)
        result = preview.get_json()
        self.assertFalse(result["pode_aplicar"])
        self.assertIn("já pertence a outro aluno", result["erros"][0]["mensagem"])
        self.assertEqual(database.list_backups(), [])

    def test_failure_during_apply_rolls_back_all_rows_and_keeps_backup(self):
        content = csv_upload([
            ["60", "1", "Ana Silva", "História", "", "8", "", "", "", "", "", ""],
            ["60", "2", "Bruno Lima", "História", "", "7", "", "", "", "", "", ""],
        ])
        preview = self.post_preview(content).get_json()
        with patch.object(
            planilha_importacao,
            "aplicar_linha",
            side_effect=["criados", ValueError("Falha controlada de teste.")],
        ):
            applied = self.client.post(
                "/api/importacao/aplicar",
                data={
                    "arquivo": (io.BytesIO(content), "notas.csv"),
                    "sha256": preview["sha256"],
                },
                content_type="multipart/form-data",
            )

        self.assertEqual(applied.status_code, 500)
        self.assertEqual(len(database.list_backups()), 1)
        conn = database.get_connection()
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM alunos").fetchone()[0],
            0,
        )
        conn.close()


if __name__ == "__main__":
    unittest.main()
