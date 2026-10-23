"""Compatible experience JSON + Chroma, without legacy model initialization."""
import json
import uuid
import time
from pathlib import Path
from .utils import atomic_json


class ExperienceStore:
    @classmethod
    def from_config(cls, config, output):
        settings = dict(config.memory)
        for name, default in (("db_dir", "experience_db"), ("chroma_dir", ".chroma")):
            path = Path(settings.get(name, default))
            settings[name] = path if path.is_absolute() else Path(output) / path
        return cls(**settings)

    def __init__(self, db_dir, chroma_dir, threshold=0.75, top_k=3, use_chroma=True, collection=None):
        self.db_dir = Path(db_dir)
        self.db_dir.mkdir(parents=True, exist_ok=True)
        self.threshold, self.top_k, self.cache = threshold, top_k, {}
        self.cache_diagnostics, self.last_recall = {}, None
        self.collection = collection
        if collection is None and use_chroma:
            import chromadb
            self.client = chromadb.PersistentClient(path=str(chroma_dir))
            self.collection = self.client.get_or_create_collection(
                "experience_states", metadata={"hnsw:space": "cosine"})

    @staticmethod
    def text(summary):
        return ". ".join(str(summary.get(k, "")) for k in ("page_pattern", "description") if summary.get(k))

    def recall(self, summary):
        query = self.text(summary)
        started = time.monotonic()
        details = {"query": query, "top_k": self.top_k, "threshold": self.threshold,
                   "cache_hit": query in self.cache, "empty_reason": None, "matches": [], "error": None}
        self.last_recall = details
        try:
            if query in self.cache:
                details.update(self.cache_diagnostics.get(query, {}))
                return self.cache[query]
            found = []
            if not query:
                details["empty_reason"] = "empty_query"
            elif self.collection is None:
                details["empty_reason"] = "index_unavailable"
            else:
                count = self.collection.count()
                details["index_count"] = count
                if not count:
                    details["empty_reason"] = "empty_store"
                else:
                    result = self.collection.query(query_texts=[query], n_results=min(self.top_k, count),
                                                   include=["metadatas", "distances"])
                    for sid, distance, meta in zip(result["ids"][0], result["distances"][0], result["metadatas"][0]):
                        similarity = 1 - float(distance)
                        if similarity < self.threshold:
                            continue
                        sid = (meta or {}).get("state_id", sid)
                        if Path(sid).name != sid:
                            continue
                        path = self.db_dir / f"{sid}.json"
                        if path.exists():
                            found.append({**json.loads(path.read_text(encoding="utf-8")), "similarity": similarity})
                            details["matches"].append({"state_id": sid, "similarity": similarity,
                                                       "file": str(path.resolve())})
                    if not found:
                        details["empty_reason"] = "no_match"
            self.cache[query] = found
            self.cache_diagnostics[query] = {key: details[key] for key in ("empty_reason", "matches", "index_count")
                                             if key in details}
            return found
        except Exception as exc:
            details.update(empty_reason="error", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            details["seconds"] = time.monotonic() - started

    def ingest(self, document, source, evidence_steps=None):
        if not isinstance(document.get("state_summary"), dict) or not isinstance(document.get("experiences"), list):
            raise ValueError("Expected state_summary + experiences[]")
        experiences = []
        for value in document["experiences"]:
            if not isinstance(value, dict) or not value.get("strategy_description"):
                raise ValueError("Experience requires a strategy_description")
            if evidence_steps is not None:
                cited = value.get("evidence_steps", [])
                if not cited or any(type(i) is not int or i not in evidence_steps for i in cited):
                    raise ValueError("Scene experience must cite actual verified evidence steps")
            experiences.append({**value, "_source_trace": source})
        if not experiences:
            return None
        sid = "state_scene_" + uuid.uuid4().hex
        record = {"state_id": sid, "state_summary": document["state_summary"], "experiences": experiences}
        # Write evidence first: failed indexing can be retried using rebuild(), with no data loss.
        atomic_json(self.db_dir / f"{sid}.json", record)
        self.cache.clear()
        self.cache_diagnostics.clear()
        self._index(record)
        return sid

    def _index(self, document):
        if self.collection is not None:
            summary = document["state_summary"]
            self.collection.upsert(ids=[document["state_id"]], documents=[self.text(summary) or "Android experience"],
                                   metadatas=[{"state_id": document["state_id"],
                                               "page_pattern": str(summary.get("page_pattern", "")),
                                               "description": str(summary.get("description", ""))}])

    def rebuild(self):
        count = 0
        for path in sorted(self.db_dir.glob("state_*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            self._index(record)
            count += 1
        self.cache.clear()
        self.cache_diagnostics.clear()
        return count

    def import_json(self, path):
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        documents = value if isinstance(value, list) else [value]
        return [self.ingest(doc, str(Path(path).resolve())) for doc in documents]
