def _choice(operation: str, target) -> dict:
    return {
        "operation": operation,
        "target": target,
        "confidence": 0.9,
        "latency_ms": 1,
        "usage": {"total_tokens": 1},
    }


def _criteria(questions: dict, name: str) -> dict:
    question = questions.get(name) or {}
    criteria = question.get("criteria") or {}
    if isinstance(criteria, dict):
        return criteria
    return {}


def _label_target(criteria: dict, expected: str):
    for action_id, label in criteria.items():
        if str(action_id) == "none":
            continue
        if str(label).strip().lower() == expected:
            return action_id
    return None


def _memory(payload) -> list:
    recent = payload["state"].get("recent_actions") or []
    if isinstance(recent, list):
        return recent
    return []


def _rejection_index(memory: list):
    found = None
    for index, entry in enumerate(memory):
        if isinstance(entry, dict) and entry.get("effect") == "rejected":
            found = index
    return found


def _typed(memory: list, label: str, start: int = 0) -> bool:
    needle = label.lower()
    for entry in memory[start:]:
        if not isinstance(entry, dict):
            continue
        action = str(entry.get("action") or "").lower()
        if "type_text" in action and needle in action:
            return True
    return False


def _quantity_after_rejection(memory, text: str, rejected_at) -> bool:
    visible = "quantity is required" in text.lower()
    if rejected_at is None and not visible:
        return False
    start = 0 if rejected_at is None else rejected_at + 1
    return not _typed(memory, "quantity", start)


def _save_before_quantity(page, memory, text: str, save, quantity) -> bool:
    # Validation rejects Save until a quantity has been filled.
    if save is None or quantity is None:
        return False
    if _rejection_index(memory) is not None:
        return False
    if "quantity is required" in text.lower():
        return False
    if _typed(memory, "quantity"):
        return False
    url = str(page.get("url") or "")
    return "/validation" in url


class ScriptedDecider:
    def __init__(self) -> None:
        self.calls = 0

    def choose(self, payload):
        self.calls += 1
        page = payload["state"]["page"]
        text = str(page.get("text") or "")
        questions = payload["questions"]
        memory = _memory(payload)
        fills = _criteria(questions, "type_text_target")
        clicks = _criteria(questions, "click_target")
        item = _label_target(fills, "item")
        quantity = _label_target(fills, "quantity")
        save = _label_target(clicks, "save")
        new_order = _label_target(clicks, "new order")
        rejected_at = _rejection_index(memory)
        if item and not _typed(memory, "item"):
            return _choice("TYPE_TEXT", item)
        if quantity and _quantity_after_rejection(memory, text, rejected_at):
            return _choice("TYPE_TEXT", quantity)
        if _save_before_quantity(page, memory, text, save, quantity):
            return _choice("CLICK", save)
        if quantity and not _typed(memory, "quantity"):
            return _choice("TYPE_TEXT", quantity)
        if save:
            return _choice("CLICK", save)
        if new_order:
            return _choice("CLICK", new_order)
        return _choice("BLOCKED", None)
