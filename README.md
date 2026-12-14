# NewMAGI（シンマギシステム）

## 幕僚支援機能

指示・相談・状況報告を入力すると、登録された**業務内容**を RAG で検索して該当業務を特定し、
**Microsoft Foundry（Azure OpenAI）の GPT-5.6** が幕僚として対応案・確認事項・リスク・報告文案を作成します。
回答は**別の評価AI**が業務資料と照合して審査し（ハルシネーション防止）、場所が関わる内容は
**CesiumJS の 3D 地図**に描画します。

```
[ブラウザ] 対話（左） ＋ 3D GIS（右, CesiumJS）       [ブラウザ] RAG管理（/admin）
      │ 依頼・指定地点・地図の状態                          │ 文書の登録/編集/削除・ファイル取込・検索テスト
      ▼                                                      ▼
[staff-support (FastAPI)] ─────────────────────────────────────────
   1. RAG検索: 依頼 → 埋め込み → Qdrant → 業務ごとに集約（＋キーワード一致）
   2. 生成AI（gpt-5.6-terra）: 業務資料だけを根拠に JSON で回答（地図描画・地図操作を含む）
   3. 評価AI（gpt-5.6-sol）  : ルール検査＋資料との照合 → 合格でなければ指摘付きで再生成
      │                                        │
      ▼                                        ▼
[Microsoft Foundry v1 API]                [Qdrant（ベクトルDB, OSS）]
```

### 主な機能

| 機能 | 内容 |
|---|---|
| 幕僚支援 | 状況判断・該当業務・対応案（担当/時期）・確認事項・リスク・報告文案を作成。続けて質問すると対話の流れを踏まえて回答 |
| RAG 業務マッチング | 業務ドキュメントを見出し単位に分割して索引。ベクトル検索と業務キーワードの一致を組み合わせて業務ごとにランキング |
| 評価AI（ハルシネーション防止） | 生成とは別のモデルが、資料に無い規程・期限・数値、業務の取り違え、座標の誤りを審査。合格しなければ指摘を渡して再生成（回数は設定可）。機械的に判定できる誤り（存在しない業務ID、不正な座標・地図操作）はルールでも検査 |
| 行動方針案（OOA）の3AI多数決 | 3つのAI（既定: gpt-5.6-sol／terra／luna、視点は 確実性・安全／迅速性／資源効率）が**並列に**行動方針案を出し、全案を匿名化・提示順を入れ替えて**3つのAIが相互に順位投票**。ボルダ得点で候補順を決め、同点は第1位票の多い順。3票中2票以上で1位なら「多数決1位」と表示。評価AIが全案の根拠を審査 |
| 3D GIS（CesiumJS） | 回答の地点・範囲（立体表示）・経路を描画。地図をクリックして地点を指定して依頼できる。2D/3D 切替 |
| プロンプトで地図操作 | 「航空写真にして」「2Dで表示」「立入制限区域を青にして」「〇〇へ移動」「前の描画を消して」などを AI が地図操作命令に変換して実行 |
| RAG 管理（/admin） | 業務ドキュメントの登録・編集・削除（編集前の版は `.trash` に退避）、PDF・Word・Excel・PowerPoint 等の取り込み（Microsoft の OSS **MarkItDown** で Markdown 化）、再索引、検索テスト（スコアと根拠を表示）。ベクトルDBの中身は **Qdrant 同梱の管理画面**で確認 |
| 生成AI設定（/admin の「生成AI設定」タブ） | 接続先・APIキー・生成/評価/埋め込みのデプロイ名・推論の深さ・評価AIの有無と再生成回数・3AI構成・モック切替を画面で変更。保存すると再起動なしで反映（`data/config/ai_settings.json` に保存、.env より優先、項目ごとに .env へ戻せる）。APIキーは画面に表示しない。**接続テスト**で各デプロイへの疎通と応答時間を確認 |
| CI/CD | GitHub Actions でテスト・Docker ビルド（CI）、GHCR へのイメージ配布と配備先サーバへの反映（CD） |

### 起動（Docker）

```bash
cp .env.example .env
# .env に AZURE_OPENAI_BASE_URL / AZURE_OPENAI_API_KEY / 各デプロイ名 / ADMIN_TOKEN を設定
docker compose up -d --build
```

- 幕僚支援画面: http://localhost:8000
- RAG 管理画面: http://localhost:8000/admin（`ADMIN_TOKEN` でログイン）
- Qdrant 管理画面: http://localhost:6333/dashboard（localhost のみ公開）
- API ドキュメント: http://localhost:8000/docs

初回起動時、ベクトルDBが空なら `data/gyomu/` を自動で取り込みます。手動で取り込み直す場合:

```bash
docker compose exec staff-support python -m app.ingest --recreate
```

**API キー無しで試す**: `.env` を `LLM_PROVIDER=mock`、`EMBEDDING_PROVIDER=local` にすると、
GPT を呼ばずに画面・RAG 検索・地図描画・地図操作（定型句のみ）・管理画面の流れを確認できます。

### Microsoft Foundry（Azure OpenAI）の準備

