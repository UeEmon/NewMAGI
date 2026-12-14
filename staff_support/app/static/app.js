// NewMAGI 幕僚支援: AIとの対話（左）と CesiumJS による 3D GIS（右）を一体化した画面
"use strict";

const $ = (s) => document.querySelector(s);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const COLORS = { 危険: "#e5484d", 対象: "#3e63dd", 拠点: "#30a46c", 経路: "#f76b15", その他: "#8e8c99" };

const state = {
  viewer: null,
  history: [], // [{role, content}] サーバへ送る対話履歴
  points: [], // 地図で指定した地点 [{lon, lat, label}]
  pointEntities: [],
  aiSource: null, // AI が描画した要素
  featureEntities: new Map(), // id -> entity
  picking: false,
  busy: false,
  cfg: null,
  basemap: "",
  buildings: null, // OSM Buildings の 3D Tiles（Ion トークンがある場合のみ）
};

// ---------------------------------------------------------------- 地図（CesiumJS）

async function initMap(cfg) {
  if (typeof Cesium === "undefined") {
    showMapMsg("CesiumJS を読み込めませんでした。Docker イメージで起動しているか確認してください。");
    return;
  }
  Cesium.Ion.defaultAccessToken = cfg.cesium_ion_token || "";
  const useIon = Boolean(cfg.cesium_ion_token);

  state.cfg = cfg;
  const baseLayer = makeBaseLayer(cfg.basemaps.find((b) => b.name === cfg.default_basemap) || cfg.basemaps[0]);
  state.basemap = cfg.default_basemap;

  const viewer = new Cesium.Viewer("globe", {
    baseLayer,
    terrain: useIon ? Cesium.Terrain.fromWorldTerrain() : undefined,
    baseLayerPicker: false,
    geocoder: false, // 既定のジオコーダは Cesium ion を使うため無効化
    homeButton: true,
    sceneModePicker: false,
    navigationHelpButton: false,
    animation: false,
    timeline: false,
    fullscreenButton: false,
    infoBox: true,
    selectionIndicator: true,
  });
  viewer.scene.globe.depthTestAgainstTerrain = false;
  viewer.scene.skyAtmosphere.show = true;
  state.viewer = viewer;

  if (useIon) await setBuildings(true);

  const home = Cesium.Cartesian3.fromDegrees(cfg.home.lon, cfg.home.lat, cfg.home.height);
  const flyHome = () => viewer.camera.flyTo({ destination: home, orientation: { pitch: Cesium.Math.toRadians(-50) }, duration: 1.5 });
  viewer.camera.setView({ destination: home, orientation: { pitch: Cesium.Math.toRadians(-50) } });
  viewer.homeButton.viewModel.command.beforeExecute.addEventListener((e) => {
    e.cancel = true;
    flyHome();
  });

  state.aiSource = new Cesium.CustomDataSource("ai");
  viewer.dataSources.add(state.aiSource);

  // 地点指定モードでのクリック
  const handler = new Cesium.ScreenSpaceEventHandler(viewer.scene.canvas);
  handler.setInputAction((click) => {
    if (!state.picking) return;
    const cartesian = pickPosition(click.position);
    if (!cartesian) return;
    const c = Cesium.Cartographic.fromCartesian(cartesian);
    addPoint(Cesium.Math.toDegrees(c.longitude), Cesium.Math.toDegrees(c.latitude));
  }, Cesium.ScreenSpaceEventType.LEFT_CLICK);
}

// 背景地図。url=offline は CesiumJS 同梱の低解像度地球画像（インターネット不要）
function makeBaseLayer(b) {
  if (b.url === "offline") {
    return Cesium.ImageryLayer.fromProviderAsync(Cesium.TileMapServiceImageryProvider.fromUrl(Cesium.buildModuleUrl("Assets/Textures/NaturalEarthII")));
  }
  return new Cesium.ImageryLayer(new Cesium.UrlTemplateImageryProvider({ url: b.url, credit: new Cesium.Credit(b.credit || "", true), maximumLevel: b.max_level || 18 }));
}

function setBasemap(name) {
  const b = state.cfg.basemaps.find((x) => x.name === name);
  if (!b) return `背景地図「${name}」はありません`;
  const layers = state.viewer.imageryLayers;
  layers.remove(layers.get(0), true);
  layers.add(makeBaseLayer(b), 0);
  state.basemap = name;
  return `背景地図を「${name}」に変更`;
}

