"""One-off, reads only: the condition choices in TCGMP's own sell form."""
import re, requests
from concurrent.futures import ThreadPoolExecutor
import tcgmarketplace as t
S = "https://thetcgmarketplace.com"
main = requests.get(S + "/static/js/main.cf08b293.js", headers=t.HEADERS, timeout=30).text
names = sorted({f"{a}.{b}.chunk.js" for a, b in re.findall(r'(\d+):"([0-9a-f]{8})"', main)})
print("files,", len(names))
def get(n):
    try:
        r = requests.get(f"{S}/static/js/{n}", headers=t.HEADERS, timeout=20)
        return n, r.text if r.ok and "javascript" in r.headers.get("content-type", "") else ""
    except Exception: return n, ""
with ThreadPoolExecutor(8) as ex: got = [g for g in ex.map(get, names) if g[1]]
print("read", len(got))
seen = set()
def show(tag, n, b, m, x, y):
    s = re.sub(r"\s+", " ", b[max(0, m.start() - x):m.end() + y])
    if s[x:x + 90] not in seen: seen.add(s[x:x + 90]); print(tag, n, s, "\n")
for n, b in got + [("main", main)]:
    for m in list(re.finditer(r"""["'](SP|HP|DMG|DM)["']""", b))[:2]: show("CODE:", n, b, m, 200, 260)
    if re.search(r"(?i)near.?mint", b):
        for m in list(re.finditer(r"(?i)near.?mint", b))[:2]: show("TEXT:", n, b, m, 300, 1500)
