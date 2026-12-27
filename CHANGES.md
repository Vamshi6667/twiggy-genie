# Changes since the first version

## Vercel and chat replies (latest)
- Built-in chat replies that need no model key: greetings, help, cart, clear cart, track, cancel, recommend,
  restaurants, profile, emergency. (`genie/replies.py`, `genie/agent.py`)
- Without a key, simple orders such as "order masala dosa" work, with the same preview and "yes" step.
- Vercel support: new `app.py`, `.python-version`, `.vercelignore`; per-request MCP and in-process calls
  from Genie. (`twiggy/app.py`)
- The order simulator now catches up after a gap. (`twiggy/service.py`)
- `.venv` and `.vercel` added to `.gitignore`.

## Your dataset
- Reads `veg_type`, including egg dishes. (`twiggy/seed.py`)
- Enforces `open_hours` in India time. (`twiggy/seed.py`, `db.py`, `service.py`)
- Spice scale is 0-5.
- New `check_data.py` and `data/twiggy/` folder.

## App features
- Menu tab and city picker; nearest restaurants first, each with a recommended dish.
- Add to cart from the menu, quantity buttons, "recommended with it", order review and confirm.
- Delivery map with a road route and simulated rider; "deliver to my current location".
- Profile editing, emergency contact and Emergency button.
- New names for the stand-in restaurants (not used with your dataset).

## Fix
- A cart built in one city can no longer be ordered after switching city.
