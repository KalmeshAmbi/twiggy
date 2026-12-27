import re

from app.policies import ALLERGEN_ALIASES, Constraints, paise

CONFIRM = re.compile(
    r"(?:yes(?:[, ]+please)?|confirm(?: order)?|i confirm|place (?:the )?order|"
    r"yes[, ]+place (?:the )?order|go ahead|haan|haan[, ]+order karo|order karo)[.!]?",
    re.I,
)
HIGH_CONFIRM = re.compile(
    r"(?:confirm high[ -]value order|yes[, ]+confirm high[ -]value order)[.!]?", re.I
)
CANCEL = re.compile(r"\b(?:cancel|radd)\b", re.I)
NEGATION = re.compile(r"\b(?:not|never|don't|dont|don’t|no longer)\b", re.I)
KNOWN_ALLERGEN = "|".join(
    re.escape(word) for word in sorted(ALLERGEN_ALIASES, key=len, reverse=True)
)
ALLERGY_CUE = re.compile(r"\b(?:allergic to|allergy to|without|no|avoid|exclude)\s+([^.!?;]+)")
AMOUNT = r"(?:₹\s*|rs\.?\s*|inr\s*)?([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
BUDGET = re.compile(
    r"\b(under|below|less than|within|up to|at most|max(?:imum)?(?: budget)?|budget(?: of| is)?)\s+"
    + AMOUNT
)
ETA = re.compile(
    r"\b(?:in|under|within|at most|max(?:imum)?|arrives in)\s+(\d+)\s*(?:min(?:utes?)?|mins)\b"
)


def read_constraints(message: str) -> tuple[Constraints, str | None]:
    text = message.casefold().replace("non-vegetarian", "nonvegetarian")
    text = re.sub(r"(₹?\d+)\s*(?:rupaye|rupees|rs)?\s*(?:ke andar|se kam)", r"under \1", text)
    text = re.sub(r"(\d+)\s*(?:minute|min)\s*(?:mein|me)\b", r"in \1 minutes", text)
    text = re.sub(r"\b(?:peanuts?|moongfali|mungfali)\s+(?:mat|nahi|nahin)\b", "no peanuts", text)
    text = re.sub(r"\b(?:bina|binā)\s+(?:peanuts?|moongfali|mungfali)\b", "no peanuts", text)
    result = Constraints()
    if re.search(r"\bjain\b", text):
        result.diet = "jain"
    elif re.search(r"\b(?:eggetarian|ovo vegetarian)\b", text):
        result.diet = "eggetarian"
    elif re.search(r"\b(?:veg|vegetarian|vegeterian)\b", text):
        result.diet = "veg"

    for cue in ALLERGY_CUE.finditer(text):
        phrase = re.split(r"\b(?:i am|i'm|please|under|within|with|that|in|at|for)\b", cue[1])[0]
        pieces = re.split(r"\s+and\s+|,\s*", phrase)
        for piece in pieces:
            match = re.match(r"\s*(" + KNOWN_ALLERGEN + r")\b", piece)
            if match:
                result.allergens.append(ALLERGEN_ALIASES[match[1]])
            elif piece.strip() and piece.strip() not in {"thanks", "thank you", "problem"}:
                if re.match(r"\s*(?:meat|nonveg|chicken|mutton)\b", piece):
                    if result.diet != "jain":
                        result.diet = "veg"
                else:
                    return (
                        result,
                        "Which specific dietary ingredient should I exclude? I can only order when the catalogue can verify it.",
                    )
    for match in re.finditer(r"\b(" + KNOWN_ALLERGEN + r")[ -]free\b", text):
        result.allergens.append(ALLERGEN_ALIASES[match[1]])
    if re.search(r"\b(?:vegan|celiac|coeliac|anaphylaxis|food allergy)\b", text):
        return (
            result,
            "The catalogue cannot verify that requirement. I can keep your cart unchanged. Is there a catalogue diet or allergen you want to browse by?",
        )
    for match in BUDGET.finditer(text):
        if re.match(r"\s*(?:minutes?|mins?|hours?)\b", text[match.end() :]):
            continue
        amount = paise(match[2].replace(",", "")) - int(match[1] in {"under", "below", "less than"})
        result.budget_paise = (
            min(result.budget_paise, amount) if result.budget_paise is not None else amount
        )
    result.max_eta = min((int(match[1]) for match in ETA.finditer(text)), default=None)
    result.allergens = sorted(set(result.allergens))
    return result, None
