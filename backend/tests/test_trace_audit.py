"""正文与 ID 必须同时匹配，不能以事件出现代替模型可见性。"""

import pytest

from experiments.trace_audit import check_results_visible


@pytest.mark.parametrize("messages,results,expected", [
    ([], [], True),
    ([{"role": "user", "content": "排查"}], [], True),
    ([{"role": "tool", "tool_call_id": "a", "content": "[错误] 参数非法"}],
     [{"id": "a", "result": "[错误] 参数非法"}], True),
    ([{"role": "tool", "tool_call_id": "b", "content": "日志"},
      {"role": "tool", "tool_call_id": "a", "content": "[错误]"}],
     [{"id": "a", "result": "[错误]"}, {"id": "b", "result": "日志"}], True),
    ([{"role": "tool", "tool_call_id": "a", "content": ""}],
     [{"id": "a", "result": ""}], True),
    ([], [{"id": "a", "result": "[错误]"}], False),
    ([{"role": "tool", "tool_call_id": "a", "content": "被改动"}],
     [{"id": "a", "result": "[错误]"}], False),
    ([{"role": "tool", "tool_call_id": "a", "content": "日志"}], [], False),
    ([{"role": "tool", "tool_call_id": "a", "content": "日志"},
      {"role": "tool", "tool_call_id": "a", "content": "日志"}],
     [{"id": "a", "result": "日志"}], False),
    ([{"role": "tool", "tool_call_id": "a", "content": "日志"}],
     [{"id": "a", "result": "日志"}, {"id": "a", "result": "日志"}], False),
    ([{"role": "tool", "content": "日志"}], [{"id": "a", "result": "日志"}], False),
    ([{"role": "tool", "tool_call_id": "a"}], [{"id": "a", "result": "日志"}], False),
])
def test_visible_results_match_full_content_once_per_id(messages, results, expected):
    assert check_results_visible(messages, results) is expected
