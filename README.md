# Média Escolar — Painel de Acompanhamento

Aplicação completa (back-end + front-end + banco local) para cadastrar notas de
alunos e acompanhar automaticamente a situação (Aprovado/Reprovado) de cada um,
inspirada no painel das imagens de referência.

## Stack

- **Back-end:** Python + Flask (API REST)
- **Banco de dados:** SQLite (arquivo local, criado automaticamente em `data/media_escolar.db`)
- **Front-end:** HTML + CSS + Bootstrap 5 + JavaScript puro (sem build step)
- **Exportação:** PDF gerado no servidor com ReportLab

## Fórmula da média anual

```
Média anual = (1º Trimestre × 3 + 2º Trimestre × 3 + 3º Trimestre × 4) / 10
```

Exatamente a fórmula informada: pesos 3, 3 e 4, dividido por 10 (soma dos pesos).

### Média mínima para aprovação

A média mínima aceita para aprovação pode ser configurada entre **6 e 10**
(inclusive). O formulário e a API validam esse intervalo.

### Regra de EAC (ajustável)

Se o aluno realiza a EAC (recuperação), comparam-se a nota do 3º trimestre e a
nota da EAC, e **a maior das duas** é usada no lugar da nota do 3º trimestre
para recalcular a média final:

```
nota3_efetiva = maior entre (Nota do 3º trimestre, Nota da EAC)
Média final   = (1º Trimestre × 3 + 2º Trimestre × 3 + nota3_efetiva × 4) / 10
```

Para mudar o critério, edite a função `calcular_resultado()` em `app.py` —
é o único lugar que precisa mudar.

### Notas sem valor (0 ou campo vazio)

O número **0** (ou o campo deixado em branco) é sempre tratado como **"nota
ainda não lançada"**, nunca como uma nota real igual a zero. Isso tem dois
efeitos práticos:

- Na comparação da EAC, uma nota 0/vazia nunca "vence" só por entrar na
  conta — só concorrem notas que realmente têm valor.
- Um aluno só recebe a situação **Aprovado** ou **Reprovado** quando o 1º e o
  2º trimestres têm valor **e** o 3º trimestre ou a EAC também têm valor.
  Enquanto isso não acontece, a situação aparece como **Incompleto** (badge
  cinza) e esse aluno fica de fora do cálculo da taxa de aprovação e da
  média geral do painel — assim as médias não ficam artificialmente baixas
  por causa de notas que simplesmente ainda não foram lançadas.

## Como executar

```bash
# 1. Entre na pasta do projeto
cd media_escolar

# 2. (Recomendado) crie um ambiente virtual
python -m venv venv
.\venv\Scripts\Activate.ps1     # PowerShell no Windows
# Se estiver no Prompt de Comando (cmd), use:
# venv\Scripts\activate.bat

# 3. Instale as dependências
pip install -r requirements.txt

# 4. Rode o servidor
python app.py
```

Acesse **http://localhost:5000** no navegador.

O banco `data/media_escolar.db` é criado automaticamente. O cadastro usa um
perfil central por aluno, vínculos de turma com número de chamada e registros
separados por matéria. As únicas turmas disponíveis são 60, 70, 80, 90 A e
90 B. Neste banco, os PDFs de chamada fornecidos foram importados para essas
turmas; as notas já existentes da turma 60 foram preservadas. Os demais
registros foram criados sem notas para cada matéria existente. Pareceres de
transferência e matrícula, com suas datas quando identificadas ao lado do nome
no PDF, foram replicados nos registros de todas as matérias.

## Backup e restauração

Use **Backup e restauração** no topo da tela para criar uma cópia local ou
restaurar uma das cópias disponíveis. Os arquivos ficam em `data/backups/`,
fora das rotas públicas do site. Antes de restaurar, o sistema salva
automaticamente o banco atual e valida a integridade, a estrutura e os vínculos
da cópia escolhida. Os backups não são enviados para a nuvem nem apagados
automaticamente.

## Importar notas por planilha

Na tela de acompanhamento, escolha **Importar planilha** e baixe o modelo CSV.
Também é possível enviar arquivos **.xlsx**. Cada linha representa um aluno em
uma matéria; para importar várias matérias do mesmo aluno, repita turma, chamada
e nome em uma linha por matéria.

As colunas obrigatórias são `turma`, `numero_chamada`, `nome` e `materia`.
Também podem ser informadas `media_minima`, `nota1`, `nota2`, `nota3`,
`participou_eac`, `nota_eac`, `parecer` e `data_situacao`. As notas aceitam
valores de 0 a 10; a média mínima aceita valores de 6 a 10. CSV aceita separador
vírgula ou ponto e vírgula; para notas com vírgula decimal, use ponto e vírgula.

Antes de gravar, a tela mostra uma prévia e aponta linhas inválidas ou chamadas
em conflito. A importação inteira é bloqueada se houver erro. Registros existentes
são identificados por turma, chamada e matéria; uma chamada que já pertença a
outro aluno não é alterada. Células opcionais vazias preservam os dados existentes;
use `0` para deixar uma nota como pendente. Um aluno/chamada ainda não cadastrado
é criado durante a importação.