async function setBuildings(on) {
  if (!state.cfg.cesium_ion_token) return "3D建物の表示には CESIUM_ION_TOKEN の設定が必要です";
  if (on && !state.buildings) {
    try {
      state.buildings = state.viewer.scene.primitives.add(await Cesium.createOsmBuildingsAsync());
    } catch (e) {
      console.warn("OSM Buildings を読み込めませんでした", e);
      return "3D建物を読み込めませんでした";
    }
  }
  if (state.buildings) state.buildings.show = on;
  return on ? "3D建物を表示" : "3D建物を非表示";
}

function setTerrain(on) {
  if (!state.cfg.cesium_ion_token) return "地形の起伏表示には CESIUM_ION_TOKEN の設定が必要です";
  state.viewer.scene.setTerrain(on ? Cesium.Terrain.fromWorldTerrain() : new Cesium.Terrain(Promise.resolve(new Cesium.EllipsoidTerrainProvider())));
  return on ? "地形の起伏を表示" : "地形の起伏を非表示";
}

function setMode(mode) {
  const scene = state.viewer.scene;
  if (mode === "2D" && scene.mode !== Cesium.SceneMode.SCENE2D) scene.morphTo2D(1);
  if (mode === "3D" && scene.mode !== Cesium.SceneMode.SCENE3D) scene.morphTo3D(1);
  $("#morph").textContent = mode === "2D" ? "3D" : "2D";
  return `${mode}表示に切替`;
}

function entitiesByName(target) {
  return state.aiSource.entities.values.filter((e) => target === "all" || e.name === target || e.id.startsWith(`${findId(target)}-`));
}
function findId(name) {
  return state.aiSource.entities.values.find((e) => e.name === name)?.id ?? "\u0000";
}

function recolor(entity, color) {
  const c = Cesium.Color.fromCssColorString(color);
  if (entity.point) entity.point.color = c;
  if (entity.polygon) {
    entity.polygon.material = c.withAlpha(0.35);
    entity.polygon.outlineColor = c;
  }
  if (entity.polyline) entity.polyline.material = entity.polyline.clampToGround?.getValue() ? new Cesium.PolylineArrowMaterialProperty(c) : c;
  if (entity.label) entity.label.backgroundColor = c.withAlpha(0.85);
}

// AI の回答の map_commands を順に実行し、実行結果の一覧を返す
async function applyCommands(cmds) {
  const done = [];
  for (const c of cmds || []) {
    let r = "";
    try {
      switch (c.action) {
        case "basemap": r = setBasemap(c.basemap); break;
        case "view_mode": r = setMode(c.mode || "3D"); break;
        case "terrain": r = setTerrain(c.enabled); break;
        case "buildings": r = await setBuildings(c.enabled); break;
        case "clear": state.aiSource.entities.removeAll(); r = "描画をすべて消去"; break;
        case "fly_to":
          state.viewer.camera.flyTo({
            destination: Cesium.Cartesian3.fromDegrees(c.lon, c.lat, c.height_m || 3000),
            orientation: { heading: Cesium.Math.toRadians(c.heading_deg || 0), pitch: Cesium.Math.toRadians(c.pitch_deg || -45) },
            duration: 1.5,
          });
          r = `視点を移動（${c.lat.toFixed(4)}, ${c.lon.toFixed(4)}・高度${Math.round(c.height_m)}m）`;
          break;
        case "style": {
          const es = entitiesByName(c.target);
          es.forEach((e) => recolor(e, c.color));
          r = es.length ? `「${c.target}」の色を ${c.color} に変更` : `「${c.target}」は見つかりません`;
          break;
        }
        case "hide":
        case "show": {
          const es = entitiesByName(c.target);
          es.forEach((e) => (e.show = c.action === "show"));
          r = es.length ? `「${c.target === "all" ? "全要素" : c.target}」を${c.action === "show" ? "表示" : "非表示"}` : `「${c.target}」は見つかりません`;
          break;
        }
        default: r = `未対応の操作: ${c.action}`;
      }
    } catch (e) {
      r = `操作に失敗（${c.action}）: ${e.message}`;
    }
    done.push(r);
  }
  return done;
}

function mapState() {
  if (!state.viewer) return null;
  return {
    basemap: state.basemap,
    mode: state.viewer.scene.mode === Cesium.SceneMode.SCENE2D ? "2D" : "3D",
    features: [...new Set(state.aiSource.entities.values.map((e) => e.name).filter(Boolean))],
  };
}

