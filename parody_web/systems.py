"""What a systems page (/systems/<version>/) shows, from the parts data parody
writes on the artifact (``parts``: one system per active ts/ds version).

parody lists, for each component, its device choices. A choice is
``specific`` (a part the book specifies) or ``unspecific`` (an example; an
equivalent part works). Newer artifacts also carry the specific systems built
on the general one (T1a on T1, D1a on D1) and, on each choice, which of them
use it. ``present_system`` turns that into what a reader needs: for each
component, the part(s) to get, the alternatives, and whether it has anything
beyond its row in the parts list.
"""


def _cap(s):
    s = str(s or "")
    return s[:1].upper() + s[1:]


def _suppliers(node):
    return [s for s in (node.get("suppliers") or [])
            if isinstance(s, dict) and s.get("url")]


def _is_setup(label):
    return str(label).strip().lower() == "setup"


def _part(name, description, fields, suppliers, used_by=(), example=False):
    fields = [list(f) for f in fields or []]
    return {
        "name": name,
        "description": description or "",
        "setup": [value for label, value in fields if _is_setup(label)],
        "fields": [[label, value] for label, value in fields
                   if not _is_setup(label)],
        "suppliers": suppliers,
        "used_by": list(used_by),
        "example": example,
    }


def _choice_part(choice, specific_systems):
    used_by = [v for v in (choice.get("configurations") or [])
               if v in specific_systems]
    return _part(choice.get("name", ""), choice.get("description", ""),
                 choice.get("fields"), _suppliers(choice), used_by,
                 example=choice.get("kind") == "unspecific")


def _item(component, specific_systems):
    choices = [c for c in (component.get("choices") or []) if isinstance(c, dict)]
    name = component.get("name") or ""
    title = component.get("subsystem_title") or ""
    description = component.get("description") or ""
    specs = [list(s) for s in component.get("specs") or []]
    suppliers = _suppliers(component)

    parts, alternatives, requirements, mode = [], [], [], "none"
    own_suppliers = []
    if choices:
        role = name or title
        requirements = specs
        own_suppliers = suppliers
        used = [c for c in choices
                if set(c.get("configurations") or []) & set(specific_systems)]
        if used:
            mode = "selected"
            parts = [_choice_part(c, specific_systems) for c in used]
            alternatives = [_choice_part(c, specific_systems)
                            for c in choices if c not in used]
        else:
            mode = "options" if len(choices) > 1 else "single"
            parts = [_choice_part(c, specific_systems) for c in choices]
    elif name and (suppliers or specs):
        # the component is itself a part (the target computer, the IDE): its
        # subsystem names its job, its name the part
        role = title or name
        mode = "single"
        parts = [_part(name, description, specs, suppliers,
                       used_by=[v for v in (component.get("configurations") or [])
                                if v in specific_systems])]
        description = ""
    else:
        role = name or title

    # a description and nothing else is said in the parts list, under the
    # component's name, rather than in a details section of its own
    note = ""
    rich = bool(requirements or alternatives or own_suppliers
                or any(p["fields"] or p["setup"] for p in parts))
    if not rich:
        if mode == "single" and not choices and parts:
            note, parts[0]["description"] = parts[0]["description"], ""
        elif not any(p["description"] for p in parts):
            note, description = description, ""
    has_detail = bool(
        description or rich or any(p["description"] for p in parts))
    # Rows in the parts list: the name's cell spans the item's rows. When a
    # note sits under a name beside several parts, the name's cell covers only
    # the first row and the note takes the cell under it, across the rest, so
    # the extra height falls below the parts instead of between them.
    n = max(len(parts), 1)
    split = bool(note) and n > 1
    role_span, note_span = (1, n - 1) if split else (n, 0)
    return {
        "id": component.get("subsystem") or component.get("hash") or "",
        "group": _cap(title),
        "role": _cap(role),
        "description": description,
        "note": note,
        "role_span": role_span,
        "note_span": note_span,
        "quantity": str(component.get("quantity") or ""),
        "requirements": requirements,
        # a component's own suppliers, when it also has device choices
        "suppliers": own_suppliers,
        "parts": parts,
        "alternatives": alternatives,
        "mode": mode,
        "has_detail": has_detail,
    }


def present_system(system):
    """The view of one system for its page: its specific systems, and its
    components grouped by subsystem, each with the part(s) to get."""
    configurations = [c for c in (system.get("configurations") or [])
                      if isinstance(c, dict) and c.get("version")]
    specific_systems = [c["version"] for c in configurations]
    items = [_item(c, specific_systems)
             for c in system.get("components") or [] if isinstance(c, dict)]

    groups = []
    for item in items:
        if groups and groups[-1]["title"] == item["group"]:
            groups[-1]["items"].append(item)
        else:
            groups.append({"title": item["group"], "items": [item]})
    for g in groups:
        only = g["items"][0] if len(g["items"]) == 1 else None
        g["show_title"] = not (only and only["role"].lower() == g["title"].lower())
        g["has_detail"] = any(i["has_detail"] for i in g["items"])
    grouped = any(g["show_title"] for g in groups)

    return {
        "version": system.get("version", ""),
        "track": system.get("track", ""),
        "title": system.get("title") or system.get("version", ""),
        "description": system.get("description", ""),
        "configurations": configurations,
        "column": specific_systems[0] if len(specific_systems) == 1 else "Model",
        "groups": groups,
        "grouped": grouped,
        "has_quantity": any(i["quantity"] for i in items),
        "has_details": any(i["has_detail"] for i in items),
    }
