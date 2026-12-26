ngrok http 8000 --url https://emcee-drench-dove.ngrok-free.dev


python3 -m venv venv
. venv/bin/activate



pip install -r requirements.txt
set -a; . ./.env; set +a
uvicorn main:app --reload


git init
git add . && git commit -m "backup"

git checkout --


