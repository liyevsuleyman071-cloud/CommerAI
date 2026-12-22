ngrok http 8000 --url https://emcee-drench-dove.ngrok-free.dev


python3 -m venv venv
. venv/bin/activate



pip install -r requirements.txt
set -a; . ./.env; set +a
uvicorn main:app --reload


git init
git add . && git commit -m "backup"

git checkout --

python -c "
from product_ai import _fetch_html, _collect_image_candidates
from bs4 import BeautifulSoup

url = 'https://www.temu.com/az-en/2025--full-touch-smartwatch-for-men-and-women-wireless-calling-texting-multiple-sports--remote-camera-control-fitness--outdoor-led-lighting-compatible-with--and-iphone-usb-charging-alloy-case-silicone-strap-metal-strap-g-601104999753013.html?_oak_mp_inf=ELXK7s%2B61ogBGiBjMzI3MDI1NTFmZDk0Y2Y2YTA3NDczOTRmMTU5OWFhZSCw7tusqDQ%3D&top_gallery_url=https%3A%2F%2Fimg.kwcdn.com%2Fproduct%2Ffancy%2Fe8c3b645-4fb0-407a-8e61-5dd7215d1d35.jpg&spec_gallery_id=601104999753013&refer_page_sn=10005&freesia_scene=1&_oak_freesia_scene=1&_oak_rec_ext_1=MTIwNw&_oak_gallery_order=2132163774%2C537033901%2C647482546%2C2015081184%2C1808173248&refer_page_el_sn=200024&refer_page_name=home&refer_page_id=10005_1797537592437_wf7o9qoauw&_x_sessn_id=81dle8ctk1'
html, final = _fetch_html(url)
print('final_url:', final)
print('html_len:', len(html))

soup = BeautifulSoup(html, 'html.parser')
print('og:image:', (soup.find('meta', attrs={'property': 'og:image'}) or {}).get('content'))
print('twitter:image:', (soup.find('meta', attrs={'name': 'twitter:image'}) or {}).get('content'))
print('img sayı:', len(soup.find_all('img')))
print('srcset-li img sayı:', len(soup.find_all('img', srcset=True)))
print('JSON-LD script sayı:', len(soup.find_all('script', type='application/ld+json')))

candidates = _collect_image_candidates(soup, final)
print('Namizəd sayı:', len(candidates))
for i, c in enumerate(candidates[:15], 1):
    print(f'  {i}. {c}')
"