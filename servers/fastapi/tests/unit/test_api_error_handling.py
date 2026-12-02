from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, model_validator
import pytest

from api.error_handling import install_api_error_handling
from models.api_error_model import APIErrorModel
from utils.owner_context import OwnerContextRequiredError


class _RevisionPayload(BaseModel):
    revision: int


class _SealedPayload(BaseModel):
    digest: str

    @model_validator(mode="after")
    def reject_stale_digest(self):
        if self.digest == "stale":
            raise ValueError("stale checkpoint digest")
        return self


def _test_app() -> FastAPI:
    app = FastAPI()
    install_api_error_handling(app)

    @app.get("/revision-conflict")
    async def revision_conflict():
        raise HTTPException(
            status_code=409,
            detail="template_v2_revision_conflict",
        )

    @app.post("/schema")
    async def validate_schema(payload: _RevisionPayload):
        return payload

    @app.post("/sealed-schema")
    async def validate_sealed_schema(payload: _SealedPayload):
        return payload

    @app.get("/owner-context-required")
    async def owner_context_required():
        raise OwnerContextRequiredError()

    @app.get("/unexpected")
    async def unexpected():
        def fail(depth):
            if depth:
                return fail(depth - 1)
            raise RuntimeError("provider secret response")
        fail(12)

    @app.get("/uploaded-reference-failure")
    async def uploaded_reference_failure():
        raise HTTPException(
            status_code=422,
            detail={
                "code": "uploaded_reference_extraction_failed",
                "message": "The uploaded reference file could not be read.",
                "filename": "proposal.pdf",
                "retryable": True,
            },
        )

    return app


def test_http_error_preserves_detail_and_adds_structured_request_id():
    client = TestClient(_test_app())

    response = client.get(
        "/revision-conflict",
        headers={"X-Correlation-ID": "client-correlation-123"},
    )

    assert response.status_code == 409
    assert response.headers["X-Request-ID"] == "client-correlation-123"
    assert response.json() == {
        "detail": "template_v2_revision_conflict",
        "error": {
            "status_code": 409,
            "detail": "template_v2_revision_conflict",
            "code": "template_v2_revision_conflict",
            "message": "template_v2_revision_conflict",
            "request_id": "client-correlation-123",
        },
        "request_id": "client-correlation-123",
    }


def test_schema_error_uses_same_envelope_and_generated_request_id():
    client = TestClient(_test_app())

    response = client.post("/schema", json={"revision": "not-an-integer"})

    assert response.status_code == 422
    request_id = response.headers["X-Request-ID"]
    body = response.json()
    assert request_id
    assert body["request_id"] == request_id
    assert body["detail"] == body["error"]["detail"]
    assert body["error"]["status_code"] == 422
    assert body["error"]["code"] == "request_validation_error"
    assert body["error"]["message"] == "Request validation failed"


def test_model_validator_error_is_a_serializable_clear_422():
    client = TestClient(_test_app(), raise_server_exceptions=False)

    response = client.post("/sealed-schema", json={"digest": "stale"})

    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "request_validation_error"
    assert body["detail"] == [
        {
            "type": "value_error",
            "loc": ["body"],
            "msg": "Value error, stale checkpoint digest",
        }
    ]
    assert "stale" not in str(body["detail"][0].get("input", ""))


def test_unhandled_error_does_not_expose_internal_exception_text(caplog, monkeypatch):
    client = TestClient(_test_app(), raise_server_exceptions=False)

    response = client.get("/unexpected")

    assert response.status_code == 500
    assert response.json()["detail"] == "Internal server error"
    assert response.json()["error"]["code"] == "internal_server_error"
    assert "provider secret response" not in response.text
    assert response.headers["X-Request-ID"] == response.json()["request_id"]
    records = [record for record in caplog.records if record.name == "api.error_handling"]
    assert len(records) == 1
    record = records[0]
    assert record.args[0] == response.json()["request_id"]
    assert record.args[1] == "RuntimeError"
    assert len(record.args[2]) == 8
    assert all(site["file"] == "test_api_error_handling.py" for site in record.args[2])
    assert all(site["function"] == "fail" and isinstance(site["line"], int)
               for site in record.args[2])
    assert not record.exc_info and record.stack_info is None
    assert "provider secret response" not in record.getMessage()
    assert str(__file__) not in record.getMessage()

    def unavailable_logging(*args, **kwargs):
        raise OSError("diagnostic disk unavailable")

    monkeypatch.setattr("api.error_handling._LOGGER.error", unavailable_logging)
    unavailable_response = client.get("/unexpected")
    expected = response.json()
    expected["request_id"] = unavailable_response.headers["X-Request-ID"]
    expected["error"]["request_id"] = expected["request_id"]
    assert unavailable_response.status_code == response.status_code
    assert unavailable_response.json() == expected


def test_owner_context_refusal_is_a_403_and_not_an_internal_error():
    """The fail-closed guard raises from inside the ORM session hooks."""

    client = TestClient(_test_app(), raise_server_exceptions=False)

    response = client.get("/owner-context-required")

    assert response.status_code == 403
    body = response.json()
    assert body["detail"] == "owner_context_required"
    assert body["error"]["code"] == "owner_context_required"
    assert body["error"]["retryable"] is False
    assert "Traceback" not in response.text


def test_structured_http_detail_is_promoted_to_the_error_envelope():
    client = TestClient(_test_app())

    response = client.get("/uploaded-reference-failure")

    assert response.status_code == 422
    assert response.json()["error"] == {
        "status_code": 422,
        "detail": {
            "code": "uploaded_reference_extraction_failed",
            "message": "The uploaded reference file could not be read.",
            "filename": "proposal.pdf",
            "retryable": True,
        },
        "code": "uploaded_reference_extraction_failed",
        "message": "The uploaded reference file could not be read.",
        "filename": "proposal.pdf",
        "request_id": response.json()["request_id"],
        "retryable": True,
    }


def test_async_error_payload_can_retain_original_generation_request_id():
    error = APIErrorModel.from_exception(
        HTTPException(
            status_code=422,
            detail="template_v2_generation_invalid",
        ),
        request_id="generation-request-42",
    )

    assert error.model_dump(mode="json") == {
        "status_code": 422,
        "detail": "template_v2_generation_invalid",
        "code": "template_v2_generation_invalid",
        "message": "template_v2_generation_invalid",
        "request_id": "generation-request-42",
    }


@pytest.mark.parametrize("code", [
    "WORKER_UNAVAILABLE",
    "public_generation_transition_invalid:rendering:authoring",
    "Worker_Unavailable:rendering",
])
@pytest.mark.parametrize("structured", [False, True])
def test_ordinary_http_errors_keep_historical_code_inference(code, structured):
    app = FastAPI()
    install_api_error_handling(app)

    @app.get("/ordinary-error")
    async def ordinary_error():
        raise HTTPException(409, {"code": code} if structured else code)

    response = TestClient(app).get("/ordinary-error")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "http_error_409"


def test_ordinary_lowercase_structured_codes_retain_historical_shape():
    code = "a" * 129
    assert APIErrorModel.from_exception(HTTPException(500, {"code": code})).code == code
