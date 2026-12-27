"""A reader's corrections to an extracted design. Each gives a corrected copy and leaves
the design as it was, for undo; a ValueError says why one cannot be made. It imports no Qt."""

from schem2net.ir import Design, unnumbered

CORRECTED = "corrected"  # what a corrected pin records of how its number was found
IN_DOUBT = ("pin_number_guessed", "unnumbered_pin")  # settled once the number is corrected


def part(
    design: Design, index: int, ref: str, value: str, numbers: list[str]
) -> tuple[Design, dict, dict]:
    """A component's designator, value and pin numbers, in the order of its pins; with what
    became of each pin whose key changed, old to new, and of the names issues give the part
    and its pins, for `renamed`. Numbers may be swapped."""
    ref, numbers = ref.strip(), [n.strip() for n in numbers]
    new = design.model_copy(deep=True)
    component = new.components[index]
    if not ref:
        raise ValueError("The reference is empty.")
    if any(c.ref == ref for c in new.components if c is not component):
        raise ValueError(f"There is another component called {ref}.")
    if not all(numbers):
        raise ValueError("A pin has no number.")
    # A pin drawn on two units has one number twice, and nets tell pins apart by number
    pairs = set(zip((p.num for p in component.pins), numbers, strict=True))
    for side, why in (
        (1, "Two pins are numbered {}."),
        (0, "Pin {} is drawn more than once: give it the same number each time."),
    ):
        seen = [pair[side] for pair in pairs]
        twice = sorted({n for n in seen if seen.count(n) > 1})
        if twice:
            raise ValueError(why.format(twice[0]))
    old = component.ref
    moved = {}
    renumbered = set()
    for pin, number in zip(component.pins, numbers, strict=True):
        if number != pin.num:
            renumbered.add((ref, number))
            pin.how = None if unnumbered(number) else CORRECTED
        if (old, pin.num) != (ref, number):
            moved[old, pin.num] = (ref, number)
        pin.num = number
    component.ref, component.value = ref, value.strip() or None
    names = {old: ref} | {f"{old}{unit}": f"{ref}{unit}" for unit in component.units}
    names |= {".".join(pin): ".".join(to) for pin, to in moved.items()}
    for item in [*new.nets, *new.issues]:
        item.pins = [moved.get(tuple(p), tuple(p)) for p in item.pins]
    for issue in new.issues:
        if issue.kind in IN_DOUBT and renumbered & set(issue.pins):
            issue.pins = [p for p in issue.pins if p not in renumbered]
            issue.kind = issue.kind if issue.pins else ""
        issue.detail = renamed(issue.detail, names)
    new.issues = [issue for issue in new.issues if issue.kind]
    return new, moved, names


def renamed(text: str | None, names: dict[str, str]) -> str | None:
    """What an issue says it is about, such as R3, R3.2 or "R3, R5", by the new names."""
    return text and ", ".join(names.get(word, word) for word in text.split(", "))


def net_name(design: Design, key: str, name: str) -> Design:
    """The name of the net with this id; none if it is empty."""
    name = name.strip()
    new = design.model_copy(deep=True)
    if name and any(n.name == name for n in new.nets if n.id != key):
        raise ValueError(f"There is another net called {name}.")
    next(n for n in new.nets if n.id == key).name = name or None
    return new
