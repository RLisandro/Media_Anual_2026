"""Leitura, validação e aplicação de planilhas de notas."""

import csv
import io
import math
import os
import re
import unicodedata
import zipfile
from datetime import date, datetime

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

import database


MAX_PLANILHA_BYTES = 8 * 1024 * 1024
MAX_PLANILHA_LINHAS = 2000

CABECALHOS = (
    "turma",
    "numero_chamada",
    "nome",
    "materia",
    "media_minima",
    "nota1",
    "nota2",
    "nota3",
    "participou_eac",
    "nota_eac",
    "parecer",
    "data_situacao",
)

CABECALHOS_OBRIGATORIOS = {"turma", "numero_chamada", "nome", "materia"}
ALIASES_CABECALHO = {
    "aluno": "nome",
    "nome_aluno": "nome",
    "nome_do_aluno": "nome",
    "disciplina": "materia",
    "chamada": "numero_chamada",
    "n_chamada": "numero_chamada",
    "numero_da_chamada": "numero_chamada",
    "numero_de_chamada": "numero_chamada",
    "nota_1": "nota1",
    "1o_trimestre": "nota1",
    "1o_tri": "nota1",
    "nota_1o_trimestre": "nota1",
    "nota_do_1o_trimestre": "nota1",
    "1_trimestre": "nota1",
    "1_tri": "nota1",
    "nota_1_tri": "nota1",
    "nota_1_trimestre": "nota1",
    "nota_do_1_trimestre": "nota1",
    "primeiro_trimestre": "nota1",
    "nota_2": "nota2",
    "2o_trimestre": "nota2",
    "2o_tri": "nota2",
    "nota_2o_trimestre": "nota2",
    "nota_do_2o_trimestre": "nota2",
    "2_trimestre": "nota2",
    "2_tri": "nota2",
    "nota_2_tri": "nota2",
    "nota_2_trimestre": "nota2",
    "nota_do_2_trimestre": "nota2",
    "segundo_trimestre": "nota2",
    "nota_3": "nota3",
    "3o_trimestre": "nota3",
    "3o_tri": "nota3",
    "nota_3o_trimestre": "nota3",
    "nota_do_3o_trimestre": "nota3",
    "3_trimestre": "nota3",
    "3_tri": "nota3",
    "nota_3_tri": "nota3",
    "nota_3_trimestre": "nota3",
    "nota_do_3_trimestre": "nota3",
    "terceiro_trimestre": "nota3",
    "media_minima_aprovacao": "media_minima",
    "nota_minima": "media_minima",
    "participou_da_eac": "participou_eac",
    "eac": "participou_eac",
    "nota_da_eac": "nota_eac",
    "parecer_situacao": "parecer",
    "data_do_parecer": "data_situacao",
}

CAMPOS_NUMERICOS = ("media_minima", "nota1", "nota2", "nota3", "nota_eac")


