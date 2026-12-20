"""
app.py
Média Escolar — painel de acompanhamento de notas (back-end Flask + SQLite).

Fórmula da média anual (ponderada pelos trimestres):
    média = (1ºTri x 3 + 2ºTri x 3 + 3ºTri x 4) / 10

Regra de EAC (Estudo de Alcance de Conteúdo / recuperação final):
    Se o aluno realizou a EAC, compara-se a nota do 3º trimestre com a nota da EAC
    e usa-se a MAIOR das duas (entre as que têm valor) no lugar da nota do 3º
    trimestre para calcular a média final:
        nota3_efetiva = maior valor entre (nota3, nota_eac)
        média_final   = (nota1 x 3 + nota2 x 3 + nota3_efetiva x 4) / 10

Notas "sem valor":
    O número 0 (ou o campo vazio) é tratado como "nota ainda não lançada",
    nunca como uma nota real igual a zero. Por isso:
      - Uma nota 0/vazia nunca "vence" a comparação da EAC só por entrar no max().
      - Um aluno só recebe situação Aprovado/Reprovado quando as notas
        necessárias (1º e 2º trimestres, e o 3º trimestre OU a EAC) têm valor.
        Enquanto isso não acontece, a situação é "Incompleto" e o aluno fica
        de fora dos cálculos de taxa de aprovação e média geral.
    (Ajuste essa regra em `calcular_resultado()` caso sua escola use outro critério.)
"""

import csv
import hashlib
from io import BytesIO, StringIO
import os
import sqlite3
from xml.sax.saxutils import escape
from urllib.parse import urlsplit

from flask import Flask, jsonify, request, render_template, send_file, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge

import database
import planilha_importacao

app = Flask(__name__, template_folder=".", static_folder=None)
app.config["MAX_CONTENT_LENGTH"] = planilha_importacao.MAX_PLANILHA_BYTES + 64 * 1024

CONSULTA_REGISTROS = """
SELECT r.id, r.turma_aluno_id, t.aluno_id, a.nome, t.turma, t.numero_chamada,
       r.materia, r.media_minima, r.nota1, r.nota2, r.nota3, r.participou_eac,
       r.nota_eac, r.parecer, r.data_situacao, r.criado_em, r.atualizado_em
  FROM registros_academicos AS r
  JOIN turmas_alunos AS t ON t.id = r.turma_aluno_id
  JOIN alunos AS a ON a.id = t.aluno_id
"""

MEDIA_MINIMA_MIN = 6.0
MEDIA_MINIMA_MAX = 10.0
SITUACOES_VALIDAS = {"Aprovado", "Reprovado", "Incompleto"}


# ----------------------------------------------------------------------
# Regras de negócio
# ----------------------------------------------------------------------

def validar_media_minima(valor) -> float:
    try:
        media_minima = float(valor)
    except (TypeError, ValueError) as exc:
        raise ValueError("A média mínima deve ser um número entre 6 e 10.") from exc
    if not MEDIA_MINIMA_MIN <= media_minima <= MEDIA_MINIMA_MAX:
        raise ValueError("A média mínima deve estar entre 6 e 10.")
    return media_minima


def tem_valor(nota) -> bool:
    """0, vazio ou None contam como 'nota ainda não lançada' (sem valor)."""
    return nota is not None and nota > 0


def calcular_resultado(aluno: dict) -> dict:
    """Recebe uma linha de aluno (dict) e devolve o dict enriquecido com:
    media_anual, media_final, situacao, completo, eac_pendente, pontos_faltantes."""
    n1, n2, n3 = aluno["nota1"], aluno["nota2"], aluno["nota3"]
    media_minima = aluno["media_minima"]

    participou_eac = bool(aluno["participou_eac"])
    nota_eac = aluno["nota_eac"]

    # Candidatas a "nota do 3º trimestre efetiva": só entram as que têm valor real.
    candidatas_tri3 = []
    if tem_valor(n3):
        candidatas_tri3.append(n3)
    if participou_eac and tem_valor(nota_eac):
        candidatas_tri3.append(nota_eac)
    nota3_efetiva = max(candidatas_tri3) if candidatas_tri3 else 0

    # média_anual: referência "crua", sem considerar a EAC (só para exibição/relatório)
    media_anual = round((n1 * 3 + n2 * 3 + n3 * 4) / 10, 2)
    media_final = round((n1 * 3 + n2 * 3 + nota3_efetiva * 4) / 10, 2)

    # Só é possível decidir Aprovado/Reprovado quando 1º e 2º trimestres têm valor
    # e o 3º trimestre OU a EAC também têm valor.
    completo = tem_valor(n1) and tem_valor(n2) and len(candidatas_tri3) > 0

    if completo:
        aprovado = media_final >= media_minima
        situacao = "Aprovado" if aprovado else "Reprovado"
        eac_pendente = (not aprovado) and (not participou_eac)
        pontos_faltantes = round(max(0, media_minima - media_final), 2)
    else:
        situacao = "Incompleto"
        eac_pendente = False
        pontos_faltantes = None

    aluno = dict(aluno)
    aluno["media_anual"] = media_anual
    aluno["media_final"] = media_final
    aluno["completo"] = completo
    aluno["situacao"] = situacao
    aluno["eac_pendente"] = eac_pendente
    aluno["pontos_faltantes"] = pontos_faltantes
    return aluno


def row_to_dict(row: sqlite3.Row) -> dict:
    return {k: row[k] for k in row.keys()}


def adicionar_filtro_categoria(sql: str, params: list, categoria: str) -> str:
    filtros = {
        "eac": ("r.participou_eac = 1", []),
        "eac_reprovados": ("r.participou_eac = 1", []),
        "eac_pendentes": ("r.participou_eac = 0", []),
        "parecer": (
            "r.parecer IN (?, ?, ?, ?)",
            ["Satisfatório", "Parcialmente satisfatório", "Insatisfatório", "Parecer"],
        ),
        "transferidos": ("r.parecer = ?", ["Aluno(a) transferido(a)"]),
        "matriculados": ("r.parecer = ?", ["Matriculado(a)"]),
    }
    if not categoria:
        return sql
    if categoria not in filtros:
        raise ValueError("Categoria inválida.")

    condicao, valores = filtros[categoria]
    params.extend(valores)
    return f"{sql} AND {condicao}"


def filtrar_resultados_categoria(alunos: list, categoria: str) -> list:
    if categoria == "eac_reprovados":
        return [
            aluno for aluno in alunos
            if aluno["participou_eac"]
            and aluno["completo"]
            and aluno["situacao"] == "Reprovado"
        ]
    if categoria == "eac_pendentes":
        return [aluno for aluno in alunos if not aluno["participou_eac"]]
    return alunos


