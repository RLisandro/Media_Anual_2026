const API = "/api";

const el = (id) => document.getElementById(id);
const fmt = (n) => Number(n ?? 0).toFixed(2).replace(".", ",");
const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
}[char]));

let editandoId = null;
const alunosSelecionados = new Set();
let idsVisiveis = [];
let previaImportacao = null;
let buscaDebounce = null;
let alunosRequestId = 0;
let estatisticasRequestId = 0;
const eacNaoRealizaramDisponiveis = new Set();
let listaEacSalva = [];
let erroListaEacSalva = false;

// ---------------------------------------------------------------
// Inicialização
// ---------------------------------------------------------------
document.addEventListener("DOMContentLoaded", () => {
  carregarFiltros();
  carregarPareceres();
  carregarTudo();

  el("form-aluno").addEventListener("submit", salvarAluno);
  el("f-numero-chamada").addEventListener("blur", preencherNomePelaChamada);
  el("f-turma").addEventListener("change", preencherNomePelaChamada);
  el("btn-filtrar").addEventListener("click", carregarFiltrosImediatamente);
  el("busca").addEventListener("input", () => {
    clearTimeout(buscaDebounce);
    buscaDebounce = setTimeout(carregarTudo, 250);
  });
  el("busca").addEventListener("keydown", (e) => {
    if (e.key === "Enter") carregarFiltrosImediatamente();
  });
  el("filtro-materia").addEventListener("change", carregarTudo);
  el("filtro-turma").addEventListener("change", carregarTudo);
  el("filtro-situacao").addEventListener("change", carregarTudo);
  el("filtro-categoria").addEventListener("change", () => {
    eacNaoRealizaramDisponiveis.clear();
    carregarTudo();
  });
  el("selecionar-todos").addEventListener("change", selecionarTodosVisiveis);
  el("limpar-selecao").addEventListener("click", limparSelecao);
  el("btn-salvar-lista-eac").addEventListener("click", salvarListaEac);
  el("btn-pdf-lista-eac").addEventListener("click", baixarPdfListaEac);
  el("btn-limpar-lista-eac").addEventListener("click", limparListaEacSalva);
  el("form-edicao-lote").addEventListener("submit", editarSelecionadosEmLote);
  el("edicao-lote-modal").addEventListener("show.bs.modal", () => {
    el("edicao-lote-contagem").textContent = alunosSelecionados.size;
    definirStatusEdicaoLote("");
  });
  el("f-participou-eac").addEventListener("change", (e) => {
    el("f-nota-eac").classList.toggle("d-none", !e.target.checked);
  });
  el("btn-close-form").addEventListener("click", limparFormulario);
  el("btn-exportar-pdf").addEventListener("click", exportarPdf);
  el("btn-apagar-tudo").addEventListener("click", apagarTudo);
  el("backup-modal").addEventListener("show.bs.modal", carregarBackups);
  el("btn-criar-backup").addEventListener("click", criarBackup);
  el("btn-atualizar-backups").addEventListener("click", carregarBackups);
  el("btn-restaurar-backup").addEventListener("click", restaurarBackup);
  el("btn-validar-importacao").addEventListener("click", previsualizarImportacao);
  el("btn-aplicar-importacao").addEventListener("click", aplicarImportacao);
  el("import-file").addEventListener("change", limparPreviaImportacao);
  el("import-modal").addEventListener("hidden.bs.modal", () => {
    el("import-file").value = "";
    limparPreviaImportacao();
  });
  carregarListaEacSalva();
  el("btn-toggle-sidebar").addEventListener("click", () => {
    document.querySelector(".app-shell").classList.toggle("sidebar-hidden");
  });

  const btnTheme = el("btn-toggle-theme");
  const aplicarTema = (escuro) => {
    document.body.classList.toggle("dark-mode", escuro);
    btnTheme.textContent = escuro ? "☀️" : "🌙";
  };
  aplicarTema(localStorage.getItem("tema") === "dark");
  btnTheme.addEventListener("click", () => {
    const escuro = !document.body.classList.contains("dark-mode");
    localStorage.setItem("tema", escuro ? "dark" : "light");
    aplicarTema(escuro);
  });
});

function carregarTudo() {
  carregarEstatisticas();
  carregarAlunos();
}

function carregarFiltrosImediatamente() {
  clearTimeout(buscaDebounce);
  buscaDebounce = null;
  carregarTudo();
}

