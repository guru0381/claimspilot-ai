from claimspilot.evals.metrics import classification_report, ndcg_at_k, recall_at_k, reciprocal_rank, set_prf
from claimspilot.rag.text import expand_query, tokenize


def test_corpus_is_chunked_one_clause_per_chunk(retriever):
    ids = [c.id for c in retriever.clauses]
    assert len(ids) == len(set(ids)) > 100
    water = retriever.get("HO-300:I.X3")
    assert water.type == "exclusion" and "DWELL" in water.coverage
    assert "backs up through sewers or drains" in water.text
    assert "<!--" not in water.text          # metadata comments are parsed out, not indexed


def test_endorsements_get_their_own_form_and_modification_links(retriever):
    buyback = retriever.get("HO-410:1")
    assert buyback.form == "HO-410" and buyback.line == "homeowners"
    assert buyback.modifies == ("HO-300:I.X3",)
    assert retriever.get("PA-220:1").modifies == ("PA-100:A.X3", "PA-100:D.X2")


def test_search_is_scoped_to_forms_in_force(retriever):
    query = "sump pump overflowed and water backed up through the drain"
    scoped = retriever.search(query, k=10, forms=["HO-300"])
    assert scoped and all(h.clause.form == "HO-300" for h in scoped)
    assert scoped[0].clause.id == "HO-300:I.X3"
    with_endorsement = retriever.search(query, k=10, forms=["HO-300", "HO-410"])
    assert "HO-410:1" in [h.clause.id for h in with_endorsement[:3]]


def test_type_filter_and_modes(retriever):
    for mode in ("bm25", "dense", "hybrid"):
        hits = retriever.search("vehicle used at a race track for timed laps", k=3, forms=["PA-100"],
                                types={"exclusion"}, mode=mode)
        assert hits and all(h.clause.type == "exclusion" for h in hits)
        assert "PA-100:D.X3" in [h.clause.id for h in hits] or "PA-100:A.X5" in [h.clause.id for h in hits]


def test_search_returns_nothing_for_empty_scope(retriever):
    assert retriever.search("anything", forms=["NO-SUCH-FORM"]) == []


def test_tokenizer_and_lexicon():
    assert tokenize("The pipes were leaking") == tokenize("pipe leak")
    assert tokenize("damaged stopped carried") == tokenize("damage stop carry")
    assert "contact with bird or animal" in expand_query("A deer ran out")
    assert expand_query("nothing special here") == "nothing special here"


def test_ranking_metrics():
    ranked, relevant = ["a", "b", "c", "d"], {"b", "d"}
    assert recall_at_k(ranked, relevant, 2) == 0.5
    assert reciprocal_rank(ranked, relevant) == 0.5
    assert 0 < ndcg_at_k(ranked, relevant, 4) < 1
    assert ndcg_at_k(["b", "d"], relevant, 2) == 1.0


def test_classification_and_set_metrics():
    rep = classification_report(["x", "x", "y"], ["x", "y", "y"], ["x", "y"])
    assert rep["accuracy"] == 0.667 and rep["confusion"]["x"]["y"] == 1
    prf = set_prf([{"a", "b"}, set()], [{"a"}, {"c"}])
    assert prf["precision"] == 0.5 and prf["recall"] == 0.5 and prf["missed"] == {"b": 1}
