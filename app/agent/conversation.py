import re

# Explicit requests for explanation, writing, or instructions can never edit a cart.
INFORMATION = re.compile(
    r"^(?:(?:which|what|in what) order\b|explain\b|what (?:is|are|does|do|causes)\b|why\b|teach me\b|"
    r"(?:can you |please )?(?:write|draft|translate|summari[zs]e|help me write)\b|"
    r"how (?:do|can|should|would) (?:i|you|we|one)\b|"
    r"(?:give me |share |show me )?(?:a |an |the )?recipe\b)",
    re.I,
)
APP_LOOKUP = re.compile(
    r"\b(?:what(?: is|'s) (?:in|on) my (?:cart|bag)|"
    r"what(?: is|'s) (?:my |the )?(?:order status|delivery status|delivery eta)|"
    r"what(?: is|'s) (?:available|on the menu)|where(?: is|'s) my (?:food|order))\b",
    re.I,
)
MEAL = re.compile(
    r"\b(?:preview|moongfali|mungfali|khaana|khana|chahiye|mangao|mangwana|batao|order|checkout|cart|bag|menu|restaurant|delivery|dish(?:es)?|meal|food|"
    r"breakfast|lunch|dinner|dessert|snacks?|spicy|cuisine|veg(?:etarian)?|jain|"
    r"eggetarian|nonveg|allerg(?:y|ic|ens?)|usual|craving|hungry|"
    r"paneer|biryani|dosa|idli|sambar|rice|noodles?|chicken|prawn|pizza|"
    r"peanuts?|gluten|dairy|shellfish|soy|eggs?)\b",
    re.I,
)
EDIT = re.compile(
    r"\b(?:review my (?:cart|bag)|mangao|mangwana|order(?: me)?|add|remove|decrement|swap|replace|clear|empty|"
    r"change|switch|preview|checkout|cancel|get me|bring me|i(?:'d| would) like|"
    r"i want|make it|one more|for (?:two|three|four|\d+))\b",
    re.I,
)
FOLLOW_UP = re.compile(
    r"^(?:make it\b|add\b|remove\b|swap\b|replace\b|(?:one|two) more\b|"
    r"(?:the )?(?:first|second|third|last) one\b|"
    r"(?:something|anything) (?:less|more|cheaper|faster)\b|"
    r"(?:without|no|avoid|exclude|under|at most)\b|(?:yes[, ]+)?switch restaurants\b)",
    re.I,
)
PREFERENCE = re.compile(r"^(?:no|without|avoid|exclude)\s+\w+", re.I)
GREETING = re.compile(r"(?:hi|hello|hey|namaste|good (?:morning|afternoon|evening))[!. ]*", re.I)


def commerce_turn(message: str, has_meal_context: bool) -> bool:
    text = message.strip()
    if APP_LOOKUP.search(text):
        return True
    if INFORMATION.match(text):
        return False
    return bool(
        MEAL.search(text)
        or FOLLOW_UP.match(text)
        and has_meal_context
        or re.match(
            r"^(?:make it two|add one more|something nice|track my order|what.s my usual)\b",
            text,
            re.I,
        )
    )


def permits_cart_tools(message: str) -> bool:
    text = message.strip()
    return (
        not APP_LOOKUP.search(text)
        and not PREFERENCE.match(text)
        and not re.search(r"\b(?:don.t|do not|never|not yet|no need to)\b", text, re.I)
        and bool(
            EDIT.search(text) or FOLLOW_UP.match(text) or re.search(r"\bplease[.!]?$", text, re.I)
        )
    )


def offline_answer(message: str) -> str:
    text = message.casefold().strip()
    if GREETING.fullmatch(text):
        return "Hi, I’m Genie. I can help with meals, recipes, and everyday questions once AI chat is connected. For now, use Browse food to explore the menu."
    if re.search(r"\b(?:how|help)\b.*\b(?:order|checkout|bag|cart)\b", text):
        return "Open Browse food and add a dish. Open your bag, select Review order, then confirm after checking the total and delivery address. Orders are simulated."
    if re.search(r"\b(?:how|help)\b.*\b(?:track|delivery)\b", text):
        return "Open Orders and select Track order to see the simulated delivery timeline."
    if re.search(r"\b(?:how|where)\b.*\b(?:allerg\w*|diet|address)\b", text):
        return "Open Profile to update your diet, allergens, or delivery address. Save your changes before reviewing your bag."
    return "AI chat is offline until the app’s Gemini key is configured. You can still browse the menu, update your profile, and track simulated orders."