function pickPosition(windowPos) {
  const { scene, camera } = state.viewer;
  if (scene.pickPositionSupported) {
    const p = scene.pickPosition(windowPos);
    if (Cesium.defined(p)) return p;
  }
  const ray = camera.getPickRay(windowPos);
  return ray ? scene.globe.pick(ray, scene) : undefined;
}

function showMapMsg(text) {
  const el = $("#map-msg");
  el.textContent = text;
  el.hidden = false;
}

function addPoint(lon, lat) {
  const label = `地点${state.points.length + 1}`;
  state.points.push({ lon, lat, label });
  state.pointEntities.push(
    state.viewer.entities.add({
      position: Cesium.Cartesian3.fromDegrees(lon, lat),
      point: { pixelSize: 12, color: Cesium.Color.fromCssColorString("#ffc53d"), outlineColor: Cesium.Color.BLACK, outlineWidth: 1, heightReference: Cesium.HeightReference.CLAMP_TO_GROUND, disableDepthTestDistance: Number.POSITIVE_INFINITY },
      label: { text: label, font: "13px sans-serif", pixelOffset: new Cesium.Cartesian2(0, -20), fillColor: Cesium.Color.BLACK, showBackground: true, backgroundColor: Cesium.Color.fromCssColorString("#fff4d6"), heightReference: Cesium.HeightReference.CLAMP_TO_GROUND, disableDepthTestDistance: Number.POSITIVE_INFINITY },
    }),
  );
  renderPoints();
}

function clearPoints() {
  state.pointEntities.forEach((e) => state.viewer?.entities.remove(e));
  state.points = [];
  state.pointEntities = [];
  renderPoints();
}

function renderPoints() {
  const box = $("#points");
  box.hidden = state.points.length === 0;
  box.innerHTML =
    state.points.map((p) => `<span class="chip">📍${esc(p.label)} ${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}</span>`).join("") +
    (state.points.length ? '<span class="chip"><button type="button" id="clear-points">指定を解除</button></span>' : "");
  $("#clear-points")?.addEventListener("click", clearPoints);
}

function validCoords(coords) {
  return (coords || []).filter(
    (c) => Array.isArray(c) && c.length >= 2 && Number.isFinite(c[0]) && Number.isFinite(c[1]) && Math.abs(c[0]) <= 180 && Math.abs(c[1]) <= 90,
  );
}

// AI の回答の map_features を 3D で描画する
function drawFeatures(features, turnId) {
  if (!state.viewer) return [];
  const drawn = [];
  features.forEach((f, i) => {
    const coords = validCoords(f.coordinates);
    const color = Cesium.Color.fromCssColorString(COLORS[f.category] || COLORS["その他"]);
    const h = Math.max(0, Number(f.height_m) || 0);
    const id = `t${turnId}-f${i}`;
    const common = { id, name: f.name, description: `<p>${esc(f.description)}</p><p>区分: ${esc(f.category)}</p>` };
    let entity = null;

    if (f.kind === "point" && coords.length >= 1) {
      const [lon, lat] = coords[0];
      entity = state.aiSource.entities.add({
        ...common,
        position: Cesium.Cartesian3.fromDegrees(lon, lat, h),
        point: { pixelSize: 14, color, outlineColor: Cesium.Color.WHITE, outlineWidth: 2, heightReference: h ? Cesium.HeightReference.RELATIVE_TO_GROUND : Cesium.HeightReference.CLAMP_TO_GROUND, disableDepthTestDistance: Number.POSITIVE_INFINITY },
        label: { text: f.name, font: "13px sans-serif", pixelOffset: new Cesium.Cartesian2(0, -22), showBackground: true, backgroundColor: color.withAlpha(0.85), heightReference: h ? Cesium.HeightReference.RELATIVE_TO_GROUND : Cesium.HeightReference.CLAMP_TO_GROUND, disableDepthTestDistance: Number.POSITIVE_INFINITY },
      });
      if (h) {
        // 高さを持つ地点は地面からの柱で示す
        state.aiSource.entities.add({
          id: `${id}-pole`,
          polyline: { positions: Cesium.Cartesian3.fromDegreesArrayHeights([lon, lat, 0, lon, lat, h]), width: 2, material: color },
        });
      }
    } else if (f.kind === "route" && coords.length >= 2) {
      entity = state.aiSource.entities.add({
        ...common,
        polyline: {
          positions: Cesium.Cartesian3.fromDegreesArray(coords.flatMap((c) => [c[0], c[1]])),
          width: 10,
          clampToGround: true,
          material: new Cesium.PolylineArrowMaterialProperty(color),
        },
      });
    } else if (f.kind === "area" && coords.length >= 3) {
      entity = state.aiSource.entities.add({
        ...common,
        polygon: {
          hierarchy: Cesium.Cartesian3.fromDegreesArray(coords.flatMap((c) => [c[0], c[1]])),
          material: color.withAlpha(0.35),
          outline: true,
          outlineColor: color,
          ...(h ? { height: 0, extrudedHeight: h } : {}),
        },
        // 範囲の名前を重心（の上空）に表示
        position: Cesium.Cartesian3.fromDegrees(
          coords.reduce((a, c) => a + c[0], 0) / coords.length,
          coords.reduce((a, c) => a + c[1], 0) / coords.length,
          h,
        ),
        label: { text: f.name, font: "13px sans-serif", showBackground: true, backgroundColor: color.withAlpha(0.85), disableDepthTestDistance: Number.POSITIVE_INFINITY },
      });
    }
    if (entity) {
      state.featureEntities.set(id, entity);
      drawn.push({ id, f });
    }
  });
  if (drawn.length) flyToAi();
  return drawn;
}

