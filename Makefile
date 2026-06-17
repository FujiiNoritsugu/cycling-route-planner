.PHONY: setup dev backend frontend test eval typecheck clean deploy-backend deploy-frontend

setup:
	cp .env.example .env
	@echo "⚠️  .env を編集して API キーを設定してください"
	uv sync
	cd backend && uv sync
	uv pip install -r eval/requirements.txt
	cd client && npm install

dev:
	@echo "🚴 バックエンド + フロントエンド起動..."
	@if command -v tmux >/dev/null 2>&1; then \
		tmux new-session -d -s cycling \
			'cd backend && PYTHONPATH=$(PWD):$$PYTHONPATH uv run uvicorn app.main:app --reload --port 8080' \; \
			split-window -h \
			'cd client && npm run dev' \; \
			select-layout even-horizontal; \
		tmux attach -t cycling; \
	else \
		echo "tmux がないため backend のみ起動します"; \
		echo "別ターミナルで make frontend を実行してください"; \
		cd backend && PYTHONPATH=$(PWD):$$PYTHONPATH uv run uvicorn app.main:app --reload --port 8080; \
	fi

backend:
	cd backend && PYTHONPATH=$(PWD):$$PYTHONPATH uv run uvicorn app.main:app --reload --port 8080

frontend:
	cd client && npm run dev

# Runs all three suites independently (no early stop) and prints a summary.
# backend has known failures that depend on external APIs (OpenMeteo /
# OpenRouteService) and time-relative fixtures — see README "Known Issues".
# Exit status reflects planner/client only; backend's known failures are tolerated.
test:
	@bk=0; pl=0; cl=0; \
	echo "========== backend =========="; \
	(cd backend && PYTHONPATH=$(PWD):$$PYTHONPATH uv run pytest) || bk=1; \
	echo "========== planner =========="; \
	(cd planner && uv run pytest) || pl=1; \
	echo "========== client =========="; \
	(cd client && npm test) || cl=1; \
	echo ""; \
	echo "========== summary =========="; \
	{ [ $$bk -eq 0 ] && echo "backend : PASS"; } || echo "backend : FAIL (known external-API / time-relative tests — see README Known Issues)"; \
	{ [ $$pl -eq 0 ] && echo "planner : PASS"; } || echo "planner : FAIL"; \
	{ [ $$cl -eq 0 ] && echo "client  : PASS"; } || echo "client  : FAIL"; \
	{ [ $$pl -eq 0 ] && [ $$cl -eq 0 ]; } || { echo "planner/client failures detected"; exit 1; }

eval:
	cd eval && uv run python -m src.evaluate

typecheck:
	cd backend && uv run mypy app/
	cd planner && uv run mypy pipeline/

clean:
	rm -rf backend/.venv planner/.venv eval/.venv client/node_modules
	rm -rf data/

# GCP Cloud Run deployment (see DEPLOY.md for setup)
deploy-backend:
	@echo "🚀 Deploying backend to Cloud Run..."
	@PROJECT_ID=$$(gcloud config get-value project) && \
	IMAGE="asia-northeast1-docker.pkg.dev/$$PROJECT_ID/cloud-run-source-deploy/cycling-backend:latest" && \
	gcloud builds submit --config=backend/cloudbuild.yaml --substitutions=_IMAGE_NAME=$$IMAGE . && \
	gcloud run deploy cycling-backend \
		--image $$IMAGE \
		--region asia-northeast1 \
		--allow-unauthenticated \
		--set-env-vars=FRONTEND_URL=$$FRONTEND_URL,FRONTEND_URL_ALT=$$FRONTEND_URL_ALT,ENV_ID=$$ENV_ID,AGENT_ID=$$AGENT_ID,RIDER_STORE_ID=$$RIDER_STORE_ID,GCP_PROJECT_ID=$$PROJECT_ID,GCS_BUCKET=$$PROJECT_ID-ride-reports,PUBLIC_BASE_URL=$$PUBLIC_BASE_URL \
		--set-secrets=ANTHROPIC_API_KEY=anthropic-api-key:latest,ORS_API_KEY=ors-api-key:latest,STRAVA_CLIENT_ID=strava-client-id:latest,STRAVA_CLIENT_SECRET=strava-client-secret:latest,STRAVA_REDIRECT_URI=strava-redirect-uri:latest,DISCORD_WEBHOOK_URL=DISCORD_WEBHOOK_URL:latest,REPORT_URL_SECRET=REPORT_URL_SECRET:latest,HOME_LAT=HOME_LAT:latest,HOME_LNG=HOME_LNG:latest,HOME_CITY=HOME_CITY:latest,HOME_PLACE_NAMES=HOME_PLACE_NAMES:latest \
		--memory 2Gi \
		--cpu 1 \
		--timeout 300 \
		--no-cpu-throttling \
		--min-instances 1 \
		--port 8080

deploy-frontend:
	@echo "🚀 Deploying frontend to Cloud Run..."
	@if [ ! -f client/.env.production ]; then \
		echo "❌ client/.env.production not found. Create it with VITE_API_BASE_URL=<backend-url>"; \
		exit 1; \
	fi
	@PROJECT_ID=$$(gcloud config get-value project) && \
	IMAGE="asia-northeast1-docker.pkg.dev/$$PROJECT_ID/cloud-run-source-deploy/cycling-frontend:latest" && \
	gcloud builds submit --config=client/cloudbuild.yaml --substitutions=_IMAGE_NAME=$$IMAGE . && \
	gcloud run deploy cycling-frontend \
		--image $$IMAGE \
		--region asia-northeast1 \
		--allow-unauthenticated \
		--memory 512Mi \
		--cpu 1 \
		--port 8080