def filtrar_resultados_situacao(alunos: list, situacao: str) -> list:
    if not situacao:
        return alunos
    if situacao not in SITUACOES_VALIDAS:
        raise ValueError("Situação inválida.")
    return [aluno for aluno in alunos if aluno["situacao"] == situacao]


# ----------------------------------------------------------------------
# Páginas
# ----------------------------------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/style.css")
def stylesheet():
    return send_from_directory(app.root_path, "style.css", mimetype="text/css")


@app.route("/app.js")
def javascript():
    return send_from_directory(app.root_path, "app.js", mimetype="text/javascript")


@app.errorhandler(RequestEntityTooLarge)
def arquivo_muito_grande(_error):
    return jsonify({"erro": "O arquivo ultrapassa o limite de 8 MB."}), 413


def requisicao_mesma_origem():
    origem = request.headers.get("Origin")
    if not origem:
        return True
    origem_parsed = urlsplit(origem)
    return (
        origem_parsed.scheme == request.scheme
        and origem_parsed.netloc.lower() == request.host.lower()
    )


def ler_arquivo_importacao():
    uploaded_file = request.files.get("arquivo")
    if not uploaded_file or not uploaded_file.filename:
        raise ValueError("Selecione um arquivo CSV ou Excel.")

    content = uploaded_file.read(planilha_importacao.MAX_PLANILHA_BYTES + 1)
    if len(content) > planilha_importacao.MAX_PLANILHA_BYTES:
        raise ValueError("O arquivo ultrapassa o limite de 8 MB.")
    rows = planilha_importacao.ler_planilha(content, uploaded_file.filename)
    return rows, hashlib.sha256(content).hexdigest(), uploaded_file.filename


def preparar_importacao_com_conexao(data_rows, conn):
    rows, errors = planilha_importacao.normalizar_linhas(data_rows)
    plan, planning_errors = planilha_importacao.planejar_importacao(rows, conn)
    errors.extend(planning_errors)
    return rows, plan, errors


def preparar_importacao(data_rows):
    conn = database.get_connection()
    try:
        return preparar_importacao_com_conexao(data_rows, conn)
    finally:
        conn.close()


def resposta_previa_importacao(filename, file_hash, data_rows, plan, errors):
    created = sum(item["acao"] == "criar" for item in plan)
    updated = sum(item["acao"] == "atualizar" for item in plan)
    return {
        "arquivo": filename,
        "sha256": file_hash,
        "total_linhas": len(data_rows),
        "novos": created,
        "atualizacoes": updated,
        "erros": errors,
        "itens": [
            {
                "linha": item["row"]["linha"],
                "turma": item["row"]["turma"],
                "numero_chamada": item["row"]["numero_chamada"],
                "nome": item["row"]["nome"],
                "materia": item["row"]["materia"],
                "acao": item["acao"],
            }
            for item in plan
        ],
        "pode_aplicar": bool(plan) and not errors,
    }


@app.route("/api/importacao/modelo.csv", methods=["GET"])
def baixar_modelo_importacao():
    output = StringIO(newline="")
    writer = csv.writer(output, delimiter=";")
    writer.writerow(planilha_importacao.CABECALHOS)
    content = b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")
    return send_file(
        BytesIO(content),
        mimetype="text/csv",
        as_attachment=True,
        download_name="modelo_importacao_notas.csv",
    )


@app.route("/api/importacao/previsualizar", methods=["POST"])
def previsualizar_importacao():
    if not requisicao_mesma_origem():
        return jsonify({"erro": "Origem da solicitação não autorizada."}), 403
    try:
        data_rows, file_hash, filename = ler_arquivo_importacao()
        _rows, plan, errors = preparar_importacao(data_rows)
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400
    return jsonify(
        resposta_previa_importacao(filename, file_hash, data_rows, plan, errors)
    )


@app.route("/api/importacao/aplicar", methods=["POST"])
def aplicar_importacao():
    if not requisicao_mesma_origem():
        return jsonify({"erro": "Origem da solicitação não autorizada."}), 403
    try:
        data_rows, file_hash, _filename = ler_arquivo_importacao()
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400

    expected_hash = request.form.get("sha256", "")
    if not expected_hash or expected_hash != file_hash:
        return jsonify({
            "erro": "O arquivo mudou desde a prévia. Valide a planilha novamente."
        }), 409

    _rows, plan, errors = preparar_importacao(data_rows)
    if errors:
        return jsonify({
            "erro": "Corrija os problemas indicados na prévia antes de importar.",
            "erros": errors,
        }), 400
    if not plan:
        return jsonify({"erro": "A planilha não contém registros para importar."}), 400

    try:
        backup = database.create_backup()
    except (OSError, sqlite3.Error):
        app.logger.exception("Falha ao criar backup automático antes da importação.")
        return jsonify({
            "erro": "Não foi possível criar o backup. Nenhum dado foi importado."
        }), 500

    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _current_rows, current_plan, current_errors = preparar_importacao_com_conexao(
            data_rows, conn
        )
        if current_errors:
            conn.rollback()
            return jsonify({
                "erro": "Os dados mudaram após a prévia. Valide a planilha novamente.",
                "erros": current_errors,
                "backup": backup,
            }), 409

        created = 0
        updated = 0
        for item in current_plan:
            result = planilha_importacao.aplicar_linha(conn, item["row"])
            if result == "criados":
                created += 1
            else:
                updated += 1
        conn.commit()
        return jsonify({
            "ok": True,
            "criados": created,
            "atualizados": updated,
            "backup": backup,
        })
    except (sqlite3.Error, ValueError):
        conn.rollback()
        app.logger.exception("Falha durante a importação da planilha.")
        return jsonify({
            "erro": "A importação falhou e foi desfeita. O backup anterior foi preservado.",
            "backup": backup,
        }), 500
    finally:
        conn.close()


@app.route("/api/backups", methods=["GET"])
def listar_backups():
    return jsonify(database.list_backups())


@app.route("/api/backups", methods=["POST"])
def criar_backup():
    if not requisicao_mesma_origem():
        return jsonify({"erro": "Origem da solicitação não autorizada."}), 403
    try:
        backup = database.create_backup()
    except (OSError, sqlite3.Error):
        app.logger.exception("Falha ao criar cópia de segurança do banco.")
        return jsonify({"erro": "Não foi possível criar a cópia de segurança."}), 500
    return jsonify(backup), 201


