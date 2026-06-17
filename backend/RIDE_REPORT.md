# Ride Report 機能 — 運用 / デプロイ手順

GPX アップロード → Managed Agents でダッシュボード生成 → Discord 通知 →
（任意で）起点マスク済みの公開URL + OGPカード発行、までを cycling-backend に
統合した機能のドキュメント。

## エンドポイント一覧

private（`/r/{secret}/...`、`REPORT_URL_SECRET` で認証）:

| メソッド | パス | 役割 |
|---|---|---|
| GET  | `/r/{secret}/upload` | アップロードフォーム |
| POST | `/r/{secret}/api/ride_report` | GPX(multipart)+course_name受付、job_id即時返却 |
| GET  | `/r/{secret}/jobs/{job_id}` | ジョブ進捗JSON |
| GET  | `/r/{secret}/reports` | レポート一覧（公開状態バッジ） |
| GET  | `/r/{secret}/reports/{ride_id}` | 個別レポート（公開URL発行ボタン） |
| GET  | `/r/{secret}/reports/{ride_id}/dashboard` | 非公開dashboard（GCSプロキシ） |
| POST | `/r/{secret}/api/publish/{ride_id}` | 公開URL発行（起点マスク+OGP生成） |

public（認証なし、Cloud Run経由でGCSから配信）:

| メソッド | パス | 役割 |
|---|---|---|
| GET | `/public/ride/{public_id}` | 起点マスク済み公開dashboard（OGPタグ付き） |
| GET | `/public/ride/{public_id}/og.png` | OGPカード画像 |

## 環境変数 / Secret

Secret Manager（`--set-secrets`、UPPERCASE名）:
`ANTHROPIC_API_KEY`(=anthropic-api-key) / `DISCORD_WEBHOOK_URL` /
`REPORT_URL_SECRET` / `HOME_LAT` / `HOME_LNG`

通常env（`--set-env-vars`）:
`ENV_ID` / `AGENT_ID` / `RIDER_STORE_ID` / `GCP_PROJECT_ID` / `GCS_BUCKET` /
`PUBLIC_BASE_URL`

> Secret は deploy.yml と Makefile の **両方** に同じ内容を記載済み。新規追加時は
> 両方を更新すること。

## Cloud Run フラグ（重要）

- `--no-cpu-throttling` … レスポンス返却後も背景タスク（agentセッション）を
  完走させるため CPU 常時割当が必須。
- `--memory 2Gi` … Playwright/Chromium 用にメモリ増量（旧1Gi）。
- `--min-instances 1` … 既設定。インスタンスを常駐させ背景タスクを維持。

## 段階3: デプロイ前の手元検証 → 本番

main push で自動デプロイされるため、**main へ push する前**に以下で確認する。

### 1. ローカル smoke test（GCP/Playwright結合）

```bash
cd backend && uv run python scripts/smoke_test.py
# 24 passed / 0 failed を確認
```

### 2. ローカル Docker ビルド & 起動（本番イメージの起動確認）

```bash
# リポジトリルートから（Dockerfile は backend/、ビルドコンテキストは .）
cd /path/to/cycling-route-planner
docker build -t cycling-backend:local -f backend/Dockerfile .

# ADC とローカル .env を渡して起動（Firestore/GCS は実プロジェクトに接続）
docker run --rm -p 8080:8080 \
  --env-file .env \
  -e PORT=8080 \
  -v "$HOME/.config/gcloud:/root/.config/gcloud:ro" \
  -e GOOGLE_APPLICATION_CREDENTIALS=/root/.config/gcloud/application_default_credentials.json \
  cycling-backend:local

# 別ターミナルで疎通確認
curl -s localhost:8080/health
curl -s "localhost:8080/r/$REPORT_URL_SECRET/upload" | head
```

### 3. （任意・推奨）ステージング Cloud Run へ手動デプロイ

main を汚さずフル動作（実GPXアップロード→Discord→公開）を確認したい場合、
別サービス名で手動デプロイする:

```bash
PROJECT_ID=$(gcloud config get-value project)
IMAGE="asia-northeast1-docker.pkg.dev/$PROJECT_ID/cloud-run-source-deploy/cycling-backend:staging"
gcloud builds submit --config=backend/cloudbuild.yaml --substitutions=_IMAGE_NAME=$IMAGE .
gcloud run deploy cycling-backend-staging \
  --image "$IMAGE" --region asia-northeast1 --allow-unauthenticated \
  --set-env-vars=ENV_ID=env_xxx,AGENT_ID=agent_xxx,RIDER_STORE_ID=memstore_xxx,GCP_PROJECT_ID=$PROJECT_ID,GCS_BUCKET=$PROJECT_ID-ride-reports,PUBLIC_BASE_URL=https://cycling-backend-staging-XXXX.run.app \
  --set-secrets=ANTHROPIC_API_KEY=anthropic-api-key:latest,ORS_API_KEY=ors-api-key:latest,DISCORD_WEBHOOK_URL=DISCORD_WEBHOOK_URL:latest,REPORT_URL_SECRET=REPORT_URL_SECRET:latest,HOME_LAT=HOME_LAT:latest,HOME_LNG=HOME_LNG:latest \
  --memory 2Gi --cpu 1 --timeout 300 --no-cpu-throttling --min-instances 1 --port 8080
# 初回デプロイ後に得たURLを PUBLIC_BASE_URL に再設定して更新デプロイ。
```

### 4. 本番反映

確認後 main へ merge/push → GitHub Actions が自動で本番 cycling-backend を更新。

## ロールバック手順（デプロイ失敗・不具合時）

Cloud Run はリビジョン単位でトラフィックを即時に戻せる。

```bash
# 現在のリビジョン一覧（新しい順）
gcloud run revisions list --service cycling-backend --region asia-northeast1 \
  --format="table(metadata.name, status.conditions[0].lastTransitionTime)"

# 直前の正常リビジョンへ100%戻す（<PREV_REVISION> を上のリストから選ぶ）
gcloud run services update-traffic cycling-backend --region asia-northeast1 \
  --to-revisions=<PREV_REVISION>=100

# 確認
gcloud run services describe cycling-backend --region asia-northeast1 \
  --format="value(status.traffic)"
```

> ride-report は新規エンドポイントのため、リビジョンを戻せば既存機能も含め
> 完全に従来状態へ復帰する（Firestore/GCS のデータは残るが参照されない）。

## 動作確認チェックリスト（段階3）

- [ ] スマホから `/r/{secret}/upload` でGPXアップロード成功
- [ ] Discord に完成通知（距離/標高/時間/管理URL）
- [ ] `/r/{secret}/reports/{ride_id}/dashboard` で非公開dashboard閲覧
- [ ] 「公開URLを発行」→ `/public/ride/{public_id}` が起点マスク済みで表示
- [ ] OGP: X等URL貼付でカード表示（OGP debuggerで確認）
- [ ] 既存 `/api/plan` `/api/weather` 等が無影響