1. Microsoft Foundry で Azure OpenAI リソース（またはプロジェクト）を作成
2. モデルをデプロイ
   - 生成AI: `gpt-5.6-terra`（標準）。高精度が必要なら `gpt-5.6-sol`、速度・費用優先なら `gpt-5.6-luna`
   - 評価AI: `gpt-5.6-sol`（推論力重視。生成とは別のデプロイにする）
   - 行動方針案の3AI: `gpt-5.6-sol` / `gpt-5.6-terra` / `gpt-5.6-luna`（`OOA_PANEL` で変更可）
   - 埋め込み: `text-embedding-3-large`
3. `.env` に設定
   - `AZURE_OPENAI_BASE_URL=https://<リソース名>.openai.azure.com/openai/v1/`
   - `AZURE_OPENAI_API_KEY`、`AZURE_OPENAI_CHAT_DEPLOYMENT`、`AZURE_OPENAI_EVAL_DEPLOYMENT`、`AZURE_OPENAI_EMBEDDING_DEPLOYMENT`（**デプロイ名**を指定）

v1 API は OpenAI 互換のため、公式 `openai` パッケージ（`OpenAI` クライアント＋`base_url`）で Responses API と
Structured Outputs（JSON Schema 厳格モード）を使っています。評価AIだけ別リソースに置く場合は
`AZURE_OPENAI_EVAL_BASE_URL` / `AZURE_OPENAI_EVAL_API_KEY` を設定します。

> Microsoft 365 Copilot 自体には一般向けの生成 API が無いため、同じ GPT-5.6 を Microsoft Foundry 経由で使う構成にしています。

### 業務内容データ

`data/gyomu/*.md` に 1 業務 1 ファイルで置きます（管理画面からも登録・編集できます）。
**現在のファイルはすべて動作確認用のサンプルです。実際の業務内容に差し替えてください。**

```markdown
---
id: G-001
name: 人事異動手続
department: 人事課
keywords: [異動, 転勤, 発令]
---
## 概要
...
## 主な手順
1. ...
## 関連規程・様式
- ...
## 留意事項
- ...
```

`##` 見出しごとに検索単位（チャンク）になります。`keywords` は依頼文に含まれるとマッチングのスコアが上がります。

### 地図（CesiumJS）

- CesiumJS 1.148.1 を Docker イメージに同梱（npm 配布物を SHA-256 検証して取り込み）
- 背景地図は国土地理院タイル（標準地図・淡色地図・航空写真）。閉域網では `MAP_DEFAULT_BASEMAP=オフライン`
  （同梱の低解像度画像）、または `MAP_BASEMAPS` で社内のタイルサーバを指定
- `CESIUM_ION_TOKEN` を設定すると、地形の起伏（Cesium World Terrain）と 3D 建物（OSM Buildings）を表示でき、
  対話から「建物を表示して」「地形を表示して」で切り替えられます

### 端末の Docker Desktop に配備（当面の配備先）

```bash
git clone https://github.com/UeEmon/NewMAGI.git && cd NewMAGI
./deploy/local.sh            # CD が GHCR に配布した最新イメージを取得して起動
./deploy/local.sh --build    # 手元のソースからビルドして起動する場合
./deploy/local.sh --down     # 停止
```

`.env` が無ければモック動作（APIキー不要）の設定で作成し、管理画面のトークンを表示します。
main にマージされるたびに CD が amd64 / arm64（Apple Silicon）のイメージを配布するので、
端末で `./deploy/local.sh` を再実行すれば最新版に更新されます。

### CI/CD（GitHub Actions）

| ワークフロー | タイミング | 内容 |
|---|---|---|
| `ci.yml` | PR・main への push | pytest、画面 JS の構文検査、compose 設定検証、Docker ビルド |
| `cd.yml` | main への push・`v*` タグ | テスト → `ghcr.io/<owner>/newmagi-staff-support` へ配布 → 配備先へ SSH で反映・ヘルスチェック |

配備を有効にするには、GitHub の Settings → Environments に `production` を作り、
Variables `DEPLOY_HOST` / `DEPLOY_USER` / `DEPLOY_PATH`、Secrets `DEPLOY_SSH_KEY` / `DEPLOY_KNOWN_HOSTS` を設定します
（未設定ならイメージ配布まで行い、配備はスキップ）。Environment に承認者を設定すれば本番反映前に承認を挟めます。
配備先には Docker Compose v2.24 以上と、`.env`・`data/gyomu/` を用意しておきます。

### 開発

```bash
cd staff_support
pip install -r requirements-dev.txt
python -m pytest -q      # Qdrant はメモリ内、LLM はモック／偽サーバで検証
```

### API

| メソッド | パス | 内容 |
|---|---|---|
| POST | `/api/staff-support` | 幕僚支援（`request`, `history`, `points`, `map_state`） |
| POST | `/api/ooa` | 行動方針案の3AI多数決（入力は `/api/staff-support` と同じ） |
| POST | `/api/match` | 業務マッチングのみ |
| GET | `/api/gyomu` | 業務一覧 |
| GET | `/api/config` | 地図設定 |
| * | `/api/admin/...` | RAG 管理（要 `X-Admin-Token`） |
| GET | `/health` | 状態確認 |