@app.route("/api/backups/<backup_id>/restore", methods=["POST"])
def restaurar_backup(backup_id):
    if not requisicao_mesma_origem():
        return jsonify({"erro": "Origem da solicitação não autorizada."}), 403
    backup_path = database.get_backup_path(backup_id)
    if not backup_path or not os.path.isfile(backup_path):
        return jsonify({"erro": "Cópia de segurança não encontrada."}), 404

    try:
        database.validate_backup(backup_path)
    except ValueError as exc:
        return jsonify({"erro": str(exc)}), 400

    try:
        safety_backup = database.create_backup()
    except (OSError, sqlite3.Error):
        app.logger.exception("Falha ao criar cópia antes da restauração.")
        return jsonify({"erro": "Não foi possível preparar a cópia de segurança antes da restauração."}), 500

    try:
        database.restore_database(backup_path)
    except (OSError, sqlite3.Error, ValueError):
        app.logger.exception("Falha ao restaurar banco; tentando recuperar a cópia anterior.")
        safety_path = database.get_backup_path(safety_backup["id"])
        try:
            database.restore_database(safety_path)
        except (OSError, sqlite3.Error, ValueError):
            app.logger.exception("Falha ao recuperar a cópia automática anterior.")
            return jsonify({
                "erro": "A restauração falhou e a recuperação automática também. "
                        "A cópia anterior continua salva em data/backups.",
                "backup_seguro": safety_backup["id"],
            }), 500
        return jsonify({
            "erro": "A restauração falhou; os dados anteriores foram recuperados.",
            "backup_seguro": safety_backup["id"],
        }), 500

    return jsonify({"ok": True, "backup_seguro": safety_backup["id"]})


# ----------------------------------------------------------------------
# API — Alunos
# ----------------------------------------------------------------------

@app.route("/api/alunos", methods=["GET"])
def listar_alunos():
    busca = request.args.get("busca", "").strip()
    materia = request.args.get("materia", "").strip()
    turma = request.args.get("turma", "").strip()
    categoria = request.args.get("categoria", "").strip()
    situacao = request.args.get("situacao", "").strip()
    if turma and turma not in database.TURMAS_VALIDAS:
        return jsonify({"erro": "Turma inválida."}), 400

    sql = f"{CONSULTA_REGISTROS} WHERE 1=1"
    params = []

    if busca:
        sql += " AND a.nome LIKE ?"
        params.append(f"%{busca}%")
    if materia:
        sql += " AND r.materia = ?"
        params.append(materia)
    if turma:
        sql += " AND t.turma = ?"
        params.append(turma)

    try:
        sql = adicionar_filtro_categoria(sql, params, categoria)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    if categoria in ("eac_reprovados", "eac_pendentes"):
        sql += " ORDER BY t.turma COLLATE NOCASE ASC, a.nome COLLATE NOCASE ASC"
    else:
        sql += " ORDER BY a.nome COLLATE NOCASE ASC, r.materia COLLATE NOCASE ASC"

    conn = database.get_connection()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    alunos = [calcular_resultado(row_to_dict(r)) for r in rows]
    try:
        alunos = filtrar_resultados_categoria(alunos, categoria)
        alunos = filtrar_resultados_situacao(alunos, situacao)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    return jsonify(alunos)


@app.route("/api/alunos/<int:aluno_id>", methods=["GET"])
def obter_aluno(aluno_id):
    conn = database.get_connection()
    row = conn.execute(f"{CONSULTA_REGISTROS} WHERE r.id = ?", (aluno_id,)).fetchone()
    conn.close()
    if not row:
        return jsonify({"erro": "Aluno não encontrado"}), 404
    return jsonify(calcular_resultado(row_to_dict(row)))


@app.route("/api/estudantes", methods=["GET"])
def obter_estudante_por_chamada():
    turma = request.args.get("turma", "").strip()
    numero_chamada = request.args.get("numero_chamada", "").strip()
    if not turma or not numero_chamada:
        return jsonify({"erro": "Informe turma e numero_chamada."}), 400
    if turma not in database.TURMAS_VALIDAS:
        return jsonify({"erro": "Turma inválida."}), 400
    try:
        numero_chamada = int(numero_chamada)
        if numero_chamada < 1:
            raise ValueError
    except ValueError:
        return jsonify({"erro": "Número de chamada inválido."}), 400

    conn = database.get_connection()
    rows = conn.execute(
        """
        SELECT a.id, a.nome, t.turma, t.numero_chamada
          FROM turmas_alunos AS t
          JOIN alunos AS a ON a.id = t.aluno_id
         WHERE t.turma = ? AND t.numero_chamada = ?
        """,
        (turma, numero_chamada),
    ).fetchall()
    conn.close()
    return jsonify([row_to_dict(row) for row in rows])


