# Cycling Route AI Planner

> Upload a ride's GPX and an AI agent produces a polished ride report — route map, gradient & climb analysis, and that day's weather — then publishes a start‑masked public page with an auto‑generated OGP card.
>
> 個人開発の AI エージェント実運用システム。GPX をアップロードすると、Anthropic の Managed Agents が解析・レポート生成を行い、自宅周辺をマスクした公開ページと OGP カードを自動発行します。

**🚴 Live demo（稼働中）** — 本番 **Cloud Run 上で実際に稼働しているシステム**です。下記は実際に生成・公開されたライドレポートです：
**→ https://cycling-backend-1010478563120.asia-northeast1.run.app/public/ride/e4874bff0de84320a3a5710666c5b2aa**

## 概要

サイクリングのための 2 つの AI 機能を備えた Web アプリケーションです。

- **ライドレポート生成（中核）** — 走行ログ（GPX）をアップロードすると、AI エージェントがコース図・勾配ヒートマップ・クライム分析・当日の気象を含む HTML ダッシュボードを生成し、自宅周辺を秘匿した公開ページ＋OGP カードを発行、Discord に完了通知します。
- **ルートプランナー** — 出発地・目的地・好みを与えると、地図・標高・気象を統合して Claude が最適ルートと装備・注意点を提案します（SSE でストリーミング表示）。

採用・受託評価向けに、**技術選定の理由と設計判断**を本 README に明記しています。

## デモ

