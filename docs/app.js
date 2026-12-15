"use strict";

const data = window.DEMO_DATA;
const tabsEl = document.getElementById("tabs");
const titleEl = document.getElementById("example-title");
const noteEl = document.getElementById("example-note");
const badgesEl = document.getElementById("example-badges");
const bytecodeEl = document.getElementById("bytecode");
const reconstructedEl = document.getElementById("reconstructed");
const originalEl = document.getElementById("original");
const originalPane = document.getElementById("original-pane");
const panesEl = document.getElementById("panes");
const filterEl = document.getElementById("filter");
const instructionCountEl = document.getElementById("instruction-count");
const copyStatusEl = document.getElementById("copy-status");

let current = data.examples[0];

function percent(value) {
  return (Math.round(value * 1000) / 10).toString().replace(".", ",") + "%";
}

function renderMetricStrip() {
  const corpus = data.corpus;
  const items = [
    ["Recuperação de comandos", percent(corpus.recovery)],
    ["Comandos recuperados", corpus.recoveredStatements + " / " + corpus.originalStatements],
    ["Módulos legíveis", corpus.parseableFiles + " / " + corpus.files],
    ["Módulos exatos", corpus.exactFiles + " / " + corpus.files],
  ];
  document.getElementById("metric-strip").innerHTML = items
    .map(([label, value]) => "<div><dt>" + label + "</dt><dd>" + value + "</dd></div>")
    .join("");
}

function renderBytecode() {
  const query = filterEl.value.trim().toUpperCase();
  if (!query) {
    bytecodeEl.textContent = current.bytecode;
    return;
  }
  const lines = current.bytecode.split("\n").filter((line) =>
    line.toUpperCase().includes(query)
  );
  bytecodeEl.textContent = lines.length
    ? lines.join("\n")
    : "Nenhuma linha de instrução casa com \"" + filterEl.value.trim() + "\".";
}


// Traduz só a exibição das barreiras; o dado gerado continua o real.
function traduzBarreira(texto) {
  return texto
    .replace("match statements are not reconstructed yet", "comandos match ainda não são reconstruídos")
    .replace("this instruction form is not reconstructed yet", "esta forma de instrução ainda não é reconstruída")
    .replace("in ", "em ");
}

function badge(text, kind) {
  const span = document.createElement("span");
  span.className = "badge" + (kind ? " " + kind : "");
  span.textContent = text;
  return span;
}

function selectExample(example) {
  current = example;
  for (const button of tabsEl.children) {
    button.setAttribute("aria-selected", String(button.dataset.id === example.id));
  }
  titleEl.textContent = example.title;
  noteEl.textContent = example.note;
  badgesEl.replaceChildren(
    badge("recuperação de comandos " + percent(example.recovery), example.recovery >= 0.99 ? "good" : ""),
    badge(example.exact ? "AST exata" : "não exata", example.exact ? "good" : ""),
    badge(
      example.complete ? "completo, sem barreira" : "parou numa barreira",
      example.complete ? "good" : "warn"
    )
  );
  if (example.barriers.length) {
    badgesEl.appendChild(badge(example.barriers.map(traduzBarreira).join("; "), "warn"));
  }
  instructionCountEl.textContent = "(" + example.instructions + " instruções)";
  reconstructedEl.textContent = example.reconstructed;
  originalEl.textContent = example.original;
  copyStatusEl.textContent = "";
  renderBytecode();
  if (history.replaceState) {
    history.replaceState(null, "", "#" + example.id);
  }
}

function buildTabs() {
  for (const example of data.examples) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.id = example.id;
    button.textContent = example.title;
    button.setAttribute("aria-selected", "false");
    button.addEventListener("click", () => selectExample(example));
    tabsEl.appendChild(button);
  }
}

filterEl.addEventListener("input", renderBytecode);

const toggleOriginal = document.getElementById("toggle-original");
toggleOriginal.addEventListener("click", () => {
  const show = originalPane.hidden;
  originalPane.hidden = !show;
  panesEl.classList.toggle("show-original", show);
  toggleOriginal.setAttribute("aria-pressed", String(show));
  toggleOriginal.textContent = show ? "Esconder original" : "Mostrar original";
});

const toggleWrap = document.getElementById("toggle-wrap");
toggleWrap.addEventListener("click", () => {
  const wrap = panesEl.classList.toggle("wrap");
  toggleWrap.setAttribute("aria-pressed", String(wrap));
});

document.getElementById("copy-reconstructed").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(current.reconstructed);
    copyStatusEl.textContent = "Copiado.";
  } catch (error) {
    copyStatusEl.textContent = "Cópia bloqueada pelo navegador; selecione o texto manualmente.";
  }
});

renderMetricStrip();
buildTabs();
const fromHash = data.examples.find((example) => "#" + example.id === location.hash);
selectExample(fromHash || data.examples[0]);
