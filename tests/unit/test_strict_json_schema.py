"""0045: every schema we send to a model must survive a strict ``json_schema`` provider.

OpenAI-compatible endpoints reject a ``json_schema`` response format unless every object node in
the schema carries ``additionalProperties: false``. Pydantic emits ``additionalProperties: true``
for a bare ``dict[str, Any]``, and the OpenAI SDK only fills the key in when it is missing, so a
single free-form dict field is enough for the first call to come back HTTP 400 and drop us to the
tool-calling fallback: one wasted request on every call, and weaker output guarantees. The
real-model run on 2026-12-12 showed it on every diagnosis.
"""

import pytest
from app.schemas.workflow import (
    Classification,
    Diagnosis,
    EscalationDecision,
    ReplyDraft,
    SeverityAssessment,
    TicketSummary,
)

MODEL_SCHEMAS = (
    Diagnosis,
    ReplyDraft,
    Classification,
    SeverityAssessment,
    TicketSummary,
    EscalationDecision,
)


def _free_form_objects(node, path="$"):
    """Paths of object nodes a strict provider would reject."""
    found = []
    if isinstance(node, dict):
        if node.get("type") == "object" and node.get("additionalProperties", False) is not False:
            found.append(path)
        for key, value in node.items():
            if key == "properties":
                for name, child in value.items():
                    found += _free_form_objects(child, f"{path}.{name}")
            elif key == "items":
                found += _free_form_objects(value, f"{path}[]")
            elif key in ("$defs", "definitions"):
                for name, child in value.items():
                    found += _free_form_objects(child, f"{path}.{name}")
            elif key == "additionalProperties":
                found += _free_form_objects(value, f"{path}{{}}")
            elif key in ("anyOf", "oneOf", "allOf"):
                for index, child in enumerate(value):
                    found += _free_form_objects(child, f"{path}<{key}[{index}]>")
    elif isinstance(node, list):
        for index, child in enumerate(node):
            found += _free_form_objects(child, f"{path}[{index}]")
    return found


@pytest.mark.parametrize("schema", MODEL_SCHEMAS, ids=lambda schema: schema.__name__)
def test_schema_has_no_free_form_object(schema):
    assert _free_form_objects(schema.model_json_schema()) == []


def test_diagnosis_keeps_service_status_out_of_the_model_schema():
    """service_status comes from check_service_status after the call, never from the model."""
    assert "service_status" not in Diagnosis.model_json_schema()["properties"]
    diagnosis = Diagnosis(probable_causes=["cause"], steps=["step"])
    assert diagnosis.service_status is None
    updated = diagnosis.model_copy(update={"service_status": {"operational": False}})
    assert updated.service_status == {"operational": False}


def test_diagnosis_still_serialises_service_status():
    """Out of the model schema only: the API view and every dump keep the field."""
    diagnosis = Diagnosis(
        probable_causes=["cause"], steps=["step"], service_status={"operational": False}
    )
    assert diagnosis.model_dump()["service_status"] == {"operational": False}
    assert "service_status" in diagnosis.model_dump_json()
