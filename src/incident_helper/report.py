# Writes an incident up for the on-call engineer.

SHOWN_PATTERNS = 5


def subject_of(incident):
    # SNS subjects must be short, plain ASCII.
    title = incident.causes[0].category.replace("_", " ") if incident.causes else "no diagnosis"
    return f"[{title}] {incident.alarm}".encode("ascii", "replace").decode()[:100]


def text_of(incident):
    examples = {p["id"]: p for p in incident.patterns}
    lines = [f"Incident {incident.id}: {incident.alarm}", f"Logs: {incident.log_group or 'unknown'}"]
    if incident.note:
        lines.append(f"Note: {incident.note}")
    if incident.source == "knowledge base":
        cause = incident.causes[0]
        lines += ["", "Seen before.", f"Cause: {cause.summary}", f"What fixed it: {cause.next_step}"]
        lines.append(f"Evidence: {_show(examples[cause.evidence[0]])}")
    elif incident.causes:
        lines += ["", "Likely causes, best first. Check before acting:"]
        for number, cause in enumerate(incident.causes, 1):
            lines += [f"{number}. {cause.summary} [{cause.category}]", f"   Next: {cause.next_step}"]
            lines += [f"   Evidence: {_show(examples[i])}" for i in cause.evidence[:2]]
    elif incident.patterns:
        lines += ["", "No diagnosis. The errors that stand out most:"]
        lines += [f"- {_show(p)}" for p in incident.patterns[:SHOWN_PATTERNS]]
    return "\n".join(lines)


def _show(pattern):
    return f"{pattern['level']} x{pattern['count']} {pattern['example'][:160]} (pattern {pattern['id']})"