// ---------------------------------------------------------------
// Filtros (selects de matéria / turma)
// ---------------------------------------------------------------
async function carregarFiltros() {
  const [materias, turmas] = await Promise.all([
    fetch(`${API}/materias`).then((r) => r.json()),
    fetch(`${API}/turmas`).then((r) => r.json()),
  ]);

  const selMateria = el("filtro-materia");
  const materiaAtual = selMateria.value;
  selMateria.innerHTML = "";
  selMateria.add(new Option("Todas as matérias", ""));
  materias.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m; opt.textContent = m;
    selMateria.appendChild(opt);
  });
  if (materias.includes(materiaAtual)) selMateria.value = materiaAtual;

  const selTurma = el("filtro-turma");
  const turmaAtual = selTurma.value;
  selTurma.innerHTML = "";
  selTurma.add(new Option("Todas as turmas", ""));
  turmas.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t; opt.textContent = t;
    selTurma.appendChild(opt);
  });
  if (turmas.includes(turmaAtual)) selTurma.value = turmaAtual;
}

async function carregarPareceres() {
  const opcoes = await fetch(`${API}/pareceres`).then((r) => r.json());
  const sel = el("f-parecer");
  opcoes.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p; opt.textContent = p;
    sel.appendChild(opt);
  });
}

function definirStatusBackup(mensagem, erro = false) {
  const status = el("backup-status");
  status.textContent = mensagem;
  status.className = `small mt-3 ${erro ? "text-danger" : "text-success"}`;
}

