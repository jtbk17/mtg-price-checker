"""One-off, reads only: the condition choices in TCGMP's own sell form."""
import re, requests
import tcgmarketplace as t
S = "https://thetcgmarketplace.com"
home = requests.get(S + "/", headers=t.HEADERS, timeout=20).text
js = [m if m.startswith("http") else S + "/" + m.lstrip("/") for m in re.findall(r'(?:src|href)="([^"]+\.js[^"]*)"', home)]
print("files,", js)
out = {}
for u in js + [S + "/howtouse"]:
    b = requests.get(u, headers=t.HEADERS, timeout=30).text
    print(u.split("/")[-1], len(b))
    for m in re.finditer(r"""["'](SP|HP|DMG|DM|LP|PL)["']""", b):
        s = re.sub(r"\s+", " ", b[max(0, m.start() - 220):m.end() + 260]); out.setdefault(m.start() // 500, s)
    for m in list(re.finditer(r"(?i)mint condition|slightly played|card condition|conditions?\b.{0,40}(?:mint|played)", b))[:5]:
        print("TEXT:", re.sub(r"\s+", " ", b[max(0, m.start() - 200):m.end() + 400]))
print(len(out), "places")
for s in list(out.values())[:14]: print("CODE:", s, "\n")
