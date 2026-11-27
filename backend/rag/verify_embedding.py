"""用真实编码核验维度，为后续入库保留模型版本和形状记录。

cd backend
rag/.venv/bin/python rag/verify_embedding.py
首次运行会下载公开模型到本练习虚拟环境内，不使用 DeepSeek API。
"""

import importlib.metadata
import json
from pathlib import Path
import platform
import re


MODEL_NAME = "BAAI/bge-small-zh-v1.5"
EXPECTED_DIMENSIONS = 512
ROOT = Path(__file__).resolve().parent


def main() -> None:
    from huggingface_hub import try_to_load_from_cache
    from sentence_transformers import SentenceTransformer

    manifest_path = ROOT / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    requested_revision = manifest["embedding"].get("revision")
    cache_dir = ROOT / ".venv" / "model-cache"
    model = SentenceTransformer(
        MODEL_NAME,
        cache_folder=str(cache_dir),
        revision=requested_revision,
        device="cpu",
        trust_remote_code=False,
    )
    documents = [
        "订单服务连接池上限从 10 改成 1，获取连接超时后接口返回 503。",
        "图片服务本地日志持续写入，但轮转后的新文件未被采集。",
    ]
    vectors = model.encode(documents, normalize_embeddings=True)
    dimensions = model.get_embedding_dimension()
    assert dimensions == EXPECTED_DIMENSIONS, f"模型维度与选型记录不同：{dimensions}"
    assert tuple(vectors.shape) == (2, EXPECTED_DIMENSIONS), vectors.shape
    norms = [float((vector @ vector) ** 0.5) for vector in vectors]
    assert all(abs(norm - 1.0) < 1e-5 for norm in norms), norms
    # 使用实际配置所在的快照版本，避免依赖 transformers 的内部属性。
    cached_config = try_to_load_from_cache(
        MODEL_NAME, "config.json", cache_dir=str(cache_dir),
        revision=requested_revision or "main",
    )
    revision = Path(cached_config).parent.name if isinstance(cached_config, str) else ""
    assert re.fullmatch(r"[0-9a-f]{40}", revision), "未取得实际模型 revision，暂不标记验证完成"
    report = {
        "model": MODEL_NAME,
        "revision": revision,
        "actual_dimensions": dimensions,
        "shape": list(vectors.shape),
        "input_texts": documents,
        "first_vector_head": [float(value) for value in vectors[0][:6]],
        "normalized": True,
        "vector_norms": norms,
        "device": "cpu",
        "python": platform.python_version(),
        "packages": {
            name: importlib.metadata.version(name)
            for name in ("sentence-transformers", "torch", "transformers", "huggingface-hub")
        },
        "scope": "编码维度和归一化检查；未验证检索质量",
    }
    report_path = ROOT / "embedding-verification.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    manifest["embedding"].update({
        "actual_dimensions": dimensions,
        "runtime_verified": True,
        "revision": revision,
        "verification_report": report_path.name,
    })
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
