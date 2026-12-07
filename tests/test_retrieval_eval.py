"""检索评估指标与数据集测试。"""

from evals.retrieval_eval import (
    DEFAULT_CASES,
    load_cases,
    recall_at_k,
    reciprocal_rank,
)


def test_recall_at_k_counts_all_relevant_hits():
    assert recall_at_k(["a", "b", "c"], {"a", "c"}, 3) == 1.0
    assert recall_at_k(["a", "x", "y"], {"a", "b"}, 3) == 0.5
    assert recall_at_k(["a", "b"], {"b", "c"}, 1) == 0.0
    assert recall_at_k([], {"a"}, 3) == 0.0


def test_reciprocal_rank_uses_first_relevant_position():
    assert reciprocal_rank(["a", "b"], {"a"}, 2) == 1.0
    assert reciprocal_rank(["x", "a"], {"a"}, 2) == 0.5
    assert reciprocal_rank(["x", "y"], {"a"}, 2) == 0.0
    assert reciprocal_rank(["x", "a"], {"a"}, 1) == 0.0


def test_default_dataset_is_valid_and_unique():
    cases = load_cases(DEFAULT_CASES)

    assert len(cases) >= 5
    assert len({case.case_id for case in cases}) == len(cases)
    assert all(case.query and case.sku and case.relevant_ids for case in cases)
