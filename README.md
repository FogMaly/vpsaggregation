# VPS Aggregation

A split frontend/backend prototype for a VPS aggregation control plane.

## Structure

- `frontend/`: Vue 3 + Vite management UI
- `control-plane/`: FastAPI-based backend control plane

## Frontend

```bash
cd frontend
npm install
npm run dev
```

## Backend

```bash
cd control-plane
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

## Configuration

Copy `.env.example` to `.env` and adjust values as needed.

The backend reads configuration from environment variables such as:

- `CP_DB_URL`
- `CP_REDIS_URL`
- `CP_REDIS_PASSWORD`
- `CP_API_SECRET_KEY`
- `CP_API_PORT`

## Notes

- Local dependencies and build output are ignored by Git.
- This repository intentionally excludes local design exports and machine-specific state.