def _texto_cabecalho(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    value = "".join(char for char in value if not unicodedata.combining(char))
    value = re.sub(r"[^a-zA-Z0-9]+", "_", value.strip().lower()).strip("_")
    return ALIASES_CABECALHO.get(value, value)


def _abrir_csv(content):
    try:
        texto = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            texto = content.decode("cp1252")
        except UnicodeDecodeError as exc:
            raise ValueError("Não foi possível ler o CSV. Salve-o como UTF-8.") from exc

    sample = texto[:8192]
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
    except csv.Error:
        delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    return csv.reader(io.StringIO(texto, newline=""), delimiter=delimiter)


def _abrir_xlsx(content):
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            expanded_size = sum(item.file_size for item in archive.infolist())
            if expanded_size > 32 * 1024 * 1024:
                raise ValueError("O arquivo Excel descompactado excede o limite permitido.")
            if len(archive.infolist()) > 200:
                raise ValueError("O arquivo Excel contém componentes demais.")
    except zipfile.BadZipFile as exc:
        raise ValueError("O arquivo Excel está inválido ou corrompido.") from exc

    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    except (OSError, ValueError, zipfile.BadZipFile, InvalidFileException, KeyError) as exc:
        raise ValueError("Não foi possível abrir o arquivo Excel.") from exc

    sheet = workbook.active
    rows = []
    try:
        for row_number, cells in enumerate(sheet.iter_rows(), start=1):
            if any(cell.data_type == "f" for cell in cells):
                raise ValueError(
                    "A planilha contém fórmulas. Substitua-as pelos valores calculados antes de importar."
                )
            rows.append((row_number, [cell.value for cell in cells]))
            if row_number > MAX_PLANILHA_LINHAS + 1:
                raise ValueError(
                    "A planilha ultrapassa o limite de {} linhas de dados.".format(
                        MAX_PLANILHA_LINHAS
                    )
                )
    finally:
        workbook.close()
    return rows


def ler_planilha(content, filename):
    if not content:
        raise ValueError("Selecione uma planilha para importar.")
    if len(content) > MAX_PLANILHA_BYTES:
        raise ValueError("O arquivo ultrapassa o limite de 8 MB.")

    extension = os.path.splitext(filename or "")[1].lower()
    if extension == ".csv":
        rows = []
        try:
            reader = _abrir_csv(content)
            for row in reader:
                rows.append((reader.line_num, row))
                if len(rows) > MAX_PLANILHA_LINHAS + 1:
                    raise ValueError(
                        "A planilha ultrapassa o limite de {} linhas de dados.".format(
                            MAX_PLANILHA_LINHAS
                        )
                    )
        except csv.Error as exc:
            raise ValueError("O CSV contém linhas em formato inválido.") from exc
    elif extension == ".xlsx":
        rows = _abrir_xlsx(content)
    else:
        raise ValueError("Formato não suportado. Envie um arquivo .csv ou .xlsx.")

    if not rows:
        raise ValueError("A planilha está vazia.")

    header_row_number, headers_raw = rows[0]
    headers = []
    seen_headers = set()
    for header in headers_raw:
        if header is None or str(header).strip() == "":
            headers.append(None)
            continue
        header = _texto_cabecalho(header)
        if header not in CABECALHOS:
            raise ValueError("Coluna não reconhecida no cabeçalho: {}.".format(header))
        if header in seen_headers:
            raise ValueError("O cabeçalho contém a coluna {} mais de uma vez.".format(header))
        seen_headers.add(header)
        headers.append(header)

    missing_headers = CABECALHOS_OBRIGATORIOS - seen_headers
    if missing_headers:
        raise ValueError(
            "Colunas obrigatórias ausentes: {}.".format(
                ", ".join(sorted(missing_headers))
            )
        )

    data_rows = []
    for row_number, values in rows[1:]:
        if not any(value is not None and str(value).strip() for value in values):
            continue
        if len(values) > len(headers) and any(
            value is not None and str(value).strip()
            for value in values[len(headers):]
        ):
            data_rows.append({
                "linha": row_number,
                "erro_colunas": "A linha possui dados sem um cabeçalho correspondente.",
            })
            continue

        values_by_header = {}
        for index, value in enumerate(values[:len(headers)]):
            header = headers[index]
            if header is None:
                if value is not None and str(value).strip():
                    values_by_header["_coluna_sem_cabecalho"] = True
                continue
            values_by_header[header] = value
        data_rows.append({"linha": row_number, "valores": values_by_header})

        if len(data_rows) > MAX_PLANILHA_LINHAS:
            raise ValueError(
                "A planilha ultrapassa o limite de {} linhas de dados.".format(
                    MAX_PLANILHA_LINHAS
                )
            )

    if not data_rows:
        raise ValueError(
            "A planilha não contém linhas de dados abaixo do cabeçalho (linha {}).".format(
                header_row_number
            )
        )
    return data_rows


def _vazio(value):
    return value is None or (isinstance(value, str) and value.strip() == "")


def _texto_obrigatorio(value, label, max_length):
    text = str(value).strip() if value is not None else ""
    if not text:
        raise ValueError("{} é obrigatório.".format(label))
    if len(text) > max_length:
        raise ValueError("{} ultrapassa {} caracteres.".format(label, max_length))
    return text


def _numero(value, label, minimum, maximum):
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError("{} deve ser um número.".format(label)) from exc
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise ValueError(
            "{} deve estar entre {} e {}.".format(label, minimum, maximum)
        )
    return round(number, 2)


def _numero_chamada(value):
    try:
        number = float(str(value).strip().replace(",", "."))
    except (TypeError, ValueError) as exc:
        raise ValueError("Número de chamada deve ser um inteiro positivo.") from exc
    if not math.isfinite(number) or number < 1 or not number.is_integer():
        raise ValueError("Número de chamada deve ser um inteiro positivo.")
    return int(number)


def _booleano(value):
    normalized = unicodedata.normalize("NFKD", str(value).strip().lower())
    normalized = "".join(char for char in normalized if not unicodedata.combining(char))
    if normalized in {"sim", "s", "true", "1", "yes"}:
        return 1
    if normalized in {"nao", "n", "false", "0", "no"}:
        return 0
    raise ValueError("Participou da EAC deve ser Sim ou Não.")


def _data_situacao(value):
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    else:
        text = str(value).strip()
        parsed = None
        for date_format in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(text, date_format).date()
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError("Data deve estar no formato DD/MM/AA ou AAAA-MM-DD.")
    return parsed.strftime("%d/%m/%y")


def normalizar_linhas(data_rows):
    normalized_rows = []
    errors = []
    for source in data_rows:
        line = source["linha"]
        if source.get("erro_colunas"):
            errors.append({"linha": line, "mensagem": source["erro_colunas"]})
            continue
        values = source["valores"]
        if values.get("_coluna_sem_cabecalho"):
            errors.append({
                "linha": line,
                "mensagem": "Há um valor em uma coluna sem cabeçalho.",
            })
            continue

        try:
            turma = _texto_obrigatorio(values.get("turma"), "Turma", 20)
            if turma not in database.TURMAS_VALIDAS:
                raise ValueError(
                    "Turma inválida. Use apenas: {}.".format(
                        ", ".join(database.TURMAS_VALIDAS)
                    )
                )
            numero_chamada = _numero_chamada(values.get("numero_chamada"))
            nome = _texto_obrigatorio(values.get("nome"), "Nome", 200)
            materia = _texto_obrigatorio(values.get("materia"), "Matéria", 100)

            fields = {}
            for field in CAMPOS_NUMERICOS:
                value = values.get(field)
                if _vazio(value):
                    continue
                minimum, maximum = (6, 10) if field == "media_minima" else (0, 10)
                fields[field] = _numero(value, field.replace("_", " "), minimum, maximum)

            value = values.get("participou_eac")
            if not _vazio(value):
                fields["participou_eac"] = _booleano(value)
            if fields.get("nota_eac", 0) > 0 and "participou_eac" not in fields:
                fields["participou_eac"] = 1
            if fields.get("nota_eac", 0) > 0 and fields.get("participou_eac") == 0:
                raise ValueError("Informe Sim em Participou da EAC para lançar nota da EAC.")

            parecer = values.get("parecer")
            if not _vazio(parecer):
                parecer = str(parecer).strip()
                parecer_match = next(
                    (option for option in database.PARECER_OPCOES
                     if option.casefold() == parecer.casefold()),
                    None,
                )
                if parecer_match is None:
                    raise ValueError(
                        "Parecer inválido. Use uma das opções cadastradas no app."
                    )
                fields["parecer"] = parecer_match

            data_value = values.get("data_situacao")
            if not _vazio(data_value):
                fields["data_situacao"] = _data_situacao(data_value)

            normalized_rows.append({
                "linha": line,
                "turma": turma,
                "numero_chamada": numero_chamada,
                "nome": nome,
                "materia": materia,
                "campos": fields,
            })
        except ValueError as exc:
            errors.append({"linha": line, "mensagem": str(exc)})

    return normalized_rows, errors


def planejar_importacao(rows, conn):
    errors = []
    plan = []
    seen_records = set()
    seen_slot_names = {}
    seen_names_by_class = {}
    existing_names = {}
    for profile in conn.execute("SELECT id, nome FROM alunos").fetchall():
        existing_names.setdefault(profile["nome"].strip().casefold(), []).append(profile["id"])

    for row in rows:
        record_key = (
            row["turma"],
            row["numero_chamada"],
            row["materia"].casefold(),
        )
        if record_key in seen_records:
            errors.append({
                "linha": row["linha"],
                "mensagem": "Esta turma, chamada e matéria aparecem mais de uma vez na planilha.",
            })
            continue
        seen_records.add(record_key)

        slot_key = (row["turma"], row["numero_chamada"])
        previous_name = seen_slot_names.get(slot_key)
        if previous_name is not None and previous_name != row["nome"].casefold():
            errors.append({
                "linha": row["linha"],
                "mensagem": "A mesma chamada aparece com nomes diferentes na planilha.",
            })
            continue
        seen_slot_names[slot_key] = row["nome"].casefold()

        name_key = (row["turma"], row["nome"].casefold())
        previous_number = seen_names_by_class.get(name_key)
        if previous_number is not None and previous_number != row["numero_chamada"]:
            errors.append({
                "linha": row["linha"],
                "mensagem": "O mesmo aluno aparece com dois números de chamada na turma.",
            })
            continue
        seen_names_by_class[name_key] = row["numero_chamada"]

        slot = conn.execute(
            """
            SELECT t.id, t.aluno_id, a.nome
              FROM turmas_alunos AS t
              JOIN alunos AS a ON a.id = t.aluno_id
             WHERE t.turma = ? AND t.numero_chamada = ?
            """,
            (row["turma"], row["numero_chamada"]),
        ).fetchone()

        turma_aluno_id = None
        aluno_id = None
        if slot:
            if slot["nome"].strip().casefold() != row["nome"].casefold():
                errors.append({
                    "linha": row["linha"],
                    "mensagem": (
                        "O número de chamada já pertence a outro aluno nessa turma "
                        "({}).".format(slot["nome"])
                    ),
                })
                continue
            turma_aluno_id = slot["id"]
            aluno_id = slot["aluno_id"]
        else:
            profile_ids = existing_names.get(row["nome"].casefold(), [])
            if len(profile_ids) > 1:
                errors.append({
                    "linha": row["linha"],
                    "mensagem": "Há alunos com esse mesmo nome; confira a chamada antes de importar.",
                })
                continue
            if profile_ids:
                aluno_id = profile_ids[0]
                class_link = conn.execute(
                    """
                    SELECT id, numero_chamada
                      FROM turmas_alunos
                     WHERE aluno_id = ? AND turma = ?
                    """,
                    (aluno_id, row["turma"]),
                ).fetchone()
                if class_link and class_link["numero_chamada"] not in (
                    None,
                    row["numero_chamada"],
                ):
                    errors.append({
                        "linha": row["linha"],
                        "mensagem": (
                            "O aluno já está cadastrado nessa turma com a chamada {}."
                        ).format(class_link["numero_chamada"]),
                    })
                    continue
                if class_link:
                    turma_aluno_id = class_link["id"]

        registro_id = None
        if turma_aluno_id is not None:
            registro = conn.execute(
                """
                SELECT id FROM registros_academicos
                 WHERE turma_aluno_id = ? AND materia = ?
                """,
                (turma_aluno_id, row["materia"]),
            ).fetchone()
            if registro:
                registro_id = registro["id"]

        plan.append({
            "row": row,
            "aluno_id": aluno_id,
            "turma_aluno_id": turma_aluno_id,
            "registro_id": registro_id,
            "acao": "atualizar" if registro_id is not None else "criar",
        })

    return plan, errors


def aplicar_linha(conn, row):
    slot = conn.execute(
        """
        SELECT t.id, t.aluno_id, a.nome
          FROM turmas_alunos AS t
          JOIN alunos AS a ON a.id = t.aluno_id
         WHERE t.turma = ? AND t.numero_chamada = ?
        """,
        (row["turma"], row["numero_chamada"]),
    ).fetchone()

    if slot:
        if slot["nome"].strip().casefold() != row["nome"].casefold():
            raise ValueError("A chamada foi vinculada a outro aluno após a prévia.")
        turma_aluno_id = slot["id"]
        aluno_id = slot["aluno_id"]
    else:
        profile_rows = conn.execute(
            "SELECT id, nome FROM alunos"
        ).fetchall()
        matching_profiles = [
            profile for profile in profile_rows
            if profile["nome"].strip().casefold() == row["nome"].casefold()
        ]
        if len(matching_profiles) > 1:
            raise ValueError("O nome do aluno tornou-se ambíguo após a prévia.")

        if matching_profiles:
            aluno_id = matching_profiles[0]["id"]
        else:
            cursor = conn.execute("INSERT INTO alunos (nome) VALUES (?)", (row["nome"],))
            aluno_id = cursor.lastrowid

        class_link = conn.execute(
            """
            SELECT id, numero_chamada FROM turmas_alunos
             WHERE aluno_id = ? AND turma = ?
            """,
            (aluno_id, row["turma"]),
        ).fetchone()
        if class_link:
            if class_link["numero_chamada"] not in (None, row["numero_chamada"]):
                raise ValueError("O aluno foi vinculado a outra chamada após a prévia.")
            turma_aluno_id = class_link["id"]
            if class_link["numero_chamada"] is None:
                conn.execute(
                    """
                    UPDATE turmas_alunos
                       SET numero_chamada = ?, atualizado_em = datetime('now', 'localtime')
                     WHERE id = ?
                    """,
                    (row["numero_chamada"], turma_aluno_id),
                )
        else:
            cursor = conn.execute(
                """
                INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada)
                VALUES (?, ?, ?)
                """,
                (aluno_id, row["turma"], row["numero_chamada"]),
            )
            turma_aluno_id = cursor.lastrowid

    existing = conn.execute(
        """
        SELECT id FROM registros_academicos
         WHERE turma_aluno_id = ? AND materia = ?
        """,
        (turma_aluno_id, row["materia"]),
    ).fetchone()
    fields = row["campos"]

    if existing:
        if fields:
            assignments = ", ".join(
                "{} = ?".format(field) for field in fields
            )
            values = list(fields.values())
            values.extend((existing["id"],))
            conn.execute(
                """
                UPDATE registros_academicos
                   SET {}, atualizado_em = datetime('now', 'localtime')
                 WHERE id = ?
                """.format(assignments),
                values,
            )
        return "atualizados"

    values = {
        "media_minima": 6.0,
        "nota1": 0.0,
        "nota2": 0.0,
        "nota3": 0.0,
        "participou_eac": 0,
        "nota_eac": None,
        "parecer": None,
        "data_situacao": None,
    }
    values.update(fields)
    conn.execute(
        """
        INSERT INTO registros_academicos
            (turma_aluno_id, materia, media_minima, nota1, nota2, nota3,
             participou_eac, nota_eac, parecer, data_situacao)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            turma_aluno_id,
            row["materia"],
            values["media_minima"],
            values["nota1"],
            values["nota2"],
            values["nota3"],
            values["participou_eac"],
            values["nota_eac"],
            values["parecer"],
            values["data_situacao"],
        ),
    )
    return "criados"
