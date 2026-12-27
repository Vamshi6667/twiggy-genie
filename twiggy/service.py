"""Commerce API logic. The single place where orders can be created."""
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

from . import guardrails as g
from .db import DB

CONFIRM_TTL = 300
TOKEN_TTL = 30 * 86400
STEP_SECONDS = float(os.getenv("STEP_SECONDS", "20"))
FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
MINS_PER_KM = 4
MAX_QTY = 50
IST = timezone(timedelta(hours=5, minutes=30))


_COURSES = (("dessert", r"jamun|halwa|kheer|ice cream|sweet|cake|rasgulla|kulfi"),
            ("drink", r"lassi|juice|coffee|chai|tea|shake|soda|buttermilk"),
            ("starter", r"tikka|chaat|65|kebab|pakora|samosa|roll|soup|salad"))


def _course(name: str) -> str:
    return next((c for c, words in _COURSES if re.search(rf"\b(?:{words})\b", name.lower())), "main")


class CommerceError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _hash_pw(pw: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1).hex()


class Commerce:
    def __init__(self, db: DB):
        self.db = db
        self.clock = lambda: datetime.now(IST)

    def _open(self, r: dict) -> bool:
        """Open flag from the data AND inside opening hours (India time)."""
        if not r["is_open"]:
            return False
        h = self.db.one("SELECT opens, closes FROM opening_hours WHERE restaurant_id=?", r["id"])
        if not h or h["opens"] == h["closes"]:
            return True
        now = self.clock()
        minute = now.hour * 60 + now.minute
        if h["opens"] < h["closes"]:
            return h["opens"] <= minute < h["closes"]
        return minute >= h["opens"] or minute < h["closes"]  # runs past midnight

    # ---------- users ----------
    def city_center(self, city: str):
        row = self.db.one("SELECT city, AVG(lat) lat, AVG(lng) lng FROM restaurants WHERE lower(city)=lower(?) "
                          "GROUP BY city", city)
        if not row:
            names = [r["city"] for r in self.db.all("SELECT DISTINCT city FROM restaurants")]
            raise CommerceError("UNKNOWN_CITY", f"we deliver in: {', '.join(names)}")
        return row

    def _profile_values(self, p: dict):
        c = self.city_center(p.get("city", ""))
        try:
            diet = g.canon_diet(p.get("diet"))
        except ValueError as e:
            raise CommerceError("BAD_PROFILE", str(e))
        lat, lng = p.get("lat"), p.get("lng")
        return (str(p.get("name") or ""), str(p.get("address") or ""), c["city"],
                float(c["lat"] if lat is None else lat), float(c["lng"] if lng is None else lng), diet,
                json.dumps(sorted(g.canon_allergens(p.get("allergens")))), int(p.get("budget") or 500))

    def create_user(self, email: str, password: str, profile: dict) -> int:
        if "@" not in email or len(password) < 8:
            raise CommerceError("BAD_SIGNUP", "need an email and a password of 8+ characters")
        values = self._profile_values(profile)
        with self.db.tx():
            if self.db.one("SELECT 1 FROM users WHERE email=?", email.lower()):
                raise CommerceError("EMAIL_TAKEN", "that email is already registered")
            return self.db.run("INSERT INTO users(email,pw,name,address,city,lat,lng,diet,allergens,budget) "
                               "VALUES(?,?,?,?,?,?,?,?,?,?)", email.lower(), _hash_pw(password), *values).lastrowid

    def update_profile(self, uid: int, patch: dict):
        current = self.profile(uid)
        if patch.get("city") and patch["city"] != current["city"]:
            current.update(lat=None, lng=None)
        values = self._profile_values({**current, **patch})
        self.db.run("UPDATE users SET name=?,address=?,city=?,lat=?,lng=?,diet=?,allergens=?,budget=? WHERE id=?",
                    *values, uid)

    def profile(self, uid: int) -> dict:
        u = self.db.one("SELECT * FROM users WHERE id=?", uid)
        u.pop("pw")
        u["allergens"] = json.loads(u["allergens"])
        return u

    # Kept apart from profile() so it is never sent to the model or through MCP.
    def emergency_contact(self, uid: int) -> dict:
        row = self.db.one("SELECT name, phone FROM emergency_contacts WHERE user_id=?", uid) or {}
        return {"emergency_name": row.get("name", ""), "emergency_phone": row.get("phone", "")}

    def set_emergency_contact(self, uid: int, name: str, phone: str):
        name, phone = str(name).strip()[:60], re.sub(r"[\s()-]", "", str(phone))
        if phone and not re.fullmatch(r"\+?[0-9]{7,15}", phone):
            raise CommerceError("BAD_PHONE", "enter a phone number with 7 to 15 digits")
        self.db.run("INSERT OR REPLACE INTO emergency_contacts VALUES(?,?,?)", uid, name, phone)

    def login(self, email: str, password: str) -> str:
        u = self.db.one("SELECT id,pw FROM users WHERE email=?", email.lower())
        if not u or not hmac.compare_digest(_hash_pw(password, bytes.fromhex(u["pw"].split(":")[0])), u["pw"]):
            raise CommerceError("BAD_LOGIN", "wrong email or password")
        return self.issue_token(u["id"])

    def issue_token(self, uid: int) -> str:
        token = secrets.token_urlsafe(32)
        self.db.run("INSERT INTO tokens VALUES(?,?,?)", _sha(token), uid, time.time() + TOKEN_TTL)
        return token

    def user_for_token(self, token: str) -> int | None:
        row = self.db.one("SELECT user_id FROM tokens WHERE hash=? AND expires>?", _sha(token), time.time())
        return row["user_id"] if row else None

    # ---------- catalogue ----------
    @staticmethod
    def _travel_mins(user: dict, r: dict) -> int:
        dx = (r["lng"] - user["lng"]) * 111 * math.cos(math.radians(user["lat"]))
        dy = (r["lat"] - user["lat"]) * 111
        return math.ceil(math.hypot(dx, dy) * MINS_PER_KM)

    @staticmethod
    def _dish(row: dict) -> dict:
        row["allergens"] = None if row["allergens"] is None else json.loads(row["allergens"])
        row["is_veg"], row["jain_friendly"] = bool(row["is_veg"]), bool(row["jain_friendly"])
        return row

    def _limits(self, uid: int, diet=None, exclude_allergens=None):
        u = self.profile(uid)
        return u, g.stricter_diet(u["diet"], diet), set(u["allergens"]) | g.canon_allergens(exclude_allergens)

    def _dish_view(self, d: dict, travel: int, usual: set) -> dict:
        return {"dish_id": d["id"], "name": g.clean_text(d["name"]), "price": d["price"], "veg": d["is_veg"],
                "jain_friendly": d["jain_friendly"], "spice": d["spice"], "allergens": d["allergens"] or [],
                "rating": d["rating"], "eta_mins": d["prep_mins"] + travel, "ordered_before": d["id"] in usual}

    def _restaurant_view(self, r: dict, travel: int) -> dict:
        return {"restaurant_id": r["id"], "name": g.clean_text(r["name"]), "area": g.clean_text(r["area"]),
                "cuisines": [g.clean_text(c, 30) for c in json.loads(r["cuisines"])], "rating": r["rating"],
                "open": self._open(r), "travel_mins": travel}

    def _ordered_dishes(self, uid: int) -> set:
        return {i["dish_id"] for o in self.db.all("SELECT items FROM orders WHERE user_id=? AND status!='CANCELLED'", uid)
                for i in json.loads(o["items"])}

    def search(self, uid: int, query=None, cuisine=None, veg_only=False, max_price=None, min_rating=None,
               max_eta_mins=None, min_spice=None, max_spice=None, diet=None, exclude_allergens=None, limit=8):
        user, diet, blocked = self._limits(uid, diet, exclude_allergens)
        if veg_only:
            diet = g.stricter_diet(diet, "veg")
        usual = self._ordered_dishes(uid)
        rows = self.db.all("SELECT * FROM restaurants WHERE city=? AND is_open=1 AND rating>=?",
                           user["city"], min_rating or 0)
        by_r: dict[str, list] = {}
        for d in self.db.all("SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
                             "WHERE r.city=? AND r.is_open=1", user["city"]):
            by_r.setdefault(d["restaurant_id"], []).append(self._dish(d))
        words = (query or "").lower().split()
        out = []
        for r in filter(self._open, rows):
            travel = self._travel_mins(user, r)
            cuisines = " ".join(json.loads(r["cuisines"])).lower()
            matches = []
            for d in by_r.get(r["id"], []):
                text = f"{d['name']} {d['cuisine']}".lower()
                if cuisine and cuisine.lower() not in f"{cuisines} {d['cuisine'].lower()}":
                    continue
                if words and not all(w in text or w in r["name"].lower() for w in words):
                    continue
                if (max_price is not None and d["price"] > max_price) or \
                   (max_eta_mins is not None and d["prep_mins"] + travel > max_eta_mins) or \
                   (min_spice is not None and d["spice"] < min_spice) or \
                   (max_spice is not None and d["spice"] > max_spice) or g.violations(d, diet, blocked):
                    continue
                matches.append(d)
            if matches:
                matches.sort(key=lambda d: (d["id"] not in usual, -d["rating"], d["price"]))
                out.append({**self._restaurant_view(r, travel),
                            "dishes": [self._dish_view(d, travel, usual) for d in matches[:4]]})
        out.sort(key=lambda r: (not any(d["ordered_before"] for d in r["dishes"]), -r["rating"], r["travel_mins"]))
        return {"city": user["city"], "applied_diet": diet, "excluded_allergens": sorted(blocked),
                "total_matches": len(out), "restaurants": out[:max(1, min(limit, 20))]}

    def cities(self) -> list:
        return [r["city"] for r in self.db.all("SELECT DISTINCT city FROM restaurants ORDER BY city")]

    def city_restaurants(self, uid: int) -> list:
        user = self.profile(uid)
        rows = self.db.all("SELECT * FROM restaurants WHERE city=?", user["city"])
        out = []
        for r in rows:
            km = math.hypot((r["lng"] - user["lng"]) * 111 * math.cos(math.radians(user["lat"])),
                            (r["lat"] - user["lat"]) * 111)
            # "Special" = this kitchen's best rated dish that is safe for this user
            dishes = self.menu(uid, r["id"])["dishes"]
            special = max(dishes, key=lambda d: (d["rating"], -d["price"]), default=None)
            out.append({**self._restaurant_view(r, self._travel_mins(user, r)), "distance_km": round(km, 1),
                        "special": special})
        return sorted(out, key=lambda r: (not r["open"], r["distance_km"]))

    def _restaurant(self, rid: str) -> dict:
        r = self.db.one("SELECT * FROM restaurants WHERE id=?", rid)
        if not r:
            raise CommerceError("NOT_FOUND", "no such restaurant")
        return {**r, "is_open": self._open(r)}

    def menu(self, uid: int, restaurant_id: str, diet=None, exclude_allergens=None, max_spice=None, max_price=None):
        user, diet, blocked = self._limits(uid, diet, exclude_allergens)
        r = self._restaurant(restaurant_id)
        travel = self._travel_mins(user, r)
        dishes = [self._dish(d) for d in self.db.all("SELECT * FROM dishes WHERE restaurant_id=?", restaurant_id)]
        safe = [d for d in dishes if not g.violations(d, diet, blocked)]
        shown = [d for d in safe if (max_spice is None or d["spice"] <= max_spice)
                 and (max_price is None or d["price"] <= max_price)]
        usual = self._ordered_dishes(uid)
        return {"restaurant": self._restaurant_view(r, travel), "hidden_unsafe_count": len(dishes) - len(safe),
                "dishes": [self._dish_view(d, travel, usual) for d in shown]}

    # ---------- cart ----------
    def _cart_row(self, uid):
        row = self.db.one("SELECT * FROM carts WHERE user_id=?", uid)
        return (row["restaurant_id"], json.loads(row["constraints"])) if row else (None, {})

    @staticmethod
    def _merge(old: dict, diet=None, exclude_allergens=None, max_total=None, max_eta_mins=None) -> dict:
        """Diet and allergens only tighten; price and time limits take the latest value."""
        new = dict(old)
        if diet:
            new["diet"] = g.stricter_diet(old.get("diet"), diet)
        if exclude_allergens:
            new["exclude_allergens"] = sorted(set(old.get("exclude_allergens", [])) | g.canon_allergens(exclude_allergens))
        if max_total is not None:
            new["max_total"] = max_total
        if max_eta_mins is not None:
            new["max_eta_mins"] = max_eta_mins
        return new

    def add_to_cart(self, uid: int, dish_id: str, quantity: int = 1, mode: str = "add", replace_cart=False,
                    **constraints):
        if mode not in ("add", "set") or not 0 <= quantity <= MAX_QTY or (mode == "add" and quantity == 0):
            raise CommerceError("BAD_QUANTITY", f"add 1-{MAX_QTY}, or set 0-{MAX_QTY} (0 removes)")
        with self.db.tx():
            d = self.db.one("SELECT * FROM dishes WHERE id=?", dish_id)
            if not d:
                raise CommerceError("NOT_FOUND", "no such dish; use a dish_id from search or menu results")
            d = self._dish(d)
            rid, limits = self._cart_row(uid)
            limits = self._merge(limits, **constraints)
            have = self.db.one("SELECT qty FROM cart_items WHERE user_id=? AND dish_id=?", uid, dish_id)
            qty = quantity if mode == "set" else quantity + (have["qty"] if have else 0)
            if qty > MAX_QTY:
                raise CommerceError("BAD_QUANTITY", f"at most {MAX_QTY} of one dish")
            if qty:
                user, diet, blocked = self._limits(uid, limits.get("diet"), limits.get("exclude_allergens"))
                why = g.violations(d, diet, blocked)
                if why:
                    raise CommerceError("UNSAFE_DISH", f"{g.clean_text(d['name'])}: {'; '.join(why)}")
                r = self._restaurant(d["restaurant_id"])
                if r["city"] != user["city"]:
                    raise CommerceError("OUT_OF_CITY", "that restaurant does not deliver to your city")
                if not r["is_open"]:
                    raise CommerceError("RESTAURANT_CLOSED", "that restaurant is closed")
                if rid and rid != d["restaurant_id"]:
                    others = self.db.one("SELECT 1 FROM cart_items WHERE user_id=? AND dish_id!=?", uid, dish_id)
                    if others and not replace_cart:
                        raise CommerceError("OTHER_RESTAURANT", "cart holds another restaurant; ask the user, "
                                                                "then retry with replace_cart=true")
                    self.db.run("DELETE FROM cart_items WHERE user_id=?", uid)
                rid = d["restaurant_id"]
                self.db.run("INSERT OR REPLACE INTO cart_items VALUES(?,?,?)", uid, dish_id, qty)
            else:
                self.db.run("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", uid, dish_id)
            self.db.run("INSERT OR REPLACE INTO carts VALUES(?,?,?)", uid, rid, json.dumps(limits))
        return self.view_cart(uid)

    def recommend(self, uid: int) -> dict:
        """One dish to go with the cart: same restaurant, safe, a different course, then best rated."""
        cart = self.view_cart(uid)
        if not cart["items"]:
            return {"dish": None}
        limits = cart["limits"]
        have = {i["dish_id"] for i in cart["items"]}
        courses = {_course(i["name"]) for i in cart["items"]}
        dishes = [d for d in self.menu(uid, cart["restaurant_id"], limits.get("diet"),
                                       limits.get("exclude_allergens"))["dishes"] if d["dish_id"] not in have]
        if limits.get("max_total") is not None:
            dishes = [d for d in dishes if cart["total"] + d["price"] <= limits["max_total"]]
        if not dishes:
            return {"dish": None}
        room = cart["budget"] - cart["total"]
        best = max(dishes, key=lambda d: (_course(d["name"]) not in courses, d["price"] <= room, d["rating"], -d["price"]))
        reason = f"Rated {best['rating']} at this restaurant"
        reason += ", and fits your budget" if best["price"] <= room else ", but takes you over budget"
        return {"dish": best, "reason": reason}

    def clear_cart(self, uid: int):
        with self.db.tx():
            self.db.run("DELETE FROM cart_items WHERE user_id=?", uid)
            self.db.run("DELETE FROM carts WHERE user_id=?", uid)

    def view_cart(self, uid: int) -> dict:
        user = self.profile(uid)
        rid, limits = self._cart_row(uid)
        rows = self.db.all("SELECT d.*, c.qty FROM cart_items c JOIN dishes d ON d.id=c.dish_id WHERE c.user_id=? "
                           "ORDER BY d.id", uid)
        items = [{"dish_id": d["id"], "name": g.clean_text(d["name"]), "quantity": d["qty"], "unit_price": d["price"],
                  "line_total": d["price"] * d["qty"]} for d in rows]
        total = sum(i["line_total"] for i in items)
        restaurant = eta = None
        if items:
            r = self._restaurant(rid)
            restaurant = g.clean_text(r["name"])
            eta = max(d["prep_mins"] for d in rows) + self._travel_mins(user, r)
        return {"restaurant_id": rid if items else None, "restaurant": restaurant, "items": items, "total": total,
                "eta_mins": eta, "budget": user["budget"], "over_budget": total > user["budget"],
                "limits": limits}

    def _check_orderable(self, uid: int) -> dict:
        """Every rule, re-evaluated against current data. Used by preview and by place."""
        cart = self.view_cart(uid)
        if not cart["items"]:
            raise CommerceError("EMPTY_CART", "the cart is empty")
        limits = cart["limits"]
        user, diet, blocked = self._limits(uid, limits.get("diet"), limits.get("exclude_allergens"))
        restaurant = self._restaurant(cart["restaurant_id"])
        if restaurant["city"] != user["city"]:
            raise CommerceError("OUT_OF_CITY", "that restaurant does not deliver to your city")
        if not restaurant["is_open"]:
            raise CommerceError("RESTAURANT_CLOSED", "that restaurant is closed")
        for item in cart["items"]:
            why = g.violations(self._dish(self.db.one("SELECT * FROM dishes WHERE id=?", item["dish_id"])), diet, blocked)
            if why:
                raise CommerceError("UNSAFE_DISH", f"{item['name']}: {'; '.join(why)}")
        if limits.get("max_total") is not None and cart["total"] > limits["max_total"]:
            raise CommerceError("OVER_LIMIT", f"total ₹{cart['total']} exceeds the stated limit ₹{limits['max_total']}")
        if limits.get("max_eta_mins") is not None and cart["eta_mins"] > limits["max_eta_mins"]:
            raise CommerceError("TOO_SLOW", f"ETA {cart['eta_mins']} min exceeds the limit of {limits['max_eta_mins']} min")
        return cart

    def _fingerprint(self, uid: int, cart: dict) -> str:
        u = self.profile(uid)
        return _sha(json.dumps([cart["restaurant_id"], cart["items"], cart["total"], u["address"], u["city"],
                                u["lat"], u["lng"]], sort_keys=True))

    def preview_order(self, uid: int, **constraints) -> dict:
        with self.db.tx():
            rid, limits = self._cart_row(uid)
            if rid:
                self.db.run("UPDATE carts SET constraints=? WHERE user_id=?",
                            json.dumps(self._merge(limits, **constraints)), uid)
            cart = self._check_orderable(uid)
            cid = "cnf_" + secrets.token_urlsafe(12)
            self.db.run("DELETE FROM confirmations WHERE user_id=?", uid)  # one live preview per user
            self.db.run("INSERT INTO confirmations(id,user_id,fingerprint,expires) VALUES(?,?,?,?)",
                        cid, uid, self._fingerprint(uid, cart), time.time() + CONFIRM_TTL)
        return {"confirmation_id": cid, "expires_in_seconds": CONFIRM_TTL,
                "delivery_address": self.profile(uid)["address"], "high_value": cart["total"] > g.HIGH_VALUE_LIMIT,
                "cart": cart}

    def place_order(self, uid: int, confirmation_id: str, acknowledge_high_value=False) -> dict:
        with self.db.tx():
            c = self.db.one("SELECT * FROM confirmations WHERE id=? AND user_id=?", confirmation_id, uid)
            if not c or c["used"]:
                raise CommerceError("BAD_CONFIRMATION", "unknown or used confirmation id; call preview_order")
            if c["expires"] < time.time():
                raise CommerceError("CONFIRMATION_EXPIRED", "preview expired; call preview_order again")
            cart = self._check_orderable(uid)
            if self._fingerprint(uid, cart) != c["fingerprint"]:
                raise CommerceError("CART_CHANGED", "cart or address changed since the preview; preview again")
            if cart["total"] > g.HIGH_VALUE_LIMIT and not acknowledge_high_value:
                raise CommerceError("HIGH_VALUE", f"total ₹{cart['total']} is above ₹{g.HIGH_VALUE_LIMIT}. Ask the user "
                                    "again, and only after a second yes set acknowledge_high_value=true")
            oid, now = "ord_" + secrets.token_hex(6), time.time()
            self.db.run("UPDATE confirmations SET used=1 WHERE id=?", confirmation_id)
            self.db.run("INSERT INTO orders VALUES(?,?,?,?,?,?,?,?,?)", oid, uid, cart["restaurant_id"],
                        json.dumps(cart["items"]), cart["total"], "PLACED", now, now, cart["eta_mins"])
            u = self.profile(uid)
            self.db.run("INSERT INTO dropoffs VALUES(?,?,?,?)", oid, u["lat"], u["lng"], u["address"])
            self.clear_cart(uid)
        return self.track_order(uid, oid)

    # ---------- orders ----------
    def track_order(self, uid: int, order_id: str | None = None) -> dict:
        o = self.db.one("SELECT * FROM orders WHERE user_id=? AND (id=? OR ? IS NULL) ORDER BY created DESC LIMIT 1",
                        uid, order_id, order_id)
        if not o:
            raise CommerceError("NOT_FOUND", "no such order")
        return {"order_id": o["id"], "status": o["status"], "total": o["total"], "eta_mins": o["eta_mins"],
                "restaurant": g.clean_text(self._restaurant(o["restaurant_id"])["name"]),
                "items": json.loads(o["items"]), "can_cancel": o["status"] in FLOW[:2]}

    def set_location(self, uid: int, lat: float, lng: float):
        """Move the delivery pin, within the user's city."""
        city = self.city_center(self.profile(uid)["city"])
        if not math.hypot((lat - city["lat"]) * 111, (lng - city["lng"]) * 111) <= 50:
            raise CommerceError("OUTSIDE_CITY", f"that point is not in {city['city']}; change your city first")
        self.db.run("UPDATE users SET lat=?, lng=? WHERE id=?", lat, lng, uid)

    def order_location(self, uid: int, order_id: str, now: float | None = None) -> dict:
        """Where the (simulated) rider is: a straight line from restaurant to delivery point."""
        order = self.track_order(uid, order_id)  # also checks the order belongs to this user
        row = self.db.one("SELECT restaurant_id, updated FROM orders WHERE id=?", order["order_id"])
        r = self._restaurant(row["restaurant_id"])
        to = self.db.one("SELECT lat,lng,address FROM dropoffs WHERE order_id=?", order["order_id"]) or self.profile(uid)
        progress = 0.0
        if order["status"] == "DELIVERED":
            progress = 1.0
        elif order["status"] == "OUT_FOR_DELIVERY":
            progress = max(0.0, min(1.0, ((now or time.time()) - row["updated"]) / STEP_SECONDS))
        return {"order_id": order["order_id"], "status": order["status"], "progress": progress,
                "restaurant": {"name": order["restaurant"], "lat": r["lat"], "lng": r["lng"]},
                "dropoff": {"address": to["address"], "lat": to["lat"], "lng": to["lng"]},
                "rider": {"lat": r["lat"] + (to["lat"] - r["lat"]) * progress,
                          "lng": r["lng"] + (to["lng"] - r["lng"]) * progress}}

    def orders(self, uid: int) -> list:
        return [self.track_order(uid, o["id"]) for o in
                self.db.all("SELECT id FROM orders WHERE user_id=? ORDER BY created DESC LIMIT 20", uid)]

    def cancel_order(self, uid: int, order_id: str) -> dict:
        with self.db.tx():
            o = self.track_order(uid, order_id)
            if not o["can_cancel"]:
                raise CommerceError("CANNOT_CANCEL", f"order is already {o['status']}")
            self.db.run("UPDATE orders SET status='CANCELLED', updated=? WHERE id=?", time.time(), order_id)
        return self.track_order(uid, order_id)

    def usual(self, uid: int) -> str | None:
        rows = self.db.all("SELECT restaurant_id, items, COUNT(*) n FROM orders WHERE user_id=? AND status!='CANCELLED' "
                           "GROUP BY restaurant_id, items ORDER BY n DESC, MAX(created) DESC LIMIT 1", uid)
        if not rows:
            return None
        items = ", ".join(f"{i['quantity']}x {i['name']} (dish_id {i['dish_id']})" for i in json.loads(rows[0]["items"]))
        return f"{items} from {g.clean_text(self._restaurant(rows[0]['restaurant_id'])['name'])}"

    def advance_orders(self, now: float | None = None):
        """Order-status simulator: one step per STEP_SECONDS, catching up after any gap."""
        now = now or time.time()
        with self.db.tx():
            for o in self.db.all("SELECT id,status,updated FROM orders WHERE status IN (?,?,?,?)", *FLOW[:4]):
                at = FLOW.index(o["status"])
                steps = min(int((now - o["updated"]) // STEP_SECONDS), len(FLOW) - 1 - at)
                if steps > 0:
                    self.db.run("UPDATE orders SET status=?, updated=? WHERE id=?",
                                FLOW[at + steps], o["updated"] + steps * STEP_SECONDS, o["id"])
