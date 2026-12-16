# AGENTS.md

## Global policy

Follow the global `~/.codex/AGENTS.md` working policy. After implementation, run
exactly one smallest check that directly covers the changed layer. Do not
automatically combine tests, lint, type checks, or builds. Commands below are
references, not authorization for an automatic full-suite run.

## PPT-agent 범용 구현 원칙 (필수)

- 설계, 시안, 실험, 벤치마크, 제품 코드, 검증 도구와 하위 에이전트 모두에 적용한다. 사용자가 다시 확인하지 않아도 작업 시작 전에 이 기준을 적용하고, 위임 시 같은 기준을 명시한다.
- 문서명, 회사명, 템플릿 ID, 페이지 번호·순서, 특정 문구, 토큰·도형 ID, 고정 좌표에 맞춰 생성 경로, 레이아웃, 강조 대상, 모델이나 검수 예외를 지정하지 않는다. 샘플별 정답을 프롬프트, 설정, 매핑표, 전처리나 후처리에 옮기는 것도 금지한다.
- 입력의 의미·계층·관계·밀도·실측 크기와 템플릿에서 읽은 디자인 규칙, 사용자가 선택한 정책을 공통 계약으로 처리한다. 원본 위치·식별자는 보존과 추적에 쓸 수 있다. 페이지 번호 등은 평가 대상 선정과 결과 대조에만 쓰고 생성 판단에는 쓰지 않는다.
- 구현 전에 샘플을 바꾸거나 페이지 순서와 식별자를 바꿔도 같은 경로가 작동하는지 검토한다. 전용 분기가 필요해 보이면 공통 구조에서 원인을 해결한다. 처리할 수 없는 입력은 제한과 원인을 드러내고 수작업 보정으로 통과시키지 않는다.
- 범용성은 개발에 쓰지 않은 콘텐츠와 다른 템플릿에 동일한 경로를 수정 없이 적용한 증거로 판단한다. 미검증 범위는 명시한다. 사전 지정이나 수동 보정이 들어간 과거 시안은 참고용으로 구분하고 범용 품질·성능이나 제품 완료의 근거로 삼지 않는다.

## Project overview

Presenton is a self-hostable AI presentation generator. It uses a Python 3.11
FastAPI backend and a Next.js 16/React 19 frontend. This fork is web-only: it
does not ship or support an Electron desktop shell. It generates presentations
from prompts or documents and exports editable PPTX and PDF files.

This fork adds Korean UI defaults, Windows-native development fixes, offline
Korean OCR assets, and an svg slide generation pipeline (the authored HTML mode
was removed 2026-11-09). Preserve API values,
provider/model IDs, and other logic literals in English unless a task explicitly
requires changing them.

## Upstream