// 立体（押し出し）が分かるよう斜め上から見る
function flyToAi() {
  state.viewer.flyTo(state.aiSource, { duration: 1.5, offset: new Cesium.HeadingPitchRange(0, Cesium.Math.toRadians(-35), 0) });
}

// ---------------------------------------------------------------- 対話

function addMsg(cls, html) {
  const div = document.createElement("div");
  div.className = `msg ${cls}`;
  div.innerHTML = html;
  $("#messages").appendChild(div);
  div.scrollIntoView({ behavior: "smooth", block: "end" });
  return div;
}

function list(items, render = esc, ordered = false) {
  if (!items?.length) return '<p class="muted">なし</p>';
  const tag = ordered ? "ol" : "ul";
  return `<${tag}>${items.map((i) => `<li>${render(i)}</li>`).join("")}</${tag}>`;
}

function renderAnswer(data, drawn, ops = []) {
  const a = data.answer;
  const gyomu = a.matched_gyomu.length
    ? a.matched_gyomu.map((g) => `<div><span class="tag">${esc(g.id)}</span><b>${esc(g.name)}</b> <span class="muted">確度${esc(g.confidence)}・${esc(g.reason)}</span></div>`).join("")
    : '<p class="muted">該当業務なし</p>';
  const feats = drawn.length
    ? list(drawn, ({ id, f }) => `<span class="feature" data-id="${id}"><i style="background:${COLORS[f.category] || COLORS["その他"]}"></i>${esc(f.name)}</span> <span class="muted">${esc(f.description)}</span>`)
    : '<p class="muted">地図に描画する要素はありません</p>';
  const ev = data.evaluation;
  const revised = data.attempts.length - 1;
  const evalHtml = `
    <div class="eval eval-${{ 合格: "ok", 要修正: "warn", 不合格: "ng" }[ev.verdict] || "warn"}">
      評価AI: <b>${esc(ev.verdict)}</b>・根拠性 ${esc(ev.grounding_score)}点${revised ? `・指摘を受けて${revised}回修正` : ""}
      ${ev.verdict !== "合格" ? "<br><b>⚠ 評価AIの指摘が残っています。下記を確認してから使ってください。</b>" : ""}
      ${ev.issues.length ? `<details${ev.verdict !== "合格" ? " open" : ""}><summary>指摘 ${ev.issues.length} 件</summary>${list(ev.issues, (i) => `[${esc(i.severity)}] ${esc(i.field)}: ${esc(i.problem)} <span class="muted">根拠: ${esc(i.evidence)}</span>`)}</details>` : ""}
    </div>`;
  return `${evalHtml}
    <h3>状況判断</h3><p>${esc(a.situation_summary)}</p>
    <h3>該当業務</h3>${gyomu}
    <h3>対応案</h3>${list(a.recommended_actions, (s) => `${esc(s.step)} <span class="muted">［${esc(s.owner)}${s.timing ? "・" + esc(s.timing) : ""}］</span>`, true)}
    <h3>確認事項</h3>${list(a.points_to_confirm)}
    <h3>リスク</h3>${list(a.risks)}
    <h3>報告文案</h3><p>${esc(a.draft_report)}</p>
    <h3>地図</h3>${feats}${ops.length ? `<h3>地図操作</h3>${list(ops)}` : ""}
    <details><summary>参照した業務内容（RAG）・生成: ${esc(data.model)} ／ 評価: ${esc(data.eval_model)}</summary>
      ${list(data.retrieved, (m) => `<span class="tag">${esc(m.gyomu_id)}</span>${esc(m.name)} <span class="muted">類似度 ${m.score.toFixed(2)}${m.matched_keywords?.length ? "・語: " + esc(m.matched_keywords.join("、")) : ""}</span>`)}
    </details>`;
}

