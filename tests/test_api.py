from fastapi.testclient import TestClient

from grounded.api import app
from grounded.verifier import verify


def test_api_uses_same_core_and_validates_input():
    client = TestClient(app)
    payload = {"policy": "Policy text", "answer": "Answer text", "question": "Question"}
    response = client.post("/v1/verify", json=payload)
    assert response.status_code == 200
    assert response.json() == verify(payload["answer"], payload["policy"], payload["question"])
    assert client.post("/v1/verify", json={**payload, "policy": " "}).status_code == 422
