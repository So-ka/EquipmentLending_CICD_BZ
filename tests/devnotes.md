py -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
docker compose up -d --wait test-db
.venv\Scripts\python -m pytest

//
.venv\Scripts\Activate.ps1
//

# Run the whole stack behind nginx:
docker compose up --build -d --wait
# http://localhost:8000

# Run one service directly (needs its DATABASE_URL and the other service):
.venv\Scripts\python -m flask --app services.items.wsgi run --port 8001
.venv\Scripts\python -m flask --app services.loans.wsgi run --port 8002