// 次のターンでAIに渡す、前回回答の要約
function summarizeForHistory(a) {
  return JSON.stringify({
    situation_summary: a.situation_summary,
    matched_gyomu: a.matched_gyomu.map((g) => `${g.id} ${g.name}`),
    recommended_actions: a.recommended_actions.map((s) => s.step),
    map_features: a.map_features.map((f) => ({ name: f.name, kind: f.kind, coordinates: f.coordinates })),
    map_commands: (a.map_commands || []).map((c) => c.action),
  });
}

// ---------------------------------------------------------------- 行動方針案（3AI多数決）

function renderOoa(data, idx) {
  const maxBorda = Math.max(1, ...data.candidates.map((c) => c.borda));
  const ev = data.evaluation;
  const head = `
    <div class="ooa-head">
      ${data.panel.map((p) => `${esc(p.name)}＝${esc(p.deployment)}（${esc(p.perspective)}）`).join("／")}<br>
      案出し ${(data.timing_ms.propose / 1000).toFixed(1)}秒・投票 ${(data.timing_ms.vote / 1000).toFixed(1)}秒（各AIが並列に実行）
    </div>
    <div class="eval eval-${{ 合格: "ok", 要修正: "warn", 不合格: "ng" }[ev.verdict] || "warn"}">
      決定方法: <b>${esc(data.consensus)}</b> ／ 評価AI: <b>${esc(ev.verdict)}</b>・根拠性 ${esc(ev.grounding_score)}点
      ${ev.issues.length ? `<details${ev.verdict !== "合格" ? " open" : ""}><summary>指摘 ${ev.issues.length} 件</summary>${list(ev.issues, (i) => `[${esc(i.severity)}] ${esc(i.problem)}`)}</details>` : ""}
    </div>`;
  const cards = data.candidates
    .map((c, i) => {
      const badge = c.majority_first
        ? `<span class="badge">${c.first_votes === data.panel.length ? "全員一致で1位" : `多数決1位（${c.first_votes}/${data.panel.length}票）`}</span>`
        : c.first_votes
          ? `<span class="badge split">1位票 ${c.first_votes}</span>`
          : "";
      return `<div class="coa${i === 0 ? " top" : ""}">
        <div class="title"><span class="pos">第${c.position}案</span><b>${esc(c.title)}</b>${badge}</div>
        <div class="bar-wrap"><div class="bar-fill" style="width:${(c.borda / maxBorda) * 100}%"></div></div>
        <div class="votes">得点 <b>${c.borda}</b>・平均順位 ${c.mean_rank} ／ ${c.votes.map((v) => `${esc(v.voter)}: <b>${v.rank}位</b>`).join("・")} ／ 起案 ${esc(c.proposer)}（${esc(c.perspective)}）</div>
        <p>${esc(c.concept)}</p>
        <details${i === 0 ? " open" : ""}><summary>手順・利点・欠点・リスク・投票理由</summary>
          <h3>手順</h3>${list(c.steps, esc, true)}
          <h3>利点</h3>${list(c.advantages)}<h3>欠点</h3>${list(c.disadvantages)}<h3>リスク</h3>${list(c.risks)}
          <h3>所要</h3><p>${esc(c.resources)}${c.time_estimate ? "・" + esc(c.time_estimate) : ""}</p>
          <h3>投票理由</h3>${list(c.votes.filter((v) => v.reason), (v) => `${esc(v.voter)}（${v.rank}位）: ${esc(v.reason)}`)}
        </details>
        ${c.map_features.length ? `<button type="button" class="ghost show-map" data-ooa="${idx}" data-pos="${i}">地図に表示</button>` : ""}
      </div>`;
    })
    .join("");
  return head + cards;
}