Ao confirmar, o sistema cria automaticamente uma cópia em `data/backups/` antes
de aplicar os dados. As alterações são feitas em uma única transação: se alguma
falhar, todas são desfeitas. Arquivos CSV/XLSX têm limite de 8 MB e 2.000 linhas.

## Estrutura de pastas

```
media_escolar/
├── app.py                 # Rotas Flask + regras de cálculo da média
├── database.py             # Conexão, migrações e tabelas SQLite
├── planilha_importacao.py  # Leitura, validação e aplicação de planilhas
├── requirements.txt
├── index.html              # Painel (dashboard)
├── style.css               # Estilos do painel
├── app.js                  # Chamadas à API, renderização e formulário
└── data/
    ├── media_escolar.db    # criado automaticamente
    └── backups/            # criado ao gerar a primeira cópia
```

## Principais endpoints da API

| Método | Rota                        | Descrição                                   |
|--------|-----------------------------|----------------------------------------------|
| GET    | `/api/alunos`                | Lista alunos (filtros: `busca`, `materia`, `turma`, `situacao`: `Aprovado`, `Reprovado` ou `Incompleto`, e `categoria`: EAC, parecer, transferidos ou matriculados) |
| GET    | `/api/estudantes?turma=60&numero_chamada=1` | Localiza aluno pelo número de chamada |
| GET    | `/api/backups`                | Lista as cópias de segurança locais       |
| POST   | `/api/backups`                | Cria uma cópia de segurança                |
| POST   | `/api/backups/<id>/restore`   | Valida e restaura uma cópia selecionada    |
| GET    | `/api/importacao/modelo.csv` | Baixa o modelo de importação                |
| POST   | `/api/importacao/previsualizar` | Valida e mostra a prévia sem gravar      |
| POST   | `/api/importacao/aplicar`     | Cria backup e aplica a planilha validada    |
| POST   | `/api/alunos`                 | Cria registro por aluno, matéria, turma e número de chamada |
| PUT    | `/api/alunos/<id>`            | Atualiza um registro acadêmico              |
| POST   | `/api/alunos/edicao-lote`      | Atualiza notas e participação na EAC dos registros selecionados, atomicamente |
| PUT    | `/api/alunos/<id>/eac`        | Lança a nota da EAC                          |
| GET/PUT/DELETE | `/api/eac/lista-salva` | Consulta, salva ou limpa a lista de EAC selecionada |
| DELETE | `/api/alunos/<id>`            | Exclui um aluno                              |
| GET    | `/api/estatisticas`           | Dados dos cards do topo (aprovação, médias…) |
| GET    | `/api/materias` / `/api/turmas` | Valores distintos para os filtros           |
| GET    | `/api/export/pdf`             | Gera PDF com os mesmos filtros de busca/lista; aceita IDs repetidos em `id` para restringir aos alunos selecionados |

## Funcionalidades implementadas

- Perfil central do aluno compartilhado por matérias, com turma e número de chamada
- Registros acadêmicos independentes por matéria, turma e número de chamada
- Cadastro e edição de notas trimestrais e média mínima
- Edição em lote das notas trimestrais e participação/nota da EAC dos alunos selecionados; campos vazios preservam os valores existentes e as alterações são aplicadas em uma única transação
- Cálculo automático da média anual com os pesos 3/3/4
- Marcação de "Participou da EAC" com lançamento de nota e recálculo da situação
- Exibição da média final considerando a maior entre a nota do 3º trimestre e a EAC; mostra aprovação ou, se reprovado, a nota final e quantos pontos faltam para a média mínima
- Lista de resultados agrupada por matéria, com busca automática por nome (com debounce) e filtros combináveis de turma, matéria, situação (Aprovado/Reprovado/Notas pendentes) e categorias de EAC/parecer
- Categoria de alunos que não realizaram a EAC, incluindo situações anuais incompletas; filtros de matéria, turma e situação restringem a lista e o PDF inclui a situação anual
- Seleção de alunos sem EAC, com lista salva no banco, opção de substituir/limpar a seleção e PDF baixável por turma mesmo depois que os dados acadêmicos mudarem
- Cards do painel: alunos registrados, aprovados, média geral, taxa de aprovação, alunos que fizeram EAC
- Seleção individual ou em lote dos alunos visíveis; o PDF exporta os selecionados, ou, sem seleção, os resultados filtrados (inclui notas de EAC, situação, parecer e data da situação)
- Relatório em PDF de alunos reprovados após realizar a EAC, organizado por turma
- Importação de planilhas CSV/XLSX com prévia, validação por linha, atualização de registros existentes e backup automático antes de aplicar
- **Edição e exclusão de registros** — o botão 🗑 na lista de resultados exclui o aluno (com confirmação)
- **Classificação por parecer** — um seletor no formulário (não é texto livre) com as opções
  `Satisfatório`, `Parcialmente satisfatório`, `Insatisfatório` e `Aluno(a) transferido(a)`.
  É só escolher uma, não é preciso escrever nada. As opções ficam em `PARECER_OPCOES`,
  no topo de `database.py`, caso queira mudar os nomes ou adicionar outras categorias.

## Possíveis próximos passos

- Autenticação por professor/turma
- Gráficos de desempenho por turma
