"""A long-running embedder for the Explore map. Runs in the tool's own environment (.venv-embed), so fastembed and
onnxruntime never load into the explorer's Python. Started and talked to by defecttool/explore.py:

    .venv-embed/bin/python defecttool/embed_worker.py <model cache dir>

Protocol: one JSON request per line on stdin, {"texts": [...]}; one JSON reply per line on stdout,
{"vectors": [[...], ...]} (normalised, rounded to 5 decimals) or {"error": "..."}. The model loads once.
"""

import json
import sys

MODEL = "BAAI/bge-small-en-v1.5"


def main(cache_dir: str) -> None:
    import numpy as np
    from fastembed import TextEmbedding
    model = TextEmbedding(MODEL, cache_dir=cache_dir)
    print(json.dumps({"ready": MODEL}), flush=True)
    for line in sys.stdin:
        try:
            texts = json.loads(line)["texts"]
            v = np.stack(list(model.embed(texts, batch_size=64))) if texts else np.zeros((0, 384))
            v = v / np.linalg.norm(v, axis=1, keepdims=True).clip(1e-9)
            out = {"vectors": np.round(v, 5).tolist()}
        except Exception as e:            # one bad request must not end the worker
            out = {"error": f"{e.__class__.__name__}: {e}"}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