This fork was derived from the official Presenton project
([`presenton/presenton`](https://github.com/presenton/presenton)) and is now
maintained independently: it does not track, pin, or import upstream changes.
The GitHub repository `xorrbss/ppt-agent` is the source of truth (decided
2026-11-06): branches, pull requests and merges happen there, and Codex cloud
connects to it. The Bitbucket repository (`bitbucket.org/ibizsoftware/devax-ppt`)
is a mirror kept for its CI (`bitbucket-pipelines.yml`): push GitHub `main` to it
after merges so the Bitbucket gates run; never commit there first. Keep the upstream
license and NOTICE attribution.

## Repository map

- `servers/fastapi/`: backend, generation pipelines, persistence, auth, export,
  provider integrations, and tests. Dependencies are managed with `uv`.
- `servers/nextjs/`: App Router frontend, editor, templates, Redux state, and API
  proxy routes.
- `scripts/`: local proxy, automation CLI, and repository maintenance scripts.
- `app_data/`: local runtime data and secrets. Never commit its contents.
- `RUNNING-LOCAL.md`: authoritative notes for this fork's Windows workflows.
- `CLAUDE.md`: detailed architecture and implementation notes that also apply to
  work in this repository.

## Setup and run commands

Run commands from the indicated directory.

For the daily multi-user local stack, always use `scripts/start-local-stack.ps1`.
Do not launch `servers/fastapi/server.py` by hand: that path can silently fall
back to SQLite when `DATABASE_URL` is absent. The managed stack must fail closed
unless the API and both operation controllers use PostgreSQL.

When a code change requires a running local server to reload before it takes
effect, reload or restart only the affected server automatically. Prefer HMR,
preserve the existing ports and launch environment, and leave unaffected
processes running.

### Full local stack (preferred full local workflow)

```powershell
cd servers/fastapi; uv sync
cd ../nextjs; npm install
cd ../..
.\scripts\start-local-stack.ps1
```

Prerequisites: Node.js LTS, npm, Python 3.11, and `uv`. The first setup may need
network access for untracked generated dependencies and export assets. This
script brings up PostgreSQL, FastAPI, controllers, Next.js, and the
single-origin local proxy together, in dependency order; see `RUNNING-LOCAL.md`
for the full description, `-Status`/`-Stop` flags, and why processes should not
be started by hand.

### Backend

```powershell
cd servers/fastapi
uv sync
$env:APP_DATA_DIRECTORY="..\..\app_data"
$env:USER_CONFIG_PATH="..\..\app_data\userConfig.json"
$env:NEXT_INTERNAL_URL="http://localhost:5000"
$env:MIGRATE_DATABASE_ON_STARTUP="true"
uv run python server.py --port 8000 --reload false
```

`APP_DATA_DIRECTORY` is required. On Windows, keep uvicorn reload disabled unless
the task specifically needs it. Keep startup migrations enabled for normal local
runs; Alembic upgrades are idempotent.

### Frontend

```powershell
cd servers/nextjs
npm install
$env:FAST_API_INTERNAL_URL="http://127.0.0.1:8000"
$env:USER_CONFIG_PATH="..\..\app_data\userConfig.json"
npm run dev
```

For the complete web flow, run `node scripts/presenton-local-proxy.mjs` from the
repository root and use `http://localhost:5000` as the single origin.

### Optional MCP server

The Docker `start.js` entrypoint does not start MCP by default. Set
`ENABLE_MCP_SERVER=true` to opt in; production still passes `--reload false`.
Direct local execution is itself an explicit opt-in:

```powershell
cd servers/fastapi
uv run python mcp_server.py --port 8001 --reload false
```

The Docker nginx `/mcp` and `/mcp/` routes require a valid Presenton session or
admin API-key bearer credential before a request is proxied to MCP.

## Verification

Choose exactly one narrowest relevant check. Broaden verification only for the
high-impact changes listed in the global policy or when the user requests it.

```powershell
# Backend
cd servers/fastapi
uv run pytest tests/unit/test_dict_utils.py
uv run pytest  # Full backend suite: explicit user request only

# Frontend
cd servers/nextjs
npm run lint
npm run build
```

Next.js build output is `.next-build`, not `.next`.

## Engineering conventions

- Keep changes scoped and extend existing architecture before adding parallel
  abstractions.
- Do not edit generated build output, caches, downloaded runtimes, or local app
  data unless the task explicitly targets them.
- Never expose or commit API keys from `.env` or `app_data/userConfig.json`.
- Backend REST endpoints live in `servers/fastapi/api/v1/ppt/endpoints/`.
- Put provider selection/configuration logic in `utils/llm_provider.py` and
  `utils/llm_config.py`, not in endpoints.
- When adding or renaming public provider settings, keep `utils/get_env.py`,
  `start.js`, `docker-compose.yml`, and the README environment table aligned.
- Built-in slide templates belong in
  `servers/nextjs/app/presentation-templates/`; keep each component's schema in
  sync with its editable/rendered structure.
- Preserve same-origin routing assumptions: `/api/v1/*` reaches FastAPI and other
  application routes reach Next.js through the proxy in full web runs.
- Prefer tests near the affected layer. Backend tests are grouped under `unit/`,
  `integration/`, `edge_cases/`, and `regression/`.
- Preserve unrelated user changes in a dirty worktree.

## Export and rendering notes

- PPTX/PDF export runs in isolated `export.pptx`/`export.pdf` workspace operations; there is no separate export runtime to sync.
- Rendering requires Chrome/Chromium; `CHROME_PATH` or
  `PUPPETEER_EXECUTABLE_PATH` can override auto-detection.
- svg is the only generation strategy; authored decks are listed as unsupported
  and can only be deleted. See `CLAUDE.md` and
  `docs/authored-removal-execution-20261109.md`.
- `USER_CONFIG_PATH` must be present in the Next.js process as well as FastAPI;
  omitting it can cause configuration checks and route redirects to fail.
