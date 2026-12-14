// NewMAGI RAG管理画面: 業務内容ドキュメントの登録・編集・削除・再索引・検索テスト
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

let token = sessionStorage.getItem("adminToken") || "";
let editing = null; // 編集中の業務ID（新規なら null）

async function api(path, opts = {}) {
  const headers = { "X-Admin-Token": token, ...(opts.body && !(opts.body instanceof FormData) ? { "Content-Type": "application/json" } : {}) };
  const r = await fetch(path, { ...opts, headers });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const detail = typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? r.statusText);
    const err = new Error(detail);
    err.status = r.status;
    throw err;
  }
  return data;
}

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), 3500);
}

// ---------------------------------------------------------------- front matter
function yamlStr(s) {
  return /^[\w\-ぁ-んァ-ヶ一-龠ー・（）()]+$/.test(s) ? s : JSON.stringify(s);
}

function buildMarkdown() {
  const kws = $("#f-kw").value.split(/[、,，]/).map((s) => s.trim()).filter(Boolean);
  return [
    "---",
    `id: ${yamlStr($("#f-id").value.trim())}`,
    `name: ${yamlStr($("#f-name").value.trim())}`,
    `department: ${yamlStr($("#f-dept").value.trim())}`,
    `keywords: [${kws.map(yamlStr).join(", ")}]`,
    "---",
    $("#f-body").value.trim(),
    "",
  ].join("\n");
}

