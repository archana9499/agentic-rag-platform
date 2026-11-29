import math

METRIC_VERSION = "phase-7e-gold-evidence-v2"
RANKED_METRICS = ("gold_overlap_fraction_at_k", "gold_span_coverage_at_k", "gold_hit_rate_at_k",
                  "first_gold_hit_reciprocal_rank_at_k")


def retrieval_scores(ranked, references, document_hashes, k):
    if not references or ranked is None:
        return dict.fromkeys(RANKED_METRICS)

    def overlap(hit, reference):
        return (
            document_hashes.get(str(hit["document_id"])) == reference.document
            and hit["page_number"] == reference.page
            and max(hit["char_start"], reference.start) < min(hit["char_end"], reference.end)
        )

    def covered(reference):
        end = reference.start
        intervals = sorted((hit["char_start"], hit["char_end"]) for hit in ranked[:k] if overlap(hit, reference))
        for start, stop in intervals:
            if start > end:
                break
            end = max(end, stop)
        return end >= reference.end

    ranks = [i for i, hit in enumerate(ranked[:k], 1) if any(overlap(hit, ref) for ref in references)]
    hits = len(ranks)
    return {
        "gold_overlap_fraction_at_k": hits / k,
        "gold_span_coverage_at_k": sum(covered(ref) for ref in references) / len(references),
        "gold_hit_rate_at_k": float(hits > 0),
        "first_gold_hit_reciprocal_rank_at_k": 1 / ranks[0] if ranks else 0.0,
    }


def evidence_coverage(hits, references, document_hashes):
    if not references or hits is None:
        return {"gold_document_coverage": None, "gold_physical_page_coverage": None,
                "gold_span_coverage": None, "all_required_evidence": None,
                "gold_span_count": len(references)}
    expected = {(ref.document, ref.page) for ref in references}
    seen = {(document_hashes.get(str(hit["document_id"])), hit["page_number"]) for hit in hits}
    docs = {key for key, _ in expected}
    matched_docs = {key for key, _ in seen} & docs
    coverage = retrieval_scores(hits, references, document_hashes, max(1, len(hits)))["gold_span_coverage_at_k"]
    return {"gold_document_coverage": len(matched_docs) / len(docs),
            "gold_physical_page_coverage": len(expected & seen) / len(expected),
            "gold_span_coverage": coverage, "all_required_evidence": None,
            "gold_span_count": len(references)}


def retrieval_stages(result, mode, events, references, hashes, k):
    evidence = result.get("evidence")
    if mode == "standard":
        first = cumulative = evidence
    else:
        searches = [event for event in events if event["tool"] == "search_documents"]
        first = searches[0]["retrieved"] if searches and searches[0]["status"] == "ok" else None
        cumulative = ([hit for event in searches if event["status"] == "ok"
                       for hit in event["retrieved"]] if any(e["status"] == "ok" for e in searches) else None)
    offered = None if evidence is None else [hit for hit in evidence if hit.get("citation_id")]
    stages = {
        key: evidence_coverage(value, references, hashes)
        for key, value in (("first_search", first), ("cumulative_search", cumulative),
                           ("offered", offered), ("cited", result.get("citations")))
    }
    return stages, retrieval_scores(first, references, hashes, k)


def judge_metrics(question, actual, excerpts, model, *, attempts=2, selected=None):
    from deepeval import metrics
    from deepeval.test_case import LLMTestCase
    from evaluation.judge import TransientJudgeError

    classes = {
        "faithfulness": "FaithfulnessMetric",
        "answer_relevancy": "AnswerRelevancyMetric",
        "contextual_precision": "ContextualPrecisionMetric",
        "contextual_recall": "ContextualRecallMetric",
        "contextual_relevancy": "ContextualRelevancyMetric",
    }
    case = LLMTestCase(
        input=question.question, actual_output=actual, expected_output=question.expected_answer,
        retrieval_context=excerpts,
    )
    scores = {}
    for name, class_name in classes.items():
        if selected is not None and name not in selected:
            continue
        metric_class = getattr(metrics, class_name, None)
        if metric_class is None or not excerpts or not question.answerable:
            scores[name] = {"score": None, "status": "unsupported" if metric_class is None else "not_applicable"}
            continue
        for attempt in range(1, attempts + 1):
            try:
                metric = metric_class(model=model, async_mode=False, include_reason=False)
                score = float(metric.measure(case, _show_indicator=False))
                if not math.isfinite(score):
                    raise ValueError("Non-finite metric")
                scores[name] = {"score": score, "status": "ok", "attempts": attempt}
                break
            except Exception as error:
                if isinstance(error, TransientJudgeError) and attempt < attempts:
                    continue
                scores[name] = {"score": None, "status": "failed", "error": type(error).__name__, "attempts": attempt}
                break
    return scores
