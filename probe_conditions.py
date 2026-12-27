"""One-off, reads only: which conditions TCGMP offers, and whether an order says which one was bought."""
import collections, json, re, random
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import requests
import auto_tcgmp_sync as sync
import tcgmarketplace as t

S = "https://thetcgmarketplace.com"
seen, todo = {}, [S + "/", S + "/howtouse"]
while todo and len(seen) < 80:
    u = todo.pop(0)
    if u in seen: continue
    try: body = requests.get(u, headers=t.HEADERS, timeout=20).text
    except Exception as e: print("ERR", u, e); seen[u] = ""; continue
    seen[u] = body
    for m in re.findall(r'(?:src|href)="([^"]+\.js)"', body): todo.append(m if m.startswith("http") else S + "/" + m.lstrip("/"))
    for m in re.findall(r'["\']((?:\./|/)?(?:_next/static/|static/js/|assets/)?[\w\-./]+\.js)["\']', body)[:60]:
        todo.append(S + "/" + m.lstrip("./"))
print(len(seen), "files,", sum(map(len, seen.values())), "characters")
out = set()
for u, b in seen.items():
    for m in re.finditer(r"Near ?Mint|Lightly|Slightly|Heavily|Damaged", b):
        out.add(re.sub(r"\s+", " ", b[max(0, m.start() - 160):m.end() + 260]))
for s in sorted(out, key=len)[:14] + [x for x in out if '"NM"' in x or "'NM'" in x][:6]: print("SITE:", s, "\n")

mine = json.loads(Path("backups/shop-listings.json").read_text())
ids = random.Random(1).sample(sorted({r["product_id"] for r in mine}), 500)
def look(p):
    try: return [(l.get("crd_condition"), l.get("crd_language")) for l in t._get_listings(p) or []]
    except Exception as e: return [("ERR", str(e)[:60])]
with ThreadPoolExecutor(8) as ex: rows = [r for x in ex.map(look, ids) for r in x]
print("live listings by condition:", collections.Counter(r[0] for r in rows).most_common())
h = {"Authorization": t.get_token()}
def shape(o, p=""):
    if isinstance(o, dict): return {k: shape(v) if isinstance(v, (dict, list)) else ("<value>" if "cond" not in k.lower() else v) for k, v in o.items() if not re.search("user|mail|phone|name|address", k, re.I)}
    if isinstance(o, list): return [shape(x) for x in o[:1]]
    return "<value>"
print("ORDER:", json.dumps(shape(sync.read_order("SG0000614160", h)))[:1800])
