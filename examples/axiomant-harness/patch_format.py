"""Translate model patch syntax to a Git unified diff."""

from difflib import unified_diff
import re


def normalize_patch(patch, read_file, validate_path):
    lines = patch.replace("\r\n", "\n").split("\n")
    while lines and lines[-1] == "":
        lines.pop()
    if lines and lines[0].startswith("```") and lines[-1] == "```":
        lines = lines[1:-1]
    if not lines or lines[0] != "*** Begin Patch":
        if lines and lines[-1] == "*** End Patch":
            lines.pop()
        return "\n".join(lines) + "\n"
    if lines[-1] != "*** End Patch":
        raise ValueError("A marked patch must end with *** End Patch")
    patches = []
    seen = set()
    index = 1
    while index < len(lines) - 1:
        header = re.fullmatch(r"\*\*\* (Add|Update|Delete) File: (.+)", lines[index])
        if not header:
            raise ValueError("Use *** Add File, *** Update File or *** Delete File. For exact replacements use edit_text.")
        action, path = header.groups()
        validate_path(path)
        if path in seen:
            raise ValueError(f"Use one section for {path}")
        seen.add(path)
        end = index + 1
        while end < len(lines) - 1 and not lines[end].startswith("*** "):
            end += 1
        body = lines[index + 1:end]
        index = end
        old = read_file(path)
        if action == "Add":
            if old is not None or not body or any(not line.startswith("+") for line in body):
                raise ValueError(f"Add File needs a new path and + lines ({path})")
            new = [line[1:] + "\n" for line in body]
        elif old is None:
            raise ValueError(f"{path} does not exist in the index")
        elif action == "Delete":
            if body:
                raise ValueError("Delete File takes only the path")
            new = []
        else:
            new = update_lines(old, body)
        patches.extend(unified_diff(old or [], new, f"a/{path}" if old is not None else "/dev/null",
                                    f"b/{path}" if action != "Delete" else "/dev/null"))
    if not patches:
        raise ValueError("The marked patch would make no change")
    return "".join(patches)


def update_lines(old, body):
    new = list(old)
    offset = 0
    index = 0
    while index < len(body):
        if not body[index].startswith("@@"):
            raise ValueError("Start each Update File hunk with @@")
        anchor = body[index][2:].strip()
        end = index + 1
        while end < len(body) and not body[end].startswith("@@"):
            end += 1
        hunk = body[index + 1:end]
        if not hunk or any(not line or line[0] not in " +-" for line in hunk):
            raise ValueError("Prefix each hunk line with a space, + or -")
        if anchor:
            candidates = [i for i in range(offset, len(new)) if new[i].rstrip("\n") == anchor]
            if len(candidates) != 1:
                raise ValueError("The @@ anchor must match exactly one line")
            offset = candidates[0] + 1
        before = [line[1:] + "\n" for line in hunk if not line.startswith("+")]
        after = [line[1:] + "\n" for line in hunk if not line.startswith("-")]
        candidates = [i for i in range(offset, len(new) - len(before) + 1)
                      if new[i:i + len(before)] == before] if before else ([offset] if anchor or not new else [])
        if len(candidates) != 1:
            raise ValueError("The hunk must match exactly once. Use read_file_lines and edit_text for an exact edit.")
        position = candidates[0]
        new[position:position + len(before)] = after
        offset = position + len(after)
        index = end
    return new
