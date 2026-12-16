"""将工单最小验收规则变成确定性契约检查。"""

from copy import deepcopy
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from experiments.ticket_reporter_lab.ticket_contract import TicketDraft


SAMPLES = json.loads((Path(__file__).parents[1] / "experiments/ticket_reporter_lab/samples.json").read_text(encoding="utf-8"))
MISSING, COMPLETE = [case["result"] for case in SAMPLES["cases"]]


def test_missing_evidence_cannot_form_ticket():
    with pytest.raises(ValidationError):
        TicketDraft.model_validate(MISSING)


def test_complete_ticket_keeps_claims_and_evidence_references():
    assert TicketDraft.model_validate(COMPLETE).model_dump() == COMPLETE


@pytest.mark.parametrize("field", ["title", "root_cause", "suggested_fix", "evidence"])
def test_blank_content_cannot_form_ticket(field):
    result = deepcopy(COMPLETE)
    result[field] = ["  "] if field == "evidence" else "  "
    with pytest.raises(ValidationError):
        TicketDraft.model_validate(result)
