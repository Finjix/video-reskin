"""One source class and one replacement per element variant, regardless of visibility intervals."""
import re
import unicodedata


def single(element, replacement, label="variant"):
    """Keep object names separate from free-form descriptions of motion and appearance."""
    pair = {}
    for field, value in (("element", element), ("replacement", replacement)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{label}: describe the {field}")
        name = unicodedata.normalize("NFKC", value.strip()).casefold()
        # Reject explicit lists and common two-subject shortcuts. A single subject can still
        # have several colors, states, or locations ("fish in the river and in the net").
        noun = r"(?:鱼|虾|鸭|企鹅|熊|兔|顾客|客人|人群|人类|主角|帮手|货物|箱子|钞票)"
        subject = r"\b(?:fish|clownfish|lobsters?|ducks?|penguins?|bears?|rabbits?|humans?|customers?|guests?|players?|crates?)\b"
        if (re.search(r"[+;\n|&]", name)
                or re.search(noun + r"\s*(?:和|以及|与|及|、|,|/)\s*[一-鿿]{0,6}?" + noun + r"(?!色)", name)
                or re.search(subject + r"\s*(?:,|/|\band\b)\s*" + subject, name)):
            raise ValueError(f"{label}: exactly one element and one replacement per video; split the variants")
        pair[field] = value.strip()
    return pair


def only(entries, label):
    if (not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict)
            or "targets" in entries[0] or "target" in entries[0]):
        raise ValueError(f"{label}: exactly one element per video; split the variants")
    return entries[0]


def instruction(pair):
    return (f"Only replace {pair['element']} with {pair['replacement']}. "
            "Apply this same design to every appearance.")


def consistent(rows):
    """Prevent hand-assembled segments from introducing a second declared target."""
    expected = None
    for row in rows:
        entries = [row]
        if "targets" in row:
            entries.append(only(row["targets"], "assembly"))
        if "target" in row:
            entries.append(only([row["target"]], "assembly"))
        for item in entries:
            if item is row and "element" not in item and "replacement" not in item:
                continue
            pair = single(item.get("element"), item.get("replacement"), "assembly")
            if expected is not None and expected != pair:
                raise ValueError("exactly one element and replacement per video, including all assembled parts")
            expected = pair
    return expected
