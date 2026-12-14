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
