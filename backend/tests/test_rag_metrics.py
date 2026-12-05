"""保留计分练习的边界用例，防止评测脚本静默改变分母和排名窗口。"""

import pytest

from rag.metrics import recall_at_k


@pytest.mark.parametrize("retrieved,gold,k,expected", [
    (["A", "X", "B"], ["A", "B"], 1, 0.5),
    (["A", "X", "B"], ["A", "B"], 3, 1.0),
    ([], ["A", "B"], 3, 0.0),
    (["A", "A", "B"], ["A", "B"], 2, 0.5),
    (["A", "A", "B"], ["A", "B"], 3, 1.0),
    (["A"], ["A", "A", "B"], 1, 0.5),
    (["A"], ["A", "B"], 3, 0.5),
    (["X", "Y"], ["A", "B"], 3, 0.0),
])
def test_recall_uses_unique_targets_inside_original_ranking_window(retrieved, gold, k, expected):
    result = recall_at_k(retrieved, gold, k)
    assert result == expected
    assert isinstance(result, float)


@pytest.mark.parametrize("retrieved,gold,k", [
    (["A"], [], 1), (["A"], ["A"], 0), (["A"], ["A"], -1),
])
def test_undefined_recall_is_not_reported_as_success(retrieved, gold, k):
    with pytest.raises(ValueError):
        recall_at_k(retrieved, gold, k)
