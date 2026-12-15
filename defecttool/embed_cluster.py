"""Embed node names and build their merge tree. Runs in the tool's own small environment (.venv-embed: fastembed,
numpy, scipy), never in the main Python, so its packages can't clash with the explorer's. Called by causegraph.build:

    .venv-embed/bin/python defecttool/embed_cluster.py <nodes.json> <tree.json> <cache dir> [model]

(model: any fastembed text model; the default is MODEL. Each model keeps its own embeddings file.)

nodes.json: {"labels": [...], "together": [[names...]], "apart": [[names...]]}. tree.json: {"model", "n", "merges":
[[a, b, distance, size], ...]} where leaves are 0..n-1 (in the order given) and merge i makes cluster n + i, in order of
distance. Embeddings are kept in <cache dir>/embeddings.npz by label, so a rebuild only embeds new names.

The tree is average linkage (UPGMA) on cosine distance, built here rather than by scipy so that your fixes
(vocab/causes.yaml) hold: names listed "together" start at distance 0 (they merge first), and names listed "apart" can
never end up in one group, at any slider position (a merge that would join them is never made, so the tree may end
as several trees). Without fixes it gives the same groups as scipy's average linkage.
"""

import json
import sys
from itertools import combinations
from pathlib import Path

import numpy as np

MODEL = "BAAI/bge-small-en-v1.5"


def embed(labels: list[str], cache_dir: Path, model_name: str = MODEL) -> np.ndarray:
    cache_file = cache_dir / ("embeddings.npz" if model_name == MODEL else f"embeddings-{model_name.replace('/', '_')}.npz")
    cache = {}
    if cache_file.exists():
        z = np.load(cache_file, allow_pickle=False)
        if str(z["model"]) == model_name:
            cache = dict(zip(z["labels"].tolist(), z["vectors"]))
    new = [l for l in dict.fromkeys(labels) if l not in cache]
    if new:
        from fastembed import TextEmbedding
        model = TextEmbedding(model_name, cache_dir=str(cache_dir / "model"))
        for l, v in zip(new, model.embed(new, batch_size=64)):
            cache[l] = np.asarray(v, dtype=np.float32)
        keys = list(cache)
        np.savez(cache_file, model=np.array(model_name), labels=np.array(keys), vectors=np.stack([cache[k] for k in keys]))
    print(f"embedded {len(new)} new name(s), {len(labels) - len(new)} from the cache", flush=True)
    v = np.stack([cache[l] for l in labels]).astype(np.float64)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


def upgma(vectors: np.ndarray, together=(), apart=()) -> list[list]:
    """Average-linkage merges on cosine distance, with must-link (`together`: lists of leaf indices merged at 0) and
    cannot-link (`apart`: lists of leaf indices never in one cluster). Returns [[a, b, distance, size], ...]."""
    n = len(vectors)
    if n < 2:
        return []
    d = np.clip(1.0 - vectors @ vectors.T, 0.0, 2.0)
    for grp in together:
        for i, j in combinations(grp, 2):
            d[i, j] = d[j, i] = 0.0
    for grp in apart:
        for i, j in combinations(grp, 2):
            d[i, j] = d[j, i] = np.inf
    np.fill_diagonal(d, np.inf)
    size = np.ones(n)
    ids = np.arange(n)
    merges = []
    for step in range(n - 1):
        k = int(np.argmin(d))
        a, b = divmod(k, n)
        dist = d[a, b]
        if not np.isfinite(dist):
            break                                          # only "apart" clusters are left
        a, b = min(a, b), max(a, b)
        merges.append([int(ids[a]), int(ids[b]), round(float(dist), 4), int(size[a] + size[b])])
        with np.errstate(invalid="ignore"):
            row = (d[a] * size[a] + d[b] * size[b]) / (size[a] + size[b])     # inf stays inf: "apart" carries over
        row[a] = row[b] = np.inf
        d[a, :] = row
        d[:, a] = row
        d[b, :] = np.inf
        d[:, b] = np.inf
        size[a] += size[b]
        ids[a] = n + step
    return merges


def main(nodes_file: str, tree_file: str, cache_dir: str, model_name: str = MODEL) -> None:
    spec = json.loads(Path(nodes_file).read_text())
    labels = spec["labels"]
    at = {l: i for i, l in enumerate(labels)}
    pick = lambda groups: [[at[x] for x in g if x in at] for g in groups or []]
    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    merges = upgma(embed(labels, cache, model_name), pick(spec.get("together")), pick(spec.get("apart"))) if len(labels) >= 2 else []
    Path(tree_file).write_text(json.dumps({"model": model_name, "n": len(labels), "merges": merges}))
    print(f"merge tree: {len(labels)} names, {len(merges)} merges", flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:5])
