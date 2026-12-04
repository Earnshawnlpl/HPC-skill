"""Versioned empirical experience with mechanism-based cross-kernel retrieval."""

from __future__ import annotations

from contextlib import closing, contextmanager
import json
import math
from pathlib import Path
import sqlite3

from .common import canonical_digest, file_digest, utc_now


class ExperienceRepository:
    def __init__(self, directory):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "experience.sqlite3"
        with self._transaction() as connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS records (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL, record_id TEXT NOT NULL,
                digest TEXT NOT NULL, body TEXT NOT NULL,
                UNIQUE(kind, record_id))""")

    @contextmanager
    def _transaction(self):
        with closing(sqlite3.connect(self.database, timeout=30)) as connection:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            try:
                yield connection
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def _append(self, kind, value, identity_key):
        body = dict(value)
        body.setdefault("recorded_at", utc_now())
        body.setdefault(identity_key, canonical_digest({k: v for k, v in body.items() if k != "recorded_at"}))
        digest = canonical_digest(body)
        payload = json.dumps(body, ensure_ascii=False, sort_keys=True, allow_nan=False)
        with self._transaction() as connection:
            old = connection.execute("SELECT body FROM records WHERE kind=? AND record_id=?",
                                     (kind, body[identity_key])).fetchone()
            if old:
                existing = json.loads(old[0])
                comparable = {k: v for k, v in existing.items() if k != "recorded_at"}
                if comparable != {k: v for k, v in body.items() if k != "recorded_at"}:
                    raise ValueError("An experience revision cannot overwrite different content")
                return existing
            connection.execute("INSERT INTO records(kind,record_id,digest,body) VALUES(?,?,?,?)",
                               (kind, body[identity_key], digest, payload))
        return body

    def add_episode(self, episode):
        body = dict(episode)
        required = ("task_id", "operator_id", "target_id", "platform_id", "stage", "outcome")
        if any(not isinstance(body.get(key), str) or not body[key] for key in required):
            raise ValueError("An episode requires task, operator, target, platform, stage and outcome")
        if body["stage"] not in ("O", "O_replay"):
            raise ValueError("Active optimization experience must use O-stage evidence")
        if not isinstance(body.get("features"), dict) or not isinstance(body.get("mechanism_ids"), list):
            raise ValueError("An episode requires features and mechanism identifiers")
        evidence = body.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            raise ValueError("An episode needs actual evidence files")
        for reference in evidence:
            if not isinstance(reference, dict) or not Path(reference.get("path", "")).is_file():
                raise ValueError("An experience evidence file is missing")
            if file_digest(reference["path"]) != reference.get("sha256"):
                raise ValueError("An experience evidence file changed")
        body.setdefault("visibility", "task")
        if body["visibility"] not in ("task", "shared"):
            raise ValueError("Experience visibility must be task or shared")
        if body["visibility"] == "shared" and body.get("reviewed") is not True:
            raise ValueError("Shared empirical experience requires review")
        return self._append("episode", body, "episode_id")

    record_episode = add_episode

    def add_mechanism(self, mechanism):
        body = dict(mechanism)
        if not all(isinstance(body.get(k), str) and body[k] for k in ("mechanism_id", "revision", "transformation")):
            raise ValueError("A mechanism requires its ID, revision and concrete transformation")
        if body.get("status") not in ("candidate", "validated", "negative"):
            raise ValueError("Unknown mechanism evidence status")
        if not isinstance(body.get("conditions", {}), dict):
            raise ValueError("Mechanism conditions must be declarative")
        body.setdefault("conditions", {})
        body.setdefault("visibility", "shared")
        evidence = body.get("evidence", [])
        with self._transaction() as connection:
            episodes = {}
            for identity in evidence:
                row = connection.execute("SELECT body FROM records WHERE kind='episode' AND record_id=?",
                                         (identity,)).fetchone()
                if row is None:
                    raise ValueError("A mechanism refers to an unknown episode")
                episodes[identity] = json.loads(row[0])
        if body["status"] in ("validated", "negative"):
            if body.get("reviewed") is not True or not episodes:
                raise ValueError("Empirical mechanism status requires review and episode evidence")
            if body["status"] == "validated" and not any(e["outcome"] == "accepted" for e in episodes.values()):
                raise ValueError("A validated mechanism requires a locally accepted application")
            if body["status"] == "negative" and not any(e["outcome"] != "accepted" for e in episodes.values()):
                raise ValueError("A negative mechanism needs its failed or no-gain application")
        body["record_id"] = f"{body['mechanism_id']}@{body['revision']}"
        return self._append("mechanism", body, "record_id")

    def snapshot(self, task_id=None, method_id=None):
        with self._transaction() as connection:
            rows = connection.execute("SELECT seq,kind,record_id,digest,body FROM records ORDER BY seq").fetchall()
        selected = self._visible(rows, task_id, method_id)
        return {"schema": "ksopt-experience-snapshot-v1", "task_id": task_id, "method_id": method_id,
                "high_water": max((row[0] for row in rows), default=0), "count": len(selected),
                "entries_digest": canonical_digest([[*row[:4]] for row in selected])}

    @staticmethod
    def _visible(rows, task_id, method_id):
        visible = []
        for row in rows:
            body = json.loads(row[4])
            same_task = body.get("task_id") == task_id
            same_method = method_id is None or body.get("method_id") in (None, method_id)
            if same_method and (body.get("visibility") == "shared" or (task_id is not None and same_task)):
                visible.append(row)
        return visible

    def retrieve(self, query, limit=5, snapshot=None):
        if type(limit) is not int or limit < 1:
            raise ValueError("Retrieval limit must be a positive integer")
        snapshot = snapshot or self.snapshot(query.get("task_id"), query.get("method_id"))
        with self._transaction() as connection:
            rows = connection.execute("SELECT seq,kind,record_id,digest,body FROM records WHERE seq<=? ORDER BY seq",
                                      (snapshot["high_water"],)).fetchall()
        episode_index = {row[2]: json.loads(row[4]) for row in rows if row[1] == "episode"}
        rows = self._visible(rows, snapshot.get("task_id"), snapshot.get("method_id"))
        if canonical_digest([[*row[:4]] for row in rows]) != snapshot["entries_digest"]:
            raise ValueError("The frozen experience snapshot no longer matches its contents")
        results = []
        wanted = set(query.get("mechanisms", []))
        tags = set(query.get("tags", []))
        for _, kind, identity, digest, raw in rows:
            body = json.loads(raw)
            if canonical_digest(body) != digest:
                raise ValueError("Experience payload does not match its stored digest")
            conditions = body.get("conditions", {})
            if not self._matches(conditions, query):
                continue
            same_operator = body.get("operator_id") == query.get("operator_id")
            mechanism_tags = set(body.get("mechanism_ids", [])) | {body.get("mechanism_id", "")}
            matches = wanted & mechanism_tags
            tag_matches = tags & set(body.get("tags", []))
            if not same_operator and not matches and not tag_matches:
                continue
            same_platform = body.get("platform_id") == query.get("platform_id")
            score = 3 * same_operator + 2 * len(matches) + len(tag_matches) + same_platform
            numeric = 0.0
            for feature, value in query.get("features", {}).items():
                old = body.get("features", {}).get(feature)
                if type(value) in (int, float) and type(old) in (int, float) and min(value, old) >= 0:
                    numeric += 1 / (1 + abs(math.log1p(value) - math.log1p(old)))
            score += numeric
            evidence = [body] if kind == "episode" else [episode_index[e] for e in body.get("evidence", []) if e in episode_index]
            checks = [self._evidence_current(episode) for episode in evidence]
            current = bool(checks) and all(checks)
            results.append({"kind": kind, "record_id": identity, "digest": digest,
                            "score": score, "same_operator": same_operator, "same_platform": same_platform,
                            "matched_mechanisms": sorted(matches), "matched_tags": sorted(tag_matches),
                            "evidence_current": current,
                            "reuse_mode": "guidance_requires_target_validation" if current else "historical_hypothesis",
                            "transfer_requires_target_validation": True, "record": body})
        return sorted(results, key=lambda r: (-r["score"], r["record_id"]))[:limit]

    search = retrieve

    @staticmethod
    def _evidence_current(episode):
        references = list(episode.get("evidence", []))
        if isinstance(episode.get("source"), dict):
            references.append(episode["source"])
        for reference in references:
            try:
                if file_digest(reference["path"]) != reference["sha256"]:
                    return False
            except (OSError, KeyError):
                return False
        return bool(references)

    @staticmethod
    def _matches(conditions, query):
        for name, allowed in conditions.items():
            value = query.get(name, query.get("features", {}).get(name))
            if isinstance(allowed, list):
                if value not in allowed:
                    return False
            elif isinstance(allowed, dict):
                if value is None:
                    return False
                if set(allowed) <= {"min", "max"}:
                    if allowed and (type(value) not in (int, float) or not math.isfinite(value)):
                        return False
                    for boundary, bound in allowed.items():
                        if type(bound) not in (int, float) or not math.isfinite(bound):
                            return False
                        if (boundary == "min" and value < bound) or (boundary == "max" and value > bound):
                            return False
                elif not isinstance(value, dict) or not ExperienceRepository._matches(allowed, value):
                    return False
            elif value != allowed:
                return False
        return True