@app.route("/api/alunos", methods=["POST"])
def criar_aluno():
    dados = request.get_json(force=True) or {}

    obrigatorios = ["nome", "materia", "turma", "numero_chamada"]
    faltando = [c for c in obrigatorios if not str(dados.get(c, "")).strip()]
    if faltando:
        return jsonify({"erro": f"Campos obrigatórios ausentes: {', '.join(faltando)}"}), 400

    try:
        numero_chamada = int(dados["numero_chamada"])
        if numero_chamada < 1:
            raise ValueError("O número de chamada deve ser maior que zero.")
    except (ValueError, TypeError) as e:
        return jsonify({"erro": f"Número de chamada inválido: {e}"}), 400

    nome = str(dados["nome"]).strip()
    materia = str(dados["materia"]).strip()
    turma = str(dados["turma"]).strip()
    if turma not in database.TURMAS_VALIDAS:
        return jsonify({"erro": "Turma inválida."}), 400
    try:
        media_minima = validar_media_minima(dados.get("media_minima", MEDIA_MINIMA_MIN))
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    parecer = dados.get("parecer") or None
    if parecer and parecer not in database.PARECER_OPCOES:
        return jsonify({"erro": f"Parecer inválido. Opções: {', '.join(database.PARECER_OPCOES)}"}), 400

    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        turma_aluno = conn.execute(
            """
            SELECT t.id, t.aluno_id, a.nome
              FROM turmas_alunos AS t
              JOIN alunos AS a ON a.id = t.aluno_id
             WHERE t.turma = ? AND t.numero_chamada = ?
            """,
            (turma, numero_chamada),
        ).fetchone()

        if turma_aluno:
            if turma_aluno["nome"] != nome:
                conn.rollback()
                return jsonify({"erro": "Esse número de chamada já está vinculado a outro aluno nessa turma."}), 409
            aluno_id = turma_aluno["aluno_id"]
            turma_aluno_id = turma_aluno["id"]
        else:
            aluno = conn.execute("SELECT id FROM alunos WHERE nome = ? ORDER BY id LIMIT 1", (nome,)).fetchone()
            aluno_id = aluno["id"] if aluno else None
            if aluno_id is None:
                cur = conn.execute("INSERT INTO alunos (nome) VALUES (?)", (nome,))
                aluno_id = cur.lastrowid

            turma_aluno = conn.execute(
                """
                SELECT id, numero_chamada
                  FROM turmas_alunos
                 WHERE aluno_id = ? AND turma = ?
                 ORDER BY id
                 LIMIT 1
                """,
                (aluno_id, turma),
            ).fetchone()
            if turma_aluno and turma_aluno["numero_chamada"] is None:
                turma_aluno_id = turma_aluno["id"]
                conn.execute(
                    """
                    UPDATE turmas_alunos
                       SET numero_chamada = ?, atualizado_em = datetime('now', 'localtime')
                     WHERE id = ?
                    """,
                    (numero_chamada, turma_aluno_id),
                )
            elif turma_aluno:
                conn.rollback()
                return jsonify({"erro": "Este aluno já tem outro número de chamada nessa turma."}), 409
            else:
                cur = conn.execute(
                    "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                    (aluno_id, turma, numero_chamada),
                )
                turma_aluno_id = cur.lastrowid

        existente = conn.execute(
            "SELECT id FROM registros_academicos WHERE turma_aluno_id = ? AND materia = ?",
            (turma_aluno_id, materia),
        ).fetchone()
        if existente:
            conn.rollback()
            return jsonify({"erro": "Este aluno já possui um registro nessa matéria e turma."}), 409

        cur = conn.execute(
            """
            INSERT INTO registros_academicos
                (turma_aluno_id, materia, media_minima, nota1, nota2, nota3,
                 participou_eac, nota_eac, parecer, data_situacao)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                turma_aluno_id,
                materia,
                media_minima,
                float(dados.get("nota1", 0) or 0),
                float(dados.get("nota2", 0) or 0),
                float(dados.get("nota3", 0) or 0),
                1 if dados.get("participou_eac") else 0,
                float(dados["nota_eac"]) if dados.get("nota_eac") not in (None, "") else None,
                parecer,
                (dados.get("data_situacao") or "").strip() or None,
            ),
        )
        conn.commit()
        row = conn.execute(
            f"{CONSULTA_REGISTROS} WHERE r.id = ?",
            (cur.lastrowid,),
        ).fetchone()
        return jsonify(calcular_resultado(row_to_dict(row))), 201
    except (ValueError, TypeError) as e:
        conn.rollback()
        return jsonify({"erro": f"Dados inválidos: {e}"}), 400
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"erro": "Não foi possível vincular esse número de chamada à turma."}), 409
    finally:
        conn.close()


@app.route("/api/alunos/<int:aluno_id>", methods=["PUT"])
def atualizar_aluno(aluno_id):
    dados = request.get_json(force=True) or {}

    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            f"{CONSULTA_REGISTROS} WHERE r.id = ?",
            (aluno_id,),
        ).fetchone()
        if not row:
            conn.rollback()
            return jsonify({"erro": "Aluno não encontrado"}), 404

        atual = row_to_dict(row)
        nome = str(dados.get("nome", atual["nome"])).strip()
        materia = str(dados.get("materia", atual["materia"])).strip()
        turma = str(dados.get("turma", atual["turma"])).strip()
        if turma not in database.TURMAS_VALIDAS:
            conn.rollback()
            return jsonify({"erro": "Turma inválida."}), 400
        numero_chamada = atual["numero_chamada"]
        if "numero_chamada" in dados and str(dados["numero_chamada"]).strip():
            numero_chamada = int(dados["numero_chamada"])
            if numero_chamada < 1:
                raise ValueError("O número de chamada deve ser maior que zero.")
        if not nome or not materia or not turma:
            raise ValueError("Nome, matéria e turma são obrigatórios.")

        parecer = dados.get("parecer", atual["parecer"]) or None
        if parecer and parecer not in database.PARECER_OPCOES:
            conn.rollback()
            return jsonify({"erro": f"Parecer inválido. Opções: {', '.join(database.PARECER_OPCOES)}"}), 400
        media_minima = validar_media_minima(
            dados.get("media_minima", atual["media_minima"])
        )

        destino = None
        if numero_chamada is not None:
            destino = conn.execute(
                """
                SELECT id, aluno_id
                  FROM turmas_alunos
                 WHERE turma = ? AND numero_chamada = ?
                """,
                (turma, numero_chamada),
            ).fetchone()
            if destino and destino["aluno_id"] != atual["aluno_id"]:
                conn.rollback()
                return jsonify({"erro": "Esse número de chamada já está vinculado a outro aluno nessa turma."}), 409

        if destino:
            turma_aluno_id = destino["id"]
        else:
            turma_atual = conn.execute(
                """
                SELECT id
                  FROM turmas_alunos
                 WHERE aluno_id = ? AND turma = ?
                 ORDER BY id
                 LIMIT 1
                """,
                (atual["aluno_id"], turma),
            ).fetchone()
            if turma_atual:
                turma_aluno_id = turma_atual["id"]
                conn.execute(
                    """
                    UPDATE turmas_alunos
                       SET numero_chamada = ?, atualizado_em = datetime('now', 'localtime')
                     WHERE id = ?
                    """,
                    (numero_chamada, turma_aluno_id),
                )
            else:
                cursor = conn.execute(
                    "INSERT INTO turmas_alunos (aluno_id, turma, numero_chamada) VALUES (?, ?, ?)",
                    (atual["aluno_id"], turma, numero_chamada),
                )
                turma_aluno_id = cursor.lastrowid

        duplicado = conn.execute(
            """
            SELECT id FROM registros_academicos
             WHERE turma_aluno_id = ? AND materia = ? AND id <> ?
            """,
            (turma_aluno_id, materia, aluno_id),
        ).fetchone()
        if duplicado:
            conn.rollback()
            return jsonify({"erro": "Este aluno já possui um registro nessa matéria e turma."}), 409

        conn.execute(
            "UPDATE alunos SET nome = ?, atualizado_em = datetime('now', 'localtime') WHERE id = ?",
            (nome, atual["aluno_id"]),
        )
        conn.execute(
            """
            UPDATE registros_academicos
               SET turma_aluno_id = ?, materia = ?, media_minima = ?,
                   nota1 = ?, nota2 = ?, nota3 = ?, participou_eac = ?, nota_eac = ?,
                   parecer = ?, data_situacao = ?, atualizado_em = datetime('now', 'localtime')
             WHERE id = ?
            """,
            (
                turma_aluno_id,
                materia,
                media_minima,
                float(dados.get("nota1", atual["nota1"]) or 0),
                float(dados.get("nota2", atual["nota2"]) or 0),
                float(dados.get("nota3", atual["nota3"]) or 0),
                1 if dados.get("participou_eac", atual["participou_eac"]) else 0,
                float(dados.get("nota_eac", atual["nota_eac"]))
                if dados.get("nota_eac", atual["nota_eac"]) not in (None, "")
                else None,
                parecer,
                (dados.get("data_situacao", atual["data_situacao"]) or "").strip() or None,
                aluno_id,
            ),
        )
        conn.commit()
        row = conn.execute(f"{CONSULTA_REGISTROS} WHERE r.id = ?", (aluno_id,)).fetchone()
        return jsonify(calcular_resultado(row_to_dict(row)))
    except (ValueError, TypeError) as e:
        conn.rollback()
        return jsonify({"erro": f"Dados inválidos: {e}"}), 400
    except sqlite3.IntegrityError:
        conn.rollback()
        return jsonify({"erro": "Não foi possível vincular esse número de chamada à turma."}), 409
    finally:
        conn.close()


@app.route("/api/alunos/edicao-lote", methods=["POST"])
def atualizar_alunos_em_lote():
    dados = request.get_json(silent=True)
    if not isinstance(dados, dict):
        return jsonify({"erro": "Envie os dados da edição em lote em formato JSON."}), 400

    campos_permitidos = {
        "ids", "nota1", "nota2", "nota3", "participou_eac", "nota_eac",
    }
    if set(dados) - campos_permitidos:
        return jsonify({"erro": "A edição em lote contém campos desconhecidos."}), 400

    ids = dados.get("ids")
    if not isinstance(ids, list) or not ids:
        return jsonify({"erro": "Selecione pelo menos um registro."}), 400
    if len(ids) > 2000:
        return jsonify({"erro": "A edição em lote aceita no máximo 2.000 registros."}), 400
    if any(isinstance(registro_id, bool) or not isinstance(registro_id, int) or registro_id < 1
           for registro_id in ids):
        return jsonify({"erro": "IDs de alunos inválidos."}), 400
    ids = list(dict.fromkeys(ids))

    try:
        notas = {
            campo: validar_nota_lote(campo, dados[campo])
            for campo in ("nota1", "nota2", "nota3")
            if campo in dados
        }
        participou_eac = dados.get("participou_eac")
        if participou_eac is not None and not isinstance(participou_eac, bool):
            raise ValueError("A participação na EAC deve ser verdadeira ou falsa.")
        nota_eac = (
            validar_nota_lote("nota_eac", dados["nota_eac"])
            if "nota_eac" in dados
            else None
        )
        if participou_eac is False and nota_eac is not None:
            raise ValueError("Não informe nota da EAC ao marcar que não participou.")
        if not notas and participou_eac is None and nota_eac is None:
            raise ValueError("Informe pelo menos uma nota ou atualização da EAC.")
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    set_clauses = [f"{campo} = ?" for campo in notas]
    valores = list(notas.values())
    if participou_eac is not None:
        set_clauses.append("participou_eac = ?")
        valores.append(1 if participou_eac else 0)
        if not participou_eac:
            set_clauses.append("nota_eac = NULL")
    elif nota_eac is not None:
        set_clauses.append("participou_eac = 1")
    if nota_eac is not None:
        set_clauses.append("nota_eac = ?")
        valores.append(nota_eac)
    set_clauses.append("atualizado_em = datetime('now', 'localtime')")

    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existentes = set()
        for inicio in range(0, len(ids), 500):
            lote_ids = ids[inicio:inicio + 500]
            placeholders = ",".join("?" for _ in lote_ids)
            existentes.update(
                row["id"] for row in conn.execute(
                    f"SELECT id FROM registros_academicos WHERE id IN ({placeholders})",
                    lote_ids,
                ).fetchall()
            )
        faltantes = [registro_id for registro_id in ids if registro_id not in existentes]
        if faltantes:
            conn.rollback()
            return jsonify({"erro": "Um ou mais registros selecionados não foram encontrados."}), 404

        atualizados = 0
        for inicio in range(0, len(ids), 500):
            lote_ids = ids[inicio:inicio + 500]
            placeholders = ",".join("?" for _ in lote_ids)
            cursor = conn.execute(
                f"""
                UPDATE registros_academicos
                   SET {", ".join(set_clauses)}
                 WHERE id IN ({placeholders})
                """,
                valores + lote_ids,
            )
            atualizados += cursor.rowcount
        conn.commit()
        return jsonify({"ok": True, "atualizados": atualizados})
    except sqlite3.DatabaseError:
        conn.rollback()
        app.logger.exception("Falha ao atualizar registros acadêmicos em lote.")
        return jsonify({"erro": "Não foi possível aplicar a edição em lote."}), 500
    finally:
        conn.close()


def validar_nota_lote(campo, valor):
    if isinstance(valor, bool):
        raise ValueError(f"A nota {campo} deve ser um número entre 0 e 10.")
    try:
        nota = float(valor)
    except (TypeError, ValueError) as e:
        raise ValueError(f"A nota {campo} deve ser um número entre 0 e 10.") from e
    if not 0 <= nota <= 10:
        raise ValueError(f"A nota {campo} deve estar entre 0 e 10.")
    return nota


@app.route("/api/alunos/<int:aluno_id>/eac", methods=["PUT"])
def registrar_eac(aluno_id):
    """Atalho só para lançar a nota da EAC (botão '+ EAC' da tela)."""
    dados = request.get_json(force=True) or {}
    if "nota_eac" not in dados:
        return jsonify({"erro": "Informe o campo nota_eac"}), 400

    conn = database.get_connection()
    row = conn.execute(f"{CONSULTA_REGISTROS} WHERE r.id = ?", (aluno_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"erro": "Aluno não encontrado"}), 404

    try:
        conn.execute(
            """
            UPDATE registros_academicos
               SET participou_eac = 1, nota_eac = ?, atualizado_em = datetime('now', 'localtime')
             WHERE id = ?
            """,
            (float(dados["nota_eac"]), aluno_id),
        )
        conn.commit()
        row = conn.execute(f"{CONSULTA_REGISTROS} WHERE r.id = ?", (aluno_id,)).fetchone()
        conn.close()
        return jsonify(calcular_resultado(row_to_dict(row)))
    except (ValueError, TypeError) as e:
        conn.close()
        return jsonify({"erro": f"Nota inválida: {e}"}), 400


@app.route("/api/eac/lista-salva", methods=["GET"])
def obter_lista_eac_salva():
    conn = database.get_connection()
    rows = conn.execute(
        f"""
        {CONSULTA_REGISTROS}
        JOIN eac_lista_salva AS lista ON lista.registro_id = r.id
        ORDER BY t.turma COLLATE NOCASE, a.nome COLLATE NOCASE, r.materia COLLATE NOCASE
        """
    ).fetchall()
    conn.close()
    alunos = [calcular_resultado(row_to_dict(row)) for row in rows]
    return jsonify({"total": len(alunos), "alunos": alunos})


@app.route("/api/eac/lista-salva", methods=["PUT"])
def salvar_lista_eac():
    dados = request.get_json(silent=True)
    if not isinstance(dados, dict) or set(dados) != {"ids"}:
        return jsonify({"erro": "Informe somente a lista de IDs selecionados."}), 400
    ids = dados["ids"]
    if not isinstance(ids, list) or not ids:
        return jsonify({"erro": "Selecione pelo menos um aluno que precise fazer a EAC."}), 400
    if len(ids) > 2000:
        return jsonify({"erro": "A lista aceita no máximo 2.000 registros."}), 400
    if any(isinstance(registro_id, bool) or not isinstance(registro_id, int) or registro_id < 1
           for registro_id in ids):
        return jsonify({"erro": "IDs de alunos inválidos."}), 400
    ids = list(dict.fromkeys(ids))

    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        registros = {}
        for inicio in range(0, len(ids), 500):
            lote_ids = ids[inicio:inicio + 500]
            placeholders = ",".join("?" for _ in lote_ids)
            rows = conn.execute(
                f"{CONSULTA_REGISTROS} WHERE r.id IN ({placeholders})",
                lote_ids,
            ).fetchall()
            for row in rows:
                registro = calcular_resultado(row_to_dict(row))
                registros[registro["id"]] = registro

        if len(registros) != len(ids):
            conn.rollback()
            return jsonify({"erro": "Um ou mais registros selecionados não foram encontrados."}), 404
        if any(registro["participou_eac"] for registro in registros.values()):
            conn.rollback()
            return jsonify({
                "erro": "A lista só pode conter alunos que ainda não realizaram a EAC."
            }), 409

        conn.execute("DELETE FROM eac_lista_salva")
        conn.executemany(
            "INSERT INTO eac_lista_salva (registro_id) VALUES (?)",
            [(registro_id,) for registro_id in ids],
        )
        conn.commit()
        return jsonify({"ok": True, "total": len(ids)})
    except sqlite3.DatabaseError:
        conn.rollback()
        app.logger.exception("Falha ao salvar a lista de EAC.")
        return jsonify({"erro": "Não foi possível salvar a lista de EAC."}), 500
    finally:
        conn.close()


@app.route("/api/eac/lista-salva", methods=["DELETE"])
def limpar_lista_eac_salva():
    conn = database.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        removidos = conn.execute("DELETE FROM eac_lista_salva").rowcount
        conn.commit()
        return jsonify({"ok": True, "removidos": removidos})
    except sqlite3.DatabaseError:
        conn.rollback()
        app.logger.exception("Falha ao limpar a lista salva de EAC.")
        return jsonify({"erro": "Não foi possível limpar a lista de EAC."}), 500
    finally:
        conn.close()


@app.route("/api/alunos/<int:aluno_id>", methods=["DELETE"])
def excluir_aluno(aluno_id):
    conn = database.get_connection()
    row = conn.execute("SELECT id FROM registros_academicos WHERE id = ?", (aluno_id,)).fetchone()
    if not row:
        conn.close()
        return jsonify({"erro": "Aluno não encontrado"}), 404
    conn.execute("DELETE FROM registros_academicos WHERE id = ?", (aluno_id,))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/alunos", methods=["DELETE"])
def excluir_todos_alunos():
    turma = request.args.get("turma", "").strip()
    if turma and turma not in database.TURMAS_VALIDAS:
        return jsonify({"erro": "Turma inválida."}), 400
    conn = database.get_connection()
    if turma:
        cur = conn.execute(
            """
            DELETE FROM registros_academicos
             WHERE turma_aluno_id IN (SELECT id FROM turmas_alunos WHERE turma = ?)
            """,
            (turma,),
        )
    else:
        cur = conn.execute("DELETE FROM registros_academicos")
    removidos = cur.rowcount
    conn.commit()
    conn.close()
    return jsonify({"removidos": removidos})


# ----------------------------------------------------------------------
# API — Filtros auxiliares (preenchem os <select> do front-end)
# ----------------------------------------------------------------------

@app.route("/api/materias", methods=["GET"])
def listar_materias():
    conn = database.get_connection()
    rows = conn.execute(
        "SELECT DISTINCT materia FROM registros_academicos ORDER BY materia"
    ).fetchall()
    conn.close()
    materias = sorted({r["materia"] for r in rows} | {"Ensino Religioso", "Geografia", "História"})
    return jsonify(materias)


@app.route("/api/turmas", methods=["GET"])
def listar_turmas():
    return jsonify(database.TURMAS_VALIDAS)


@app.route("/api/pareceres", methods=["GET"])
def listar_pareceres():
    """Opções fixas de classificação — o professor só escolhe, não escreve texto."""
    return jsonify(database.PARECER_OPCOES)


# ----------------------------------------------------------------------
# API — Estatísticas do painel (cards do topo)
# ----------------------------------------------------------------------

@app.route("/api/estatisticas", methods=["GET"])
def estatisticas():
    busca = request.args.get("busca", "").strip()
    materia = request.args.get("materia", "").strip()
    turma = request.args.get("turma", "").strip()
    categoria = request.args.get("categoria", "").strip()
    situacao = request.args.get("situacao", "").strip()
    if turma and turma not in database.TURMAS_VALIDAS:
        return jsonify({"erro": "Turma inválida."}), 400

    sql = f"{CONSULTA_REGISTROS} WHERE 1=1"
    params = []
    if busca:
        sql += " AND a.nome LIKE ?"
        params.append(f"%{busca}%")
    if materia:
        sql += " AND r.materia = ?"
        params.append(materia)
    if turma:
        sql += " AND t.turma = ?"
        params.append(turma)

    try:
        sql = adicionar_filtro_categoria(sql, params, categoria)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    conn = database.get_connection()
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    alunos = [calcular_resultado(row_to_dict(r)) for r in rows]
    try:
        alunos = filtrar_resultados_categoria(alunos, categoria)
        alunos = filtrar_resultados_situacao(alunos, situacao)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    total = len(alunos)
    completos = [a for a in alunos if a["completo"]]
    incompletos = total - len(completos)
    aprovados = sum(1 for a in completos if a["situacao"] == "Aprovado")
    fizeram_eac = sum(1 for a in alunos if a["participou_eac"])
    media_geral = round(sum(a["media_final"] for a in completos) / len(completos), 2) if completos else 0
    taxa_aprovacao = round((aprovados / len(completos)) * 100) if completos else 0

    return jsonify({
        "total_alunos": total,
        "avaliados": len(completos),
        "incompletos": incompletos,
        "aprovados": aprovados,
        "reprovados": len(completos) - aprovados,
        "media_geral": media_geral,
        "fizeram_eac": fizeram_eac,
        "taxa_aprovacao": taxa_aprovacao,
    })


# ----------------------------------------------------------------------
# Exportar PDF
# ----------------------------------------------------------------------

@app.route("/api/export/pdf", methods=["GET"])
def exportar_pdf():
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.units import cm
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle

    categoria = request.args.get("categoria", "").strip()
    if categoria == "eac_lista_salva":
        conn = database.get_connection()
        ids = [
            row["registro_id"]
            for row in conn.execute(
                "SELECT registro_id FROM eac_lista_salva ORDER BY salvo_em, registro_id"
            ).fetchall()
        ]
        conn.close()
        if not ids:
            ids = [0]
    else:
        ids = request.args.getlist("id")
    if ids and categoria != "eac_lista_salva":
        try:
            ids = list(dict.fromkeys(int(aluno_id) for aluno_id in ids))
        except ValueError:
            return jsonify({"erro": "IDs de alunos inválidos."}), 400
        if any(aluno_id < 1 for aluno_id in ids):
            return jsonify({"erro": "IDs de alunos inválidos."}), 400
    busca = request.args.get("busca", "").strip()
    materia = request.args.get("materia", "").strip()
    turma = request.args.get("turma", "").strip()
    situacao = request.args.get("situacao", "").strip()
    if turma and turma not in database.TURMAS_VALIDAS:
        return jsonify({"erro": "Turma inválida."}), 400

    sql = f"{CONSULTA_REGISTROS} WHERE 1=1"
    params = []
    if ids:
        placeholders = ", ".join("?" for _ in ids)
        sql += f" AND r.id IN ({placeholders})"
        params.extend(ids)
    if busca:
        sql += " AND a.nome LIKE ?"
        params.append(f"%{busca}%")
    if materia:
        sql += " AND r.materia = ?"
        params.append(materia)
    if turma:
        sql += " AND t.turma = ?"
        params.append(turma)
    if categoria != "eac_lista_salva":
        try:
            sql = adicionar_filtro_categoria(sql, params, categoria)
        except ValueError as e:
            return jsonify({"erro": str(e)}), 400
    if categoria in ("eac_reprovados", "eac_pendentes", "eac_lista_salva"):
        sql += " ORDER BY t.turma COLLATE NOCASE ASC, a.nome COLLATE NOCASE ASC"
    else:
        sql += " ORDER BY a.nome COLLATE NOCASE ASC, r.materia COLLATE NOCASE ASC"

    conn = database.get_connection()
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    alunos = [calcular_resultado(row_to_dict(r)) for r in rows]
    try:
        alunos = filtrar_resultados_categoria(alunos, categoria)
        alunos = filtrar_resultados_situacao(alunos, situacao)
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400

    buffer = BytesIO()
    relatorio_eac = categoria in ("eac_reprovados", "eac_pendentes", "eac_lista_salva")
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4 if relatorio_eac else landscape(A4),
        leftMargin=1 * cm,
        rightMargin=1 * cm,
        topMargin=1.2 * cm,
        bottomMargin=1.2 * cm,
    )
    styles = getSampleStyleSheet()
    estilo_celula = ParagraphStyle(
        "PdfCell",
        parent=styles["BodyText"],
        fontSize=8,
        leading=9,
    )
    estilo_celula_eac = ParagraphStyle(
        "EacPdfCell",
        parent=styles["BodyText"],
        fontSize=9,
        leading=11,
    )

    def celula_texto(valor, estilo=estilo_celula):
        return Paragraph(escape(str(valor)), estilo)

    def celula_texto_eac(valor):
        return celula_texto(valor, estilo_celula_eac)

    if relatorio_eac:
        estilo_titulo_eac = ParagraphStyle(
            "EacReportTitle",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            textColor=colors.HexColor("#15324b"),
            alignment=0,
            spaceAfter=6,
        )
        estilo_intro_eac = ParagraphStyle(
            "EacReportIntro",
            parent=styles["BodyText"],
            fontSize=10,
            leading=13,
            textColor=colors.HexColor("#425466"),
            spaceAfter=12,
        )
        estilo_turma_eac = ParagraphStyle(
            "EacReportClass",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=12,
            leading=15,
            textColor=colors.HexColor("#15324b"),
            backColor=colors.HexColor("#e8f1f8"),
            borderPadding=(6, 8, 6, 8),
            spaceBefore=5,
            spaceAfter=6,
        )
        estilo_cabecalho_eac = ParagraphStyle(
            "EacReportHeader",
            parent=estilo_celula,
            fontName="Helvetica-Bold",
            fontSize=8.5,
            leading=10,
            textColor=colors.HexColor("#15324b"),
            alignment=1,
        )
        pendentes_eac = categoria == "eac_pendentes"
        lista_eac_salva = categoria == "eac_lista_salva"
        titulo_eac = {
            "eac_pendentes": "Relatório de alunos que não fizeram a EAC",
            "eac_lista_salva": "Lista de alunos que não fizeram a prova do EAC",
            "eac_reprovados": "Relatório de alunos sem aprovação após EAC",
        }[categoria]
        observacao_eac = {
            "eac_pendentes": "Alunos sem registro de participação. A situação anual pode ser filtrada na tela.",
            "eac_lista_salva": "Relação dos alunos selecionados que não realizaram a prova de EAC/recuperação.",
            "eac_reprovados": "Observação: Aluno ou aluna reprovada.",
        }[categoria]
        elementos = [
            Paragraph(titulo_eac, estilo_titulo_eac),
            Paragraph(
                observacao_eac,
                estilo_intro_eac,
            ),
            Paragraph(
                f"Total de estudantes: {len(alunos)}",
                estilo_intro_eac,
            ),
        ]
        alunos_por_turma = {}
        for aluno in alunos:
            alunos_por_turma.setdefault(aluno["turma"], []).append(aluno)

        if pendentes_eac:
            cabecalho = [
                "Chamada", "Aluno(a)", "Matéria", "Situação anual", "Média atual",
                "Mínimo", "Pontos faltantes",
            ]
        elif lista_eac_salva:
            cabecalho = [
                "Chamada", "Aluno(a)", "Matéria", "Situação", "Média final",
                "Nota EAC",
            ]
        else:
            cabecalho = [
                "Chamada", "Aluno(a)", "Matéria", "Nota EAC", "Média final",
                "Mínimo", "Observação",
            ]
        for turma in sorted(alunos_por_turma, key=str.casefold):
            alunos_turma = alunos_por_turma[turma]
            elementos.append(Paragraph(
                f"Turma {escape(turma)}",
                estilo_turma_eac,
            ))
            dados_tabela: list[list[Paragraph]] = [[
                Paragraph(escape(valor), estilo_cabecalho_eac)
                for valor in cabecalho
            ]]
            for aluno in alunos_turma:
                if pendentes_eac:
                    dados_tabela.append([
                        celula_texto_eac(aluno["numero_chamada"] or "—"),
                        celula_texto_eac(aluno["nome"]),
                        celula_texto_eac(aluno["materia"]),
                        celula_texto_eac(aluno["situacao"]),
                        celula_texto_eac(f'{aluno["media_final"]:.2f}'.replace(".", ",")),
                        celula_texto_eac(f'{aluno["media_minima"]:.2f}'.replace(".", ",")),
                        celula_texto_eac(
                            f'{aluno["pontos_faltantes"]:.2f}'.replace(".", ",")
                            if aluno["pontos_faltantes"] is not None
                            else "—"
                        ),
                    ])
                elif lista_eac_salva:
                    dados_tabela.append([
                        celula_texto_eac(aluno["numero_chamada"] or "—"),
                        celula_texto_eac(aluno["nome"]),
                        celula_texto_eac(aluno["materia"]),
                        celula_texto_eac(aluno["situacao"]),
                        celula_texto_eac(f'{aluno["media_final"]:.2f}'.replace(".", ",")),
                        celula_texto_eac(
                            f'{aluno["nota_eac"]:.2f}'.replace(".", ",")
                            if aluno["nota_eac"] is not None and aluno["nota_eac"] > 0
                            else "—"
                        ),
                    ])
                else:
                    dados_tabela.append([
                        celula_texto_eac(aluno["numero_chamada"] or "—"),
                        celula_texto_eac(aluno["nome"]),
                        celula_texto_eac(aluno["materia"]),
                        celula_texto_eac(
                            f'{aluno["nota_eac"]:.2f}'.replace(".", ",")
                            if aluno["nota_eac"] is not None and aluno["nota_eac"] > 0
                            else "—"
                        ),
                        celula_texto_eac(f'{aluno["media_final"]:.2f}'.replace(".", ",")),
                        celula_texto_eac(f'{aluno["media_minima"]:.2f}'.replace(".", ",")),
                        celula_texto_eac("Aluno ou aluna reprovada"),
                    ])

            tabela = Table(
                dados_tabela,
                colWidths=(
                    [50, 120, 75, 75, 65, 55, 70]
                    if pendentes_eac
                    else [55, 155, 95, 75, 75, 65]
                    if lista_eac_salva
                    else [55, 125, 75, 52, 64, 55, 110]
                ),
                repeatRows=1,
            )
            tabela.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5edf4")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5df")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f8fb")]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (0, 1), (0, -1), "CENTER"),
                ("ALIGN", (3, 1), (5, -1), "CENTER"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]))
            elementos.append(tabela)
            elementos.append(Spacer(1, 0.3 * cm))
    else:
        estilo_titulo_relatorio = ParagraphStyle(
            "ResultsReportTitle",
            parent=styles["Title"],
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            textColor=colors.HexColor("#15324b"),
            alignment=0,
            spaceAfter=8,
        )
        estilo_turma_relatorio = ParagraphStyle(
            "ResultsReportClass",
            parent=styles["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=12,
            leading=15,
            textColor=colors.HexColor("#15324b"),
            backColor=colors.HexColor("#e8f1f8"),
            borderPadding=(6, 8, 6, 8),
            spaceBefore=5,
            spaceAfter=6,
        )
        estilo_cabecalho_relatorio = ParagraphStyle(
            "ResultsReportHeader",
            parent=estilo_celula,
            fontName="Helvetica-Bold",
            fontSize=8.5,
            leading=10,
            textColor=colors.HexColor("#15324b"),
            alignment=1,
        )
        elementos = [
            Paragraph("Média Escolar — Resultados dos Alunos", estilo_titulo_relatorio),
            Paragraph(f"Total de estudantes: {len(alunos)}", styles["BodyText"]),
            Spacer(1, 0.2 * cm),
        ]
        alunos_por_turma = {}
        for aluno in alunos:
            alunos_por_turma.setdefault(aluno["turma"], []).append(aluno)

        cabecalho = [
            "Nome", "Chamada", "Matéria", "N1", "N2", "N3", "Média anual",
            "EAC", "Média final", "Situação", "Parecer", "Data", "Observação",
        ]
        for turma in sorted(alunos_por_turma, key=str.casefold):
            alunos_turma = sorted(
                alunos_por_turma[turma],
                key=lambda aluno: (aluno["materia"].casefold(), aluno["nome"].casefold()),
            )
            elementos.append(Paragraph(
                f"Turma {escape(turma)}",
                estilo_turma_relatorio,
            ))
            dados_tabela: list[list[Paragraph]] = [[
                Paragraph(escape(valor), estilo_cabecalho_relatorio)
                for valor in cabecalho
            ]]
            for aluno in alunos_turma:
                dados_tabela.append([
                    celula_texto(aluno["nome"]),
                    celula_texto(aluno["numero_chamada"] or "—"),
                    celula_texto(aluno["materia"]),
                    celula_texto(
                        f'{aluno["nota1"]:.2f}'.replace(".", ",")
                        if aluno["nota1"] > 0 else "—"
                    ),
                    celula_texto(
                        f'{aluno["nota2"]:.2f}'.replace(".", ",")
                        if aluno["nota2"] > 0 else "—"
                    ),
                    celula_texto(
                        f'{aluno["nota3"]:.2f}'.replace(".", ",")
                        if aluno["nota3"] > 0 else "—"
                    ),
                    celula_texto(f'{aluno["media_anual"]:.2f}'.replace(".", ",")),
                    celula_texto(
                        f'{aluno["nota_eac"]:.2f}'.replace(".", ",")
                        if aluno["nota_eac"] is not None and aluno["nota_eac"] > 0
                        else "—"
                    ),
                    celula_texto(f'{aluno["media_final"]:.2f}'.replace(".", ",")),
                    celula_texto(aluno["situacao"]),
                    celula_texto(aluno.get("parecer") or "—"),
                    celula_texto(aluno.get("data_situacao") or "—"),
                    celula_texto(
                        "Aluno ou aluna reprovada"
                        if aluno["situacao"] == "Reprovado" else "—"
                    ),
                ])

            tabela = Table(
                dados_tabela,
                colWidths=[110, 60, 80, 35, 35, 35, 55, 35, 55, 55, 75, 45, 105],
                repeatRows=1,
            )
            tabela.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e5edf4")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5df")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f5f8fb")]),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (1, 1), (1, -1), "CENTER"),
                ("ALIGN", (3, 1), (8, -1), "CENTER"),
                ("LEFTPADDING", (0, 0), (-1, -1), 5),
                ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            elementos.append(tabela)
            elementos.append(Spacer(1, 0.3 * cm))
    doc.build(elementos)
    buffer.seek(0)

    nome_arquivo = (
        "lista_eac_salva.pdf" if categoria == "eac_lista_salva"
        else "alunos_sem_eac.pdf" if categoria == "eac_pendentes"
        else "resultados_alunos.pdf"
    )
    return send_file(buffer, mimetype="application/pdf",
                      as_attachment=True, download_name=nome_arquivo)


# ----------------------------------------------------------------------
if __name__ == "__main__":
    database.init_db()
    app.run(debug=True, port=5000)
