"""One-off, reads only: which script version is live, and whether it knows conditions."""
import collections, os
import auto_tcgmp_sync as s
p = os.environ["SHEETS_PASSCODE"]
a = s.sheets_post(p, {"action": "audit"})
print("files, version", a["version"], "stuck", a["stuck"])
print("orders", len(a["orders"]), "with a condition field", sum("condition" in o for o in a["orders"]),
      collections.Counter((o["status"], o.get("condition")) for o in a["orders"]))
