"""Cross-kernel mechanism sharing retains evidence and frozen visibility."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from ksopt.common import atomic_json, file_digest
from ksopt.experience import ExperienceRepository


class ExperienceTests(unittest.TestCase):
    def make_episode(self, root, identity="source-case"):
        evidence = root / f"{identity}.json"
        atomic_json(evidence, {"stage": "O_replay", "outcome": "accepted", "correct": True})
        return {"episode_id": identity, "task_id": "gemm-task", "operator_id": "grouped_gemm",
                "target_id": identity, "platform_id": "cpu", "stage": "O_replay", "outcome": "accepted",
                "mechanism_ids": ["compact_task_mapping"], "features": {"empty_ratio": .5},
                "evidence": [{"path": str(evidence), "sha256": file_digest(evidence)}],
                "reviewed": True, "visibility": "shared"}

    def test_cross_kernel_retrieval_rechecks_destination_conditions(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = ExperienceRepository(root / "repo")
            episode = repository.add_episode(self.make_episode(root))
            card = {"mechanism_id": "compact_task_mapping", "revision": "1", "status": "validated",
                    "transformation": "Build a compact mapping containing only nonempty tasks",
                    "conditions": {"empty_ratio": {"min": .25}}, "reviewed": True,
                    "evidence": [episode["episode_id"]]}
            repository.add_mechanism(card)
            query = {"task_id": "reduction-task", "operator_id": "segmented_reduction", "platform_id": "hip",
                     "mechanisms": ["compact_task_mapping"], "features": {"empty_ratio": .75}}
            found = repository.retrieve(query)
            cards = [r for r in found if r["kind"] == "mechanism"]
            self.assertEqual(len(cards), 1)
            self.assertTrue(cards[0]["transfer_requires_target_validation"])
            self.assertFalse(cards[0]["same_platform"])
            query["features"]["empty_ratio"] = 0
            self.assertFalse([r for r in repository.retrieve(query) if r["kind"] == "mechanism"])

    def test_snapshot_excludes_future_experience_and_rejects_edits(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = ExperienceRepository(root / "repo")
            episode = self.make_episode(root)
            repository.add_episode(episode)
            frozen = repository.snapshot(task_id="destination")
            repository.add_episode(self.make_episode(root, "later"))
            query = {"task_id": "destination", "mechanisms": ["compact_task_mapping"]}
            self.assertEqual(len(repository.retrieve(query, snapshot=frozen)), 1)
            self.assertEqual(len(repository.retrieve(query)), 2)
            with self.assertRaises(ValueError):
                repository.add_episode({**episode, "outcome": "no_gain"})
            with self.assertRaises(ValueError):
                repository.add_mechanism({"mechanism_id": "made-up", "revision": "1", "status": "validated",
                                         "transformation": "Vectorize", "reviewed": True, "evidence": []})

    def test_changed_evidence_is_only_historical_guidance(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            repository = ExperienceRepository(root / "repo")
            episode = self.make_episode(root)
            repository.add_episode(episode)
            query = {"task_id": "destination", "mechanisms": ["compact_task_mapping"]}
            self.assertTrue(repository.retrieve(query)[0]["evidence_current"])
            Path(episode["evidence"][0]["path"]).write_text("changed", encoding="utf-8")
            found = repository.retrieve(query)[0]
            self.assertFalse(found["evidence_current"])
            self.assertEqual(found["reuse_mode"], "historical_hypothesis")


if __name__ == "__main__":
    unittest.main()
