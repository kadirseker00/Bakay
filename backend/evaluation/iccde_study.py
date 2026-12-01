"""ICCDE geliştirme deneyi: ortak adaylarla kapsam ve bağlam genişletme ablasyonu.

Üretim kodunu/indeksini değiştirmez. İnsan onaysız geliştirme verisi kullanır;
referans cevaplar ve alıntı etiketleri sıralama veya prompt'a verilmez.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from app.config import ROOT, settings
from app.rag.pipeline import SYSTEM_PROMPT, _build_context
from app.rag.retrieval import LexicalIndex
from evaluation.dataset import Dataset, validate
from evaluation.domainrag import citation_ranks, retrieval_summary
from scripts.compare_models import digest, save_json, utc_now

METHODS = ("dense_dedup", "lexical_dedup", "rrf", "rrf_scope",
           "rrf_window", "rrf_scope_window")


def rankings(index, question, dense, lexical, top_k=10):
    """Aynı adayları ve aynı RRF ağırlıklarını kullan; yalnız kapsamı değiştir."""
    def canonical(ids):
        return list(dict.fromkeys(index.aliases[id_] for id_ in ids if id_ in index.aliases))[:top_k]

    unscoped = index.fuse("", dense, lexical, top_k)
    scoped = index.fuse(question, dense, lexical, top_k)
    return {"dense_dedup": canonical(dense), "lexical_dedup": canonical(lexical),
            "rrf": unscoped, "rrf_scope": scoped,
            "rrf_window": list(unscoped), "rrf_scope_window": list(scoped)}


def bounded_hits(index, ids, *, expand=False, max_chars=8000, top_k=5):
    """Kaynak metnine ortak karakter üst sınırı uygula; kesilmeyi kaydet.

    Bu pilotta token eşitliği iddia edilmez. Kaynak başlıkları bütçeye dahil
    değildir; nihai deneyde model tokenizer'ıyla ayrıca kontrol edilmelidir.
    """
    if max_chars <= 0 or top_k <= 0:
        raise ValueError("Bağlam bütçesi ve top-k pozitif olmalı.")
    hits, remaining, truncated = [], max_chars, []
    for rank, id_ in enumerate(ids[:top_k]):
        record = index.by_id[id_]
        text = index.context_for(id_) if expand and rank == 0 else record["text"]
        if not remaining:
            truncated.append(id_)
            continue
        selected = text[:remaining]
        hits.append({**record, "context_text": selected})
        if len(selected) < len(text):
            truncated.append(id_)
        remaining -= len(selected)
    return hits, {"source_chars": max_chars - remaining, "truncated_ids": truncated,
                  "context_sha256": digest(_build_context(hits))}


def prompt_for(question, hits):
    # Sadece kullanıcı sorusu ve kaynak metni; değerlendirme etiketleri yok.
    return SYSTEM_PROMPT.format(context=_build_context(hits), question=question)


def evidence_row(query, sources, units):
    references = []
    for citation in query["citations"]:
        source = sources[units[citation["evidence_id"]]["source_id"]]
        references.append({"document": Path(source["path"]).name, "quotes": [citation]})
    return {"metadata": {"positive_reference": references}}


def evidence_metrics(query, hits, sources, units):
    # Ölçümde modelin gerçekten gördüğü, bütçe uygulanmış metin kullanılır.
    from evaluation.dataset import normalize

    actual = [{**hit, "text": hit.get("context_text", hit["text"])} for hit in hits]
    row = evidence_row(query, sources, units)
    full = []
    for ref in row["metadata"]["positive_reference"]:
        quote = normalize(ref["quotes"][0]["quote"])
        full.append(any((len(quote) >= 80 or hit["document"] == ref["document"])
                        and quote in normalize(hit["text"]) for hit in actual[:5]))
    return {"ranks": citation_ranks(row, actual), "full_quotes_found_at_5": full}


def summary(rows):
    measured = [r for r in rows if r["behavior"] == "answer" and r["ranks"]]
    metrics = retrieval_summary(rows)
    # Modele yalnız ilk beş kaynak verildi; bu bağlam için @10 yazma.
    metrics["mrr_at_5"] = metrics.pop("mrr_at_10")
    return {**metrics,
            "all_full_quotes_at_5": sum(all(r["full_quotes_found_at_5"]) for r in measured),
            "mean_source_chars": sum(r["source_chars"] for r in rows) / len(rows) if rows else None,
            "queries_with_truncation": sum(bool(r["truncated_ids"]) for r in rows)}


def prepare(args):
    import chromadb
    from app.ingest.titles import title_from_filename
    from app.rag.embeddings import get_embedder

    if args.output.exists():
        raise ValueError("Yeni bir çıktı dizini kullanın; eski deney ezilmez.")
    if args.max_chars <= 0:
        raise ValueError("Bağlam bütçesi pozitif olmalı.")
    data = json.loads((ROOT / "data/eval/v1/dataset.json").read_text())
    evidence = json.loads((ROOT / "data/eval/v1/evidence.json").read_text())
    dataset = Dataset.model_validate(data)
    validation = validate(dataset, evidence, verify_raw=True)
    if any(case.split in {"train", "test"} or case.exposure == "private_holdout"
           for case in dataset.cases):
        raise ValueError("Bu geliştirme aracı eğitim veya saklı test kayıtlarını açamaz.")
    queries = [{**case, "base_id": case["id"],
                "id": f"{case['id']}-p{i}", "question": question}
               for case in data["cases"]
               for i, question in enumerate([case["question"], *case["paraphrases"]])]
    sources = {s["id"]: s for s in evidence["sources"]}
    units = {u["id"]: u for u in evidence["units"]}
    client = chromadb.PersistentClient(path=str(settings.chroma_path))
    collection = client.get_collection(settings.collection_name)
    records = []
    for offset in range(0, collection.count(), 5000):
        batch = collection.get(offset=offset, limit=5000, include=["documents", "metadatas"])
        for id_, text, meta in zip(batch["ids"], batch["documents"], batch["metadatas"]):
            meta = meta or {}
            document = meta.get("document", "bilinmiyor")
            records.append({"id": id_, "text": text, "document": document,
                            "title": meta.get("title") or title_from_filename(document)})
    records.sort(key=lambda r: r["id"])
    if not records:
        raise ValueError("Koleksiyon boş.")
    index = LexicalIndex(records)
    embedder = get_embedder()
    vectors = embedder.encode([q["question"] for q in queries])
    outputs, metrics = {m: [] for m in METHODS}, {m: [] for m in METHODS}
    candidates = []
    limit = min(60, len(records))
    for query, vector in zip(queries, vectors):
        dense = collection.query(query_embeddings=[vector], n_results=limit,
                                 include=["distances"])["ids"][0]
        lexical = index.query(query["question"], limit)
        candidates.append({"id": query["id"], "question": query["question"],
                           "dense": dense, "lexical": lexical})
        variants = rankings(index, query["question"], dense, lexical)
        for method, ids in variants.items():
            hits, budget = bounded_hits(index, ids, expand=method.endswith("window"),
                                        max_chars=args.max_chars)
            prompt = prompt_for(query["question"], hits)
            common = {"id": query["id"], "base_id": query["base_id"],
                      "question": query["question"], "behavior": query["behavior"],
                      "group_ids": query["group_ids"]}
            outputs[method].append({**common, "hits": hits, "prompt": prompt,
                                    "prompt_sha256": digest(prompt), **budget})
            raw_hits = [index.by_id[id_] for id_ in ids]
            context_scores = evidence_metrics(query, hits, sources, units)
            metrics[method].append({**common, **budget, **context_scores,
                                    "raw_ranks": evidence_metrics(query, raw_hits, sources, units)["ranks"]})
        print(f"{query['id']} altı ortak adaylı koşul hazır", flush=True)
    code_paths = [Path(__file__), ROOT / "backend/app/rag/retrieval.py",
                  ROOT / "backend/app/rag/pipeline.py", ROOT / "backend/evaluation/domainrag.py"]
    manifest = {"created_at": utc_now(), "mode": "development_ablation_context_preparation",
                "label_status": "pending_review_not_gold", "queries": len(queries),
                "base_questions": len(dataset.cases), "validation": validation,
                "dataset_sha256": digest(data), "evidence_sha256": digest(evidence),
                "corpus_sha256": digest(records), "candidate_sha256": digest(candidates),
                "indexed_chunks": len(records), "canonical_chunks": index.size,
                "collection": settings.collection_name, "embedding_model": settings.embedding_model,
                "embedding_max_seq_length": embedder.model.max_seq_length,
                "candidate_limit": limit, "retrieval_top_k": 10, "generation_top_k": 5,
                "rrf": {"k": 10, "dense_weight": 1.0, "lexical_weight": 1.25,
                        "scope_match_multiplier": 1.25, "scope_mismatch_multiplier": 0.5},
                "context_budget": {"unit": "unicode_source_characters", "maximum": args.max_chars,
                                   "includes_headers": False, "token_budget_matched": False},
                "system_prompt_sha256": digest(SYSTEM_PROMPT),
                "code_sha256": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in code_paths},
                "limits": ["Geliştirmede görülmüş, insan onaysız veridir.",
                           "Skor/yönlendirme/açıklama kapıları ve sohbet hafızası ölçülmez.",
                           "Bağlam genişlemesi kaynak token sayısını değiştirebilir.",
                           "Generation çalıştırılmaz; yanıt doğruluğu hesaplanmaz.",
                           "Kapsam sezgiseli yalnız önlisans/lisans ve lisansüstü ayrımı yapar."]}
    args.output.mkdir(parents=True)
    save_json(args.output / "corpus.json", records)
    save_json(args.output / "candidates.json", candidates)
    save_json(args.output / "manifest.json", manifest)
    summaries = {}
    for method in METHODS:
        save_json(args.output / f"{method}.snapshot.json", {**manifest, "method": method,
                                                          "cases": outputs[method]})
        save_json(args.output / f"{method}.evidence.json", metrics[method])
        # Ham top-10 erişimi ve modele verilen ilk-5 bağlam kapsamı ayrıdır.
        raw = [{**r, "ranks": r["raw_ranks"]} for r in metrics[method]]
        summaries[method] = {"context_evidence": summary(metrics[method]),
                             "raw_retrieval": retrieval_summary(raw)}
    save_json(args.output / "summary.json", {"manifest_sha256": digest(manifest),
                                             "methods": summaries})
    print(json.dumps(summaries, ensure_ascii=False, indent=2), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--max-chars", type=int, default=8000)
    args = parser.parse_args()
    try:
        prepare(args)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