function tamanhoBackup(bytes) {
  if (bytes < 1024) return `${bytes} bytes`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

async function carregarBackups() {
  const select = el("backup-select");
  const restaurar = el("btn-restaurar-backup");
  try {
    const response = await fetch(`${API}/backups`);
    const backups = await response.json();
    if (!response.ok) throw new Error(backups.erro || "Não foi possível listar os backups.");

    select.innerHTML = "";
    if (backups.length === 0) {
      select.add(new Option("Nenhuma cópia disponível", ""));
      restaurar.disabled = true;
      return;
    }

    backups.forEach((backup) => {
      const option = new Option(
        `${backup.created_at} — ${tamanhoBackup(backup.size_bytes)}`,
        backup.id,
      );
      select.add(option);
    });
    restaurar.disabled = false;
  } catch (error) {
    select.innerHTML = "";
    select.add(new Option("Falha ao carregar as cópias", ""));
    restaurar.disabled = true;
    definirStatusBackup(error.message, true);
  }
}

async function criarBackup() {
  const botao = el("btn-criar-backup");
  botao.disabled = true;
  try {
    const response = await fetch(`${API}/backups`, { method: "POST" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível criar o backup.");
    await carregarBackups();
    definirStatusBackup(`Cópia criada: ${result.created_at} (${tamanhoBackup(result.size_bytes)}).`);
  } catch (error) {
    definirStatusBackup(error.message, true);
  } finally {
    botao.disabled = false;
  }
}

async function restaurarBackup() {
  const backupId = el("backup-select").value;
  if (!backupId) return;
  const confirmado = confirm(
    "A restauração substituirá os dados atuais. Uma cópia do banco atual será criada antes. Deseja continuar?",
  );
  if (!confirmado) return;

  const botao = el("btn-restaurar-backup");
  botao.disabled = true;
  try {
    const response = await fetch(
      `${API}/backups/${encodeURIComponent(backupId)}/restore`,
      { method: "POST" },
    );
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível restaurar o backup.");
    alert("Backup restaurado. O banco anterior foi salvo como cópia de segurança.");
    window.location.reload();
  } catch (error) {
    definirStatusBackup(error.message, true);
  } finally {
    botao.disabled = !el("backup-select").value;
  }
}

function definirStatusImportacao(mensagem, erro = false) {
  const status = el("import-status");
  status.textContent = mensagem;
  status.className = `small mt-3 ${erro ? "text-danger" : "text-success"}`;
}

function limparPreviaImportacao() {
  previaImportacao = null;
  el("import-preview").classList.add("d-none");
  el("btn-aplicar-importacao").disabled = true;
  el("import-status").textContent = "";
}

function renderizarPreviaImportacao(resultado) {
  const preview = el("import-preview");
  const summary = el("import-summary");
  const errorsWrap = el("import-errors-wrap");
  const errorsList = el("import-errors");
  const itemsWrap = el("import-items-wrap");
  const itemsBody = el("import-items");
  const applyButton = el("btn-aplicar-importacao");

  preview.classList.remove("d-none");
  summary.textContent =
    `${resultado.total_linhas} linha(s): ${resultado.novos} registro(s) novo(s), ` +
    `${resultado.atualizacoes} atualização(ões) e ${resultado.erros.length} problema(s).`;

  errorsList.replaceChildren();
  errorsWrap.classList.toggle("d-none", resultado.erros.length === 0);
  resultado.erros.forEach((erro) => {
    const item = document.createElement("li");
    item.textContent = `Linha ${erro.linha}: ${erro.mensagem}`;
    errorsList.appendChild(item);
  });

  itemsBody.replaceChildren();
  itemsWrap.classList.toggle("d-none", resultado.itens.length === 0);
  resultado.itens.slice(0, 50).forEach((item) => {
    const row = document.createElement("tr");
    [
      item.linha,
      item.turma,
      item.numero_chamada,
      item.nome,
      item.materia,
      item.acao === "criar" ? "Criar" : "Atualizar",
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.appendChild(cell);
    });
    itemsBody.appendChild(row);
  });
  el("import-items-count").textContent = resultado.itens.length > 50
    ? `Prévia de até 50 dos ${resultado.itens.length} registros válidos:`
    : "Registros identificados:";

  applyButton.disabled = !resultado.pode_aplicar;
  definirStatusImportacao(
    resultado.pode_aplicar
      ? "Prévia pronta. A planilha ainda não alterou nenhum dado."
      : "Ajuste os problemas acima e valide o arquivo novamente.",
    !resultado.pode_aplicar,
  );
}

async function previsualizarImportacao() {
  const arquivo = el("import-file").files[0];
  if (!arquivo) {
    definirStatusImportacao("Selecione um arquivo CSV ou Excel primeiro.", true);
    return;
  }

  const button = el("btn-validar-importacao");
  button.disabled = true;
  previaImportacao = null;
  el("import-preview").classList.add("d-none");
  el("btn-aplicar-importacao").disabled = true;
  definirStatusImportacao("Lendo e validando a planilha...");

  try {
    const body = new FormData();
    body.append("arquivo", arquivo);
    const response = await fetch(`${API}/importacao/previsualizar`, {
      method: "POST",
      body,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível validar a planilha.");
    if (el("import-file").files[0] !== arquivo) return;
    previaImportacao = { arquivo, sha256: result.sha256, resultado: result };
    renderizarPreviaImportacao(result);
  } catch (error) {
    definirStatusImportacao(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function aplicarImportacao() {
  if (!previaImportacao || el("import-file").files[0] !== previaImportacao.arquivo) {
    definirStatusImportacao("Valide novamente o arquivo antes de importar.", true);
    el("btn-aplicar-importacao").disabled = true;
    return;
  }

  const confirmado = confirm(
    "Um backup será criado antes da importação. Linhas novas serão adicionadas e registros existentes serão atualizados. Deseja continuar?",
  );
  if (!confirmado) return;

  const button = el("btn-aplicar-importacao");
  button.disabled = true;
  definirStatusImportacao("Criando backup e aplicando os registros...");
  try {
    const body = new FormData();
    body.append("arquivo", previaImportacao.arquivo);
    body.append("sha256", previaImportacao.sha256);
    const response = await fetch(`${API}/importacao/aplicar`, {
      method: "POST",
      body,
    });
    const result = await response.json();
    if (!response.ok) {
      if (result.erros) {
        renderizarPreviaImportacao({
          ...previaImportacao.resultado,
          erros: result.erros,
          pode_aplicar: false,
        });
      }
      throw new Error(result.erro || "A importação não foi concluída.");
    }

    bootstrap.Modal.getOrCreateInstance(el("import-modal")).hide();
    alert(
      `Importação concluída: ${result.criados} registro(s) criado(s), ` +
      `${result.atualizados} atualizado(s). Backup salvo em ${result.backup.id}.`,
    );
    try {
      await carregarFiltros();
      carregarTudo();
    } catch (error) {
      alert(`A importação foi concluída, mas a tela não atualizou: ${error.message}`);
    }
  } catch (error) {
    definirStatusImportacao(error.message, true);
    button.disabled = false;
  }
}

function parametrosFiltro() {
  const params = new URLSearchParams();
  const busca = el("busca").value.trim();
  const materia = el("filtro-materia").value;
  const turma = el("filtro-turma").value;
  const situacao = el("filtro-situacao").value;
  const categoria = el("filtro-categoria").value;
  if (busca) params.set("busca", busca);
  if (materia) params.set("materia", materia);
  if (turma) params.set("turma", turma);
  if (situacao) params.set("situacao", situacao);
  if (categoria) params.set("categoria", categoria);
  return params;
}

// ---------------------------------------------------------------
// Estatísticas (cards do topo)
// ---------------------------------------------------------------
async function carregarEstatisticas() {
  const requestId = ++estatisticasRequestId;
  const params = parametrosFiltro();
  const stats = await fetch(`${API}/estatisticas?${params}`).then((r) => r.json());
  if (requestId !== estatisticasRequestId) return;

  el("stat-total").textContent = stats.total_alunos;
  el("stat-aprovados").textContent = stats.aprovados;
  el("stat-aprovados-pct").textContent = `${stats.taxa_aprovacao}%`;
  el("stat-media").textContent = fmt(stats.media_geral);
  el("stat-eac").textContent = stats.fizeram_eac;
  el("stat-eac-de").textContent = `de ${stats.total_alunos} alunos`;
  el("stat-taxa").textContent = `${stats.taxa_aprovacao}%`;
  el("stat-aprovados-de").textContent = stats.incompletos > 0
    ? `${stats.aprovados} de ${stats.avaliados} avaliados (${stats.incompletos} com notas pendentes)`
    : `${stats.aprovados} de ${stats.avaliados} alunos`;
  el("nav-count").textContent = stats.total_alunos;
}

// ---------------------------------------------------------------
// Lista de alunos agrupada por matéria
// ---------------------------------------------------------------
async function carregarAlunos() {
  const requestId = ++alunosRequestId;
  const params = parametrosFiltro();
  const alunos = await fetch(`${API}/alunos?${params}`).then((r) => r.json());
  if (requestId !== alunosRequestId) return;
  idsVisiveis = alunos.map((aluno) => aluno.id);
  if (el("filtro-categoria").value === "eac_pendentes") {
    alunos.forEach((aluno) => eacNaoRealizaramDisponiveis.add(aluno.id));
  }

  el("contagem-resultado").textContent = `${alunos.length} aluno${alunos.length === 1 ? "" : "s"} encontrado${alunos.length === 1 ? "" : "s"}`;

  const container = el("grupos-materia");
  container.innerHTML = "";
  atualizarControlesSelecao();
  atualizarControlesListaEac();

  if (alunos.length === 0) {
    container.innerHTML = `<div class="vazio-msg">Nenhum aluno encontrado para os filtros selecionados.</div>`;
    return;
  }

  const grupos = {};
  alunos.forEach((a) => {
    grupos[a.materia] = grupos[a.materia] || [];
    grupos[a.materia].push(a);
  });

  Object.keys(grupos).sort().forEach((materia) => {
    const lista = grupos[materia];
    const mediaTurma = (lista.reduce((s, a) => s + a.media_final, 0) / lista.length) || 0;

    const header = document.createElement("div");
    header.className = "materia-header";
    header.innerHTML = `
      <span class="materia-pill">${escapeHtml(materia)}</span>
      <span class="materia-count">${lista.length} aluno${lista.length === 1 ? "" : "s"}</span>
      <span class="materia-count ms-auto">Média da turma: <strong>${fmt(mediaTurma)}</strong></span>
    `;
    container.appendChild(header);

    lista.forEach((a) => container.appendChild(renderAluno(a)));
  });
  atualizarControlesSelecao();
}

function atualizarControlesSelecao() {
  const quantidade = alunosSelecionados.size;
  el("contagem-selecionados").textContent = `${quantidade} selecionado${quantidade === 1 ? "" : "s"}`;
  el("limpar-selecao").disabled = quantidade === 0;
  el("btn-edicao-lote").disabled = quantidade === 0;

  const selecionadosVisiveis = idsVisiveis.filter((id) => alunosSelecionados.has(id)).length;
  const selecionarTodos = el("selecionar-todos");
  selecionarTodos.disabled = idsVisiveis.length === 0;
  selecionarTodos.checked = idsVisiveis.length > 0 && selecionadosVisiveis === idsVisiveis.length;
  selecionarTodos.indeterminate = selecionadosVisiveis > 0 && selecionadosVisiveis < idsVisiveis.length;

  document.querySelectorAll(".aluno-select").forEach((checkbox) => {
    checkbox.checked = alunosSelecionados.has(Number(checkbox.dataset.alunoId));
  });
  atualizarControlesListaEac();
}

function selecionarTodosVisiveis(evento) {
  idsVisiveis.forEach((id) => {
    if (evento.target.checked) {
      alunosSelecionados.add(id);
    } else {
      alunosSelecionados.delete(id);
    }
  });
  atualizarControlesSelecao();
}

function limparSelecao() {
  alunosSelecionados.clear();
  atualizarControlesSelecao();
}

function atualizarControlesListaEac() {
  const categoriaSemEac = el("filtro-categoria").value === "eac_pendentes";
  const totalSalvo = listaEacSalva.length;
  const selecionadosEac = Array.from(alunosSelecionados)
    .filter((id) => eacNaoRealizaramDisponiveis.has(id)).length;
  const controles = el("eac-lista-controles");
  const visivel = categoriaSemEac || totalSalvo > 0 || erroListaEacSalva;

  controles.classList.toggle("d-none", !visivel);
  controles.classList.toggle("d-flex", visivel);
  el("eac-lista-total").textContent = totalSalvo;
  el("btn-salvar-lista-eac").classList.toggle("d-none", !categoriaSemEac);
  el("btn-salvar-lista-eac").disabled = selecionadosEac === 0;
  el("eac-lista-aviso-substituicao").classList.toggle(
    "d-none",
    !categoriaSemEac || totalSalvo === 0,
  );
  el("btn-pdf-lista-eac").disabled = totalSalvo === 0;
  el("btn-limpar-lista-eac").disabled = totalSalvo === 0;
  el("eac-lista-detalhes").classList.toggle("d-none", totalSalvo === 0);
}

function definirStatusListaEac(mensagem, erro = false) {
  const status = el("eac-lista-status");
  status.textContent = mensagem;
  status.className = `small ${erro ? "text-danger" : "text-success"}`;
}

async function carregarListaEacSalva() {
  try {
    const response = await fetch(`${API}/eac/lista-salva`);
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível carregar a lista salva.");

    listaEacSalva = result.alunos;
    erroListaEacSalva = false;
    const nomes = el("eac-lista-alunos");
    nomes.replaceChildren();
    listaEacSalva.forEach((aluno) => {
      const item = document.createElement("li");
      item.textContent =
        `Turma ${aluno.turma} · Chamada ${aluno.numero_chamada ?? "—"} · ` +
        `${aluno.nome} — ${aluno.materia}`;
      nomes.appendChild(item);
    });
    atualizarControlesListaEac();
    definirStatusListaEac("");
  } catch (error) {
    erroListaEacSalva = true;
    atualizarControlesListaEac();
    definirStatusListaEac(error.message, true);
  }
}

async function salvarListaEac() {
  const ids = Array.from(alunosSelecionados)
    .filter((id) => eacNaoRealizaramDisponiveis.has(id));
  if (ids.length === 0) {
    definirStatusListaEac("Selecione alunos na categoria de EAC pendente antes de salvar.", true);
    return;
  }
  if (
    listaEacSalva.length > 0 &&
    !confirm(`A lista salva atual (${listaEacSalva.length} registro(s)) será substituída. Deseja continuar?`)
  ) {
    return;
  }

  const button = el("btn-salvar-lista-eac");
  button.disabled = true;
  try {
    const response = await fetch(`${API}/eac/lista-salva`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids }),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível salvar a lista.");

    alunosSelecionados.clear();
    atualizarControlesSelecao();
    await carregarListaEacSalva();
    definirStatusListaEac(`Lista salva com ${result.total} registro(s).`);
  } catch (error) {
    definirStatusListaEac(error.message, true);
  } finally {
    atualizarControlesListaEac();
  }
}

function baixarPdfListaEac() {
  window.open(`${API}/export/pdf?categoria=eac_lista_salva`, "_blank");
}

async function limparListaEacSalva() {
  if (!confirm("Deseja limpar a lista salva de EAC?")) return;
  const button = el("btn-limpar-lista-eac");
  button.disabled = true;
  try {
    const response = await fetch(`${API}/eac/lista-salva`, { method: "DELETE" });
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível limpar a lista salva.");
    await carregarListaEacSalva();
    const mensagem = `Lista removida (${result.removidos} registro(s)).`;
    definirStatusListaEac(mensagem);
    if (el("filtro-categoria").value !== "eac_pendentes") alert(mensagem);
  } catch (error) {
    definirStatusListaEac(error.message, true);
  } finally {
    button.disabled = listaEacSalva.length === 0;
  }
}

function definirStatusEdicaoLote(mensagem, erro = false) {
  const status = el("edicao-lote-status");
  status.textContent = mensagem;
  status.className = `small mt-3 ${erro ? "text-danger" : "text-success"}`;
}

async function editarSelecionadosEmLote(evento) {
  evento.preventDefault();
  const payload = { ids: Array.from(alunosSelecionados) };

  ["nota1", "nota2", "nota3"].forEach((campo) => {
    const valor = el(`lote-${campo}`).value;
    if (valor !== "") payload[campo] = Number(valor);
  });

  const participouEac = el("lote-participou-eac").value;
  if (participouEac) payload.participou_eac = participouEac === "sim";
  const notaEac = el("lote-nota-eac").value;
  if (notaEac !== "") payload.nota_eac = Number(notaEac);

  if (payload.ids.length === 0) {
    definirStatusEdicaoLote("Selecione pelo menos um registro.", true);
    return;
  }
  if (
    participouEac === "nao" &&
    Object.prototype.hasOwnProperty.call(payload, "nota_eac")
  ) {
    definirStatusEdicaoLote("Remova a nota EAC para marcar que não participaram.", true);
    return;
  }
  if (
    !["nota1", "nota2", "nota3", "participou_eac", "nota_eac"]
      .some((campo) => Object.prototype.hasOwnProperty.call(payload, campo))
  ) {
    definirStatusEdicaoLote("Preencha uma nota ou escolha uma atualização de EAC.", true);
    return;
  }

  const button = el("btn-aplicar-edicao-lote");
  button.disabled = true;
  try {
    const response = await fetch(`${API}/alunos/edicao-lote`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.erro || "Não foi possível aplicar as alterações.");

    bootstrap.Modal.getOrCreateInstance(el("edicao-lote-modal")).hide();
    el("form-edicao-lote").reset();
    alunosSelecionados.clear();
    atualizarControlesSelecao();
    carregarTudo();
    alert(`${result.atualizados} registro(s) atualizado(s).`);
  } catch (error) {
    definirStatusEdicaoLote(error.message, true);
  } finally {
    button.disabled = false;
  }
}

function classeParecer(p) {
  if (p === "Satisfatório") return "parecer-ok";
  if (p === "Insatisfatório") return "parecer-ruim";
  if (p === "Aluno(a) transferido(a)") return "parecer-transferido";
  return "parecer-parcial";
}

function notaOuTraco(n) {
  return n && n > 0 ? fmt(n) : "—";
}

function iniciais(nome) {
  const partes = nome.trim().split(/\s+/);
  return ((partes[0]?.[0] || "") + (partes[1]?.[0] || "")).toUpperCase();
}

function renderAluno(a) {
  const classeStatus = a.situacao === "Aprovado" ? "aprovado"
                      : a.situacao === "Reprovado" ? "reprovado"
                      : "incompleto";
  const resumoResultado = !a.completo
    ? { texto: "Notas pendentes", classe: "pendente" }
    : a.situacao === "Aprovado"
      ? { texto: `Aprovado — média final ${fmt(a.media_final)}`, classe: "aprovado" }
      : {
          texto: `Reprovado — média final ${fmt(a.media_final)}; faltam ${fmt(a.pontos_faltantes)} para atingir ${fmt(a.media_minima)}`,
          classe: "reprovado",
        };
  const resumoEac = a.participou_eac && a.nota_eac
    ? `<span class="eac-badge">EAC ${fmt(a.nota_eac)}</span>`
    : a.eac_pendente
      ? '<span class="text-warning">EAC pendente</span>'
      : !a.participou_eac && el("filtro-categoria").value === "eac_pendentes"
        ? '<span class="text-warning">EAC não realizada</span>'
        : "";
  const div = document.createElement("div");
  div.className = "aluno-item";
  div.innerHTML = `
    <input type="checkbox" class="form-check-input aluno-select" data-aluno-id="${a.id}" aria-label="Selecionar aluno">
    <div class="avatar ${classeStatus}">${escapeHtml(iniciais(a.nome))}</div>
    <div class="aluno-info">
      <div class="aluno-nome">
        ${escapeHtml(a.nome)}
        <span class="status-dot ${classeStatus}"></span>
        <span class="status-label ${classeStatus}">${escapeHtml(a.situacao)}</span>
      </div>
      <div class="aluno-notas">
        Turma ${escapeHtml(a.turma)} · Chamada ${escapeHtml(a.numero_chamada ?? "—")} · Notas ${notaOuTraco(a.nota1)} · ${notaOuTraco(a.nota2)} · ${notaOuTraco(a.nota3)}
        ${resumoEac ? ` · ${resumoEac}` : ""}
        ${a.parecer ? ` <span class="parecer-badge ${classeParecer(a.parecer)}">${escapeHtml(a.parecer)}${a.data_situacao ? ` em ${escapeHtml(a.data_situacao)}` : ""}</span>` : ""}
      </div>
    </div>
    <div class="aluno-media-wrap">
      <div class="aluno-media-label">${a.completo ? "Média final" : "Média parcial"}</div>
      <div class="aluno-media-valor">${fmt(a.media_final)}</div>
      <div class="aluno-media-resultado ${resumoResultado.classe}">${escapeHtml(resumoResultado.texto)}</div>
    </div>
    <div class="aluno-actions">
      <button class="btn-mini btn-editar">✎ Editar</button>
      <button class="btn-mini btn-eac">+ EAC</button>
      <button class="btn-mini btn-excluir" type="button" title="Excluir registro" aria-label="Excluir registro do aluno">
        <svg class="icon-lixeira" aria-hidden="true" viewBox="0 0 24 24" fill="none">
          <path d="M4.5 7h15M9 7V4.8h6V7m-8.5 0 .8 12.2h9.4L17.5 7M10 10.5v5.5m4-5.5v5.5" />
        </svg>
      </button>
    </div>
  `;

  div.querySelector(".aluno-select").addEventListener("change", (evento) => {
    const id = Number(evento.target.dataset.alunoId);
    if (evento.target.checked) {
      alunosSelecionados.add(id);
    } else {
      alunosSelecionados.delete(id);
    }
    atualizarControlesSelecao();
  });
  div.querySelector(".btn-editar").addEventListener("click", () => editarAluno(a));
  div.querySelector(".btn-eac").addEventListener("click", () => lancarEac(a));
  div.querySelector(".btn-excluir").addEventListener("click", () => excluirAluno(a));

  return div;
}

// ---------------------------------------------------------------
// Criar / editar aluno
// ---------------------------------------------------------------
async function salvarAluno(evento) {
  evento.preventDefault();

  const payload = {
    nome: el("f-nome").value.trim(),
    materia: el("f-materia").value.trim(),
    turma: el("f-turma").value.trim(),
    numero_chamada: el("f-numero-chamada").value,
    media_minima: parseFloat(el("f-media-minima").value || 6.0),
    nota1: parseFloat(el("f-nota1").value || 0),
    nota2: parseFloat(el("f-nota2").value || 0),
    nota3: parseFloat(el("f-nota3").value || 0),
    participou_eac: el("f-participou-eac").checked,
    nota_eac: el("f-participou-eac").checked && el("f-nota-eac").value !== ""
      ? parseFloat(el("f-nota-eac").value) : null,
    parecer: el("f-parecer").value || null,
    data_situacao: el("f-data-situacao").value.trim() || null,
  };

  const url = editandoId ? `${API}/alunos/${editandoId}` : `${API}/alunos`;
  const metodo = editandoId ? "PUT" : "POST";

  const resp = await fetch(url, {
    method: metodo,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

  if (!resp.ok) {
    const erro = await resp.json();
    alert(erro.erro || "Não foi possível salvar o aluno.");
    return;
  }

  limparFormulario();
  await carregarFiltros_se_necessario(payload);
  carregarTudo();
}

async function preencherNomePelaChamada() {
  const turma = el("f-turma").value.trim();
  const numeroChamada = el("f-numero-chamada").value.trim();
  if (!turma || !numeroChamada) return;

  const params = new URLSearchParams({ turma, numero_chamada: numeroChamada });
  const resp = await fetch(`${API}/estudantes?${params}`);
  if (!resp.ok) return;
  const estudantes = await resp.json();
  if (estudantes.length === 1 && !editandoId) {
    el("f-nome").value = estudantes[0].nome;
  }
}

async function carregarFiltros_se_necessario() {
  // Recarrega as opções de matéria/turma caso um novo valor tenha sido digitado
  const selMateria = el("filtro-materia");
  const selTurma = el("filtro-turma");
  const valorMateriaAntes = selMateria.value;
  const valorTurmaAntes = selTurma.value;
  selMateria.innerHTML = '<option value="">Todas as matérias</option>';
  selTurma.innerHTML = '<option value="">Todas as turmas</option>';
  await carregarFiltros();
  selMateria.value = valorMateriaAntes;
  selTurma.value = valorTurmaAntes;
}

function editarAluno(a) {
  editandoId = a.id;
  el("form-title").textContent = "Editar aluno";
  el("btn-salvar-texto").textContent = "Salvar alterações";
  el("f-materia").value = a.materia;
  el("f-nome").value = a.nome;
  el("f-turma").value = a.turma;
  el("f-numero-chamada").value = a.numero_chamada ?? "";
  el("f-media-minima").value = a.media_minima;
  el("f-nota1").value = a.nota1;
  el("f-nota2").value = a.nota2;
  el("f-nota3").value = a.nota3;
  el("f-participou-eac").checked = !!a.participou_eac;
  el("f-nota-eac").classList.toggle("d-none", !a.participou_eac);
  el("f-nota-eac").value = a.nota_eac ?? "";
  el("f-parecer").value = a.parecer || "";
  el("f-data-situacao").value = a.data_situacao || "";
  el("form-card").scrollIntoView({ behavior: "smooth", block: "start" });
  el("f-nota1").focus();
}

function limparFormulario() {
  editandoId = null;
  el("form-aluno").reset();
  el("f-media-minima").value = 6.0;
  el("f-nota-eac").classList.add("d-none");
  el("f-parecer").value = "";
  el("f-data-situacao").value = "";
  el("form-title").textContent = "Cadastrar aluno";
  el("btn-salvar-texto").textContent = "Salvar aluno";
}

async function lancarEac(a) {
  const nota = prompt(`Nota da EAC para ${a.nome}:`, a.nota_eac ?? "");
  if (nota === null || nota.trim() === "") return;
  const valor = parseFloat(nota.replace(",", "."));
  if (isNaN(valor) || valor < 0 || valor > 10) {
    alert("Informe uma nota válida entre 0 e 10.");
    return;
  }
  await fetch(`${API}/alunos/${a.id}/eac`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ nota_eac: valor }),
  });
  carregarTudo();
}

async function apagarTudo() {
  const turma = el("filtro-turma").value;
  if (!turma) {
    alert("Selecione uma turma no filtro antes de apagar.");
    el("filtro-turma").focus();
    return;
  }
  const msg = `Tem certeza que deseja apagar TODOS os alunos e notas da turma "${turma}"? Esta ação não pode ser desfeita.`;
  if (!confirm(msg)) {
    return;
  }
  const resp = await fetch(`${API}/alunos?turma=${encodeURIComponent(turma)}`, { method: "DELETE" });
  if (!resp.ok) {
    alert("Não foi possível apagar os registros.");
    return;
  }
  alunosSelecionados.clear();
  atualizarControlesSelecao();
  limparFormulario();
  await carregarFiltros_se_necessario();
  carregarTudo();
}

async function excluirAluno(a) {
  if (!confirm(`Excluir o registro de ${a.nome}?`)) return;
  const resp = await fetch(`${API}/alunos/${a.id}`, { method: "DELETE" });
  if (!resp.ok) {
    alert("Não foi possível excluir o aluno.");
    return;
  }
  alunosSelecionados.delete(a.id);
  atualizarControlesSelecao();
  carregarTudo();
}

function exportarPdf() {
  const params = parametrosFiltro();
  const exportarTodosFiltrados = el("filtro-categoria").value === "eac_reprovados";
  if (alunosSelecionados.size > 0 && !exportarTodosFiltrados) {
    alunosSelecionados.forEach((id) => params.append("id", id));
  }
  window.open(`${API}/export/pdf?${params}`, "_blank");
}