const ooaResults = []; // 画面に出した行動方針案（地図に表示ボタン用）
async function sendOoa(request, points, pending) {
  const r = await fetch("/api/ooa", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ request, history: state.history.slice(-10), points, map_state: mapState() }),
  });
  const data = await r.json();
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
  ooaResults.push(data);
  pending.innerHTML = renderOoa(data, ooaResults.length - 1);
  // 第1案の地図要素を描画
  if (data.candidates[0].map_features.length) {
    state.aiSource.entities.removeAll();
    drawFeatures(data.candidates[0].map_features, ++turn);
  }
  const top = data.candidates.slice(0, 3).map((c) => `第${c.position}案 ${c.title}（得点${c.borda}）`);
  state.history.push({ role: "user", content: `[行動方針案の検討] ${request}` }, { role: "assistant", content: JSON.stringify({ ooa_ranking: top, decided_by: data.consensus }) });
}

let turn = 0;
async function send() {
  const request = $("#req").value.trim();
  if (!request || state.busy) return;
  state.busy = true;
  $("#send").disabled = true;
  const points = state.points.slice();
  addMsg("user", esc(request) + (points.length ? `<div class="pts">📍 ${points.map((p) => esc(p.label)).join("、")} を指定</div>` : ""));
  $("#req").value = "";
  const ooa = document.querySelector('input[name="mode"]:checked')?.value === "ooa";
  const pending = addMsg("assistant", `<span class="muted">${ooa ? "3つのAIが行動方針案を検討・投票中…" : "検討中…"}</span>`);
  try {
    if (ooa) {
      await sendOoa(request, points, pending);
      clearPoints();
      setPicking(false);
      return;
    }
    const r = await fetch("/api/staff-support", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request, history: state.history.slice(-10), points, map_state: mapState() }),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
    // 先に地図操作（消去など）を実行してから、新しい要素を描く
    const cmds = data.answer.map_commands || [];
    const clearFirst = cmds.filter((c) => c.action === "clear");
    const ops = [...(await applyCommands(clearFirst))];
    const drawn = drawFeatures(data.answer.map_features || [], ++turn);
    ops.push(...(await applyCommands(cmds.filter((c) => c.action !== "clear"))));
    pending.innerHTML = renderAnswer(data, drawn, ops);
    state.history.push({ role: "user", content: request }, { role: "assistant", content: summarizeForHistory(data.answer) });
    clearPoints();
    setPicking(false);
  } catch (e) {
    pending.className = "msg error";
    pending.textContent = `エラー: ${e.message}`;
  } finally {
    state.busy = false;
    $("#send").disabled = false;
  }
}

function setPicking(on) {
  state.picking = on;
  $("#pick").setAttribute("aria-pressed", String(on));
  document.body.classList.toggle("picking", on);
}

// ---------------------------------------------------------------- 起動

async function main() {
  $("#send").addEventListener("click", send);
  $("#req").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) send();
  });
  $("#pick").addEventListener("click", () => setPicking(!state.picking));
  $("#reset").addEventListener("click", () => {
    state.history = [];
    $("#messages").querySelectorAll(".msg:not(.system)").forEach((m) => m.remove());
    state.aiSource?.entities.removeAll();
    clearPoints();
  });
  $("#clear").addEventListener("click", () => state.aiSource?.entities.removeAll());
  $("#fit").addEventListener("click", () => state.aiSource?.entities.values.length && flyToAi());
  $("#morph").addEventListener("click", () => {
    if (!state.viewer) return;
    setMode(state.viewer.scene.mode === Cesium.SceneMode.SCENE3D ? "2D" : "3D");
  });
  $("#messages").addEventListener("click", (e) => {
    const btn = e.target.closest(".show-map");
    if (btn) {
      const c = ooaResults[Number(btn.dataset.ooa)]?.candidates[Number(btn.dataset.pos)];
      if (c) {
        state.aiSource.entities.removeAll();
        drawFeatures(c.map_features, ++turn);
      }
      return;
    }
    const el = e.target.closest(".feature");
    const entity = el && state.featureEntities.get(el.dataset.id);
    if (entity) {
      state.viewer.flyTo(entity, { duration: 1.2 });
      state.viewer.selectedEntity = entity;
    }
  });

  try {
    const [health, cfg] = await Promise.all([fetch("/health").then((r) => r.json()), fetch("/api/config").then((r) => r.json())]);
    $("#status").textContent = `生成AI: ${health.chat_deployment ?? health.llm_provider} ／ 評価AI: ${health.eval_deployment ?? "ルール検査のみ"} ／ 埋め込み: ${health.embedder} ／ 業務チャンク: ${health.chunks}${cfg.cesium_ion_token ? " ／ 3D地形・建物: 有効" : ""}`;
    await initMap(cfg);
  } catch (e) {
    $("#status").textContent = "API に接続できません";
    console.error(e);
  }
}

main();
