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

    def test_parecer_category_excludes_administrative_statuses(self):
        conn = database.get_connection()
        statuses = [
            "Satisfatório",
            "Parcialmente satisfatório",
            "Insatisfatório",
            "Parecer",
            "Aluno(a) transferido(a)",
            "Matriculado(a)",
            "Não optante",
            None,
        ]
        for number, status in enumerate(statuses, start=1):
            cursor = conn.execute(
                "INSERT INTO alunos (nome) VALUES (?)",
                ("Aluno {}".format(number),),
            )
            turma_aluno = conn.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                (cursor.lastrowid, "60", number),
            )
            conn.execute(
                """
                INSERT INTO registros_academicos (turma_aluno_id, materia, parecer)
                VALUES (?, ?, ?)
                """,
                (turma_aluno.lastrowid, "História", status),
            )
        conn.commit()
        conn.close()

        response = self.client.get("/api/alunos?categoria=parecer")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            {aluno["parecer"] for aluno in response.get_json()},
            {
                "Satisfatório",
                "Parcialmente satisfatório",
                "Insatisfatório",
                "Parecer",
            },
        )

    def test_eac_reprovados_category_uses_final_result_and_class_filters(self):
        conn = database.get_connection()
        students = [
            ("Reprovado após EAC", "60", "História", 2, 2, 2, 1, 3),
            ("Aprovado após EAC", "60", "História", 8, 8, 7, 1, 8),
            ("Incompleto após EAC", "60", "História", 0, 5, 2, 1, 3),
            ("Reprovado sem EAC", "60", "História", 2, 2, 2, 0, None),
            ("Nota trimestral supera EAC", "60", "História", 2, 2, 4, 1, 3),
            ("Outra turma", "70", "História", 2, 2, 2, 1, 3),
            ("Outra matéria", "60", "Geografia", 2, 2, 2, 1, 3),
        ]
        for number, (name, turma, materia, nota1, nota2, nota3, participou_eac, nota_eac) in enumerate(students, start=1):
            cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", (name,))
            turma_aluno = conn.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                (cursor.lastrowid, turma, number),
            )
            conn.execute(
                """
                INSERT INTO registros_academicos
                    (turma_aluno_id, materia, nota1, nota2, nota3, participou_eac, nota_eac)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turma_aluno.lastrowid, materia, nota1, nota2, nota3,
                    participou_eac, nota_eac,
                ),
            )
        conn.commit()
        conn.close()

        response = self.client.get(
            "/api/alunos?categoria=eac_reprovados&materia=Hist%C3%B3ria&turma=60"
        )

        self.assertEqual(response.status_code, 200)
        results = response.get_json()
        self.assertEqual(
            {aluno["nome"] for aluno in results},
            {"Reprovado após EAC", "Nota trimestral supera EAC"},
        )
        self.assertTrue(all(
            aluno["participou_eac"]
            and aluno["completo"]
            and aluno["situacao"] == "Reprovado"
            and aluno["media_final"] < 6
            for aluno in results
        ))

        stats = self.client.get(
            "/api/estatisticas?categoria=eac_reprovados&materia=Hist%C3%B3ria&turma=60"
        )
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.get_json()["total_alunos"], 2)

        all_classes = self.client.get(
            "/api/alunos?categoria=eac_reprovados&materia=Hist%C3%B3ria"
        )
        self.assertEqual(all_classes.status_code, 200)
        all_class_results = all_classes.get_json()
        self.assertEqual(len(all_class_results), 3)
        self.assertEqual(
            [aluno["turma"] for aluno in all_class_results],
            ["60", "60", "70"],
        )

        pdf = self.client.get(
            "/api/export/pdf?categoria=eac_reprovados&materia=Hist%C3%B3ria"
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF"))

        regular_pdf = self.client.get(
            "/api/export/pdf?categoria=eac&materia=Hist%C3%B3ria"
        )
        self.assertEqual(regular_pdf.status_code, 200)
        self.assertEqual(regular_pdf.mimetype, "application/pdf")
        self.assertTrue(regular_pdf.data.startswith(b"%PDF"))

    def test_eac_nonparticipants_category_includes_incomplete_and_filters_by_situation(self):
        conn = database.get_connection()
        students = [
            ("Recuperação pendente", "60", "História", 2, 2, 2, 0, None),
            ("Aprovado sem EAC", "60", "História", 7, 7, 7, 0, None),
            ("Incompleto sem EAC", "60", "História", 0, 7, 7, 0, None),
            ("Sem notas", "60", "História", 0, 0, 0, 0, None),
            ("Fez EAC", "60", "História", 2, 2, 2, 1, 3),
            ("Outra turma", "70", "História", 2, 2, 2, 0, None),
            ("Outra matéria", "60", "Geografia", 2, 2, 2, 0, None),
        ]
        ids = {}
        for number, (name, turma, materia, nota1, nota2, nota3, participou_eac, nota_eac) in enumerate(students, start=1):
            cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", (name,))
            turma_aluno = conn.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                (cursor.lastrowid, turma, number),
            )
            registro = conn.execute(
                """
                INSERT INTO registros_academicos
                    (turma_aluno_id, materia, nota1, nota2, nota3, participou_eac, nota_eac)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    turma_aluno.lastrowid, materia, nota1, nota2, nota3,
                    participou_eac, nota_eac,
                ),
            )
            ids[name] = registro.lastrowid
        conn.commit()
        conn.close()

        response = self.client.get(
            "/api/alunos?categoria=eac_pendentes&materia=Hist%C3%B3ria&turma=60"
        )

        self.assertEqual(response.status_code, 200)
        results = response.get_json()
        self.assertEqual(
            {aluno["nome"] for aluno in results},
            {"Recuperação pendente", "Aprovado sem EAC", "Incompleto sem EAC", "Sem notas"},
        )
        self.assertTrue(all(not aluno["participou_eac"] for aluno in results))
        incomplete = next(aluno for aluno in results if aluno["nome"] == "Incompleto sem EAC")
        self.assertEqual(incomplete["situacao"], "Incompleto")
        self.assertFalse(incomplete["eac_pendente"])

        incomplete_only = self.client.get(
            "/api/alunos?categoria=eac_pendentes&materia=Hist%C3%B3ria&turma=60&situacao=Incompleto"
        )
        self.assertEqual(incomplete_only.status_code, 200)
        self.assertEqual(
            [aluno["nome"] for aluno in incomplete_only.get_json()],
            ["Incompleto sem EAC", "Sem notas"],
        )

        stats = self.client.get(
            "/api/estatisticas?categoria=eac_pendentes&materia=Hist%C3%B3ria&turma=60"
        )
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.get_json()["total_alunos"], 4)

        pdf = self.client.get(
            "/api/export/pdf?categoria=eac_pendentes&materia=Hist%C3%B3ria&turma=60"
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        self.assertIn("alunos_sem_eac.pdf", pdf.headers["Content-Disposition"])

        selected_pdf = self.client.get(
            "/api/export/pdf?categoria=eac_pendentes&id={}&id={}".format(
                ids["Recuperação pendente"],
                ids["Aprovado sem EAC"],
            )
        )
        self.assertEqual(selected_pdf.status_code, 200)
        self.assertTrue(selected_pdf.data.startswith(b"%PDF"))

    def test_situacao_filter_combines_with_student_and_materia_in_list_stats_and_pdf(self):
        conn = database.get_connection()
        students = [
            ("Ana Reprovada", "História", 3, 3, 3),
            ("Ana Aprovada", "História", 8, 8, 8),
            ("Bia Reprovada", "História", 3, 3, 3),
            ("Ana Outra Matéria", "Geografia", 3, 3, 3),
            ("Ana Incompleta", "História", 0, 3, 3),
        ]
        ids = {}
        for number, (name, materia, nota1, nota2, nota3) in enumerate(students, start=1):
            cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", (name,))
            turma_aluno = conn.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                (cursor.lastrowid, "60", number),
            )
            registro = conn.execute(
                """
                INSERT INTO registros_academicos
                    (turma_aluno_id, materia, nota1, nota2, nota3)
                VALUES (?, ?, ?, ?, ?)
                """,
                (turma_aluno.lastrowid, materia, nota1, nota2, nota3),
            )
            ids[name] = registro.lastrowid
        conn.commit()
        conn.close()

        filters = "busca=Ana&materia=Hist%C3%B3ria&situacao=Reprovado"
        response = self.client.get("/api/alunos?{}".format(filters))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [aluno["nome"] for aluno in response.get_json()],
            ["Ana Reprovada"],
        )

        stats = self.client.get("/api/estatisticas?{}".format(filters))
        self.assertEqual(stats.status_code, 200)
        self.assertEqual(stats.get_json()["total_alunos"], 1)
        self.assertEqual(stats.get_json()["reprovados"], 1)

        pdf = self.client.get("/api/export/pdf?{}".format(filters))
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(pdf.data.startswith(b"%PDF"))

        selected_pdf = self.client.get(
            "/api/export/pdf?{}&id={}&id={}".format(
                filters,
                ids["Ana Reprovada"],
                ids["Ana Aprovada"],
            )
        )
        self.assertEqual(selected_pdf.status_code, 200)
        self.assertTrue(selected_pdf.data.startswith(b"%PDF"))

        invalid = self.client.get("/api/alunos?situacao=Matriculado")
        self.assertEqual(invalid.status_code, 400)

    def test_bulk_edit_updates_only_selected_records_and_preserves_blank_fields(self):
        conn = database.get_connection()
        ids = []
        for number in range(1, 4):
            cursor = conn.execute(
                "INSERT INTO alunos (nome) VALUES (?)",
                ("Aluno {}".format(number),),
            )
            turma_aluno = conn.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                (cursor.lastrowid, "60", number),
            )
            registro = conn.execute(
                """
                INSERT INTO registros_academicos
                    (turma_aluno_id, materia, nota1, nota2, nota3)
                VALUES (?, ?, 4, 5, 6)
                """,
                (turma_aluno.lastrowid, "História"),
            )
            ids.append(registro.lastrowid)
        conn.commit()
        conn.close()

        response = self.client.post(
            "/api/alunos/edicao-lote",
            json={
                "ids": ids[:2],
                "nota2": 0,
                "participou_eac": True,
                "nota_eac": 7.5,
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["atualizados"], 2)

        conn = database.get_connection()
        atualizados = conn.execute(
            "SELECT id, nota1, nota2, nota3, participou_eac, nota_eac FROM registros_academicos ORDER BY id"
        ).fetchall()
        conn.close()
        for row in atualizados[:2]:
            self.assertEqual((row["nota1"], row["nota2"], row["nota3"]), (4, 0, 6))
            self.assertEqual(row["participou_eac"], 1)
            self.assertEqual(row["nota_eac"], 7.5)
        self.assertEqual(
            (atualizados[2]["nota1"], atualizados[2]["nota2"], atualizados[2]["nota3"]),
            (4, 5, 6),
        )
        self.assertEqual(atualizados[2]["participou_eac"], 0)

        response = self.client.post(
            "/api/alunos/edicao-lote",
            json={"ids": [ids[0]], "participou_eac": False},
        )
        self.assertEqual(response.status_code, 200)
        conn = database.get_connection()
        row = conn.execute(
            "SELECT participou_eac, nota_eac FROM registros_academicos WHERE id = ?",
            (ids[0],),
        ).fetchone()
        conn.close()
        self.assertEqual(row["participou_eac"], 0)
        self.assertIsNone(row["nota_eac"])

    def test_bulk_edit_rejects_invalid_notes_and_missing_ids_atomically(self):
        conn = database.get_connection()
        cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", ("Aluno teste",))
        turma_aluno = conn.execute(
            "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
            (cursor.lastrowid, "60", 1),
        )
        registro = conn.execute(
            """
            INSERT INTO registros_academicos
                (turma_aluno_id, materia, nota1)
            VALUES (?, ?, 4)
            """,
            (turma_aluno.lastrowid, "História"),
        )
        registro_id = registro.lastrowid
        conn.commit()
        conn.close()

        invalid_note = self.client.post(
            "/api/alunos/edicao-lote",
            json={"ids": [registro_id], "nota1": 11},
        )
        self.assertEqual(invalid_note.status_code, 400)

        missing_record = self.client.post(
            "/api/alunos/edicao-lote",
            json={"ids": [registro_id, 99999], "nota1": 8},
        )
        self.assertEqual(missing_record.status_code, 404)

        conn = database.get_connection()
        nota = conn.execute(
            "SELECT nota1 FROM registros_academicos WHERE id = ?",
            (registro_id,),
        ).fetchone()["nota1"]
        conn.close()
        self.assertEqual(nota, 4)

    def test_eac_saved_list_persists_and_exports_even_after_status_changes(self):
        conn = database.get_connection()
        ids = []
        students = [
            ("Recuperação um", 2, 2, 2),
            ("Recuperação dois", 2, 2, 2),
            ("Incompleto", 8, 8, 0),
            ("Sem notas", 0, 0, 0),
            ("Aprovado", 8, 8, 8),
        ]
        for number, (name, nota1, nota2, nota3) in enumerate(students, start=1):
            cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", (name,))
            turma_aluno = conn.execute(
                "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                (cursor.lastrowid, "60", number),
            )
            registro = conn.execute(
                """
                INSERT INTO registros_academicos
                    (turma_aluno_id, materia, nota1, nota2, nota3)
                VALUES (?, ?, ?, ?, ?)
                """,
                (turma_aluno.lastrowid, "História", nota1, nota2, nota3),
            )
            ids.append(registro.lastrowid)
        conn.commit()
        conn.close()

        saved = self.client.put("/api/eac/lista-salva", json={"ids": ids[:4]})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.get_json()["total"], 4)

        conn = database.get_connection()
        conn.execute(
            "UPDATE registros_academicos SET participou_eac = 1, nota_eac = 3 WHERE id = ?",
            (ids[0],),
        )
        conn.commit()
        conn.close()

        listing = self.client.get("/api/eac/lista-salva")
        self.assertEqual(listing.status_code, 200)
        self.assertEqual(listing.get_json()["total"], 4)
        self.assertEqual(
            {aluno["id"] for aluno in listing.get_json()["alunos"]},
            set(ids[:4]),
        )

        invalid_replacement = self.client.put(
            "/api/eac/lista-salva",
            json={"ids": [ids[0], ids[4]]},
        )
        self.assertEqual(invalid_replacement.status_code, 409)
        self.assertEqual(self.client.get("/api/eac/lista-salva").get_json()["total"], 4)

        pdf = self.client.get("/api/export/pdf?categoria=eac_lista_salva")
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf.mimetype, "application/pdf")
        self.assertTrue(pdf.data.startswith(b"%PDF"))
        self.assertIn("lista_eac_salva.pdf", pdf.headers["Content-Disposition"])

        cleared = self.client.delete("/api/eac/lista-salva")
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(self.client.get("/api/eac/lista-salva").get_json()["total"], 0)

    def test_restore_upgrades_compatible_version_two_backup(self):
        backup_path = os.path.join(self.temp_dir.name, "version-two.db")
        source = database.get_connection()
        destination = sqlite3.connect(backup_path)
        source.backup(destination)
        source.close()
        destination.execute("DROP TABLE eac_lista_salva")
        destination.execute("PRAGMA user_version = 2")
        destination.commit()
        destination.close()

        database.validate_backup(backup_path)
        database.restore_database(backup_path)

        conn = database.get_connection()
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], database.SCHEMA_VERSION)
        table_exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='eac_lista_salva'"
        ).fetchone()
        conn.close()
        self.assertIsNotNone(table_exists)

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