function splitMarkdown(md) {
  const m = md.match(/^---\s*\n([\s\S]*?)\n---\s*\n?([\s\S]*)$/);
  if (!m) return { meta: {}, body: md };
  const meta = {};
  for (const line of m[1].split("\n")) {
    const kv = line.match(/^(\w+):\s*(.*)$/);
    if (!kv) continue;
    let v = kv[2].trim();
    if (v.startsWith("[")) v = v.replace(/^\[|\]$/g, "").split(",").map((x) => x.trim().replace(/^["']|["']$/g, "")).filter(Boolean).join("、");
    else v = v.replace(/^["']|["']$/g, "");
    meta[kv[1]] = v;
  }
  return { meta, body: m[2] };
}

// ---------------------------------------------------------------- 一覧・統計
async function loadStats() {
  const s = await api("/api/admin/stats");
  $("#stats").innerHTML = `
    <span>業務 <b>${s.gyomu}</b> 件</span>
    <span>チャンク <b>${s.chunks}</b></span>
    <span>埋め込み <b>${esc(s.embedder)}</b></span>
    <span>コレクション <b>${esc(s.collection)}</b></span>
    ${s.not_indexed.length ? `<span class="warn">未索引: ${esc(s.not_indexed.join(", "))}</span>` : ""}
    ${s.orphan_in_index.length ? `<span class="warn">ファイル無しで索引に残存: ${esc(s.orphan_in_index.join(", "))}（再索引で解消）</span>` : ""}
    <span><a href="${esc(s.qdrant_dashboard)}" target="_blank" rel="noopener">Qdrant 管理画面を開く ↗</a></span>`;
}

async function loadDocs() {
  const docs = await api("/api/admin/docs");
  $("#docs tbody").innerHTML = docs
    .map(
      (d) => `<tr data-id="${esc(d.id)}" class="${d.id === editing ? "sel" : ""}">
        <td><span class="tag">${esc(d.id)}</span></td><td>${esc(d.name)}</td><td>${esc(d.department)}</td>
        <td>${d.chunks || '<span class="warn">0</span>'}</td><td class="muted">${esc(d.updated_at)}</td></tr>`,
    )
    .join("");
}

async function refresh() {
  await Promise.all([loadStats(), loadDocs()]);
}

// ---------------------------------------------------------------- 編集
function openEditor(id, md) {
  editing = id;
  const { meta, body } = splitMarkdown(md || "");
  $("#editor-card").hidden = false;
  $("#editor-title").textContent = id ? `編集: ${id}` : "新規登録";
  $("#f-id").value = meta.id || "";
  $("#f-id").disabled = Boolean(id);
  $("#f-name").value = meta.name || "";
  $("#f-dept").value = meta.department || "";
  $("#f-kw").value = meta.keywords || "";
  $("#f-body").value = (body || "## 概要\n\n\n## 主な手順\n1. \n\n## 関連規程・様式\n- \n\n## 留意事項\n- ").trim();
  $("#delete").hidden = !id;
  $("#delete").classList.remove("armed");
  $("#delete").textContent = "削除";
  setMsg("");
  document.querySelectorAll("#docs tr").forEach((tr) => tr.classList.toggle("sel", tr.dataset.id === id));
}

function setMsg(text, err = false) {
  $("#editor-msg").textContent = text;
  $("#editor-msg").className = `msg${err ? " err" : ""}`;
}

async function save() {
  const markdown = buildMarkdown();
  try {
    const r = editing
      ? await api(`/api/admin/docs/${encodeURIComponent(editing)}`, { method: "PUT", body: JSON.stringify({ markdown }) })
      : await api("/api/admin/docs", { method: "POST", body: JSON.stringify({ markdown }) });
    editing = r.id;
    $("#f-id").disabled = true;
    $("#delete").hidden = false;
    $("#editor-title").textContent = `編集: ${r.id}`;
    setMsg(`保存しました（${r.file}・チャンク ${r.chunks}）。検索に即時反映されています。`);
    await refresh();
  } catch (e) {
    setMsg(`保存できません: ${e.message}`, true);
  }
}

async function remove() {
  const btn = $("#delete");
  if (!btn.classList.contains("armed")) {
    btn.classList.add("armed");
    btn.textContent = "もう一度押すと削除";
    setTimeout(() => {
      btn.classList.remove("armed");
      btn.textContent = "削除";
    }, 4000);
    return;
  }
  try {
    await api(`/api/admin/docs/${encodeURIComponent(editing)}`, { method: "DELETE" });
    toast(`${editing} を削除しました（元ファイルは .trash に退避）`);
    editing = null;
    $("#editor-card").hidden = true;
    await refresh();
  } catch (e) {
    setMsg(`削除できません: ${e.message}`, true);
  }
}

// 変換結果の見出しを1段下げ、「## 取込資料」の下にまとめる（## 見出しはチャンクの区切りになるため）
function demote(md) {
  return md.replace(/^(#{1,5})(\s)/gm, "#$1$2");
}

async function convertFile(file) {
  setMsg(`${file.name} を変換中…`);
  const fd = new FormData();
  fd.append("file", file);
  try {
    const r = await api("/api/admin/convert", { method: "POST", body: fd });
    if (!editing && !$("#f-name").value) $("#f-name").value = file.name.replace(/\.[^.]+$/, "");
    const current = $("#f-body").value.trim();
    const template = current.startsWith("## 概要\n\n\n## 主な手順\n1.");
    $("#f-body").value = (template || !current ? "" : current + "\n\n") + `## 取込資料: ${file.name}\n${demote(r.markdown.trim())}`;
    setMsg("MarkItDown で変換しました。見出し（## 概要 / ## 主な手順 など）に整えてから保存してください。");
  } catch (e) {
    setMsg(`変換できません: ${e.message}`, true);
  }
}

// ---------------------------------------------------------------- 検索テスト
async function search() {
  const query = $("#q").value.trim();
  if (!query) return;
  try {
    const r = await api("/api/admin/search", { method: "POST", body: JSON.stringify({ query, top_k: 5 }) });
    $("#results").innerHTML =
      `<p class="muted">しきい値 ${r.min_score.toFixed(2)} 以上が幕僚支援の根拠として使われます</p>` +
      r.matches
        .map(
          (m) => `<div class="result ${m.passed ? "" : "fail"}">
            <span class="tag">${esc(m.gyomu_id)}</span><b>${esc(m.name)}</b>
            <span class="muted">スコア ${m.score.toFixed(3)} ${m.passed ? "✓ 採用" : "✗ しきい値未満"}${m.matched_keywords.length ? "・一致語: " + esc(m.matched_keywords.join("、")) : ""}</span>
            ${m.evidence.map((e) => `<div class="ev">[${esc(e.section)}] ${e.score.toFixed(3)}  ${esc(e.text.slice(0, 160))}${e.text.length > 160 ? "…" : ""}</div>`).join("")}
          </div>`,
        )
        .join("");
  } catch (e) {
    $("#results").innerHTML = `<p class="msg err">${esc(e.message)}</p>`;
  }
}

// ---------------------------------------------------------------- 生成AI設定

const AI_GROUPS = [
  ["接続（Microsoft Foundry）", ["llm_provider", "azure_openai_base_url", "azure_openai_api_key"]],
  ["生成AI", ["chat_deployment", "reasoning_effort"]],
  ["評価AI（ハルシネーション防止）", ["evaluation_enabled", "eval_deployment", "eval_reasoning_effort", "max_revisions", "eval_base_url", "eval_api_key"]],
  ["行動方針案（3AI多数決）", ["ooa_panel", "ooa_options_per_ai"]],
  ["RAG検索", ["embedding_provider", "embedding_deployment", "match_min_score"]],
];
const EFFORT_LABEL = { "": "モデル既定", none: "なし", low: "低", medium: "中", high: "高" };
const CHOICE_LABEL = { azure: "Azure（Foundry）", mock: "モック（APIを使わない）", local: "簡易（APIを使わない）" };
let aiView = null;

function aiInput(key, spec, value) {
  const id = `ai-${key}`;
  if (spec.type === "enum") {
    return `<select id="${id}">${spec.choices.map((c) => `<option value="${esc(c)}"${c === value ? " selected" : ""}>${esc(EFFORT_LABEL[c] ?? CHOICE_LABEL[c] ?? c)}</option>`).join("")}</select>`;
  }
  if (spec.type === "bool") return `<input id="${id}" type="checkbox"${value ? " checked" : ""} style="width:auto">`;
  if (spec.type === "secret") return `<input id="${id}" type="password" autocomplete="new-password" placeholder="${value.set ? `設定済み（${esc(value.hint)}）・変更時のみ入力` : "未設定"}">`;
  if (spec.type === "int") return `<input id="${id}" type="number" min="${spec.min}" max="${spec.max}" value="${esc(value)}">`;
  if (spec.type === "float_or_none") return `<input id="${id}" type="number" step="0.01" min="${spec.min}" max="${spec.max}" value="${value ?? ""}" placeholder="既定">`;
  return `<input id="${id}" value="${esc(value)}"${spec.type === "url" ? ' placeholder="https://<リソース名>.openai.azure.com/openai/v1/"' : ""}>`;
}

function renderAi(view) {
  aiView = view;
  const html = AI_GROUPS.map(([title, keys]) =>
    `<div class="ai-group">${esc(title)}</div>` +
    keys.map((k) => {
      const spec = view.fields[k];
      const changed = view.overridden.includes(k);
      return `<label class="ai-row"><span>${esc(spec.label)}${changed ? '<span class="chg">変更</span>' : ""}</span>${aiInput(k, spec, view.values[k])}
        <span>${changed ? `<button type="button" class="ghost reset" data-key="${k}">.env に戻す</button>` : ""}</span></label>`;
    }).join(""),
  ).join("");
  $("#ai-form").innerHTML = html;
}

function aiChanges() {
  const changes = {};
  for (const [k, spec] of Object.entries(aiView.fields)) {
    const el = $(`#ai-${k}`);
    if (!el) continue;
    let v;
    if (spec.type === "bool") v = el.checked;
    else if (spec.type === "int") v = Number(el.value);
    else if (spec.type === "float_or_none") v = el.value === "" ? null : Number(el.value);
    else v = el.value.trim();
    if (spec.type === "secret") {
      if (v) changes[k] = v; // 入力されたときだけ変更
      continue;
    }
    const cur = aiView.values[k];
    if (spec.type === "url" && v && !v.endsWith("/")) v += "/";
    if (v !== cur && !(v === "" && cur === null)) changes[k] = v;
  }
  return changes;
}

function aiMsg(text, err = false) {
  $("#ai-msg").textContent = text;
  $("#ai-msg").className = `msg${err ? " err" : ""}`;
}

async function loadAi() {
  renderAi(await api("/api/admin/ai-settings"));
}

async function saveAi(reset = []) {
  const changes = reset.length ? {} : aiChanges();
  if (!reset.length && !Object.keys(changes).length) return aiMsg("変更はありません");
  try {
    const r = await api("/api/admin/ai-settings", { method: "PUT", body: JSON.stringify({ changes, reset }) });
    renderAi(r);
    aiMsg(
      (reset.length ? ".env の値に戻しました。" : `保存して反映しました（${Object.keys(changes).map((k) => aiView.fields[k].label).join("、")}）。`) +
        (r.needs_reindex ? "埋め込みの設定が変わったため、「業務ドキュメント」タブで「全体を再索引」を実行してください。" : ""),
      false,
    );
    loadStats().catch(() => {});
  } catch (e) {
    aiMsg(`保存できません: ${e.message}`, true);
  }
}

async function testAi() {
  $("#ai-test-results").innerHTML = '<p class="muted">接続テスト中…</p>';
  try {
    const r = await api("/api/admin/ai-settings/test", { method: "POST", body: JSON.stringify({ changes: aiChanges() }) });
    $("#ai-test-results").innerHTML = `<table class="test-table"><thead><tr><th>対象</th><th>デプロイ</th><th>結果</th><th>時間</th><th>詳細</th></tr></thead><tbody>${r.results
      .map((x) => `<tr><td>${esc(x.target)}</td><td>${esc(x.deployment)}</td><td class="${x.ok ? "ok" : "ng"}">${x.ok ? "✓ 成功" : "✗ 失敗"}</td><td>${x.ms}ms</td><td class="muted">${esc(x.detail)}</td></tr>`)
      .join("")}</tbody></table>`;
  } catch (e) {
    $("#ai-test-results").innerHTML = `<p class="msg err">${esc(e.message)}</p>`;
  }
}

$("#ai-save").addEventListener("click", () => saveAi());
$("#ai-test").addEventListener("click", testAi);
$("#ai-form").addEventListener("click", (e) => {
  const b = e.target.closest("button.reset");
  if (b) {
    e.preventDefault();
    saveAi([b.dataset.key]);
  }
});
document.querySelectorAll(".tab").forEach((t) =>
  t.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === t));
    $("#tab-rag").hidden = t.dataset.tab !== "rag";
    $("#tab-ai").hidden = t.dataset.tab !== "ai";
    if (t.dataset.tab === "ai") loadAi().catch((e) => aiMsg(e.message, true));
  }),
);

// ---------------------------------------------------------------- 起動
async function connect() {
  try {
    await refresh();
    sessionStorage.setItem("adminToken", token);
    $("#main").hidden = false;
    $("#login").hidden = true;
  } catch (e) {
    $("#main").hidden = true;
    if (token) toast(e.message);
  }
}

$("#login").addEventListener("submit", (e) => {
  e.preventDefault();
  token = $("#token").value.trim();
  connect();
});
$("#new").addEventListener("click", () => openEditor(null, ""));
$("#cancel").addEventListener("click", () => {
  editing = null;
  $("#editor-card").hidden = true;
  document.querySelectorAll("#docs tr").forEach((tr) => tr.classList.remove("sel"));
});
$("#save").addEventListener("click", save);
$("#delete").addEventListener("click", remove);
$("#file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  if (f) convertFile(f);
  e.target.value = "";
});
$("#docs tbody").addEventListener("click", async (e) => {
  const tr = e.target.closest("tr");
  if (!tr) return;
  const d = await api(`/api/admin/docs/${encodeURIComponent(tr.dataset.id)}`);
  openEditor(d.id, d.markdown);
});
$("#reindex").addEventListener("click", async () => {
  try {
    const r = await api("/api/admin/reindex", { method: "POST", body: JSON.stringify({ recreate: false }) });
    toast(`再索引しました（業務 ${r.gyomu} 件・チャンク ${r.chunks}）`);
    await refresh();
  } catch (e) {
    toast(`再索引できません: ${e.message}`);
  }
});
$("#search").addEventListener("click", search);
$("#q").addEventListener("keydown", (e) => e.key === "Enter" && search());

if (token) connect();
