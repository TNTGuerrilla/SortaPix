"""Turn stack links into stacks.

A pure function, so the rules are easy to test: user `together` links are
applied first, then automatic links strongest first, and a link is skipped
when it would put two media the user separated (`apart`) in one stack.
"""

KIND_RANK = {"together": 0, "copy": 1, "burst": 2}


def build_groups(nodes, links, apart):
    """{media id: stack id} for every media in a stack of two or more.

    nodes: media ids to group. links: (a, b, kind, score). apart: (a, b).
    A stack's id is its lowest media id.
    """
    parent = {n: n for n in nodes}
    members = {n: {n} for n in nodes}
    blocked = {n: set() for n in nodes}
    for a, b in apart:
        if a in blocked and b in blocked:
            blocked[a].add(b)
            blocked[b].add(a)

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def order(link):
        a, b, kind, score = link
        return (KIND_RANK[kind], -(score if score is not None else 0.0), min(a, b), max(a, b))

    for a, b, kind, score in sorted(links, key=order):
        if a not in parent or b not in parent:
            continue
        ra, rb = find(a), find(b)
        if ra == rb:
            continue
        if any(blocked[m] & members[rb] for m in members[ra]):
            continue
        if len(members[ra]) < len(members[rb]):
            ra, rb = rb, ra
        parent[rb] = ra
        members[ra] |= members.pop(rb)

    result = {}
    for group in members.values():
        if len(group) > 1:
            stack_id = min(group)
            for m in group:
                result[m] = stack_id
    return result
