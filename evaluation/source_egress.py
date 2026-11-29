"""Benchmark-only source egress policy; coordinates stay in original page text."""
import hashlib
import sqlite3

from evaluation.provider_gate import Denied


class SourceEgress:
    def __init__(self, retrieval, policy, pages):
        self.retrieval = retrieval
        self.embeddings = retrieval.embeddings
        self.policy = policy
        self.pages = pages
        self.documents = ScopedDocuments(retrieval.documents, self)
        expected = {(uid, int(page)) for uid, doc in policy.items() for page in doc["pages"]}
        if set(pages) != expected:
            raise Denied("canonical page inventory is unclassified")
        for (uid, page), text in pages.items():
            rules = self.policy[uid]["pages"][str(page)]
            if (len(text) != rules["length"] or hashlib.sha256(text.encode()).hexdigest() != rules["sha256"]
                    or any(not 0 <= a < b <= len(text) for a, b, _ in rules["excluded"])):
                raise Denied("canonical page or exclusion coordinates differ")

    @classmethod
    def load(cls, retrieval, split_policy, membership):
        if not split_policy["egress"]:
            raise Denied("external processing is blocked for this split")
        policy = split_policy["documents"]
        if {uid: doc["source_sha256"] for uid, doc in policy.items()} != membership:
            raise Denied("document policy membership differs")
        with sqlite3.connect(retrieval.documents.database.as_uri()+"?mode=ro&immutable=1", uri=True) as db:
            pages = {(uid, page):text for uid,page,text in db.execute(
                "SELECT document_id,page_number,text FROM canonical_pages")}
        return cls(retrieval,policy,pages)

    def source(self, row, *, page_prefix=False):
        uid, number = str(row["document_id"]), row["page_number"]
        doc = self.policy.get(uid)
        canonical = self.pages.get((uid,number))
        start, end, text = row["char_start"],row["char_end"],row["text"]
        if (doc is None or canonical is None or row["filename"] != doc["filename"]
                or not 0 <= start <= end <= len(canonical) or canonical[start:end] != text
                or ("sha256" in row and row["sha256"] != doc["source_sha256"])):
            raise Denied("unclassified source text or metadata")
        ranges = doc["pages"][str(number)]["excluded"]
        starts = [a for a,b,_ in ranges if a < end and b > start]
        if starts:
            if not page_prefix:
                return None
            end = max(start,min(starts))
            return {**row,"char_end":end,"text":canonical[start:end],"truncated":True}
        return row

    def search(self, *args):
        result = self.retrieval.search(*args)
        return {**result, "results":[safe for row in result["results"] if (safe:=self.source(row)) is not None]}

    def attribution(self):
        return "\n".join(
            f"{doc['title']} — {doc['publisher']}. {doc['attribution']} Licence/reuse: {doc['licence']}. "
            f"Publication: {doc['publisher_url']}"
            for doc in self.policy.values()
        )


class ScopedDocuments:
    def __init__(self, store, egress):
        self.store, self.egress = store, egress

    def source_chunk(self, *args):
        row = self.store.source_chunk(*args)
        return None if row is None else self.egress.source(row)

    def page_excerpt(self, *args):
        row = self.store.page_excerpt(*args)
        return None if row is None else self.egress.source(row,page_prefix=True)

    def scoped_list(self, scope, limit):
        rows = self.store.scoped_list(scope,limit)
        for row in rows:
            doc = self.egress.policy.get(str(row["document_id"]))
            if doc is None or (row["filename"],row["page_count"]) != (doc["filename"],doc["page_count"]):
                raise Denied("unclassified document metadata")
        return rows

