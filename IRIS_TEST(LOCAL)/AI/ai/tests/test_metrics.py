import numpy as np
import pytest

from iris_ai.evaluation.metrics import eer, fit_thresholds, summarize
from iris_ai.evaluation.verify import verification_scores


def test_perfect_scores_and_frozen_thresholds():
    genuine, impostor = np.array([.8, .9]), np.array([.1, .2])
    assert eer(genuine, impostor) == 0
    thresholds = fit_thresholds(genuine, impostor, [.01])
    measured = summarize(np.array([.1, .9]), np.array([.99, .2]), thresholds)
    point = measured["at_validation_thresholds"]["0.01"]
    assert point["tar"] == .5 and point["far"] == .5


def test_ties_do_not_produce_false_zero_far_success():
    genuine, impostor = np.array([.5, .5]), np.array([.5, .5])
    assert eer(genuine, impostor) == .5
    thresholds = fit_thresholds(genuine, impostor, [.01])
    assert thresholds["0.01"]["validation_tar"] == 0
    assert thresholds["0.01"]["threshold"] > .5


def test_verification_pairs_and_session_guard():
    rows = [{"eye_id": eye, "role": role, "session_id": "unknown", "gaze": "unknown", "wear_pose": "unknown"}
            for eye in ["a", "b"] for role in ["enroll", "query"]]
    embeddings = np.zeros((4, 128))
    embeddings[:2, 0] = 1
    embeddings[2:, 1] = 1
    genuine, impostor, _, unknown = verification_scores(embeddings, rows)
    assert np.all(genuine == 1) and np.all(impostor == 0) and unknown
    for item in rows:
        item["session_id"] = "session1"
    with pytest.raises(ValueError, match="session overlap"):
        verification_scores(embeddings, rows)

