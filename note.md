ngrok http 8000 --url https://emcee-drench-dove.ngrok-free.dev


python3 -m venv venv
. venv/bin/activate

pip install -r requirements.txt
set -a; . ./.env; set +a
uvicorn main:app --reload


git init
git add . && git commit -m "yenileme"

git checkout --


git init
git branch -M main
git add .
git status

git commit -m "CommerAI yeniləməsi2"
git remote add origin https://github.com/liyevsuleyman071-cloud/CommerAI.git
git push -u origin main

git init
git branch -M main
git add .
git status

git commit -m "CommerAI yeniləməsi2"
git push -u origin main

