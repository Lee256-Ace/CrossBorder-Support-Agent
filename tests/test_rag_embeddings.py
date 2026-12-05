"""OpenAI 兼容 embedding 测试。

用假客户端验证分批、顺序还原与参数校验，不访问真实 API。
"""

from types import SimpleNamespace

import pytest

from app.rag.embeddings import OpenAIEmbeddingFunction


class _FakeEmbeddingsAPI:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def create(self, *, model: str, input: list[str]):
        self.calls.append(list(input))
        # 故意倒序返回，验证实现会按 index 还原顺序
        data = [
            SimpleNamespace(index=index, embedding=[float(index), float(len(text))])
            for index, text in reversed(list(enumerate(input)))
        ]
        return SimpleNamespace(data=data)


class _FakeClient:
    def __init__(self) -> None:
        self.embeddings = _FakeEmbeddingsAPI()


def _function(client: _FakeClient, batch_size: int = 10) -> OpenAIEmbeddingFunction:
    return OpenAIEmbeddingFunction(
        model="test-embedding",
        base_url="http://embedding.local/v1",
        api_key="test-key",
        batch_size=batch_size,
        client=client,
    )


def test_embedding_is_batched_and_order_is_restored():
    client = _FakeClient()
    function = _function(client, batch_size=10)

    vectors = function([f"text-{index}" for index in range(25)])

    assert [len(call) for call in client.embeddings.calls] == [10, 10, 5]
    assert len(vectors) == 25
    # 假客户端返回的是批内 index；实现按 index 排序后拼接。
    assert vectors[0][0] == pytest.approx(0.0)
    assert vectors[0][1] == pytest.approx(6.0)
    assert vectors[9][0] == pytest.approx(9.0)
    assert vectors[10][0] == pytest.approx(0.0)
    assert vectors[24][0] == pytest.approx(4.0)
    assert vectors[24][1] == pytest.approx(7.0)


def test_model_and_api_key_are_required():
    with pytest.raises(ValueError):
        OpenAIEmbeddingFunction(
            model="",
            base_url="http://embedding.local/v1",
            api_key="test-key",
            client=_FakeClient(),
        )

    with pytest.raises(ValueError):
        OpenAIEmbeddingFunction(
            model="test-embedding",
            base_url="http://embedding.local/v1",
            api_key="",
            client=_FakeClient(),
        )


def test_config_and_name_are_stable():
    function = _function(_FakeClient(), batch_size=5)

    assert function.name() == "openai-embedding"
    assert function.get_config() == {"model": "test-embedding", "batch_size": 5}