冒頭の **Live demo** リンクが、本番環境で実際に生成・公開されたライドレポートです（自宅周辺 500m を除いた座標と、市レベルへ丸めた地名のみを含みます。[マスキング設計](#3-個人情報の多層マスキング)参照）。

- スクリーンショット / OGP カード:

  | ダッシュボード | OGP カード |
  |---|---|
  | ![ライドレポート ダッシュボード](docs/images/route_planner_dashboard.png) | ![OGP カード](docs/images/route_planner_OGP_card.png) |

## アーキテクチャ

本システムは **バックエンド・フロントエンド・インフラ（GCP）・AI エージェント連携までを、設計から構築・運用まで個人で一貫して担って**います。

```mermaid
flowchart LR
    U[ユーザー / スマホ] -->|GPX アップロード| API
    subgraph CR["Cloud Run (backend / FastAPI)"]
      API[REST + SSE API] --> PIPE[Ride パイプライン]
      PIPE --> GPX[GPX 解析\nPython stdlib]
      PIPE --> AG[Managed Agents セッション]
      PIPE --> MASK[起点・地名マスキング]
      MASK --> OGP[OGP カード生成\nPlaywright]
    end
    AG <-->|Skill / Memory Store / custom tools| ANTH[(Anthropic\nManaged Agents)]
    PIPE -->|メタデータ| FS[(Firestore)]
    PIPE -->|HTML / 画像 / GPX| GCS[(Cloud Storage)]
    PIPE -->|完了通知| DC[(Discord)]
    WEB[client / React + Vite] -->|/api/plan, /api/weather …| API
    API -->|ルート / 標高 / 天気| EXT[(OpenRouteService / OpenMeteo)]
```

**データフロー（ライドレポート）**
`GPX アップロード → GPX 解析（距離・獲得標高・停止検出）→ Managed Agents セッションでダッシュボード生成 → Firestore/GCS に保存 → 「公開」操作で起点マスク済みコピー＋OGP を発行 → Discord 通知`

**コンポーネント分割**

| ディレクトリ | 役割 | 主な技術 |
|---|---|---|
| `backend/` | REST/SSE API、Ride パイプライン、Managed Agents 連携、マスキング、OGP、永続化、通知 | FastAPI, Anthropic SDK, google-cloud-firestore/storage, Playwright, Jinja2 |
| `planner/` | ルート生成・標高・気象・リスク評価・Claude 用コンテキスト構築（外部依存を切り離した純ロジック層） | httpx, OpenRouteService, OpenMeteo |
| `client/` | 地図・標高グラフ・分析テキストのストリーミング表示・GPX エクスポート | React 18, TypeScript, Vite, Leaflet, Recharts |

## 技術的なハイライト

設計判断（なぜそうしたか）とセットで記載します。

### 1. レポート生成に Anthropic Managed Agents を採用

- **Skill でダッシュボードのデザインと生成手順を定義**し、**Memory Store でライダープロファイルと過去ライドの学びを保持**、**Environment/Agent の ID 固定でバージョンを運用**しています（セッションは固定の agent + environment を再利用し、`read_write` の Memory Store を attach）。
- **なぜ生 API でなく Managed Agents か**: ①ダッシュボードの体裁を Skill としてサーバ側に切り出すことで、アプリのデプロイと生成ロジック（プロンプト/手順）の更新を分離できる。②Memory Store により「前回より速い」等の継続的な文脈をセッションをまたいで保持でき、毎回プロンプトに全履歴を詰め込む必要がない。③Environment 固定で出力の再現性を担保できる。
- 峠座標の取得（`get_pass_coords`）やエージェント生成 HTML のスクリーンショット（`render_screenshot`）は **custom tool** として実装し、エージェントの自律生成にアプリ固有の機能を注入しています。

### 2. 認証情報をバックエンドへ集約し、フロントへ一切露出しない

- 地図タイルは **キー不要の OpenStreetMap** を使用、ルート/標高/気象などの外部 API はすべて **バックエンド経由**で呼び出します。フロントエンドのビルド成果物に API キーは含まれません（フロントの設定値はバックエンド URL のみ）。
- 本番のシークレットは **Cloud Run + Secret Manager** で注入し、リポジトリにもクライアントにも実値を置きません（`.env.example` はプレースホルダのみ）。
- **なぜ**: フロント露出キーはリファラ制限などの運用負荷とリスクを伴うため、秘匿点をサーバ 1 箇所に集約し、攻撃面と漏洩経路を最小化する判断です。

### 3. 個人情報の多層マスキング

公開ページは「自宅が割れない」ことを**多層の防御**で担保します。

- **座標（描画）**: トラックから自宅 500m 圏内の点を除去し、開始/終了マーカー座標も書き換え。最後に**フェイルクローズドの検査**（自宅圏内の座標リテラルが HTML に 1 つでも残れば公開せず例外）を通します。
- **地名（テキスト）**: 逆ジオコーディングやメモリ由来でエージェントが本文に書いた近傍の町名を、**出力後に市レベルへ丸める**（例: 町名 → 市名）スクラブを実施。
- **なぜ**: 座標だけマスクしても本文テキストに町名が残れば居住地が推定可能なため、「描画」と「文章」の両面を別レイヤで処理しています。

### 4. 依存ゼロ＋実データ校正の GPX 解析

- GPX 解析は **Python 標準ライブラリのみ**（`xml.etree`）で実装。Strava エクスポートの名前空間付き GPX をローカルタグ名でマッチし、外部ライブラリを増やさずに堅牢化しています。
- **獲得標高は参照ライド（69.7km / 1,695m）で校正**し、密なトラックポイントで緩斜面を取りこぼさないようノイズ閾値を決定。停止検出なども含め、表示値の妥当性を実データで検証しています。
- **なぜ**: 1 機能のためだけに重い依存を増やさず、かつ「数値が現実と合う」ことを最優先したためです。

### 5. OGP 画像の動的生成と「単一データソース」化

- OGP カードは **1200×630 の自己完結 HTML**（インライン CSS・外部アセットなし）で構成し、ルートのミニマップは**マスク済み座標から SVG ポリラインで直接描画**（Leaflet やタイル取得を避け、ネットワーク非依存で決定的にレンダリング）、共有 Playwright で PNG 化します。
- **表示値の不整合を防ぐため、エージェント生成ダッシュボードを唯一の真実とし**、OGP のタイトルや主要指標（距離・獲得標高など）はダッシュボード HTML から抽出します。バックエンドで標高を再計算して二重定義になる事故を避ける設計です。

### 運用コスト

- **1 レポート生成あたりの実コストは約 $1.2**（Managed Agents のトークン消費を実測）。生成セッションのトークン使用量をログに記録し、コストを把握した上で運用しています。

## セットアップ / 開発

### 前提

- **Python 3.11+** と [uv](https://docs.astral.sh/uv/)
- **Node.js 18+**（Vite 5 / React 18）
- レポート生成・OGP を動かす場合: **Playwright のブラウザ**（`uv run playwright install chromium`）と GCP 認証情報（Firestore/Cloud Storage）

### 初回セットアップ

```bash
make setup     # .env を生成し、backend/planner 依存(uv)・eval 依存・client 依存(npm) を導入
```

`.env` を編集してキー類を設定します（実値は記載しません。項目は [`.env.example`](.env.example) を参照）。

### 開発・テスト

```bash
make dev       # backend (FastAPI) + frontend (Vite) を同時起動
make test      # 3 スイートを独立実行し、末尾に per-suite の PASS/FAIL を集約表示
make typecheck # mypy (strict)
```

`make test` は **backend / planner / client** を順に走らせ、途中で停止しません。**planner（69 件）・client（36 件）は全通過**し、**backend は一部が既知の外部依存テストで失敗**します（[Known Issues](#テスト--known-issues) 参照）。終了コードは planner/client の結果のみを反映します。

### 主な環境変数（実値は設定しない／[`.env.example`](.env.example) 参照）

| 区分 | 変数 | 備考 |
|---|---|---|
| LLM | `ANTHROPIC_API_KEY`, `ENV_ID`, `AGENT_ID`, `RIDER_STORE_ID` | Managed Agents の Environment/Agent/Memory Store。本番は Secret Manager 等で注入 |
| 外部 API | `ORS_API_KEY`, `STRAVA_CLIENT_ID/SECRET` | OpenMeteo はキー不要 |
| 公開/通知 | `REPORT_URL_SECRET`, `DISCORD_WEBHOOK_URL`, `PUBLIC_BASE_URL` | 管理 UI のアクセスシークレット等 |
| マスキング | `HOME_LAT`, `HOME_LNG`, `HOME_CITY`, `HOME_PLACE_NAMES` | 自宅周辺の秘匿に使用 |
| GCP | `GCP_PROJECT_ID`, `GCS_BUCKET` | 環境固有。コードにデフォルト値は持たせない |

### デプロイ

`main` への push で **GitHub Actions** が **Cloud Run** へ自動デプロイします（Artifact Registry へイメージ push、Secret Manager からシークレット注入）。手順は [DEPLOY.md](DEPLOY.md) / [backend/RIDE_REPORT.md](backend/RIDE_REPORT.md)。

## テスト / Known Issues

| スイート | 件数 | 状態 |
|---|---|---|
| `planner`（pytest） | 69 | ✅ 全通過 |
| `client`（vitest） | 36 | ✅ 全通過 |
| `backend`（pytest） | 23（19 ✅ / 4 既知失敗） | ⚠️ 下記 Known Issues |

backend の 4 件は**実装の不具合ではなく、テストの外部依存・時間依存**に起因します。

### 1. 天気・ルート系テストが外部 API に直接依存（2 件）

- 対象: `test_api.py::test_get_weather`, `test_api.py::test_plan_route_streaming`
- 原因: テストが外部 API（OpenMeteo / OpenRouteService）をモックせず実呼び出しするため、キー未設定環境では `403` になったり、ハードコードされた過去日付に予報が無く `404` になる。エンドポイント実装自体は期待どおり動作。
- 対処方針: 外部クライアントをモック化し、固定レスポンスでキー/ネットワークに依存せず CI 安定実行できる形へリファクタ予定。

### 2. Strava フィットネス判定テストが現在時刻に依存（2 件）

- 対象: `test_strava.py::TestBuildFitnessProfile::test_intermediate_profile`, `test_advanced_profile`
- 原因: 判定がライド頻度を「`datetime.now()` 基準の直近 90 日」で算出する一方、テストの活動日が固定値のため、時間経過で 90 日窓を外れ判定がずれる。
- 対処方針: 基準時刻を注入できるようにする（クロック注入）、または fixture 日付を相対化し、決定的なテストへ改善予定。

## 🔗 関連プロジェクト

「**計画 → 走行 → 振り返り**」を、次の3リポジトリで1つのシステム群として構成しています。

| リポジトリ | 役割 | フェーズ |
|---|---|---|
| **[cycling-route-planner](https://github.com/FujiiNoritsugu/cycling-route-planner)**（本リポジトリ） | GCP Cloud Run バックエンド。AIルート提案・ライドレポート生成 | 計画 / 振り返り |
| [cycling_computer](https://github.com/FujiiNoritsugu/cycling_computer) | Android クライアント（Flutter + Rust）。ライブ計測・地図・記録 | 走行 |
| [cycling_analyzer](https://github.com/FujiiNoritsugu/cycling_analyzer) | GPX解析の Rust 計算コア（flutter_rust_bridge） | 走行（解析） |

## ライセンス

[MIT License](LICENSE) で公開します。
