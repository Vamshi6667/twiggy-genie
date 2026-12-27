"""Replies to common messages, handled by code so they work without a model key."""
import re

HELP = ("You can type things like:\n"
        "• show my cart / clear my cart\n• where is my order / cancel my order\n"
        "• recommend something / show restaurants\n• my profile")

_FULL = {
    "greet": r"(hi+|hello|hey|namaste|good (morning|afternoon|evening))( genie| there)?",
    "thanks": r"(thanks|thank you|thankyou|shukriya|dhanyavaad?)( so much| genie)?",
    "bye": r"(bye|goodbye|see you|good night)",
    "help": r"help|what can (you|i) (do|ask|order|say)( here)?|what chat can i do|options",
    "cart": r"(show|view|open)( me)?( my)? cart|what'?s in my cart|my cart|cart",
    "clear": r"(clear|empty)( my| the)? cart",
    "track": r"where('?s| is) my (order|food)|track( my)? order|(my )?order status|mera (order|khana) kaha+n hai",
    "cancel": r"cancel( my| the)? order",
    "recommend": r"(recommend|suggest)( me)?( something| a dish| food)?|what'?s good( here| today)?|kuch suggest karo",
    "restaurants": r"(show|list)( me)?( the)?( nearby)? restaurants( near me)?|restaurants near me|nearby restaurants",
    "profile": r"(show )?my (profile|address)|where (will you|do you) deliver",
}
_URGENT = re.compile(r"\b(allergic reaction|can'?t breathe|cannot breathe|emergency)\b", re.I)
_ORDER = re.compile(r"(?:please )?(?:order|add|get me)(?: (\d{1,2}))?(?: an?| one)? ([a-z0-9 ]+?)(?: please)?", re.I)


def intent(text: str) -> str | None:
    if _URGENT.search(text):
        return "urgent"
    t = re.sub(r"[\s.!?]+$", "", text.strip().lower())
    return next((name for name, p in _FULL.items() if re.fullmatch(p, t)), None)


def simple_order(text: str):
    """'order 2 masala dosa' -> (2, 'masala dosa'). Used only when no model is configured."""
    m = _ORDER.fullmatch(text.strip().rstrip(".!"))
    return (int(m[1] or 1), m[2].lower()) if m else None
