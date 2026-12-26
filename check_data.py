"""Shows what is in your dataset and whether the app reads it. Run: python check_data.py"""
from twiggy import seed

if not any(seed.DATA_DIR.rglob("*.json")):
    raise SystemExit(f"No JSON files found in {seed.DATA_DIR}")
raw_r, raw_d = seed._read("restaurants"), seed._read("dishes")
print("Restaurant fields:", sorted(raw_r[0]))
print("First restaurant:", {k: v for k, v in raw_r[0].items() if k != "description"})
print("Dish fields:", sorted(raw_d[0]))
for field in ("veg_type", "spice_level", "jain_friendly"):
    print(f"{field} values:", sorted({str(d.get(field)) for d in raw_d})[:12])
restaurants, dishes = seed.normalize(raw_r, raw_d)
print("Loaded:", len(restaurants), "restaurants,", len(dishes), "dishes")
print("Cities:", sorted({r["city"] for r in restaurants}))
print("Open restaurants:", sum(r["is_open"] for r in restaurants))
print("Restaurants without a map position:", sum(not (r["lat"] and r["lng"]) for r in restaurants))
