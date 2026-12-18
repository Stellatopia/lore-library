"""Keep one-off questions, owner corrections and intentional source intake separate."""


def consult(lib, file, question):
    from lore_answer import choose

    if not file.is_file() or file.stat().st_size > 4096:
        raise ValueError("temporary text only, up to 4096 bytes")
    lines = file.read_text(encoding="utf-8").splitlines()
    if not 1 <= len(lines) <= 6 or not any(s.strip() for s in lines):
        raise ValueError("expected one to six lines")
    options = {str(i): s for i, s in enumerate(lines, 1) if s.strip()}
    chosen, first = choose(
        lib,
        question,
        options,
        "Which single evidence line directly answers the question? If unknown, ambiguous, "
        "related but not answered, or conflicting, output 0. Otherwise output its number.",
    )
    return {
        "saved": False,
        "answer": options.get(str(chosen)),
        "line": chosen if str(chosen) in options else None,
        "first_ms": first,
    }


def annotate(before, raw):
    text = raw.decode("utf-8").strip()
    if not text or "[[src:" in text.casefold() or "\x00" in text:
        raise ValueError("expected plain text without citation syntax")
    note = (
        "\n\n## Owner note (unverified)\n\n" + "\n".join("> " + line for line in text.splitlines()) + "\n"
    ).encode()
    result = before if before.endswith(note) else before + note
    if len(result) > 262144:
        raise ValueError("edited page too large")
    return result
