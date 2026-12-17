"""One source class and one replacement per element variant, regardless of visibility intervals."""
import re
import unicodedata


# Match the actor, allowing descriptions of a different object such as
# "主角背上的货物" or "the player's catch". Stills and retries use the same rule.
_ACTOR = re.compile(r"(?:主角|主人公|玩家角色|玩家)(?:本人)?|(?:所有|全部|全体|每个)的?(?:人物|角色|人(?!群))|"
                    r"\b(?:player(?: character)?|protagonist|main character|hero|all characters|everyone)\b")
_DIRECT = re.compile(r"(?:替换|更换|改变|改造|换掉|重绘|重做|换|"
                     r"\b(?:replace|change|redesign|convert|transform|turn|swap|reskin|make)\b)"
                     r"(?:\s|the\b|original\b|蓝衣|原版|原片的|画面中的)*$")
_PASSIVE = re.compile(r"(?:也|都|统一|全部|必须|直接|一起|一并|始终|要|被|全程|和帮工|和工人|\s)*"
                      r"(?:替换|更换|换掉|换成|换为|变成|改成|改为|改造为|变为|化身|从第?\d+帧开始就是|"
                      r"(?:is |must be )?(?:replaced|transformed|changed)\b)")
_NEGATIVE = re.compile(r"(?:严禁|禁止|不要|不得|不能|不可|不许|不|\bnever|\bnot|don't)(?:把|将)?\s*$")


def protect_player(text, *, element=False):
    """Catch explicit scope conflicts. Actual identity still needs a source comparison."""
    text = unicodedata.normalize("NFKC", text).casefold()
    for clause in re.split(r"[,。.!?;:\n]", text):
        for match in _ACTOR.finditer(clause):
            before, after = clause[:match.start()].strip(), clause[match.end():].strip()
            if re.match(r"(?:的)?(?:手中|背上|身旁|旁边|携带|搬运|拿着|手里|捞起|捕获)|['’]s\b", after):
                continue
            verb = _DIRECT.search(before)
            prefix = before[:verb.start()] if verb else before
            changes_actor = (verb or _PASSIVE.match(after)) and not _NEGATIVE.search(prefix)
            if (element and not after) or changes_actor:
                raise ValueError("禁止更换主角 / preserve the original player: " + clause.strip())


def single(element, replacement, label="variant", *, product=None):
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
    protect_player(pair["element"], element=True)
    protect_player(pair["replacement"])
    if product is not None:
        if not isinstance(product, str) or not product.strip():
            raise ValueError(f"{label}: describe the processed product of the replacement")
        protect_player(product)
        pair["product"] = product.strip()
    return pair


def only(entries, label):
    if (not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict)
            or "targets" in entries[0] or "target" in entries[0]):
        raise ValueError(f"{label}: exactly one element per video; split the variants")
    return entries[0]


def instruction(pair):
    if pair.get("product"):
        return (f"Replace {pair['element']} throughout its production cycle. "
                f"Use {pair['replacement']} as input and {pair['product']} as the processed output. "
                "Match the visible stage, including any orders for this product.")
    return (f"Only replace {pair['element']} with {pair['replacement']}. "
            "Apply this same design to every appearance.")


def product_actions(target):
    if not target or not target.get("product"):
        return []
    return [f"每轮加工均由{target['replacement']}制成{target['product']}",
            f"核对库存、搬运、交付和对应订单图案中的{target['product']}",
            "对照原片检查首次出料前的空台、每次取走和售出后的余量。订单图案出现时，台面不能提前上货。"]


def consistent(rows):
    """Prevent hand-assembled segments from introducing a second declared target."""
    expected = product = None
    for row in rows:
        for key in ("prompt", "reference_prompt"):
            if isinstance(row.get(key), str):
                protect_player(row[key])
        entries = [row]
        if "targets" in row:
            entries.append(only(row["targets"], "assembly"))
        if "target" in row:
            entries.append(only([row["target"]], "assembly"))
        for item in entries:
            if item.get("product") is not None:
                if product is not None and product != item["product"]:
                    raise ValueError("conflicting processed product for the same replacement")
                product = item["product"]
            if item is row and "element" not in item and "replacement" not in item:
                continue
            pair = single(item.get("element"), item.get("replacement"), "assembly")
            if expected is not None and expected != pair:
                raise ValueError("exactly one element and replacement per video, including all assembled parts")
            expected = pair
    if product is not None:
        if not expected:
            raise ValueError("a processed product needs an element and replacement")
        return single(**expected, product=product)
    return expected
