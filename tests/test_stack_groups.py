from analyzer.stack_groups import build_groups


def test_pairs_and_chains_become_one_stack_named_by_lowest_id():
    groups = build_groups({1, 2, 3, 4}, [(2, 3, "burst", 0.97), (3, 4, "burst", 0.96)], [])
    assert groups == {2: 2, 3: 2, 4: 2}


def test_single_media_are_not_stacked():
    assert build_groups({1, 2}, [], []) == {}


def test_apart_blocks_a_direct_link():
    assert build_groups({1, 2}, [(1, 2, "copy", 0.99)], [(1, 2)]) == {}


def test_apart_blocks_a_chain_and_breaks_the_weakest_link():
    # 1-2 strong, 2-3 weak, 1 and 3 kept apart: the weak link loses.
    groups = build_groups({1, 2, 3}, [(1, 2, "burst", 0.99), (2, 3, "burst", 0.96)], [(1, 3)])
    assert groups == {1: 1, 2: 1}


def test_owner_together_is_applied_before_automatic_links():
    # together(2, 3) wins over the stronger automatic 1-2 link.
    groups = build_groups({1, 2, 3}, [(1, 2, "copy", 0.99), (2, 3, "together", None)], [(1, 3)])
    assert groups == {2: 2, 3: 2}


def test_links_to_unknown_nodes_are_ignored():
    assert build_groups({1}, [(1, 9, "copy", 0.99)], []) == {}
